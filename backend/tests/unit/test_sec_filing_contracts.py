"""Offline checks for public filing discovery records and filters."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from investment_research.modules.sec.contracts import (
    SecFiling,
    SecFilingDocument,
    SecFilingQuery,
    SecForm,
)

IDENTITY = {"cik": "42", "accession_number": "0000000077-26-000001"}
DAY = date(2026, 5, 13)
FILING = {**IDENTITY, "form": "6-K", "filing_date": DAY, "primary_document": "report.htm"}
DOCUMENT = {
    **IDENTITY,
    "archive_cik": "43",
    "sequence": 2,
    "filename": "ex99-1.htm",
    "document_type": "EX-99.1",
}


@pytest.mark.parametrize("form", ["10-K", "10-Q", "8-K", "20-F", "6-K"])
def test_filing_with_agent_accession_and_optional_metadata(form: SecForm) -> None:
    filing = SecFiling.model_validate({**FILING, "form": form})
    assert filing.cik == "0000000042"
    assert filing.accession_number == IDENTITY["accession_number"]
    assert filing.report_date is filing.acceptance_datetime is None
    assert filing.primary_document_description is None
    primary = SecFilingDocument.model_validate(
        {**DOCUMENT, "sequence": 1, "filename": filing.primary_document, "document_type": form}
    )
    assert primary.is_primary and primary.is_selectable
    assert primary.cik == filing.cik
    assert primary.archive_cik == "0000000043"
    with pytest.raises(ValidationError):
        filing.form = "8-K"


def test_distinct_reporting_and_filing_times() -> None:
    filing = SecFiling.model_validate(
        {
            **FILING,
            "report_date": date(2026, 3, 31),
            "acceptance_datetime": datetime(2026, 5, 13, 12, tzinfo=UTC),
        }
    )
    assert filing.report_date == date(2026, 3, 31)
    assert filing.filing_date == DAY
    assert filing.acceptance_datetime == datetime(2026, 5, 13, 12, tzinfo=UTC)
    assert SecFiling.model_validate_json(filing.model_dump_json()) == filing


@pytest.mark.parametrize(
    "invalid",
    [
        {"cik": 0},
        {"accession_number": "000000007726000001"},
        {"accession_number": "0000000077-26-00000\uff17"},
        {"accession_number": "0000000077-26-000001/"},
        {"form": "6-K/A"},
        {"filing_date": "2026-02-30"},
        {"report_date": 0},
        {"acceptance_datetime": datetime(2026, 5, 13)},
    ],
)
def test_invalid_filing(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SecFiling.model_validate({**FILING, **invalid})


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "../a.htm",
        "a\\b.htm",
        "/a.htm",
        "a%2fb.htm",
        "a.htm?x",
        "a.htm#x",
        "a.htm\n",
        "https://example.org/a.htm",
        "a" * 256,
    ],
)
def test_only_single_safe_filename_components(name: str) -> None:
    with pytest.raises(ValidationError):
        SecFiling.model_validate({**FILING, "primary_document": name})
    with pytest.raises(ValidationError):
        SecFilingDocument.model_validate({**DOCUMENT, "filename": name})


def test_independent_exhibits_and_format_hints() -> None:
    first = SecFilingDocument.model_validate(DOCUMENT)
    second = SecFilingDocument.model_validate(
        {**DOCUMENT, "sequence": 3, "filename": "ex99.2.PDF", "document_type": "EX-99.2"}
    )
    assert first != second
    assert not first.is_primary and not second.is_primary
    assert first.is_selectable and second.is_selectable
    assert not SecFilingDocument.model_validate({**DOCUMENT, "filename": "x.jpg"}).is_selectable
    assert not SecFilingDocument.model_validate({**DOCUMENT, "size_bytes": 0}).is_selectable


@pytest.mark.parametrize(
    "invalid",
    [
        {"sequence": 0},
        {"sequence": True},
        {"size_bytes": -1},
        {"archive_cik": "0"},
        {"archive_cik": "43/../42"},
        {"document_type": "GRAPHIC"},
        {"document_type": "EX-"},
        {"is_primary": True},
        {"is_selectable": True},
        {"url": "https://example.org"},
    ],
)
def test_invalid_document(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SecFilingDocument.model_validate({**DOCUMENT, **invalid})


def test_default_and_single_day_queries() -> None:
    query = SecFilingQuery(cik="42")
    assert query.forms == () and query.limit == 25
    assert query.cik == "0000000042"
    bounded = SecFilingQuery(
        cik="42", forms=("6-K", "20-F"), filed_from=DAY, filed_to=DAY, limit=100
    )
    assert bounded.filed_from == bounded.filed_to == DAY
    assert SecFilingQuery.model_validate_json(bounded.model_dump_json()) == bounded


@pytest.mark.parametrize(
    "invalid",
    [
        {"forms": ("8-K", "8-K")},
        {"forms": ("S-1",)},
        {"filed_from": DAY, "filed_to": date(2026, 5, 12)},
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
    ],
)
def test_invalid_query(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SecFilingQuery.model_validate({"cik": "42", **invalid})
