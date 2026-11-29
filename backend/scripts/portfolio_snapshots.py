"""Strict local snapshot contracts and marker scoring; never retrieve or generate content."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from investment_research.modules.research.contracts import (
    QueryDecompositionMode,
    QueryDecompositionSelection,
)
from investment_research.rag_settings import RagSettings
from scripts.evaluation_profiles import (
    CaseId,
    DiscoveryFilters,
    ModelSettings,
    ProfileModel,
    SelectionDefinition,
)
from scripts.score_portfolio_retrieval import (
    Case,
    EvidencePassage,
    Target,
    matches_target,
    normalized,
)

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_.-]+$")]
ArchiveMode = Literal["keyword", "semantic", "hybrid"]
CandidateStage = Literal["lexical", "dense", "rrf", "structured", "before_preflight"]
PositiveRank = Annotated[int, Field(ge=1)]
RankList = Annotated[tuple[PositiveRank, ...], Field(min_length=1)]
CandidateRanks = dict[str, dict[CandidateStage, RankList]]
EVIDENCE_TOP_K = 8


class OfflineEvaluationError(ValueError):
    """A content-free failure; never expose saved passages through an exception."""


class RecordedSettings(ProfileModel, QueryDecompositionSelection):
    scope: Literal["whole_archive", "catalog_documents"]
    lexical_strategy: Literal["websearch", "weighted_or"]
    text_neighbors: bool
    page_expansion: bool
    company_priority: bool
    decompose_query: bool = Field()
    reranking: Literal["none", "luna", "pinecone"]
    models: ModelSettings
    rag: RagSettings
    discovery_filters: dict[CaseId, DiscoveryFilters] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def require_recorded_limits(cls, value: object) -> object:
        required = {
            "retrieval": {"lexical_candidate_limit", "dense_candidate_limit"},
            "context": {"chunk_limit", "character_limit"},
            "generation": {"input_overhead_limit"},
        }
        if isinstance(value, dict) and isinstance(value.get("rag"), RagSettings):
            value = value | {"rag": value["rag"].model_dump()}
        if not isinstance(value, dict) or not isinstance(rag := value.get("rag"), dict):
            raise ValueError("snapshot requires explicit resolved RAG settings")
        for section, keys in required.items():
            if not isinstance(content := rag.get(section), dict) or not keys <= content.keys():
                raise ValueError("snapshot requires every resolved RAG limit")
        return value


def settings_for(resolved: SelectionDefinition) -> RecordedSettings:
    profile = resolved.profile
    decomposition_mode = profile.retrieval.effective_query_decomposition_mode
    return RecordedSettings(
        scope=profile.scope,
        lexical_strategy=profile.retrieval.lexical_strategy,
        text_neighbors=profile.retrieval.text_neighbors,
        page_expansion=profile.retrieval.page_expansion,
        company_priority=profile.retrieval.company_priority,
        # Keep explicit off/always settings comparable with the old boolean recordings.
        decompose_query=decomposition_mode is QueryDecompositionMode.ALWAYS,
        query_decomposition_mode=(
            QueryDecompositionMode.AUTO
            if decomposition_mode is QueryDecompositionMode.AUTO
            else None
        ),
        reranking=profile.reranking.strategy,
        models=profile.models,
        rag=resolved.rag,
        discovery_filters={
            case.id: profile.archive.case_filters[case.id]
            for case in resolved.cases
            if case.kind == "discovery" and case.id in profile.archive.case_filters
        },
    )


class RecordedSource(ProfileModel):
    alias: Identifier
    document_id: UUID
    document_version_id: UUID
    title: str | None = Field(default=None, min_length=1, max_length=1_000)
    original_sha256: Digest | None = None


class RecordedPassage(ProfileModel):
    chunk_id: UUID
    source: Identifier
    page: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1, max_length=100_000, repr=False)
    text_is_truncated: bool = False


class RecordedCandidate(ProfileModel):
    passage: RecordedPassage
    ranks: dict[CandidateStage, PositiveRank] = Field(min_length=1)


def compatible_passages(left: RecordedPassage, right: RecordedPassage) -> bool:
    """Permit an explicitly clipped archive preview of the same immutable chunk."""

    return (left.chunk_id, left.source, left.page) == (
        right.chunk_id,
        right.source,
        right.page,
    ) and (
        left.text == right.text
        or (left.text_is_truncated and right.text.startswith(left.text))
        or (right.text_is_truncated and left.text.startswith(right.text))
    )


class RecordedSelection(ProfileModel):
    case: CaseId
    question: str = Field(min_length=1, max_length=4_000, repr=False)
    repetition: int = Field(default=1, ge=1, le=10)
    archive_mode: ArchiveMode | None = None
    stage: Literal[
        "final_generation_context", "selection_before_generation_preflight", "archive_results"
    ]
    candidate_pool_sha256: Digest | None = None
    candidate_evidence_ranks: CandidateRanks | None = None
    candidate_passages: tuple[RecordedCandidate, ...] | None = Field(default=None, max_length=100)
    selected: tuple[RecordedPassage, ...] = Field(max_length=20)

    @model_validator(mode="after")
    def require_unique_bounded_selection(self) -> Self:
        if len({item.chunk_id for item in self.selected}) != len(self.selected):
            raise ValueError("selected chunk IDs must be unique")
        if (self.archive_mode is not None) != (self.stage == "archive_results"):
            raise ValueError("only archive results may specify a discovery mode")
        if self.archive_mode is not None and self.candidate_evidence_ranks is not None:
            raise ValueError("only research snapshots record separate candidate ranks")
        if self.candidate_passages is not None and (
            self.archive_mode is not None
            or len({item.passage.chunk_id for item in self.candidate_passages})
            != len(self.candidate_passages)
            or any(item.passage.text_is_truncated for item in self.candidate_passages)
        ):
            raise ValueError("candidate passages require a research selection and unique chunks")
        if self.archive_mode is None and len(self.selected) > 8:
            raise ValueError("research selection exceeds eight chunks")
        if any(
            item.text_is_truncated and (self.archive_mode is None or len(item.text) != 4_000)
            for item in self.selected
        ):
            raise ValueError("only a 4000-character archive preview may be marked truncated")
        return self


class EvaluationSnapshot(ProfileModel):
    schema_version: int = Field(ge=1, le=1)
    catalog_sha256: Digest
    code_sha256: Digest
    recorded_versions: dict[Identifier, Identifier]
    settings: RecordedSettings
    sources: tuple[RecordedSource, ...] = Field(min_length=1, max_length=10_000)
    selections: tuple[RecordedSelection, ...] = Field(min_length=1, max_length=3_000)

    @model_validator(mode="after")
    def require_consistent_source_and_case_identity(self) -> Self:
        aliases = {source.alias for source in self.sources}
        if (
            len(aliases) != len(self.sources)
            or len({source.document_id for source in self.sources}) != len(self.sources)
            or len({source.document_version_id for source in self.sources}) != len(self.sources)
        ):
            raise ValueError("snapshot sources must be unique")
        keys = [selection_key(row) for row in self.selections]
        if len(set(keys)) != len(keys):
            raise ValueError("snapshot selection keys must be unique")
        chunks: dict[UUID, RecordedPassage] = {}
        for selection in self.selections:
            if selection.archive_mode is None and (
                len(selection.selected) > self.settings.rag.context.chunk_limit
                or sum(len(passage.text) for passage in selection.selected)
                > self.settings.rag.context.character_limit
            ):
                raise ValueError("saved research context exceeds its recorded limits")
            for passage in (
                *selection.selected,
                *(item.passage for item in selection.candidate_passages or ()),
            ):
                if passage.source not in aliases or not passage.text.strip():
                    raise ValueError("passage has an unknown source or empty text")
                if passage.chunk_id in chunks and not compatible_passages(
                    chunks[passage.chunk_id], passage
                ):
                    raise ValueError("one chunk ID has conflicting saved content")
                previous = chunks.get(passage.chunk_id)
                if previous is None or len(passage.text) > len(previous.text):
                    chunks[passage.chunk_id] = passage
        return self


def selection_key(row: RecordedSelection) -> tuple[str, str | None, int]:
    return row.case, row.archive_mode, row.repetition


def corpus_digest(snapshot: EvaluationSnapshot) -> str:
    identities = sorted(
        (str(source.document_id), str(source.document_version_id), source.original_sha256)
        for source in snapshot.sources
    )
    return hashlib.sha256(json.dumps(identities, separators=(",", ":")).encode()).hexdigest()


def read_snapshot(path: Path) -> tuple[EvaluationSnapshot, bytes]:
    with path.open("rb") as stream:
        content = stream.read(50 * 1_024 * 1_024 + 1)
    if len(content) > 50 * 1_024 * 1_024:
        raise OfflineEvaluationError("snapshot exceeds the 50 MiB input limit")
    return EvaluationSnapshot.model_validate_json(content), content


def selected_rows(
    resolved: SelectionDefinition, snapshot: EvaluationSnapshot, *, require_complete: bool = True
) -> tuple[RecordedSelection, ...]:
    if hashlib.sha256(resolved.catalog_bytes).hexdigest() != snapshot.catalog_sha256:
        raise OfflineEvaluationError("snapshot catalog differs from the selected catalog")
    if settings_for(resolved) != snapshot.settings:
        raise OfflineEvaluationError("profile settings differ from the recorded selection")
    catalog_cases = {case.id: case for case in resolved.catalog.cases}
    for source in snapshot.sources:
        if source.alias in resolved.catalog.sources and (
            source.title != resolved.catalog.sources[source.alias]
        ):
            raise OfflineEvaluationError("a catalog source alias has a different recorded title")
    sources = {source.alias for source in snapshot.sources}
    for case in resolved.cases:
        required = set(case.document_scope) | {
            passage.source for target in case.context_targets for passage in target.passages
        }
        if not required <= sources:
            raise OfflineEvaluationError("snapshot is missing a selected case's declared sources")
    for selection in snapshot.selections:
        saved_case = catalog_cases.get(selection.case)
        if saved_case is None or selection.question != saved_case.question:
            raise OfflineEvaluationError("saved case or question differs from the reviewed catalog")
        if (saved_case.kind == "discovery") != (selection.archive_mode is not None):
            raise OfflineEvaluationError("saved selection does not match its catalog case kind")
        if selection.candidate_evidence_ranks is not None and (
            selection.candidate_evidence_ranks.keys()
            != {target.id for target in saved_case.context_targets}
        ):
            raise OfflineEvaluationError("saved candidate ranks differ from the reviewed targets")
        if (
            saved_case.kind != "discovery"
            and snapshot.settings.scope == "catalog_documents"
            and any(
                passage.source not in saved_case.document_scope
                for passage in (
                    *selection.selected,
                    *(candidate.passage for candidate in selection.candidate_passages or ()),
                )
            )
        ):
            raise OfflineEvaluationError("saved passage lies outside the declared document scope")
    index = {selection_key(row): row for row in snapshot.selections}
    rows = []
    for case in resolved.cases:
        modes = resolved.profile.archive.modes if case.kind == "discovery" else (None,)
        for mode in modes:
            for repetition in range(1, resolved.profile.repetitions + 1):
                row = index.get((case.id, mode, repetition))
                if row is None:
                    if not require_complete:
                        continue
                    raise OfflineEvaluationError(
                        "snapshot lacks a selected case, mode, or repetition"
                    )
                rows.append(row)
    return tuple(rows)


def passage_matches_locator(passage: RecordedPassage, locator: EvidencePassage) -> bool:
    return passage.source == locator.source and matches_target(
        locator, passage.page, normalized(passage.text), chunk_id=passage.chunk_id
    )


def passage_matches_target(passage: RecordedPassage, target: Target) -> bool:
    return any(passage_matches_locator(passage, locator) for locator in target.passages)


def evidence_ranks(case: Case, row: RecordedSelection) -> dict[str, list[int]]:
    return {
        target.id: [
            rank
            for rank, passage in enumerate(row.selected, 1)
            if passage_matches_target(passage, target)
        ]
        for target in case.context_targets
    }


def describe_passage(item: RecordedPassage) -> dict[str, object]:
    return {
        "chunk_fingerprint": hashlib.sha256(str(item.chunk_id).encode()).hexdigest(),
        "source": item.source,
        "page": item.page,
    }


def score_selection(case: Case, row: RecordedSelection) -> dict[str, object]:
    ranks = evidence_ranks(case, row)
    return {
        "case": case.id,
        "kind": case.kind,
        "archive_mode": row.archive_mode,
        "repetition": row.repetition,
        "stage": row.stage,
        "selected_count": len(row.selected),
        "evidence_marker_ranks": ranks,
        "evidence_in_top_8": {
            target: any(rank <= EVIDENCE_TOP_K for rank in found) for target, found in ranks.items()
        },
        "candidate_evidence_ranks": row.candidate_evidence_ranks,
        "all_markers_found": all(ranks.values()) if case.kind == "answer" else None,
        "selected": [describe_passage(item) for item in row.selected],
        "manual_review_required": True,
    }
