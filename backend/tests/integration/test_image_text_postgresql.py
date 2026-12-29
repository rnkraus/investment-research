"""Store, search and delete text read from PDF images. All readings are synthetic."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.exc import IntegrityError

from investment_research.infrastructure.database.document_deletion import (
    create_document_deletion_unit_of_work_factory,
)
from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.infrastructure.search.image_text import PostgresImageTextSearch
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import OriginalMediaType
from investment_research.modules.documents.persistence import DocumentRow, DocumentVersionRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.image_reading import PageReading
from investment_research.modules.processing.image_text import (
    ImagePageText,
    ImageTableValue,
    ImageTextLine,
)
from investment_research.modules.processing.image_text_persistence import (
    ImageTextPageRow,
    ImageTextRunRow,
)
from investment_research.modules.processing.image_text_runs import (
    LEASE,
    MAX_IMAGE_PAGES,
    ImageTextRunState,
    ImageTextStep,
)
from investment_research.modules.processing.page_images import ImageSurvey, UnreadPage
from investment_research.modules.processing.page_view import PageRegion
from investment_research.modules.search.domain import RetrievalFilters
from investment_research.modules.search.image_text import ImageTextHit, SearchImageTextService
from tests.integration.factories import (
    FIXTURE_TIME,
    ResearchSource,
    make_research_source,
    persist_research_source,
)
from tests.integration.test_lexical_search_postgresql import make_query, search
from tests.unit.test_image_reading import page_image

NOW = FIXTURE_TIME + timedelta(hours=1)
PLACE = PageRegion(left=0.1, top=0.2, right=0.6, bottom=0.3)
TABLE = "Three Months Ended March 2026\nZephyrine margin 1,234.5 [?]\nOther income 12"


def make_text(text: str) -> ImagePageText:
    return ImagePageText(
        rows=tuple(
            (ImageTextLine(text=line, box=PLACE, gaps=line.count("[?]")),)
            for line in text.splitlines()
        ),
        values=(ImageTableValue(value="1234.5", row="Zephyrine margin", column="2026", box=PLACE),),
        unlinked=0,
    )


def make_reading(text: str) -> PageReading:
    """The store without a place for images ignores the page image."""
    return PageReading(make_text(text), page_image([]))


def make_survey(*pages: int) -> ImageSurvey:
    return ImageSurvey(
        page_count=250, pages=tuple(UnreadPage(page_number=n, regions=(PLACE,)) for n in pages)
    )


def stored_source(engine: Engine, label: str) -> ResearchSource:
    source = make_research_source(label=label)
    persist_research_source(engine, source)
    return source


def make_store(engine: Engine) -> PostgresImageTextStore:
    return PostgresImageTextStore(create_session_factory(engine))


def request(store: PostgresImageTextStore, context: WorkspaceContext) -> UUID:
    assert store.request_missing(context, captured_since=None, now=NOW) == 1
    (run_id,) = store.take_due(context, limit=5, now=NOW)
    return run_id


def claim(store: PostgresImageTextStore, context: WorkspaceContext, run_id: UUID) -> ImageTextStep:
    step = store.claim(context, run_id, lease_id=uuid4(), now=NOW)
    assert step is not None
    return step


def read(engine: Engine, source: ResearchSource, pages: Mapping[int, str]) -> UUID:
    """Store the finished reading of one document."""
    store, context = make_store(engine), source.context
    run_id = request(store, context)
    more = store.save_survey(
        context, claim(store, context, run_id), make_survey(*sorted(pages)), now=NOW
    )
    while more:
        step = claim(store, context, run_id)
        assert step.page is not None
        more = store.save_page(context, step, make_reading(pages[step.page.page_number]), now=NOW)
    return run_id


def find(
    engine: Engine,
    context: WorkspaceContext,
    query: str = "zephyrine margin",
    filters: RetrievalFilters | None = None,
) -> tuple[ImageTextHit, ...]:
    service = SearchImageTextService(PostgresImageTextSearch(create_session_factory(engine)))
    return service.search(context, query=query, filters=filters or RetrievalFilters())


def page_states(engine: Engine, run_id: UUID) -> dict[int, str]:
    with create_session_factory(engine)() as session:
        rows = session.scalars(select(ImageTextPageRow).where(ImageTextPageRow.run_id == run_id))
        return {row.page_number: str(row.state) for row in rows}


def run_state(engine: Engine, run_id: UUID) -> ImageTextRunState:
    with create_session_factory(engine)() as session:
        row = session.get_one(ImageTextRunRow, run_id)
        # The loaded row must satisfy the rules of the domain.
        return row.to_domain().state


def test_only_searchable_current_pdfs_are_requested_once(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    source = stored_source(engine, "Image text request")
    context = source.context
    assert store.count_missing(context) == 1
    later = FIXTURE_TIME + timedelta(seconds=1)
    assert store.request_missing(context, captured_since=later, now=NOW) == 0
    assert store.request_missing(context, captured_since=FIXTURE_TIME, now=NOW) == 1
    assert store.request_missing(context, captured_since=None, now=NOW) == 0
    assert store.count_missing(context) == 0

    # A message that was just sent gets time to arrive.
    assert len(store.take_due(context, limit=5, now=NOW)) == 1
    assert store.take_due(context, limit=5, now=NOW) == ()
    assert len(store.take_due(context, limit=5, now=NOW + timedelta(minutes=5))) == 1

    hidden, plain = (make_research_source(label=f"Image text unsuitable {n}") for n in (1, 2))
    text_original = plain.original.model_copy(update={"media_type": OriginalMediaType.PLAIN_TEXT})
    for unsuitable in (
        replace(hidden, chunk_set=hidden.chunk_set.model_copy(update={"is_active": False})),
        replace(plain, original=text_original),
    ):
        persist_research_source(engine, unsuitable)
        assert store.count_missing(unsuitable.context) == 0


def test_run_reads_page_by_page_and_keeps_every_outcome(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    source = stored_source(engine, "Image text steps")
    context = source.context
    run_id = request(store, context)

    survey_step = claim(store, context, run_id)
    assert survey_step.page is None
    assert store.claim(context, run_id, lease_id=uuid4(), now=NOW) is None
    pages = make_survey(*range(1, MAX_IMAGE_PAGES + 3))
    assert store.save_survey(context, survey_step, pages, now=NOW)
    # The lease has ended, so the same result cannot be stored twice.
    assert not store.save_survey(context, survey_step, pages, now=NOW)

    step = claim(store, context, run_id)
    assert step.page == UnreadPage(page_number=1, regions=(PLACE,))
    assert store.save_page(context, step, make_reading(TABLE), now=NOW)
    assert store.save_page(context, claim(store, context, run_id), None, now=NOW)
    for attempt in (1, 2, 3):
        step = claim(store, context, run_id)
        assert step.page is not None and step.page.page_number == 3
        assert store.save_no_answer(context, step, now=NOW) is (attempt == 3)

    states = page_states(engine, run_id)
    assert [states[n] for n in (1, 2, 3, 4)] == ["READ", "FAILED", "FAILED", "PENDING"]
    assert [n for n, state in states.items() if state == "SKIPPED"] == [61, 62]
    assert run_state(engine, run_id) is ImageTextRunState.READING
    with create_session_factory(engine)() as session:
        page = session.get_one(ImageTextPageRow, (context.workspace_id, run_id, 1))
        assert page.text == TABLE
        assert ImagePageText.model_validate(page.reading) == make_text(TABLE)


def test_a_worker_that_lost_its_lease_cannot_store_a_result(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    source = stored_source(engine, "Image text lease")
    context = source.context
    run_id = request(store, context)
    lost = claim(store, context, run_id)
    assert store.take_due(context, limit=5, now=NOW + LEASE) == (run_id,)
    current = store.claim(context, run_id, lease_id=uuid4(), now=NOW + LEASE)
    assert current is not None
    assert not store.save_survey(context, lost, None, now=NOW + LEASE)
    assert store.save_survey(context, current, make_survey(4), now=NOW + LEASE)
    assert page_states(engine, run_id) == {4: "PENDING"}


def test_failed_runs_and_pages_are_read_again_only_on_request(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    unreadable, partly = (
        stored_source(engine, label) for label in ("Image text failed", "Image text partly")
    )
    first = request(store, unreadable.context)
    step = claim(store, unreadable.context, first)
    assert not store.save_survey(unreadable.context, step, None, now=NOW)
    second = request(store, partly.context)
    step = claim(store, partly.context, second)
    assert store.save_survey(partly.context, step, make_survey(1, 2), now=NOW)
    for reading in (make_reading(TABLE), None):
        store.save_page(partly.context, claim(store, partly.context, second), reading, now=NOW)
    assert run_state(engine, first) is ImageTextRunState.FAILED
    assert run_state(engine, second) is ImageTextRunState.COMPLETED

    for source, state in (
        (unreadable, ImageTextRunState.PENDING),
        (partly, ImageTextRunState.READING),
    ):
        run_id = first if source is unreadable else second
        assert store.request_missing(source.context, captured_since=None, now=NOW) == 0
        assert store.retry_failed(source.context, now=NOW) == 1
        assert run_state(engine, run_id) is state
        assert store.take_due(source.context, limit=5, now=NOW) == (run_id,)
    # The page that was read stays as it is.
    assert page_states(engine, second) == {1: "READ", 2: "PENDING"}
    assert store.retry_failed(partly.context, now=NOW) == 0


def test_search_finds_the_page_but_answers_never_see_its_text(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = stored_source(engine, "Image text search")
    foreign = stored_source(engine, "Image text foreign")
    read(engine, source, {3: "Agenda 2026", 7: TABLE})
    read(engine, foreign, {1: TABLE})

    (hit,) = find(engine, source.context)
    assert hit == ImageTextHit(
        document_id=source.document.id,
        document_version_id=source.version.id,
        title=source.version.title,
        published_at=source.version.published_at,
        page_number=7,
        excerpt="Zephyrine margin 1,234.5 [?]",
    )
    # Word forms match like in the normal search, and a heading stays above its row.
    (hit,) = find(engine, source.context, "margins for the months ended March")
    assert hit.excerpt == "Three Months Ended March 2026\nZephyrine margin 1,234.5 [?]"
    assert find(engine, source.context, "dividend") == ()
    assert find(engine, source.context, "the of and") == ()
    # The passages that an answer may use come from another table.
    assert search(engine, source.context, make_query(source, "zephyrine")) == ()


def test_search_respects_the_filters(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    source = stored_source(engine, "Image text filters")
    read(engine, source, {7: TABLE})
    day, before = FIXTURE_TIME.date(), FIXTURE_TIME - timedelta(seconds=1)
    for filters, count in (
        (RetrievalFilters(document_ids=(source.document.id,)), 1),
        (RetrievalFilters(document_ids=(uuid4(),)), 0),
        (RetrievalFilters(published_from=day, published_to=day), 1),
        (RetrievalFilters(published_from=day + timedelta(days=1)), 0),
        (RetrievalFilters(available_at_cutoff=FIXTURE_TIME), 1),
        (RetrievalFilters(available_at_cutoff=before), 0),
        (RetrievalFilters(available_at_cutoff=NOW, captured_at_cutoff=before), 0),
        (RetrievalFilters(company_ids=(uuid4(),)), 0),
        (RetrievalFilters(source_authors=("Nobody",)), 0),
    ):
        assert len(find(engine, source.context, filters=filters)) == count, filters


def test_replaced_version_and_older_reader_are_not_found(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    replaced, outdated = (
        stored_source(engine, label) for label in ("Image text replaced", "Image text outdated")
    )
    old_run, _ = (read(engine, source, {7: TABLE}) for source in (replaced, outdated))
    newer = replaced.version.model_copy(
        update={
            "id": uuid4(),
            "version_number": 2,
            "content_sha256": "d" * 64,
            "captured_at": FIXTURE_TIME + timedelta(seconds=1),
        }
    )
    with transactional_session(create_session_factory(engine)) as session:
        session.add(DocumentVersionRow.from_domain(newer))
        session.flush()
        session.get_one(DocumentRow, replaced.document.id).current_version_id = newer.id
        session.execute(
            update(ImageTextRunRow)
            .where(ImageTextRunRow.workspace_id == outdated.context.workspace_id)
            .values(reader="older-reader-v1")
        )
    assert find(engine, replaced.context) == ()
    assert store.claim(replaced.context, old_run, lease_id=uuid4(), now=NOW) is None
    assert find(engine, outdated.context) == ()
    assert store.count_missing(outdated.context) == 1


def test_deletion_hides_the_text_at_once_and_removes_it(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    store = make_store(engine)
    source = stored_source(engine, "Image text deletion")
    context = source.context
    run_id = request(store, context)
    assert store.save_survey(context, claim(store, context, run_id), make_survey(1, 2), now=NOW)
    assert store.save_page(context, claim(store, context, run_id), make_reading(TABLE), now=NOW)
    assert len(find(engine, context)) == 1
    open_step = claim(store, context, run_id)

    factory = create_document_deletion_unit_of_work_factory(create_session_factory(engine))
    # A page that is being read does not hold up the deletion.
    RequestDocumentDeletionService(factory, clock=lambda: NOW).request(
        context, DeleteDocumentsCommand(document_ids=(source.document.id,))
    )
    assert find(engine, context) == ()
    assert not store.save_page(context, open_step, make_reading(TABLE), now=NOW)
    assert store.claim(context, run_id, lease_id=uuid4(), now=NOW + LEASE) is None
    assert store.take_due(context, limit=5, now=NOW + LEASE) == ()
    assert store.count_missing(context) == 0

    storage = LocalObjectStorage(tmp_path)
    storage.store_immutable(context, source.original.storage_key, BytesIO(b"synthetic original"))
    PurgeDocumentService(factory, storage, clock=lambda: NOW).purge(context, source.document.id)
    with create_session_factory(engine)() as session:
        for row in (ImageTextRunRow, ImageTextPageRow):
            count = select(func.count()).where(row.workspace_id == context.workspace_id)
            assert session.scalar(count) == 0
    assert not store.save_page(context, open_step, make_reading(TABLE), now=NOW)


def test_database_rejects_a_read_page_without_text(integration_database_engine: Engine) -> None:
    engine = integration_database_engine
    source = stored_source(engine, "Image text constraint")
    run_id = read(engine, source, {7: TABLE})
    for values in ({"text": None}, {"state": "FAILED"}, {"reading": None}):
        with (
            pytest.raises(IntegrityError),
            transactional_session(create_session_factory(engine)) as session,
        ):
            session.execute(
                update(ImageTextPageRow).where(ImageTextPageRow.run_id == run_id).values(**values)
            )
