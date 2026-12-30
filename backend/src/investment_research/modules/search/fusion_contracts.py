"""Versioned values for the opt-in M1.5 reciprocal-rank fusion experiment."""

from fractions import Fraction
from typing import Final, Literal

from pydantic import Field, model_validator

from investment_research.modules.search.contracts import (
    COMPANY_LANE_CANDIDATE_LIMIT,
    M1_CONTEXT_CHARACTER_LIMIT,
    M1_CONTEXT_CHUNK_LIMIT,
    ImmutableSearchContract,
    LexicalSearchHit,
    QualifiedDenseHit,
    selector_variants,
)
from investment_research.modules.search.domain import RetrievalOrigin
from investment_research.modules.search.limits import MAX_CONTEXT_CHUNKS

RRF_CONFIG_VERSION: Final = "m1-5-rrf-k60-v1"
RRF_RANK_CONSTANT: Final = 60
LUNA_RERANK_SELECTOR_VERSION: Final = "m1-5-rrf-page-luna-v23"
DEFAULT_POINTWISE_MIN_SCORE: Final = 1
# Each index is the inclusive minimum grade. Zero preserves the original selector.
LUNA_POINTWISE_SELECTORS: Final = (
    "m1-5-rrf-page-luna-pointwise-v1",
    "m1-5-rrf-page-luna-pointwise-min1-v2",
    "m1-5-rrf-page-luna-pointwise-min2-v2",
    "m1-5-rrf-page-luna-pointwise-min3-v2",
)
LUNA_POINTWISE_SELECTOR_VERSION: Final = LUNA_POINTWISE_SELECTORS[DEFAULT_POINTWISE_MIN_SCORE]


def labeled_selector_version(base: str) -> str:
    """Mark a pointwise selection whose passages were graded with their labels."""
    return f"{base}:luna-labels-v1"


CURRENT_LUNA_SELECTORS = frozenset(
    {
        LUNA_RERANK_SELECTOR_VERSION,
        *LUNA_POINTWISE_SELECTORS,
        *map(labeled_selector_version, LUNA_POINTWISE_SELECTORS),
    }
)
LUNA_SELECTOR_VERSIONS = frozenset[str]().union(*map(selector_variants, CURRENT_LUNA_SELECTORS))
LUNA_RERANK_SELECTOR_VERSIONS = frozenset(
    {
        "m1-5-rrf-page-luna-v1",
        "m1-5-rrf-page-luna-v2",
        "m1-5-rrf-page-luna-v3",
        "m1-5-rrf-page-luna-v4",
        "m1-5-rrf-page-luna-v5",
        "m1-5-rrf-page-luna-v6",
        "m1-5-rrf-page-luna-v7",
        "m1-5-rrf-page-luna-v8",
        "m1-5-rrf-page-luna-v9",
        "m1-5-rrf-page-luna-v10",
        "m1-5-rrf-page-luna-v11",
        "m1-5-rrf-page-luna-v12",
        "m1-5-rrf-page-luna-v13",
        "m1-5-rrf-page-luna-v14",
        "m1-5-rrf-page-luna-v15",
        "m1-5-rrf-page-luna-v16",
        "m1-5-rrf-page-luna-v17",
        "m1-5-rrf-page-luna-v18",
        "m1-5-rrf-page-luna-v19",
        "m1-5-rrf-page-luna-v20",
        "m1-5-rrf-page-luna-v21",
        "m1-5-rrf-page-luna-v22",
        *LUNA_SELECTOR_VERSIONS,
    }
)
COMPANY_PAGE_RRF_SELECTOR_VERSION: Final = "m1-5-rrf-page-company-priority-v21"
COMPANY_PAGE_RRF_SELECTOR_VERSIONS = frozenset(
    {
        "m1-5-rrf-page-company-priority-v1",
        "m1-5-rrf-page-company-priority-v2",
        "m1-5-rrf-page-company-priority-v3",
        "m1-5-rrf-page-company-priority-v4",
        "m1-5-rrf-page-company-priority-v5",
        "m1-5-rrf-page-company-priority-v6",
        "m1-5-rrf-page-company-priority-v7",
        "m1-5-rrf-page-company-priority-v8",
        "m1-5-rrf-page-company-priority-v9",
        "m1-5-rrf-page-company-priority-v10",
        "m1-5-rrf-page-company-priority-v11",
        "m1-5-rrf-page-company-priority-v12",
        "m1-5-rrf-page-company-priority-v13",
        "m1-5-rrf-page-company-priority-v14",
        "m1-5-rrf-page-company-priority-v15",
        "m1-5-rrf-page-company-priority-v16",
        "m1-5-rrf-page-company-priority-v17",
        "m1-5-rrf-page-company-priority-v18",
        "m1-5-rrf-page-company-priority-v19",
        "m1-5-rrf-page-company-priority-v20",
        *selector_variants(COMPANY_PAGE_RRF_SELECTOR_VERSION),
    }
)
COMPANY_RRF_RANK_BONUS: Final = 2
type RrfOrigin = Literal[RetrievalOrigin.LEXICAL, RetrievalOrigin.DENSE]


