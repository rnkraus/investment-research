"""Short, scope-checked PostgreSQL transactions for reusable document vectors."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isfinite
from struct import Struct
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.domain import DocumentLifecycleState
from investment_research.modules.documents.persistence import DocumentRow
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.persistence import ChunkSetRow, ProcessingRunRow
from investment_research.modules.search.contracts import M1_EMBEDDING_DIMENSIONS
from investment_research.modules.search.embedding_cache import CacheScope, Values
from investment_research.modules.search.persistence import DocumentEmbeddingCacheRow as Row

# Preserve provider values exactly. Cosine normalization belongs to the evaluator.
_VECTOR = Struct(f">{M1_EMBEDDING_DIMENSIONS}d")


def _version(db: Session, scope: CacheScope) -> UUID:
    workspace = scope.context.workspace_id
    run = ProcessingRunRow
    statement = (
        select(run.document_version_id)
        .join(DocumentRow, DocumentRow.current_version_id == run.document_version_id)
        .where(
            run.workspace_id == workspace,
            run.id == scope.run_id,
            DocumentRow.workspace_id == workspace,
            DocumentRow.lifecycle_state == DocumentLifecycleState.ACTIVE,
        )
    )
    if scope.lease_id is None:
        statement = statement.where(
            select(ChunkSetRow.id)
            .where(
                ChunkSetRow.workspace_id == workspace,
                ChunkSetRow.processing_run_id == run.id,
                ChunkSetRow.is_active.is_(True),
            )
            .exists(),
            run.state.in_((ProcessingState.LEXICAL_READY, ProcessingState.SEARCHABLE)),
        )
    else:
        statement = statement.where(
            run.document_version_id == scope.version_id,
            run.embedding_config_version == scope.embedding_config_version,
            run.lease_id == scope.lease_id,
            run.lease_expires_at > func.clock_timestamp(),
            run.state.in_((ProcessingState.LEXICAL_READY, ProcessingState.INDEXING)),
        )
    version = db.scalar(statement.with_for_update(read=True, of=DocumentRow))
    if version is None:
        raise ValueError("inactive document embedding scope")
    return version


def _pack(workspace: UUID, version: UUID, key: bytes, values: Values) -> bytes:
    if len(key) != 32 or len(values) != M1_EMBEDDING_DIMENSIONS:
        raise ValueError("invalid embedding size")
    norm = hypot(*values)
    if not norm or not isfinite(norm):
        raise ValueError("invalid embedding norm")
    data = _VECTOR.pack(*values)
    return sha256(workspace.bytes + version.bytes + key + data).digest() + data


@dataclass(frozen=True, slots=True)
class PostgresDocumentEmbeddingCache:
    sessions: SessionFactory

    def read(self, scope: CacheScope, keys: set[bytes]) -> dict[bytes, Values]:
        workspace = scope.context.workspace_id
        with self.sessions.begin() as db:
            version = _version(db, scope)
            rows = db.execute(
                select(Row.input_key, Row.payload).where(
                    Row.workspace_id == workspace,
                    Row.document_version_id == version,
                    Row.input_key.in_(keys),
                )
            ).all()
        found = {}
        for key, payload in rows:
            values = _VECTOR.unpack(payload[32:])
            if _pack(workspace, version, key, values) != payload:
                raise ValueError("invalid embedding checksum")
            found[key] = values
        return found

    def write(self, scope: CacheScope, values: dict[bytes, Values]) -> None:
        if not values:
            return
        workspace = scope.context.workspace_id
        with self.sessions.begin() as db:
            version = _version(db, scope)
            db.execute(
                insert(Row).on_conflict_do_nothing(),
                [
                    dict(
                        workspace_id=workspace,
                        document_version_id=version,
                        input_key=key,
                        payload=_pack(workspace, version, key, values[key]),
                    )
                    for key in sorted(values)
                ],
            )
