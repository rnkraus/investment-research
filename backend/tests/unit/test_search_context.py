"""Check the added search words with synthetic tables."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    PDFIUM_PROCESSING_PROFILE,
    LexicalOutput,
    ProcessingProfile,
    build_lexical_output,
    create_captured_processing_run,
)
from investment_research.modules.processing.contracts import (
    ParsedBlockV2,
    ParsedPdfDocument,
    ParsedTextDocument,
)
from investment_research.modules.processing.domain import (
    SEARCH_CONTEXT_LIMIT,
    StructureBlockType,
)
from investment_research.modules.processing.search_context import (
    build_search_contexts,
    is_table_row,
)

NOW = datetime(2031, 8, 1, tzinfo=UTC)
TITLE = "Halden-FY2031-Q2_Earnings-Release"
NAME = "Halden FY2031 Q2 Earnings Release"
HEADING = "Statements of Operations\nThree Months Ended June 30,\n2031 2030"
TABLE = f"{HEADING}\nGross sales 910 820\nOperating costs 432 401"
ROWS = "Net other items (12) 35\nTotal hours 77 78"


@pytest.mark.parametrize(
    "line",
    [
        "Gross sales 910 820",
        "Operating income (loss) $ (49) $ 19",
        "Gross margin 54% 52%",
        "Other items \u2014 (3) 1,204.5",
        "Change in 2031 orders 12 14",
    ],
)
def test_rows_have_a_label_and_two_amounts(line: str) -> None:
    assert is_table_row(line)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "2031 2030",
        "Fiscal years 2031 2030",
        "June 30, 2031 June 30, 2030",
        "Three Months Ended June 30, 2031 2030",
        "Gross sales were 910",
        "910 820",
        "Page 4",
    ],
)
def test_headings_prose_and_single_amounts_are_no_rows(line: str) -> None:
    assert not is_table_row(line)


def test_only_rows_without_their_own_heading_get_the_earlier_one() -> None:
    prose = "Sales grew in the quarter ended June 30, 2031 because of new customers."
    contexts = build_search_contexts(TITLE, [(1, TABLE), (1, ROWS), (2, prose), (2, TABLE)])

    assert contexts == (NAME, f"{NAME}\n{HEADING}", NAME, NAME)


def test_rows_above_a_new_table_belong_to_the_earlier_heading() -> None:
    later = TABLE.replace("June 30", "September 30")
    contexts = build_search_contexts(TITLE, [(1, TABLE), (2, f"{ROWS}\n{later}"), (3, ROWS)])

    assert contexts[1] == f"{NAME}\n{HEADING}"
    assert "September 30" in contexts[2] and "June 30" not in contexts[2]


def test_a_heading_reaches_two_pages_and_further_only_with_the_table() -> None:
    assert build_search_contexts(TITLE, [(1, TABLE), (3, ROWS)])[1] != NAME
    assert build_search_contexts(TITLE, [(1, TABLE), (4, ROWS)])[1] == NAME
    continued = build_search_contexts(TITLE, [(1, TABLE), (2, ROWS), (4, ROWS)])
    assert continued[2] == f"{NAME}\n{HEADING}"


def test_context_is_bounded() -> None:
    wide = "\n".join(f"{letter * 150}" for letter in "abcd") + f"\n{TABLE}"
    contexts = build_search_contexts("T" * 300, [(1, wide), (1, ROWS)])
    assert max(map(len, contexts)) == SEARCH_CONTEXT_LIMIT


def output_of(
    profile: ProcessingProfile, *, pdf: bool = True, title: str | None = TITLE
) -> LexicalOutput:
    run = create_captured_processing_run(
        context=WorkspaceContext(user_id=uuid4(), workspace_id=uuid4()),
        document_version_id=uuid4(),
        processing_run_id=uuid4(),
        created_at=NOW,
        profile=profile,
    ).claim_for_processing(
        lease_id=uuid4(),
        claimed_at=NOW,
        lease_expires_at=NOW + timedelta(seconds=45),
        maximum_attempts=profile.maximum_attempts,
    )
    texts = (TABLE, ROWS)
    blocks = tuple(
        ParsedBlockV2(
            ordinal=index,
            source_locator_kind=(
                SourceLocatorKind.PDF_PAGE if pdf else SourceLocatorKind.TEXT_PASSAGE
            ),
            page_number=index + 1 if pdf else None,
            block_type=StructureBlockType.PARAGRAPH,
            text=text,
            start_character=0 if pdf else index * 1000,
            end_character=len(text) if pdf else index * 1000 + len(text),
        )
        for index, text in enumerate(texts)
    )
    document = (
        ParsedPdfDocument(physical_page_count=2, blocks=blocks)
        if pdf
        else ParsedTextDocument(blocks=blocks)
    )
    return build_lexical_output(run=run, parsed_document=document, created_at=NOW, title=title)


def test_context_never_changes_the_text_of_a_chunk() -> None:
    output = output_of(PDF_SEARCH_CONTEXT_PROFILE)

    assert [chunk.search_context for chunk in output.chunks] == [NAME, f"{NAME}\n{HEADING}"]
    assert [chunk.text for chunk in output.chunks] == [TABLE, ROWS]
    assert [block.text for block in output.blocks] == [TABLE, ROWS]


@pytest.mark.parametrize("profile", [M1_PROCESSING_PROFILE, PDFIUM_PROCESSING_PROFILE])
def test_current_profiles_add_nothing(profile: ProcessingProfile) -> None:
    assert {chunk.search_context for chunk in output_of(profile, title=None).chunks} == {None}


def test_pasted_text_stays_without_added_words() -> None:
    chunks = output_of(PDF_SEARCH_CONTEXT_PROFILE, pdf=False).chunks
    assert {chunk.search_context for chunk in chunks} == {None}


def test_profile_requires_a_title_but_accepts_one_without_words() -> None:
    with pytest.raises(ValueError, match="title"):
        output_of(PDF_SEARCH_CONTEXT_PROFILE, title=None)
    first, second = output_of(PDF_SEARCH_CONTEXT_PROFILE, title="--").chunks
    assert first.search_context is None
    assert second.search_context == HEADING
