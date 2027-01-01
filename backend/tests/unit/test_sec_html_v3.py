"""Synthetic extraction controls. No HTTP, storage or provider calls."""

from hashlib import sha256

import pytest

from investment_research.infrastructure.parsing.sec_html import MAX_BYTES, extract_html
from investment_research.modules.processing.domain import StructureBlockType as Kind


def test_replay_unicode_inline_facts_and_repeated_text() -> None:
    source = """<html xmlns:ix="urn:test"><body style="max-width:8.5in">
    <ix:header><ix:hidden>999</ix:hidden></ix:header>
    <h2>Q2 🚀</h2><div style="width:100%"><font>Revenue&nbsp;</font><a href="x">was</a>
    <span style="-sec-ix-hidden:fact">\u2212$</span><ix:nonFraction scale="6">\
12</ix:nonFraction><span>.5</span><sup>%</sup>
    <ix:exclude>&amp;amp;</ix:exclude><br>up.</div>
    <ul><li>Repeat<li>Repeat</ul></body></html>""".encode()
    result = extract_html(source)
    assert result == extract_html(source)
    assert result.version == "sec-text-v3.12/selectolax-1.0.2"
    assert result.original_sha256 == sha256(source).hexdigest()
    assert result.status == "SUCCESS"
    assert dict(result.diagnostics.excluded) == {"ix_header": 1}
    assert [b.kind for b in result.blocks] == [
        Kind.HEADING,
        Kind.PARAGRAPH,
        Kind.LIST_ITEM,
        Kind.LIST_ITEM,
    ]
    assert [b.text for b in result.blocks] == [
        "Q2 🚀",
        "Revenue was \u2212$12.5% &amp; up.",
        "Repeat",
        "Repeat",
    ]
    canonical = "\n".join(b.text for b in result.blocks)
    for i, b in enumerate(result.blocks):
        assert b.ordinal == i
        assert canonical[b.start_character : b.end_character] == b.text
    assert result.blocks[1].text[12:19] == "\u2212$12.5%"
    assert result.blocks[-1].start_character != result.blocks[-2].start_character
    assert "Revenue" not in repr(result)


def test_cells_survive_html5_repair_and_do_not_invent_separators() -> None:
    result = extract_html(
        b"<table><tr><th>Revenue<th><th colspan=2><div>$</div>1,200"
        b"<tr><td>2026<td>(<span>10</span>)</table><p>After"
    )
    assert [(b.cell, b.text) for b in result.blocks] == [
        ((1, 1, 1), "Revenue"),
        ((1, 1, 3), "$ 1,200"),
        ((1, 2, 1), "2026"),
        ((1, 2, 2), "(10)"),
        (None, "After"),
    ]
    assert all(b.kind == Kind.TABLE for b in result.blocks[:-1])


@pytest.mark.parametrize(
    "rule",
    [
        "display: NONE !important; display:block",
        "opacity:0.0",
        "display:/**/none",
        "opacity:0%",
        "opacity:-0.1",
        "opacity:0e2",
        "visibility:hidden",
        "font-size:0pt",
        "color:transparent",
        "color:rgba(1,2,3,0)",
        "color:rgba(1,2,3,.0)",
        "color:rgb(1 2 3 / -1%)",
    ],
)
def test_hidden_content_never_joins_disconnected_quotes(rule: str) -> None:
    result = extract_html(f'<p>before<span style="{rule}">999</span>after</p>'.encode())
    assert [b.text for b in result.blocks] == ["before", "after"]
    assert sum(dict(result.diagnostics.excluded).values()) == 1


