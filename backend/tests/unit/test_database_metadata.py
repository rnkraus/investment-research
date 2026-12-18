"""Unit tests for the complete SQLAlchemy mapping registry."""

from investment_research.infrastructure.database.metadata import get_model_metadata

EXPECTED_TABLE_NAMES = {
    "answer_statements",
    "answer_validations",
    "answers",
    "chunk_sets",
    "chunks",
    "companies",
    "conversation_turns",
    "conversations",
    "document_companies",
    "document_company_revisions",
    "document_source_attribution_edits",
    "document_versions",
    "document_deletions",
    "document_purge_attempts",
    "documents",
    "evidence_spans",
    "original_artifacts",
    "outbox_events",
    "processing_runs",
    "provider_operations",
    "research_requests",
    "retrieval_candidates",
    "retrieval_runs",
    "sec_document_sources",
    "sec_import_filings",
    "sec_import_items",
    "sec_import_jobs",
    "sec_source_issuers",
    "statement_evidence",
    "structure_blocks",
    "workspaces",
}


def test_model_metadata_registers_all_m0_0_tables() -> None:
    metadata = get_model_metadata()

    assert set(metadata.tables) == EXPECTED_TABLE_NAMES
    assert all(table.metadata is metadata for table in metadata.tables.values())
