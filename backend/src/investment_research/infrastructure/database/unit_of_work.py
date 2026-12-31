"""SQLAlchemy units of work for cross-module application transactions."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.conversation_deletion import (
    PostgresConversationDeletionRepository,
)
from investment_research.infrastructure.database.conversation_history import (
    PostgresConversationHistoryReader,
)
from investment_research.infrastructure.database.document_companies import (
    PostgresDocumentCompanyRepository,
)
from investment_research.infrastructure.database.outbox import SqlAlchemyOutboxRepository
from investment_research.infrastructure.database.session import (
    SessionFactory,
    transactional_session,
)
from investment_research.infrastructure.evidence.postgresql import (
    PostgresCanonicalEvidenceSourceReader,
    PostgresCanonicalEvidenceSpanReader,
)
from investment_research.infrastructure.search.postgresql import (
    PostgresDenseCandidateQualifier,
    PostgresLexicalSearch,
)
from investment_research.infrastructure.search.sec_lexical import MixedRetrievalProbe
from investment_research.modules.delivery.ports import OutboxRepository
from investment_research.modules.documents.persistence import SqlAlchemyDocumentRepository
from investment_research.modules.documents.ports import (
    CaptureCommitUncertainError,
    CaptureUnitOfWork,
    CaptureUnitOfWorkFactory,
    DocumentReadUnitOfWork,
    DocumentReadUnitOfWorkFactory,
    DocumentRepository,
)
from investment_research.modules.evidence.persistence import SqlAlchemyEvidenceRepository
from investment_research.modules.evidence.ports import (
    CanonicalEvidenceSourceReader,
    CanonicalEvidenceSpanReader,
    EvidenceReadUnitOfWork,
    EvidenceReadUnitOfWorkFactory,
    EvidenceRepository,
)
from investment_research.modules.operations.persistence import (
    SqlAlchemyProviderOperationRepository,
)
from investment_research.modules.operations.ports import (
    ProviderOperationRepository,
    ProviderOperationUnitOfWork,
    ProviderOperationUnitOfWorkFactory,
)
from investment_research.modules.processing.domain import ProcessingRun
from investment_research.modules.processing.persistence import SqlAlchemyProcessingRepository
from investment_research.modules.processing.ports import (
    ProcessingReadUnitOfWork,
    ProcessingReadUnitOfWorkFactory,
    ProcessingRepository,
    ProcessingStatusRepository,
    ProcessingUnitOfWork,
    ProcessingUnitOfWorkFactory,
)
from investment_research.modules.research.citable_generation import (
    CitableSourceReader,
    CitableSourceUnitOfWork,
    CitableSourceUnitOfWorkFactory,
)
from investment_research.modules.research.conversation_persistence import (
    SqlAlchemyConversationRepository,
)
from investment_research.modules.research.persistence import SqlAlchemyResearchRepository
from investment_research.modules.research.ports import (
    AnswerValidationUnitOfWork,
    AnswerValidationUnitOfWorkFactory,
    ConversationDeletion,
    ConversationHistoryReader,
    ConversationRepository,
    ConversationUnitOfWork,
    ConversationUnitOfWorkFactory,
    ResearchRepository,
    ResearchRetrievalUnitOfWork,
    ResearchRetrievalUnitOfWorkFactory,
)
from investment_research.modules.search.persistence import SqlAlchemyRetrievalRepository
from investment_research.modules.search.ports import (
    DenseCandidateQualifier,
    LexicalSearch,
    RetrievalRepository,
)


@dataclass(frozen=True, slots=True)
class SqlAlchemyCaptureRepositories:
    """Repository implementations bound to the same SQLAlchemy session."""

    companies: PostgresDocumentCompanyRepository

    documents: DocumentRepository
    processing: ProcessingRepository
    outbox: OutboxRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyDocumentReadRepositories:
    """Document repository bound to one short-lived read session."""

    documents: DocumentRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyEvidenceReadRepositories:
    """Canonical citation reader bound to one short-lived read session."""

    evidence_spans: CanonicalEvidenceSpanReader


@dataclass(frozen=True, slots=True)
class SqlAlchemyProcessingRepositories:
    """Processing repository bound to one short-lived transaction."""

    processing: ProcessingRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyProcessingReadRepositories:
    """Processing repository bound to one short-lived read session."""

    processing: ProcessingStatusRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyProviderOperationRepositories:
    """Provider-operation repository bound to one short transaction."""

    provider_operations: ProviderOperationRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyResearchRetrievalRepositories:
    """Research and retrieval collaborators bound to one SQLAlchemy session."""

    research: ResearchRepository
    lexical_search: LexicalSearch
    dense_qualifier: DenseCandidateQualifier
    retrieval: RetrievalRepository


@dataclass(frozen=True, slots=True)
class SqlAlchemyConversationRepositories:
    """Conversation collaborators bound to one short SQLAlchemy transaction."""

    conversations: ConversationRepository
    research: ResearchRepository
    deletion: ConversationDeletion
    history: ConversationHistoryReader


@dataclass(frozen=True, slots=True)
class SqlAlchemyAnswerValidationRepositories:
    """Answer and Evidence collaborators bound to one SQLAlchemy session."""

    research: ResearchRepository
    evidence: EvidenceRepository
    evidence_sources: CanonicalEvidenceSourceReader
    _session: Session

    def flush(self) -> None:
        """Flush staged dependency roots while preserving the open transaction."""

        self._session.flush()


@dataclass(frozen=True, slots=True)
class SqlAlchemyCitableSourceRepositories:
    """Canonical sources detached from one provider-free read session."""

    sources: CitableSourceReader


@contextmanager
def sqlalchemy_citable_source_unit_of_work(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    include_table_pairs: bool = False,
) -> Iterator[CitableSourceUnitOfWork]:
    with session_factory() as session:
        yield SqlAlchemyCitableSourceRepositories(
            sources=PostgresCanonicalEvidenceSourceReader(
                session,
                include_transcript_context=True,
                include_pdf_table_units=True,
                include_table_pairs=include_table_pairs,
                include_sec_html=include_sec_html,
            )
        )


def create_citable_source_unit_of_work_factory(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    include_table_pairs: bool = False,
) -> CitableSourceUnitOfWorkFactory:
    """Bind the opt-in source catalog to short canonical reads, not provider calls."""

    def create_unit_of_work() -> AbstractContextManager[CitableSourceUnitOfWork]:
        return sqlalchemy_citable_source_unit_of_work(
            session_factory,
            include_sec_html=include_sec_html,
            include_table_pairs=include_table_pairs,
        )

    return create_unit_of_work


@contextmanager
def sqlalchemy_capture_unit_of_work(
    session_factory: SessionFactory,
    *,
    finalize: Callable[[Session], None] | None = None,
) -> Iterator[CaptureUnitOfWork]:
    """Commit all canonical capture records together or roll them all back."""

    body_completed = False
    try:
        with transactional_session(session_factory) as session:
            yield SqlAlchemyCaptureRepositories(
                companies=PostgresDocumentCompanyRepository(session),
                documents=SqlAlchemyDocumentRepository(session),
                processing=SqlAlchemyProcessingRepository(session),
                outbox=SqlAlchemyOutboxRepository(session),
            )
            if finalize is not None:
                finalize(session)
            body_completed = True
    except BaseException as error:
        if body_completed and not isinstance(error, IntegrityError):
            raise CaptureCommitUncertainError("capture commit outcome is uncertain") from None
        raise


@contextmanager
def sqlalchemy_document_read_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[DocumentReadUnitOfWork]:
    """Expose eligible document reads without committing a write transaction."""

    with session_factory() as session:
        yield SqlAlchemyDocumentReadRepositories(
            documents=SqlAlchemyDocumentRepository(session),
        )


@contextmanager
def sqlalchemy_evidence_read_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[EvidenceReadUnitOfWork]:
    """Expose canonical citation reads without committing a transaction."""

    with session_factory() as session:
        yield SqlAlchemyEvidenceReadRepositories(
            evidence_spans=PostgresCanonicalEvidenceSpanReader(session),
        )


@contextmanager
def sqlalchemy_processing_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[ProcessingUnitOfWork]:
    """Commit one processing state change and its related output atomically."""

    with transactional_session(session_factory) as session:
        from investment_research.modules.processing.preview_layout import PREVIEW_CHUNKER

        from .pdf_reread import pdf_original
        from .pdf_upgrade import lock_current_pdf
        from .sec_extraction import html_original

        def lock_current(run: ProcessingRun) -> bool:
            if run.chunker_version == PREVIEW_CHUNKER:
                return lock_current_pdf(session, run)
            # Each statement returns only its own media type.
            return any(
                session.scalar(
                    original(run.workspace_id, run.document_version_id).with_for_update(nowait=True)
                )
                is not None
                for original in (html_original, pdf_original)
            )

        yield SqlAlchemyProcessingRepositories(
            processing=SqlAlchemyProcessingRepository(
                session,
                lock_current=lock_current,
            ),
        )


@contextmanager
def sqlalchemy_processing_read_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[ProcessingReadUnitOfWork]:
    """Expose one scoped status read without opening a write transaction."""

    with session_factory() as session:
        yield SqlAlchemyProcessingReadRepositories(
            processing=SqlAlchemyProcessingRepository(session),
        )


@contextmanager
def sqlalchemy_provider_operation_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[ProviderOperationUnitOfWork]:
    """Commit one canonical provider-accounting state change atomically."""

    with transactional_session(session_factory) as session:
        yield SqlAlchemyProviderOperationRepositories(
            provider_operations=SqlAlchemyProviderOperationRepository(session),
        )


@contextmanager
def sqlalchemy_research_retrieval_unit_of_work(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    lexical_strategy: Literal["websearch", "weighted_or"] = "websearch",
) -> Iterator[ResearchRetrievalUnitOfWork]:
    """Commit one request and its canonically qualified retrieval result atomically."""

    with transactional_session(session_factory) as session:
        mixed = (
            MixedRetrievalProbe(session, strategy=lexical_strategy) if include_sec_html else None
        )
        yield SqlAlchemyResearchRetrievalRepositories(
            research=SqlAlchemyResearchRepository(session),
            lexical_search=mixed or PostgresLexicalSearch(session, strategy=lexical_strategy),
            dense_qualifier=mixed or PostgresDenseCandidateQualifier(session),
            retrieval=SqlAlchemyRetrievalRepository(session),
        )


@contextmanager
def sqlalchemy_answer_validation_unit_of_work(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    include_document_attribution: bool = False,
    include_table_pairs: bool = False,
) -> Iterator[AnswerValidationUnitOfWork]:
    """Validate canonical evidence and commit its complete answer aggregate atomically."""

    with transactional_session(session_factory) as session:
        yield SqlAlchemyAnswerValidationRepositories(
            research=SqlAlchemyResearchRepository(session),
            evidence=SqlAlchemyEvidenceRepository(session),
            evidence_sources=PostgresCanonicalEvidenceSourceReader(
                session,
                include_document_attribution=include_document_attribution,
                include_table_pairs=include_table_pairs,
                include_sec_html=include_sec_html,
            ),
            _session=session,
        )


def create_capture_unit_of_work_factory(
    session_factory: SessionFactory,
) -> CaptureUnitOfWorkFactory:
    """Bind capture transaction creation to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[CaptureUnitOfWork]:
        return sqlalchemy_capture_unit_of_work(session_factory)

    return create_unit_of_work


