"""Private trial guards and scoring against synthetic paired pages only."""

import base64
import json
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import Mock, patch
from uuid import UUID

import pytest

from investment_research.modules.search.contracts import (
    EmbeddingPurpose,
    EmbeddingRequest,
    EmbeddingResult,
)
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_parser_hybrid as hybrid
from scripts import compare_pdf_parsers as parsers
from scripts import pdf_embedding_probe as probe
from scripts import pdf_hybrid_replay as ranks
from scripts import pdf_parser_audit as review
from scripts import pdf_weighted_or as lexical
from scripts.pdf_comparison_corpus import SCOPE
from scripts.pdf_number_proof import HEIGHT, WIDTH
from scripts.pdf_parser_findings import differences
from tests.unit.test_compare_pdf_chunking import question, report
from tests.unit.test_compare_pdf_dense import response
from tests.unit.test_compare_pdf_parsers import parsed


def record(a: str, b: str, reference: list[str]) -> review.Record:
    doc = report()
    return review.Record(
        document=doc.id,
        category=doc.category,
        archived=doc.blocks,
        parser="fixture-v1",
        outputs={"pypdf": parsed(a), "pdfium": parsed(b)},
        reference={1: reference},
    )


def test_marker_diagnosis_keeps_diagnostic_equivalence_out_of_scoring() -> None:
    result = differences(
        [record("Capacity 500 MW", "Capacity 500MW", ["500"])], [question("500 MW")]
    )
    assert result["losses"] == {"1A01.1": "spacing"}
    assert result["available"] == [1, 0]
    split = differences(
        [record("Capacity 500 MW", "Capacity\n\n500 MW", ["500"])], [question("Capacity", "500 MW")]
    )
    assert split["losses"] == {"1A01.1": "block_split"}
    assert "Capacity" not in json.dumps(split)


def test_same_digits_do_not_prove_identical_values() -> None:
    result = differences([record("Cost -500 1", "Cost 5001", ["-500", "1"])], [question("Cost")])
    assert result["page_differences"] == {"same_digit_sequence": 1}
    assert result["third_engine"] == {"pypdf": 1}
    assert review.number_delta("$1.10 $1.10", "$1.10") == (["$1.10"], [])


def test_crop_response_cannot_change_pages_or_expand_past_bound() -> None:
    with patch.object(parsers, "isolated") as run:
        for index, size in [(2, WIDTH * HEIGHT * 3), (1, WIDTH * HEIGHT * 3 + 1)]:
            payload = base64.b64encode(zlib.compress(bytes(size))).decode()
            run.return_value = json.dumps([index, ["500"], payload]).encode()
            with pytest.raises(ValueError, match="invalid proof"):
                review.proofs("test", b"data", [(1, "1", ["500"])], [])


def test_parser_trial_deduplicates_both_layouts_without_reusing_previous_billing() -> None:
    role = EmbeddingPurpose.DOCUMENT
    assert probe.correlation_for(SCOPE, role, parser_trial="b22f") not in {
        probe.correlation_for(SCOPE, role, parser_trial="b22l"),
        probe.correlation_for(SCOPE, role),
        probe.correlation_for(SCOPE, role, hybrid=True),
        probe.correlation_for(SCOPE, role, hybrid=True, pdf_only=True),
    }
    with pytest.raises(ValueError):
        probe.correlation_for(SCOPE, role, hybrid=True, parser_trial="b22f")
    with patch.object(dense, "channel") as channel:
        plan = hybrid.compare(
            [record("500 MW", "500 MW", [])], [question("500 MW")], "a" * 64, live=False
        )
        assert plan["unique_inputs"] == 2
        assert plan["cap_micro_usd"] == 170000
        channel.assert_not_called()


@pytest.mark.parametrize("layout", [False, True])
def test_mocked_trial_replays_without_text_vectors_or_archive_writes(
    monkeypatch: pytest.MonkeyPatch,
    layout: bool,
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(ranks, "DEPTH", 1)
    doc = record("Capacity 500 MW", "Capacity 5001 MW", ["500"])
    if layout:
        doc.outputs["layout"] = doc.outputs.pop("pdfium")
    run_id = doc.archived[0].processing_run_id
    monkeypatch.setattr(review, "parser_versions", lambda: {run_id: doc.parser})
    monkeypatch.setattr(lexical, "prepare", lambda qs, n: (["sql"], []))
    monkeypatch.setattr(lexical, "rankings", lambda chunks, sql, n: [([0], 1.0)])
    monkeypatch.setattr(hybrid, "check_destination", Mock())
    write = Mock()
    monkeypatch.setattr(hybrid, "publish", write)

    @contextmanager
    def fake(
        service: str, allowance: int, *args: bool, **kwargs: object
    ) -> Iterator[dense.Channel]:
        assert kwargs["parser_trial"] == ("b22l" if layout else "b22f") and not any(args)

        def send(owner: UUID | None, req: EmbeddingRequest) -> EmbeddingResult:
            assert owner == (None if service == "api" else run_id)
            return response(req)

        yield send

    with patch.object(dense, "channel", fake):
        results = hybrid.compare([doc], [question("500 MW")], "a" * 64, live=True, layout=layout)
    assert write.call_args.args[0] == (hybrid.LAYOUT_OUTPUT if layout else hybrid.OUTPUT)
    payload = write.call_args.args[1]
    assert b"Capacity" not in payload and b'"values"' not in payload
    assert hybrid.summary(hybrid.Paired.model_validate_json(payload)) == results
    assert results["postgres+dense"]["lost_at_10"] == ["1A01.1"]
    damaged = json.loads(payload)
    damaged["preview"]["cases"][0]["key"] = "2A01"
    with pytest.raises(ValueError, match="unpaired parser rankings"):
        hybrid.Paired.model_validate_json(json.dumps(damaged))


def test_placeholder_and_page_label_findings_never_rewrite_evidence() -> None:
    a = "abcdefghijkl-abcdefghijkm 22"
    b = "abcdefghijkl\ufffeabcdefghijkm 2"
    doc = record("first", "first", [])
    doc.outputs["pypdf"] = parsed("first", a)
    doc.outputs["pdfium"] = parsed("first", b)
    doc.reference[2] = ["2"]
    stats = differences([doc], [question("first")])
    assert stats["pdfium_ufffe_vs_pypdf"] == {"pages": 1, "hyphen": 1}
    assert stats["page_number_patterns"] == {"doubled_in_pypdf": 1}
    assert doc.outputs["pdfium"].document.pages[1].text == b


def test_before_charging_reject_replaced_processing_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(hybrid, "check_destination", Mock())
    monkeypatch.setattr(review, "parser_versions", lambda: {})
    with patch.object(dense, "channel") as channel, pytest.raises(ValueError, match="active runs"):
        hybrid.compare([record("500", "500", [])], [question("500")], "a" * 64, live=True)
    channel.assert_not_called()
