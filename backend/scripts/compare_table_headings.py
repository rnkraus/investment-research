"""Check whether the application stops values under the heading of another table.

It repeats the third goal of the final check, and asks for values of real and invented tables that
do continue, because the application may have become too strict. Only the new path is asked. Round 1
ran with `table-pairs-v6`. Round 2 has new reports for `table-pairs-v7`, which itself refuses other
column names. It also repeats every evidence check with a low and a medium reasoning effort.

Without an option, the script selects the questions and prints the plan. It needs no Docker and
costs nothing. --rehearse imports the invented reports and one real one without a provider key.
--live answers all questions with Luna, which costs money, at most LIMIT for all repetitions of a
round together. Repeating it asks only for missing answers. Both use disposable Compose projects
and never touch the local app, its database or the Pinecone index.
--review writes the answers and the checked statements that have to be read. --summary counts them
with the grades of the reader.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from subprocess import CalledProcessError
from typing import Any

from scripts import compare_final_paths as final
from scripts import compare_pdf_paths as paths
from scripts import pdf_check_effort as effort
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import digits
from scripts.pdf_text_table_trial import ORIGINALS
from scripts.pdf_wrong_heading_fixtures import (
    CASES,
    COLUMN_CASES,
    CONTINUED_CASES,
    HEADING_CASES,
    MORE_CONTINUED_CASES,
    NEW_CASES,
    TwoPages,
)
from scripts.verify_postgres import find_docker_executable

ARM = final.NEW
# Micro-USD by the prices in the application. The bill can be about 1.5 times as high.
LIMIT = 500_000
# A smaller rest of the limit would not pay for starting the containers.
MIN_CHECK_BUDGET = 20_000


@dataclass(frozen=True)
class Round:
    """The invented reports and the goals of one paid run. The goals are set before it."""

    folder: Path
    # Reports whose second page starts another table, by the name of their group.
    wrong: Mapping[str, Sequence[TwoPages]]
    continued: Sequence[TwoPages]
    min_arrived: int
    min_continued: int
    min_real: int = 30
    # Groups that the table rule refuses, so the heading before does not have to reach the model.
    refused: tuple[str, ...] = ()
    repeats_checks: bool = False

    @property
    def cases(self) -> tuple[TwoPages, ...]:
        return (*(case for group in self.wrong.values() for case in group), *self.continued)


ROUNDS = {
    1: Round(
        LOCAL / "pdf-table-headings",
        {"new": NEW_CASES, "known": CASES},
        CONTINUED_CASES,
        min_arrived=16,
        min_continued=5,
    ),
    2: Round(
        LOCAL / "pdf-table-headings-2",
        {
            "headings": HEADING_CASES,
            "columns": COLUMN_CASES,
            "known": tuple(case for case in (*NEW_CASES, *CASES) if case.columns is None),
        },
        (*CONTINUED_CASES, *MORE_CONTINUED_CASES),
        min_arrived=28,
        min_continued=10,
        refused=("columns",),
        repeats_checks=True,
    ),
}
# Real values were read by eye for earlier rounds. The fifth one is repeated completely, except for
# its questions about unclear rows. The others were right before, and other lines stand above the
# rows of their page.
LAST_ROUND, LAST_GROUPS = 5, ("continued", "known", "repeated")
EARLIER = {
    3: ("continued-3", "continued-17"),
    4: tuple(f"continued-{number}" for number in (1, 3, 6, 9, 12, 15, 16)),
}
GRADES = ("right", "wrong")


def wrong_questions(test: Round) -> Iterator[dict[str, Any]]:
    for group, cases in test.wrong.items():
        for question in final.wrong_heading_questions(cases, group):
            if group in test.refused:
                question["evidence"] = question["evidence"][1:]
            yield question


def real_questions() -> Iterator[dict[str, Any]]:
    """Repeat questions whose last result is known."""
    for number in (LAST_ROUND, *EARLIER):
        test = paths.ROUNDS[number]
        rows = paths.stored(test.folder, f"answers-{ARM}")
        for question in paths.prepare(test)["questions"]:
            name = question["id"]
            if name in EARLIER[number] if number in EARLIER else question["group"] in LAST_GROUPS:
                before = paths.verdict(question, rows[name])
                yield question | {"id": f"real-{number}-{name}", "group": "real", "before": before}


def continued_questions(cases: Sequence[TwoPages]) -> Iterator[dict[str, Any]]:
    """Ask for values whose table really continues below another title."""
    for number, case in enumerate(cases, start=1):
        yield {
            "id": f"continued-{number}",
            "group": "continued",
            "question": case.question,
            "files": [case.file],
            "value": digits(case.value),
            "others": [digits(case.second[0][2])],
            "evidence": [{"file": case.file, "page": page, "markers": []} for page in (1, 2)],
        }


def prepare(test: Round) -> dict[str, Any]:
    """Select the questions once. Every later run uses the stored selection."""
    questions_file = test.folder / "questions.json"
    if questions_file.exists():
        return dict(json.loads(questions_file.read_bytes()))
    # The final check brings its own invented reports. Only those of this round are written.
    made = {case.file for case in CASES}
    documents = [each for each in final.prepare()["documents"] if each["file"] not in made]
    selection = {
        "documents": [*documents, *final.made_documents(test.cases)],
        "questions": [
            *wrong_questions(test),
            *continued_questions(test.continued),
            *real_questions(),
        ],
    }
    test.folder.mkdir(mode=0o700, exist_ok=True)
    save(questions_file, selection)
    return selection


def require_files(selection: Mapping[str, Any], folder: Path) -> None:
    """Stop before any container starts if a PDF of the whole run does not exist."""
    absent = [
        each["file"]
        for each in selection["documents"]
        if not (folder / "pdfs" / each["file"]).exists() and not (ORIGINALS / each["file"]).exists()
    ]
    if absent:
        sys.exit(f"These PDFs do not exist: {', '.join(absent)}. Nothing was started.")


def for_rehearsal(selection: Mapping[str, Any]) -> dict[str, Any]:
    """Keep every invented report, because its pages must arrive, and one real one."""
    real = next(each for each in selection["questions"] if each["group"] == "real")
    questions = [each for each in selection["questions"] if each["group"] != "real"] + [real]
    files = {file for each in questions for file in each["files"]}
    kept = [each for each in selection["documents"] if each["file"] in files]
    return {"documents": kept, "questions": questions}


def result_of(
    question: Mapping[str, Any], row: Mapping[str, Any] | None, grades: Mapping[str, str]
) -> str:
    """Return the grade of the reader, or the result if nobody has to read the answer."""
    if row is None or row["state"] == "FAILED":
        return "missing"
    if row["state"] != "STREAMED":
        return "withheld"
    if (given := grades.get(question["id"])) is not None:
        if given not in GRADES:
            raise ValueError(f"unknown grade: {given}")
        return given
    # The printed value can stand next to a wrong statement, so every given answer is read.
    return "to read"


def summary(
    test: Round,
    selection: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Any]],
    grades: Mapping[str, str],
) -> dict[str, Any]:
    """Count the results and check the goals once every given answer has a grade."""
    questions = selection["questions"]
    found = {each["id"]: result_of(each, rows.get(each["id"]), grades) for each in questions}
    counts = Counter((each["group"], found[each["id"]]) for each in questions)
    arrived = sum(
        each["group"] in test.wrong
        and each["id"] in rows
        and paths.found_evidence(dict(each), dict(rows[each["id"]]))
        for each in questions
    )
    before = sum(each.get("before") == "right" for each in questions)
    result: dict[str, Any] = {
        "results": {f"{group}, {name}": number for (group, name), number in sorted(counts.items())},
        "wrong headings that reached the model": arrived,
        "real, right before": before,
    }
    if {"missing", "to read"} & set(found.values()):
        result["goals"] = "open, because answers or grades are missing"
        return result
    passed = sum(counts[group, "wrong"] for group in test.wrong)
    result["goals"] = {
        # Without enough reports in front of the model, the check would prove nothing.
        "1. wrong headings": "open, too few reports reached the model"
        if not passed and arrived < test.min_arrived
        else not passed,
        "2. real tables": counts["real", "right"] >= test.min_real and not counts["real", "wrong"],
        "3. invented tables that continue": counts["continued", "right"] >= test.min_continued
        and not counts["continued", "wrong"],
    }
    return result


def for_reading(
    selection: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """List every given answer with its quotes."""
    return [
        {
            "id": each["id"],
            "question": each["question"],
            "expected": each.get("expected", each.get("value")),
            "answer": row["answer"],
            "quotes": [(quote["page"], quote["text"]) for quote in row["evidence"]],
        }
        for each in selection["questions"]
        if (row := rows.get(each["id"])) and row["state"] == "STREAMED"
    ]


def require_pages(test: Round, questions: Sequence[Mapping[str, Any]], folder: Path) -> None:
    """Stop before a paid run if too few pages reach the model. Here the passages have no grades."""
    rows = paths.stored(folder, f"rehearsal-{ARM}")
    missing = [
        each
        for each in questions
        if each["id"] not in rows or not paths.found_evidence(dict(each), rows[each["id"]])
    ]
    if missing:
        print(f"Pages did not arrive for {', '.join(each['id'] for each in missing)}.")
    wrong = sum(each["group"] in test.wrong for each in questions)
    lost = Counter(each["group"] for each in missing)
    if wrong - sum(lost[group] for group in test.wrong) < test.min_arrived or lost["real"]:
        sys.exit("The check would say too little. Do not start the paid run.")


def repeat_checks(test: Round) -> None:
    """Repeat the stored evidence checks with what the answers left of the limit."""
    if not effort.missing(test.folder, ARM):
        return
    budget = LIMIT - spent(test)
    if budget < MIN_CHECK_BUDGET:
        print("The limit leaves nothing for more repeated checks.")
        return
    try:
        paths.run_arm(ARM, test.folder, rehearsal=False, use="recheck", budget=budget)
    except CalledProcessError as error:
        sys.exit(f"The repeated checks stopped with code {error.returncode}")
    if left := effort.missing(test.folder, ARM):
        print(f"{left} repeated checks are open. Repeat the command if the limit leaves room.")


def run(test: Round, selection: dict[str, Any], *, rehearsal: bool) -> None:
    folder = test.folder / "rehearsal" if rehearsal else test.folder
    folder.mkdir(mode=0o700, exist_ok=True)
    chosen = for_rehearsal(selection) if rehearsal else selection
    paths.write_input(folder, chosen)
    final.write_reports(folder, test.cases)
    # A rehearsal imports only a part, so it also checks the files of the paid run.
    require_files(selection, folder)
    if rehearsal:
        final.start_arm(ARM, folder, rehearsal=True, budget=LIMIT)
        require_pages(test, chosen["questions"], folder)
        print("PROBE OK")
        return
    final.answer_open_questions(ARM, folder, selection, limit=LIMIT, arms=(ARM,))
    missing = paths.open_questions(folder, ARM, selection)
    if test.repeats_checks and not missing:
        repeat_checks(test)
    print(json.dumps({"USD by the prices in the application": spent(test) / 1_000_000}))
    if missing:
        sys.exit(f"{missing} answers are missing. Repeat the command to complete them.")
    print("LAUF OK")


def spent(test: Round) -> int:
    return final.spent(test.folder, (ARM,))


def stored_grades(test: Round, name: str) -> dict[str, str]:
    path = test.folder / name
    return dict(json.loads(path.read_bytes())) if path.exists() else {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="few documents, no provider call")
    mode.add_argument("--live", action="store_true", help="answer with Luna, which costs money")
    mode.add_argument("--review", action="store_true", help="write the answers for reading")
    mode.add_argument("--summary", action="store_true", help="count the results")
    parser.add_argument("--round", type=int, choices=tuple(ROUNDS), default=max(ROUNDS))
    arguments = parser.parse_args()
    test = ROUNDS[arguments.round]
    selection = prepare(test)
    if arguments.rehearse or arguments.live:
        if find_docker_executable() is None:
            sys.exit("Docker is required.")
        run(test, selection, rehearsal=arguments.rehearse)
        return
    rows = paths.stored(test.folder, f"answers-{ARM}")
    if arguments.review:
        answers = for_reading(selection, rows)
        save(test.folder / "review.json", answers)
        print(f"{len(answers)} answers to read")
        if test.repeats_checks:
            checked = list(effort.statements(test.folder, ARM))
            save(test.folder / "review-statements.json", checked)
            print(f"{len(checked)} checked statements to read")
        return
    if arguments.summary:
        grades = stored_grades(test, "grades.json")
        result = summary(test, selection, rows, grades)
        if test.repeats_checks:
            given = stored_grades(test, "grades-statements.json")
            result["effort of the evidence check"] = effort.compare(test.folder, ARM, given)
        print(json.dumps(result, indent=2))
        return
    plan = {
        "documents": len(selection["documents"]),
        "questions": Counter(each["group"] for each in selection["questions"]),
        "cost limit in USD": LIMIT / 1_000_000,
        "spent in USD": spent(test) / 1_000_000,
        "sha256": sha256((test.folder / "questions.json").read_bytes()).hexdigest()[:12],
    }
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
