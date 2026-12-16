"""Conversation schema upgrade and rollback on disposable synthetic databases."""

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text

from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.database.unit_of_work import (
    create_conversation_unit_of_work_factory,
)
from investment_research.modules.research.conversation_service import ManageConversationsService
from investment_research.modules.research.conversations import ConversationTurnAdmission
from investment_research.modules.research.domain import ResearchOutputMode
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from tests.integration.factories import FIXTURE_TIME, make_research_source, persist_research_source
from tests.integration.test_company_migration_postgresql import (
    company_migration_database as company_migration_database,
)

PREVIOUS = "0026_purge_start"
TABLES = {"conversations", "conversation_turns"}


def table_names(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_empty_database_upgrades_and_rolls_back(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, "head")
    command.check(config)
    assert table_names(engine) >= TABLES

    command.downgrade(config, PREVIOUS)
    assert not TABLES & table_names(engine)
    command.upgrade(config, "head")
    command.check(config)


def test_populated_database_keeps_legacy_requests_and_refuses_lossy_rollback(
    company_migration_database: tuple[Engine, Config],
) -> None:
    engine, config = company_migration_database
    command.upgrade(config, PREVIOUS)
    source = make_research_source(label="Conversation migration")
    persist_research_source(engine, source)

    command.upgrade(config, "head")
    command.check(config)
    factory = create_session_factory(engine)
    with engine.connect() as connection:
        # Legacy requests stay standalone; no historical conversation is fabricated.
        assert connection.scalar(text("SELECT count(*) FROM conversations")) == 0
        assert (
            connection.scalar(
                text("SELECT question FROM research_requests WHERE id = :id"),
                {"id": source.request.id},
            )
            == source.request.question
        )

    conversation_id = uuid4()
    with transactional_session(factory) as session:
        SqlAlchemyResearchRepository(session).add_request(
            source.context,
            source.request.model_copy(update={"id": uuid4(), "created_at": FIXTURE_TIME}),
            ConversationTurnAdmission(
                turn_id=uuid4(),
                conversation_id=conversation_id,
                starts_conversation=True,
                title="Synthetic migration chat",
                ordinal=0,
                mode=ResearchOutputMode.SOURCES_ONLY,
                submission_key=uuid4(),
                input_fingerprint="c" * 64,
            ),
        )
    with pytest.raises(RuntimeError, match="conversations exist"):
        command.downgrade(config, PREVIOUS)
    assert table_names(engine) >= TABLES

    service = ManageConversationsService(
        create_conversation_unit_of_work_factory(factory),
        clock=lambda: FIXTURE_TIME,
    )
    # The turn is still PENDING at FIXTURE_TIME, so deletion must wait for a terminal state.
    service.finish_turn(source.context, service.get(source.context, conversation_id).turns[0].id)
    service.delete(source.context, conversation_id)
    command.downgrade(config, PREVIOUS)
    assert not TABLES & table_names(engine)
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM research_requests WHERE id = :id"),
                {"id": source.request.id},
            )
            == 1
        )
    command.upgrade(config, "head")
    command.check(config)
