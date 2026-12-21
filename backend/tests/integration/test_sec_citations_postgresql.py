"""Verify the private catalog against persisted mixed retrieval and independent support."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine, delete, update

from investment_research.infrastructure.database.session import create_session_factory
from investment_research.infrastructure.evidence.sec_members import MemberCitationProbe
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    StatementSupportDecision,
    StatementSupportResult,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.persistence import ChunkSetRow, ChunkSourceRangeRow
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import ResearchRetrievalInput
from investment_research.modules.search.contracts import DenseRetrievalHit
from tests.integration.test_rrf_retrieval_postgresql import make_service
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
