"""Source policy and durable byte accounting without EDGAR or a database."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from investment_research.infrastructure.database.sec_sources import _settle, _WorkRows
from investment_research.modules.sec.downloads import (
    SecOriginalSizeError,
    SecUnsupportedFormatError,
)
from investment_research.modules.sec.import_limits import MAX_IMPORT_BYTES
from investment_research.modules.sec.persistence import (
    SecImportFilingRow,
    SecImportItemRow,
    SecImportJobRow,
)
from investment_research.modules.sec.sources import (
    SecDownloadLimits,
    SecImportBudgetError,
    SecSourceConflictError,
    SecSourceUnavailableError,
    SecSourceWork,
    check_source_metadata,
)
from tests.unit.test_sec_download import target


@pytest.mark.parametrize(
    ("upload", "parser", "available", "expected"),
    [(100, 200, 300, 100), (200, 100, 300, 100), (200, 200, 80, 80)],
)
def test_allowance_includes_sibling_reservations(
    upload: int, parser: int, available: int, expected: int
) -> None:
    limits = SecDownloadLimits(upload, parser)
    budget = limits.reserve(None, charged=MAX_IMPORT_BYTES - available - 10, reserved=10)
    assert budget.remaining == expected
    with pytest.raises(SecOriginalSizeError):
        limits.reserve(min(upload, parser) + 1, charged=0, reserved=0)
    with pytest.raises(SecImportBudgetError):
        limits.reserve(11, charged=MAX_IMPORT_BYTES - 20, reserved=10)
    with pytest.raises(SecImportBudgetError):
        limits.reserve(None, charged=MAX_IMPORT_BYTES, reserved=0)


@pytest.mark.parametrize(
    ("archive", "sequence", "kind", "index_size", "actual"),
    [
        ("0000000043", 3, "EX-99.2", 100, 100),
        ("0000000042", 4, "EX-99.2", 100, 100),
        ("0000000042", 3, "EX-99.1", 100, 100),
        ("0000000042", 3, "EX-99.2", 101, 100),
        ("0000000042", 3, "EX-99.2", None, 101),
    ],
)
def test_conflicting_source_requires_review(
    archive: str, sequence: int, kind: str, index_size: int | None, actual: int
) -> None:
    with pytest.raises(SecSourceConflictError):
        check_source_metadata(
            target(size_bytes=100),
            archive_cik=archive,
            sequence=sequence,
            document_type=kind,
            index_size=index_size,
            actual_size=actual,
        )


def test_unknown_index_size_and_html_gate() -> None:
    check_source_metadata(
        target(),
        archive_cik="0000000042",
        sequence=3,
        document_type="EX-99.2",
        index_size=None,
        actual_size=100,
    )
    with pytest.raises(SecUnsupportedFormatError):
        SecSourceWork(uuid4(), 1, uuid4(), 0, target(0)).validate_target()


@pytest.mark.parametrize(("read", "charged"), [(0, 0), (7, 7), (10, 10), (None, 10)])
def test_settlement_preserves_siblings_and_cannot_repeat(read: int | None, charged: int) -> None:
    job = SecImportJobRow(charged_bytes=25, reserved_bytes=15)
    item = SecImportItemRow(reserved_bytes=10)
    _settle(job, item, read)
    assert (job.charged_bytes, job.reserved_bytes, item.reserved_bytes) == (25 + charged, 5, 0)
    with pytest.raises(SecSourceUnavailableError):
        _settle(job, item, read)


def test_filing_lease_requires_live_matching_generation_token_and_running_item() -> None:
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=30)
    work = SecSourceWork(uuid4(), 2, uuid4(), 0, target())
    rows = _WorkRows(
        SecImportJobRow(),
        SecImportFilingRow(generation=2, lease_token=work.lease_token, lease_expires_at=expiry),
        SecImportItemRow(status="RUNNING"),
        None,
    )
    assert rows.require_lease(work, now) == expiry
    for stale in (replace(work, generation=1), replace(work, lease_token=uuid4())):
        with pytest.raises(SecSourceUnavailableError):
            rows.require_lease(stale, now)
    with pytest.raises(SecSourceUnavailableError):
        rows.require_lease(work, expiry)
    rows.item.status = "CAPTURED"
    with pytest.raises(SecSourceUnavailableError):
        rows.require_lease(work, now)
