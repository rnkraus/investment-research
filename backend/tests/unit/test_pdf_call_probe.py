"""Private question-pair evaluation with simulated providers and in-memory records."""

import json
from dataclasses import replace
from hashlib import sha256
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from scripts import compare_pdf_call_answers as runner
from scripts import compare_pdf_calls as calls
from scripts import compare_pdf_recheck as prior
from scripts import pdf_call_probe as probe
from scripts import pdf_diagnostics as audit
from scripts import pdf_product_probe as product
from scripts import pdf_stability_probe as stability
from scripts.compare_pdf_chunking import candidates
from scripts.pdf_packed_probe import PackedReplay
from tests.unit.test_compare_pdf_answers import pointwise_trial
from tests.unit.test_compare_pdf_chunking import question, report


def setup_pair(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, bytes, list[audit.Row]]:
    app, _ = pointwise_trial(monkeypatch)
    chunks = list(candidates(report(), False))
    pool = stability.Pool(question="Capacity", hits=[calls.binding(c) for c in chunks])
    raw = stability.POOLS.dump_json({name: pool for name in probe.ARMS})
    monkeypatch.setattr(probe, "FROZEN", sha256(raw).hexdigest())
    monkeypatch.setattr(product, "sources_for_hits", lambda *_: [c.source for c in chunks])
    service = MagicMock()
    service._generation_profile.model_dump.return_value = prior.GENERATION
    service._validation_profile.model_dump.return_value = prior.VALIDATION
    monkeypatch.setattr(PackedReplay, "service", lambda _: service)
    monkeypatch.setattr(PackedReplay, "prepare", MagicMock(return_value=(None, "{}", 1)))
    rows: list[audit.Row] = []
    monkeypatch.setattr(product, "emit", rows.append)
    grades = MagicMock()
    grades.model_dump.return_value = {"id_0": 0, "id_1": 0, "id_2": 0}
    client = app.luna_answer_generator_provider.client.with_options.return_value
    client.responses.parse.return_value = MagicMock(
        status="completed",
        model=product.MODEL,
        output_parsed=grades,
        usage=MagicMock(input_tokens=20, output_tokens=2),
    )
    return app, raw, rows


def test_abstain_without_answer_or_support_when_all_scores_are_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, raw, rows = setup_pair(monkeypatch)
    probe.run(app, raw)
    assert app.provider_operation_executor.execute.call_count == 2
    result = runner.summary(rows, question("500 MW"), raw, dict(baseline=1, preview=1))
    assert result["calls"] == 2 and result["booked_micro_usd"] == 6
    assert result["preview"]["selection_rank"] is None
    assert "Capacity" not in json.dumps(rows)
    rows[1]["kept"] = [1]
    with pytest.raises(ValueError, match="invalid selection"):
        runner.summary(rows, question("500 MW"), raw, dict(baseline=1, preview=1))


