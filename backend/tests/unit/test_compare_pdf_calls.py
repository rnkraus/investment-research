"""Independent, synthetic earnings call cases. No archive or provider access."""

from dataclasses import replace
from uuid import uuid4

import pytest

from investment_research.modules.documents.domain import DocumentCategory
from scripts import compare_pdf_calls as calls
from scripts import compare_pdf_reports as reports
from scripts.compare_pdf_chunking import candidates
from tests.unit.test_compare_pdf_chunking import report

FIRM = reports.Issuer(uuid4(), "cedar industrial", "CDRI")
CALL = reports.Report(
    uuid4(), "Cedar Q2 2025 earnings call transcript", DocumentCategory.TRANSCRIPT, (FIRM,)
)
ASK = "What did Cedar Industrial say in its Q2 2025 earnings call?"


@pytest.mark.parametrize(
    "suffix",
    ["Follow-up", "follow up", "FOLLOW_UP", "FollowUp", "Follow\u2011Up", "follow\u2013up"],
)
def test_resolve_main_call_only_for_explicit_request(suffix: str) -> None:
    follow = replace(CALL, version=uuid4(), title=f"Cedar_Q2_2025_{suffix}_Call_Transcript")
    catalog = [follow, CALL]
    assert reports.resolve(ASK, catalog) == ("ambiguous_report", None)
    assert reports.resolve(ASK, catalog, distinguish_calls=True) == ("resolved", CALL.version)
    assert reports.resolve(ASK, [follow], distinguish_calls=True)[1] is None
    assert (
        reports.resolve(ASK.replace("earnings call", "call"), catalog, distinguish_calls=True)[1]
        is None
    )
    assert (
        reports.resolve(ASK + " Compare with the follow-up.", catalog, distinguish_calls=True)[1]
        is None
    )


@pytest.mark.parametrize("event", ["Investor Day", "Results Video", ""])
def test_remaining_transcript_does_not_establish_an_earnings_call(event: str) -> None:
    follow = replace(CALL, version=uuid4(), title="Cedar Q2 2025 Follow-up Call Transcript")
    other = replace(CALL, title=f"Cedar Q2 2025 {event} Transcript")
    assert reports.resolve(ASK, [follow, other]) == ("ambiguous_report", None)
    for catalog in ([other], [follow, other]):
        assert reports.resolve(ASK, catalog, distinguish_calls=True)[1] is None


def test_explicit_earnings_conference_call_with_filename_separators() -> None:
    main = replace(CALL, title="Cedar_Q2_2025_Earnings-Conference-Call_Transcript")
    follow = replace(CALL, version=uuid4(), title="Cedar Q2 2025 Follow-up Call Transcript")
    assert reports.resolve(ASK, [main, follow], distinguish_calls=True) == (
        "resolved",
        main.version,
    )


def test_wrong_year_other_company_or_duplicate_cannot_supply_a_missing_main_call() -> None:
    other = reports.Issuer(uuid4(), "beech systems", "BCH")
    competing = [
        replace(CALL, version=uuid4(), title="Cedar Q2 2024 earnings call"),
        replace(CALL, version=uuid4(), issuers=(other,)),
        replace(CALL, version=uuid4(), title="Cedar Q2 2025 Follow Up Call Transcript"),
    ]
    assert reports.resolve(ASK, competing, distinguish_calls=True)[1] is None
    assert (
        reports.resolve(
            ASK, [*competing, CALL, replace(CALL, version=uuid4())], distinguish_calls=True
        )[1]
        is None
    )


def test_binding_has_only_identifiers_and_digest_for_the_whole_packed_passage() -> None:
    chunk = next(candidates(report(), True))
    saved = calls.binding(chunk)
    assert saved.blocks == [m.block.id for m in chunk.members]
    assert (
        saved.separators == "\n" and saved.grade == 0 and "Revenue" not in saved.model_dump_json()
    )
    with pytest.raises(ValueError, match="invalid mapping"):
        calls.binding(replace(chunk, source=chunk.source.model_copy(update={"text": "altered"})))
