"""Unit tests for the complete SQLAlchemy mapping registry."""

import subprocess
import sys

import pytest

from investment_research.infrastructure.database.metadata import get_model_metadata

EXPECTED_TABLE_NAMES = {
    "answer_statements",
    "answer_validations",
    "answers",
    "chunk_sets",
    "chunk_source_ranges",
    "pdf_batch_members",
    "chunks",
    "companies",
    "company_aliases",
    "conversation_turns",
    "conversations",
    "document_companies",
    "document_company_revisions",
    "document_source_attribution_edits",
    "document_versions",
    "document_deletions",
    "document_embedding_cache",
    "document_purge_attempts",
    "documents",
    "evidence_spans",
    "image_evidence",
    "image_text_pages",
    "image_text_runs",
    "original_artifacts",
    "outbox_events",
    "processing_runs",
    "provider_operations",
    "research_requests",
    "retrieval_candidates",
    "retrieval_runs",
    "sec_document_sources",
    "sec_html_extractions",
    "sec_import_filings",
    "sec_import_items",
    "sec_import_jobs",
    "sec_import_tombstones",
    "sec_source_issuers",
    "sec_company_groups",
    "statement_evidence",
    "structure_blocks",
    "workspaces",
}


def test_model_metadata_registers_all_m0_0_tables() -> None:
    metadata = get_model_metadata()

    assert set(metadata.tables) == EXPECTED_TABLE_NAMES
    assert all(table.metadata is metadata for table in metadata.tables.values())


def test_sec_replay_marker_is_content_free() -> None:
    table = get_model_metadata().tables["sec_import_tombstones"]
    assert set(table.columns.keys()) == {"workspace_id", "request_id", "purged_at"}
    assert tuple(table.primary_key.columns.keys()) == ("workspace_id", "request_id")
    assert all(not column.nullable for column in table.columns)


@pytest.mark.parametrize(
    "command", ["repair_outbox", "request_image_text", "sec_reprocess_preview"]
)
def test_maintenance_command_can_resolve_its_mappings_alone(command: str) -> None:
    # A new process, because other tests have already registered every mapping in this one.
    code = (
        f"import investment_research.{command}\n"
        "from sqlalchemy.orm import configure_mappers\n"
        "configure_mappers()\n"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", code], capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr[-500:]