def test_http_equiv_counts_dom_directives_without_exposing_values() -> None:
    source = b"""<html><head><!-- http-equiv=refresh -->
    <META HTTP-EQUIV=" Content-TYPE " content="text/html">
    <meta http-equiv=refresh content="0;url=https://private.invalid">
    <meta http-equiv='Refr&#101;sh'><meta http-equiv='private-directive'>
    <meta http-equiv></head><body><p http-equiv=refresh>Visible</p></body></html>"""
    result = extract_html(source)
    assert dict(result.diagnostics.http_equiv) == {
        "content-type": 1,
        "refresh": 2,
        "other": 1,
        "empty": 1,
        "non_meta": 1,
    }
    assert "private" not in repr(result.diagnostics)
    assert [b.text for b in result.blocks] == ["Visible"]
    assert not extract_html(b"<p>http-equiv=refresh</p>").diagnostics.http_equiv


@pytest.mark.parametrize(
    ("media", "category"),
    [
        ("text/html", "html_no_charset"),
        ("text/html;charset=us-ascii", "html_ascii"),
        ("text/html; charset=utf-8", "html_utf8"),
        ("text/html; charset=utf8", "html_utf8_variant"),
        ("text/html; charset=private", "html_other_charset"),
        ("text/html; unknown", "html_other_parameters"),
        ("", "missing_media"),
        ("text/plain", "other_media"),
    ],
)
def test_directive_diagnosis_is_content_free(media: str, category: str) -> None:
    source = f'<head><meta content="{media}" http-equiv="Content-Type"></head>'
    diagnostics = extract_html(source.encode()).diagnostics
    assert dict(diagnostics.content_types) == {"head": 1, "exact_attributes": 1, category: 1}
    assert diagnostics.utf8_head_meta == int(category == "html_utf8")


def test_translation_review_depends_on_complete_subtree() -> None:
    start = b'<p>Visible paragraph</p><div style="transform:translate(0,-50%)">'
    empty = extract_html(start + b"<span hidden>123</span></div>")
    assert empty.status == "SUCCESS_WITH_WARNINGS"
    assert empty.diagnostics.warnings == (("text_free_translation", 1),)
    visible = extract_html(start + b"<span><b>123</b></span></div>")
    assert visible.status == "REVIEW_REQUIRED"
    assert visible.blocks[-1].text == "123"
    assert dict(visible.diagnostics.warnings) == {"translated_text": 1, "unsupported_css": 1}


@pytest.mark.parametrize(
    "value",
    [
        "translate(0,-999px)",
        "translate(0,200%)",
        "scale(0)",
        "translate(0,0) scale(0)",
        "translate(0,1)",
        "translate(0,0);transform:translate(0,0)",
    ],
)
def test_unbounded_or_ambiguous_transform_still_requires_review(value: str) -> None:
    result = extract_html(f'<p>Visible</p><div style="transform:{value}"></div>'.encode())
    assert result.status == "REVIEW_REQUIRED"


def test_utf8_is_restricted_to_explicit_head_metadata() -> None:
    meta = b'<meta content="text/html; charset=UTF-8" http-equiv="Content-Type">'
    assert extract_html(b"<head>" + meta + b"</head>").diagnostics.utf8_head_meta == 1
    for bad in (
        b"<body>" + meta,
        meta.replace(b"UTF-8", b"ascii"),
        meta.replace(b"Content-Type", b"refresh"),
        meta.replace(b">", b" extra>"),
    ):
        assert extract_html(bad).diagnostics.utf8_head_meta == 0


@pytest.mark.parametrize(
    "style",
    [
        "text-indent:0",
        "text-indent:72pt",
        "text-indent:96px",
        "text-indent:1in",
        "text-indent:6em",
        "text-indent:6rem",
        "text-indent:-12pt;margin-left:12pt",
        "text-indent:-.25in;padding:0 0 0 .3in",
    ],
)
def test_bounded_indent(style: str) -> None:
    result = extract_html(f'<p style="{style}">Visible</p>'.encode())
    assert result.status == "SUCCESS"
    assert result.blocks[0].text == "Visible"


