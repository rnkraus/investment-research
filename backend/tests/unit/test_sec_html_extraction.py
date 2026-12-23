"""Offline v3 extraction, independent worker validation and framing."""

from hashlib import sha256
from time import monotonic
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from investment_research.infrastructure.parsing import client as transport
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_REQUEST_METADATA_HEADER as HEADER,
)
from investment_research.infrastructure.parsing.http_protocol import (
    PARSER_V3_HTTP_PATH,
)
from investment_research.infrastructure.parsing.sec_html import extract_original
from investment_research.modules.processing.ports import ParserProtocolError
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
from investment_research.parser_app import create_parser_app
from tests.unit.test_parser_app import make_settings

BODY = (
    "<html><body><h2>Q2</h2><p>📊 &amp; $<span>50</span></p>"
    "<table><tr><td></td><td>12%</td><td>\u22122</td></tr></table></body></html>"
).encode()


def request_for(body: bytes, characters: int = 2000000) -> ExtractRequest:
    return ExtractRequest.create(len(body), sha256(body).hexdigest(), len(body), characters)


def test_withhold_whole_paragraph_and_cell_without_retargeting_offsets() -> None:
    body = (
        b"<p>Before</p><div style='text-indent:-9pt'>"
        + b"word " * 900
        + b"</div><table><tr><td>first<img src='x'><div style='text-indent:-1pt'>second</div></td>"
        b"<td>safe</td></tr></table><p>After</p>"
    )
    request = request_for(body)
    parsed = ExtractionResult.checked(extract_original(body, request), request)
    assert parsed.status == "SUCCESS_WITH_WARNINGS"
    assert parsed.diagnostics.withheld_ordinals == [1, 2, 3, 4]
    assert [(b.ordinal, b.text) for b in parsed.publishable_blocks] == [
        (0, "Before"),
        (5, "safe"),
        (6, "After"),
    ]
    assert parsed.publishable_blocks[1].start_character > 4500
    for bad in ([], [1, 3, 4], [1, 2, 4], [1, 1], [2, 1], [7], list(range(7))):
        data = parsed.model_dump()
        data["diagnostics"]["withheld_ordinals"] = bad
        with pytest.raises(ValueError):
            ExtractionResult.model_validate(data)


def test_empty_indented_cell_keeps_following_cell_at_its_original_position() -> None:
    source = b"<table><tr><td style='text-indent:-27pt'>&nbsp;</td><td>12%</td></tr></table>"
    request = request_for(source)
    parsed = ExtractionResult.checked(extract_original(source, request), request)
    assert parsed.diagnostics.warnings == {"text_free_indent": 1}
    assert not parsed.diagnostics.withheld_ordinals
    assert [b.cell for b in parsed.publishable_blocks] == [[1, 1, 2]]


def test_unicode_cells_and_private_endpoint() -> None:
    request = request_for(BODY)
    with TestClient(create_parser_app(make_settings())) as client:
        headers = {"content-type": "text/html", HEADER: request.model_dump_json()}
        result = client.post(PARSER_V3_HTTP_PATH, headers=headers, content=BODY)
        assert result.status_code == 200
        parsed = ExtractionResult.checked(result.content, request)
        assert [b.text for b in parsed.blocks] == ["Q2", "📊 & $50", "12%", "\u22122"]
        assert [b.cell for b in parsed.blocks] == [None, None, [1, 1, 2], [1, 1, 3]]
        assert [b.start_character for b in parsed.blocks] == [0, 3, 11, 15]
        assert parsed.status == "SUCCESS"
        assert (
            client.post(PARSER_V3_HTTP_PATH, headers=headers, content=BODY.lower()).status_code
            == 422
        )
        headers[HEADER] = headers[HEADER].replace("{", '{"operation":"extract",', 1)
        assert client.post(PARSER_V3_HTTP_PATH, headers=headers, content=BODY).status_code == 400


