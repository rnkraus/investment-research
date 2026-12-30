"""Optional catalog projection of the marked active layout and runtime target."""

from typing import Any

from sqlalchemy import FromClause, Select, and_, case, exists, literal, or_, select, true

from investment_research.modules.documents.domain import OriginalMediaType
from investment_research.modules.documents.persistence import (
    DocumentVersionRow,
    OriginalArtifactRow,
)
from investment_research.modules.processing.application import (
    ProcessingProfile,
    html_processing_profile,
)
from investment_research.modules.processing.domain import (
    M0_DISABLED_EMBEDDING_CONFIG_VERSION,
    ProcessingState,
)
from investment_research.modules.processing.html_chunking import REVIEW_CONFIGS
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_CHUNKER
from investment_research.modules.processing.persistence import (
    ChunkRow,
    ChunkSetRow,
    ProcessingRunRow,
)
from investment_research.modules.processing.version_status import (
    ProcessingVersions,
    VersionComparison,
    VersionStatus,
)
from investment_research.modules.search.contracts import M1_EMBEDDING_DIMENSIONS, M1_EMBEDDING_MODEL

# Historical identifiers remain fixed even if the default profile changes.
_EMBEDDINGS = {
    "openai-text-embedding-3-small-1536-v1": (M1_EMBEDDING_MODEL, M1_EMBEDDING_DIMENSIONS)
}
_STAGES = {
    "parser": ("parser_version", "parser_config_version"),
    "chunking": ("chunker_version", "chunking_config_version"),
    "embedding": ("embedding_config_version",),
    "lexical_index": ("lexical_config_version",),
    "dense_index": ("dense_index_config_version",),
}
_FIELDS = tuple(field for fields in _STAGES.values() for field in fields)


def with_versions(
    statement: Select[Any],
    profile: ProcessingProfile,
    pdf_profile: ProcessingProfile,
    review_notices: bool,
    status: VersionStatus | None,
) -> Select[Any]:
    """Filter before keyset pagination. A replacement has no authority until promotion."""
    r, c, v = ProcessingRunRow, ChunkSetRow, DocumentVersionRow
    active = (
        select(
            r.id,
            r.state,
            *(getattr(r, name) for name in _FIELDS),
            and_(
                r.lexical_config_version == c.lexical_config_version,
                r.chunker_version == c.chunker_version,
                r.chunking_config_version == c.chunking_config_version,
            ).label("consistent"),
        )
        .select_from(c)
        .join(
            r,
            and_(
                r.id == c.processing_run_id,
                r.workspace_id == c.workspace_id,
                r.document_version_id == c.document_version_id,
            ),
        )
        .where(
            c.workspace_id == v.workspace_id,
            c.document_version_id == v.id,
            c.is_active.is_(True),
            c.chunker_version != IMAGE_EVIDENCE_CHUNKER,
            r.state.in_((ProcessingState.LEXICAL_READY, ProcessingState.SEARCHABLE)),
            exists().where(
                ChunkRow.workspace_id == c.workspace_id,
                ChunkRow.chunk_set_id == c.id,
                ChunkRow.processing_run_id == c.processing_run_id,
                ChunkRow.document_version_id == c.document_version_id,
            ),
        )
        .order_by(
            (c.lexical_config_version == profile.lexical_config_version).desc(),
            c.created_at.desc(),
            c.id.desc(),
        )
        .limit(1)
        .correlate(v)
        .lateral("active_profile")
    )
    return _project_versions(
        statement.outerjoin_from(v, active, true()),
        active,
        profile,
        pdf_profile,
        review_notices,
        status,
    )


def _project_versions(
    statement: Select[Any],
    active: FromClause,
    profile: ProcessingProfile,
    pdf_profile: ProcessingProfile,
    review_notices: bool,
    status: VersionStatus | None,
) -> Select[Any]:
    """Use exactly the same SQL expressions for filtering and displayed differences."""
    a = active.c
    html = html_processing_profile(profile, review_notices=review_notices)
    media = OriginalArtifactRow.media_type
    target = {
        name: case(
            (media == "text/html", getattr(html, name)),
            (media == OriginalMediaType.PDF, getattr(pdf_profile, name)),
            else_=getattr(profile, name),
        )
        for name in _FIELDS
    }
    changed = {
        stage: or_(*(a[name] != target[name] for name in fields))
        for stage, fields in _STAGES.items()
    }
    # Pasted text uses the shared parser configuration, not the bundled PDF library.
    changed["parser"] = or_(
        a.parser_config_version != target["parser_config_version"],
        and_(media != OriginalMediaType.PLAIN_TEXT, a.parser_version != target["parser_version"]),
    )
    reason = case(
        (~a.consistent, "inconsistent_layout"),
        (
            and_(
                media == "text/html",
                a.chunking_config_version.in_(REVIEW_CONFIGS),
                literal(not review_notices),
            ),
            "protected_sec_review",
        ),
        (
            a.embedding_config_version.not_in((*_EMBEDDINGS, M0_DISABLED_EMBEDDING_CONFIG_VERSION)),
            "unknown_embedding",
        ),
    )
    state = case(
        (a.id.is_(None), "NO_ACTIVE"),
        (reason.is_not(None), "REVIEW_REQUIRED"),
        (or_(*changed.values()), "OUTDATED"),
        else_="CURRENT",
    )
    statement = statement.add_columns(
        a.id.label("active_run_id"),
        a.state.label("active_state"),
        state.label("version_status"),
        reason.label("review_reason"),
        *(a[name].label("active_" + name) for name in _FIELDS),
        *(value.label("target_" + name) for name, value in target.items()),
        *(value.label("changed_" + name) for name, value in changed.items()),
    )
    return statement if status is None else statement.where(state == status)


def take_versions(values: dict[str, Any]) -> VersionComparison:
    """Remove private SQL labels before validating the document list contract."""

    def read(prefix: str) -> ProcessingVersions | None:
        data = {field: values.pop(prefix + field) for field in _FIELDS}
        if data["parser_version"] is None:
            return None
        model, dimensions = _EMBEDDINGS.get(data["embedding_config_version"], (None, None))
        return ProcessingVersions(**data, embedding_model=model, embedding_dimensions=dimensions)

    active = read("active_")
    target = read("target_")
    if target is None:
        raise ValueError("missing target processing profile")
    return VersionComparison.model_validate(
        dict(
            status=values.pop("version_status"),
            active_run_id=values.pop("active_run_id"),
            active_state=values.pop("active_state"),
            active=active,
            target=target,
            changed_stages=tuple(name for name in _STAGES if values.pop("changed_" + name)),
            review_reason=values.pop("review_reason"),
        )
    )
