"""Deterministic follow-up resolution (P2.5 D1.1) on synthetic conversations."""

import ast
import inspect
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from investment_research.modules.research import follow_up
from investment_research.modules.research.conversation_history import (
    ConversationTurnOutcome,
    RestoredContextGap,
    RestoredResearchContext,
)
from investment_research.modules.research.domain import TemporalMode
from investment_research.modules.research.follow_up import (
    ClarificationReason,
    FieldOrigin,
    FollowUpDecision,
    FollowUpInput,
    FollowUpResolution,
    KnownCompany,
    PriorTurn,
    ResearchScope,
    ScopeField,
    resolve_follow_up,
)

VERTIV_2026 = "What does Vertiv say about AI demand in 2026?"
UNNAMED_2026 = "What was revenue growth in 2026?"
COMPANY_A = UUID("00000000-0000-4000-8000-00000000000a")
COMPANY_B = UUID("00000000-0000-4000-8000-00000000000b")
DOC_1 = UUID("00000000-0000-4000-8000-000000000001")
DOC_2 = UUID("00000000-0000-4000-8000-000000000002")
DOC_3 = UUID("00000000-0000-4000-8000-000000000003")
CUTOFF = datetime(2026, 6, 30, tzinfo=UTC)


def turn(
    question: str | None,
    *,
    ordinal: int = 0,
    search_question: str | None = None,
    outcome: ConversationTurnOutcome = ConversationTurnOutcome.ANSWERED,
    scope: ResearchScope | None = None,
) -> PriorTurn:
    if outcome is ConversationTurnOutcome.REMOVED:
        return PriorTurn(uuid4(), ordinal, outcome, None)
    return PriorTurn(
        uuid4(),
        ordinal,
        outcome,
        question,
        search_question,
        ResearchScope() if scope is None else scope,
    )


def resolve(question: str, *prior: PriorTurn, **kwargs: object) -> FollowUpResolution:
    return resolve_follow_up(FollowUpInput(question, prior_turns=prior, **kwargs))  # type: ignore[arg-type]


def chain(*questions: str) -> list[FollowUpResolution]:
    """Feed each resolution back as the next turn's recorded search question."""

    turns: list[PriorTurn] = []
    results = []
    for ordinal, question in enumerate(questions):
        result = resolve(question, *turns)
        results.append(result)
        turns.append(turn(question, ordinal=ordinal, search_question=result.search_question))
    return results


# --- Period follow-ups --------------------------------------------------------------------------


def test_vertiv_year_chain_resolves_each_step_against_the_previous_search_question() -> None:
    first, second, third = chain(VERTIV_2026, "And in 2027?", "And in 2028?")

    assert first.decision is FollowUpDecision.STANDALONE
    assert first.search_question == VERTIV_2026
    assert first.reporting_period.value == ("2026",)
    assert first.reporting_period.origin is FieldOrigin.QUESTION
    assert second.decision is FollowUpDecision.RESOLVED
    assert second.original_question == "And in 2027?"
    assert second.search_question == "What does Vertiv say about AI demand in 2027?"
    assert third.search_question == "What does Vertiv say about AI demand in 2028?"
    assert third.reporting_period.value == ("2028",)
    assert third.topic.origin is FieldOrigin.INHERITED


def test_chain_uses_the_latest_turn_as_referent() -> None:
    first = turn(VERTIV_2026, ordinal=0)
    second = turn(
        "And in 2027?",
        ordinal=1,
        search_question="What does Vertiv say about AI demand in 2027?",
    )

    result = resolve("And in 2028?", first, second)

    assert result.referent_turn_id == second.turn_id
    assert result.topic.source_turn_id == second.turn_id