def test_continuations_and_wire_bound() -> None:
    paragraph = "one " * 1000 + "two"
    body = f"<html><body><p>{paragraph}</p></body></html>".encode()
    request = request_for(body, len(paragraph))
    parsed = ExtractionResult.checked(extract_original(body, request), request)
    assert [b.continues_paragraph for b in parsed.blocks] == [False, True]
    assert " ".join(b.text for b in parsed.blocks) == paragraph
    with pytest.raises(ValueError):
        ExtractionResult.checked(b"x" * (request.response_limit + 1), request)
    with pytest.raises(ValueError):
        extract_original(body, request_for(body, len(paragraph) - 1))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("digest", "a" * 64),
        ("ordinal", 1),
        ("start_character", 1),
        ("end_character", 12),
        ("continues_paragraph", True),
        ("cell", [1, 1, 1]),
        ("text", "Q3"),
        ("kind", "TABLE"),
    ],
)
def test_bad_block(key: str, value: object) -> None:
    request = request_for(BODY)
    data = ExtractionResult.checked(extract_original(BODY, request), request).model_dump()
    data["blocks"][0][key] = value
    with pytest.raises(ValueError):
        ExtractionResult.model_validate(data)


@pytest.mark.parametrize(
    "key", ["output_characters", "output_blocks", "input_bytes", "included_nodes"]
)
def test_bad_diagnostics(key: str) -> None:
    request = request_for(BODY)
    data = ExtractionResult.checked(extract_original(BODY, request), request).model_dump()
    data["diagnostics"][key] += 1
    with pytest.raises(ValueError):
        ExtractionResult.model_validate(data)


@pytest.mark.parametrize(
    "attack", ["table", "row", "column", "omissions", "nodes", "omitted_status"]
)
def test_impossible_coverage_or_coordinates(attack: str) -> None:
    request = request_for(BODY)
    data = ExtractionResult.checked(extract_original(BODY, request), request).model_dump()
    diagnostics = data["diagnostics"]
    if attack in {"table", "row", "column"}:
        data["blocks"][-1]["cell"][("table", "row", "column").index(attack)] = 100
    elif attack == "nodes":
        diagnostics["nodes"] = diagnostics["text_nodes"]
    else:
        diagnostics["warnings"]["image_omitted"] = 1
        if attack == "omissions":
            data["status"] = "SUCCESS_WITH_WARNINGS"
            diagnostics["warnings"]["image_omitted"] = diagnostics["nodes"]
    with pytest.raises(ValueError):
        ExtractionResult.model_validate(data)


def test_cell_fragments_and_empty_positions_are_preserved() -> None:
    body = (
        b"<html><body><table><tr><td></td><td>12<img src='chart.jpg'>"
        b"34</td></tr></table></body></html>"
    )
    request = request_for(body)
    result = ExtractionResult.checked(extract_original(body, request), request)
    assert result.status == "SUCCESS_WITH_WARNINGS"
    assert result.diagnostics.warnings == {"image_omitted": 1}
    assert [(b.cell, b.text) for b in result.blocks] == [([1, 1, 2], "12"), ([1, 1, 2], "34")]