@pytest.mark.parametrize("failure", ["duplicate", "limits", "unapproved pair", "budget"])
def test_limits_before_first_provider_operation(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    app, raw, rows = setup_pair(monkeypatch)
    if failure == "duplicate":
        app.session_factory.begin.return_value.__enter__.return_value.scalar.return_value = True
    elif failure == "budget":
        app.settings.provider_monthly_budget_micro_usd = probe.CAP - 1
    elif failure == "limits":
        monkeypatch.setattr(probe, "MAX_CALLS", 5)
    else:
        raw = raw.replace(b"Capacity", b"Data")
    with pytest.raises(ValueError, match=failure):
        probe.run(app, raw)
    app.provider_operation_executor.execute.assert_not_called()
    assert not rows


def test_target_citations_exclude_another_chunk_on_same_page_and_rejected_claims() -> None:
    chunks = list(candidates(report(), False))
    hits = [calls.binding(c) for c in chunks[:2]]
    marker = question("500 MW").case.context_targets[0].passages[0]
    keys = [str(h.blocks[0]) for h in hits]
    ids = [str(uuid4()), str(uuid4())]
    row: audit.Row = dict(
        locators=[
            dict(block=keys[i], version=str(h.version), page=h.page, candidate=ids[i])
            for i, h in enumerate(hits)
        ],
        context=dict(
            sources=[
                dict(units=[dict(before="", text=c.source.text)], after="") for c in chunks[:2]
            ]
        ),
        members={
            key: [dict(block=key, offset=0, length=len(chunks[i].source.text))]
            for i, key in enumerate(keys)
        },
        proposal=dict(
            statements=[
                dict(
                    text=str(i),
                    evidence=[
                        dict(
                            retrieval_candidate_id=k,
                            start_character=0,
                            end_character=len(chunks[i].source.text),
                            exact_text=chunks[i].source.text,
                        )
                    ],
                )
                for i, k in enumerate(ids)
            ]
        ),
        accepted=["0"],
    )
    assert runner.check_context(row, hits, hits[1], marker) == dict(
        in_context=True, accepted=1, target_citations=0, quotes_with_marker=0
    )
    row["accepted"] = ["1"]
    assert runner.check_context(row, hits, hits[1], marker)["target_citations"] == 1
    with pytest.raises(ValueError, match="unexpected context"):
        runner.check_context(
            row, [hits[0], hits[1].model_copy(update={"digest": "0" * 64})], hits[1], marker
        )
    row["proposal"]["statements"][0]["text"] = "1"
    with pytest.raises(ValueError, match="ambiguous acceptance"):
        runner.check_context(row, hits, hits[1], marker)


def test_selected_reference_reaches_an_accepted_answer_and_must_remain_exact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, raw, rows = setup_pair(monkeypatch)
    client = app.luna_answer_generator_provider.client.with_options.return_value
    client.responses.parse.return_value.output_parsed.model_dump.return_value["id_1"] = 3
    text = "Capacity reached 500 MW."

    def answer(self: PackedReplay, svc: object, case: product.Case, expected: str) -> audit.Row:
        (selected,) = case.hits
        assert selected.grade == 3 and expected == sha256(b"{}").hexdigest()
        candidate = str(uuid4())
        block = str(selected.blocks[0])
        ref = dict(
            retrieval_candidate_id=candidate,
            start_character=0,
            end_character=len(text),
            exact_text=text,
        )
        self.budget.calls += 2
        self.budget.cost += 10
        return dict(
            layout=case.layout,
            key=case.key,
            used=1,
            cost_micro_usd=10,
            context=dict(
                question=case.question, sources=[dict(units=[dict(before="", text=text)], after="")]
            ),
            locators=[
                dict(block=block, version=str(selected.version), page=1, candidate=candidate)
            ],
            members={block: [dict(block=block, offset=0, length=len(text))]},
            proposal=dict(
                coverage_status="COMPLETE",
                rendered_text=text,
                statements=[dict(text=text, evidence=[ref])],
            ),
            accepted=[text],
        )

    monkeypatch.setattr(PackedReplay, "evaluate", answer)
    probe.run(app, raw)
    q = replace(question("500 MW"), key=probe.KEY)
    indices = dict(baseline=1, preview=1)
    result = runner.summary(rows, q, raw, indices)
    assert result["calls"] == 6 and result["booked_micro_usd"] == 26
    for name in probe.ARMS:
        assert result[name]["target_citations"] == 1 and result[name]["context_markers"] == 1
    assert text not in json.dumps(result)
    rows[3]["result"]["proposal"]["statements"][0]["evidence"][0]["exact_text"] = text.replace(
        "500", "600"
    )
    with pytest.raises(ValueError, match="inexact"):
        runner.summary(rows, q, raw, indices)


def test_neighbour_in_same_chunk_cannot_credit_the_target_block() -> None:
    chunk = next(candidates(report(), True))
    target = calls.binding(chunk)
    marker = question("500 MW").case.context_targets[0].passages[0]
    key = str(target.blocks[0])
    ref = dict(
        retrieval_candidate_id="candidate",
        start_character=0,
        end_character=len(chunk.members[0].block.text),
        exact_text=chunk.members[0].block.text,
    )
    row: audit.Row = dict(
        locators=[dict(block=key, version=str(target.version), page=1, candidate="candidate")],
        context=dict(sources=[dict(units=[dict(before="", text=chunk.source.text)], after="")]),
        members={
            key: [
                dict(block=str(m.block.id), offset=m.start, length=len(m.block.text))
                for m in chunk.members
            ]
        },
        proposal=dict(statements=[dict(text="accepted", evidence=[ref])]),
        accepted=["accepted"],
    )
    info = runner.check_context(row, [target], target, marker)
    assert info["target_citations"] == 0
    member = chunk.members[1]
    ref.update(
        start_character=member.start,
        end_character=member.start + len(member.block.text),
        exact_text=member.block.text,
    )
    info = runner.check_context(row, [target], target, marker)
    assert info["target_citations"] == info["quotes_with_marker"] == 1
    ref.update(end_character=member.start + 8, exact_text=member.block.text[:8])
    info = runner.check_context(row, [target], target, marker)
    assert info["target_citations"] == 1 and info["quotes_with_marker"] == 0