def create_document_read_unit_of_work_factory(
    session_factory: SessionFactory,
) -> DocumentReadUnitOfWorkFactory:
    """Bind document-read session creation to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[DocumentReadUnitOfWork]:
        return sqlalchemy_document_read_unit_of_work(session_factory)

    return create_unit_of_work


def create_evidence_read_unit_of_work_factory(
    session_factory: SessionFactory,
) -> EvidenceReadUnitOfWorkFactory:
    """Bind citation-resolution reads to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[EvidenceReadUnitOfWork]:
        return sqlalchemy_evidence_read_unit_of_work(session_factory)

    return create_unit_of_work


def create_processing_unit_of_work_factory(
    session_factory: SessionFactory,
) -> ProcessingUnitOfWorkFactory:
    """Bind processing transactions to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[ProcessingUnitOfWork]:
        return sqlalchemy_processing_unit_of_work(session_factory)

    return create_unit_of_work


def create_processing_read_unit_of_work_factory(
    session_factory: SessionFactory,
) -> ProcessingReadUnitOfWorkFactory:
    """Bind processing-status reads to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[ProcessingReadUnitOfWork]:
        return sqlalchemy_processing_read_unit_of_work(session_factory)

    return create_unit_of_work


def create_provider_operation_unit_of_work_factory(
    session_factory: SessionFactory,
) -> ProviderOperationUnitOfWorkFactory:
    """Bind provider-accounting transactions to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[ProviderOperationUnitOfWork]:
        return sqlalchemy_provider_operation_unit_of_work(session_factory)

    return create_unit_of_work


def create_research_retrieval_unit_of_work_factory(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    lexical_strategy: Literal["websearch", "weighted_or"] = "websearch",
) -> ResearchRetrievalUnitOfWorkFactory:
    """Bind research-retrieval transaction creation to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[ResearchRetrievalUnitOfWork]:
        return sqlalchemy_research_retrieval_unit_of_work(
            session_factory, lexical_strategy=lexical_strategy, include_sec_html=include_sec_html
        )

    return create_unit_of_work


