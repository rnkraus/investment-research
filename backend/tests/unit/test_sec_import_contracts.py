"""Offline checks for manual SEC import boundaries and ordered outcomes."""

import json
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from investment_research.modules.sec.contracts import SecDocumentSelection
from investment_research.modules.sec.import_contracts import (
    SecImportFiling,
    SecImportItem,
    SecImportJob,
    SecImportRequest,
    SecImportResult,
)
from investment_research.modules.sec.import_limits import (
    MAX_IMPORT_BYTES,
    MAX_MANIFEST_BYTES,
    download_allowance,
)
from investment_research.settings_models import DEFAULT_MAX_UPLOAD_BYTES
from tests.unit.test_sec_filing_service import SELECTION


def body(*selections: SecDocumentSelection, request_id: UUID | None = None) -> bytes:
    return json.dumps(
        {
            "request_id": str(request_id or uuid4()),
            "selections": [item.model_dump(mode="json") for item in selections],
        }
    ).encode()


def test_ordered_groups_and_normalized_replay_identity() -> None:
    joint = SELECTION.model_copy(update={"cik": "0000000043"})
    other = SELECTION.model_copy(update={"filename": "other.pdf", "sequence": 4})
    raw = body(SELECTION, joint, other)
    request = SecImportRequest.from_body(raw)
    assert [group.positions for group in request.filings] == [(0, 2), (1,)]
    assert [group.reference.cik for group in request.filings] == [SELECTION.cik, joint.cik]
    assert (
        request.fingerprint
        == SecImportRequest.from_body(
            body(SELECTION, joint, other).replace(b'"0000000042"', b'"42"')
        ).fingerprint
    )
    assert (
        request.fingerprint
        != SecImportRequest.from_body(
            body(other, joint, SELECTION, request_id=request.request_id)
        ).fingerprint
    )
    assert "fingerprint" not in request.model_dump()


@pytest.mark.parametrize("count", [0, 1, 30, 100, 101])
def test_selection_limit_across_distinct_filings(count: int) -> None:
    raw = body(
        *(
            SELECTION.model_copy(update={"accession_number": f"0000000077-26-{n:06d}"})
            for n in range(count)
        )
    )
    if count in (0, 101):
        with pytest.raises(ValidationError):
            SecImportRequest.from_body(raw)
    else:
        assert len(SecImportRequest.from_body(raw).filings) == count


def test_manifest_byte_limit_before_decoding() -> None:
    raw = body(SELECTION).ljust(MAX_MANIFEST_BYTES)
    assert SecImportRequest.from_body(raw).selections == (SELECTION,)
    with pytest.raises(ValueError, match="size limit"):
        SecImportRequest.from_body(raw + b" ")


@pytest.mark.parametrize("positions", [(-1,), (100,), (2, 1), (2, 2)])
def test_filing_positions_must_be_ordered_and_bounded(positions: tuple[int, ...]) -> None:
    filing = SecImportRequest.from_body(body(SELECTION)).filings[0]
    with pytest.raises(ValidationError):
        SecImportFiling(reference=filing.reference, positions=positions)


def test_busy_reservation_can_wait_for_another_import() -> None:
    item = SecImportItem(status="RETRY_WAIT", error="SOURCE_BUSY")
    assert SecImportResult(import_id=uuid4(), items=(item,)).progress.status == "RETRY_WAIT"


@pytest.mark.parametrize("extra", ["workspace_id", "url", "storage_key", "archive_cik", "status"])
def test_untrusted_fields_rejected_at_both_levels(extra: str) -> None:
    for nested in (True, False):
        data = json.loads(body(SELECTION))
        target = data["selections"][0] if nested else data
        target[extra] = "synthetic-private-value"
        with pytest.raises(ValidationError) as error:
            SecImportRequest.from_body(json.dumps(data).encode())
        assert "synthetic-private-value" not in str(error.value)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"sequence": 4},
        {"filename": "other.pdf"},
        {"filing_date": "2025-01-01"},
        {"filename": "../other.pdf", "sequence": 4},
    ],
)
def test_invalid_or_conflicting_selection(change: dict[str, object]) -> None:
    data = json.loads(body(SELECTION, SELECTION))
    data["selections"][1].update(change)
    with pytest.raises(ValidationError):
        SecImportRequest.from_body(json.dumps(data).encode())


