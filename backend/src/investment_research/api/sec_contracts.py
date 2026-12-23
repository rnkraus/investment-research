"""Public SEC discovery hints, accepted references and derived import progress."""

import json
from collections.abc import Callable
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field

from investment_research.modules.sec.contracts import SecFiling, SecFilingDocument, SecFilingPage
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.modules.sec.import_contracts import (
    SecImportProgress,
    SecImportSnapshot,
    SecImportStatus,
)
from investment_research.modules.sec.import_limits import MAX_IMPORT_ITEMS, MAX_MANIFEST_BYTES
from investment_research.modules.sec.import_status import ArchiveStatus


def strict_json[T: BaseModel](model: type[T]) -> Callable[[object], T]:
    """Apply strict JSON semantics to FastAPI's decoded arrays, UUIDs and ISO dates."""

    def validate(value: object) -> T:
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return model.model_validate_json(json.dumps(value, allow_nan=False))

    return validate


class _Response(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SecImportLimits(_Response):
    max_items: int = MAX_IMPORT_ITEMS
    max_manifest_bytes: int = MAX_MANIFEST_BYTES
    availability: Literal["browse_only", "worker_unavailable", "ready"]
    html_max_bytes: int | None = None

    @computed_field
    def enabled_formats(self) -> tuple[str, ...]:
        if self.availability != "ready":
            return ()
        return ("pdf", "html") if self.html_max_bytes is not None else ("pdf",)


class SecFilingView(SecFiling):
    is_selectable_for_discovery: bool


class SecFilingPageView(SecFilingPage):
    items: tuple[SecFilingView, ...]

    @classmethod
    def from_page(cls, page: SecFilingPage) -> SecFilingPageView:
        return cls.model_validate(
            {
                **page.model_dump(),
                "items": tuple(
                    SecFilingView(
                        **filing.model_dump(), is_selectable_for_discovery=filing.is_selectable
                    )
                    for filing in page.items
                ),
            }
        )


class SecDocumentView(SecFilingDocument):
    primary: bool
    importable: bool
    archive_status: ArchiveStatus | None

    @classmethod
    def from_document(
        cls,
        document: SecFilingDocument,
        *,
        limits: SecImportLimits,
        archive_status: ArchiveStatus | None,
    ) -> SecDocumentView:
        pdf = document.filename.lower().endswith(".pdf")
        allowed = pdf or (
            limits.html_max_bytes is not None
            and document.size_bytes is not None
            and 0 < document.size_bytes <= min(MAX_HTML, limits.html_max_bytes)
        )
        return cls(
            **document.model_dump(),
            primary=document.is_primary,
            archive_status=archive_status,
            importable=limits.availability == "ready" and allowed and document.is_selectable,
        )


class SecImportAccepted(_Response):
    import_id: UUID


class SecImportStatusView(SecImportSnapshot):
    status: SecImportStatus
    counts: SecImportProgress

    @classmethod
    def from_snapshot(cls, snapshot: SecImportSnapshot) -> SecImportStatusView:
        progress = snapshot.progress
        return cls(
            import_id=snapshot.import_id,
            items=snapshot.items,
            status=progress.status,
            counts=progress,
        )
