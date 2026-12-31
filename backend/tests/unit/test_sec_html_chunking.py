"""Exact character coordinates and segmentation for SEC HTML chunks."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.sec_chunks import _verify
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.html_chunking import build_html_chunks
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    PublishedHtmlBlock,
)
from investment_research.modules.processing.persistence import ChunkRow, ChunkSetRow
from investment_research.modules.sec.sources import SecSourceUnavailableError

SCOPE, RUN, VERSION = uuid4(), uuid4(), uuid4()


def make(
    i: int, text: str, *, column: int = 0, row: int = 1, continuation: bool = False
) -> PublishedHtmlBlock:
    block = StructureBlock(
        id=uuid4(),
        workspace_id=SCOPE,
        processing_run_id=RUN,
        document_version_id=VERSION,
        source_locator_kind=SourceLocatorKind.HTML_BLOCK,
        page_number=None,
        block_type=StructureBlockType.TABLE if column else StructureBlockType.PARAGRAPH,
        ordinal=i,
        text=text,
        start_character=0,
        end_character=len(text),
        created_at=datetime.now(UTC),
    )
    return PublishedHtmlBlock(block, (1, row, column) if column else None, continuation)


def test_exact_ranges_and_separator_exclusion() -> None:
    group = (
        make(0, "📈 & 12%"),
        make(1, "📈 & 12%"),
        make(2, "next", continuation=True),
        make(3, "$3", column=1),
        make(4, "\u22125", column=2),
        make(5, "12%", column=1, row=2),
    )
    source = HtmlProcessingInput((group, (make(7, "after"),)), (6,), 0)
    chunks = build_html_chunks(source)
    assert chunks == build_html_chunks(source)
    assert [c.text for c in chunks] == ["📈 & 12%\n📈 & 12% next", "$3\t\u22125\n12%", "after"]
    assert [(m.start, m.end) for m in chunks[0].members] == [(0, 7), (8, 15), (16, 20)]
    for item, (chunk, m) in zip(
        (*group, *source.segments[1]), ((c, m) for c in chunks for m in c.members), strict=True
    ):
        assert item.block.id == m.block_id
        assert chunk.text[m.start : m.end] == item.block.text


def test_whole_row_and_limit_overflow() -> None:
    blocks = (
        make(0, "a" * 4000),
        make(1, "b" * 999),
        make(2, "c" * 1000),
        make(3, "x", column=1),
        *(make(i + 4, "z", column=i + 1, row=2) for i in range(65)),
    )
    chunks = build_html_chunks(HtmlProcessingInput((blocks,), (), 0))
    assert [len(c.members) for c in chunks] == [1, 2, 1, 64, 1]
    assert [len(c.text) for c in chunks] == [4000, 2000, 1, 127, 1]


def test_reject_gap_inside_segment() -> None:
    with pytest.raises(ValueError):
        build_html_chunks(HtmlProcessingInput(((make(0, "A"), make(2, "B")),), (1,), 0))


@pytest.mark.parametrize("corruption", ["anchor", "order", "offset", "text"])
def test_replay_rejects_misbound_identical_text(corruption: str) -> None:
    a, b = make(0, "same"), make(1, "same")
    plans = build_html_chunks(HtmlProcessingInput(((a, b),), (), 0))
    db = Mock(spec=Session)
    batch = ChunkSetRow(id=uuid4(), workspace_id=SCOPE)
    chunk = ChunkRow(id=uuid4(), ordinal=0, text="same\nsame", structure_block_id=a.block.id)
    db.scalars.return_value.all.return_value = [chunk]
    members = [(chunk.id, 0, a.block.id, 0, 4), (chunk.id, 1, b.block.id, 5, 9)]
    db.execute.return_value.all.return_value = members
    _verify(db, batch, plans)
    if corruption == "anchor":
        chunk.structure_block_id = b.block.id
    elif corruption == "order":
        members[:] = [(chunk.id, 0, b.block.id, 0, 4), (chunk.id, 1, a.block.id, 5, 9)]
    elif corruption == "offset":
        members[1] = (chunk.id, 1, b.block.id, 4, 8)
    else:
        chunk.text = "same same"
    with pytest.raises(SecSourceUnavailableError):
        _verify(db, batch, plans)


def test_standard_sections_preserve_outlook_and_break_chunks() -> None:
    texts = [
        "We expect to open a second site in October.",
        "About TeraWulf",
        "TeraWulf develops infrastructure and operates the Lake Mariner campus.",
        "Forward-Looking Statements",
        "This press release contains forward-looking statements within the meaning of the Act.",
        "2",
        "Actual results may differ materially from those expressed.",
        "Investors: investors@example.com",
        "Media: media@example.com",
        "We expect revenue of $500 million next year.",
    ]
    blocks = tuple(make(i, text) for i, text in enumerate(texts))
    source = HtmlProcessingInput((blocks,), (), 0)
    chunks = build_html_chunks(source)
    assert [c.text for c in chunks] == [texts[0], texts[-1]]
    assert [c.members[0].block_id for c in chunks] == [blocks[0].block.id, blocks[-1].block.id]


def test_old_profile_keeps_exact_layout_and_new_profile_respects_gaps() -> None:
    from investment_research.modules.processing.html_chunking import LEGACY_HTML_CHUNK_CONFIG

    group = (make(0, "News"), make(1, "About Example"), make(2, "Example develops systems."))
    source = HtmlProcessingInput((group,), (), 0)
    assert build_html_chunks(source)[0].text == "News"
    old = build_html_chunks(source, config=LEGACY_HTML_CHUNK_CONFIG)
    assert old[0].text == "News\nAbout Example\nExample develops systems."
    broken = HtmlProcessingInput((group[:2], (make(3, group[2].block.text),)), (2,), 0)
    assert len(build_html_chunks(broken)) == 2
    assert build_html_chunks(broken)[0].text == "News\nAbout Example"


def test_do_not_suppress_outlook_tables_or_unrelated_headers() -> None:
    group = (
        make(0, "Forward-Looking Statements"),
        make(1, "We expect to grow despite risks and uncertainties."),
        make(2, "About the transaction"),
        make(3, "The board approved the proposed terms."),
        make(4, "Media: media@example.org", column=1),
    )
    chunks = build_html_chunks(HtmlProcessingInput((group,), (), 0))
    assert [m.block_id for c in chunks for m in c.members] == [b.block.id for b in group]


def test_document_sections_are_versioned_and_keep_substantive_text() -> None:
    texts = [
        "About Example",
        "Example develops systems.",
        "Investor Relations: ir@example.com",
        "This quarterly report contains forward-looking statements within the meaning of the Act.",
        "Forward-Looking Statements",
        "Revenue is expected to reach $100 million despite risks and uncertainties.",
        "About the offering",
        "The company is selling shares.",
        *(["Operations"] * 70),
    ]
    blocks = tuple(make(i, text) for i, text in enumerate(texts))
    source = HtmlProcessingInput((blocks,), (), 0)
    for config, first in [("sec-html-2000-64-v2", 0), ("sec-html-2000-64-v3", 4)]:
        members = [m.block_id for c in build_html_chunks(source, config=config) for m in c.members]
        assert members == [item.block.id for item in blocks[first:]]


def test_complete_paragraph_protects_forecasts_and_preserves_page_boundaries() -> None:
    from investment_research.modules.processing.html_sections import SectionBlock, document_sections

    blocks = [
        SectionBlock(0, "About Example", "HEADING", False),
        SectionBlock(1, "Example provides hosting.", "PARAGRAPH", False),
        SectionBlock(2, "We expect growth.", "PARAGRAPH", True),
        SectionBlock(3, "Forward-Looking Statements", "HEADING", False),
        SectionBlock(
            4,
            "This release contains forward-looking statements within the meaning",
            "PARAGRAPH",
            False,
        ),
        SectionBlock(
            5,
            "of the Act, identified by words such as “outlook” and “anticipate”.",
            "PARAGRAPH",
            True,
        ),
        SectionBlock(6, "2", "PARAGRAPH", False),
        SectionBlock(7, "Actual results may differ materially.", "PARAGRAPH", False),
        SectionBlock(8, "Investor Relations", "PARAGRAPH", False),
        SectionBlock(10, "ir@example.com", "PARAGRAPH", False),
        SectionBlock(11, "Media: media@example.com", "TABLE", False),
    ]
    assert document_sections(blocks) == dict.fromkeys(range(3, 8), "disclaimer")


@pytest.mark.parametrize(
    ("config", "key"),
    [
        ("sec-html-2000-64-v3", "section_v3"),
        ("sec-html-2000-64-v4", "section_v4"),
        ("sec-html-2000-64-v5", "section_v5"),
        ("sec-html-2000-64-v6", "section_v6"),
    ],
)
def test_published_labels_bind_reader_and_search_to_the_same_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    config: str,
    key: str,
) -> None:
    from hashlib import sha256

    from investment_research.infrastructure.database.sec_extraction import (
        ExtractionSummary,
        _publish,
    )
    from investment_research.infrastructure.evidence import sec_reading
    from investment_research.infrastructure.parsing.sec_html import extract_original
    from investment_research.modules.processing.html_publication import prepare_html_input
    from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest
    from investment_research.modules.sec.html_transfer import MAX_HTML

    raw = (
        b"<html><body><p>News</p><p>About Example</p><p>Example develops chips.</p>"
        + b"<p>Details</p>" * 70
        + b"</body></html>"
    )
    checksum = sha256(raw).hexdigest()
    request = ExtractRequest.create(len(raw), checksum, MAX_HTML, 2000000)
    result = ExtractionResult.checked(extract_original(raw, request), request)
    original = Mock(workspace_id=SCOPE, document_version_id=VERSION, checksum_sha256=checksum)
    db = Mock(spec=Session)
    if key in ("section_v5", "section_v6"):
        with pytest.raises(SecSourceUnavailableError):
            _publish(db, original, RUN, result, config)
        summary = _publish(db, original, RUN, result, config, reviewed={1: "about", 2: "about"})
    else:
        summary = _publish(db, original, RUN, result, config)
    *rows, record = [call.args[0] for call in db.add.call_args_list]
    source = prepare_html_input(
        workspace_id=SCOPE,
        version_id=VERSION,
        run_id=RUN,
        diagnostics=result.diagnostics,
        manifest=record.block_manifest,
        blocks=[StructureBlock.model_validate(row, from_attributes=True) for row in rows],
    )
    keep_about = key in ("section_v5", "section_v6")
    assert source and source.standard_ordinals == (frozenset() if keep_about else frozenset({1, 2}))
    packed = [chunk.text for chunk in build_html_chunks(source, config=config)]
    if keep_about:
        assert "\n".join(packed) == "\n".join(row.text for row in rows)
    else:
        assert packed == [
            "News",
            "\n".join(["Details"] * 64),
            "\n".join(["Details"] * 6),
        ]
    monkeypatch.setattr(sec_reading, "PAGE_SIZE", 2)
    db.scalars.return_value = rows[2:4]
    page = sec_reading.read_page(db, record, summary, None, anchor=2)
    assert page.standard_ordinals == (set() if keep_about else {2})
    assert page.blocks[0].text == "Example develops chips."
    other = "section_v3" if key == "section_v4" else "section_v4"
    with pytest.raises(ValueError, match="mismatched"):
        build_html_chunks(source, config="sec-html-2000-64-" + other[-2:])
    record.block_manifest[2][other] = None
    with pytest.raises(SecSourceUnavailableError):
        ExtractionSummary.from_record(record)
    del record.block_manifest[2][other]
    del record.block_manifest[2][key]
    with pytest.raises(SecSourceUnavailableError):
        ExtractionSummary.from_record(record)


def test_v4_legal_glossary_and_about_do_not_leak_into_search() -> None:
    texts = [
        "Management expects expansion next year.",
        "About TeraWulf TeraWulf develops infrastructure and operates data centers.",
        "Forward-Looking Statements",
        "This press release contains forward-looking statements within the meaning of the "
        "Private Securities Litigation Reform Act. Such statements concern anticipated future "
        "events and the anticipated use of proceeds. Examples include “anticipate,” “outlook,” "
        "“forecast,” “predict,” and “will.” Risks include (5) failure to obtain",
        "2",
        "adequate financing. (6) Investors should not place undue reliance on these statements.",
        "Investors: investors@example.com",
        "Media: media@example.com",
        "Page 3 of 3",
        "We expect to open a second site in October.",
    ]
    blocks = tuple(make(i, t) for i, t in enumerate(texts))
    source = HtmlProcessingInput((blocks,), (), 0)
    old = build_html_chunks(source, config="sec-html-2000-64-v3")
    assert texts[3] in old[0].text
    assert [c.text for c in build_html_chunks(source)] == [texts[0], texts[-1]]


@pytest.mark.parametrize(
    "text",
    [
        "We expect growth despite risks and uncertainties.",
        "This release contains forward-looking statements within the meaning of the Act. "
        "Revenue is expected to reach $100 million.",
        "Actual results may differ. The company plans to enter Europe.",
        "Actual results may differ. Management anticipates strong demand.",
        "Actual results may differ. We will double capacity.",
        "Actual results may differ. We predict strong demand.",
        "About the transaction: The company is selling shares.",
        "About our business: We are expanding.",
        "About Example Example reports quarterly revenue of $30 million.",
        "About Example Example operates 12 sites and expects growth.",
        "About Example Example is on track to open a new plant.",
        "About Example Example is targeting a new market.",
        "Investor relations strategy is changing.",
        "Copyright litigation remains a material risk.",
        "2026",
    ],
)
def test_v4_preserves_substantive_text(text: str) -> None:
    blocks = (make(0, "Forward-Looking Statements"), make(1, text))
    assert (
        build_html_chunks(HtmlProcessingInput((blocks,), (), 0))[0].text
        == "Forward-Looking Statements\n" + text
    )


def test_v4_separate_about_and_contact_footer() -> None:
    texts = [
        "Quarterly release",
        "About TeraWulf",
        "TeraWulf develops, owns and operates infrastructure.",
        "Cautionary Statement Regarding Forward-Looking Statements",
        "This release contains forward-looking statements within the meaning of the Act. "
        "Examples include “expect,” “anticipate,” and “outlook,” among other words.",
        "Media inquiries:",
        "media@example.com",
        "Investor Relations Contact: ir@example.com",
        "© 2026 TeraWulf Inc. All rights reserved.",
        "3",
    ]
    blocks = tuple(make(i, t) for i, t in enumerate(texts))
    assert [c.text for c in build_html_chunks(HtmlProcessingInput((blocks,), (), 0))] == [texts[0]]


def test_v4_does_not_cross_gaps_tables_or_classify_part_of_a_forecast() -> None:
    from investment_research.modules.processing.html_sections import SectionBlock
    from investment_research.modules.processing.html_sections_v4 import classify_sections

    blocks = [
        SectionBlock(0, "About Example", "HEADING", False),
        SectionBlock(2, "Example develops software.", "PARAGRAPH", False),
        SectionBlock(3, "Press inquiries: press@example.com", "TABLE", False),
        SectionBlock(4, "Safe Harbor Statement", "HEADING", False),
        SectionBlock(5, "Actual results may differ.", "PARAGRAPH", False),
        SectionBlock(6, "Management expects a recovery.", "PARAGRAPH", True),
        SectionBlock(7, "About Example", "PARAGRAPH", False),
        SectionBlock(8, "Example operates data centers.", "PARAGRAPH", False),
        SectionBlock(9, "We expect to add capacity next year.", "PARAGRAPH", True),
        SectionBlock(10, "Media", "PARAGRAPH", False),
        SectionBlock(12, "media@example.com", "PARAGRAPH", False),
    ]
    assert classify_sections(blocks) == {}
