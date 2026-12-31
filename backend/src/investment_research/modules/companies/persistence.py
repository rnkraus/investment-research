"""SQLAlchemy mapping and scoped repository for canonical company identities."""

from datetime import datetime
from typing import Self
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    and_,
    delete,
    func,
    insert,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, foreign, mapped_column, relationship
from sqlalchemy.sql import ColumnElement

from investment_research.infrastructure.database.base import Base
from investment_research.modules.companies.contracts import (
    CompanyListCursor,
    CompanyListPage,
    CompanyListQuery,
    CompanySummary,
    UpdateCompanyDetailsCommand,
)
from investment_research.modules.companies.domain import (
    COMPANY_NAME_KEY_MAX_LENGTH,
    COMPANY_NAME_MAX_LENGTH,
    COMPANY_TICKER_MAX_LENGTH,
    Company,
    CompanyName,
    CompanyNameIntegrityError,
    CompanyScopeError,
    company_name_key,
)
from investment_research.modules.companies.ports import (
    CompanyNameConflictError,
    InvalidCompanyCursorError,
)
from investment_research.modules.identity.domain import WorkspaceContext


class CompanyAliasRow(Base):
    """A further name or symbol of one company. A workspace uses each of them only once."""

    __tablename__ = "company_aliases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "company_id"],
            ["companies.workspace_id", "companies.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("char_length(name) > 1 AND name = btrim(name)", name="valid_name"),
        CheckConstraint("position >= 0", name="valid_position"),
        Index(None, "workspace_id", "company_id"),
    )

    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    normalized_name: Mapped[str] = mapped_column(
        String(COMPANY_NAME_KEY_MAX_LENGTH, collation="C"), primary_key=True
    )
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(COMPANY_NAME_MAX_LENGTH), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class CompanyRow(Base):
    """Persist one company with scoped uniqueness on its application-derived name key."""

    __tablename__ = "companies"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "normalized_name"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="RESTRICT"),
        CheckConstraint("char_length(name) > 0 AND name = btrim(name)", name="non_empty_name"),
        CheckConstraint("ticker ~ '^[A-Z0-9][A-Z0-9.-]*$'", name="ticker_format"),
        CheckConstraint(
            "char_length(normalized_name) > 0 AND normalized_name = btrim(normalized_name)",
            name="non_empty_normalized_name",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(COMPANY_NAME_MAX_LENGTH), nullable=False)
    ticker: Mapped[str | None] = mapped_column(String(COMPANY_TICKER_MAX_LENGTH, collation="C"))
    normalized_name: Mapped[str] = mapped_column(
        String(COMPANY_NAME_KEY_MAX_LENGTH, collation="C"), nullable=False
    )
    created_by: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Without an explicit join SQLAlchemy resolves every foreign key of this table. That fails in
    # a process that has not loaded the workspaces, such as a maintenance command.
    aliases: Mapped[list[CompanyAliasRow]] = relationship(
        primaryjoin=lambda: and_(
            CompanyRow.workspace_id == foreign(CompanyAliasRow.workspace_id),
            CompanyRow.id == foreign(CompanyAliasRow.company_id),
        ),
        lazy="selectin",
        order_by=CompanyAliasRow.position,
        viewonly=True,
    )

    @classmethod
    def from_domain(cls, company: Company) -> Self:
        """Derive the comparison key from the validated display name before staging."""

        return cls(
            id=company.id,
            workspace_id=company.workspace_id,
            name=company.name,
            ticker=company.ticker,
            normalized_name=company.normalized_name,
            created_by=company.created_by,
            created_at=company.created_at,
        )

    def to_domain(self) -> Company:
        """Reject inconsistent stored name data rather than silently accepting it."""

        company = Company(
            id=self.id,
            workspace_id=self.workspace_id,
            name=self.name,
            ticker=self.ticker,
            also_known_as=tuple(alias.name for alias in self.aliases),
            created_by=self.created_by,
            created_at=self.created_at,
        )
        if self.name != company.name or self.normalized_name != company.normalized_name:
            raise CompanyNameIntegrityError("stored company name is inconsistent")
        return company