@pytest.mark.parametrize(
    "style",
    [
        "text-indent:-1pt",
        "text-indent:73pt",
        "text-indent:10%",
        "text-indent:-12pt;margin-left:11pt",
        "text-indent:-10pt;margin-left:10px",
        "text-indent:-12pt;padding-left:12pt;margin-left:-12pt",
        "text-indent:-1000px;padding-left:1000px",
        "text-indent:var(--x)",
        "text-indent:-1pt;margin-left:1pt;margin:0",
    ],
)
def test_unresolved_indent(style: str) -> None:
    result = extract_html(f'<p style="{style}">Visible</p>'.encode())
    assert result.status == "REVIEW_REQUIRED"
    assert result.diagnostics.css_reasons == (("text-indent", 1),)


def test_symmetric_centered_indents_require_exact_compensation() -> None:
    for pair, indent in (("4.5", "9"), ("13.87", "27.74")):
        style = (
            f"text-indent:-{indent}pt;padding-left:{pair}pt;"
            f"padding-right:{pair}pt;text-align:center"
        )
        assert extract_html(f'<div style="{style}">Visible</div>'.encode()).status == "SUCCESS"
        for bad in (
            style.replace("center", "left"),
            style + ";text-align:left",
            style + ";overflow:hidden",
            style + ";padding:0",
            style.replace("right:", "right:1"),
            style.replace("pt", "px", 1),
            style.replace("pt;", "1pt;", 1),
        ):
            result = extract_html(f'<div style="{bad}">Visible</div>'.encode())
            assert result.status == "REVIEW_REQUIRED"


@pytest.mark.parametrize(
    "other",
    [
        b"<style>p{display:none}</style>",
        b"<p style='opacity:var(--v)'>x</p>",
        b"<span style='text-indent:-9pt'>x</span>",
    ],
)
def test_local_indent_never_clears_global_review(other: bytes) -> None:
    result = extract_html(b"<p>clean</p><p style='text-indent:-9pt'>ambiguous</p>" + other)
    assert result.status == "REVIEW_REQUIRED"
    assert not result.withheld_ordinals
    assert "withheld_indent" not in dict(result.diagnostics.warnings)


def test_expanded_slot_limit_is_inclusive() -> None:
    source = b"<table>" + b"<td colspan=50 rowspan=60>x" * 10
    assert extract_html(source).status == "SUCCESS"
    assert extract_html(source + b"<td>y").diagnostics.failure == "cells"


@pytest.mark.parametrize(
    "prefix", ["10pt", "12pt", "bold 10pt", "italic 14px", "700 10pt", "10pt/12pt"]
)
def test_literal_font_list_and_uncompensated_centered_indent(prefix: str) -> None:
    result = extract_html(
        (
            f'<p style="font:{prefix} Times New Roman, Times, serif">Revenue</p>'
            '<p style="font:10pt Arial; margin:0pt;text-align:center;text-indent:-0.5in">Risk</p>'
            "<p style=\"font:12pt 'Example Serif', serif\">Sales</p>"
        ).encode()
    )
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert result.withheld_ordinals == (1,)
    assert result.diagnostics.warnings == (("withheld_indent", 1),)
    assert result.diagnostics.css_reasons == (("text-indent", 1),)
    assert [b.text for b in result.blocks] == ["Revenue", "Risk", "Sales"]


def test_font_shorthand_respects_visibility_inheritance_and_priority() -> None:
    result = extract_html(b"""
        <div style="font-size:0">hidden<span style="font:10pt Arial">Revenue</span></div>
        <p style="font:10pt serif;font-size:0">hidden</p>
        <p style="font-size:0 !important;font:10pt serif">hidden</p>
        <p style="font:0px serif!important;font-size:14px">hidden</p>
        <p style="font:0pt serif;font:10pt Arial">Sales</p>
        <p style="font:12pt serif;display:none">hidden</p>""")
    assert result.status == "REVIEW_REQUIRED"
    assert result.diagnostics.warnings == (("mostly_excluded", 1),)
    assert dict(result.diagnostics.excluded) == {"display_none": 1, "zero_font": 4}
    assert [b.text for b in result.blocks] == ["Revenue", "Sales"]