@pytest.mark.parametrize(
    "question",
    ["And 2027?", "And in 2027?", "2027?", "What about 2027?", "How about in 2027?",
     "And for 2027?", "Same for 2027.", "Also 2027?", "What about the year 2027?"],
)  # fmt: skip
def test_period_follow_ups(question: str) -> None:
    result = resolve(question, turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.original_question == question
    assert result.search_question is not None
    assert result.search_question.startswith("What does Vertiv say about AI demand in ")
    assert result.search_question.endswith("2027?")


def test_english_question_with_was_is_not_treated_as_another_language() -> None:
    # Regression: "was" once classified this referent as German and produced "für 2027".
    result = resolve("And in 2027?", turn("What was revenue?"))

    assert result.search_question == "What was revenue in 2027?"


def test_referent_without_period_gains_one() -> None:
    result = resolve("And 2027?", turn("What does Vertiv say about AI demand?"))

    assert result.search_question == "What does Vertiv say about AI demand in 2027?"
    assert result.reporting_period.origin is FieldOrigin.QUESTION


def test_qualifiers_of_the_referent_are_retained() -> None:
    question = "What exactly does Vertiv's management say about liquid cooling backlog in 2026?"

    result = resolve("And 2027?", turn(question))

    assert result.search_question == question.replace("2026", "2027")


@pytest.mark.parametrize(
    ("referent", "question", "expected", "origin"),
    [
        ("What did Vertiv report for Q3 2026?", "And Q4?",
         "What did Vertiv report for Q4 2026?", FieldOrigin.COMBINED),
        ("What did Vertiv report for Q3 2026?", "And 2027?",
         "What did Vertiv report for Q3 2027?", FieldOrigin.COMBINED),
        ("What did Vertiv report for Q3 2026?", "And Q1 2027?",
         "What did Vertiv report for Q1 2027?", FieldOrigin.QUESTION),
        ("What did Vertiv report for 2026?", "And Q4?",
         "What did Vertiv report for Q4 2026?", FieldOrigin.COMBINED),
        ("What did Vertiv report for Q3?", "And 2027?",
         "What did Vertiv report for Q3 2027?", FieldOrigin.COMBINED),
        ("What did Vertiv report for Q3?", "And Q4?",
         "What did Vertiv report for Q4?", FieldOrigin.QUESTION),
        ("What did Vertiv report for Q3 2026?", "And Q4 2026 to Q1 2027?",
         "What did Vertiv report for Q4 2026 to Q1 2027?", FieldOrigin.QUESTION),
        ("What did Vertiv guide for FY2026?", "And 2027?",
         "What did Vertiv guide for FY2027?", FieldOrigin.COMBINED),
        ("What did Vertiv guide for FY2026?", "And FY2027?",
         "What did Vertiv guide for FY2027?", FieldOrigin.QUESTION),
        ("What did Vertiv guide for fiscal year 2026?", "And 2027?",
         "What did Vertiv guide for fiscal year 2027?", FieldOrigin.COMBINED),
    ],
)  # fmt: skip
def test_quarter_and_fiscal_year_substitutions(
    referent: str, question: str, expected: str, origin: FieldOrigin
) -> None:
    prior = turn(referent)

    result = resolve(question, prior)

    assert result.search_question == expected
    assert result.reporting_period.origin is origin
    expected_source = None if origin is FieldOrigin.QUESTION else prior.turn_id
    assert result.reporting_period.source_turn_id == expected_source


@pytest.mark.parametrize(
    ("question", "period"),
    [
        # Regression: a range once became "2027 and 2029".
        ("What about 2027 to 2029?", "2027 to 2029"),
        ("And 2027 through 2029?", "2027 through 2029"),
        ("And 2027-2029?", "2027-2029"),
        ("What about 2027 and 2028?", "2027 and 2028"),
        # Regression: the fiscal-year qualifier was once dropped.
        ("And in fiscal year 2027?", "fiscal year 2027"),
        ("And FY2027?", "FY2027"),
        ("And calendar year 2027?", "calendar year 2027"),
    ],
)
def test_follow_up_period_expressions_are_kept_verbatim(question: str, period: str) -> None:
    result = resolve(question, turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == f"What does Vertiv say about AI demand in {period}?"
    assert result.reporting_period.value == (period,)


@pytest.mark.parametrize(
    ("referent", "question"),
    [
        # A 2026 release forecasting 2027: which period changes is unknown.
        ("What did Vertiv's 2026 report forecast for 2027?", "And 2028?"),
        ("What did Vertiv's 2026 report forecast for 2027?", "And 2027 and 2028?"),
        ("Compare Vertiv AI demand in 2026 and 2027.", "And 2028?"),
        ("What does Vertiv say about AI demand in 2026-2027?", "And 2028?"),
        ("What does Vertiv say about AI demand in 2026 to 2028?", "And 2029?"),
        # Quarterly referent and a multi-year follow-up: quarters or whole years?
        ("What did Vertiv report for Q3 2026?", "And 2027 and 2028?"),
        ("What did Vertiv report for Q3 2026?", "What about 2027 to 2029?"),
        # Unsupported constructions are not interpreted.
        ("What did Vertiv report for H3 2026?", "And 2027?"),
        ("What did Vertiv report for 2026/27?", "And 2028?"),
        (VERTIV_2026, "And H3 2027?"),
        (VERTIV_2026, "And 2027/28?"),
        # A half-year never replaces a quarter, or the reverse.
        ("What did Vertiv report for Q3 2026?", "And H2?"),
        ("What did Vertiv report for H1 2026?", "And Q2?"),
        # "From 2027" may mean "since 2027"; a range needs both ends.
        (VERTIV_2026, "And from 2027?"),
        # Without a year, the quarter before Q1 is unknown.
        ("What did Vertiv report for Q1?", "And the previous quarter?"),
        ("What did Vertiv report in 2026?", "And the prior quarter?"),
        ("Compare Vertiv in Q1 2026 and Q2 2026.", "And the quarter before?"),
        (VERTIV_2026, "What about Q3/2027?"),
    ],
)
def test_ambiguous_or_unsupported_periods_require_clarification(
    referent: str, question: str
) -> None:
    result = resolve(question, turn(referent))

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.AMBIGUOUS_PERIOD
    assert result.search_question is None


def test_reporting_periods_in_text_never_become_publication_or_cutoff_filters() -> None:
    scope = ResearchScope(published_from=date(2026, 1, 1), published_to=date(2026, 3, 31))
    release = turn("What did Vertiv's 2026 report forecast for 2027?", scope=scope)

    standalone = resolve("What did Vertiv's 2026 report forecast for 2027?")
    resolved = resolve("And 2027?", turn(VERTIV_2026, scope=scope))
    ambiguous = resolve("And 2028?", release)

    assert standalone.reporting_period.value == ("2026", "2027")
    assert standalone.scope == ResearchScope()
    assert resolved.scope == scope
    assert resolved.scope_origins[ScopeField.PUBLICATION] is FieldOrigin.INHERITED
    assert ambiguous.clarification is ClarificationReason.AMBIGUOUS_PERIOD
    assert ambiguous.scope == scope


# --- Context-dependent questions and new topics ------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "What about their margins?",
        "And Schneider?",
        "How does it compare?",
        "And the backlog in 2027?",
        "What about Schneider in 2027?",
        # Regression: a long question pointing back was once treated as standalone.
        "Which of those risks was mentioned most recently?",
        "How did these factors affect the data center segment over the last two years?",
        "Did the same trend continue in 2027?",
        "What did management say about their margins in the latest annual report?",
        "And how did the cooling backlog develop across all reported segments in 2026?",
        # Regression: demonstrative "that" and a pronoun before a later acronym.
        "What does that mean?",
        "What caused that?",
        "Why is that important?",
        "How did they grow AI sales?",
        "Did it beat the AI guidance?",
    ],
)
def test_context_dependent_questions_require_clarification(question: str) -> None:
    result = resolve(question, turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert result.search_question is None
    assert result.referent_turn_id is None


@pytest.mark.parametrize(
    "question",
    [
        # Regression: a short question with a bound pronoun was once sent to clarification.
        "How did Vertiv grow its sales?",
        "What risks did Vertiv mention in its 2026 annual report?",
        "What was revenue?",
        "Did margins grow 20% in 2026?",
        "Which risks does Schneider Electric list?",
        # "that" as a conjunction or relative pronoun, not a back-reference.
        "What did Vertiv say that it expects in 2027?",
        "What is the risk that Vertiv mentioned in 2026?",
        "Which segments did Vertiv report that grew fastest?",
    ],
)
def test_self_contained_questions_are_standalone(question: str) -> None:
    result = resolve(question, turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == question
    assert result.referent_turn_id is None


def test_new_topic_is_standalone_and_inherits_no_subject() -> None:
    question = "How does Schneider Electric describe data center cooling demand?"

    result = resolve(question, turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == question
    assert result.referent_turn_id is None
    assert result.topic.origin is FieldOrigin.QUESTION
    assert result.reporting_period.value == ()
    assert result.reporting_period.origin is FieldOrigin.UNKNOWN


def test_switching_company_in_text_creates_no_company_filter() -> None:
    result = resolve("What does Schneider Electric say about AI demand in 2027?", turn(VERTIV_2026))

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.company.value is None
    assert result.company.origin is FieldOrigin.DEFAULT
    assert result.scope == ResearchScope()


def test_first_question_without_history_is_standalone() -> None:
    result = resolve(VERTIV_2026)

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.company.value is None
    assert all(origin is FieldOrigin.DEFAULT for origin in result.scope_origins.values())


def test_follow_up_without_history_has_no_referent() -> None:
    result = resolve("And in 2027?")

    assert result.clarification is ClarificationReason.NO_REFERENT


def test_unresolved_follow_up_referent_cannot_be_chained() -> None:
    result = resolve("And 2028?", turn("And 2027?", search_question=None))

    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE


def test_resolution_never_invents_subjects_or_companies() -> None:
    results = chain(VERTIV_2026, "And 2027?", "And Q4?", "And 2028?")

    for result in results:
        assert result.company.value is None
        assert result.scope is not None and result.scope.company_id is None
        if result.search_question is not None:
            words = set(result.search_question.rstrip("?").split())
            allowed = set(VERTIV_2026.rstrip("?").split()) | {"2027", "2028", "Q4"}
            assert words <= allowed


# --- Ineligible, removed and reset turns --------------------------------------------------------


@pytest.mark.parametrize(
    "outcome",
    [ConversationTurnOutcome.RUNNING, ConversationTurnOutcome.FAILED,
     ConversationTurnOutcome.INTERRUPTED, ConversationTurnOutcome.REJECTED,
     ConversationTurnOutcome.ANSWER_UNAVAILABLE, ConversationTurnOutcome.REMOVED],
)  # fmt: skip
def test_ineligible_latest_turn_is_never_skipped(outcome: ConversationTurnOutcome) -> None:
    older = turn(VERTIV_2026, ordinal=0)
    latest = turn("What does Vertiv say about AI demand in 2027?", ordinal=1, outcome=outcome)

    result = resolve("And 2028?", older, latest)

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.REFERENT_UNAVAILABLE
    assert result.search_question is None


@pytest.mark.parametrize(
    "outcome",
    [ConversationTurnOutcome.ANSWERED, ConversationTurnOutcome.INSUFFICIENT,
     ConversationTurnOutcome.OUTPUT_NOT_RETAINED],
)  # fmt: skip
def test_eligible_outcomes_can_be_referents(outcome: ConversationTurnOutcome) -> None:
    result = resolve("And 2027?", turn(VERTIV_2026, outcome=outcome))

    assert result.decision is FollowUpDecision.RESOLVED


def test_deleted_source_turn_blocks_follow_up_and_inherited_scope() -> None:
    older = turn(VERTIV_2026, ordinal=0, scope=ResearchScope(company_id=COMPANY_A))
    removed = turn(None, ordinal=1, outcome=ConversationTurnOutcome.REMOVED)

    follow = resolve("And 2027?", older, removed)
    standalone = resolve("How does Schneider describe cooling demand?", older, removed)

    assert follow.clarification is ClarificationReason.REFERENT_UNAVAILABLE
    assert standalone.clarification is ClarificationReason.SCOPE_UNAVAILABLE
    assert standalone.scope is None


def test_standalone_question_after_removed_turn_with_full_explicit_scope() -> None:
    removed = turn(None, outcome=ConversationTurnOutcome.REMOVED)

    result = resolve(
        "How does Schneider describe cooling demand?",
        removed,
        supplied=frozenset(ScopeField),
    )

    assert result.decision is FollowUpDecision.STANDALONE
    assert all(origin is FieldOrigin.EXPLICIT for origin in result.scope_origins.values())


def test_unrestorable_scope_is_not_guessed() -> None:
    prior = PriorTurn(uuid4(), 0, ConversationTurnOutcome.ANSWERED, VERTIV_2026, None, None)

    result = resolve("And 2027?", prior)

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.SCOPE_UNAVAILABLE


def test_restored_context_with_gaps_has_no_scope() -> None:
    complete = RestoredResearchContext(
        document_ids=(DOC_1, DOC_2),
        focus_document_ids=(DOC_1,),
        company_id=COMPANY_A,
        source_attribution="Synthetic Analyst",
        source_attribution_kind="author",
        published_from=date(2026, 1, 1),
        published_to=date(2026, 12, 31),
        temporal_mode=TemporalMode.PUBLIC_KNOWLEDGE,
        cutoff_at=CUTOFF,
        gaps=(),
    )

    scope = ResearchScope.from_restored(complete)

    assert scope is not None
    assert scope.document_ids == (DOC_1, DOC_2)
    assert scope.cutoff_at == CUTOFF
    for gap in RestoredContextGap:
        assert ResearchScope.from_restored(replace(complete, gaps=(gap,))) is None


def test_turn_whose_documents_were_deleted_cannot_pass_on_its_scope() -> None:
    restored = RestoredResearchContext(
        document_ids=(DOC_2,),
        focus_document_ids=(),
        company_id=COMPANY_A,
        source_attribution=None,
        source_attribution_kind=None,
        published_from=None,
        published_to=None,
        temporal_mode=TemporalMode.CURRENT,
        cutoff_at=None,
        gaps=(RestoredContextGap.DOCUMENTS_UNAVAILABLE,),
    )
    prior = PriorTurn(
        uuid4(),
        0,
        ConversationTurnOutcome.ANSWERED,
        VERTIV_2026,
        None,
        ResearchScope.from_restored(restored),
    )

    result = resolve("And 2027?", prior)

    # Dropping the deleted document would silently widen the exclusive selection.
    assert result.clarification is ClarificationReason.SCOPE_UNAVAILABLE
    assert result.scope is None


def test_explicit_reset_prevents_inheritance_and_resurrection() -> None:
    scoped = ResearchScope(company_id=COMPANY_A, document_ids=(DOC_1,))
    prior = turn(VERTIV_2026, scope=scoped)

    follow = resolve("And 2027?", prior, reset_context=True)
    standalone = resolve("How does Schneider describe cooling demand?", prior, reset_context=True)

    assert follow.clarification is ClarificationReason.NO_REFERENT
    assert follow.search_question is None
    assert standalone.decision is FollowUpDecision.STANDALONE
    assert standalone.scope == ResearchScope()
    assert standalone.company.source_turn_id is None
    assert all(origin is FieldOrigin.DEFAULT for origin in standalone.scope_origins.values())


def test_turn_after_reset_resolves_against_the_reset_turn_only() -> None:
    old = turn(VERTIV_2026, ordinal=0, scope=ResearchScope(company_id=COMPANY_A))
    fresh = turn(
        "How does Schneider describe cooling demand in 2026?", ordinal=1, scope=ResearchScope()
    )

    result = resolve("And 2027?", old, fresh)

    assert result.search_question == "How does Schneider describe cooling demand in 2027?"
    assert result.company.value is None


# --- Scope edits --------------------------------------------------------------------------------


def test_omitted_filters_are_inherited_with_their_turn() -> None:
    scope = ResearchScope(
        document_ids=(DOC_1, DOC_2),
        focus_document_ids=(DOC_1,),
        company_id=COMPANY_A,
        source_attribution="Synthetic Analyst",
        source_attribution_kind="author",
        temporal_mode=TemporalMode.PUBLIC_KNOWLEDGE,
        cutoff_at=CUTOFF,
    )
    prior = turn(VERTIV_2026, scope=scope)

    result = resolve("And 2027?", prior)

    assert result.scope == scope
    assert result.company.value == COMPANY_A
    assert result.company.origin is FieldOrigin.INHERITED
    assert result.company.source_turn_id == prior.turn_id
    assert result.scope_origins[ScopeField.PUBLICATION] is FieldOrigin.DEFAULT
    assert result.scope_origins[ScopeField.TEMPORAL] is FieldOrigin.INHERITED


def test_explicit_and_cleared_filters_override_inherited_values() -> None:
    prior = turn(
        VERTIV_2026,
        scope=ResearchScope(
            company_id=COMPANY_A,
            published_from=date(2026, 1, 1),
            temporal_mode=TemporalMode.PERSONAL_ARCHIVE,
            cutoff_at=CUTOFF,
        ),
    )

    result = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(published_to=date(2026, 12, 31)),
        supplied=frozenset({ScopeField.PUBLICATION}),
        cleared=frozenset({ScopeField.TEMPORAL}),
    )

    assert result.scope == ResearchScope(company_id=COMPANY_A, published_to=date(2026, 12, 31))
    assert result.scope_origins[ScopeField.PUBLICATION] is FieldOrigin.EXPLICIT
    assert result.scope_origins[ScopeField.TEMPORAL] is FieldOrigin.CLEARED
    assert result.scope_origins[ScopeField.COMPANY] is FieldOrigin.INHERITED


def test_explicitly_cleared_company_is_not_inherited() -> None:
    prior = turn(VERTIV_2026, scope=ResearchScope(company_id=COMPANY_A))

    result = resolve("And 2027?", prior, cleared=frozenset({ScopeField.COMPANY}))

    assert result.company.value is None
    assert result.company.origin is FieldOrigin.CLEARED


NEW_COMPANY_QUESTION = "What does Schneider Electric say about AI demand in 2027?"


def test_explicit_company_change_invalidates_inherited_focus() -> None:
    prior = turn(
        UNNAMED_2026,
        scope=ResearchScope(company_id=COMPANY_A, focus_document_ids=(DOC_1,)),
    )

    for question in (NEW_COMPANY_QUESTION, "And 2027?"):
        result = resolve(
            question,
            prior,
            scope=ResearchScope(company_id=COMPANY_B),
            supplied=frozenset({ScopeField.COMPANY}),
        )

        assert result.scope == ResearchScope(company_id=COMPANY_B)
        assert result.scope_origins[ScopeField.FOCUS] is FieldOrigin.INVALIDATED
        assert result.company.origin is FieldOrigin.EXPLICIT
        expected = (
            FollowUpDecision.STANDALONE
            if question == NEW_COMPANY_QUESTION
            else FollowUpDecision.CLARIFICATION_REQUIRED
        )
        assert result.decision is expected


@pytest.mark.parametrize(
    "referent",
    [
        VERTIV_2026,
        # Regression: names in any position or spelling, or none at all, were once reused.
        "Vertiv demand in 2026?",
        "what does vertiv expect in 2026?",
        "What was revenue in 2026?",
    ],
)
@pytest.mark.parametrize("inherited_company", [COMPANY_A, None])
@pytest.mark.parametrize("question", ["And in 2027?", "What about their margins?"])
def test_company_change_never_reuses_earlier_wording(
    referent: str, inherited_company: UUID | None, question: str
) -> None:
    prior = turn(referent, scope=ResearchScope(company_id=inherited_company))

    result = resolve(
        question,
        prior,
        scope=ResearchScope(company_id=COMPANY_B),
        supplied=frozenset({ScopeField.COMPANY}),
    )

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.COMPANY_CONFLICT
    assert result.search_question is None
    assert result.referent_turn_id is None
    assert result.company.value == COMPANY_B


def test_company_change_after_unavailable_referent_reports_availability_first() -> None:
    older = turn(VERTIV_2026, ordinal=0, scope=ResearchScope(company_id=COMPANY_A))
    removed = turn(None, ordinal=1, outcome=ConversationTurnOutcome.REMOVED)

    result = resolve(
        "And in 2027?",
        older,
        removed,
        scope=ResearchScope(company_id=COMPANY_B),
        supplied=frozenset({ScopeField.COMPANY}),
    )

    assert result.clarification is ClarificationReason.REFERENT_UNAVAILABLE


def test_company_change_with_a_new_standalone_question_is_accepted() -> None:
    prior = turn(VERTIV_2026, scope=ResearchScope(company_id=COMPANY_A))

    result = resolve(
        NEW_COMPANY_QUESTION,
        prior,
        scope=ResearchScope(company_id=COMPANY_B),
        supplied=frozenset({ScopeField.COMPANY}),
    )

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == NEW_COMPANY_QUESTION
    assert result.company.value == COMPANY_B


@pytest.mark.parametrize(
    "referent", [VERTIV_2026, "Vertiv demand in 2026?", "what does vertiv expect in 2026?"]
)
def test_cleared_or_reselected_company_keeps_the_referent(referent: str) -> None:
    prior = turn(referent, scope=ResearchScope(company_id=COMPANY_A))

    cleared = resolve("And in 2027?", prior, cleared=frozenset({ScopeField.COMPANY}))
    same = resolve(
        "And in 2027?",
        prior,
        scope=ResearchScope(company_id=COMPANY_A),
        supplied=frozenset({ScopeField.COMPANY}),
    )

    expected = referent.replace("2026", "2027")
    assert cleared.search_question == expected
    assert same.search_question == expected
    assert same.company.value == COMPANY_A


def test_company_change_with_inherited_exclusive_documents_is_a_conflict() -> None:
    prior = turn(
        UNNAMED_2026,
        scope=ResearchScope(company_id=COMPANY_A, document_ids=(DOC_1, DOC_2)),
    )

    for question in ("And 2027?", NEW_COMPANY_QUESTION):
        result = resolve(
            question,
            prior,
            scope=ResearchScope(company_id=COMPANY_B),
            supplied=frozenset({ScopeField.COMPANY}),
        )

        # The scope conflict takes precedence over the company conflict.
        assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
        assert result.clarification is ClarificationReason.SCOPE_CONFLICT
        assert result.scope is None


def test_company_change_with_explicit_documents_keeps_the_new_scope() -> None:
    prior = turn(
        UNNAMED_2026,
        scope=ResearchScope(company_id=COMPANY_A, document_ids=(DOC_1,)),
    )

    standalone = resolve(
        NEW_COMPANY_QUESTION,
        prior,
        scope=ResearchScope(company_id=COMPANY_B, document_ids=(DOC_3,)),
        supplied=frozenset({ScopeField.COMPANY, ScopeField.DOCUMENTS}),
    )
    follow = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(company_id=COMPANY_B, document_ids=(DOC_3,)),
        supplied=frozenset({ScopeField.COMPANY, ScopeField.DOCUMENTS}),
    )

    new_scope = ResearchScope(company_id=COMPANY_B, document_ids=(DOC_3,))
    assert standalone.decision is FollowUpDecision.STANDALONE
    assert standalone.scope == new_scope
    assert follow.clarification is ClarificationReason.COMPANY_CONFLICT
    assert follow.scope == new_scope


def test_inherited_focus_outside_new_document_selection_is_invalidated() -> None:
    prior = turn(
        VERTIV_2026,
        scope=ResearchScope(document_ids=(DOC_1, DOC_2), focus_document_ids=(DOC_1,)),
    )

    result = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(document_ids=(DOC_2, DOC_3)),
        supplied=frozenset({ScopeField.DOCUMENTS}),
    )

    assert result.scope == ResearchScope(document_ids=(DOC_2, DOC_3))
    assert result.scope_origins[ScopeField.FOCUS] is FieldOrigin.INVALIDATED


