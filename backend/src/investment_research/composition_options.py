"""Explicit process-local retrieval overrides; never accept these from an HTTP client."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from investment_research.modules.operations.application import (
    ProviderOperationAttempt,
    ProviderOperationCompletion,
)
from investment_research.modules.search.ports import DenseRetriever


@dataclass(frozen=True, slots=True)
class ApiCompositionOptions:
    lexical_strategy: Literal["websearch", "weighted_or"] | None = None
    text_neighbors: bool = True
    page_expansion: bool = True
    company_priority: bool = True
    report_scope: bool = False
    # ADR-0031. Additional candidates per lane, 0 is off. None follows the settings.
    # Requires page expansion and RRF.
    company_search: int | None = None
    # ADR-0030, step 4. Pointwise grading also sees the report title and an earlier heading.
    passage_labels: bool = False
    # ADR-0030, steps 2 and 3. Requires citable units and page expansion.
    table_headings: bool = False
    # ADR-0029, stage 2. Requires citable units and page expansion.
    image_evidence: bool = False
    admit_provider_attempt: Callable[[ProviderOperationAttempt], None] | None = None
    wrap_dense_retriever: Callable[[DenseRetriever], DenseRetriever] | None = None
    observe_provider_completion: (
        Callable[[ProviderOperationAttempt, ProviderOperationCompletion], None] | None
    ) = None
