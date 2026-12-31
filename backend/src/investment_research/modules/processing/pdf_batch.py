"""A bounded review of explicitly selected PDFs. No client-supplied provider options."""

from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .domain import ProcessingState
from .pdf_preview import PdfLayoutPreview

PDF_BATCH_LIMIT = 20


class BatchContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PdfTarget(BatchContract):
    document_version_id: UUID
    expected_run: UUID


class PdfSelection(BatchContract):
    items: tuple[PdfTarget, ...] = Field(min_length=1, max_length=PDF_BATCH_LIMIT)

    @field_validator("items")
    @classmethod
    def distinct(cls, items: tuple[PdfTarget, ...]) -> tuple[PdfTarget, ...]:
        if len({item.document_version_id for item in items}) != len(items) or len(
            {item.expected_run for item in items}
        ) != len(items):
            raise ValueError("Select each PDF once")
        return items


class ConfirmPdfBatch(PdfSelection):
    request_id: UUID
    quote_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    with_retries_micro_usd: int = Field(strict=True, gt=0)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def require_consent(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("Explicit confirmation required")
        return True

    def digest(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class PdfBatchPreview(BatchContract):
    items: tuple[PdfLayoutPreview, ...]
    quote_digest: str
    single_pass_micro_usd: int
    with_retries_micro_usd: int
    remaining_micro_usd: int
    can_submit: bool


def summarize_batch(items: tuple[PdfLayoutPreview, ...]) -> PdfBatchPreview:
    """Bind the ordered layout and price, without pinning a changing budget balance."""
    digest = sha256()
    for item in items:
        digest.update(
            item.model_dump_json(
                exclude={"can_submit", "pending_run_id", "remaining_micro_usd"}
            ).encode()
        )
    maximum = sum(i.with_retries_micro_usd for i in items)
    remaining = min(i.remaining_micro_usd for i in items)
    return PdfBatchPreview(
        items=items,
        quote_digest=digest.hexdigest(),
        single_pass_micro_usd=sum(i.single_pass_micro_usd for i in items),
        with_retries_micro_usd=maximum,
        remaining_micro_usd=remaining,
        can_submit=all(i.can_submit for i in items) and maximum <= remaining,
    )


class PdfBatchResultItem(BatchContract):
    document_version_id: UUID
    processing_run_id: UUID
    state: ProcessingState


class PdfBatchResult(BatchContract):
    request_id: UUID
    items: tuple[PdfBatchResultItem, ...]
