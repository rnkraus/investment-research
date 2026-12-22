"""Read and replace a document's manually reviewed company set."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from investment_research.modules.companies.contracts import CompanySummary
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.sec.import_contracts import SecGroupChoice

COMPANY_ASSIGNMENT_LIMIT = 20
MAX_ASSIGNMENT_REVISION = 2**63 - 1


class ReviewedIssuer(SecGroupChoice):
    """Allow UUID strings from FastAPI's decoded JSON request bodies."""

    company_id: UUID | None = Field(strict=False)


class CompanySelection(BaseModel):
    """Local groups and explicitly reviewed SEC directory choices in one bounded set."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    company_ids: tuple[UUID, ...] = Field(max_length=COMPANY_ASSIGNMENT_LIMIT)
    sec_groups: tuple[ReviewedIssuer, ...] = Field(
        default_factory=tuple, max_length=COMPANY_ASSIGNMENT_LIMIT
    )

    @model_validator(mode="after")
    def require_distinct_companies(self) -> Self:
        ids = [*self.company_ids, *(g.company_id for g in self.sec_groups if g.company_id)]
        if len(self.company_ids) + len(self.sec_groups) > COMPANY_ASSIGNMENT_LIMIT:
            raise ValueError("too many companies")
        if len(ids) != len(set(ids)) or len({g.cik for g in self.sec_groups}) != len(
            self.sec_groups
        ):
            raise ValueError("company assignments require distinct company IDs and CIKs")
        return self


class ReplaceDocumentCompaniesCommand(CompanySelection):
    """Replace the complete set using the version and revision observed by the caller."""

    expected_document_version_id: UUID
    expected_revision: int = Field(strict=True, ge=0, le=MAX_ASSIGNMENT_REVISION)


class CompanyEditTarget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    document_id: UUID
    expected_document_version_id: UUID
    expected_revision: int = Field(strict=True, ge=0, le=MAX_ASSIGNMENT_REVISION)


class EditDocumentCompanies(CompanySelection):
    """Apply a delta, never replace unrelated links with a common snapshot."""

    targets: tuple[CompanyEditTarget, ...] = Field(min_length=1, max_length=100)
    remove_company_id: UUID | None = None
    remove_company_ids: tuple[UUID, ...] = Field(default_factory=tuple, max_length=500)

    @model_validator(mode="after")
    def check_targets(self) -> Self:
        if len({item.document_id for item in self.targets}) != len(self.targets):
            raise ValueError("duplicate document")
        removals = set(self.remove_company_ids)
        if len(removals) != len(self.remove_company_ids) or (removals and self.remove_company_id):
            raise ValueError("ambiguous company removals")
        if not (removals or self.remove_company_id or self.company_ids or self.sec_groups):
            raise ValueError("empty edit")
        if self.remove_company_id:
            removals.add(self.remove_company_id)
        if removals.intersection(self.company_ids) or any(
            g.company_id in removals for g in self.sec_groups
        ):
            raise ValueError("cannot add and remove the same company")
        return self


class CompanyEditResult(BaseModel):
    changed: int = Field(ge=0, le=100)


class DocumentCompanyAssignment(BaseModel):
    """A coherent snapshot of the current document and its company links."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    document_id: UUID
    document_version_id: UUID
    revision: int = Field(ge=0, le=MAX_ASSIGNMENT_REVISION)
    companies: tuple[CompanySummary, ...] = Field(max_length=COMPANY_ASSIGNMENT_LIMIT)


class CompanyAssignmentUnavailableError(Exception):
    """Return the same failure for missing, foreign, or excluded targets."""


class CompanyAssignmentConflictError(Exception):
    """Require the caller to reload a stale or exhausted edit revision."""


class DocumentCompanyRepository(Protocol):
    def read(
        self, context: WorkspaceContext, document_id: UUID, *, for_update: bool = False
    ) -> DocumentCompanyAssignment | None: ...

    def resolve_selection(
        self, context: WorkspaceContext, selection: CompanySelection, now: datetime
    ) -> tuple[CompanySummary, ...]: ...

    def apply_changes(
        self,
        context: WorkspaceContext,
        document_id: UUID,
        *,
        removed: set[UUID],
        added: set[UUID],
        revision: int,
        reviewed_at: datetime,
    ) -> None: ...


