"""Check the table search trial with synthetic pages. No local documents needed."""

import json
from math import log
from pathlib import Path
from typing import Any

import pytest

from scripts import pdf_table_search_trial as trial

FILE = "Halden-FY2031-Q2-Earnings-Release.pdf"
OTHER = "Brisk-FY2031-Q2-Earnings-Release.pdf"
TABLE = "Three Months Ended June 30, 2031\nGross sales 910 820\nOperating costs 432 401"


def test_words_are_stemmed_and_stop_words_of_a_question_are_dropped() -> None:
    assert trial.stems(["Total orders", "order"])["order"] == {0, 1}
    assert trial.question_words(["What were the total orders?"]) == [{"total", "order"}]


def test_added_words_count_their_share_and_do_not_change_rarity() -> None:
    texts = {"order": {0}, "margin": {1, 2}}
    added = {"order": {0, 1}, "halden": {2}}
    everything = {0, 1, 2}

    assert trial.ranked(texts, added, 0.5, ["order"], everything, 5) == [0, 1]
    assert trial.ranked(texts, added, 0.0, ["order"], everything, 5) == [0]
    assert trial.ranked(texts, added, 0.5, ["order"], {1, 2}, 5) == [1]
    # "halden" stands in no text and is therefore as rare as possible, but counts half.
    assert log(1 + 3.5 / 0.5) / 2 > log(1 + 1.5 / 2.5)
    assert trial.ranked(texts, added, 0.5, ["halden", "margin"], everything, 5) == [2, 1]


def test_contexts_follow_the_chunks_of_each_file() -> None:
    chunks = [
        trial.Chunk(FILE, 1, TABLE),
        trial.Chunk(FILE, 2, "Net other items 12 35"),
        trial.Chunk(OTHER, 1, "Net other items 12 35"),
    ]
    assert trial.chunk_contexts(chunks, "text") == ["", "", ""]
    name = "Halden FY2031 Q2 Earnings Release"
    titles = [name, name, "Brisk FY2031 Q2 Earnings Release"]
    assert trial.chunk_contexts(chunks, "title") == titles
    first, second, third = trial.chunk_contexts(chunks, "title and heading")
    assert (first, third) == (titles[0], titles[2])
    assert second == f"{name}\nThree Months Ended June 30, 2031"


def test_a_question_counts_only_if_every_part_is_found() -> None:
    chunks = [trial.Chunk(FILE, 1, TABLE), trial.Chunk(OTHER, 1, "Margins improved.")]
    sales = trial.contains("Halden", trial.row_text("Gross sales 910 820"))
    margins = trial.shows(OTHER, [1], "marginsimproved")
    questions = [
        trial.Question("table", "a", "What were the gross sales?", (sales,)),
        trial.Question("table", "b", "What were the gross sales?", (sales, margins)),
    ]
    texts = trial.stems(chunk.text for chunk in chunks)

    found = trial.search(chunks, texts, {}, 0.0, questions)

    assert [
        trial.complete(chunks, hits, question)
        for question, hits in zip(questions, found, strict=True)
    ] == [True, False]
    assert not trial.contains("Brisk", trial.row_text("Gross sales 910 820"))(chunks[0])


def test_hits_of_the_named_report_are_supplemented_as_in_the_application() -> None:
    question = "What orders did Halden report in its Q2 FY2031 earnings release?"
    crowd = [trial.Chunk(OTHER, n, f"Halden orders report earnings release {n}") for n in range(30)]
    chunks = [*crowd, trial.Chunk(FILE, 1, "Orders were strong.")]
    wanted = trial.Question("reviewed", "a", question, (trial.shows(FILE, [1], "orderswere"),))
    texts = trial.stems(chunk.text for chunk in chunks)

    (hits,) = trial.search(chunks, texts, {}, 0.0, [wanted])
    assert trial.complete(chunks, hits[:8], wanted)


def test_an_added_heading_completes_a_row_like_in_the_application(
    capsys: pytest.CaptureFixture[str],
) -> None:
    chunks = [
        trial.Chunk(FILE, 1, TABLE.replace("2031\n", "2031 and June 30, 2030\n")),
        trial.Chunk(FILE, 2, "Net other items 12 35"),
        trial.Chunk(FILE, 2, "Net other items 12 35\nAs of June 30, 2031\nCash 41 39"),
        trial.Chunk(OTHER, 2, "Net other items 12 35"),
    ]

    assert trial.chunks_before(chunks, 2) == [1, 0]
    assert trial.chunks_before(chunks, 3) == []
    assert trial.with_headings(chunks, [1, 3]) == [0, 1, 3]
    assert trial.with_headings(chunks, [3]) == [3]
    assert not trial.has_heading(chunks, 1, [1, 3])
    assert trial.has_heading(chunks, 1, [0, 1, 3])
    # The heading below the row belongs to the next table.
    assert not trial.has_heading(chunks, 2, [2])
    assert trial.has_heading(chunks, 0, [0])

    row = trial.contains("Halden", trial.row_text("Net other items 12 35"))
    question = trial.Question("table, continued heading", "a", "", (row,))
    trial.print_headings(chunks, [question], [[1, 3]])
    pairs, without, added = capsys.readouterr().out.splitlines()
    assert pairs.endswith("earlier table: 2")
    assert without.endswith("table, continued heading 1, with heading 0 of 1")
    assert added.endswith("table, continued heading 1, with heading 1 of 1")


def test_pages_with_many_questions_do_not_dominate() -> None:
    nothing: tuple[Any, ...] = ()
    questions = [trial.Question("table", place, "", nothing) for place in ("a", "a", "a", "b")]
    assert trial.share(questions, [True, True, True, False], "table") == 0.5


def test_reviewed_questions_need_local_sources_and_visible_passages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def case(question: str, source: str, marker: str, kind: str = "answer") -> dict[str, Any]:
        target = {"source": source, "pages": [1], "markers": [marker]}
        return {"kind": kind, "question": question, "context_targets": [target]}

    cases = [
        case("kept", "S1", "Gross sales 910"),
        case("other page text", "S1", "not there"),
        case("not local", "S2", "Gross sales 910"),
        case("abstention", "S1", "Gross sales 910", "abstention"),
    ]
    folder = tmp_path / "eval/local"
    folder.mkdir(parents=True)
    sources = {"S1": FILE.removesuffix(".pdf"), "S2": "Unknown release"}
    (folder / "set.json").write_text(json.dumps({"sources": sources, "cases": cases}))
    monkeypatch.setattr(trial, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.setattr(trial, "REVIEWED", ("set",))

    (found,) = trial.reviewed_questions({FILE: [TABLE]})

    assert found.text == "kept"
    assert found.parts[0](trial.Chunk(FILE, 1, TABLE))
