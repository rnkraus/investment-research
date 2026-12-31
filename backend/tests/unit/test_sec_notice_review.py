"""Public and synthetic SEC notice controls. Never invoke a provider."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from investment_research.modules.processing.html_notice_review import (
    MAX_BYTES,
    Choice,
    Ranking,
    candidates,
    guarded_sections,
)
from investment_research.modules.processing.html_sections import SectionBlock
from scripts.score_sec_notices import score


def paragraph(n: int, text: str) -> SectionBlock:
    return SectionBlock(n, text, "PARAGRAPH", False)


def test_one_ordered_window_handles_all_categories_and_never_crosses_gaps() -> None:
    blocks = [
        paragraph(1, "Prior text"),
        paragraph(2, "See forward-looking information."),
        paragraph(3, "More about A+B"),
        paragraph(4, "Investor relations"),
        paragraph(6, "This must stay private"),
        paragraph(10, "mail@example.com"),
    ]
    window = candidates(blocks, ["A+B"])
    assert [row["case"] for row in json.loads(window.payload())] == [1, 2, 3, 4, 10]
    assert "private" not in repr(window)
    assert not candidates([paragraph(0, "Talk about AAB")], ["A+B"]).blocks
    assert not candidates([paragraph(0, "We expect sales growth.")], []).blocks


@pytest.mark.parametrize(
    "text",
    [
        "see forward looking statements",
        "Safe Harbour",
        "undue reliance",
        "cautionary statements",
        "Private Securities Litigation Reform Act",
        "about us",
        "About the Company",
        "company profile",
        "company overview",
        "media contacts",
        "public relations",
        "press contact",
        "For further information",
        "for more information",
        "contact information",
        "investor contact",
        "media relations",
    ],
)
def test_inline_signal(text: str) -> None:
    assert candidates([paragraph(0, f"Before {text} after")], []).blocks


@pytest.mark.parametrize("width", [20, 4000])
def test_bounded_single_window_reports_missed_candidates(width: int) -> None:
    blocks = [paragraph(i, "safe harbor ".ljust(width, "x")) for i in range(110)]
    window = candidates(blocks, [])
    assert 0 < len(window.blocks) <= 96
    assert len(window.payload().encode()) <= MAX_BYTES
    assert window.omitted_hits == 110 - len(window.blocks)


def test_invalid_or_incomplete_responses_keep_text() -> None:
    blocks = [
        paragraph(0, "safe harbor"),
        paragraph(1, "Actual results may differ."),
        paragraph(2, "News"),
    ]
    window = candidates(blocks, [])
    for ids in ((0, 1), (0, 1, 1), (0, 1, 3), (0, 1, 2)):
        answer = Ranking(choices=[Choice(case=i, rule="disclaimer") for i in ids])
        assert guarded_sections(blocks, window, answer, frozenset()) == {}
    assert guarded_sections(blocks, window, None, frozenset()) == {}
    with pytest.raises(ValidationError):
        Ranking.model_validate({"choices": [{"case": False, "rule": "about", "text": "rewrite"}]})


def test_protect_forecasts_cells_and_continuations() -> None:
    blocks = [
        paragraph(0, "Safe Harbor"),
        paragraph(1, "We expect growth."),
        paragraph(2, "We will add 2 GW."),
        SectionBlock(3, "12", "TABLE", False),
        paragraph(4, "Risk discussion"),
        SectionBlock(5, "Contact information", "PARAGRAPH", True),
    ]
    window = candidates(blocks, [])
    answer = Ranking(choices=[Choice(case=i, rule="disclaimer") for i in range(6)])
    # A proposal to remove the entire document is rejected before individual checks.
    assert guarded_sections(blocks, window, answer, frozenset()) == {}
    # The same predictions on a partial window exercise the per-block safeguards.
    extended = [*blocks, paragraph(12, "Unrelated business update")]
    assert candidates(extended, []) == window
    assert guarded_sections(extended, window, answer, frozenset()) == {0: "disclaimer"}


def test_replay_preserves_packing_barriers_and_exposes_overfiltering() -> None:
    record = {
        "layout": [
            [0, 4, 1, "PARAGRAPH", None, 0, None],
            [1, 11, 2, "PARAGRAPH", None, 0, None],
            [2, 4, 1, "PARAGRAPH", None, 0, None],
        ],
        "rows": [{"case": 1, "text": "Safe harbor"}],
        "missing": 0,
        "answer": {"labels": {"1": "disclaimer"}},
    }
    totals = score(record)
    assert totals["v4_chunks"] == 1 and totals["guarded_chunks"] == 2
    assert totals["v4_word_units"] == 4 and totals["guarded_word_units"] == 2
    assert totals["guarded_characters"] == 8
    with pytest.raises(ValueError, match="Incomplete"):
        score({**record, "answer": {"labels": {}}})


def test_optional_review_one_call_and_no_retries() -> None:
    from unittest.mock import Mock

    from investment_research.modules.processing.html_notice_review import review_sections

    review = Mock(side_effect=TimeoutError)
    assert review_sections([paragraph(0, "Business")], [], review) == {}
    review.assert_not_called()
    blocks = [
        paragraph(0, "About Example"),
        paragraph(1, "Forward-Looking Statements"),
        paragraph(2, "Media contacts"),
        paragraph(3, "Business"),
    ]
    assert review_sections(blocks, ["Example"], review) == {}
    review.assert_called_once()
    batch = review.call_args.args[0]
    assert len(batch.blocks) == 4
    answer = Ranking(
        choices=[
            Choice(case=0, rule="about"),
            Choice(case=1, rule="disclaimer"),
            Choice(case=2, rule="contact"),
            Choice(case=3, rule="keep"),
        ]
    )
    assert review_sections(blocks, ["Example"], lambda _: answer) == {
        0: "about",
        1: "disclaimer",
        2: "contact",
    }


def test_synthetic_isolated_report_replays_without_source_or_model() -> None:
    import subprocess
    import sys

    from scripts.verify_sec_notices import code

    raw = (
        b"<html><body><p>News</p><p>About NVIDIA</p><p>NVIDIA develops chips.</p>"
        b"<p>Forward-Looking Statements</p><p>Actual results may differ.</p>"
        b"<p>Investor relations</p><p>We expect growth.</p></body></html>"
    )
    report = json.loads(
        subprocess.check_output([sys.executable, "-B", "-c", code("NVDA")], input=raw, timeout=20)
    )
    assert [r["case"] for r in report["rows"]] == list(range(7))
    report["answer"] = {
        "labels": dict(
            enumerate(
                ["keep", "about", "about", "disclaimer", "disclaimer", "contact", "disclaimer"]
            )
        )
    }
    counts = score(json.loads(json.dumps(report)))
    assert counts["about_raw"] == 2 and counts["about_guarded"] == 0
    assert counts["guarded_kept"] == 3
    assert counts["guarded_chunks"] == 2
    assert counts["guarded_word_units"] == 9


def test_luna_review_budget_gate_and_single_attempt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys
    from contextlib import nullcontext
    from io import StringIO
    from unittest.mock import Mock, patch
    from uuid import uuid4

    from investment_research.bootstrap import ApiContainer
    from investment_research.infrastructure.generation.openai_luna_reranker import (
        OpenAILunaReranker,
    )
    from investment_research.modules.operations.domain import ProviderUsage
    from scripts import sec_notice_luna as pilot

    app = Mock(spec=ApiContainer)
    app.identity_context_provider.resolve.return_value.workspace_id = uuid4()
    luna = app.retrieve_research_service._luna_reranker
    luna.model = "gpt-6-luna"
    client = Mock()
    luna.provider = OpenAILunaReranker(client=client, model="gpt-6-luna")
    record = (
        json.dumps(
            {
                "digest": "1" * 64,
                "input": {"blocks": [{"case": 42, "type": "PARAGRAPH", "text": "Media contacts"}]},
            }
        )
        + "\n"
    )
    monkeypatch.setattr(sys, "stdin", StringIO(record))
    luna.cost_policy.cost_for.return_value = pilot.LIMIT + 1
    pilot.run(app)
    assert "BUDGET_STOP" in capsys.readouterr().out
    luna.executor.execute.assert_not_called()
    monkeypatch.setattr(sys, "stdin", StringIO(record))
    luna.cost_policy.cost_for.side_effect = [500, 40]
    answer = Ranking(choices=[Choice(case=42, rule="contact")])
    luna.executor.execute.return_value = (answer, ProviderUsage(input_units=100, output_units=10))
    app.session_factory.begin.return_value = nullcontext(Mock())
    with patch.object(pilot, "SqlAlchemyResearchRepository"):
        pilot.run(app)
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["labels"] == {"42": "contact"}
    luna.executor.execute.assert_called_once()
    client.with_options.return_value.responses.parse.return_value = Mock(
        status="completed", output_parsed=answer, usage=Mock(input_tokens=100, output_tokens=10)
    )
    pilot.judge(luna.provider, "[]")
    client.with_options.assert_called_once_with(max_retries=0)
    assert client.with_options.return_value.responses.parse.call_args.kwargs["store"] is False


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("The company changed its definition of Adjusted EBITDA.", "disclaimer"),
        ("Forward-looking statements and use of non-GAAP measures", "disclaimer"),
        ("Free cash flow measures have limitations.", "disclaimer"),
        (
            "We provided guidance in February. These forward-looking statements involve risks.",
            "disclaimer",
        ),
        ("•Market demand for chips can differ from forecasts.", "disclaimer"),
        ("Our Dallas facility opened in March.", "contact"),
        ("For more information, our new plant opened in March.", "contact"),
        ("Investor relations moved to Dallas.", "contact"),
        ("123456789", "contact"),
        ("Our financial focus is on long-term growth.", "about"),
        ("We deliver computing services to global customers.", "about"),
    ],
)
def test_review_does_not_hide_substantive_neighbor(text: str, label: str) -> None:
    from investment_research.modules.processing.html_notice_review import review_sections

    blocks = [
        paragraph(0, "Forward-Looking Statements"),
        paragraph(1, text),
        paragraph(2, "Business"),
    ]
    answer = Ranking.model_validate(
        {
            "choices": [
                {"case": 0, "rule": "disclaimer"},
                {"case": 1, "rule": label},
                {"case": 2, "rule": "keep"},
            ]
        }
    )
    assert review_sections(blocks, [], lambda _: answer) == {0: "disclaimer"}


def test_holdout_binds_metadata_prompt_and_caps_without_provider() -> None:

    from scripts import sec_notice_luna, verify_sec_notices
    from scripts.sec_corpus_fetch import HOLDOUT, HOLDOUT_FILES

    assert len(set(HOLDOUT)) * 2 == HOLDOUT_FILES == 20
    assert sec_notice_luna.LIMIT == 100_000
    script = verify_sec_notices.api_script()
    compile(script, "<holdout>", "exec")
    from investment_research.infrastructure.generation.sec_notice import PROMPT

    prompt = PROMPT
    assert repr(prompt) in script
    report = {
        "layout": [[5, 11, 2, "PARAGRAPH", None, 0, "disclaimer"]],
        "rows": [{"case": 5, "text": "Safe harbor"}],
    }
    assert verify_sec_notices.metadata("CAT", "8-K", "EX-99.1", report) == {
        "ticker": "CAT",
        "company_aliases": ["Caterpillar"],
        "filing_type": "8-K",
        "document_type": "EX-99.1",
        "published_block_count": 1,
        "blocks": [{"case": 5, "type": "PARAGRAPH", "text": "Safe harbor"}],
    }


def test_holdout_compose_fallback_and_empty_start_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts import verify_sec_notices as pilot

    runner = Mock(side_effect=[Mock(returncode=1), Mock(returncode=0), Mock(returncode=0)])
    monkeypatch.setattr("subprocess.run", runner)
    assert pilot.transfer_preflight()[0] == "docker-compose"
    assert runner.call_args_list[0].args[0] == ["docker", "compose", "version"]
    assert runner.call_args_list[1].args[0] == ["docker-compose", "version"]
    assert all("run" not in call.args[0] for call in runner.call_args_list)
    (tmp_path / "collection.started").touch()
    pilot.reserve_holdout(tmp_path, recover=True)
    with pytest.raises(SystemExit):
        pilot.reserve_holdout(tmp_path, recover=True)


def test_holdout_never_restarts_partial_collection(tmp_path: Path) -> None:
    from scripts import verify_sec_notices as pilot

    pilot.reserve_holdout(tmp_path / "sample", recover=False)
    (tmp_path / "sample" / "manifest.json").touch()
    for recover in (True, False):
        with pytest.raises(SystemExit):
            pilot.reserve_holdout(tmp_path / "sample", recover=recover)


def test_worker_notice_payload_and_ledger_owner() -> None:
    from unittest.mock import Mock
    from uuid import uuid4

    from investment_research.infrastructure.generation.sec_notice import (
        PROMPT,
        AccountedNoticeReview,
    )
    from investment_research.modules.identity.domain import WorkspaceContext
    from investment_research.modules.operations.domain import ProviderOperationKind
    from investment_research.modules.processing.html_notice_review import NoticeMetadata

    client, executor, check_source = Mock(), Mock(), Mock()
    api = client.with_options.return_value.responses.parse
    answer = Ranking(choices=[Choice(case=42, rule="disclaimer")])
    api.return_value = Mock(
        status="completed", output_parsed=answer, usage=Mock(input_tokens=400, output_tokens=20)
    )
    executor.execute.side_effect = lambda ctx, attempt, call, *rest: call()
    metadata = NoticeMetadata("8-K", "EX-99.1", 1, "CAT", ("Caterpillar",))
    window = candidates([paragraph(42, "Forward-Looking Statements")], [])
    ctx = WorkspaceContext(user_id=uuid4(), workspace_id=uuid4())
    run = uuid4()
    review = AccountedNoticeReview(client, executor)
    assert review(ctx, run, metadata, window, check_source) == answer
    attempt = executor.execute.call_args.args[1]
    assert attempt.operation == ProviderOperationKind.SEC_NOTICE_REVIEW
    assert attempt.processing_run_id == run and attempt.research_request_id is None
    assert attempt.cost_policy.cost_for(attempt.maximum_usage) < 10000
    check_source.assert_called_once()
    client.with_options.assert_called_once_with(max_retries=0)
    options = api.call_args.kwargs
    assert options["model"] == "gpt-6-luna" and options["instructions"] == PROMPT
    assert not options["store"] and not options["tools"]
    assert json.loads(options["input"])["blocks"] == [
        dict(case=42, type="PARAGRAPH", text="Forward-Looking Statements")
    ]
    check_source.side_effect = ValueError
    with pytest.raises(ValueError):
        review(ctx, run, metadata, window, check_source)
    api.assert_called_once()


def test_notice_activation_is_scoped_to_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    from investment_research.settings import load_worker_settings

    monkeypatch.setenv("INVESTMENT_RESEARCH_OPENAI_SEC_NOTICE_API_KEY", "synthetic")
    monkeypatch.setenv("INVESTMENT_RESEARCH_SEC_MODE", "off")
    assert load_worker_settings(env_file=None).sec_notice_key is None
    monkeypatch.setenv("INVESTMENT_RESEARCH_SEC_MODE", "browse")
    monkeypatch.setenv("INVESTMENT_RESEARCH_SEC_NOTICE_REVIEW", "luna")
    with pytest.raises(ValueError, match="requires local HTML"):
        load_worker_settings(env_file=None)


def test_notice_live_probe_only_after_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    from io import BytesIO
    from unittest.mock import MagicMock, Mock

    from scripts.verify_sec_html_import import notice_acceptance

    ledger = MagicMock()
    ledger.__enter__.return_value = ledger
    ledger.stdout = BytesIO(b"")
    ledger.stdin = Mock()
    ledger.wait.return_value = 0
    run = Mock()
    monkeypatch.setattr("subprocess.Popen", Mock(return_value=ledger))
    monkeypatch.setattr("subprocess.run", run)
    with pytest.raises(RuntimeError, match="No acceptance reservation"):
        notice_acceptance(["synthetic"], {}, b"{}")
    run.assert_not_called()
    ledger.stdout = BytesIO(b"RESERVED\n")
    run.return_value.stdout = b'{"failure":"ValueError","lines":[212],"text":"private"}\n'
    with pytest.raises(RuntimeError, match="probe lines 212") as failure:
        notice_acceptance(["synthetic"], {}, b"{}")
    assert "private" not in str(failure.value)
    run.reset_mock()
    ledger.stdout = BytesIO(b"RESERVED\n144\n")
    run.return_value.stdout = (
        b'{"notice_usage":{"input_units":1000,"output_units":88}}\n'
        b'{"blocks":10,"chunks":3,"withheld":0,"purged":true}\n'
    )
    notice_acceptance(["synthetic"], {}, b"{}")
    run.assert_called_once()
    assert json.loads(ledger.stdin.write.call_args.args[0]) == {
        "input_units": 1000,
        "output_units": 88,
    }


def test_notice_activation_rejects_non_local_or_shared_secret() -> None:
    from investment_research.settings import WorkerSettings

    with pytest.raises(ValueError, match="dedicated worker secret"):
        WorkerSettings.model_validate({"sec_notice_key": "synthetic"})
    values = dict(
        environment="development",
        runtime_location="container",
        processing_profile="m1",
        parser_endpoint_url="http://parser:8100",
        sec_category="earnings_brief",
        sec=dict(
            mode="local_html", review_notices=True, client=dict(contact_email="test@example.com")
        ),
        provider_monthly_budget_micro_usd=10000,
        indexing_providers=dict(
            embedding=dict(api_key="document-only"),
            pinecone=dict(api_key="test-key", index_host="synthetic-index.example.svc.pinecone.io"),
        ),
    )
    with pytest.raises(ValueError, match="dedicated worker secret"):
        WorkerSettings.model_validate(values)
    with pytest.raises(ValueError, match="shared SEC notice secret"):
        WorkerSettings.model_validate(dict(values, sec_notice_key="document-only"))
    worker = WorkerSettings.model_validate(dict(values, sec_notice_key="notice-only"))
    assert worker.sec and worker.sec.review_notices
    assert "notice-only" not in repr(worker) and "sec_notice_key" not in worker.model_dump()


def test_metadata_is_counted_before_selecting_whole_blocks() -> None:
    from investment_research.modules.processing.html_notice_review import NoticeMetadata

    blocks = [paragraph(i, "Forward-looking statements. " + "a" * 3930) for i in range(12)]
    meta = NoticeMetadata("10-Q", "10-Q", 12, "ABC", ("Aé",))
    window = candidates(blocks, [], metadata=meta)
    assert len(window.blocks) == 11 and window.omitted_hits == 1
    assert len(meta.payload(window).encode()) <= MAX_BYTES


def test_contact_requires_own_signal() -> None:
    blocks = [
        paragraph(i, text)
        for i, text in enumerate(
            [
                "Investor Relations",
                "Our Dallas facility opened in March.",
                "Media: media@example.com",
                "+1 (800) 555-1234",
                "News",
            ]
        )
    ]
    answer = Ranking(
        choices=[Choice(case=i, rule="contact" if i < 4 else "keep") for i in range(5)]
    )
    assert guarded_sections(blocks, candidates(blocks, []), answer, frozenset()) == {
        0: "contact",
        2: "contact",
        3: "contact",
    }