@pytest.mark.parametrize(
    "value",
    [
        "var(--x)",
        "10pt/0 Arial",
        "10pt",
        "12px unset",
        "-1pt sans",
        "10pt Arial,",
        "10pt url(x)",
        "0 serif",
        "12pt serif;font:caption",
    ],
)
def test_ambiguous_shorthands_require_review(value: str) -> None:
    result = extract_html(f'<p style="font:{value}">Text</p>'.encode())
    assert result.status == "REVIEW_REQUIRED"
    assert result.diagnostics.css_reasons == (("font", 1),)


def test_css_reasons_count_each_affected_element_once_per_reason() -> None:
    result = extract_html(b"""
        <p style="TEXT-INDENT:4pt;text-indent:2pt;font:var(--size) private-font">Visible</p>
        <div style="font:10pt/1 serif;display:none">hidden</div>
        <div hidden><p style="transform:none">excluded</p></div>
        <p style="font-size:12pt">Visible</p>""")
    assert result.status == "REVIEW_REQUIRED"
    assert dict(result.diagnostics.warnings)["unsupported_css"] == 2
    assert dict(result.diagnostics.css_reasons) == {"text-indent": 1, "font": 2}
    assert "private-font" not in repr(result.diagnostics)
    assert [b.text for b in result.blocks] == ["Visible", "Visible"]


@pytest.mark.parametrize(
    ("style", "reason"),
    [
        ("clip-path:none", "clip-path"),
        ("clip:auto", "clip"),
        ("filter:none", "filter"),
        ("all:inherit", "all"),
        ("transform:scale(1)", "transform"),
        ("mask:none", "mask"),
        ("content-visibility:auto", "content-visibility"),
        ("display:", "display:empty"),
        ("font-size:calc(10px)", "font-size:calc"),
        ("color:var(--private)", "color:var"),
        ("visibility:env(private)", "visibility:env"),
        ("opacity:unknown", "opacity:unresolved"),
        ("color:rgb(0 0 0 / unknown)", "color:unresolved"),
        ("/*", "unfinished_comment"),
        (r"font\2d size:10pt", "escape"),
    ],
)
def test_inline_ambiguity_keeps_review_status(style: str, reason: str) -> None:
    result = extract_html(f'<p style="{style}">Visible</p>'.encode())
    assert result.status == "REVIEW_REQUIRED"
    assert result.diagnostics.css_reasons == ((reason, 1),)
    assert result.diagnostics.warnings == (("unsupported_css", 1),)
    assert result.blocks[0].text == "Visible"


def test_opaque_rgb_restores_visibility_and_prefix_does_not_expose_hidden_facts() -> None:
    result = extract_html(
        b'<html xmlns:i="http://www.xbrl.org/2013/inlineXBRL"><body>'
        b'<i:hidden>999</i:hidden><div style="color:transparent">hid'
        b'<span style="color:rgb(1,2,3)">shown text</span></div></body></html>'
    )
    assert [b.text for b in result.blocks] == ["shown text"]
    assert result.status == "SUCCESS"
    assert dict(result.diagnostics.excluded) == {"ix_hidden": 1, "transparent": 1}


def test_visible_descendant_and_technical_exclusions() -> None:
    result = extract_html(
        b'<div style="visibility:hidden;font-size:0">hidden'
        b'<span style="visibility:visible;font-size:10pt">eligible phrase</span></div>'
        b"<template>template</template><div hidden><p>secret</p></div>"
        b"<ix:hidden>333</ix:hidden><p>visible body</p>"
    )
    assert [b.text for b in result.blocks] == ["eligible phrase", "visible body"]
    assert result.diagnostics.text_nodes == result.diagnostics.included_nodes + sum(
        dict(result.diagnostics.excluded).values()
    )


def test_no_image_alt_or_fetch_and_tolerate_unknown_wrappers() -> None:
    result = extract_html(b'<x-wrap class="other">A<img src="file:///ignored" alt="888">B</x-wrap>')
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert dict(result.diagnostics.warnings) == {"image_omitted": 1, "unknown_tag": 1}
    assert [b.text for b in result.blocks] == ["A", "B"]


