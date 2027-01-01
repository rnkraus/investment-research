"""Verify the private catalog against persisted mixed retrieval and independent support."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine, delete, update

from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.evidence import sec_periods
from investment_research.infrastructure.evidence.sec_members import MemberCitationProbe
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    StatementSupportDecision,
    StatementSupportResult,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.persistence import ChunkSetRow, ChunkSourceRangeRow
from investment_research.modules.research.citable_unit_contracts import (
    CitableUnitError,
    CitableUnitLimitError,
)
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.search.contracts import DenseRetrievalHit
from tests.integration.test_rrf_retrieval_postgresql import RecordingReranker, make_service
from tests.integration.test_sec_confirmation_postgresql import workspace
from tests.integration.test_sec_hybrid_postgresql import _legacy, mixed_repositories
from tests.integration.test_sec_indexing_postgresql import index_synthetic_html


def test_sec_citation_replay(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch)
    assert indexed
    context, (prose, cell) = indexed
    _, pdf = _legacy(engine, context, pasted=False)
    _, note = _legacy(engine, context, pasted=True)
    sessions = create_session_factory(engine)
    service = make_service(
        engine,
        tuple(
            DenseRetrievalHit(chunk_id=key, raw_score=0.8) for key in (prose.id, cell.id, pdf, note)
        ),
        repositories=mixed_repositories(engine),
    )
    result = service.retrieve(context, ResearchRetrievalInput(question="revenue"))
    probe = MemberCitationProbe(sessions)
    catalog = probe.load(context, result)
    assert not catalog.reduced_coverage
    assert catalog == probe.load(context, result)
    assert len(catalog.candidates) == 4
    tables = {c.source.chunk_id: c.table for c in catalog.candidates}
    # The synthetic value has neither a row label nor a column label.
    found = tables.pop(cell.id)
    assert found is not None and found.unresolved == {cell.structure_block_id}
    assert set(tables.values()) == {None}
    assert not any(c.periods for c in catalog.candidates)
    with monkeypatch.context() as patched:
        # The synthetic text names no period. Only the stored blocks above a passage matter here.
        patched.setattr(sec_periods, "needs_period", lambda text: True)
        patched.setattr(
            sec_periods,
            "period_lines",
            lambda blocks: {each.block_id: each.text for each in blocks if not each.in_table},
        )
        periods = {c.source.chunk_id: c.periods for c in probe.load(context, result).candidates}
    assert periods.pop(prose.id) == {
        m.block.id: m.block.text
        for c in catalog.candidates
        if c.source.chunk_id == prose.id
        for m in c.members
    }
    assert not any(periods.values())
    handles = {u.proposal.exact_text: u.id for u in catalog.units}
    assert set(handles) == {
        "Revenue & profit",
        "📊 Operating margins grew.",
        "12%",
        "Revenue increased.",
        "Revenue from operations.",
    }
    first, second = catalog.resolve(
        (handles["Revenue & profit"], handles["📊 Operating margins grew."])
    )
    assert first.retrieval_candidate_id == second.retrieval_candidate_id
    assert first.structure_block_id == prose.structure_block_id != second.structure_block_id
    assert first.source_locator_kind == second.source_locator_kind == SourceLocatorKind.HTML_BLOCK
    assert second.start_character == 0 and second.end_character == len("📊 Operating margins grew.")
    assert (
        second.page_number is second.source_start_character is second.source_end_character is None
    )
    page, text = catalog.resolve(
        (handles["Revenue increased."], handles["Revenue from operations."])
    )
    assert page.page_number == 2 and page.source_locator_kind == SourceLocatorKind.PDF_PAGE
    assert text.source_start_character == 0 and text.source_end_character == len(text.exact_text)

    with pytest.raises(CitableUnitError):
        probe.load(workspace(engine), result)
    with pytest.raises(CitableUnitError):
        probe.load(context, result.model_copy(update={"sources": result.sources[::-1]}))
    another = service.retrieve(context, ResearchRetrievalInput(question="revenue"))
    with pytest.raises(CitableUnitError):
        probe.load(context, another).resolve((handles["12%"],))

    evaluator = Mock()

    def judgment(supported: bool) -> StatementSupportResult:
        return StatementSupportResult(
            decision=StatementSupportDecision(supported=supported),
            usage=ProviderUsage(input_units=0, output_units=0),
        )

    with pytest.raises(CitableUnitError):
        probe.check_statement(
            context,
            result,
            replace(catalog, units=catalog.units[:-1]),
            "Claim",
            (handles["12%"],),
            evaluator,
        )
    evaluator.evaluate.assert_not_called()
    evaluator.evaluate.return_value = judgment(False)
    refs, decision = probe.check_statement(
        context, result, catalog, "Revenue grew 12% in 2026.", (handles["12%"],), evaluator
    )
    assert refs[0].exact_text == "12%" and not decision.decision.supported
    evaluator.evaluate.assert_called_once_with("Revenue grew 12% in 2026.", ("12%",))
    evaluator.evaluate.return_value = judgment(True)
    refs, decision = probe.check_statement(
        context,
        result,
        catalog,
        "Operating margins grew.",
        (handles[second.exact_text],),
        evaluator,
    )
    assert refs == (second,) and decision.decision.supported

    def deactivate(*args: object) -> StatementSupportResult:
        with sessions.begin() as db:
            db.execute(
                update(ChunkSetRow)
                .where(ChunkSetRow.id == prose.chunk_set_id)
                .values(is_active=False)
            )
        return judgment(True)

    evaluator.evaluate.side_effect = deactivate
    with pytest.raises(CitableUnitError):
        probe.check_statement(context, result, catalog, "Claim", (handles["12%"],), evaluator)
    with sessions.begin() as db:
        db.execute(
            update(ChunkSetRow).where(ChunkSetRow.id == prose.chunk_set_id).values(is_active=True)
        )
        db.execute(
            delete(ChunkSourceRangeRow).where(
                ChunkSourceRangeRow.chunk_id == prose.id, ChunkSourceRangeRow.ordinal == 1
            )
        )
    with pytest.raises(CitableUnitError):
        probe.load(context, result)


def test_sec_citation_budget_and_separator_after_ranking(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real oversized candidate must never become partial evidence."""
    engine = integration_database_engine
    indexed = index_synthetic_html(engine, tmp_path, monkeypatch, cell_text="A! " * 256 + "12%")
    assert indexed
    context, (prose, cell) = indexed
    hits = tuple(DenseRetrievalHit(chunk_id=x.id, raw_score=0.8) for x in (prose, cell))
    repositories = mixed_repositories(engine)
    query = ResearchRetrievalInput(question="revenue")
    result = make_service(engine, hits, repositories=repositories).retrieve(context, query)
    assert [s.chunk_id for s in result.sources] == [prose.id, cell.id]
    probe = MemberCitationProbe(create_session_factory(engine))
    catalog = probe.load(context, result)
    assert catalog.reduced_coverage
    assert [c.source.chunk_id for c in catalog.candidates] == [prose.id]
    first, second = catalog.units
    assert [u.proposal.exact_text for u in (first, second)] == [
        "Revenue & profit",
        "📊 Operating margins grew.",
    ]
    # Even an exact slice of the selected chunk is invalid across its newline.
    crossing = first.proposal.model_copy(
        update={"exact_text": prose.text, "end_character": len(prose.text)}
    )
    with pytest.raises(CitableUnitError, match="crosses a source boundary"):
        catalog.candidates[0].replay(crossing)
    forged = replace(catalog, units=(replace(first, proposal=crossing), second))
    evaluator = Mock()
    with pytest.raises(CitableUnitError):
        probe.check_statement(context, result, forged, "Claim", (first.id,), evaluator)
    evaluator.evaluate.assert_not_called()

    # Reverse the actual ranking. No complete leading candidate now fits.
    ranked = make_service(
        engine, hits, repositories=repositories, reranker=RecordingReranker()
    ).retrieve(context, query)
    assert [s.chunk_id for s in ranked.sources] == [cell.id, prose.id]
    with pytest.raises(CitableUnitLimitError, match="first candidate"):
        probe.load(context, ranked)
