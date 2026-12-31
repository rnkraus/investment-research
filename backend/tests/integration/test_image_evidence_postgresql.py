"""Store, protect and delete citable values read from images. All readings are synthetic."""

from collections.abc import Sequence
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
from investment_research.infrastructure.database.image_evidence import publish_image_evidence
from investment_research.infrastructure.database.image_text import PostgresImageTextStore
from investment_research.infrastructure.database.session import (
    create_session_factory,
    transactional_session,
)
from investment_research.infrastructure.object_storage.local import LocalObjectStorage
from investment_research.modules.documents.deletion import (
    PurgeDocumentService,
    RequestDocumentDeletionService,
)
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.documents.ports import ObjectNotFoundError, ObjectStorageError
from investment_research.modules.processing.contracts import ProcessingStatusQuery
from investment_research.modules.processing.image_evidence import (
    IMAGE_EVIDENCE_CHUNKER,
    image_evidence_run_id,
    image_storage_key,
)
from investment_research.modules.processing.image_evidence_persistence import ImageEvidenceRow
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
    ImageTextPageState,
    ImageTextRun,
)
from investment_research.modules.processing.page_view import PageRegion
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
    SqlAlchemyProcessingRepository,
    StructureBlockRow,
)
from tests.integration.factories import ResearchSource
from tests.integration.test_image_text_postgresql import (
    NOW,
    PLACE,
    claim,
    make_survey,
    page_states,
    request,
    stored_source,
)
from tests.unit.test_image_reading import page_image

MARGIN = PageRegion(left=0.5, top=0.2, right=0.6, bottom=0.25)
LINES = ("Zephyrine business", "(in millions)", "Zephyrine margin 1,234.5")


def make_value(row: str, column: str, value: str) -> ImageTableValue:
    return ImageTableValue(value=value, row=row, column=column, box=MARGIN)


VALUE = make_value("Zephyrine margin", "March 2026", "1,234.5")


def make_reading(
    page: int, values: Sequence[ImageTableValue] = (VALUE,), lines: Sequence[str] = LINES
) -> PageReading:
    text = ImagePageText(
        rows=tuple((ImageTextLine(text=line, box=PLACE, gaps=0),) for line in lines),
        values=tuple(values),
        unlinked=0,
    )
    return PageReading(text, page_image([]).model_copy(update={"page_number": page}))


def publish(
    engine: Engine,
    source: ResearchSource,
    storage: LocalObjectStorage,
    *readings: PageReading,
) -> UUID:
    """Read one document until its last page and return the run of the reading."""
    store = PostgresImageTextStore(create_session_factory(engine), storage)
    context = source.context
    run_id = request(store, context)
    survey = make_survey(*(reading.image.page_number for reading in readings))
    store.save_survey(context, claim(store, context, run_id), survey, now=NOW)
    for reading in readings:
        store.save_page(context, claim(store, context, run_id), reading, now=NOW)
    return run_id


def blocks_of(engine: Engine, source: ResearchSource) -> list[StructureBlockRow]:
    with create_session_factory(engine)() as session:
        return list(
            session.scalars(
                select(StructureBlockRow)
                .where(
                    StructureBlockRow.workspace_id == source.context.workspace_id,
                    StructureBlockRow.source_locator_kind == SourceLocatorKind.PDF_IMAGE_REGION,
                )
                .order_by(StructureBlockRow.ordinal)
            )
        )