PENDING = SecImportItem(status="PENDING")
RUNNING = SecImportItem(status="RUNNING")
WAIT = SecImportItem(status="RETRY_WAIT", error="RATE_LIMITED")
FAILED = SecImportItem(status="FAILED", error="UNSUPPORTED_FORMAT")
CAPTURED = SecImportItem(status="CAPTURED", document_id=uuid4(), document_version_id=uuid4())
REUSED = SecImportItem(status="ALREADY_PRESENT", document_id=uuid4(), document_version_id=uuid4())


@pytest.mark.parametrize(
    ("items", "status"),
    [
        ((PENDING, PENDING), "PENDING"),
        ((CAPTURED, PENDING), "RUNNING"),
        ((WAIT, RUNNING), "RUNNING"),
        ((FAILED, WAIT), "RETRY_WAIT"),
        ((REUSED, CAPTURED), "COMPLETED"),
        ((FAILED, REUSED), "PARTIAL"),
        ((FAILED, FAILED), "FAILED"),
    ],
)
def test_progress_derived_from_item_outcomes(items: tuple[SecImportItem, ...], status: str) -> None:
    result = SecImportResult(import_id=uuid4(), items=items)
    progress = result.progress
    assert progress.status == status
    assert progress.total == len(items)
    assert progress.failed == items.count(FAILED)
    assert progress.already_present == items.count(REUSED)
    assert progress.captured == items.count(CAPTURED)
    with pytest.raises(ValidationError):
        SecImportResult.model_validate({**result.model_dump(), "progress": progress})


@pytest.mark.parametrize(
    "invalid",
    [
        {"status": "CAPTURED"},
        {"status": "ALREADY_PRESENT", "document_id": uuid4()},
        {"status": "RUNNING", "document_version_id": uuid4()},
        {"status": "FAILED"},
        {"status": "PENDING", "error": "RATE_LIMITED"},
        {"status": "RETRY_WAIT", "error": "SOURCE_CONFLICT"},
        {"status": "FAILED", "error": "arbitrary provider error"},
        {**CAPTURED.model_dump(), "error": "SIZE_LIMIT"},
    ],
)
def test_invalid_outcome(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SecImportItem.model_validate(invalid)


def test_scoped_job_requires_complete_results() -> None:
    request = SecImportRequest.from_body(body(SELECTION))
    result = SecImportResult(import_id=uuid4(), items=(PENDING,))
    job = SecImportJob(workspace_id=uuid4(), request=request, result=result)
    assert "workspace_id" not in job.result.model_dump()
    with pytest.raises(ValidationError):
        SecImportJob(
            workspace_id=job.workspace_id,
            request=request,
            result=SecImportResult(import_id=result.import_id, items=(PENDING, FAILED)),
        )


@pytest.mark.parametrize(
    ("charged", "reserved", "expected"),
    [(0, 0, DEFAULT_MAX_UPLOAD_BYTES), (MAX_IMPORT_BYTES - 10, 7, 3), (0, MAX_IMPORT_BYTES, 0)],
)
def test_reservations_cannot_exceed_job_budget(charged: int, reserved: int, expected: int) -> None:
    assert (
        download_allowance(
            upload_limit=DEFAULT_MAX_UPLOAD_BYTES,
            parser_limit=MAX_IMPORT_BYTES,
            charged_bytes=charged,
            reserved_bytes=reserved,
        )
        == expected
    )
    assert (
        download_allowance(
            upload_limit=MAX_IMPORT_BYTES,
            parser_limit=DEFAULT_MAX_UPLOAD_BYTES,
            charged_bytes=charged,
            reserved_bytes=reserved,
        )
        == expected
    )


@pytest.mark.parametrize("reserved", [-1, True, MAX_IMPORT_BYTES + 1])
def test_invalid_byte_accounting(reserved: int) -> None:
    with pytest.raises(ValueError):
        download_allowance(
            upload_limit=1024, parser_limit=1024, charged_bytes=0, reserved_bytes=reserved
        )
