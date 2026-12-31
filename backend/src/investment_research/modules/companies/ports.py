"""Application-owned storage boundary for workspace-scoped company identity."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol
from uuid import UUID

from investment_research.modules.companies.contracts import (
    CompanyListPage,
    CompanyListQuery,
    UnusedCompanies,
    UpdateCompanyDetailsCommand,
)
from investment_research.modules.companies.domain import Company, CompanyName
from investment_research.modules.identity.domain import WorkspaceContext


class CompanyNameConflictError(Exception):
    """Report a name or symbol already used by a company without exposing storage diagnostics."""


class CompanyInUseError(Exception):
    """Refuse to delete a company that a document still names."""


class CompanyCommitUncertainError(Exception):
    """Do not claim success or retry automatically after an uncertain commit."""


class InvalidCompanyCursorError(Exception):
    """Reject incompatible or unavailable positions without revealing their original scope."""


class CompanyRepository(Protocol):
    """Stage company writes and scoped reads inside a caller-owned transaction."""

    def add(self, context: WorkspaceContext, company: Company) -> None:
        """Stage company creation without committing or trusting a submitted scope."""

    def get_by_id(self, context: WorkspaceContext, company_id: UUID) -> Company | None:
        """Return a scoped company or the same absence for unknown and foreign IDs."""

    def get_by_name(self, context: WorkspaceContext, name: CompanyName) -> Company | None:
        """Resolve an exact normalized name within the trusted workspace."""

    def update_details(
        self, context: WorkspaceContext, company_id: UUID, command: UpdateCompanyDetailsCommand
    ) -> Company | None:
        """Stage display metadata changes for the scoped company."""

    def list_companies(self, context: WorkspaceContext, query: CompanyListQuery) -> CompanyListPage:
        """Apply trusted scope and literal filtering before bounded keyset pagination."""


class UnusedCompanyStore(Protocol):
    """Show and remove companies that no document uses."""

    def list_unused(self, context: WorkspaceContext) -> UnusedCompanies:
        """Return a bounded list from the trusted workspace."""

    def delete(self, context: WorkspaceContext, company_id: UUID) -> bool:
        """Return whether the scoped company existed. Raise if a document uses it."""


class CompanyUnitOfWork(Protocol):
    """Expose a scoped repository for one short read or atomic creation."""

    @property
    def companies(self) -> CompanyRepository:
        """Return the repository bound to this unit's session."""


type CompanyUnitOfWorkFactory = Callable[[], AbstractContextManager[CompanyUnitOfWork]]
