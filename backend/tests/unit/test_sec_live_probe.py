"""The live probe itself is exercised with synthetic transport and Redis only."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from redis.exceptions import RedisError

from investment_research.infrastructure import sec
from investment_research.modules.sec.filing_index import filing_index_path
from investment_research.settings_models import SecClientSettings
from scripts import verify_sec_live as live
from tests.unit.test_sec_filing_index import FIRST, ROOT, SECOND, index, row
from tests.unit.test_sec_history import columns, connection
from tests.unit.test_sec_http import CONTACT, DIRECTORY, respond
from tests.unit.test_sec_retries import Scenario, reply


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = Scenario(monkeypatch)
    monkeypatch.setattr(live, "monotonic", lambda: scenario.now)
    cache: dict[str, bytes] = {}

    def store(key: str, ttl: int, raw: bytes) -> None:
        assert key.startswith("sec-probe:")
        cache[key] = raw

    def unlink(*keys: str) -> None:
        for key in keys:
            assert key.startswith("sec-probe:")
            cache.pop(key, None)

    scenario.redis.getrange.side_effect = lambda key, start, end: cache.get(key, b"")[
        start : end + 1
    ]
    scenario.redis.setex.side_effect = store
    scenario.redis.strlen.side_effect = lambda key: len(cache.get(key, b""))
    scenario.redis.unlink.side_effect = unlink
    return scenario


def probe(case: Scenario, tmp_path: Path) -> live.Probe:
    return live.Probe(SecClientSettings(contact_email=CONTACT), case.redis, tmp_path)


def test_no_implicit_or_ci_network(monkeypatch: pytest.MonkeyPatch, case: Scenario) -> None:
    with pytest.raises(SystemExit):
        live.main([])
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SystemExit):
        live.main(["--live"])
    case.factory.assert_not_called()


def test_full_synthetic_run(case: Scenario, tmp_path: Path) -> None:
    directory = {
        **DIRECTORY,
        "data": [[int(cik), symbol, symbol, "X"] for symbol, cik in live.ISSUERS.items()],
    }
    responses = [connection(directory)]
    for symbol, cik in live.ISSUERS.items():
        recent = {**columns(1), "form": ["10-Q"]}
        files = []
        if symbol == "JPM":
            files = [
                {
                    "name": f"CIK{cik}-submissions-{n:03d}.json",
                    "filingCount": 1,
                    "filingFrom": "2024-03-01",
                    "filingTo": "2024-03-01",
                }
                for n in (1, 2)
            ]
        if symbol == "NVDA":
            recent = {
                "form": ["10-Q", "10-K", "8-K"],
                "primaryDocument": ["report.htm"] * 3,
                "filingDate": ["2024-03-01"] * 3,
                "accessionNumber": [f"0000000077-24-{i:06d}" for i in range(1, 4)],
            }
        if symbol == "ASML":
            recent["form"] = ["20-F"]
        responses.append(
            connection({"cik": int(cik), "filings": {"recent": recent, "files": files}})
        )
        responses.extend(connection(columns(i)) for i in range(2, 2 + len(files)))
        if symbol in live.CONTROLS:
            control = live.CONTROLS[symbol]
            assert control.primary_document is not None
            root = filing_index_path(control).rsplit("/", 1)[0] + "/"
            body = index(row(1, control.primary_document, control.form), FIRST, SECOND)
            responses.append(html(body, root))
            if symbol == "ES":
                responses.append(html(body, root.replace("/72741/", "/23426/")))
        if symbol in ("ASML", "NVDA", "IREN"):
            forms = recent["form"]
            assert isinstance(forms, list)
            for i, form in enumerate(forms, 1):
                responses.append(
                    html(
                        index(row(1, "report.htm", form)),
                        f"/Archives/edgar/data/{int(cik)}/000000007724{i:06d}/",
                    )
                )
    case.factory.side_effect = responses
    case.reserve.side_effect = [121] + [0] * len(responses)
    run = probe(case, tmp_path)
    assert run.run() == 0
    assert run.results[0].wait_ms == 121
    assert run.requests == case.factory.call_count == len(responses) == 18
    assert sum(r.cache == "hit" for r in run.results) == 9
    assert all(r.requests == 1 and r.body_bytes > 0 for r in run.results)
    assert all(c.args[2] == sec._ADMISSION_KEY for c in case.reserve.call_args_list)
    assert len(list(run.output.glob("*.bin"))) == 18
    assert {r.case for r in run.results if r.cache == "not_applicable"} == {
        "NVDA-10-Q",
        "NVDA-10-K",
        "NVDA-8-K",
        "ASML-20-F",
        "IREN-10-Q",
        "NBIS-6-K",
        "ASML-6-K",
        "ES-10-K",
        "CLP-10-K",
    }
    assert CONTACT not in (run.output / "report.json").read_text()
    assert set(case.redis.unlink.call_args.args) == run.keys


def html(body: bytes, root: str = ROOT) -> Mock:
    conn = Mock()
    respond(conn, body.replace(ROOT.encode(), root.encode()), b"Content-Type: text/html\r\n")
    return conn


def test_directory_failure_does_not_block_independent_cases(
    case: Scenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "ISSUERS", {"NBIS": live.ISSUERS["NBIS"]})
    control = live.CONTROLS["NBIS"]
    assert control.primary_document is not None
    body = index(row(1, control.primary_document, "6-K"), FIRST, SECOND)
    case.factory.side_effect = [
        connection({}),
        connection({}),
        html(body, filing_index_path(control).rsplit("/", 1)[0] + "/"),
    ]
    run = probe(case, tmp_path)
    assert run.run() == 1
    assert [r.status for r in run.results] == ["failed", "failed", "ok"]
    assert (run.output / "directory.bin").read_bytes() == b"{}"


@pytest.mark.parametrize("status", [403, 429])
def test_stop_on_denial(case: Scenario, tmp_path: Path, status: int) -> None:
    case.factory.return_value = reply(status)
    run = probe(case, tmp_path)
    assert run.run() == 2
    assert run.requests == 1
    assert not list(run.output.glob("*.bin"))
    if status == 429:
        assert case.extend.call_args.args[1:] == (1, sec._ADMISSION_KEY, "600000")


def test_budget_includes_retries(
    case: Scenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "MAX_REQUESTS", 1)
    case.factory.return_value = reply(503)
    run = probe(case, tmp_path)
    assert run.run() == 2
    assert run.requests == case.factory.call_count == 1
    assert run.results[0].wait_ms == 1000


def test_redis_outage_stops_before_https(case: Scenario, tmp_path: Path) -> None:
    case.reserve.side_effect = RedisError()
    case.redis.unlink.side_effect = RedisError()
    run = probe(case, tmp_path)
    assert run.run() == 2
    assert json.loads((run.output / "report.json").read_text())["stopped"]
    case.factory.assert_not_called()


def test_contact_not_recorded(
    case: Scenario, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case.factory.return_value = connection({"contact": CONTACT})
    run = probe(case, tmp_path)
    assert run.run() == 2
    assert not list(run.output.glob("*.bin"))
    assert CONTACT not in capsys.readouterr().out
    assert CONTACT not in (run.output / "report.json").read_text()


def test_no_refetch_for_cache_miss(
    case: Scenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "ISSUERS", {})
    case.redis.setex.side_effect = RedisError()
    case.factory.return_value = connection(DIRECTORY)
    run = probe(case, tmp_path)
    assert run.run() == 0
    assert run.results[0].cache == "miss"
    assert run.results[0].status == "warning"
    case.factory.assert_called_once()


def test_deadline_blocks_new_attempt(case: Scenario, tmp_path: Path) -> None:
    run = probe(case, tmp_path)
    case.now = live.MAX_SECONDS
    assert run.run() == 2
    case.factory.assert_not_called()