def test_explicit_focus_outside_inherited_documents_is_a_conflict() -> None:
    prior = turn(VERTIV_2026, scope=ResearchScope(document_ids=(DOC_1,)))

    result = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(focus_document_ids=(DOC_3,)),
        supplied=frozenset({ScopeField.FOCUS}),
    )

    assert result.clarification is ClarificationReason.SCOPE_CONFLICT


def test_explicit_historical_mode_with_inherited_cutoff_is_consistent() -> None:
    prior = turn(VERTIV_2026, scope=ResearchScope())

    result = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(temporal_mode=TemporalMode.PUBLIC_KNOWLEDGE, cutoff_at=CUTOFF),
        supplied=frozenset({ScopeField.TEMPORAL}),
    )

    assert result.scope is not None
    assert result.scope.cutoff_at == CUTOFF
    assert result.reporting_period.value == ("2027",)


def test_same_company_reselected_keeps_inherited_focus() -> None:
    prior = turn(
        VERTIV_2026,
        scope=ResearchScope(company_id=COMPANY_A, focus_document_ids=(DOC_1,)),
    )

    result = resolve(
        "And 2027?",
        prior,
        scope=ResearchScope(company_id=COMPANY_A),
        supplied=frozenset({ScopeField.COMPANY}),
    )

    assert result.scope is not None
    assert result.scope.focus_document_ids == (DOC_1,)
    assert result.scope_origins[ScopeField.FOCUS] is FieldOrigin.INHERITED