type DocumentCompanyTransaction = Callable[[], AbstractContextManager[DocumentCompanyRepository]]


class DocumentCompanyService:
    def __init__(
        self,
        transaction: DocumentCompanyTransaction,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._transaction = transaction
        self._clock = clock or (lambda: datetime.now(UTC))

    def get(self, context: WorkspaceContext, document_id: UUID) -> DocumentCompanyAssignment:
        with self._transaction() as repository:
            assignment = repository.read(context, document_id)
            if assignment is None:
                raise CompanyAssignmentUnavailableError("document is unavailable")
        return assignment

    def replace(
        self, context: WorkspaceContext, document_id: UUID, command: ReplaceDocumentCompaniesCommand
    ) -> DocumentCompanyAssignment:
        with self._transaction() as repository:
            current = repository.read(context, document_id, for_update=True)
            if current is None:
                raise CompanyAssignmentUnavailableError("document is unavailable")
            if (
                current.document_version_id != command.expected_document_version_id
                or current.revision != command.expected_revision
            ):
                raise CompanyAssignmentConflictError("company assignment has changed")

            previous_ids = {company.company_id for company in current.companies}
            now = self._clock()
            companies = repository.resolve_selection(context, command, now)
            requested_ids = {company.company_id for company in companies}
            if previous_ids == requested_ids:
                return current
            if current.revision == MAX_ASSIGNMENT_REVISION:
                raise CompanyAssignmentConflictError("company assignment revision is exhausted")
            revision = current.revision + 1
            repository.apply_changes(
                context,
                document_id,
                removed=previous_ids - requested_ids,
                added=requested_ids - previous_ids,
                revision=revision,
                reviewed_at=now,
            )
            return DocumentCompanyAssignment(
                document_id=document_id,
                document_version_id=current.document_version_id,
                revision=revision,
                companies=companies,
            )

    def edit_many(
        self, context: WorkspaceContext, command: EditDocumentCompanies
    ) -> CompanyEditResult:
        """Lock overlapping batches in stable order and validate all targets before writing."""
        with self._transaction() as repository:
            snapshots = []
            for target in sorted(command.targets, key=lambda item: item.document_id):
                current = repository.read(context, target.document_id, for_update=True)
                if current is None:
                    raise CompanyAssignmentUnavailableError
                if current.document_version_id != target.expected_document_version_id or (
                    current.revision != target.expected_revision
                ):
                    raise CompanyAssignmentConflictError
                snapshots.append(current)
            now = self._clock()
            additions = {
                company.company_id
                for company in repository.resolve_selection(context, command, now)
            }
            removals = set(command.remove_company_ids)
            if command.remove_company_id:
                removals.add(command.remove_company_id)
            linked = {c.company_id for snapshot in snapshots for c in snapshot.companies}
            if not removals.issubset(linked) or removals & additions:
                raise CompanyAssignmentConflictError
            changed = 0
            for snapshot in snapshots:
                previous = {c.company_id for c in snapshot.companies}
                removed = removals & previous
                if command.remove_company_id and not removed:
                    raise CompanyAssignmentConflictError
                updated = (previous - removed) | additions
                if not updated:
                    raise CompanyAssignmentConflictError
                if updated == previous:
                    continue
                if (
                    len(updated) > COMPANY_ASSIGNMENT_LIMIT
                    or snapshot.revision == MAX_ASSIGNMENT_REVISION
                ):
                    raise CompanyAssignmentConflictError
                repository.apply_changes(
                    context,
                    snapshot.document_id,
                    removed=removed,
                    added=updated - previous,
                    revision=snapshot.revision + 1,
                    reviewed_at=now,
                )
                changed += 1
        return CompanyEditResult(changed=changed)
