"""Verify exact label ranges and conservative attribution for colon transcripts."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.transcript_speakers import find_colon_speaker_changes


def block(ordinal: int, text: str, *, run: int = 3) -> StructureBlock:
    return StructureBlock(
        id=UUID(int=ordinal + 10),
        workspace_id=UUID(int=1),
        document_version_id=UUID(int=2),
        processing_run_id=UUID(int=run),
        source_locator_kind=SourceLocatorKind.PDF_PAGE,
        page_number=ordinal + 1,
        block_type=StructureBlockType.PARAGRAPH,
        ordinal=ordinal,
        text=text,
        start_character=17,
        end_character=17 + len(text),
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def test_operator_announcements_confirm_people_across_blocks() -> None:
    opening = block(
        0,
        "Operator: Welcome. I will turn the call over to María Díaz.\n"
        "  María Díaz: Thanks. We will now take questions.\n"
        "Operator: Our next question comes from the line of Riley Stone.",
    )
    discussion = block(
        1,
        "Riley Stone: Can you discuss capacity?\nMaría Díaz: Our rollout has two phases.",
    )
    changes = find_colon_speaker_changes([discussion, opening])
    by_id = {item.id: item for item in (opening, discussion)}

    assert [
        (
            by_id[change.structure_block_id].text[change.start_character : change.end_character],
            change.role,
            change.speaker_name,
        )
        for change in changes
    ] == [
        ("Operator:", "operator", None),
        ("María Díaz:", "speaker", "María Díaz"),
        ("Operator:", "operator", None),
        ("Riley Stone:", "analyst", None),
        ("María Díaz:", "speaker", "María Díaz"),
    ]


def test_roster_confirms_standalone_labels_and_discards_analyst_names() -> None:
    transcript = block(
        0,
        "Corporate Participants:\nJordan Lee — CFO\n"
        "Other Participants\nRobin Young — Example Research\n"
        "Prepared Remarks\nJORDAN LEE:\nWe have two updates.\n"
        "ROBIN YOUNG, Example Research:\nWhen will the changes start?\n"
        "Jordan, two related questions: one about capacity and one about cost.",
    )

    changes = find_colon_speaker_changes([transcript])

    assert [
        (
            transcript.text[change.start_character : change.end_character],
            change.role,
            change.speaker_name,
        )
        for change in changes
    ] == [
        ("JORDAN LEE:", "speaker", "JORDAN LEE"),
        ("ROBIN YOUNG, Example Research:", "analyst", None),
    ]


@pytest.mark.parametrize(
    "intro",
    ["With me on today\u2019s call is", "On the call with me are"],
)
def test_opening_host_introduces_exact_participant_names(intro: str) -> None:
    transcript = block(
        0,
        "Operator: Good afternoon.\n"
        "Parker Lee: Welcome to the call.\n"
        f"{intro} Casey Lin, our chief financial officer. Taylor Reed sends regards.\n"
        "Casey Lin: Our first site is open.\n"
        "Taylor Reed: An unrelated remark.",
    )

    changes = find_colon_speaker_changes([transcript])

    assert [(change.role, change.speaker_name) for change in changes] == [
        ("operator", None),
        ("speaker", "Parker Lee"),
        ("speaker", "Casey Lin"),
    ]


def test_opening_moderator_and_repeated_labels_do_not_guess_persons() -> None:
    transcript = block(
        0,
        "SAM: Welcome to the call. Attendees are in listen-only mode.\n"
        "CASEY LIN: Thank you. Our first facility is open.\n"
        "AM: We can take a follow-up.\n"
        "CASEY LIN: Our second facility opens next year.\n"
        "Operating Income: A new record.\nOperating Income: The table shows both years.",
    )

    changes = find_colon_speaker_changes([transcript])

    assert [
        (
            transcript.text[change.start_character : change.end_character],
            change.role,
            change.speaker_name,
        )
        for change in changes
    ] == [
        ("SAM:", "operator", None),
        ("CASEY LIN:", "unknown", None),
        ("CASEY LIN:", "unknown", None),
    ]


def test_plain_headings_and_non_colon_qa_labels_are_not_speaker_changes() -> None:
    structure = block(0, "Operating Income: $10m\nCapacity: 20 MW\nQ\nTaylor Reed\nA\nCasey Lin")
    assert find_colon_speaker_changes([structure]) == ()


def test_blocks_must_share_a_processing_scope_and_have_unique_ordinals() -> None:
    first = block(0, "Operator: Welcome.")
    with pytest.raises(ValueError, match="processing scope and unique ordinals"):
        find_colon_speaker_changes([first, block(1, "Operator: Goodbye.", run=4)])
    with pytest.raises(ValueError, match="processing scope and unique ordinals"):
        find_colon_speaker_changes([first, block(0, "Operator: Goodbye.")])
