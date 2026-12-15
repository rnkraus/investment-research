"""The research context selector caps expanded profiles and names their selector version."""

import pytest

from investment_research.modules.research.context_selection import ResearchContextSelector
from investment_research.modules.search.contracts import M1SelectionProfile
from investment_research.modules.search.fusion_contracts import RrfSelectionProfile
from investment_research.modules.search.page_context import PAGE_SELECTOR_VERSION
from investment_research.modules.search.text_neighbors import (
    TEXT_NEIGHBOR_CONTEXT_LIMIT,
    TEXT_NEIGHBOR_SELECTOR_VERSION,
)


def make_selector(*, text_neighbors: bool, page_context: bool) -> ResearchContextSelector:
    return ResearchContextSelector(
        company_priority=None,
        expand_text_neighbors=text_neighbors,
        expand_page_context=page_context,
        tracer=None,
    )


def test_unexpanded_profiles_keep_their_own_version_and_limit() -> None:
    rrf = RrfSelectionProfile(context_chunk_limit=32, context_character_limit=192)
    assert make_selector(text_neighbors=False, page_context=False)._effective_profile(rrf) == (
        rrf,
        rrf.selector_config_version,
        32,
    )
    m1 = M1SelectionProfile()
    assert make_selector(text_neighbors=True, page_context=True)._effective_profile(m1) == (
        m1,
        m1.selector_config_version,
        m1.context_chunk_limit,
    )


@pytest.mark.parametrize(
    ("text_neighbors", "page_context", "expected_version"),
    [
        (True, False, TEXT_NEIGHBOR_SELECTOR_VERSION),
        (False, True, PAGE_SELECTOR_VERSION),
        (True, True, PAGE_SELECTOR_VERSION),
    ],
)
def test_expanded_rrf_profiles_cap_chunks_and_name_the_expansion_version(
    text_neighbors: bool, page_context: bool, expected_version: str
) -> None:
    selector = make_selector(text_neighbors=text_neighbors, page_context=page_context)
    profile, version, chunk_limit = selector._effective_profile(
        RrfSelectionProfile(context_chunk_limit=32, context_character_limit=192)
    )
    assert version == expected_version
    assert chunk_limit == profile.context_chunk_limit == TEXT_NEIGHBOR_CONTEXT_LIMIT
    assert profile.context_character_limit == 192

    small, _, small_limit = selector._effective_profile(RrfSelectionProfile(context_chunk_limit=2))
    assert small_limit == small.context_chunk_limit == 2