@pytest.mark.parametrize(
    ("html", "reason"),
    [
        (b"<style>.hide{display:none}</style><p>Maybe</p>", "stylesheet"),
        (b"<link rel='stylesheet' href='a'><p>Maybe</p>", "external_stylesheet"),
        (b"<div hidden>x</div>", "empty"),
        (b"<div hidden>lots of text</div>y", "mostly_excluded"),
        (b"<p style='display:var(--v)'>x", "unsupported_css"),
        (b"<!--" + b"a" * 5000 + b"-->x", "sparse_text"),
    ],
)
def test_review_diagnostics(html: bytes, reason: str) -> None:
    result = extract_html(html)
    assert result.status == "REVIEW_REQUIRED"
    assert reason in dict(result.diagnostics.warnings)


@pytest.mark.parametrize(
    ("html", "reason"),
    [
        (b"", "size"),
        (b"x" * (MAX_BYTES + 1), "size"),
        (b"\xff", "encoding"),
        (b"<p>ok<script>hidden</script>", "unsafe_framing"),
        (b"<p>ok<p onclick='x'>secret", "active"),
        (b"<DOCUMENT><TEXT>oops", "envelope"),
        (b'<?xml version="1.0" encoding="latin1"?><html>', "declaration"),
        (b"<p>ok<p>" + b"a" * 4001, "block_characters"),
        (b"<p>ok<table><td><table></table>", "nested_table"),
        (b"<div>" * 65, "depth"),
        (b"<p style='" + b" " * 1025 + b"'>x", "style"),
        (b"<table><td colspan=100>x", "span"),
        (b"<table>" + b"<td colspan=99 rowspan=99>x" * 4, "cells"),
        (b"<table></table>" * 257, "tables"),
        (b"<div hidden>" + b"<p>x" * 20001 + b"</div>", "candidates"),
        (b"<p hidden>" + b"x" * 2000001, "characters"),
        (b"<br>" * 100001, "nodes"),
        (b"<p " + b" ".join(f"a{i}".encode() for i in range(65)) + b">x", "attributes"),
    ],
)
def test_failures_have_no_partial_output(html: bytes, reason: str) -> None:
    result = extract_html(html)
    assert result.status == "FAILED"
    assert result.diagnostics.failure == reason
    assert result.blocks == ()
    assert result.diagnostics.output_characters == 0


def test_long_paragraph_preserves_offsets_and_reconstructs_normalized_text() -> None:
    text = "🚀" * 4000 + " " + "Revenue $1,200.20 " * 500 + "End"
    result = extract_html(("<p>" + text + "</p><p>Next</p>").encode())
    assert result.status == "SUCCESS"
    *parts, following = result.blocks
    assert len(parts) >= 3
    assert not parts[0].continues_paragraph and not following.continues_paragraph
    assert all(b.continues_paragraph for b in parts[1:])
    assert " ".join(b.text for b in parts) == text
    assert parts[0].end_character == 4000
    assert following.start_character == len(text) + 1
    for block in parts:
        assert 0 < len(block.text) <= 4000
        assert text[block.start_character : block.end_character] == block.text


@pytest.mark.parametrize(
    "html",
    [
        "<table><tr><td>" + "x" * 4001 + "</td></tr></table>",
        "<p>before " + "x" * 4001 + "</p>",
    ],
)
def test_unbreakable_or_cell_overflow_never_returns_partial_text(html: str) -> None:
    result = extract_html(("<p>First</p>" + html).encode())
    assert result.status == "FAILED"
    assert result.diagnostics.failure == "block_characters"
    assert not result.blocks


def test_bounded_envelope_preserves_original_digest() -> None:
    source = (
        b"<DOCUMENT><TYPE>6-K\n<SEQUENCE>1\n<FILENAME>f.htm\n<TEXT>"
        b'\xef\xbb\xbf<?xml version="1.0"?><!DOCTYPE html><html><p>'
        + b"x" * 4000
        + b"</p></html></TEXT></DOCUMENT>"
    )
    result = extract_html(source)
    assert result.status == "SUCCESS"
    assert result.original_sha256 == sha256(source).hexdigest()
    assert result.blocks[0].text == "x" * 4000


