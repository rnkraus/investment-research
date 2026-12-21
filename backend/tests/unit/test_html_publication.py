"""Private handoff from a retained extraction to processing, without indexing."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from investment_research.infrastructure.parsing.sec_html import extract_original
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput,
    prepare_html_input,
)
from investment_research.modules.sec.html_extraction import ExtractionResult, ExtractRequest


def prepare(body: bytes, change: str = "") -> HtmlProcessingInput | None:
    request = ExtractRequest.create(len(body), sha256(body).hexdigest(), len(body), 2000000)
    extraction = ExtractionResult.checked(extract_original(body, request), request)
    scope, version, run = uuid4(), uuid4(), uuid4()
    blocks = []
    manifest: list[dict[str, object]] = []
    for item in extraction.publishable_blocks:
        block = StructureBlock(
            id=uuid4(),
            workspace_id=scope,
            processing_run_id=run,
            document_version_id=version,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            page_number=None,
            block_type=StructureBlockType(item.kind),
            ordinal=item.ordinal,
            text=item.text,
            start_character=item.start_character,
            end_character=item.end_character,
            created_at=datetime.now(UTC),
        )
        blocks.append(block)
        manifest.append(
            dict(
                id=str(block.id),
                ordinal=item.ordinal,
                digest=item.digest,
                cell=item.cell,
                continues_paragraph=item.continues_paragraph,
            )
        )

    if change == "missing":
        blocks.pop()
    elif change == "digest":
        manifest[0]["digest"] = "0" * 64
    elif change == "id":
        manifest[0]["id"] = str(uuid4())
    elif change == "ordinal":
        manifest[0]["ordinal"] = 1
    elif change == "gap":
        blocks[1] = blocks[1].model_copy(update={"start_character": 2, "end_character": 3})
    elif change == "continuation":
        manifest[1]["continues_paragraph"] = True
    elif change == "cell":
        manifest[-2]["cell"] = [1, 1, 3]
    elif change == "extra":
        manifest[0]["text"] = "unexpected"
    return prepare_html_input(
        workspace_id=uuid4() if change == "workspace" else scope,
        version_id=uuid4() if change == "version" else version,
        run_id=uuid4() if change == "run" else run,
        diagnostics=extraction.diagnostics,
        manifest=manifest,
        blocks=blocks,
    )


GAP = b'<div style="text-indent:-9pt">hidden</div>'
BODY = b"<p>A</p>" + GAP + b"<p>B</p><table><tr><td>12</td><td>34</td></tr></table>"


def test_withheld_ranges_preserve_boundaries_and_original_coordinates() -> None:
    result = prepare(GAP + BODY + GAP)
    assert result is not None
    assert result.withheld_ordinals == (0, 2, 6)
    assert [[item.block.ordinal for item in group] for group in result.segments] == [[1], [3, 4, 5]]
    assert result.segments[0][0].block.start_character == 7
    assert result.segments[1][-1].cell == (1, 1, 2)
    assert "hidden" not in repr(result)


def test_continuations_and_cell_fragments_keep_distinct_blocks() -> None:
    result = prepare(
        b"<p>" + b"word " * 900 + b"</p><table><tr><td>1<img src='x'>2</td></tr></table>"
    )
    assert result is not None and result.omitted_images == 1
    first, second, left, right = result.segments[0]
    assert not first.continues_paragraph and second.continues_paragraph
    assert left.cell == right.cell == (1, 1, 1)
    assert left.block.text == "1" and right.block.text == "2"


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "digest",
        "id",
        "ordinal",
        "gap",
        "continuation",
        "cell",
        "extra",
        "workspace",
        "version",
        "run",
    ],
)
def test_invalid_publication_is_rejected(change: str) -> None:
    with pytest.raises(ValueError):
        prepare(BODY, change)