class SqlAlchemyCompanyRepository:
    """Use one caller-owned session without committing or accessing other module tables."""

    def __init__(self, session: Session, *, assigned: ColumnElement[bool] | None = None) -> None:
        self._session = session
        self._assigned = assigned

    def add(self, context: WorkspaceContext, company: Company) -> None:
        """Validate trusted ownership before staging; the database arbitrates duplicates."""

        if company.workspace_id != context.workspace_id or company.created_by != context.user_id:
            raise CompanyScopeError("company write is outside the trusted context")
        self._require_free_names(
            context, company.id, names=(company.name, company.ticker), aliases=()
        )
        self._session.add(CompanyRow.from_domain(company))

    def get_by_id(self, context: WorkspaceContext, company_id: UUID) -> Company | None:
        """Never resolve another workspace's company from its UUID alone."""

        row = self._session.scalar(
            select(CompanyRow).where(
                CompanyRow.workspace_id == context.workspace_id,
                CompanyRow.id == company_id,
            )
        )
        return None if row is None else row.to_domain()

    def get_by_name(self, context: WorkspaceContext, name: CompanyName) -> Company | None:
        """Find an exact comparison-key match without cross-workspace equivalence."""

        row = self._session.scalar(
            select(CompanyRow).where(
                CompanyRow.workspace_id == context.workspace_id,
                CompanyRow.normalized_name == company_name_key(name),
            )
        )
        return None if row is None else row.to_domain()

    def list_companies(self, context: WorkspaceContext, query: CompanyListQuery) -> CompanyListPage:
        """Filter before limiting; resolve continuation names only from scoped canonical rows."""

        fingerprint = query.fingerprint(context.workspace_id)
        term = query.normalized_query
        statement = select(CompanyRow).where(CompanyRow.workspace_id == context.workspace_id)
        if query.assigned_only:
            if self._assigned is None:
                raise RuntimeError("company assignment filter unavailable")
            statement = statement.where(self._assigned)
        anchor = None
        if query.after is not None:
            if query.after.query_fingerprint != fingerprint:
                raise InvalidCompanyCursorError("company cursor is invalid")
            anchor = self._session.scalar(statement.where(CompanyRow.id == query.after.company_id))
            if anchor is None or (
                term is not None
                and term not in anchor.normalized_name
                and term not in (anchor.ticker or "").lower()
                and not any(term in alias.normalized_name for alias in anchor.aliases)
            ):
                raise InvalidCompanyCursorError("company cursor is invalid")

        statement = statement.order_by(CompanyRow.normalized_name.asc(), CompanyRow.id.asc()).limit(
            query.page_size + 1
        )
        if term is not None:
            statement = statement.where(
                or_(
                    CompanyRow.normalized_name.contains(term, autoescape=True),
                    func.lower(CompanyRow.ticker).contains(term, autoescape=True),
                    select(CompanyAliasRow.company_id)
                    .where(
                        CompanyAliasRow.workspace_id == CompanyRow.workspace_id,
                        CompanyAliasRow.company_id == CompanyRow.id,
                        CompanyAliasRow.normalized_name.contains(term, autoescape=True),
                    )
                    .exists(),
                )
            )
        if anchor is not None:
            statement = statement.where(
                tuple_(CompanyRow.normalized_name, CompanyRow.id)
                > (anchor.normalized_name, anchor.id)
            )

        rows = self._session.scalars(statement).all()
        companies = tuple(row.to_domain() for row in rows[: query.page_size])
        items = tuple(CompanySummary.from_company(company) for company in companies)
        cursor = (
            CompanyListCursor(company_id=items[-1].company_id, query_fingerprint=fingerprint)
            if len(rows) > query.page_size
            else None
        )
        return CompanyListPage(items=items, next_cursor=cursor)

    def update_details(
        self, context: WorkspaceContext, company_id: UUID, command: UpdateCompanyDetailsCommand
    ) -> Company | None:
        self._require_free_names(
            context,
            company_id,
            names=(command.name, command.ticker),
            aliases=command.also_known_as or (),
        )
        changes: dict[str, str | None] = {}
        if command.name is not None:
            changes.update(name=command.name, normalized_name=company_name_key(command.name))
        if "ticker" in command.model_fields_set:
            changes["ticker"] = command.ticker
        owned = (CompanyRow.workspace_id == context.workspace_id, CompanyRow.id == company_id)
        if changes:
            self._session.execute(
                update(CompanyRow)
                .where(*owned)
                .values(**changes)
                .execution_options(synchronize_session=False)
            )
        # The lock lets two edits of the same company replace its names one after the other.
        row = self._session.scalar(select(CompanyRow).where(*owned).with_for_update())
        if row is None:
            return None
        if command.also_known_as is not None:
            self._session.execute(
                delete(CompanyAliasRow)
                .where(
                    CompanyAliasRow.workspace_id == context.workspace_id,
                    CompanyAliasRow.company_id == company_id,
                )
                .execution_options(synchronize_session=False)
            )
            if command.also_known_as:
                self._session.execute(
                    insert(CompanyAliasRow),
                    [
                        {
                            "workspace_id": context.workspace_id,
                            "company_id": company_id,
                            "normalized_name": company_name_key(name),
                            "name": name,
                            "position": position,
                        }
                        for position, name in enumerate(command.also_known_as)
                    ],
                )
            self._session.expire(row, ["aliases"])
        return row.to_domain()

    def _require_free_names(
        self,
        context: WorkspaceContext,
        company_id: UUID,
        *,
        names: tuple[str | None, ...],
        aliases: tuple[str, ...],
    ) -> None:
        """Reject a name that would make it unclear which company a question means.

        The database arbitrates equal names and equal aliases. This covers the pairs between.
        """

        alias_keys = {company_name_key(alias) for alias in aliases}
        name_keys = {company_name_key(name) for name in names if name is not None}
        taken = self._session.scalar(
            select(
                or_(
                    select(CompanyAliasRow.company_id)
                    .where(
                        CompanyAliasRow.workspace_id == context.workspace_id,
                        CompanyAliasRow.company_id != company_id,
                        CompanyAliasRow.normalized_name.in_(alias_keys | name_keys),
                    )
                    .exists(),
                    select(CompanyRow.id)
                    .where(
                        CompanyRow.workspace_id == context.workspace_id,
                        CompanyRow.id != company_id,
                        or_(
                            CompanyRow.normalized_name.in_(alias_keys),
                            func.lower(CompanyRow.ticker).in_(alias_keys),
                        ),
                    )
                    .exists(),
                )
            )
        )
        if taken:
            raise CompanyNameConflictError("company name already exists")
