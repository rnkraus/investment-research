"""Application-owned input and safe summary contracts for company creation."""

import json
import unicodedata
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from investment_research.modules.companies.domain import (
    COMPANY_ALIAS_LIMIT,
    Company,
    CompanyAlias,
    CompanyName,
    CompanyTicker,
    company_name_key,
    unique_aliases,
)

COMPANY_LIST_ORDER_VERSION: Final = "companies-name-v1"


class CreateCompanyCommand(BaseModel):
    """Accept display metadata while leaving identity, actor, and workspace to the server."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: CompanyName
    ticker: CompanyTicker | None = None


class UpdateCompanyTickerCommand(BaseModel):
    """Replace the optional ticker with a symbol or an explicit null."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    ticker: CompanyTicker | None


class UpdateCompanyDetailsCommand(BaseModel):
    """Change supplied fields only. A null ticker or an empty list of names clears the field."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: CompanyName | SkipJsonSchema[None] = None
    ticker: CompanyTicker | None = None
    also_known_as: (
        Annotated[tuple[CompanyAlias, ...], Field(max_length=COMPANY_ALIAS_LIMIT)]
        | SkipJsonSchema[None]
    ) = None

    @field_validator("also_known_as")
    @classmethod
    def drop_repeated_names(
        cls, value: tuple[CompanyAlias, ...] | None
    ) -> tuple[CompanyAlias, ...] | None:
        return None if value is None else unique_aliases(value)

    @model_validator(mode="after")
    def require_valid_changes(self) -> Self:
        if not self.model_fields_set or any(
            field in self.model_fields_set and getattr(self, field) is None
            for field in ("name", "also_known_as")
        ):
            raise ValueError("provide a change and keep the company name nonempty")
        return self


class CompanySummary(BaseModel):
    """Expose company identity and display metadata without internal comparison keys."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    company_id: UUID
    name: CompanyName
    ticker: CompanyTicker | None = None
    also_known_as: tuple[CompanyAlias, ...] = Field(
        default_factory=tuple, exclude_if=lambda names: not names
    )
    created_at: AwareDatetime

    @classmethod
    def from_company(cls, company: Company) -> Self:
        return cls(
            company_id=company.id,
            name=company.name,
            ticker=company.ticker,
            also_known_as=company.also_known_as,
            created_at=company.created_at,
        )

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        """Expose the creation instant in canonical UTC."""

        return value.astimezone(UTC)


class UnusedCompanies(BaseModel):
    """Companies without any linked document. A long list is cut and says so."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    items: tuple[CompanySummary, ...] = Field(max_length=100)
    has_more: bool


class CompanyListCursor(BaseModel):
    """An untrusted continuation position containing no company name or search text."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    version: Literal["companies-name-v1"] = COMPANY_LIST_ORDER_VERSION
    company_id: UUID
    query_fingerprint: str = Field(
        strict=True, min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$"
    )


class CompanyListQuery(BaseModel):
    """Bound literal name discovery without accepting a client-owned workspace."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    q: CompanyName | None = None
    assigned_only: bool = False
    page_size: int = Field(default=20, ge=1, le=100, strict=True)
    after: CompanyListCursor | None = None

    @field_validator("q", mode="before")
    @classmethod
    def normalize_blank_query(cls, value: object) -> object:
        """Treat blank text as absent while preserving name rules against control characters."""

        if isinstance(value, str) and not value.strip():
            if any(unicodedata.category(character) == "Cc" for character in value):
                raise ValueError("company search contains unsupported characters")
            return None
        return value

    @property
    def normalized_query(self) -> str | None:
        """Match the same Unicode comparison semantics as stored company names."""

        return None if self.q is None else company_name_key(self.q)

    def fingerprint(self, workspace_id: UUID) -> str:
        """Bind a position to trusted scope, normalized filters, size, and fixed ordering."""

        payload = json.dumps(
            [
                COMPANY_LIST_ORDER_VERSION,
                str(workspace_id),
                self.normalized_query,
                self.page_size,
                self.assigned_only,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        return sha256(payload.encode("utf-8")).hexdigest()


class CompanyListPage(BaseModel):
    """Return safe bounded summaries and an optional continuation position."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    items: tuple[CompanySummary, ...] = Field(max_length=100)
    next_cursor: CompanyListCursor | None = None