def test_review_diagnostics_and_stale_worker_response(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'<html><body><p style="transform:rotate(30deg)">Check me</p></body></html>'
    request = request_for(body)
    raw = extract_original(body, request)
    parsed = ExtractionResult.checked(raw, request)
    assert parsed.status == "REVIEW_REQUIRED"
    with pytest.raises(ValueError):
        ExtractionResult.checked(raw.replace(b"REVIEW_REQUIRED", b"SUCCESS_WITH_WARNINGS"), request)
    connection = MagicMock()
    monkeypatch.setattr(transport, "HTTPConnection", MagicMock(return_value=connection))
    response = connection.getresponse.return_value.__enter__.return_value
    response.chunked = False
    response.status = 200
    response.getheader.side_effect = lambda name, default=None: {
        "Content-Length": str(len(raw)),
        "Content-Type": "application/json",
    }.get(name, default)
    response.read.return_value = raw
    client = transport.HttpDocumentParser("http://parser", "pdf", "config", 30, 1024)
    assert client.extract(body, request, deadline=monotonic() + 10) == parsed
    with pytest.raises(ParserProtocolError):
        client.extract(BODY, request_for(BODY), deadline=monotonic() + 10)


def test_superscripts_are_canonical_before_hashing_and_offsets() -> None:
    body = (
        "<p>📊 $500<sup>1</sup></p><table><tr>"
        '<td>1,234<span style="vertical-align:super">2</span></td>'
        '<td style="vertical-align:super">56</td></tr></table><p>After</p>'
    ).encode()
    request = request_for(body)
    parsed = ExtractionResult.checked(extract_original(body, request), request)
    assert parsed.status == "SUCCESS"
    expected = ["📊 $500¹", "1,234²", "56", "After"]
    canonical = "\n".join(expected)
    assert [b.text for b in parsed.blocks] == expected
    assert parsed.blocks[1].cell == [1, 1, 1]
    for b in parsed.blocks:
        assert canonical[b.start_character : b.end_character] == b.text
        assert b.digest == sha256(b.text.encode()).hexdigest()


@pytest.mark.parametrize(
    ("start", "end"), [("<table><tr><td>", "</td></tr></table>"), ("<ul><li>", "</li></ul>")]
)
def test_long_unit_survives_wire(start: str, end: str) -> None:
    text = "ab " * 1600 + "end"
    body = f"<html><body>{start}{text}{end}</body></html>".encode()
    request = request_for(body, len(text))
    parsed = ExtractionResult.checked(extract_original(body, request), request)
    assert [b.continues_paragraph for b in parsed.blocks] == [False, True]
    assert parsed.blocks[0].cell == parsed.blocks[1].cell
    assert " ".join(b.text for b in parsed.blocks) == text


def test_local_pattern_groups_include_parent_and_cover_entire_cells() -> None:
    bad = '<span style="font-size:0.1px">1</span>'
    body = (
        f"<html><body><p>safe</p><p>$500{bad}</p><p>$200{bad}</p>"
        f'<p style="color:red">$300{bad}</p>'
        f"<table><tr><td>before<img>{bad} after</td></tr></table></body></html>"
    ).encode()
    request = request_for(body, 20000)
    parsed = ExtractionResult.checked(extract_original(body, request), request)
    assert [b.text for b in parsed.publishable_blocks] == ["safe"]
    assert sorted(parsed.diagnostics.patterns.values()) == [[1, 2], [3], [4, 5]]
    data = parsed.model_dump()
    data["diagnostics"]["patterns"] = {"0" * 64: [0]}
    with pytest.raises(ValueError):
        ExtractionResult.model_validate(data)


@pytest.mark.parametrize("count", [64, 65, 90])
def test_pattern_overflow_preserves_every_exclusion(count: int) -> None:
    suspect = "".join(
        f'<p style="position:absolute;left:-{i}pt">value</p>' for i in range(1, count + 1)
    )
    body = f"<html><body><p>safe</p>{suspect}<p>after</p></body></html>".encode()
    request = request_for(body, 20000)
    result = ExtractionResult.checked(extract_original(body, request), request)
    assert [b.text for b in result.publishable_blocks] == ["safe", "after"]
    assert result.diagnostics.withheld_ordinals == list(range(1, count + 1))
    assert len(result.diagnostics.patterns) == 64
    assert result.diagnostics.patterns_truncated == (count > 64)
    tampered = result.model_dump()
    tampered["diagnostics"]["patterns"]["0" * 64] = [0]
    with pytest.raises(ValueError):
        ExtractionResult.model_validate(tampered)
    if count > 64:
        tampered = result.model_dump()
        tampered["diagnostics"]["patterns_truncated"] = False
        with pytest.raises(ValueError):
            ExtractionResult.model_validate(tampered)
    for extra in ("", "<style>p{display:none}</style><p>safe</p>"):
        invalid = f"<html><body>{suspect}{extra}</body></html>".encode()
        query = request_for(invalid, 20000)
        blocked = ExtractionResult.checked(extract_original(invalid, query), query)
        assert blocked.status == "REVIEW_REQUIRED" and not blocked.publishable_blocks


def test_membership_cap_keeps_all_nested_blocks_excluded() -> None:
    suspect = '<div style="font-size:0.1px">' * 5 + "<p>x</p>" * 4001 + "</div>" * 5
    body = f"<html><body><p>safe</p>{suspect}</body></html>".encode()
    request = request_for(body, 20000)
    result = ExtractionResult.checked(extract_original(body, request), request)
    assert result.diagnostics.patterns_truncated
    assert sum(map(len, result.diagnostics.patterns.values())) == 20000
    assert result.diagnostics.withheld_ordinals == list(range(1, 4002))
    assert [b.text for b in result.publishable_blocks] == ["safe"]