def test_empty_indented_paragraph_does_not_withhold_its_neighbours() -> None:
    result = extract_html(
        b'<p>A</p><p style="font:10pt Arial; margin:0pt;text-align:center;text-indent:-0.5in">'
        b"<span>&nbsp;</span></p><p>B</p>"
    )
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert result.diagnostics.warnings == (("text_free_indent", 1),)
    assert [b.text for b in result.blocks] == ["A", "B"]
    assert not result.withheld_ordinals
    blocked = extract_html(b'<p>A</p><p style="text-indent:-0.5in;clip:rect(0,0,0,0)"></p>')
    assert blocked.status == "REVIEW_REQUIRED"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("$500<sup>1</sup> million", "$500¹ million"),
        ('2026<sup><a href="#n">1<b>2</b></a></sup>', "2026¹²"),
        ('up 10<span style="vertical-align: super">2</span>', "up 10²"),
        (
            '12<span style="VERTICAL-ALIGN:super!important;vertical-align:baseline">3</span>%',
            "12³%",
        ),
        ('12<span style="vertical-align:super;vertical-align:baseline">3</span>', "123"),
        ('12<sup style="vertical-align:baseline">3</sup>', "123"),
        ("12<sup hidden>3</sup>", "12"),
        ("$500<sup>(1)</sup>", "$500(1)"),
        ("$500<sup>1,2</sup>", "$500¹,²"),
        ("10<sup>%</sup> and m<sup>2</sup>", "10% and m²"),
        ("1<sup>0123456789</sup>", "1⁰¹²³⁴⁵⁶⁷⁸⁹"),
        ("$<span>50</span><b>0</b>.25&#185;", "$500.25¹"),
        ("<ix:nonFraction>1,234</ix:nonFraction><sup>2</sup>", "1,234²"),
        ("12<sub>3</sub>", "123"),
    ],
)
def test_raised_digits_preserve_numeric_boundaries(markup: str, expected: str) -> None:
    result = extract_html(f"<p>{markup}</p>".encode())
    assert result.status == "SUCCESS"
    assert [b.text for b in result.blocks] == [expected]


@pytest.mark.parametrize(
    "css",
    [
        "position:absolute;left:-9999px",
        "height:0;overflow:hidden",
        "font-size:0.1px",
        "position:relative;top:-40pt",
    ],
)
def test_suspicious_inline_content_is_not_published(css: str) -> None:
    result = extract_html(f'<p>Revenue $500<span style="{css}">1</span></p>'.encode())
    assert result.status == "REVIEW_REQUIRED"


def test_relative_marker_and_white_foreground() -> None:
    result = extract_html(
        b'<p>$500<span style="position:relative;top:-3.5pt">1</span></p>'
        b'<p style="color:white;background:black">After</p>'
    )
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert result.diagnostics.warnings == (("white_text", 1),)
    assert [b.text for b in result.blocks] == ["$500¹", "After"]
    assert (
        extract_html(b'<p><span style="position:relative;top:-3pt">Revenue</span></p>').status
        == "REVIEW_REQUIRED"
    )


@pytest.mark.parametrize(
    "old",
    [
        "<s>$5</s>",
        "<del>$5</del>",
        "<strike>$5</strike>",
        '<span style="text-decoration:line-through">$5</span>',
    ],
)
def test_struck_amount_never_silently_combines_with_current(old: str) -> None:
    result = extract_html(f"<p>Dividend {old} $4</p>".encode())
    assert result.status == "REVIEW_REQUIRED"
    assert ("strikethrough", 1) in result.diagnostics.css_reasons


