"""Check the Docling comparison with synthetic cells. No Docling, model or container needed."""

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from investment_research.modules.processing.table_positions import Link
from scripts import pdf_docling_probe as probe
from scripts import pdf_docling_trial as trial
from scripts import pdf_text_table_trial as text_trial
from scripts.pdf_docling_tables import Reading


def cell(text: str, row: int, column: int, **changes: Any) -> dict[str, Any]:
    end_row, end_column = changes.pop("ends", (row + 1, column + 1))
    return {
        "text": text,
        "start_row_offset_idx": row,
        "end_row_offset_idx": end_row,
        "start_col_offset_idx": column,
        "end_col_offset_idx": end_column,
        "column_header": False,
    } | changes


def heading(text: str, row: int, column: int, **changes: Any) -> dict[str, Any]:
    return cell(text, row, column, column_header=True, **changes)


TABLE = [
    heading("(in millions)", 0, 0),
    heading("Three Months Ended", 0, 1, ends=(1, 3)),
    heading("June 2026", 1, 1),
    heading("June 2025", 1, 2),
    cell("Revenue", 2, 0),
    cell("$ 10", 2, 1),
    cell("$ 20", 2, 2),
    # A total without a label must neither be linked nor become a heading.
    cell("30", 3, 1),
    cell("Costs", 4, 0),
    cell("(3)", 4, 1),
    cell("4", 4, 2),
]
REFERENCE: dict[str, Any] = {
    "columns": ["Three Months Ended June 2026", "Three Months Ended June 2025"],
    "rows": [["Revenue", "$10", "$20"], ["Costs", "(3)", "4"]],
}
PAGE: dict[str, Any] = {"file": "a.pdf", "page": 4, "tables": [REFERENCE]}


def answer(cells: list[dict[str, Any]], number: int = 4) -> dict[str, Any]:
    box = {"l": 0, "t": 0, "r": 600, "b": 800, "coord_origin": "TOPLEFT"}
    table = {"data": {"table_cells": cells}, "prov": [{"page_no": number, "bbox": box}]}
    size = {"size": {"width": 600, "height": 800}}
    return {
        "document": {"pages": {str(number): size}, "tables": [table]},
        "html": {},
        "seconds": {"load": 2.0, "convert": 1.5},
        "peak_mib": 900,
        "versions": {"docling-slim": "2.159.1"},
    }


def test_marked_rows_are_headings_and_a_total_without_label_is_left_out() -> None:
    now, before = "Three Months Ended June 2026", "Three Months Ended June 2025"
    found, unclear = trial.read_own_headings([TABLE])
    assert (set(found), unclear) == (
        {
            Link("10", "Revenue", now),
            Link("20", "Revenue", before),
            Link("-3", "Costs", now),
            Link("4", "Costs", before),
        },
        0,
    )


def test_a_table_without_marked_rows_gets_no_heading() -> None:
    cells = [cell(each["text"], *position(each)) for each in TABLE[4:7]]
    found, _ = trial.read_own_headings([cells])
    assert found == [Link("10", "Revenue", ""), Link("20", "Revenue", "")]


def position(each: dict[str, Any]) -> tuple[int, int]:
    return each["start_row_offset_idx"], each["start_col_offset_idx"]


def test_only_tables_of_the_reviewed_page_count() -> None:
    name = "a.pdf page 4"
    result = trial.evaluate([PAGE], {name: answer(TABLE)})
    own = result["own headings"][name]
    assert (own["values"], own["correct"], own["row_correct"], own["in_cells"]) == (4, 4, 4, 4)
    assert result["shared reading"][name]["row_correct"] == 4
    result = trial.evaluate([PAGE], {name: answer(TABLE, number=3)})
    assert result["own headings"][name]["in_cells"] == 0
    assert "Revenue" not in json.dumps(trial.summary(result))


def test_a_failed_page_is_not_stored_and_the_next_start_tries_it_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pages = [PAGE | {"page": number} for number in (1, 2)]
    store = tmp_path / "answers.json"
    asked = []

    def convert(image: str, page: dict[str, Any]) -> dict[str, Any]:
        asked.append(page["page"])
        if asked == [1]:
            raise subprocess.CalledProcessError(1, "docling")
        return answer(TABLE)

    monkeypatch.setattr(trial, "convert", convert)
    monkeypatch.setattr(trial, "ready_image", lambda: "image")
    answers, failed = trial.collect(store, pages)
    assert (list(answers), failed) == (["a.pdf page 2"], ["a.pdf page 1: CalledProcessError 1"])
    assert store.stat().st_mode & 0o777 == 0o600
    answers, failed = trial.collect(store, pages)
    assert (len(answers), failed, asked) == (2, [], [1, 2, 1])
    assert json.loads(store.read_bytes()) == answers
    # With all answers stored, scoring must work without Docker.
    monkeypatch.setattr(trial, "ready_image", lambda: pytest.fail("Docker is not needed"))
    assert trial.collect(store, pages) == (answers, [])


