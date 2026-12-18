"""Content-free delivery messages. Workspace authority stays inside the worker."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

OUTBOX_REPAIR_INTERVAL_SECONDS = 30


class OutboxRepairTickV1(BaseModel):
    """An internal wake-up signal, not a business job or workspace authorization."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    schema_version: Literal["outbox-repair-tick.v1"]

    @classmethod
    def create(cls) -> OutboxRepairTickV1:
        return cls(schema_version="outbox-repair-tick.v1")


class SecFilingJobV1(BaseModel):
    """Only the canonical filing reference and its one-based delivery fence."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    schema_version: Literal["sec-filing.v1"]
    workspace_id: UUID
    filing_id: UUID
    generation: int = Field(strict=True, ge=1, le=2**31 - 1)

    @field_validator("workspace_id", "filing_id", mode="before")
    @classmethod
    def validate_id(cls, value: object) -> UUID:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str) and str(parsed := UUID(value)) == value:
            return parsed
        raise ValueError("Invalid SEC filing reference")

    @property
    def idempotency_key(self) -> str:
        return f"{self.schema_version}:{self.workspace_id}:{self.filing_id}:{self.generation}"
