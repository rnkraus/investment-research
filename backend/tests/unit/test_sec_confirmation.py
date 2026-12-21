"""Admission decisions are independent of EDGAR, broker and object storage."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.confirmation import (
    ConfirmSecImportService,
    SecImportAdmission,
    SecImportCapacityError,
    SecImportConflictError,
)
from investment_research.modules.sec.import_contracts import SecImportRequest
from tests.unit.test_sec_filing_service import SELECTION
from tests.unit.test_sec_import_contracts import body


class Admission:
    def __init__(self) -> None:
        self.existing: tuple[UUID, str] | None = None
        self.open_jobs = 0
        self.added: list[tuple[UUID, SecImportRequest]] = []
        self.context = WorkspaceContext(workspace_id=uuid4(), user_id=uuid4())
        self.fail_commit = False

    @contextmanager
    def transaction(self, context: WorkspaceContext) -> Iterator[SecImportAdmission]:
        assert context == self.context
        yield self
        if self.fail_commit:
            raise RuntimeError("Commit failed")

    def find_request(self, request_id: UUID) -> tuple[UUID, str] | None:
        assert request_id == REQUEST.request_id
        return self.existing

    def count_open_jobs(self) -> int:
        assert self.existing is None
        return self.open_jobs

    def add(self, import_id: UUID, request: SecImportRequest) -> None:
        self.added.append((import_id, request))


REQUEST = SecImportRequest.from_body(body(SELECTION))


def test_replay_and_conflict_precede_capacity() -> None:
    store = Admission()
    service = ConfirmSecImportService(store.transaction)
    store.open_jobs = 2
    existing = uuid4()
    store.existing = (existing, REQUEST.fingerprint)
    assert service.confirm(store.context, REQUEST) == existing
    changed = SecImportRequest.from_body(
        body(SELECTION.model_copy(update={"filename": "other.pdf"}), request_id=REQUEST.request_id)
    )
    with pytest.raises(SecImportConflictError):
        service.confirm(store.context, changed)
    store.existing = None
    with pytest.raises(SecImportCapacityError):
        service.confirm(store.context, REQUEST)
    assert not store.added


def test_new_job_returns_only_after_commit() -> None:
    store = Admission()
    store.open_jobs = 1
    service = ConfirmSecImportService(store.transaction)
    job_id = service.confirm(store.context, REQUEST)
    assert store.added == [(job_id, REQUEST)]
    store.fail_commit = True
    with pytest.raises(RuntimeError, match="Commit failed"):
        service.confirm(store.context, REQUEST)


def test_confirmation_rejects_sequence_overflow_before_persistence() -> None:
    maximum = 2**63 - 1
    request = SecImportRequest.from_body(body(SELECTION.model_copy(update={"sequence": maximum})))
    assert request.selections[0].sequence == maximum
    with pytest.raises(ValidationError, match="sequence exceeds"):
        SecImportRequest.from_body(body(SELECTION.model_copy(update={"sequence": maximum + 1})))
