"""Member-local quote fidelity, independent of provider judgments and PostgreSQL."""

from hashlib import sha256
from uuid import uuid4

import pytest

from investment_research.infrastructure.evidence.sec_members import _bind_html
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.html_chunking import build_html_chunks
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    PublishedHtmlBlock,
)
from investment_research.modules.processing.persistence import ChunkSourceRangeRow
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitError,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.research.member_citations import (
    BoundCandidate,
    build_member_catalog,
)
from investment_research.modules.sec.persistence import SecHtmlExtractionRow
from tests.unit.test_sec_html_chunking import RUN, SCOPE, VERSION, make


def candidate(*items: PublishedHtmlBlock, corruption: str = "") -> BoundCandidate:
    (chunk,) = build_html_chunks(HtmlProcessingInput((items,), (), 0))
    source = CanonicalCandidateSource(
        retrieval_candidate_id=uuid4(),
        chunk_id=uuid4(),
        document_id=uuid4(),
        document_version_id=VERSION,
        structure_block_id=items[0].block.id,
        source_locator_kind=SourceLocatorKind.HTML_BLOCK,
        text=chunk.text,
    )
    record = SecHtmlExtractionRow(
        processing_run_id=RUN, document_version_id=VERSION, original_sha256="a" * 64
    )
    manifest: dict[int, dict[str, object]] = {}
    rows = []
    for i, (item, m) in enumerate(zip(items, chunk.members, strict=True)):
        block = item.block
        manifest[block.ordinal] = dict(
            id=str(block.id),
            ordinal=block.ordinal,
            digest=sha256(block.text.encode()).hexdigest(),
            cell=list(item.cell) if item.cell else None,
            continues_paragraph=item.continues_paragraph,
        )
        rows.append((ChunkSourceRangeRow(ordinal=i, chunk_start=m.start, chunk_end=m.end), block))
    if corruption == "withheld":
        del manifest[1]
    elif corruption == "identity":
        manifest[1]["id"] = str(items[0].block.id)
    elif corruption == "digest":
        manifest[1]["digest"] = "0" * 64
    elif corruption == "run":
        record.processing_run_id = uuid4()
    elif corruption == "separator":
        manifest[1]["continues_paragraph"] = True
    return _bind_html(source, rows, record, manifest)


def test_same_words_and_unicode_have_distinct_local_coordinates() -> None:
    text = "📈 & \u221212%"
    a, b = make(0, text), make(1, text)
    source = candidate(a, b)
    catalog = build_member_catalog(SCOPE, uuid4(), uuid4(), (source,))
    first, second = catalog.units
    assert first.id != second.id
    left, right = catalog.resolve((first.id, second.id))
    assert left.structure_block_id == a.block.id and right.structure_block_id == b.block.id
    assert left.start_character == right.start_character == 0
    assert left.end_character == right.end_character == len(text)
    start = len(text) + 1 + 4
    quote = UnvalidatedEvidenceReference(
        retrieval_candidate_id=source.source.retrieval_candidate_id,
        start_character=start,
        end_character=start + 4,
        exact_text="\u221212%",
    )
    replay = source.replay(quote)
    assert (replay.structure_block_id, replay.start_character, replay.end_character) == (
        b.block.id,
        4,
        8,
    )
    assert replay.text_sha256 == sha256("\u221212%".encode()).hexdigest()
    for change in (
        {"exact_text": "-12%"},
        {"retrieval_candidate_id": uuid4()},
        {"start_character": start + 1},
        {"end_character": start + 5},
    ):
        with pytest.raises(CitableUnitError):
            source.replay(quote.model_copy(update=change))
    for ids in ((uuid4(),), (first.id, first.id), ()):
        with pytest.raises(CitableUnitError):
            catalog.resolve(ids)


@pytest.mark.parametrize("separator", ["\t", "\n", " "])
def test_never_join_cells_paragraphs_or_continuations(separator: str) -> None:
    source = candidate(
        make(0, "Alpha", column=1 if separator == "\t" else 0),
        make(1, "Beta", column=2 if separator == "\t" else 0, continuation=separator == " "),
    )
    assert source.source.text == "Alpha" + separator + "Beta"
    for start, end in ((4, 7), (0, 6), (5, 9)):
        with pytest.raises(CitableUnitError):
            source.replay(
                UnvalidatedEvidenceReference(
                    retrieval_candidate_id=source.source.retrieval_candidate_id,
                    start_character=start,
                    end_character=end,
                    exact_text=source.source.text[start:end],
                )
            )


@pytest.mark.parametrize("corruption", ["identity", "digest", "run", "separator", "withheld"])
def test_manifest_mismatch_fails_even_for_identical_text(corruption: str) -> None:
    with pytest.raises(ValueError):
        candidate(make(0, "same"), make(1, "same"), corruption=corruption)


def test_unit_limit_keeps_whole_candidates_only() -> None:
    small = candidate(make(0, "Retained."))
    large = candidate(make(1, "Word. " * 255 + "Word."))
    catalog = build_member_catalog(SCOPE, uuid4(), uuid4(), (small, large))
    assert catalog.reduced_coverage and catalog.candidates == (small,) and len(catalog.units) == 1
    with pytest.raises(CitableUnitLimitError):
        build_member_catalog(
            SCOPE, uuid4(), uuid4(), (candidate(make(0, "Word. " * 256 + "Word.")),)
        )