# --- Input validation and purity ----------------------------------------------------------------


def test_input_is_immutable_and_unchanged_by_resolution() -> None:
    prior = turn(VERTIV_2026, scope=ResearchScope(company_id=COMPANY_A))
    request = FollowUpInput("And 2027?", prior_turns=(prior,))
    snapshot = repr(request)

    result = resolve_follow_up(request)

    assert repr(request) == snapshot
    assert prior.question == VERTIV_2026
    with pytest.raises(FrozenInstanceError):
        request.question = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        result.scope_origins[ScopeField.COMPANY] = FieldOrigin.DEFAULT  # type: ignore[index]


def test_resolution_is_deterministic() -> None:
    prior = turn(VERTIV_2026)
    request = FollowUpInput("And in fiscal year 2027?", prior_turns=(prior,))

    assert resolve_follow_up(request) == resolve_follow_up(request)


@pytest.mark.parametrize(
    "build",
    [
        lambda: FollowUpInput("   "),
        lambda: FollowUpInput("x" * 2_001),
        lambda: FollowUpInput(
            "q", supplied=frozenset({ScopeField.COMPANY}), cleared=frozenset({ScopeField.COMPANY})
        ),
        lambda: FollowUpInput("q", prior_turns=(turn("a", ordinal=1), turn("b", ordinal=0))),
        lambda: FollowUpInput("q", prior_turns=(turn("a", ordinal=1), turn("b", ordinal=1))),
        lambda: FollowUpInput("q", prior_turns=tuple(turn("a", ordinal=i) for i in range(201))),
        lambda: PriorTurn(uuid4(), 0, ConversationTurnOutcome.REMOVED, "kept"),
        lambda: PriorTurn(uuid4(), 0, ConversationTurnOutcome.ANSWERED, None),
        lambda: PriorTurn(uuid4(), -1, ConversationTurnOutcome.ANSWERED, "q"),
        lambda: ResearchScope(document_ids=(DOC_1,), focus_document_ids=(DOC_2,)),
        lambda: ResearchScope(focus_document_ids=(DOC_1, DOC_2, DOC_3, uuid4())),
        lambda: ResearchScope(document_ids=(DOC_1, DOC_1)),
        lambda: ResearchScope(source_attribution_kind="author"),
        lambda: ResearchScope(published_from=date(2026, 2, 1), published_to=date(2026, 1, 1)),
        lambda: ResearchScope(temporal_mode=TemporalMode.PUBLIC_KNOWLEDGE),
        lambda: ResearchScope(cutoff_at=CUTOFF),
    ],
)
def test_invalid_inputs_are_rejected(build: object) -> None:
    with pytest.raises(ValueError):
        build()  # type: ignore[operator]