def test_checked_numbers_are_counted_by_whether_the_doubt_was_justified() -> None:
    now, before = REFERENCE["columns"]
    tables = [REFERENCE | {"rows": [*REFERENCE["rows"], ["", "30", ""]]}]
    readings = [
        Reading(Link("10", "Revenue", before), ""),
        Reading(Link("20", "Revenue", before), ""),
        Reading(Link("-3", "Costs", now), "no heading"),
        Reading(Link("30", "", ""), "no clear label"),
    ]
    result = trial.score_checked(tables, readings)
    assert {name: result[name] for name in trial.CHECKED} == {
        "values": 4,
        "unlabeled": 1,
        "safe_right": 1,
        "safe_wrong": 1,
        "doubtful_right": 1,
        "doubtful_wrong": 1,
        # Only 4 is missing. 10 was found, but in the wrong column.
        "missing": 1,
    }
    assert result["undetected"] == [Link("10", "Revenue", before)]
    shown = trial.summary_checked({"a": result, "b": result})
    assert (shown["safe_wrong"], shown["pages_with_doubt"]) == (2, 2)
    assert shown["pages_to_read_again"] == 2
    assert shown["problems"]["no heading"] == {"right": 2, "wrong": 0, "pages": 2}
    assert "Revenue" not in json.dumps(shown)


def test_a_total_without_label_does_not_call_for_another_reading() -> None:
    tables = [{"columns": ["2026"], "rows": [["Revenue", "10"], ["", "30"]]}]
    readings = [
        Reading(Link("10", "Revenue", "2026"), ""),
        Reading(Link("30", "", ""), "no clear label"),
    ]
    shown = trial.summary_checked({"a": trial.score_checked(tables, readings)})
    assert (shown["pages_with_doubt"], shown["pages_to_read_again"]) == (1, 0)


@pytest.mark.parametrize("label", ["Costs", "Costs(1)", "Costs (1)"])
def test_the_mark_of_a_footnote_does_not_make_a_label_wrong(
    monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    reading = Reading(Link("3", label, "2026"), "")
    monkeypatch.setattr(trial, "read_page", lambda document, page, words: [reading])
    page = PAGE | {"tables": [{"columns": ["2026"], "rows": [["Costs (1)", "3"]]}]}
    result = trial.evaluate_checked([page], {"a.pdf page 4": answer([])}, [{}], {})
    assert result["a.pdf page 4"]["safe_right"] == 1


def test_words_of_earlier_pages_get_their_page_number(monkeypatch: pytest.MonkeyPatch) -> None:
    def page(word: str) -> dict[str, Any]:
        return {"words": [[word, 0, 0, 1, 1]]}

    monkeypatch.setattr(text_trial, "read_sample", lambda sample, pages: [page("now")])
    earlier = [[page("two before"), page("one before")]]
    monkeypatch.setattr(text_trial, "read_earlier", lambda sample, pages: earlier)
    found = trial.words_of("new", [PAGE])[0]
    assert {n: words[0][0] for n, words in found.items()} == {
        2: "two before",
        3: "one before",
        4: "now",
    }


def test_docling_runs_without_network_and_gets_the_pages_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(command: list[str], **options: Any) -> SimpleNamespace:
        calls.append((command, options))
        return SimpleNamespace(stdout=b'{"document": {}}')

    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(text_trial, "ORIGINALS", tmp_path)
    monkeypatch.setattr(subprocess, "run", run)
    assert trial.convert("sha256:1", PAGE) == {"document": {}}
    trial.convert("sha256:1", PAGE | {"page": 1})
    command, options = calls[0]
    flags = command[: command.index("sha256:1")]
    assert {"--network=none", "--read-only", "--cap-drop=ALL", "--pull=never"} <= set(flags)
    # Only the probe itself is shared with the container, and no port is opened.
    shared = [flag for flag in flags if flag.startswith(("--mount", "--volume", "-v", "-p"))]
    assert shared == [f"--mount=type=bind,source={trial.PROBE},target=/probe.py,readonly"]
    # The two pages before may hold the heading of a continued table.
    assert options["input"] == b'{"first": 2, "last": 4}\n%PDF'
    assert calls[1][1]["input"] == b'{"first": 1, "last": 1}\n%PDF'


def test_the_probe_rejects_a_request_without_a_document(monkeypatch: pytest.MonkeyPatch) -> None:
    source = io.BytesIO(b'{"first": 1, "last": 1}\n')
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=source))
    with pytest.raises(ValueError, match="invalid conversion request"):
        probe.main()


@pytest.mark.parametrize(("status", "pages"), [("partial_success", [1, 2]), ("success", [2])])
def test_an_incomplete_document_is_an_error(
    monkeypatch: pytest.MonkeyPatch, status: str, pages: list[int]
) -> None:
    document = SimpleNamespace(pages=dict.fromkeys(pages))
    result = SimpleNamespace(status=SimpleNamespace(value=status), document=document)
    tool = SimpleNamespace(convert=lambda source, page_range: result)
    monkeypatch.setattr(probe, "converter", lambda models: tool)
    stream = SimpleNamespace(DocumentStream=lambda name, stream: stream)
    monkeypatch.setattr(probe, "import_module", lambda name: stream)
    with pytest.raises(RuntimeError, match="not all pages"):
        probe.read_pages(Path("models"), b"%PDF", 1, 2)
