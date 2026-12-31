"""Small synthetic fixtures for the offline A.13.5 report."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest

from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts.pdf_diagnostics_html import render
from scripts.pdf_product_probe import Hit
from tests.unit.test_compare_pdf_chunking import question

BODY = "Capacity reached 500 MW. <img src=x onerror=alert(1)>"
CANDIDATE = str(UUID(int=20))


def fixture() -> tuple[audit.Row, ranks.Layout, Hit]:
    hit = Hit(
        document=UUID(int=1),
        version=UUID(int=12),
        run=UUID(int=2),
        blocks=[UUID(int=9)],
        page=1,
        separators="",
        grade=3,
        digest=sha256(BODY.encode()).hexdigest(),
    )
    case = ranks.CaseRanks(
        key="1A01", numeric=[True], matches=[[0]], dense=list(range(20)), postgres=[0], bm25=[0]
    )
    layout = ranks.Layout(
        chunker="test",
        cases=[case],
        sizes={i: ranks.Size(characters=len(BODY), units=1) for i in range(20)},
    )
    ref = dict(
        retrieval_candidate_id=CANDIDATE, start_character=17, end_character=23, exact_text="500 MW"
    )
    block = str(hit.blocks[0])
    statement = "Capacity reached 500 MW."
    row = dict(
        blocks=1,
        used=1,
        elapsed_ms=11,
        cost_micro_usd=2,
        context=dict(
            question="Capacity",
            sources=[
                dict(
                    units=[dict(before="", text=BODY)],
                    report_title="Example <script>",
                    page=1,
                    after="",
                )
            ],
        ),
        locators=[dict(candidate=CANDIDATE, block=block, page=1, version=str(hit.version))],
        members={block: [dict(block=block, offset=0, length=len(BODY))]},
        proposal=dict(
            coverage_status="COMPLETE",
            rendered_text=statement,
            statements=[dict(text=statement, evidence=[ref])],
        ),
        support={"0": dict(supported=True, reason="Reported <script> value.")},
        failures=[],
        final_failures=[],
        accepted=[statement],
    )
    return row, layout, hit


def example() -> audit.Diagnostic:
    row, layout, hit = fixture()
    return audit.diagnose(
        question("500 MW"),
        row,
        dict(grades=[3] + [0] * 19, kept=[0]),
        layout,
        [hit] + [hit.model_copy(update={"grade": 0})] * 19,
    )


def test_quote_and_untrusted_markup_are_inert() -> None:
    result = example()
    assert result.stages == ["In context"] and result.quotes == 1
    assert result.candidates[0].context == 1
    html = render([(question("500 MW"), result, result)])
    assert "<img" not in html and "<script" not in html
    assert "&lt;img" in html and "&lt;script&gt;" in html
    assert "default-src 'none'" in html and html.count("<blockquote>500 MW</blockquote>") == 2


def test_trace_distinguishes_available_proposed_and_accepted_markers() -> None:
    d = example()
    q = question("500 MW")
    trace = audit.citation_trace(q, d)
    assert trace["targets"] == [dict(stage="In context", proposed_quotes=1, accepted_quotes=1)]
    assert trace["quotes"] == [dict(source=1, page=1, accepted=True, targets=[1])]
    assert "500 MW" not in str(trace) and CANDIDATE not in str(trace)
    d.result["accepted"] = []
    assert audit.citation_trace(q, d)["targets"][0]["accepted_quotes"] == 0
    # A different exact quote from the same block cannot inherit the block's marker.
    ref = d.result["proposal"]["statements"][0]["evidence"][0]
    ref.update(start_character=0, end_character=8, exact_text="Capacity")
    assert audit.citation_trace(q, d)["targets"] == [
        dict(stage="In context", proposed_quotes=0, accepted_quotes=0)
    ]


@pytest.mark.parametrize("change", [dict(page=2), dict(version=str(UUID(int=13)))])
def test_trace_requires_marker_in_the_expected_version_and_page(change: audit.Row) -> None:
    d = example()
    d.result["locators"][0].update(change)
    assert audit.citation_trace(question("500 MW"), d)["quotes"][0]["targets"] == []


def test_reported_request_flags_supported_adjusted_margin_without_changing_verdict() -> None:
    q = question("Gross margin of 20%")
    q = replace(
        q,
        case=q.case.model_copy(
            update={"question": "Compare reported net sales and gross margin for two quarters."}
        ),
    )
    d = example()
    claim = "Revenue was $20 million and non-GAAP gross margin was 21.5%."
    statement = d.result["proposal"]["statements"][0]
    statement["text"] = claim
    d.result["accepted"] = [claim]
    quote = statement["evidence"][0]
    quote["exact_text"] = "Gross Margin (Non\n-\nGAAP)* 21.5%"
    trace = audit.citation_trace(q, d)
    assert trace["outcome"] == "Validated"
    assert trace["reported_margin_review"] == dict(accepted_with_adjusted=1, also_in_quote=1)
    assert "21.5" not in str(trace)
    for other in ("Adjusted gross margin was 121.5%", "Gross margin 21.5%"):
        quote["exact_text"] = other
        assert audit.citation_trace(q, d)["reported_margin_review"]["also_in_quote"] == 0
    d.result["accepted"] = []
    assert audit.citation_trace(q, d)["reported_margin_review"]["accepted_with_adjusted"] == 0


@pytest.mark.parametrize(
    "request_text",
    [
        "Compare reported and adjusted gross margins.",
        "What was non-GAAP gross margin?",
        "What was reported revenue and adjusted gross margin?",
        "What was gross margin?",
    ],
)
def test_review_does_not_infer_a_reported_only_request(request_text: str) -> None:
    assert audit.reported_margin_review(request_text, example().result) is None


def test_adjustment_must_belong_to_the_margin() -> None:
    claim = "Adjusted EPS was $2 and gross margin was 32%."
    row = example().result
    row["accepted"] = [claim]
    row["proposal"]["statements"][0]["text"] = claim
    assert audit.reported_margin_review("What was reported gross margin?", row) == dict(
        accepted_with_adjusted=0, also_in_quote=0
    )


def test_replay_agrees_with_cutoff_stable_ties_and_both_limits() -> None:
    assert audit.selection([2, 3, 2, 1, 0], [4, 23994, 3, 2, 1], [1, 0, 3]) == {
        2: "Character limit",
        4: "Below score 1",
    }
    assert audit.selection([1] * 9, [1] * 9, list(range(8))) == {8: "Chunk limit"}
    with pytest.raises(ValueError, match="selection drift"):
        audit.selection([3, 3], [2, 2], [1, 0])


@pytest.mark.parametrize("field", ["version", "page", "digest", "blocks"])
def test_mapping_rejects_wrong_source(field: str) -> None:
    row, _, hit = fixture()
    changes = {
        "version": UUID(int=4),
        "page": 2,
        "digest": "0" * 64,
        "blocks": [UUID(int=9), UUID(int=8)],
    }
    with pytest.raises(ValueError, match="context drift"):
        audit.context_order(row, [hit.model_copy(update={field: changes[field]})], [0])


@pytest.mark.parametrize(
    ("version", "page", "stage"),
    [
        (13, 1, "Version outside pool"),
        (12, 2, "Page outside pool"),
        (12, 1, "Page found, marker absent"),
    ],
)
def test_distinguish_report_page_and_marker(version: int, page: int, stage: str) -> None:
    row, layout, hit = fixture()
    layout.cases[0].matches = [[]]
    row.update(
        used=0,
        locators=[],
        context=dict(question="Capacity", sources=[]),
        members={},
        accepted=[],
        proposal=dict(
            coverage_status="INSUFFICIENT",
            rendered_text="Insufficient evidence.",
            missing_information="No eligible sources.",
            statements=[],
        ),
    )
    pool = [
        hit.model_copy(update={"version": UUID(int=version), "page": page, "grade": int(i == 0)})
        for i in range(20)
    ]
    d = audit.diagnose(question("500 MW"), row, dict(grades=[1] + [0] * 19, kept=[0]), layout, pool)
    assert d.stages == [stage] and d.outcome == "Empty context"
    assert d.candidates[0].reason == "Context preparation"


def test_publication_is_exclusive_and_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit, "check_destination", Mock())
    path = tmp_path / "private.html"
    audit.publish(path, b"first")
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        audit.publish(path, b"second")
    assert path.read_bytes() == b"first"


def test_budget_can_only_trim_a_suffix_without_pinned_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = [3, 0, 9]
    assert audit.context_reasons("Capacity", kept, {3: 1, 0: 2})[9] == "Input budget (inferred)"
    monkeypatch.setattr(audit, "requested_citation_report", lambda _: object())
    assert audit.context_reasons("Q3", kept, {0: 1}) == {
        3: "Report filter (inferred)",
        0: "In context",
        9: "Context preparation",
    }
    assert set(audit.context_reasons("Q3", kept, {}).values()) == {"Report filter (inferred)"}
