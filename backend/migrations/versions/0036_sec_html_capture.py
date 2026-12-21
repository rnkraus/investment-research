"""Bind SEC HTML transfer provenance to the archive source."""

import sqlalchemy as sa
from alembic import op

revision = "0036_sec_html_capture"
down_revision = "0035_sec_exhibit_labels"
branch_labels = None
depends_on = None

_SOURCE = "sec_document_sources"
_CHECK = """
CASE WHEN document_version_id IS NOT NULL AND lower(filename) ~ '[.]html?$' THEN
 (html_policy = 'sec-html-v1' AND size_bytes BETWEEN 1 AND 4194304
 AND transfer_bytes BETWEEN size_bytes AND 4194304
 AND transfer_sha256 ~ '^[0-9a-f]{64}$' AND original_sha256 ~ '^[0-9a-f]{64}$'
 AND ((html_action = 'unchanged' AND transfer_bytes = size_bytes
       AND transfer_sha256 = original_sha256 AND exclusion_start IS NULL AND exclusion_end IS NULL)
 OR (html_action = 'delivery_removed' AND exclusion_start >= greatest(0, transfer_bytes - 4096)
     AND exclusion_end > exclusion_start AND exclusion_end <= transfer_bytes
     AND exclusion_end - exclusion_start = transfer_bytes - size_bytes))) IS TRUE
 ELSE html_policy IS NULL AND transfer_bytes IS NULL AND transfer_sha256 IS NULL
 AND original_sha256 IS NULL AND html_action IS NULL AND exclusion_start IS NULL
 AND exclusion_end IS NULL END
"""
_COLUMNS = {
    "html_policy": sa.String(32),
    "transfer_bytes": sa.Integer(),
    "transfer_sha256": sa.String(64),
    "original_sha256": sa.String(64),
    "html_action": sa.String(32),
    "exclusion_start": sa.Integer(),
    "exclusion_end": sa.Integer(),
}


def _media(values: str) -> None:
    name = op.f("ck_original_artifacts_original_media_type")
    op.drop_constraint(name, "original_artifacts", type_="check")
    op.create_check_constraint(name, "original_artifacts", f"media_type IN ({values})")


def upgrade() -> None:
    _media("'application/pdf', 'text/plain', 'text/html'")
    for name, datatype in _COLUMNS.items():
        op.add_column(_SOURCE, sa.Column(name, datatype, nullable=True))
    op.create_check_constraint(op.f("ck_sec_document_sources_html_provenance"), _SOURCE, _CHECK)


def downgrade() -> None:
    # Refuse a lossy downgrade while an HTML original is retained.
    _media("'application/pdf', 'text/plain'")
    op.drop_constraint(op.f("ck_sec_document_sources_html_provenance"), _SOURCE, type_="check")
    for name in _COLUMNS:
        op.drop_column(_SOURCE, name)