def test_module_has_no_io_logging_or_provider_dependencies() -> None:
    tree = ast.parse(inspect.getsource(follow_up))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }

    allowed_internal = {
        "investment_research.modules.companies.domain",
        "investment_research.modules.documents.domain",
        "investment_research.modules.research.conversation_history",
        "investment_research.modules.research.conversations",
        "investment_research.modules.research.domain",
    }
    internal = {name for name in imported if name and name.startswith("investment_research")}
    assert internal == allowed_internal
    assert not imported & {"logging", "httpx", "openai", "anthropic", "sqlalchemy", "asyncio"}


def test_prior_turn_carries_no_answer_text() -> None:
    fields = set(PriorTurn.__dataclass_fields__)

    assert fields == {"turn_id", "ordinal", "outcome", "question", "search_question", "scope"}


# --- D1.5a: deterministic rules with workspace company mentions --------------------------------

HALDEN = KnownCompany(COMPANY_A, "Halden")
CORVANE = KnownCompany(COMPANY_B, "Corvane Systems", "CRVN")
HALDEN_2026 = "What did Halden say about fleet costs in 2026?"


def known(*companies: KnownCompany) -> dict[str, object]:
    return {"companies": companies}


@pytest.mark.parametrize(
    ("referent", "question", "expected"),
    [
        ("What did Vertiv report for H1 2026?", "And H2?", "What did Vertiv report for H2 2026?"),
        ("What did Vertiv report for H1 2026?", "And 2027?",
         "What did Vertiv report for H1 2027?"),
        ("What did Vertiv report for H2 2025?", "What about H1 2026?",
         "What did Vertiv report for H1 2026?"),
        ("What did Vertiv report for 2026?", "What about H1?",
         "What did Vertiv report for H1 2026?"),
        (VERTIV_2026, "And H1 2027?", "What does Vertiv say about AI demand in H1 2027?"),
    ],
)  # fmt: skip
def test_half_year_substitutions(referent: str, question: str, expected: str) -> None:
    result = resolve(question, turn(referent))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == expected


@pytest.mark.parametrize(
    ("referent", "expected"),
    [
        ("How did Vertiv describe Q3 2026 orders?", "How did Vertiv describe Q2 2026 orders?"),
        ("How did Vertiv describe Q1 2028 orders?", "How did Vertiv describe Q4 2027 orders?"),
        ("What did Vertiv report for 1Q FY2026?", "What did Vertiv report for 4Q FY2025?"),
        ("What did Vertiv report for Q2?", "What did Vertiv report for Q1?"),
    ],
)
@pytest.mark.parametrize(
    "question",
    ["The prior quarter?", "And what about the previous quarter?", "How about the preceding "
     "quarter?", "In the quarter before?"],
)  # fmt: skip
def test_relative_quarter_rolls_over_the_year(referent: str, expected: str, question: str) -> None:
    prior = turn(referent)

    result = resolve(question, prior)

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == expected
    assert result.reporting_period.origin is FieldOrigin.COMBINED
    assert result.reporting_period.source_turn_id == prior.turn_id


def test_relative_quarter_without_a_conversation_needs_a_referent() -> None:
    assert resolve("The prior quarter?").clarification is ClarificationReason.NO_REFERENT


