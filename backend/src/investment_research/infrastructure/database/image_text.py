"""Short, scope-checked PostgreSQL transactions for text read from PDF images."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import (
    DocumentLifecycleState,
    OriginalMediaType,
)
from investment_research.modules.documents.persistence import (
    DocumentRow,
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.documents.ports import ObjectStorage
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.image_reading import PageReading
from investment_research.modules.processing.image_text import IMAGE_TEXT_PROFILE
from investment_research.modules.processing.image_text_persistence import (
    ImageTextPageRow,
    ImageTextRunRow,
)
from investment_research.modules.processing.image_text_runs import (
    MAX_IMAGE_PAGES,
    MESSAGE_WAIT,
    OPEN_STATES,
    ImageTextPageState,
    ImageTextRun,
    ImageTextRunState,
    ImageTextStep,
)
from investment_research.modules.processing.page_images import (
    PAGE_IMAGE_PROFILE,
    ImageSurvey,
    UnreadPage,
)
from investment_research.modules.processing.persistence import ChunkSetRow, ProcessingRunRow

from .image_evidence import publish_image_evidence

REQUEST_LIMIT = 100


def current_reading() -> ColumnElement[bool]:
    """Ignore runs of an older reader, renderer or set of rules."""
    return and_(
        ImageTextRunRow.reader == IMAGE_TEXT_PROFILE, ImageTextRunRow.renderer == PAGE_IMAGE_PROFILE
    )


def current_document() -> ColumnElement[bool]:
    """Join a run to its document only while the version is current and not deleted."""
    return and_(
        DocumentRow.workspace_id == ImageTextRunRow.workspace_id,
        DocumentRow.current_version_id == ImageTextRunRow.document_version_id,
        DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
    )


@dataclass(frozen=True, slots=True)
class PostgresImageTextStore:
    """Lock the document before the run, in the same order as a deletion."""

    sessions: SessionFactory
    # Keeps the images of citable values. Without it, the text can only be searched.
    page_images: ObjectStorage | None = None

    def count_missing(self, context: WorkspaceContext) -> int:
        """Count the searchable PDFs without a run of the current reader."""
        with self.sessions.begin() as db:
            missing = _missing(context, None).subquery()
            return db.scalar(select(func.count()).select_from(missing)) or 0

    def request_missing(
        self, context: WorkspaceContext, *, captured_since: datetime | None, now: datetime
    ) -> int:
        with self.sessions.begin() as db:
            versions = db.scalars(
                _missing(context, captured_since)
                .order_by(DocumentVersionRow.captured_at, DocumentVersionRow.id)
                .limit(REQUEST_LIMIT)
                .with_for_update(read=True, of=DocumentRow, skip_locked=True)
            ).all()
            if not versions:
                return 0
            added = db.scalars(
                insert(ImageTextRunRow)
                .values(
                    [
                        ImageTextRun.request(
                            workspace_id=context.workspace_id, document_version_id=version, now=now
                        ).model_dump()
                        for version in versions
                    ]
                )
                .on_conflict_do_nothing()
                .returning(ImageTextRunRow.id)
            )
            return len(added.all())

    def retry_failed(self, context: WorkspaceContext, *, now: datetime) -> int:
        """Reopen finished runs with unread pages, and runs that stopped because of an outage."""
        run, page = ImageTextRunRow, ImageTextPageRow
        has_pages, has_failed_pages = (
            select(page.run_id)
            .where(page.workspace_id == run.workspace_id, page.run_id == run.id, condition)
            .correlate(run)
            .exists()
            for condition in (page.page_number > 0, page.state == ImageTextPageState.FAILED)
        )
        with self.sessions.begin() as db:
            rows = db.scalars(
                select(run)
                .join(DocumentRow, current_document())
                .where(
                    run.workspace_id == context.workspace_id,
                    current_reading(),
                    run.state.not_in(OPEN_STATES),
                    or_(run.state == ImageTextRunState.FAILED, has_failed_pages),
                )
                .order_by(run.id)
                .with_for_update(of=run, skip_locked=True)
            ).all()
            surveyed = set(db.scalars(select(run.id).where(run.id.in_(_ids(rows)), has_pages)))
            db.execute(
                update(page)
                .where(
                    page.workspace_id == context.workspace_id,
                    page.run_id.in_(_ids(rows)),
                    page.state == ImageTextPageState.FAILED,
                )
                .values(state=ImageTextPageState.PENDING)
            )
            for row in rows:
                row.apply(row.to_domain().reopen(now, surveyed=row.id in surveyed))
            return len(rows)

    def take_due(self, context: WorkspaceContext, *, limit: int, now: datetime) -> tuple[UUID, ...]:
        run = ImageTextRunRow
        with self.sessions.begin() as db:
            rows = db.scalars(
                select(run)
                .join(DocumentRow, current_document())
                .where(
                    run.workspace_id == context.workspace_id,
                    current_reading(),
                    run.state.in_(OPEN_STATES),
                    run.due_at <= now,
                )
                .order_by(run.due_at, run.id)
                .limit(limit)
                .with_for_update(of=run, skip_locked=True)
            ).all()
            for row in rows:
                # A worker whose lease has ended can no longer store its result.
                row.lease_id = None
                row.due_at = now + MESSAGE_WAIT
            return tuple(row.id for row in rows)

    def claim(
        self, context: WorkspaceContext, run_id: UUID, *, lease_id: UUID, now: datetime
    ) -> ImageTextStep | None:
        with self.sessions.begin() as db:
            row = _lock_run(db, context, run_id)
            run = row.to_domain().claim(lease_id, now) if row is not None else None
            if row is None or run is None:
                return None
            row.apply(run)
            if run.lease_id is None:
                return None
            if run.state is ImageTextRunState.PENDING:
                return ImageTextStep(run, None)
            page = db.scalars(_pending(run).order_by(ImageTextPageRow.page_number).limit(1)).one()
            return ImageTextStep(
                run,
                UnreadPage.model_validate(
                    {"page_number": page.page_number, "regions": page.regions}
                ),
            )

    def save_survey(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        survey: ImageSurvey | None,
        *,
        now: datetime,
    ) -> bool:
        with self.sessions.begin() as db:
            row = _leased(db, context, step)
            if row is None:
                return False
            if survey is None:
                row.apply(step.run.fail(now))
                return False
            db.add_all(
                ImageTextPageRow(
                    workspace_id=context.workspace_id,
                    run_id=row.id,
                    page_number=page.page_number,
                    state=(
                        ImageTextPageState.PENDING
                        if position < MAX_IMAGE_PAGES
                        else ImageTextPageState.SKIPPED
                    ),
                    regions=[region.model_dump() for region in page.regions],
                )
                for position, page in enumerate(survey.pages)
            )
            return _apply(row, step.run.after_result(now, pages_left=bool(survey.pages)))

    def save_page(
        self,
        context: WorkspaceContext,
        step: ImageTextStep,
        reading: PageReading | None,
        *,
        now: datetime,
    ) -> bool:
        with self.sessions.begin() as db:
            row = _leased(db, context, step)
            if row is None:
                return False
            page = _page(db, step)
            if reading is None:
                page.state = ImageTextPageState.FAILED
            else:
                page.state = ImageTextPageState.READ
                page.text = reading.text.text
                page.reading = reading.text.model_dump(mode="json")
                if self.page_images is not None:
                    publish_image_evidence(
                        db, self.page_images, context, step.run, reading, now=now
                    )
            return _apply(row, step.run.after_result(now, pages_left=_pages_left(db, step.run)))

    def save_no_answer(
        self, context: WorkspaceContext, step: ImageTextStep, *, now: datetime
    ) -> bool:
        with self.sessions.begin() as db:
            row = _leased(db, context, step)
            if row is None:
                return False
            if step.page is not None and step.run.gives_up_step:
                _page(db, step).state = ImageTextPageState.FAILED
            run = step.run.after_no_answer(now, pages_left=_pages_left(db, step.run))
            # A delayed step gets its message when it is due.
            return _apply(row, run) and step.run.gives_up_step


def _missing(context: WorkspaceContext, captured_since: datetime | None) -> Select[tuple[UUID]]:
    """Select current PDFs that the import has made searchable and that have no run yet."""
    version, run = DocumentVersionRow, ImageTextRunRow
    searchable = (
        select(ChunkSetRow.id)
        .join(
            ProcessingRunRow,
            and_(
                ProcessingRunRow.workspace_id == ChunkSetRow.workspace_id,
                ProcessingRunRow.id == ChunkSetRow.processing_run_id,
            ),
        )
        .where(
            ChunkSetRow.workspace_id == version.workspace_id,
            ChunkSetRow.document_version_id == version.id,
            ChunkSetRow.is_active.is_(True),
            ProcessingRunRow.state.in_((ProcessingState.LEXICAL_READY, ProcessingState.SEARCHABLE)),
        )
        .correlate(version)
        .exists()
    )
    requested = (
        select(run.id)
        .where(
            run.workspace_id == version.workspace_id,
            run.document_version_id == version.id,
            current_reading(),
        )
        .correlate(version)
        .exists()
    )
    statement = (
        select(version.id)
        .join(
            DocumentRow,
            and_(
                DocumentRow.workspace_id == version.workspace_id,
                DocumentRow.current_version_id == version.id,
            ),
        )
        .join(
            OriginalArtifactRow,
            and_(
                OriginalArtifactRow.workspace_id == version.workspace_id,
                OriginalArtifactRow.document_version_id == version.id,
            ),
        )
        .where(
            version.workspace_id == context.workspace_id,
            DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
            OriginalArtifactRow.media_type == OriginalMediaType.PDF,
            searchable,
            ~requested,
        )
    )
    if captured_since is not None:
        statement = statement.where(version.captured_at >= captured_since)
    return statement


def _lock_run(db: Session, context: WorkspaceContext, run_id: UUID) -> ImageTextRunRow | None:
    """Return the run only while its document may be read. A deletion waits for this lock."""
    run = ImageTextRunRow
    in_scope = (run.workspace_id == context.workspace_id, run.id == run_id, current_reading())
    document = db.scalar(
        select(DocumentRow.id)
        .join(run, current_document())
        .where(*in_scope)
        .with_for_update(read=True, of=DocumentRow)
    )
    if document is None:
        return None
    return db.scalar(select(run).where(*in_scope).with_for_update())


def _leased(db: Session, context: WorkspaceContext, step: ImageTextStep) -> ImageTextRunRow | None:
    row = _lock_run(db, context, step.run.id)
    return row if row is not None and row.lease_id == step.run.lease_id else None


def _pending(run: ImageTextRun) -> Select[tuple[ImageTextPageRow]]:
    return select(ImageTextPageRow).where(
        ImageTextPageRow.workspace_id == run.workspace_id,
        ImageTextPageRow.run_id == run.id,
        ImageTextPageRow.state == ImageTextPageState.PENDING,
    )


def _page(db: Session, step: ImageTextStep) -> ImageTextPageRow:
    if step.page is None:
        raise ValueError("the step has no page")
    return db.scalars(
        _pending(step.run).where(ImageTextPageRow.page_number == step.page.page_number)
    ).one()


def _pages_left(db: Session, run: ImageTextRun) -> bool:
    """Look again after the page of this step got its result."""
    db.flush()
    return db.scalar(select(_pending(run).exists())) or False


def _apply(row: ImageTextRunRow, run: ImageTextRun) -> bool:
    row.apply(run)
    return run.state in OPEN_STATES


def _ids(rows: Sequence[ImageTextRunRow]) -> list[UUID]:
    return [row.id for row in rows]
