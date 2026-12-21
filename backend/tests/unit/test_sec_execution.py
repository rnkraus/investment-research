"""SEC worker checkpoints with synthetic selections and no external traffic."""

from unittest.mock import Mock
from uuid import uuid4

import pytest

from investment_research.modules.delivery.contracts import SecFilingJobV1
from investment_research.modules.documents.domain import DocumentCategory
from investment_research.modules.sec import (
    SecHttpError,
    SecOperationBudgetError,
    SecTransportError,
    execution,
)
from investment_research.modules.sec.application import SecSelectionError
from investment_research.modules.sec.execution import ExecuteSecFilingService, FilingLease
from investment_research.modules.sec.sources import SecSourceConflictError, SecSourceReuse
from tests.unit.test_document_capture import make_context
from tests.unit.test_sec_download import target
from tests.unit.test_sec_filing_service import SELECTION


def setup_job() -> tuple[FilingLease, Mock, ExecuteSecFilingService]:
    context = make_context()
    job = SecFilingJobV1(
        schema_version="sec-filing.v1",
        workspace_id=context.workspace_id,
        filing_id=uuid4(),
        generation=1,
    )
    first = SELECTION.model_copy(update={"filename": "other.pdf", "sequence": 5})
    lease = FilingLease(context, job, uuid4(), ((1, first), (3, SELECTION)))
    deps = Mock()
    deps.store.claim.return_value = lease
    deps.resolver.resolve_documents.return_value = (
        target(filename="other.pdf", sequence=5),
        target(),
    )
    return (
        lease,
        deps,
        ExecuteSecFilingService(
            deps.store,
            deps.resolver,
            deps.reservations,
            deps.archive,
            DocumentCategory.EARNINGS_BRIEF,
        ),
    )


def test_foreign_duplicate_or_stale_delivery_cannot_resolve() -> None:
    lease, d, s = setup_job()
    s.execute(make_context(), lease.job.model_copy(update={"workspace_id": uuid4()}))
    d.store.claim.assert_not_called()
    d.store.claim.return_value = None
    s.execute(lease.context, lease.job)
    d.resolver.resolve_documents.assert_not_called()


@pytest.mark.parametrize(
    ("error", "code", "delay"),
    [
        (SecSelectionError(), "SELECTION_INVALID", 0),
        (SecHttpError(403), "ACCESS_DENIED", 0),
        (SecOperationBudgetError(), "METADATA_BUDGET", 30),
        (SecTransportError(), "DEPENDENCY_UNAVAILABLE", 30),
        (SecHttpError(429, retry_after_seconds=720), "RATE_LIMITED", 720),
    ],
)
def test_one_failed_resolution_covers_all_due_items(
    error: Exception, code: str, delay: int
) -> None:
    lease, d, s = setup_job()
    d.resolver.resolve_documents.side_effect = error
    s.execute(lease.context, lease.job)
    d.resolver.resolve_documents.assert_called_once_with(tuple(sel for _, sel in lease.pending))
    d.reservations.reserve.assert_not_called()
    d.store.fail_resolution.assert_called_once_with(lease, code, delay)
    d.store.start.assert_not_called()
    d.store.finish.assert_not_called()


def test_html_is_rejected_before_reservation_and_pdf_continues() -> None:
    lease, d, s = setup_job()
    d.resolver.resolve_documents.return_value = (target(0), target())
    s.execute(lease.context, lease.job)
    d.store.fail.assert_called_once_with(lease, 1, "UNSUPPORTED_FORMAT", 0)
    d.store.start.assert_called_once_with(lease, 3)
    d.reservations.reserve.assert_called_once()
    d.archive.capture.assert_called_once()
    d.store.finish.assert_called_once_with(lease)


def test_conflict_and_reuse_do_not_download() -> None:
    lease, d, s = setup_job()
    d.reservations.reserve.side_effect = [SecSourceConflictError(), Mock(spec=SecSourceReuse)]
    s.execute(lease.context, lease.job)
    d.store.fail.assert_called_once_with(lease, 1, "SOURCE_CONFLICT", 0)
    d.archive.capture.assert_not_called()
    d.store.finish.assert_called_once_with(lease)


def test_cooldown_releases_reservation_and_defers_sibling() -> None:
    lease, d, s = setup_job()
    d.archive.capture.side_effect = SecHttpError(429)
    s.execute(lease.context, lease.job)
    d.reservations.release.assert_called_once_with(
        lease.context, d.reservations.reserve.return_value
    )
    d.store.fail.assert_called_once_with(lease, 1, "RATE_LIMITED", 600)
    d.store.start.assert_not_called()
    d.store.finish.assert_called_once_with(lease, 600)


def test_yield_before_next_download(monkeypatch: pytest.MonkeyPatch) -> None:
    lease, d, s = setup_job()
    monkeypatch.setattr(
        execution, "monotonic", Mock(side_effect=[0, execution.SOFT_LIMIT_SECONDS - 1])
    )
    s.execute(lease.context, lease.job)
    d.archive.capture.assert_called_once()
    d.store.start.assert_not_called()
    d.store.finish.assert_called_once_with(lease)


def test_uncertain_commit_leaves_claim_for_repair() -> None:
    lease, d, s = setup_job()
    d.archive.capture.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        s.execute(lease.context, lease.job)
    d.reservations.release.assert_not_called()
    d.store.finish.assert_not_called()
