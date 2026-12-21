"""Versioned JSON projection for validated EDGAR metadata, independent of Redis."""

import json
from hashlib import sha256

from investment_research.modules.sec.contracts import (
    SecFiling,
    SecHistoryBatch,
    SecHistoryFile,
    SecIssuerSubmissions,
)

_VERSION = "sec-issuer-v2"


def history_field(file: SecHistoryFile) -> str:
    return "h:" + sha256(file.model_dump_json().encode()).hexdigest()


def encode_metadata(value: SecIssuerSubmissions | SecHistoryBatch) -> bytes:
    if isinstance(value, SecIssuerSubmissions):
        cik, rows = value.cik, value.recent
        files = value.history_files
        kind = "recent"
    else:
        cik, rows = value.file.cik, value.filings
        files = (value.file,)
        kind = "history"
    payload = [
        _VERSION,
        cik,
        kind,
        [file.model_dump(mode="json", exclude={"cik"}) for file in files],
        [row.model_dump(mode="json", exclude={"cik"}, exclude_none=True) for row in rows],
    ]
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return sha256(body).hexdigest().encode() + body


def decode_metadata(
    raw: bytes, cik: str, file: SecHistoryFile | None
) -> SecIssuerSubmissions | SecHistoryBatch:
    body = raw[64:]
    if sha256(body).hexdigest().encode() != raw[:64]:
        raise ValueError("Invalid SEC cache checksum")
    data = json.loads(body)
    if not isinstance(data, list) or len(data) != 5:
        raise ValueError("Invalid SEC cache envelope")
    version, issuer, kind, manifest, rows = data
    if (version, issuer, kind) != (_VERSION, cik, "history" if file else "recent"):
        raise ValueError("Unexpected SEC cache identity")
    if not isinstance(manifest, list) or len(manifest) > 999 or not isinstance(rows, list):
        raise ValueError("Invalid SEC cache arrays")
    for record in (*manifest, *rows):
        if not isinstance(record, dict) or "cik" in record:
            raise ValueError("Invalid SEC cache record")
        record["cik"] = cik
    files = tuple(SecHistoryFile.model_validate_json(json.dumps(item)) for item in manifest)
    filings = tuple(
        SecFiling.model_validate_json(json.dumps({"primary_document": None, **item}))
        for item in rows
    )
    if file is not None:
        if (
            files != (file,)
            or len(filings) > file.filing_count
            or any(not file.filing_from <= row.filing_date <= file.filing_to for row in filings)
        ):
            raise ValueError("SEC cache history mismatch")
        return SecHistoryBatch(file, filings)
    if len({item.number for item in files}) != len(files) or any(
        row.primary_document is None for row in filings
    ):
        raise ValueError("Invalid SEC cached submissions")
    if sorted(files, key=lambda item: (item.filing_to, item.number), reverse=True) != list(files):
        raise ValueError("Invalid SEC cache manifest order")
    return SecIssuerSubmissions(cik, filings, files)
