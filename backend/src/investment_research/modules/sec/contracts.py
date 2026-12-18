"""Immutable public EDGAR identities, independent of workspace company records."""

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict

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
