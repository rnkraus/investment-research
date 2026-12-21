"""Offline controls for the pinned SEC reference transfer."""

from dataclasses import replace

import pytest

from scripts import sec_import_probe as offline
from scripts import sec_structure_fetch as fetcher
from tests.unit.test_sec_transfer_probe import BODY, HtmlEdgar, simulate


@pytest.mark.parametrize("sequence", [1, 2])
def test_exact_selection_only(monkeypatch: pytest.MonkeyPatch, sequence: int) -> None:
    edgar = HtmlEdgar()
    scenario = simulate(monkeypatch, edgar)
    monkeypatch.setattr(fetcher, "monotonic", lambda: scenario.now)
    case = replace(fetcher.TARGETS["NVDA-10-Q"][0], cik=offline.CIK, preferred=offline.ACCESSION)
    output = fetcher.fetch(offline.CLIENT, scenario.redis, case, sequence)
    if sequence == 1:
        assert output == len(BODY).to_bytes(4) + BODY
    else:
        assert output is None
    assert edgar.calls[offline.HTML] == int(sequence == 1)
    edgar.verify_closed()


def test_oversized_document_stops_before_transfer(monkeypatch: pytest.MonkeyPatch) -> None:
    edgar = HtmlEdgar()
    scenario = simulate(monkeypatch, edgar)
    monkeypatch.setattr(fetcher, "monotonic", lambda: scenario.now)
    monkeypatch.setattr(fetcher, "MAX_HTML", len(BODY) - 1)
    case = replace(fetcher.TARGETS["NVDA-10-Q"][0], cik=offline.CIK, preferred=offline.ACCESSION)
    assert fetcher.fetch(offline.CLIENT, scenario.redis, case, 1) is None
    assert edgar.calls[offline.HTML] == 0
    edgar.verify_closed()
