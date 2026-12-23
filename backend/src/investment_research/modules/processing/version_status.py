"""Public processing metadata. Version drift is independent of job progress."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from .domain import ConfigurationVersion, ProcessingState

type VersionStatus = Literal["NO_ACTIVE", "CURRENT", "OUTDATED", "REVIEW_REQUIRED"]
type VersionStage = Literal["parser", "chunking", "embedding", "lexical_index", "dense_index"]


class ProcessingVersions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parser_version: ConfigurationVersion
    parser_config_version: ConfigurationVersion
    chunker_version: ConfigurationVersion
    chunking_config_version: ConfigurationVersion
    embedding_config_version: ConfigurationVersion
    embedding_model: str | None
    embedding_dimensions: int | None
    lexical_config_version: ConfigurationVersion
    dense_index_config_version: ConfigurationVersion
    ocr_version: None = None
    table_version: None = None


class VersionComparison(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: VersionStatus
    active_run_id: UUID | None
    active_state: ProcessingState | None
    active: ProcessingVersions | None
    target: ProcessingVersions
    changed_stages: tuple[VersionStage, ...]
    review_reason: (
        Literal["protected_sec_review", "unknown_embedding", "inconsistent_layout"] | None
    )