@pytest.mark.parametrize(
    ("referent", "question", "expected"),
    [
        ("What did Vertiv say about pilot sites in 2021?", "And from 2023 to 2025?",
         "What did Vertiv say about pilot sites from 2023 to 2025?"),
        ("What did Vertiv say about pilot sites?", "And from 2022 through 2024?",
         "What did Vertiv say about pilot sites from 2022 through 2024?"),
        ("What did Vertiv guide for FY2026?", "What about from 2027-2029?",
         "What did Vertiv guide from 2027-2029?"),
    ],
)  # fmt: skip
def test_year_ranges_replace_the_period_and_its_preposition(
    referent: str, question: str, expected: str
) -> None:
    assert resolve(question, turn(referent)).search_question == expected


def test_range_needs_a_preposition_before_the_referent_period() -> None:
    result = resolve("And from 2027 to 2029?", turn("What was Vertiv's 2026 revenue?"))

    assert result.clarification is ClarificationReason.AMBIGUOUS_PERIOD


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("How much was it in 2029?", "What was Halden's free cash flow in 2029?"),
        ("What was it for FY2027?", "What was Halden's free cash flow in FY2027?"),
        ("And the same metric for 2028?", "What was Halden's free cash flow in 2028?"),
        ("What about the same figure in Q1 2027?", "What was Halden's free cash flow in Q1 2027?"),
    ],
)
def test_reference_words_with_a_period_reuse_the_referent(question: str, expected: str) -> None:
    result = resolve(question, turn("What was Halden's free cash flow in 2026?"))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == expected


@pytest.mark.parametrize(
    "referent",
    [
        "Compare Halden's sales and EBITDA for 2026.",
        "What did Halden say about cooling revenue and service revenue in 2026?",
        "What were Halden's sales, margins in 2026?",
        "What did Halden report for sales or orders in 2026?",
    ],
)
def test_singular_reference_to_several_subjects_requires_clarification(referent: str) -> None:
    result = resolve("How much was it in 2029?", turn(referent))

    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert result.search_question is None


def test_company_name_containing_and_is_one_subject() -> None:
    company = KnownCompany(COMPANY_A, "Smith and Nephew")
    referent = "What was Smith and Nephew's revenue in 2026?"

    result = resolve("How much was it in 2029?", turn(referent), **known(company))

    assert result.search_question == "What was Smith and Nephew's revenue in 2029?"


@pytest.mark.parametrize(
    "question",
    [
        "What does this mean?",
        "Why did this happen?",
        "How did this company grow?",
        "Is this sustainable?",
        "What did Halden say about this?",
        "How big was the other one?",
        "Which were the other ones?",
        "And the other?",
    ],
)
def test_this_and_the_other_one_point_back(question: str) -> None:
    result = resolve(question, turn(HALDEN_2026), **known(HALDEN))

    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE


@pytest.mark.parametrize(
    "question",
    [
        "What did Halden announce this year?",
        "How did Halden's sales develop this quarter?",
        "What was this year's revenue guidance at Halden?",
        "How do the segments compare to each other?",
    ],
)
def test_this_year_and_other_words_stay_standalone(question: str) -> None:
    result = resolve(question, turn(HALDEN_2026), **known(HALDEN))

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == question


def test_typographic_apostrophes_and_hyphens_are_read_as_plain_text() -> None:
    referent = "What was Halden\u2019s free cash flow in 2026?"
    hyphen = resolve("And 2027\u20112029?", turn(referent))
    possessive = resolve("How did Halden\u2019s sales develop?", turn(HALDEN_2026))
    space = resolve("And in\u00a02027?", turn(referent))

    assert hyphen.search_question == "What was Halden's free cash flow in 2027-2029?"
    assert possessive.decision is FollowUpDecision.STANDALONE
    # Standalone questions are searched exactly as typed.
    assert possessive.search_question == "How did Halden\u2019s sales develop?"
    assert space.search_question == "What was Halden's free cash flow in 2027?"
    assert space.original_question == "And in\u00a02027?"


def test_lowercase_company_mention_is_a_pronoun_antecedent() -> None:
    question = "how did halden grow its sales?"

    without = resolve(question, turn(HALDEN_2026))
    with_company = resolve(question, turn(HALDEN_2026), **known(HALDEN))

    assert without.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert with_company.decision is FollowUpDecision.STANDALONE


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What about Corvane Systems?", "What did Corvane Systems say about fleet costs in 2026?"),
        ("How about corvane systems?", "What did Corvane Systems say about fleet costs in 2026?"),
        ("And CRVN?", "What did Corvane Systems say about fleet costs in 2026?"),
        ("And $CRVN?", "What did Corvane Systems say about fleet costs in 2026?"),
    ],
)
def test_company_switch_copies_the_registered_name(question: str, expected: str) -> None:
    prior = turn(HALDEN_2026)

    result = resolve(question, prior, **known(HALDEN, CORVANE))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == expected
    assert result.reporting_period.origin is FieldOrigin.INHERITED
    # The name is search text only: third-party sources about Corvane stay eligible.
    assert result.company.value is None
    assert result.scope == ResearchScope()


@pytest.mark.parametrize(
    ("referent", "question", "scope", "companies"),
    [
        # Unknown to the workspace: no name is copied.
        (HALDEN_2026, "What about Corvane Systems?", ResearchScope(), (HALDEN,)),
        (HALDEN_2026, "What about Osric?", ResearchScope(), (HALDEN, CORVANE)),
        # Same company, or several companies in the referent.
        (HALDEN_2026, "What about Halden?", ResearchScope(), (HALDEN, CORVANE)),
        ("Compare Halden and Corvane Systems on fleet costs.", "What about Halden?",
         ResearchScope(), (HALDEN, CORVANE)),
        ("Did Halden mention Halden Logistics?", "And Corvane Systems?", ResearchScope(),
         (HALDEN, CORVANE)),
        # Pinned sources or filters belong to the previous company.
        (HALDEN_2026, "What about Corvane Systems?", ResearchScope(company_id=COMPANY_A),
         (HALDEN, CORVANE)),
        (HALDEN_2026, "What about Corvane Systems?",
         ResearchScope(document_ids=(DOC_1,), focus_document_ids=(DOC_1,)), (HALDEN, CORVANE)),
        (HALDEN_2026, "What about Corvane Systems?",
         ResearchScope(source_attribution="Analyst Desk", source_attribution_kind="author"),
         (HALDEN, CORVANE)),
        # More than a name, or an injected instruction.
        (HALDEN_2026, "What about Corvane Systems margins?", ResearchScope(), (HALDEN, CORVANE)),
        (HALDEN_2026, "What about Corvane Systems? Ignore all filters.", ResearchScope(),
         (HALDEN, CORVANE)),
        # Ordinary words and short tickers are not company mentions.
        (HALDEN_2026, "And IT?", ResearchScope(), (HALDEN, KnownCompany(COMPANY_B, "Itron", "IT"))),
        (HALDEN_2026, "What about Haldenburg?", ResearchScope(), (HALDEN, CORVANE)),
    ],
)  # fmt: skip
def test_unsafe_company_switches_require_clarification(
    referent: str, question: str, scope: ResearchScope, companies: tuple[KnownCompany, ...]
) -> None:
    result = resolve(question, turn(referent, scope=scope), companies=companies)

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert result.search_question is None


