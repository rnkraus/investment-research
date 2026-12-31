"""Repack synthetic PDF and pasted text without publishing any candidate."""

from uuid import uuid4

import pytest
from sqlalchemy import Engine, select

from investment_research.infrastructure.database.chunk_membership import LayoutMismatchError
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.modules.documents.domain import OriginalMediaType, SourceLocatorKind
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import (
    ChunkSetRow,
    SqlAlchemyProcessingRepository,
)
from investment_research.modules.research.citable_unit_contracts import CitableUnitError
from investment_research.modules.research.contracts import UnvalidatedEvidenceReference
from investment_research.modules.research.member_citations import build_member_catalog
from scripts.shared_chunk_preview import preview_members
from tests.integration.test_processing_postgresql import (
    FIXTURE_TEXT,
    make_capture,
    make_lexical_output,
    make_run,
    make_workspace,
    persist_workspace_and_capture,
)


@pytest.mark.parametrize("pasted", [False, True])
def test_second_block_citation_and_rollback(
    integration_database_engine: Engine, pasted: bool
) -> None:
    engine = integration_database_engine
    sessions = create_session_factory(engine)
    context, workspace = make_workspace()
    doc, version, original = make_capture(context)
    if pasted:
        original = original.model_copy(
            update={
                "media_type": OriginalMediaType.PLAIN_TEXT,
                "storage_key": original.storage_key.removesuffix(".pdf") + ".txt",
            }
        )
    persist_workspace_and_capture(engine, context, workspace, (doc, version, original))
    run = make_run(context, version.id, state=ProcessingState.LEXICAL_READY)
    first, active, chunk = make_lexical_output(context, run)
    if pasted:
        first = first.model_copy(
            update={"page_number": None, "source_locator_kind": SourceLocatorKind.TEXT_PASSAGE}
        )
    start = len(FIXTURE_TEXT) + 2
    second = first.model_copy(
        update={
            "id": uuid4(),
            "ordinal": 1,
            "start_character": start,
            "end_character": start + len(FIXTURE_TEXT),
        }
    )
    other = chunk.model_copy(update={"id": uuid4(), "ordinal": 1, "structure_block_id": second.id})
    with transactional_session(sessions) as db:
        SqlAlchemyProcessingRepository(db).add_run(context, run)
    with transactional_session(sessions) as db:
        SqlAlchemyProcessingRepository(db).add_lexical_output(
            context, [first, second], active, [chunk, other]
        )

    with pytest.raises(LayoutMismatchError):
        preview_members(sessions, make_workspace()[0], active.id)
    (candidate,) = preview_members(sessions, context, active.id)
    catalog = build_member_catalog(context.workspace_id, uuid4(), uuid4(), (candidate,))
    unit = next(u for u in catalog.units if u.member_ordinal == 1)
    (quote,) = catalog.resolve((unit.id,))
    assert quote.structure_block_id == second.id
    assert quote.exact_text == FIXTURE_TEXT
    assert quote.start_character == 0
    assert quote.page_number == (None if pasted else 1)
    assert quote.source_start_character == (start if pasted else None)
    assert quote.source_end_character == (second.end_character if pasted else None)
    with pytest.raises(CitableUnitError, match="crosses"):
        candidate.replay(
            UnvalidatedEvidenceReference(
                retrieval_candidate_id=candidate.source.retrieval_candidate_id,
                start_character=0,
                end_character=len(candidate.source.text),
                exact_text=candidate.source.text,
            )
        )
    with sessions() as db:
        assert db.scalars(
            select(ChunkSetRow.id).where(ChunkSetRow.workspace_id == context.workspace_id)
        ).all() == [active.id]
        assert SqlAlchemyProcessingRepository(db).list_active_chunks(context, run.id) == (
            chunk,
            other,
        )
