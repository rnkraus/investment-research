"""Cross-format layout invariants independent of publication and indexing."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.chunk_layout import LayoutBlock, pack_segments
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType

PDF = SourceLocatorKind.PDF_PAGE
TEXT = SourceLocatorKind.TEXT_PASSAGE


def item(i: int, page: int | None = None, text: str = "€📈") -> LayoutBlock:
    return LayoutBlock(
        StructureBlock(
            id=UUID(int=i + 1),
            workspace_id=UUID(int=10),
            processing_run_id=UUID(int=11),
            document_version_id=UUID(int=12),
            source_locator_kind=PDF if page else TEXT,
            page_number=page,
            block_type=StructureBlockType.PARAGRAPH,
            ordinal=i,
            text=text,
            start_character=i * 100,
            end_character=i * 100 + len(text),
            created_at=datetime.now(UTC),
        )
    )


def test_physical_pdf_pages_split_identical_text_and_preserve_source_coordinates() -> None:
    blocks = (item(0, 1), item(1, 1), item(2, 2))
    chunks = pack_segments((blocks,), locator=PDF)
    assert [chunk.text for chunk in chunks] == ["€📈\n€📈", "€📈"]
    assert [(m.start, m.end) for m in chunks[0].members] == [(0, 2), (3, 5)]
    assert [m.block_id for c in chunks for m in c.members] == [i.block.id for i in blocks]
    assert blocks[1].block.start_character == 100


def test_pasted_text_keeps_segments_and_exclusions_separate() -> None:
    chunks = pack_segments(
        ((item(0), item(1), item(2), item(3)), (item(5),)), locator=TEXT, excluded=frozenset({2})
    )
    assert [c.text for c in chunks] == ["€📈\n€📈", "€📈", "€📈"]


@pytest.mark.parametrize("key", ["workspace_id", "processing_run_id", "document_version_id", "id"])
def test_even_excluded_blocks_must_belong_to_one_source_without_duplicates(key: str) -> None:
    value = item(0).block.id if key == "id" else UUID(int=99)
    other = LayoutBlock(item(1).block.model_copy(update={key: value}))
    with pytest.raises(ValueError, match="invalid source"):
        pack_segments(((item(0), other),), locator=TEXT, excluded=frozenset({1}))


def test_reject_mixed_locators_and_reordered_segments() -> None:
    with pytest.raises(ValueError):
        pack_segments(((item(0), item(1, 1)),), locator=TEXT)
    with pytest.raises(ValueError):
        pack_segments(((item(2),), (item(1),)), locator=TEXT)
