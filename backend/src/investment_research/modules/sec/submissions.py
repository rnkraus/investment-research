"""Decode recent EDGAR submissions without losing column alignment."""

import re
from datetime import date, datetime
from typing import get_args

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import SecFiling, SecForm, normalize_cik

_FORMS = get_args(SecForm)
_REQUIRED = {"accessionNumber", "form", "filingDate", "primaryDocument"}
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _date(value: object) -> date:
    if isinstance(value, str) and len(value) == 10:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    raise ValueError("Invalid filing date")


def _accepted(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("Invalid acceptance timestamp")
    return datetime.fromisoformat(value)


def parse_recent_filings(payload: dict[str, object], cik: str) -> tuple[SecFiling, ...]:
    """Validate the requested issuer before interpreting any filing rows."""
    expected = normalize_cik(cik)
    filings = payload.get("filings")
    if payload.get("cik") != expected or not isinstance(filings, dict):
        raise SecAccessError("Unexpected SEC metadata structure or issuer")
    return _parse_columns(filings.get("recent"), expected)


def _parse_columns(columns: object, cik: str) -> tuple[SecFiling, ...]:
    if not isinstance(columns, dict) or not _REQUIRED.issubset(columns):
        raise SecAccessError("Invalid SEC filing structure")
    forms = columns["form"]
    if not isinstance(forms, list) or not all(
        isinstance(col, list) and len(col) == len(forms) for col in columns.values()
    ):
        raise SecAccessError("Invalid SEC filing column structure")

    def optional(key: str, index: int) -> object:
        if key not in columns:
            return None
        value = columns[key][index]
        return None if value == "" else value

    result: list[SecFiling] = []
    for index, form in enumerate(forms):
        if not isinstance(form, str) or not form.strip() or form != form.strip():
            raise SecAccessError("Invalid SEC filing form")
        if form not in _FORMS:
            continue
        report = optional("reportDate", index)
        try:
            filing = SecFiling.model_validate(
                {
                    "cik": cik,
                    "form": form,
                    "accession_number": columns["accessionNumber"][index],
                    "filing_date": _date(columns["filingDate"][index]),
                    "report_date": _date(report) if report is not None else None,
                    "acceptance_datetime": _accepted(optional("acceptanceDateTime", index)),
                    "primary_document": columns["primaryDocument"][index],
                    "primary_document_description": optional("primaryDocDescription", index),
                }
            )
        except ValueError:
            raise SecAccessError("Invalid SEC filing metadata") from None
        result.append(filing)
    return tuple(result)
