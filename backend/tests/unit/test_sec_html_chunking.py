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


def test_published_labels_bind_reader_and_search_to_the_same_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hashlib import sha256

    from investment_research.infrastructure.database.sec_extraction import (
        ExtractionSummary,
        _publish,
    )
    from investment_research.infrastructure.evidence import sec_reading
    from investment_research.infrastructure.parsing.sec_html import extract_original
    from investment_research.modules.processing.html_chunking import HTML_CHUNK_CONFIG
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
    summary = _publish(db, original, RUN, result, HTML_CHUNK_CONFIG)
    *rows, record = [call.args[0] for call in db.add.call_args_list]
    source = prepare_html_input(
        workspace_id=SCOPE,
        version_id=VERSION,
        run_id=RUN,
        diagnostics=result.diagnostics,
        manifest=record.block_manifest,
        blocks=[StructureBlock.model_validate(row, from_attributes=True) for row in rows],
    )
    assert source and source.standard_ordinals == frozenset({1, 2})
    assert [chunk.text for chunk in build_html_chunks(source)] == [
        "News",
        "\n".join(["Details"] * 64),
        "\n".join(["Details"] * 6),
    ]
    monkeypatch.setattr(sec_reading, "PAGE_SIZE", 2)
    db.scalars.return_value = rows[2:4]
    page = sec_reading.read_page(db, record, summary, None, anchor=2)
    assert page.standard_ordinals == {2}
    assert page.blocks[0].text == "Example develops chips."
    del record.block_manifest[2]["section_v3"]
    with pytest.raises(SecSourceUnavailableError):
        ExtractionSummary.from_record(record)
