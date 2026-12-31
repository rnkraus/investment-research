"""Offline vectors only. No database or provider calls."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest

from investment_research.bootstrap import WorkerContainer
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_MODEL,
    EmbeddingRequest,
    EmbeddingResult,
    EmbeddingVector,
)
from scripts import compare_pdf_dense as dense
from scripts import pdf_embedding_probe as probe
from scripts.compare_pdf_chunking import candidates
from scripts.pdf_comparison_corpus import SCOPE
from tests.unit.test_compare_pdf_chunking import question, report


def response(request: EmbeddingRequest) -> EmbeddingResult:
    return EmbeddingResult(
        vectors=tuple(
            EmbeddingVector(
                input_id=i.input_id,
                embedding_config_version=probe.PROFILE,
                values=((1.0, 0.0) if "Capacity" in i.text else (0.0, 1.0)) + (0.0,) * 1534,
            )
            for i in request.inputs
        ),
        usage=ProviderUsage(input_units=1, output_units=0),
    )


def test_preview_deduplicates_before_billing_and_requires_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = report()
    layouts = list(candidates(doc, False)), list(candidates(doc, True))
    q = question("500 MW")
    with patch.object(dense, "channel") as channel:
        result = dense.compare_dense(layouts, [q], live=False)
        assert result["unique_inputs"] == 5 and result["batches"] == 2
        assert result["provider_cost_micro_usd"] == 0 and "Capacity" not in json.dumps(result)
        monkeypatch.setenv("CI", "1")
        with pytest.raises(ValueError, match="live gate"):
            dense.compare_dense(layouts, [q], live=True)
        monkeypatch.delenv("CI")
        monkeypatch.setattr(probe, "CAP", 1)
        with pytest.raises(ValueError, match="live gate"):
            dense.compare_dense(layouts, [q], live=True)
        channel.assert_not_called()


@pytest.mark.parametrize("cache_enabled", [False, True])
def test_paired_cosine_uses_same_query_once_and_replays_both_layouts(
    cache_enabled: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CI", raising=False)
    doc = report()
    layouts = list(candidates(doc, False)), list(candidates(doc, True))
    calls = []

    @contextmanager
    def fake(
        service: str, allowance: int, hybrid: bool, pdf_only: bool, *, document_cache: bool = False
    ) -> Iterator[dense.Channel]:
        assert document_cache == (cache_enabled and service == "worker")
        assert not hybrid and not pdf_only

        def send(owner: UUID | None, request: EmbeddingRequest) -> EmbeddingResult:
            assert (service == "api") == (owner is None)
            assert allowance == probe.PRICE.cost_for(probe.maximum(request))
            calls.append((service, len(request.inputs)))
            return response(request)

        yield send

    with patch.object(dense, "channel", fake):
        result = dense.compare_dense(
            layouts, [question("500 MW")], live=True, document_cache=cache_enabled
        )
    assert calls == [("api", 1), ("worker", 4)]
    assert result["provider_cost_micro_usd"] == 2
    for name in ("baseline", "preview"):
        stats = result[name]
        assert isinstance(stats, dict) and "MRR=1.0000" in stats["direct"][0]
        assert stats["citation_units_replayed"] == 3
    assert "Capacity" not in json.dumps(result)


def test_cache_requires_current_database_before_worker_signals_readiness() -> None:
    worker = MagicMock(spec=WorkerContainer)
    with (
        patch(
            "investment_research.infrastructure.health.PostgreSQLReadinessProbe.is_ready",
            return_value=False,
        ),
        pytest.raises(ValueError, match="cache_schema"),
    ):
        probe.run(worker, document_cache=True)
    worker.provider_operation_executor.execute.assert_not_called()
    worker.embedding_provider.embed.assert_not_called()


def test_order_norm_and_batch_limits() -> None:
    assert dense.rank([(1.0, 0.0)], [(0.0, 1.0), (1.0, 0.0), (1.0, 0.0)])[0][0] == [1, 2, 0]
    assert dense.unit((0.0, 2.0)) == (0.0, 1.0)
    with pytest.raises(ValueError):
        dense.unit((0.0, 0.0))
    requests = dense.batches({uuid4(): {str(i): uuid4() for i in range(17)}})
    assert [len(req.inputs) for _, req in requests] == [16, 1]
    assert dense.estimate(requests) == 2
    requests = dense.batches({uuid4(): {str(i) * 4000: uuid4() for i in range(9)}})
    assert [len(req.inputs) for _, req in requests] == [8, 1]


def test_container_rejects_repeated_run_or_overspend_before_provider() -> None:
    worker = MagicMock(spec=WorkerContainer)
    worker.settings.environment = "development"
    worker.settings.runtime_location = "container"
    provider = worker.embedding_provider
    provider.embedding_config_version = probe.PROFILE
    provider.model = M1_EMBEDDING_MODEL
    provider.client.max_retries = 0
    worker.identity_context_provider.resolve.return_value.workspace_id = uuid4()
    db = worker.database_engine.connect.return_value.__enter__.return_value
    db.scalar.side_effect = [True, uuid4()]
    with pytest.raises(ValueError, match="duplicate"):
        probe.run(worker)
    db.scalar.side_effect = [True, None, True]
    owner = uuid4()
    request = dense.batches({owner: {"x" * 100: uuid4()}})[0][1]
    with (
        patch("sys.stdin", StringIO(f"1\n{owner} {request.model_dump_json()}\n")),
        pytest.raises(ValueError, match="cap"),
    ):
        probe.run(worker)
    worker.provider_operation_executor.execute.assert_not_called()
    provider.embed.assert_not_called()


def test_html_worker_probe_requires_same_sec_options_as_worker() -> None:
    settings = MagicMock()
    settings.sec.mode = "local_html_chat"
    settings.sec.permits_html.return_value = True
    settings.sec_category = "earnings_brief"
    settings.max_parser_request_bytes = 4096
    with (
        patch("sys.argv", ["-c", "--worker"]),
        patch("sys.stdin", StringIO()),
        patch("sys.stdout", StringIO()),
        patch.dict("os.environ", {"CI": ""}),
        patch.object(probe, "load_worker_settings", return_value=settings),
        patch.object(probe, "build_worker_container") as build,
        patch.object(probe, "run"),
    ):
        probe.main()
    options = build.call_args.kwargs["sec"]
    assert options.client == settings.sec.client
    assert options.category.value == "earnings_brief"
    assert options.upload_limit == 4096


def test_diagnostic_only_checks_scoped_costs_and_startup() -> None:
    import subprocess

    with (
        patch.object(dense, "running_container", return_value="a" * 64),
        patch.object(dense, "_execute", return_value=b'{"reservations":0}') as read,
        patch.object(
            subprocess,
            "run",
            side_effect=[
                subprocess.CompletedProcess([], 0, dense.ready("api").encode()),
                subprocess.CompletedProcess([], 1, b"STOP sensitive provider response"),
            ],
        ) as boot,
        patch.object(dense, "read_archive") as archive,
        patch.object(dense, "channel") as channel,
    ):
        result = dense.diagnose()
    assert result == {
        "accounting": {"reservations": 0},
        "checks": {"api": "ready", "worker": "unexpected_response"},
        "live": False,
    }
    sql = read.call_args.args[0]
    assert "BEGIN READ ONLY" in sql and "ROLLBACK" in sql and str(SCOPE) in sql
    assert all(c.args[0][-1] == "--check" and c.kwargs["input"] == b"" for c in boot.call_args_list)
    channel.assert_not_called()
    archive.assert_not_called()
    assert dense.reason("STOP duplicate") == "duplicate"


def test_diagnostic_reports_failure_before_handshake_without_leaking_stderr() -> None:
    import subprocess

    with (
        patch.object(dense, "running_container", return_value="a" * 64),
        patch.object(dense, "_execute", return_value=b'{"reservations":0}'),
        patch.object(
            subprocess,
            "run",
            side_effect=[
                subprocess.CompletedProcess([], 1, b"", b"ModuleNotFoundError: private value"),
                subprocess.CompletedProcess(
                    [], 127, b"", b"executable file not found: private value"
                ),
            ],
        ),
    ):
        result = dense.diagnose()
    assert result["checks"] == {"api": "missing_module", "worker": "missing_executable"}
    assert "private" not in json.dumps(result)


def test_container_lookup_rejects_missing_or_ambiguous_services() -> None:
    import subprocess

    for output in (b"", b"bad id", b"e" * 64 + b"\n" + b"b" * 64):
        with (
            patch.object(
                subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)
            ),
            pytest.raises(dense.TrialStoppedError),
        ):
            dense.command("worker")
    with patch.object(
        subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"e" * 64 + b"\n")
    ):
        cmd = dense.command("api")
    assert cmd[:7] == ["docker", "exec", "-i", "e" * 64, "/app/.venv/bin/python", "-u", "-c"]
    assert cmd[-1] == "--api"
    compile(cmd[-2], "probe", "exec")


def test_probe_imports_with_pre_catalog_worker_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy
    from pathlib import Path

    from investment_research.modules.search import contracts

    # Containers built before A.7 expose the model only on the provider adapter.
    monkeypatch.delattr(contracts, "M1_EMBEDDING_MODEL", raising=False)
    symbols = runpy.run_path(str(Path(probe.__file__)))
    assert symbols["OPENAI_EMBEDDING_MODEL"] == M1_EMBEDDING_MODEL
