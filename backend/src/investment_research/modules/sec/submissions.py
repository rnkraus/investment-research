"""Decode EDGAR submissions without losing column alignment."""

import re
from datetime import date, datetime
from typing import get_args

from investment_research.modules.sec import SecAccessError
from investment_research.modules.sec.contracts import (
    SecFiling,
    SecForm,
    SecHistoryFile,
    SecIssuerSubmissions,
    normalize_cik,
)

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
    return parse_submissions(payload, cik).recent


def parse_submissions(payload: dict[str, object], cik: str) -> SecIssuerSubmissions:
    expected = normalize_cik(cik)
    try:
        actual = normalize_cik(payload.get("cik"))
    except ValueError:
        raise SecAccessError("Invalid SEC issuer CIK") from None
    filings = payload.get("filings")
    if actual != expected or not isinstance(filings, dict):
        raise SecAccessError("Unexpected SEC metadata structure or issuer")
    recent = _parse_columns(filings.get("recent"), expected)
    files = filings.get("files", [])
    if not isinstance(files, list) or len(files) > 999:
        raise SecAccessError("Invalid SEC history manifest")
    history: dict[int, SecHistoryFile] = {}
    for entry in files:
        if not isinstance(entry, dict):
            raise SecAccessError("Invalid SEC history entry")
        name = entry.get("name")
        match = (
            re.fullmatch(rf"CIK{expected}-submissions-([0-9]{{3}})\.json", name)
            if isinstance(name, str)
            else None
        )
        if not match:
            raise SecAccessError("Invalid SEC history filename")
        try:
            file = SecHistoryFile(
                cik=expected,
                number=int(match[1]),
                filing_from=_date(entry.get("filingFrom")),
                filing_to=_date(entry.get("filingTo")),
                filing_count=entry["filingCount"],
            )
        except KeyError, ValueError:
            raise SecAccessError("Invalid SEC history metadata") from None
        if history.setdefault(file.number, file) != file:
            raise SecAccessError("Conflicting SEC history entries")
    files_by_date = tuple(
        sorted(history.values(), key=lambda item: (item.filing_to, item.number), reverse=True)
    )
    return SecIssuerSubmissions(expected, recent, files_by_date)


def parse_historical_filings(
    payload: dict[str, object], file: SecHistoryFile
) -> tuple[SecFiling, ...]:
    """History files contain the column arrays directly, without an issuer envelope."""
    rows = _parse_columns(payload, file.cik, historical=True)
    dates = payload["filingDate"]
    try:
        if (
            not isinstance(dates, list)
            or len(dates) != file.filing_count
            or any(not file.filing_from <= _date(value) <= file.filing_to for value in dates)
        ):
            raise ValueError
    except ValueError:
        raise SecAccessError("SEC history does not match manifest") from None
    return rows


def _parse_columns(columns: object, cik: str, *, historical: bool = False) -> tuple[SecFiling, ...]:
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
        primary = columns["primaryDocument"][index]
        if not isinstance(primary, str):
            raise SecAccessError("Invalid SEC filing metadata")
        try:
            filing = SecFiling.model_validate(
                {
                    "cik": cik,
                    "form": form,
                    "accession_number": columns["accessionNumber"][index],
                    "filing_date": _date(columns["filingDate"][index]),
                    "report_date": _date(report) if report is not None else None,
                    "acceptance_datetime": _accepted(optional("acceptanceDateTime", index)),
                    "primary_document": None if historical and primary == "" else primary,
                    "primary_document_description": optional("primaryDocDescription", index),
                }
            )
        except ValueError:
            raise SecAccessError("Invalid SEC filing metadata") from None
        result.append(filing)
    return tuple(result)