def test_values_are_stored_as_a_separate_run_with_their_image(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = stored_source(engine, "Image evidence")
    workspace = source.context.workspace_id
    empty = make_reading(5, ())
    run_id = publish(engine, source, storage, make_reading(3), empty, make_reading(7))

    third, seventh = blocks_of(engine, source)
    assert third.text == "Zephyrine margin | March 2026: 1,234.5"
    assert [block.page_number for block in (third, seventh)] == [3, 7]
    with create_session_factory(engine)() as session:
        run = session.get_one(ProcessingRunRow, image_evidence_run_id(run_id))
        # The loaded run must satisfy the rules of the domain.
        assert run.to_domain().chunker_version == IMAGE_EVIDENCE_CHUNKER
        assert {block.processing_run_id for block in (third, seventh)} == {run.id}
        # The status of the document stays the one of its import.
        (latest,) = SqlAlchemyProcessingRepository(session).list_latest_runs_for_versions(
            source.context, ProcessingStatusQuery(document_version_ids=(source.version.id,))
        )
        assert latest.id == source.processing_run.id
        sets = session.scalars(
            select(ChunkSetRow).where(
                ChunkSetRow.workspace_id == workspace, ChunkSetRow.is_active.is_(True)
            )
        ).all()
        assert len(sets) == 2
        evidence = session.get_one(ImageEvidenceRow, (workspace, third.id))
        assert (evidence.page_number, evidence.unit_header) == (3, "(in millions)")
        assert evidence.marks == [{"start": 31, "end": 38, "box": MARGIN.model_dump(mode="json")}]
        words = session.scalar(
            select(ChunkRow.search_context).where(ChunkRow.structure_block_id == third.id)
        )
        assert words == "Zephyrine business (in millions) Zephyrine margin 1,234.5"
    with storage.open(source.context, image_storage_key(workspace, run_id, 3)) as image:
        assert image.read() == make_reading(3).image.image_png
    # A page without a citable value needs no image.
    with (
        pytest.raises(ObjectNotFoundError),
        storage.open(source.context, image_storage_key(workspace, run_id, 5)),
    ):
        pass


def test_value_of_the_text_layer_goes_first(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    source = stored_source(engine, "Image evidence native")
    with transactional_session(create_session_factory(engine)) as session:
        native = "Zephyrine margin 1,234.5"
        session.execute(
            update(StructureBlockRow)
            .where(StructureBlockRow.id == source.blocks[0].id)
            .values(text=native, start_character=0, end_character=len(native))
        )
    publish(engine, source, LocalObjectStorage(tmp_path), make_reading(3))
    assert blocks_of(engine, source) == []


def test_failed_storage_changes_nothing_and_a_left_image_is_replaced(
    integration_database_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = stored_source(engine, "Image evidence storage")
    context = source.context
    store = PostgresImageTextStore(create_session_factory(engine), storage)
    run_id = request(store, context)
    store.save_survey(context, claim(store, context, run_id), make_survey(3), now=NOW)
    step = claim(store, context, run_id)
    with monkeypatch.context() as broken:

        def full(*_: object) -> None:
            raise OSError("disk full")

        broken.setattr(storage, "store_immutable", full)
        with pytest.raises(ObjectStorageError):
            store.save_page(context, step, make_reading(3), now=NOW)
    assert page_states(engine, run_id) == {3: "PENDING"}
    assert blocks_of(engine, source) == []

    # An earlier try stored an image, but its transaction was lost.
    key = image_storage_key(context.workspace_id, run_id, 3)
    storage.store_immutable(context, key, BytesIO(b"left over"))
    assert not store.save_page(context, step, make_reading(3), now=NOW)
    assert page_states(engine, run_id) == {3: "READ"}
    with storage.open(context, key) as image:
        assert image.read() == make_reading(3).image.image_png


def test_newer_reader_replaces_the_active_set_and_keeps_cited_blocks(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = stored_source(engine, "Image evidence replaced")
    context = source.context
    older = ImageTextRun.request(
        workspace_id=context.workspace_id, document_version_id=source.version.id, now=NOW
    ).model_copy(update={"id": uuid4(), "reader": "older-reader-v1"})
    with transactional_session(create_session_factory(engine)) as session:
        session.add(ImageTextRunRow(**older.model_dump()))
        session.flush()
        session.add(
            ImageTextPageRow(
                workspace_id=context.workspace_id,
                run_id=older.id,
                page_number=3,
                state=ImageTextPageState.PENDING,
                regions=[],
            )
        )
        session.flush()
        publish_image_evidence(session, storage, context, older, make_reading(3), now=NOW)
    current = publish(engine, source, storage, make_reading(3))
    assert len(blocks_of(engine, source)) == 2
    with create_session_factory(engine)() as session:
        sets = session.scalars(
            select(ChunkSetRow.processing_run_id).where(
                ChunkSetRow.workspace_id == context.workspace_id,
                ChunkSetRow.chunker_version == IMAGE_EVIDENCE_CHUNKER,
                ChunkSetRow.is_active.is_(True),
            )
        )
        assert sets.all() == [image_evidence_run_id(current)]


def test_permanent_deletion_removes_blocks_and_images(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    storage = LocalObjectStorage(tmp_path)
    source = stored_source(engine, "Image evidence deletion")
    context = source.context
    storage.store_immutable(context, source.original.storage_key, BytesIO(b"synthetic original"))
    run_id = publish(engine, source, storage, make_reading(3), make_reading(7, ()))
    # The worker stored this image and failed before its commit.
    lost = image_storage_key(context.workspace_id, run_id, 7)
    storage.store_immutable(context, lost, BytesIO(b"left over"))

    factory = create_document_deletion_unit_of_work_factory(create_session_factory(engine))
    RequestDocumentDeletionService(factory, clock=lambda: NOW).request(
        context, DeleteDocumentsCommand(document_ids=(source.document.id,))
    )
    later = NOW + timedelta(minutes=1)
    PurgeDocumentService(factory, storage, clock=lambda: later).purge(context, source.document.id)
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []
    with create_session_factory(engine)() as session:
        for row in (ImageEvidenceRow, ImageTextPageRow, StructureBlockRow, ProcessingRunRow):
            count = select(func.count()).where(row.workspace_id == context.workspace_id)
            assert session.scalar(count) == 0


def test_database_keeps_readings_apart_from_the_text_layer(
    integration_database_engine: Engine, tmp_path: Path
) -> None:
    engine = integration_database_engine
    source = stored_source(engine, "Image evidence constraint")
    publish(engine, source, LocalObjectStorage(tmp_path), make_reading(3))
    (block,) = blocks_of(engine, source)
    for row, key, values in (
        (StructureBlockRow, StructureBlockRow.id, {"page_number": None}),
        (ImageEvidenceRow, ImageEvidenceRow.structure_block_id, {"marks": []}),
        (ImageEvidenceRow, ImageEvidenceRow.structure_block_id, {"image_sha256": "x"}),
        (ImageEvidenceRow, ImageEvidenceRow.structure_block_id, {"image_width": 1_601}),
    ):
        with (
            pytest.raises(IntegrityError),
            transactional_session(create_session_factory(engine)) as session,
        ):
            session.execute(update(row).where(key == block.id).values(**values))