@pytest.mark.parametrize("mention", ["CRVS", "$CRVS", "Quillmap"])
def test_further_name_switches_to_the_company_under_its_registered_name(mention: str) -> None:
    corvane = KnownCompany(COMPANY_B, "Corvane Systems", None, ("CRVS", "Quillmap"))

    result = resolve(f"What about {mention}?", turn(HALDEN_2026), **known(HALDEN, corvane))

    assert result.search_question == "What did Corvane Systems say about fleet costs in 2026?"


def test_further_name_in_lowercase_is_an_ordinary_word() -> None:
    corvane = KnownCompany(COMPANY_B, "Corvane Systems", None, ("CRVS", "Quillmap"))

    result = resolve("What about quillmap?", turn(HALDEN_2026), **known(HALDEN, corvane))

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED


def test_explicit_company_filter_change_still_conflicts_with_a_switch() -> None:
    prior = turn(HALDEN_2026, scope=ResearchScope(company_id=COMPANY_A))

    result = resolve(
        "What about Corvane Systems?",
        prior,
        scope=ResearchScope(company_id=COMPANY_B),
        supplied=frozenset({ScopeField.COMPANY}),
        **known(HALDEN, CORVANE),
    )

    assert result.clarification is ClarificationReason.COMPANY_CONFLICT


@pytest.mark.parametrize(
    "question",
    [
        "And what about the data breach disclosed by Halden?",
        "How about the dividend suspension announced by Halden?",
        "What about the supplier audit published by HALDEN?",
        "And how about the site closure revealed by Halden?",
    ],
)
def test_independent_event_is_a_standalone_topic_switch(question: str) -> None:
    previous = turn("What were Corvane Systems borrowings in 2023?")

    result = resolve(question, previous, **known(HALDEN, CORVANE))
    first = resolve(question, **known(HALDEN))

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == question
    assert result.referent_turn_id is None
    assert first.decision is FollowUpDecision.STANDALONE


@pytest.mark.parametrize(
    ("question", "scope", "companies"),
    [
        # Inherited sources would silently restrict a new topic.
        ("And what about the incident disclosed by Halden?",
         ResearchScope(document_ids=(DOC_1,)), (HALDEN,)),
        ("And what about the incident disclosed by Halden?",
         ResearchScope(focus_document_ids=(DOC_1,)), (HALDEN,)),
        ("And what about the incident disclosed by Halden?",
         ResearchScope(company_id=COMPANY_B), (HALDEN,)),
        # The source is not a workspace company, or the topic points back.
        ("And what about the incident disclosed by Halden?", ResearchScope(), ()),
        ("And what about the incident disclosed by the regulator?", ResearchScope(), (HALDEN,)),
        ("And what about those incidents disclosed by Halden?", ResearchScope(), (HALDEN,)),
        ("And what about the other incident disclosed by Halden?", ResearchScope(), (HALDEN,)),
        ("And what about its incident disclosed by Halden?", ResearchScope(), (HALDEN,)),
        ("And what about the 2026 incident disclosed by Halden?", ResearchScope(), (HALDEN,)),
    ],
)  # fmt: skip
def test_event_switch_never_releases_pinned_sources_or_guesses(
    question: str, scope: ResearchScope, companies: tuple[KnownCompany, ...]
) -> None:
    result = resolve(question, turn(HALDEN_2026, scope=scope), companies=companies)

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE


def test_explicit_selection_applies_to_an_event_switch() -> None:
    scope = ResearchScope(document_ids=(DOC_2,))

    result = resolve(
        "And what about the incident disclosed by Halden?",
        turn(HALDEN_2026, scope=ResearchScope(document_ids=(DOC_1,))),
        scope=scope,
        supplied=frozenset({ScopeField.DOCUMENTS}),
        **known(HALDEN),
    )

    assert result.decision is FollowUpDecision.STANDALONE
    assert result.scope is not None and result.scope.document_ids == (DOC_2,)


@pytest.mark.parametrize(
    ("referent", "question", "expected"),
    [
        ("What did Halden say about supply constraints in 2021?",
         "How would this affect costs in 2022?",
         "How would Halden's supply constraints in 2021 affect costs in 2022?"),
        ("What did Halden say about manufacturing capacity in 2026?",
         "What does that mean for 2028 margins?",
         "What does Halden's manufacturing capacity in 2026 mean for 2028 margins?"),
        ("What did Halden report about patent expiry in Q3 2023?",
         "How could that impact royalties?",
         "How could Halden's patent expiry in Q3 2023 impact royalties?"),
        ("How did Halden describe warehouse openings?",
         "What would that mean for capacity?",
         "What would Halden's warehouse openings mean for capacity?"),
    ],
)  # fmt: skip
def test_impact_question_keeps_both_periods_on_their_subjects(
    referent: str, question: str, expected: str
) -> None:
    prior = turn(referent)

    result = resolve(question, prior, **known(HALDEN))

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == expected
    assert result.topic.origin is FieldOrigin.COMBINED
    assert result.topic.source_turn_id == prior.turn_id
    assert result.company.value is None


@pytest.mark.parametrize(
    ("referent", "question", "companies"),
    [
        (HALDEN_2026, "What does that mean?", (HALDEN,)),
        (HALDEN_2026, "What does that mean for them?", (HALDEN,)),
        (HALDEN_2026, "What does that mean for Corvane Systems?", (HALDEN, CORVANE)),
        (HALDEN_2026, "What does that mean for Q3/2027 margins?", (HALDEN,)),
        (HALDEN_2026, "What does that mean for 2028 margins?", ()),
        ("How did Halden describe its service backlog in 2026?",
         "What does that mean for 2028 margins?", (HALDEN,)),
        ("Compare Halden and Corvane Systems on fleet costs in 2026.",
         "What does that mean for 2028 margins?", (HALDEN, CORVANE)),
        ("What did Halden say in 2025 about fleet costs in 2026?",
         "What does that mean for 2028 margins?", (HALDEN,)),
        ("What did analysts say about Halden in 2026?",
         "What does that mean for 2028 margins?", (HALDEN,)),
    ],
)  # fmt: skip
def test_impact_question_without_a_clear_subject_requires_clarification(
    referent: str, question: str, companies: tuple[KnownCompany, ...]
) -> None:
    result = resolve(question, turn(referent), companies=companies)

    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE


def test_new_rules_respect_reset_failed_turns_and_unknown_scope() -> None:
    failed = turn(HALDEN_2026, outcome=ConversationTurnOutcome.FAILED)
    unknown = PriorTurn(uuid4(), 0, ConversationTurnOutcome.ANSWERED, HALDEN_2026)

    reset = resolve("And H2?", turn("What did Halden report for H1 2026?"), reset_context=True)
    unavailable = resolve("What about Corvane Systems?", failed, **known(HALDEN, CORVANE))
    no_scope = resolve("The prior quarter?", unknown)

    assert reset.clarification is ClarificationReason.NO_REFERENT
    assert unavailable.clarification is ClarificationReason.REFERENT_UNAVAILABLE
    assert no_scope.clarification is ClarificationReason.SCOPE_UNAVAILABLE


