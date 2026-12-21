"""Transactional admission of explicitly confirmed manual SEC selections."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol
from uuid import UUID, uuid4

from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.import_contracts import SecImportRequest
from investment_research.modules.sec.import_limits import MAX_OPEN_IMPORTS_PER_WORKSPACE


class SecImportConflictError(Exception):
    """The request ID already identifies a different ordered selection."""


class SecImportCapacityError(Exception):
    """The workspace has reached its open import limit."""


class SecImportAdmission(Protocol):
    """Bound to a single workspace and transaction, including its admission lock."""

    def find_request(self, request_id: UUID) -> tuple[UUID, str] | None: ...

    def count_open_jobs(self) -> int: ...

    def add(self, import_id: UUID, request: SecImportRequest) -> None: ...


type AdmissionFactory = Callable[[WorkspaceContext], AbstractContextManager[SecImportAdmission]]


class ConfirmSecImportService:
    def __init__(self, admission: AdmissionFactory) -> None:
        self._admission = admission

    def confirm(self, context: WorkspaceContext, request: SecImportRequest) -> UUID:
        """Return the committed job ID, including on replay after a lost response."""
        with self._admission(context) as admission:
            existing = admission.find_request(request.request_id)
            if existing is not None:
                import_id, fingerprint = existing
                if fingerprint != request.fingerprint:
                    raise SecImportConflictError("SEC import request ID already used")
            else:
                if admission.count_open_jobs() >= MAX_OPEN_IMPORTS_PER_WORKSPACE:
                    raise SecImportCapacityError("Too many open SEC imports")
                import_id = uuid4()
                admission.add(import_id, request)
        return import_id