def test_ambiguous_marker_excludes_whole_paragraph_only() -> None:
    result = extract_html(
        b'<p>Revenue<span style="position:relative;top:-3pt">unclear</span></p><p>Safe</p>'
    )
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert result.withheld_ordinals == (0,)
    assert result.diagnostics.warnings == (("withheld_css", 1),)


def test_irrelevant_classes_do_not_multiply_tiny_font_patterns() -> None:
    body = "<p>Safe</p>" + "".join(
        f'<p class="c{i}" style="font-size:0.1px">value</p>' for i in range(65)
    )
    result = extract_html(body.encode())
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert len(result.patterns) == 1 and not result.patterns_truncated
    assert result.withheld_ordinals == tuple(range(1, 66))
    assert result.diagnostics.warnings == (("withheld_css", 65),)


def test_pattern_keys_respect_effective_position_and_ancestor_layout() -> None:
    body = b"""<p>safe</p>
        <p style="position:absolute;left:-3pt;color:red">a</p>
        <p style="LEFT:-3.00PT!important;left:-8px;position: ABSOLUTE;color:blue">b</p>
        <p style="left:-3pt;position:absolute;left:-8px">c</p>
        <div style="width:60px"><p style="left:-3pt;position:absolute">d</p></div>"""
    result = extract_html(body)
    assert sorted(group for _, group in result.patterns) == [(1, 2), (3,), (4,)]
    assert result.withheld_ordinals == (1, 2, 3, 4)


@pytest.mark.parametrize(
    "style",
    [
        "vertical-align:super",
        "position:absolute",
        "text-decoration:line-through",
        "height:0;overflow:hidden",
    ],
)
def test_nonlocal_effect_cannot_be_released_as_a_local_pattern(style: str) -> None:
    result = extract_html(f"<style>.x{{{style}}}</style><p>Safe</p><p class=x>1</p>".encode())
    assert result.status == "REVIEW_REQUIRED"
    assert result.diagnostics.warnings == (("stylesheet", 1),)


@pytest.mark.parametrize(
    "text,marker",
    [
        ("Brand", "®"),
        ("Brand", "™"),
        ("Company", "©"),
        ("1", "st"),
        ("22", "nd"),
        ("3", "rd"),
        ("14", "th"),
    ],
)
def test_lifted_markers_keep_exact_blocks_and_offsets(text: str, marker: str) -> None:
    source = (
        f"<p>Before</p><p>{text}"
        f'<span style="position:relative;top:-8px"><b>{marker}</b></span> report</p><p>After</p>'
    )
    result = extract_html(source.encode())
    assert result.status == "SUCCESS" and not result.withheld_ordinals
    expected = f"{text}{marker} report"
    assert [b.text for b in result.blocks] == ["Before", expected, "After"]
    block = result.blocks[1]
    assert (block.start_character, block.end_character) == (7, 7 + len(expected))
    assert result.blocks[2].start_character == block.end_character + 1


@pytest.mark.parametrize(
    "style",
    ["height:8px", "max-height:2pt", "overflow:hidden", "overflow-y:clip", "transform:scale(1)"],
)
def test_lifted_markers_do_not_bypass_ancestor_risk(style: str) -> None:
    result = extract_html(
        f'<p>Safe</p><div style="{style}"><p>Brand'
        '<span style="position:relative;top:-2pt">®</span></p></div>'.encode()
    )
    assert dict(result.diagnostics.css_reasons)["position"] == 1
    assert result.status == "REVIEW_REQUIRED" or result.withheld_ordinals == (1,)


@pytest.mark.parametrize(
    "prefix,marker",
    [
        ("1 ", "st"),
        ("1", " st"),
        ("A", "nd"),
        ("1", "st2"),
        ("Brand", "®1"),
        ("Brand", "1"),
        ("Brand", "*"),
    ],
)
def test_lifted_markers_require_standalone_symbol_or_adjacent_suffix(
    prefix: str, marker: str
) -> None:
    result = extract_html(
        f"<p>Safe</p><p>{prefix}"
        f'<span style="position:relative;top:-2pt">{marker}</span></p>'.encode()
    )
    assert result.withheld_ordinals == (1,)


