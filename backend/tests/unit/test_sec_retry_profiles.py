"""Offline controls for previously blocked SEC extractions."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from investment_research.infrastructure.database.processing_retry import _html_record, _review
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    html_processing_profile,
)
from investment_research.modules.sec.html_extraction import (
    NORMALIZATION,
    READABLE_PARSERS,
    RUN_PARSER,
)


@pytest.mark.parametrize(("parser", "receipt"), READABLE_PARSERS)
def test_retry_requires_a_matching_older_css_only_receipt(parser: str, receipt: str) -> None:
    db = Mock(spec=Session)
    profile = html_processing_profile(M1_PROCESSING_PROFILE)
    run = Mock(
        id=uuid4(),
        workspace_id=uuid4(),
        document_version_id=uuid4(),
        parser_version=parser,
        parser_config_version=NORMALIZATION,
        chunker_version=profile.chunker_version,
        chunking_config_version=profile.chunking_config_version,
    )
    record = Mock(
        document_version_id=run.document_version_id,
        parser_version=receipt,
        normalization_version=NORMALIZATION,
        status="REVIEW_REQUIRED",
        original_sha256="a" * 64,
        block_manifest=[],
        diagnostics=dict(
            input_bytes=512,
            nodes=12,
            text_nodes=3,
            included_nodes=2,
            excluded={"hidden_attribute": 1},
            warnings={"unsupported_css": 1},
            candidates=3,
            output_characters=19,
            output_blocks=2,
            withheld_ordinals=[],
        ),
    )
    db.get.return_value = record
    assert _html_record(db, run) is record
    artifact = Mock(byte_size=512, checksum_sha256=record.original_sha256)
    db.scalar.side_effect = [artifact, None, None]
    assert _review(db, run, record)[1] == (parser != RUN_PARSER)
    for existing in ([artifact, uuid4()], [artifact, None, uuid4()]):
        db.scalar.side_effect = existing
        assert not _review(db, run, record)[1]
    record.parser_version = "unknown"
    assert _html_record(db, run) is None
