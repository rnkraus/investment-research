"""Immutable public EDGAR identities, independent of workspace company records."""

from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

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


SecForm = Literal["10-K", "10-Q", "8-K", "20-F", "6-K"]
SecFilename = Annotated[
    str, Field(max_length=255, pattern=r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
]
SecDescription = Annotated[str, Field(min_length=1, max_length=1024)]


class SecFilingIdentity(_SecRecord):
    """The accession prefix can identify a filing agent rather than the issuer."""

    cik: SecCik
    accession_number: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")


class SecFilingReference(SecFilingIdentity):
    """Use the date to bound history reads and verify it against the matching row."""

    filing_date: date


class SecFiling(SecFilingReference):
    form: SecForm
    report_date: date | None = None
    acceptance_datetime: AwareDatetime | None = None
    primary_document: SecFilename | None
    primary_document_description: SecDescription | None = None

    @property
    def is_selectable(self) -> bool:
        """A missing historical filename prevents verification of the filing index."""
        return self.primary_document is not None


# Keep the grammar portable between Pydantic and PostgreSQL. Exhibit
# designators may end in balanced labels such as EX-10.8(A) or EX-10.(III)(A3).
EXHIBIT_PATTERN = r"^EX-[0-9]+([.-][A-Za-z0-9]+)*([.]?([(][A-Za-z0-9]+[)])+)?$"


SecDocumentType = SecForm | Annotated[str, Field(max_length=64, pattern=EXHIBIT_PATTERN)]


class SecDocumentIdentity(SecFilingIdentity):
    sequence: int = Field(gt=0)
    filename: SecFilename
    document_type: SecDocumentType


class SecDocumentSelection(SecDocumentIdentity):
    """Untrusted selection from a previously displayed index."""

    filing_date: date


class SecFilingDocument(SecDocumentIdentity):
    """A primary report or exhibit candidate from the filing index."""

    archive_cik: SecCik
    description: SecDescription | None = None
    size_bytes: int | None = Field(default=None, ge=0)

    @property
    def is_primary(self) -> bool:
        return not self.document_type.startswith("EX-")

    @property
    def is_selectable(self) -> bool:
        """Discovery hint only. Import must independently verify identity and content."""
        return self.size_bytes != 0 and self.filename.lower().endswith((".htm", ".html", ".pdf"))


class SecResolvedDocument(_SecRecord):
    """Provider metadata for the selected document and its parent filing."""

    filing: SecFiling
    document: SecFilingDocument


class SecFilingCursor(SecFilingIdentity):
    """Exclusive position in descending filing date and accession order."""

    version: Literal["sec-filings-v1"] = "sec-filings-v1"
    filing_date: date
    filter_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


SecContinuationToken = Annotated[str, Field(pattern=r"^[0-7][a-f0-9]{64}$")]
SecBudgetReason = Literal["time_budget", "request_budget"]


class SecFilingPage(_SecRecord):
    items: tuple[SecFiling, ...] = Field(max_length=100)
    status: Literal["complete", "more_available", "incomplete"] = "complete"
    next_cursor: SecFilingCursor | None = None
    continuation_cursor: SecContinuationToken | None = Field(default=None, repr=False)
    incomplete_reason: SecBudgetReason | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if (self.status == "more_available") != (self.next_cursor is not None):
            raise ValueError("Invalid SEC page cursor")
        if self.next_cursor is not None and not self.items:
            raise ValueError("Missing SEC page position")
        incomplete = self.status == "incomplete"
        if incomplete != (self.continuation_cursor is not None) or incomplete != (
            self.incomplete_reason is not None
        ):
            raise ValueError("Invalid SEC continuation")
        return self


class SecFilingQuery(_SecRecord):
    """Empty forms include all supported forms. Both filing date bounds are inclusive."""

    cik: SecCik
    forms: tuple[SecForm, ...] = ()
    filed_from: date | None = None
    filed_to: date | None = None
    limit: int = Field(default=25, ge=1, le=100)
    after: SecFilingCursor | None = None
    continuation_cursor: SecContinuationToken | None = Field(default=None, repr=False)

    @property
    def filter_fingerprint(self) -> str:
        forms = ",".join(sorted(self.forms))
        filters = f"{self.cik}|{forms}|{self.filed_from}|{self.filed_to}"
        return sha256(filters.encode("ascii")).hexdigest()

    @model_validator(mode="after")
    def validate_filters(self) -> Self:
        if self.after is not None and self.continuation_cursor is not None:
            raise ValueError("Choose one SEC cursor")
        if self.filed_from and self.filed_to and self.filed_from > self.filed_to:
            raise ValueError("Invalid filing date range")
        if len(set(self.forms)) != len(self.forms):
            raise ValueError("Duplicate SEC form")
        if self.after is not None and (
            self.after.cik != self.cik
            or self.after.filter_fingerprint != self.filter_fingerprint
            or (self.filed_from and self.after.filing_date < self.filed_from)
            or (self.filed_to and self.after.filing_date > self.filed_to)
        ):
            raise ValueError("SEC cursor does not match filing filters")
        return self


class SecHistoryFile(_SecRecord):
    """Issuer-bound metadata from filings.files. Never use a provider URL as a target."""

    cik: SecCik
    number: int = Field(ge=1, le=999)
    filing_from: date
    filing_to: date
    filing_count: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.filing_from > self.filing_to:
            raise ValueError("Invalid SEC history range")
        return self

    @property
    def filename(self) -> str:
        return f"CIK{self.cik}-submissions-{self.number:03d}.json"


@dataclass(frozen=True, slots=True)
class SecIssuerSubmissions:
    cik: str
    recent: tuple[SecFiling, ...]
    history_files: tuple[SecHistoryFile, ...]
    generation: str | None = field(default=None, compare=False, repr=False)

    @property
    def snapshot_digest(self) -> str:
        """Preserve the v1 checkpoint projection independently of the storage format."""
        snapshot = sha256()
        for record in (*self.recent, *self.history_files):
            snapshot.update(record.model_dump_json().encode())
            snapshot.update(b"\n")
        return snapshot.hexdigest()


@dataclass(frozen=True, slots=True)
class SecHistoryBatch:
    file: SecHistoryFile
    filings: tuple[SecFiling, ...]


class SecFilingCheckpoint(_SecRecord):
    """Internal scan state. Never accept this record as a client request."""

    version: Literal["sec-scan-v1"]
    query: SecFilingQuery
    snapshot_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    next_file: int = Field(ge=0, lt=999)
    emitted_in_page: int = Field(default=0, ge=0)
    candidates: tuple[SecFiling, ...] = Field(max_length=101)
    seen: dict[
        Annotated[str, Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")],
        Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")],
    ]

    @model_validator(mode="after")
    def validate_checkpoint(self) -> Self:
        if (
            self.query.continuation_cursor is not None
            or self.emitted_in_page >= self.query.limit
            or self.emitted_in_page + len(self.candidates) > self.query.limit + 1
        ):
            raise ValueError("Invalid SEC checkpoint")
        if any(row.cik != self.query.cik for row in self.candidates):
            raise ValueError("Unexpected SEC checkpoint issuer")
        return self
