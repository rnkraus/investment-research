"""Verify exact label ranges and conservative attribution for colon transcripts."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.transcript_bio import (
    find_bio_speaker_changes,
    find_bio_transcript_exchanges,
)
from investment_research.modules.processing.transcript_exchanges import (
    TranscriptPassage,
    find_colon_transcript_exchanges,
    pair_transcript_exchanges,
)
from investment_research.modules.processing.transcript_qa import (
    detect_factset_transcript_layout,
    find_factset_transcript_exchanges,
)
from investment_research.modules.processing.transcript_speakers import (
    TranscriptSpeakerChange,
    find_colon_speaker_changes,
)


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


def test_conference_call_introduction_confirms_replies_after_titled_name() -> None:
    transcript = block(
        0,
        "SAM: Welcome to the call. Attendees are in listen-only mode.\n"
        "I will now turn the conference over to Parker Lee.\n"
        "PARKER LEE: Welcome to our results call. Participants on today's conference call "
        "are Dr. Casey Lin, our CEO, and Alex Nguyen, our CFO. Jordan Hale sent remarks.\n"
        "CASEY LIN: We will present our update.\n"
        "SAM: Our first question comes from Riley Stone.\n"
        "RILEY STONE: How much capacity will open, and when?\n"
        "CASEY LIN: We will open 20 MW.\n"
        "ALEX NGUYEN: The opening is in May.\n"
        "JORDAN HALE: I have a separate announcement.",
    )

    (exchange,) = find_colon_transcript_exchanges([transcript])

    assert [reply.speaker_name for reply in exchange.replies] == ["CASEY LIN", "ALEX NGUYEN"]
    assert [
        transcript.text[part.start_character : part.end_character]
        for reply in exchange.replies
        for part in reply.passages
    ] == ["We will open 20 MW.", "The opening is in May."]


def test_plain_headings_and_non_colon_qa_labels_are_not_speaker_changes() -> None:
    structure = block(0, "Operating Income: $10m\nCapacity: 20 MW\nQ\nTaylor Reed\nA\nCasey Lin")
    assert find_colon_speaker_changes([structure]) == ()


def test_blocks_must_share_a_processing_scope_and_have_unique_ordinals() -> None:
    first = block(0, "Operator: Welcome.")
    with pytest.raises(ValueError, match="processing scope and unique ordinals"):
        find_colon_speaker_changes([first, block(1, "Operator: Goodbye.", run=4)])
    with pytest.raises(ValueError, match="processing scope and unique ordinals"):
        find_colon_speaker_changes([first, block(0, "Operator: Goodbye.")])


def test_colon_exchange_keeps_exact_question_and_multiple_replies_across_blocks() -> None:
    opening = block(
        0,
        "Corporate Participants\nCasey Lin — CEO\nParker Lee — CFO\nPrepared Remarks\n"
        "Casey Lin: We will present our results.\n"
        "Operator: Our next question comes from Riley Stone.",
    )
    question = block(1, "Riley Stone, Example Research: How much capacity will open?")
    answers = block(
        2, "And when?  \nCasey Lin: We will open 20 MW.\nParker Lee: The opening is in May."
    )

    (exchange,) = find_colon_transcript_exchanges([answers, opening, question])

    assert exchange.question == (
        TranscriptPassage(question.id, question.text.index("How"), len(question.text)),
        TranscriptPassage(answers.id, 0, len("And when?")),
    )
    assert [reply.speaker_name for reply in exchange.replies] == ["Casey Lin", "Parker Lee"]
    assert [
        answers.text[part.start_character : part.end_character]
        for reply in exchange.replies
        for part in reply.passages
    ] == ["We will open 20 MW.", "The opening is in May."]
    assert all(
        part.structure_block_id == answers.id
        for reply in exchange.replies
        for part in reply.passages
    )


@pytest.mark.parametrize("cutoff", ["Operator", "OHN"])
def test_colon_exchange_does_not_link_across_moderation_or_ambiguous_label(cutoff: str) -> None:
    transcript = block(
        0,
        "Corporate Participants\nCasey Lin — CEO\nPrepared Remarks\n"
        "Operator: Our next question comes from Riley Stone.\n"
        "Riley Stone: When does the first site open?\n"
        f"{cutoff}: We will come back to this.\n"
        "Casey Lin: The second site opens in May.",
    )
    assert find_colon_transcript_exchanges([transcript]) == ()


def test_unconfirmed_label_cuts_off_reply_text() -> None:
    transcript = block(
        0,
        "Corporate Participants\nCasey Lin — CEO\nPrepared Remarks\n"
        "Operator: Our next question comes from Riley Stone.\n"
        "Riley Stone: When does the first site open?\n"
        "Casey Lin: It opens in April.\n"
        "OHN: Less certain claims from another speaker.",
    )

    (exchange,) = find_colon_transcript_exchanges([transcript])
    (reply,) = exchange.replies
    (passage,) = reply.passages
    assert transcript.text[passage.start_character : passage.end_character] == "It opens in April."


def test_pairing_accepts_qa_boundaries_and_anonymous_replies() -> None:
    transcript = block(
        0, "Q\nWhen is the launch?\nA\nIt starts in June.\nQ\nHow much does it cost?"
    )
    answer_start = transcript.text.index("\nA\n") + 1
    followup_start = transcript.text.rindex("\nQ\n") + 1
    labels = [
        TranscriptSpeakerChange(transcript.id, 0, 1, "analyst", None),
        TranscriptSpeakerChange(transcript.id, answer_start, answer_start + 1, "speaker", None),
        TranscriptSpeakerChange(transcript.id, followup_start, followup_start + 1, "analyst", None),
    ]

    (exchange,) = pair_transcript_exchanges([transcript], labels)

    (question,) = exchange.question
    (reply,) = exchange.replies
    (answer,) = reply.passages
    assert (
        transcript.text[question.start_character : question.end_character] == "When is the launch?"
    )
    assert transcript.text[answer.start_character : answer.end_character] == "It starts in June."
    assert reply.speaker_name is None


def test_pairing_rejects_missing_blocks_and_invalid_boundaries() -> None:
    opening = block(0, "Q\nCan you discuss capacity?")
    discussion = block(2, "A\nWe have 20 MW.")
    question = TranscriptSpeakerChange(opening.id, 0, 1, "analyst", None)
    reply = TranscriptSpeakerChange(discussion.id, 0, 1, "speaker", None)
    with pytest.raises(ValueError, match="contiguous source order"):
        pair_transcript_exchanges([opening, discussion], [question, reply])
    with pytest.raises(ValueError, match="valid source block range"):
        pair_transcript_exchanges([opening], [question, reply])
    with pytest.raises(ValueError, match="ordered and non-overlapping"):
        pair_transcript_exchanges([opening], [question, question])


_DIVIDER = "." * 24


def test_factset_layout_uses_common_roles_and_excludes_page_furniture() -> None:
    opening = block(0, "QUESTION AND ANSWER SECTION")
    first_page = block(
        1,
        "Operator: Our next question.\n"
        f" {_DIVIDER}\n  R.J. Stone\nAnalyst, Example Research  Q \n"
        "When does the first site open?\n"
        f"{_DIVIDER}\nCasey Lin\nChief Executive Officer, Example Corp. A\n"
        "We have opened the first building.",
    )
    header = block(2, "Example Corp.\nEarnings Call\nCorrected Transcript\n9-May-2026")
    footer = block(3, "1-877-FACTSET www.callstreet.com\n3\nCopyright Example")
    next_page = block(
        4,
        "The second building opens in May.\n"
        f" {_DIVIDER}\nParker Lee\nChief Financial Officer, Example Corp. A\n"
        "We have secured the financing.",
    )
    blocks = [opening, first_page, header, footer, next_page]
    changes, _ = detect_factset_transcript_layout(blocks)

    assert [(change.role, change.speaker_name) for change in changes] == [
        ("operator", None),
        ("analyst", None),
        ("speaker", "Casey Lin"),
        ("speaker", "Parker Lee"),
    ]
    assert first_page.text[changes[1].start_character : changes[1].end_character] == (
        "R.J. Stone\nAnalyst, Example Research  Q"
    )

    (exchange,) = find_factset_transcript_exchanges(blocks)
    original = {block.id: block.text for block in blocks}
    assert [
        original[part.structure_block_id][part.start_character : part.end_character]
        for part in exchange.question
    ] == ["When does the first site open?"]
    assert [
        [
            original[part.structure_block_id][part.start_character : part.end_character]
            for part in reply.passages
        ]
        for reply in exchange.replies
    ] == [
        ["We have opened the first building.", "The second building opens in May."],
        ["We have secured the financing."],
    ]


@pytest.mark.parametrize("divider", ["", f"\n{_DIVIDER}"])
def test_factset_can_start_answer_with_the_first_speaker_header_on_new_page(divider: str) -> None:
    blocks = [
        block(0, "QUESTION AND ANSWER SECTION"),
        block(
            1,
            f"{_DIVIDER}\nRiley Stone\nAnalyst, Example Research Q\nWhat changed?{divider}",
        ),
        block(2, "1-877-FACTSET www.callstreet.com\n3\nCopyright Example"),
        block(3, "Casey M. Lin\nChief Executive Officer, Example Corp. A\nThe site opened."),
    ]

    (exchange,) = find_factset_transcript_exchanges(blocks)
    (reply,) = exchange.replies
    assert reply.speaker_name == "Casey M. Lin"
    (passage,) = reply.passages
    assert blocks[3].text[passage.start_character : passage.end_character] == "The site opened."


def test_factset_unreadable_label_breaks_attribution() -> None:
    transcript = block(
        1,
        f"{_DIVIDER}\nRiley Stone\nAnalyst, Example Research Q\n"
        "What changed?\n"
        f"{_DIVIDER}\nUnnamed transition.\n"
        f"{_DIVIDER}\nCasey Lin\nChief Executive Officer, Example Corp. A\n"
        "We have secured the financing.",
    )
    assert (
        find_factset_transcript_exchanges([block(0, "QUESTION AND ANSWER SECTION"), transcript])
        == ()
    )


def test_factset_layout_requires_qa_section_and_structured_labels() -> None:
    other_section = block(0, "MANAGEMENT DISCUSSION SECTION")
    text = block(
        1,
        f"{_DIVIDER}\nRiley Stone\nAnalyst, Example Research Q\n"
        "We report Q\nOur next category is A.",
    )
    assert detect_factset_transcript_layout([other_section, text]) == ((), ())
    heading = block(0, "QUESTION AND ANSWER SECTION")
    changes, _ = detect_factset_transcript_layout([heading, text])
    assert [change.role for change in changes] == ["analyst"]


def test_bio_headers_link_speakers_to_inline_and_cross_page_replies() -> None:
    opening = block(
        0,
        "A - Casey Lin {BIO 101 <GO>} Prepared remarks.\n"
        "Questions And Answers\nOperator\nWe will take the next question.\n"
        "Q - R.J. Stone {BIO 102 <GO>}\nHow much capacity will open?",
    )
    first_reply = block(1, "A - Casey Lin {BIO 101 <GO>} We will open 20 MW.")
    continuation = block(
        2,
        "The opening is in May.\nA - Parker Lee {BIO 103 <GO>}\n"
        "We secured the financing.\nOperator\nThat concludes the call.",
    )
    blocks = [opening, first_reply, continuation]

    changes = find_bio_speaker_changes(blocks)
    assert [(change.role, change.speaker_name) for change in changes] == [
        ("operator", None),
        ("analyst", None),
        ("speaker", "Casey Lin"),
        ("speaker", "Parker Lee"),
        ("operator", None),
    ]
    assert first_reply.text[changes[2].start_character : changes[2].end_character] == (
        "A - Casey Lin {BIO 101 <GO>}"
    )

    (exchange,) = find_bio_transcript_exchanges(blocks)
    original = {block.id: block.text for block in blocks}
    assert [
        original[part.structure_block_id][part.start_character : part.end_character]
        for part in exchange.question
    ] == ["How much capacity will open?"]
    assert [
        [
            original[part.structure_block_id][part.start_character : part.end_character]
            for part in reply.passages
        ]
        for reply in exchange.replies
    ] == [["We will open 20 MW.", "The opening is in May."], ["We secured the financing."]]


def test_bio_damaged_header_stops_attribution() -> None:
    transcript = block(
        0,
        "Questions And Answers\nQ - Riley Stone {BIO 101 <GO>}\nWhat changed?\n"
        "A - Casey Lin {BIO 102 <GO>}\nThe site opened.\n"
        "A - Unreadable header {BIO broken}\nThe opening was delayed.",
    )
    changes = find_bio_speaker_changes([transcript])
    assert [change.role for change in changes] == ["analyst", "speaker", "unknown"]

    (exchange,) = find_bio_transcript_exchanges([transcript])
    (reply,) = exchange.replies
    (part,) = reply.passages
    assert transcript.text[part.start_character : part.end_character] == "The site opened."


def test_bio_headers_outside_the_qa_section_are_ignored() -> None:
    text = block(
        0,
        "Prepared Remarks\nQ - Riley Stone {BIO 101 <GO>}\nWhat changed?\n"
        "A - Casey Lin {BIO 102 <GO>}\nThe site opened.",
    )
    assert find_bio_speaker_changes([text]) == ()