class RrfSelectionProfile(ImmutableSearchContract):
    """Keep equal lane weights and k fixed with explicitly bounded context tuning."""

    selector_config_version: Literal["m1-5-rrf-k60-v1"] = RRF_CONFIG_VERSION
    rank_constant: Literal[60] = RRF_RANK_CONSTANT
    context_chunk_limit: int = Field(
        default=M1_CONTEXT_CHUNK_LIMIT, ge=1, le=MAX_CONTEXT_CHUNKS, strict=True
    )
    context_character_limit: int = Field(
        default=M1_CONTEXT_CHARACTER_LIMIT, ge=1, le=24_000, strict=True
    )


class RrfLaneContribution(ImmutableSearchContract):
    """Preserve one lane's rank and raw score without comparing score scales."""

    origin: RrfOrigin
    rank: int = Field(ge=1, le=COMPANY_LANE_CANDIDATE_LIMIT, strict=True)
    raw_score: float = Field(allow_inf_nan=False)


def reciprocal_rank_score(contributions: tuple[RrfLaneContribution, ...]) -> Fraction:
    """Use exact rational arithmetic so equal sums have an exact tie."""

    return sum(
        (Fraction(1, RRF_RANK_CONSTANT + item.rank) for item in contributions),
        Fraction(0),
    )


class RrfFusedCandidate(ImmutableSearchContract):
    """One canonical chunk with both lane records and its pre-budget fusion rank."""

    hit: LexicalSearchHit | QualifiedDenseHit
    contributions: tuple[RrfLaneContribution, ...] = Field(min_length=1, max_length=2)
    fused_rank: int = Field(ge=1, le=2 * COMPANY_LANE_CANDIDATE_LIMIT, strict=True)
    fused_score: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_coherent_contributions(self) -> RrfFusedCandidate:
        """Reject duplicate lane votes or a score inconsistent with the fixed formula."""

        origins = [item.origin for item in self.contributions]
        if len(origins) != len(set(origins)):
            raise ValueError("RRF contributions must have unique origins")
        if self.fused_score != float(reciprocal_rank_score(self.contributions)):
            raise ValueError("RRF score does not match its lane ranks")
        if self.hit.raw_score != self.contributions[0].raw_score:
            raise ValueError("representative hit must retain its lane raw score")
        return self


class RrfSelectedCandidate(ImmutableSearchContract):
    """Separate context position from the original pre-budget fusion position."""

    candidate: RrfFusedCandidate
    selection_rank: int = Field(ge=1, le=MAX_CONTEXT_CHUNKS, strict=True)


class RrfSelectionResult(ImmutableSearchContract):
    """Bounded context output; this does not authorize any candidate as evidence."""

    profile: RrfSelectionProfile
    ranked_candidates: tuple[RrfFusedCandidate, ...] = Field(
        max_length=2 * COMPANY_LANE_CANDIDATE_LIMIT
    )
    candidates: tuple[RrfSelectedCandidate, ...] = Field(max_length=MAX_CONTEXT_CHUNKS)

    @model_validator(mode="after")
    def require_coherent_selection(self) -> RrfSelectionResult:
        """Require unique chunks, stable rank order, and both context limits."""

        ranked_ids = [item.hit.chunk_id for item in self.ranked_candidates]
        if len(ranked_ids) != len(set(ranked_ids)):
            raise ValueError("RRF ranked chunks must be unique")
        if [item.fused_rank for item in self.ranked_candidates] != list(
            range(1, len(self.ranked_candidates) + 1)
        ):
            raise ValueError("RRF fusion ranks must be contiguous and ordered")
        ranked_by_chunk = {item.hit.chunk_id: item for item in self.ranked_candidates}
        if any(
            ranked_by_chunk.get(item.candidate.hit.chunk_id) != item.candidate
            for item in self.candidates
        ):
            raise ValueError("RRF selection must retain its original ranked candidate")
        chunk_ids = [item.candidate.hit.chunk_id for item in self.candidates]
        if len(chunk_ids) != len(set(chunk_ids)):
            raise ValueError("RRF selected chunks must be unique")
        if [item.selection_rank for item in self.candidates] != list(
            range(1, len(self.candidates) + 1)
        ):
            raise ValueError("RRF selection ranks must be contiguous and ordered")
        fused_ranks = [item.candidate.fused_rank for item in self.candidates]
        if fused_ranks != sorted(set(fused_ranks)):
            raise ValueError("RRF selected fusion ranks must be unique and ordered")
        if len(self.candidates) > self.profile.context_chunk_limit:
            raise ValueError("RRF selection exceeds the configured chunk limit")
        if sum(len(item.candidate.hit.text) for item in self.candidates) > (
            self.profile.context_character_limit
        ):
            raise ValueError("RRF selection exceeds the configured character limit")
        return self