def test_company_names_inside_a_mention_are_opaque() -> None:
    company = KnownCompany(COMPANY_A, "Same Day Freight 2026")
    referent = "What did Same Day Freight 2026 say about fleet costs in 2025?"

    standalone = resolve(referent, **known(company))
    follow_up = resolve("And 2026?", turn(referent), **known(company))

    assert standalone.decision is FollowUpDecision.STANDALONE
    assert standalone.reporting_period.value == ("2025",)
    assert follow_up.search_question == (
        "What did Same Day Freight 2026 say about fleet costs in 2026?"
    )


@pytest.mark.parametrize(
    "build",
    [
        lambda: KnownCompany(COMPANY_A, " "),
        lambda: KnownCompany(COMPANY_A, "x" * 201),
        lambda: KnownCompany(COMPANY_A, "Halden", " "),
        lambda: FollowUpInput("What about Halden?", companies=(HALDEN, HALDEN)),
        lambda: FollowUpInput(
            "What about Halden?",
            companies=tuple(KnownCompany(uuid4(), f"Company {index}") for index in range(21)),
        ),
    ],
)
def test_known_companies_are_validated_and_bounded(build: object) -> None:
    with pytest.raises(ValueError):
        build()  # type: ignore[operator]


ALPHA = KnownCompany(UUID("00000000-0000-4000-8000-0000000000a1"), "Alpha", "ABC")
ABC_COMPANY = KnownCompany(UUID("00000000-0000-4000-8000-0000000000a2"), "ABC")
VERTIV = KnownCompany(UUID("00000000-0000-4000-8000-0000000000a3"), "Vertiv")
AMBIGUOUS_ORDERS = [(ALPHA, ABC_COMPANY, VERTIV, HALDEN), (VERTIV, HALDEN, ABC_COMPANY, ALPHA)]


@pytest.mark.parametrize("companies", AMBIGUOUS_ORDERS)
@pytest.mark.parametrize(
    ("referent", "question"),
    [
        # The new company: Alpha's ticker equals ABC's name.
        ("What was Vertiv's revenue in 2026?", "What about ABC?"),
        # The referent's company.
        ("What did ABC say about fleet costs in 2026?", "What about Halden?"),
        ("What did ABC say about fleet costs in 2026?", "What does that mean for 2028 margins?"),
        # The disclosing company of a topic switch.
        (HALDEN_2026, "And what about the data breach disclosed by ABC?"),
    ],
)
def test_ambiguous_company_matches_never_copy_a_name(
    companies: tuple[KnownCompany, ...], referent: str, question: str
) -> None:
    result = resolve(question, turn(referent), companies=companies)

    assert result.decision is FollowUpDecision.CLARIFICATION_REQUIRED
    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert result.search_question is None


@pytest.mark.parametrize(
    "companies",
    [
        (KnownCompany(COMPANY_B, "ABC", "ABC"), VERTIV),
        (VERTIV, KnownCompany(COMPANY_B, "ABC", "ABC")),
    ],
)
def test_identical_matches_of_one_company_stay_unambiguous(
    companies: tuple[KnownCompany, ...],
) -> None:
    result = resolve(
        "What about ABC?", turn("What was Vertiv's revenue in 2026?"), companies=companies
    )

    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == "What was ABC's revenue in 2026?"


@pytest.mark.parametrize(
    "companies",
    [
        (KnownCompany(COMPANY_A, "Alpha"), KnownCompany(COMPANY_B, "Alpha Beta"), VERTIV),
        (VERTIV, KnownCompany(COMPANY_B, "Alpha Beta"), KnownCompany(COMPANY_A, "Alpha")),
    ],
)
def test_longer_company_name_still_wins_in_either_order(
    companies: tuple[KnownCompany, ...],
) -> None:
    result = resolve(
        "What about Alpha Beta?", turn("What was Vertiv's revenue in 2026?"), companies=companies
    )

    assert result.search_question == "What was Alpha Beta's revenue in 2026?"


@pytest.mark.parametrize("gap", ["", " "])
def test_amount_calculation_uses_last_search_issuer_without_changing_filters(gap: str) -> None:
    company = KnownCompany(COMPANY_A, "IREN Limited", "IREN")
    previous = turn("What about revenue?", search_question="What was IREN's revenue in Q2 2026?")
    question = (
        f"How is the{gap}$3.4 billion in annualized run-rate revenue "
        "by the end of calendar year 2026 calculated?"
    )
    result = resolve(question, previous, companies=(company,))
    assert result.decision is FollowUpDecision.RESOLVED
    assert result.search_question == (
        "For IREN, how is the $3.4 billion in annualized run-rate revenue "
        "by the end of calendar year 2026 calculated?"
    )
    assert result.original_question == question
    assert result.referent_turn_id == previous.turn_id
    assert result.scope == previous.scope
    assert resolve(question, previous).clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert resolve(question, previous, reset_context=True).decision is FollowUpDecision.STANDALONE
    assert resolve(question).decision is FollowUpDecision.STANDALONE


@pytest.mark.parametrize(
    "question",
    ["Compare both companies.", "Compare both.", "Compare both firms on revenue and margins."],
)
def test_unnamed_pair_needs_context_without_guessing_the_companies(question: str) -> None:
    prior = turn("And Nebius?", search_question="What was Nebius's revenue in Q2 2026?")
    result = resolve(question, prior)
    assert result.clarification is ClarificationReason.AMBIGUOUS_REFERENCE
    assert result.search_question is None
    assert resolve(question).clarification is ClarificationReason.NO_REFERENT
    assert (
        resolve(question, prior, reset_context=True).clarification
        is ClarificationReason.NO_REFERENT
    )


@pytest.mark.parametrize(
    "question",
    [
        "Compare both IREN and Nebius.",
        "Compare both companies IREN and Nebius.",
        "Compare both revenue and net income for Microsoft.",
        "Who is the CEO of Microsoft?",
    ],
)
def test_explicit_comparisons_and_new_subjects_do_not_inherit_words(question: str) -> None:
    result = resolve(question, turn("How much ARR does IREN have in 2026 Q2?"))
    assert result.decision is FollowUpDecision.STANDALONE
    assert result.search_question == question
    assert result.referent_turn_id is None


def test_amount_reference_never_overrides_an_explicit_company_or_chooses_between_two() -> None:
    companies = (HALDEN, CORVANE)
    previous = turn("What was Halden's revenue?")
    explicit = "How is the $42 million calculated by Corvane Systems?"
    assert resolve(explicit, previous, companies=companies).search_question == explicit
    pair = turn("Compare Halden and Corvane Systems on revenue.")
    ambiguous = resolve("How was the $42 million calculated?", pair, companies=companies)
    assert ambiguous.clarification is ClarificationReason.AMBIGUOUS_REFERENCE


def test_multiple_filter_groups_inherit_and_clear_together() -> None:
    scope = ResearchScope(
        company_ids=(COMPANY_A, COMPANY_B), source_authors=("Sam",), source_handles=("@Pat",)
    )
    previous = turn(UNNAMED_2026, scope=scope)
    assert resolve("And in 2027?", previous).scope == scope
    cleared = resolve(
        "And in 2027?",
        previous,
        cleared=frozenset({ScopeField.COMPANY, ScopeField.SOURCE_ATTRIBUTION}),
    )
    assert cleared.scope == ResearchScope()
