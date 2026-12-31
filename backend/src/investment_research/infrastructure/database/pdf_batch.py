"""One atomic PDF admission, independent processing and scoped progress."""

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.application import ProviderBudgetPolicy
from investment_research.modules.processing.application import (
    ProcessingProfile,
    ProcessingRunConflictError,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.pdf_batch import (
    ConfirmPdfBatch,
    PdfBatchPreview,
    PdfBatchResult,
    PdfBatchResultItem,
    PdfSelection,
    summarize_batch,
)
from investment_research.modules.processing.persistence import PdfBatchMemberRow, ProcessingRunRow

from .pdf_preview import PreviousSpaces, pdf_balance, preview_pdf
from .pdf_upgrade import enqueue_pdf
from .sec_sources import lock_source_workspace


def preview_batch(
    db: Session,
    context: WorkspaceContext,
    selection: PdfSelection,
    budget: ProviderBudgetPolicy,
    *,
    enabled: bool,
    previous_spaces: PreviousSpaces,
    reread: ProcessingProfile | None = None,
) -> PdfBatchPreview:
    remaining = pdf_balance(db, context, budget)
    return summarize_batch(
        tuple(
            preview_pdf(
                db,
                context,
                item.document_version_id,
                item.expected_run,
                budget,
                enabled=enabled,
                previous_spaces=previous_spaces,
                balance=remaining,
                reread=reread,
            )
            for item in selection.items
        )
    )


def batch_status(db: Session, context: WorkspaceContext, request_id: UUID) -> PdfBatchResult:
    m, r, d = PdfBatchMemberRow, ProcessingRunRow, DocumentRow
    visible = db.execute(
        select(m.document_version_id, r.id, r.state)
        .select_from(m)
        .join(
            r,
            (r.id == m.processing_run_id)
            & (r.workspace_id == m.workspace_id)
            & (r.document_version_id == m.document_version_id),
        )
        .join(
            d, (d.current_version_id == m.document_version_id) & (d.workspace_id == m.workspace_id)
        )
        .where(
            m.workspace_id == context.workspace_id,
            m.request_id == request_id,
            d.lifecycle_state == DocumentLifecycleState.ACTIVE,
        )
        .order_by(m.position)
    )
    items = tuple(
        PdfBatchResultItem(document_version_id=v, processing_run_id=k, state=state)
        for v, k, state in visible
    )
    if not items:
        raise ProcessingRunUnavailableError
    return PdfBatchResult(request_id=request_id, items=items)


def queue_batch(
    db: Session,
    context: WorkspaceContext,
    command: ConfirmPdfBatch,
    budget: ProviderBudgetPolicy,
    previous_spaces: PreviousSpaces,
    reread: ProcessingProfile | None = None,
) -> PdfBatchResult:
    scope = context.workspace_id
    lock_source_workspace(db, scope)
    d, m, r = DocumentRow, PdfBatchMemberRow, ProcessingRunRow
    targets = {item.document_version_id: item.expected_run for item in command.items}
    locked = db.scalars(
        select(d.current_version_id)
        .where(
            d.workspace_id == scope,
            d.current_version_id.in_(targets.keys()),
            d.lifecycle_state == DocumentLifecycleState.ACTIVE,
        )
        .order_by(d.id)
        .with_for_update()
    ).all()
    if set(locked) != set(targets):
        raise ProcessingRunUnavailableError
    prior = db.scalars(
        select(m).where(m.workspace_id == scope, m.request_id == command.request_id)
    ).all()
    digest = command.digest()
    if prior:
        if len(prior) != len(targets) or any(row.selection_digest != digest for row in prior):
            raise ProcessingRunConflictError
        return batch_status(db, context, command.request_id)

    runs = {
        run.document_version_id: run
        for run in db.scalars(
            select(r)
            .where(r.workspace_id == scope, r.id.in_(targets.values()))
            .order_by(r.id)
            .with_for_update()
        )
    }
    if {version: run.id for version, run in runs.items()} != targets:
        raise ProcessingRunUnavailableError
    try:
        quote = preview_batch(
            db,
            context,
            command,
            budget,
            enabled=True,
            previous_spaces=previous_spaces,
            reread=reread,
        )
    except ProcessingRunUnavailableError:
        raise ProcessingRunConflictError from None
    if (
        not quote.can_submit
        or command.quote_digest != quote.quote_digest
        or command.with_retries_micro_usd != quote.with_retries_micro_usd
    ):
        raise ProcessingRunConflictError
    for pos, item in enumerate(quote.items):
        version = item.document_version_id
        key = uuid5(scope, f"pdf-batch:{command.request_id}:{version}")
        enqueue_pdf(db, context, runs[version], item, key, reread)
        db.add(
            m(
                workspace_id=scope,
                request_id=command.request_id,
                position=pos,
                document_version_id=version,
                processing_run_id=key,
                selection_digest=digest,
            )
        )
    db.flush()
    return batch_status(db, context, command.request_id)