def create_answer_validation_unit_of_work_factory(
    session_factory: SessionFactory,
    *,
    include_sec_html: bool = False,
    include_document_attribution: bool = False,
    include_table_pairs: bool = False,
) -> AnswerValidationUnitOfWorkFactory:
    """Bind answer-validation transaction creation to one process-wide session factory."""

    def create_unit_of_work() -> AbstractContextManager[AnswerValidationUnitOfWork]:
        return sqlalchemy_answer_validation_unit_of_work(
            session_factory,
            include_document_attribution=include_document_attribution,
            include_table_pairs=include_table_pairs,
            include_sec_html=include_sec_html,
        )

    return create_unit_of_work


@contextmanager
def sqlalchemy_conversation_unit_of_work(
    session_factory: SessionFactory,
) -> Iterator[ConversationUnitOfWork]:
    """Commit one conversation lifecycle change, or roll it back completely."""

    with transactional_session(session_factory) as session:
        yield SqlAlchemyConversationRepositories(
            conversations=SqlAlchemyConversationRepository(session),
            research=SqlAlchemyResearchRepository(session),
            deletion=PostgresConversationDeletionRepository(session),
            history=PostgresConversationHistoryReader(session),
        )


def create_conversation_unit_of_work_factory(
    session_factory: SessionFactory,
) -> ConversationUnitOfWorkFactory:
    """Bind conversation transactions to one process-wide session factory."""

    def create() -> AbstractContextManager[ConversationUnitOfWork]:
        return sqlalchemy_conversation_unit_of_work(session_factory)

    return create
