"""Immutable public EDGAR identities, independent of workspace company records."""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from investment_research.modules.companies.domain import CompanyName, CompanyTicker


def normalize_cik(value: object) -> str:
    """Accept positive directory integers or ASCII digits and preserve ten-digit CIKs."""
    if type(value) is int and 0 < value < 10**10:
        return f"{value:010d}"
    if (
        isinstance(value, str)
        and 1 <= len(value) <= 10
        and value.isascii()
        and value.isdecimal()
        and value.strip("0")
    ):
        return value.zfill(10)
    raise ValueError("Invalid SEC CIK")


SecCik = Annotated[str, BeforeValidator(normalize_cik)]


class _SecRecord(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class SecIssuer(_SecRecord):
    cik: SecCik
    name: CompanyName


class SecListing(_SecRecord):
    ticker: CompanyTicker
    exchange: CompanyName | None


class SecDirectoryEntry(_SecRecord):
    """A single issuer-listing association before grouping by CIK."""

    issuer: SecIssuer
    listing: SecListing


class SecCompany(SecIssuer):
    """Public issuer with all distinct listings in one directory snapshot."""

    listings: tuple[SecListing, ...] = Field(min_length=1)


class SecCompanyQuery(_SecRecord):
    term: CompanyName
    limit: int = Field(default=20, ge=1, le=100)


class SecCompanyPage(_SecRecord):
    items: tuple[SecCompany, ...]
    total: int = Field(ge=0)


class ResolvedIssuer(_SecRecord):
    status: Literal["RESOLVED"] = "RESOLVED"
    company: SecCompany


class AmbiguousIssuer(_SecRecord):
    status: Literal["AMBIGUOUS"] = "AMBIGUOUS"
    candidates: SecCompanyPage


class UnknownIssuer(_SecRecord):
    status: Literal["NOT_FOUND"] = "NOT_FOUND"


SecResolution = ResolvedIssuer | AmbiguousIssuer | UnknownIssuer