def test_lifted_trade_mark_does_not_clear_other_cell_exclusions() -> None:
    result = extract_html(
        """<p>Safe</p><table><tr>
        <td>Brand<span style="position:relative;top:-2pt">™</span></td>
        <td>Brand<span style="position:relative;top:-2pt">©</span><s>$42</s></td>
        <td>1<span style="position:relative;top:-2pt">st</span></td>
        </tr></table>""".encode()
    )
    assert [b.text for b in result.blocks] == ["Safe", "Brand™", "Brand©$42", "1st"]
    assert result.withheld_ordinals == (2,)


def test_html_parser_pairs_reject_mixed_revisions() -> None:
    from investment_research.modules.sec.html_extraction import READABLE_PARSERS

    for minor in range(5, 13):
        version = f"sec-text-v3.{minor}/selectolax-1.0.2"
        assert [p for r, p in READABLE_PARSERS if r == version.replace("/", ":")] == [version]


def test_empty_indented_div_only_warns_and_preserves_local_exclusions() -> None:
    result = extract_html(
        b'<p>A</p><div style="text-indent:-9pt"><span>&nbsp;</span></div>'
        b'<div style="text-indent:-9pt;padding-left:1pt"><br></div>'
        b'<div style="text-indent:-9pt"><span>ambiguous</span></div><p>B</p>'
    )
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert dict(result.diagnostics.warnings) == {"text_free_indent": 2, "withheld_indent": 1}
    assert [b.text for b in result.blocks] == ["A", "ambiguous", "B"]
    assert result.withheld_ordinals == (1,)


@pytest.mark.parametrize(
    "markup",
    [
        b'<div style="text-indent:-9pt;clip:rect(0,0,0,0)"></div>',
        b'<div style="text-indent:-9pt"><span style="filter:blur(1px)"></span></div>',
        b'<table><tr><td>A<div style="text-indent:-9pt"></div>B</td></tr></table>',
        b'<div style="font-size:0.1px"></div>',
        b'<span style="transform:rotate(30deg)">42</span>',
    ],
)
def test_div_exception_cannot_bypass_other_review_causes(markup: bytes) -> None:
    assert extract_html(b"<p>News</p>" + markup).status == "REVIEW_REQUIRED"


def grids(markup: bytes) -> dict[str, tuple[int, int, int] | None]:
    return {block.text: block.grid for block in extract_html(markup).blocks}


def test_cells_keep_their_displayed_columns_and_row_spans() -> None:
    assert grids(
        b"<p>Text</p><table><tr><td rowspan=2>A</td><td colspan=3>B</td><td>C</td></tr>"
        b"<tr><td>D</td><td></td><td>E</td><td>F</td></tr><tr><td>G</td></tr></table>"
    ) == {
        "Text": None,
        "A": (1, 2, 2),
        "B": (2, 5, 1),
        "C": (5, 6, 1),
        "D": (2, 3, 1),
        "E": (4, 5, 1),
        "F": (5, 6, 1),
        "G": (1, 2, 1),
    }


def test_hidden_cells_take_no_displayed_column() -> None:
    found = grids(b"<table><tr><td>A</td><td style='display:none'>X</td><td>B</td></tr></table>")
    assert found == {"A": (1, 2, 1), "B": (2, 3, 1)}


@pytest.mark.parametrize(
    "rows",
    [
        # A wide cell runs into a column that an earlier row still occupies.
        b"<tr><td>A</td><td rowspan=2>B</td></tr><tr><td colspan=2>C</td></tr>",
        # A row span is longer than its table.
        b"<tr><td rowspan=3>A</td><td>B</td></tr><tr><td>C</td></tr>",
    ],
)
def test_uncertain_layout_keeps_the_text_but_no_columns(rows: bytes) -> None:
    found = grids(b"<table>" + rows + b"</table><table><tr><td>Other</td></tr></table>")
    assert found == {"A": None, "B": None, "C": None, "Other": (1, 2, 1)}
