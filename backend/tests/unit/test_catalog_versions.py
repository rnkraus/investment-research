"""Execute the catalog comparison expressions with synthetic SQL rows."""

from dataclasses import asdict, replace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, literal, select, true

from investment_research.infrastructure.database.catalog_versions import (
    _project_versions,
    take_versions,
)
from investment_research.modules.documents.persistence import OriginalArtifactRow
from investment_research.modules.processing.application import (
    M0_0_PROCESSING_PROFILE,
    M1_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
    ProcessingProfile,
    html_processing_profile,
)
from investment_research.modules.processing.version_status import VersionComparison, VersionStatus


def compare(
    stored: ProcessingProfile | None,
    *,
    media: str = "application/pdf",
    review: bool = False,
    consistent: bool = True,
    status: VersionStatus | None = None,
    pdf_profile: ProcessingProfile = M1_PROCESSING_PROFILE,
) -> VersionComparison | None:
    values = asdict(stored or M1_PROCESSING_PROFILE)
    active = select(
        literal(str(uuid4()) if stored else None).label("id"),
        literal("SEARCHABLE" if stored else None).label("state"),
        literal(consistent if stored else None).label("consistent"),
        *(
            literal(v if stored else None).label(k)
            for k, v in values.items()
            if k.endswith("version")
        ),
    ).subquery()
    statement = _project_versions(
        select().select_from(OriginalArtifactRow).join(active, true()),
        active,
        M1_PROCESSING_PROFILE,
        pdf_profile,
        review,
        status,
    )
    with create_engine("sqlite://").connect() as db:
        db.exec_driver_sql("CREATE TABLE original_artifacts (media_type TEXT)")
        db.exec_driver_sql("INSERT INTO original_artifacts VALUES (?)", (media,))
        row = db.execute(statement).mappings().one_or_none()
        return take_versions(dict(row)) if row else None


def test_known_embedding_metadata_and_future_stages() -> None:
    result = compare(M1_PROCESSING_PROFILE, status="CURRENT")
    assert result and result.active == result.target
    assert result.target.embedding_model == "text-embedding-3-small"
    assert result.target.embedding_dimensions == 1536
    assert result.target.ocr_version is result.target.table_version is None
    assert result.changed_stages == ()
    assert compare(M1_PROCESSING_PROFILE, status="OUTDATED") is None


def test_unpublished_run_has_no_active_versions() -> None:
    result = compare(None, status="NO_ACTIVE")
    assert (
        result
        and result.active is None
        and result.active_run_id is None
        and result.active_state is None
    )
    assert not result.changed_stages


def test_pdf_dependency_change_does_not_invalidate_pasted_text() -> None:
    old = replace(M1_PROCESSING_PROFILE, parser_version="pypdf-previous")
    result = compare(old, status="OUTDATED")
    assert result and result.changed_stages == ("parser",)
    assert compare(old, media="text/plain", status="CURRENT")
    assert compare(
        replace(old, parser_config_version="legacy"), media="text/plain", status="OUTDATED"
    )


def test_new_pdf_profile_marks_only_pdfs_as_outdated() -> None:
    new = PDF_SEARCH_CONTEXT_PROFILE
    result = compare(M1_PROCESSING_PROFILE, pdf_profile=new, status="OUTDATED")
    assert result and result.changed_stages == ("parser", "chunking")
    assert result.target.parser_version == new.parser_version
    assert compare(new, pdf_profile=new, status="CURRENT")
    # The way back works the same way.
    assert compare(new, status="OUTDATED")
    html = html_processing_profile(M1_PROCESSING_PROFILE)
    for media, stored in (("text/plain", M1_PROCESSING_PROFILE), ("text/html", html)):
        assert compare(stored, media=media, pdf_profile=new, status="CURRENT")


def test_active_m0_profile_does_not_claim_embeddings() -> None:
    result = compare(M0_0_PROCESSING_PROFILE, status="OUTDATED")
    assert result and result.active
    assert result.active.embedding_model is None and result.active.embedding_dimensions is None
    assert result.changed_stages == (
        "parser",
        "chunking",
        "embedding",
        "lexical_index",
        "dense_index",
    )


@pytest.mark.parametrize("stage", ["dense_index", "lexical", "chunking"])
def test_isolated_configuration_change(stage: str) -> None:
    old = {
        "dense_index": replace(M1_PROCESSING_PROFILE, dense_index_config_version="legacy"),
        "lexical": replace(M1_PROCESSING_PROFILE, lexical_config_version="legacy"),
        "chunking": replace(M1_PROCESSING_PROFILE, chunking_config_version="legacy"),
    }[stage]
    result = compare(old, status="OUTDATED")
    assert result and result.changed_stages == ("lexical_index" if stage == "lexical" else stage,)


def test_unknown_embedding_and_inconsistent_set_require_review() -> None:
    unknown = replace(M1_PROCESSING_PROFILE, embedding_config_version="unregistered-v1")
    result = compare(unknown, status="REVIEW_REQUIRED")
    assert result and result.active and result.review_reason == "unknown_embedding"
    assert result.active.embedding_model is None and result.active.embedding_dimensions is None
    assert result.changed_stages == ("embedding",)
    mismatch = compare(M1_PROCESSING_PROFILE, consistent=False, status="REVIEW_REQUIRED")
    assert mismatch and mismatch.review_reason == "inconsistent_layout"


def test_html_review_is_never_recommended_for_automatic_downgrade() -> None:
    reviewed = html_processing_profile(M1_PROCESSING_PROFILE, review_notices=True)
    plain = html_processing_profile(M1_PROCESSING_PROFILE)
    assert compare(reviewed, media="text/html", review=True, status="CURRENT")
    upgrade = compare(plain, media="text/html", review=True, status="OUTDATED")
    assert upgrade and upgrade.changed_stages == ("chunking",)
    protected = compare(reviewed, media="text/html", status="REVIEW_REQUIRED")
    assert protected and protected.review_reason == "protected_sec_review"
