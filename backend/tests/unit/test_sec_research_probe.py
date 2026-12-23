"""Synthetic checks of the local replay gate. CI never needs the SEC originals."""

from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest

from investment_research.modules.identity.domain import WorkspaceContext
from scripts.sec_research_probe import REFERENCES, Measurement, Reference, accepted, replay, topic
from scripts.verify_sec_html_import import verify
from tests.unit.test_sec_html_chunking import SCOPE, make
from tests.unit.test_sec_member_citations import candidate


def test_replay_checks_repeated_unicode_and_cell_separators() -> None:
    context = WorkspaceContext(workspace_id=SCOPE, user_id=uuid4())
    for column in (0, 1):
        bound = candidate(
            make(0, "📊 Profit.", column=column), make(1, "📊 Profit.", column=column * 2)
        )
        assert replay(context, bound) == 2


def test_reference_pins_one_ordinal_and_the_whole_unicode_block() -> None:
    text = "📊 Annual meeting."
    a, b = make(0, text).block, make(1, text).block
    reference = Reference("annual meeting", 1, sha256(text.encode()).hexdigest())
    assert reference.identify([a, b]) == b.id
    with pytest.raises(ValueError, match="block changed"):
        reference.identify([a, make(1, text + " More.").block])
    for invalid in ([a], [b, b]):
        with pytest.raises(ValueError):
            reference.identify(invalid)


def test_frozen_quality_thresholds_and_mandatory_controls() -> None:
    rows = [Measurement(i, 5, 1, 2, 0, 2, 1, False) for i in range(1, 25)]
    rows[0] = Measurement(1, 1, 3773 - 23, 50219 - 46, 96, 51000, 50219 - 46 - (3773 - 23), True)
    assert [topic(i) for i in (1, 5, 7)] == ["data center", "ai cloud", "arr"]
    assert accepted(rows)
    assert accepted(rows, labelled=True)
    assert set(REFERENCES) == {3, 8, 11, 13, 15}
    for position in REFERENCES:
        assert topic(position) == "exhibit"
        missed = [replace(r, rank=None) if r.position == position else r for r in rows]
        assert accepted(missed)
        assert not accepted(missed, labelled=True)
    assert not accepted(rows[:-1])
    assert not accepted(rows[::-1])
    for invalid in (
        replace(rows[0], members=0),
        replace(rows[0], withheld=0),
        replace(rows[0], units=0),
        replace(rows[0], boundaries=0),
        replace(rows[0], chunks=0),
        replace(rows[0], rank=6),
        replace(rows[0], rank=0),
    ):
        assert not accepted([invalid, *rows[1:]])
    for control in (1, 5, 7):
        assert not accepted([replace(r, rank=None) if r.position == control else r for r in rows])
    for missing in (1, 2, 3):
        rows[-missing] = replace(rows[-missing], rank=None, plural_rank=1, lexical_hits=5)
        assert accepted(rows) == (missing <= 2)


def test_research_never_starts_live_or_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SystemExit, match="disabled in CI"):
        verify(False, research=True)
    with pytest.raises(SystemExit, match="disabled in CI"):
        verify(False, references=True)
    monkeypatch.delenv("CI")
    with pytest.raises(ValueError, match="Offline corpus only"):
        verify(True, research=True)
    with pytest.raises(ValueError, match="Offline corpus only"):
        verify(True, references=True)
    with pytest.raises(ValueError, match="Choose one"):
        verify(False, research=True, references=True)


def test_v4_replay_has_distinct_frozen_counts() -> None:
    rows = [Measurement(i, 3, 1, 2, 0, 2, 1, False) for i in range(1, 25)]
    rows[0] = Measurement(1, 1, 3784 - 23, 50193 - 46, 114, 51000, 50193 - 46 - 3784 + 23, True)
    assert accepted(rows, current=True, labelled=True)
    assert not accepted(rows)
    assert not accepted([replace(rows[0], withheld=113), *rows[1:]], current=True)
    assert not accepted([replace(rows[0], rank=None), *rows[1:]], current=True)


def test_replay_compares_warning_status_with_the_matching_extraction_version() -> None:
    from investment_research.modules.sec.html_extraction import PARSER
    from scripts.sec_html_import_probe import check_replay_status

    old = "sec-text-v3.5/selectolax-1.0.2"
    warned = "SUCCESS_WITH_WARNINGS"
    check_replay_status(old, "SUCCESS", warned, warned)
    check_replay_status(PARSER, warned, warned, warned)
    for parser, expected, actual, replayed in [
        (PARSER, "SUCCESS", warned, warned),
        (old, "SUCCESS", warned, "SUCCESS"),
        (old, "SUCCESS", "REVIEW_REQUIRED", "REVIEW_REQUIRED"),
        (old, "REVIEW_REQUIRED", "SUCCESS", "SUCCESS"),
        ("unknown", "SUCCESS", warned, warned),
    ]:
        with pytest.raises(AssertionError):
            check_replay_status(parser, expected, actual, replayed)
