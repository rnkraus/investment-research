"""Check whether the evidence check stops values under the heading of another table.

It repeats the third goal of the final check after the change of the rule (`table-pairs-v6`), and
asks for values of real and invented tables that do continue, because the check may have become too
strict. Only the new path is asked.

Without an option, the script selects the questions and prints the plan. It needs no Docker and
costs nothing. --rehearse imports the invented reports and one real one without a provider key.
--live answers all questions with Luna, which costs money, at most LIMIT for all repetitions
together. Repeating it asks only for missing answers. Both use disposable Compose projects and never
touch the local app, its database or the Pinecone index.
--review writes the answers that have to be read. --summary counts them with the grades of the
reader.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from scripts import compare_final_paths as final
from scripts import compare_pdf_paths as paths
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_answer_trial import digits
from scripts.pdf_wrong_heading_fixtures import (
    CASES,
    CONTINUED_CASES,
    NEW_CASES,
    TwoPages,
)
from scripts.verify_postgres import find_docker_executable

FOLDER = LOCAL / "pdf-table-headings"
ARM = final.NEW
# Micro-USD by the prices in the application. The bill can be about 1.5 times as high.
LIMIT = 500_000
WRONG = ("new", "known")
INVENTED = (*CASES, *NEW_CASES, *CONTINUED_CASES)
# Real values were read by eye for earlier rounds. The fifth one is repeated completely, except for
# its questions about unclear rows. The others were right before, and other lines stand above the
# rows of their page.
LAST_ROUND, LAST_GROUPS = 5, ("continued", "known", "repeated")
EARLIER = {
    3: ("continued-3", "continued-17"),
    4: tuple(f"continued-{number}" for number in (1, 3, 6, 9, 12, 15, 16)),
}
# Goals, set before the run.
MIN_ARRIVED = 16
MAX_LOST = 3
MIN_CONTINUED = 5
GRADES = ("right", "wrong")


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


def continued_questions(cases: Sequence[TwoPages] = CONTINUED_CASES) -> Iterator[dict[str, Any]]:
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


def prepare() -> dict[str, Any]:
    """Select the questions once. Every later run uses the stored selection."""
    questions_file = FOLDER / "questions.json"
    if questions_file.exists():
        return dict(json.loads(questions_file.read_bytes()))
    made = {case.file for case in INVENTED}
    documents = [each for each in final.prepare()["documents"] if each["file"] not in made]
    selection = {
        "documents": [*documents, *final.made_documents(INVENTED)],
        "questions": [
            *final.wrong_heading_questions(NEW_CASES, "new"),
            *final.wrong_heading_questions(CASES, "known"),
            *continued_questions(),
            *real_questions(),
        ],
    }
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(questions_file, selection)
    return selection


def for_rehearsal(selection: Mapping[str, Any]) -> dict[str, Any]:
    """Keep every invented report, because both of its pages must arrive, and one real one."""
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
    selection: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Any]],
    grades: Mapping[str, str],
) -> dict[str, Any]:
    """Count the results and check the goals once every given answer has a grade."""
    questions = selection["questions"]
    found = {each["id"]: result_of(each, rows.get(each["id"]), grades) for each in questions}
    counts = Counter((each["group"], found[each["id"]]) for each in questions)
    arrived = sum(
        each["group"] in WRONG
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
    passed = sum(counts[group, "wrong"] for group in WRONG)
    result["goals"] = {
        # Without enough reports in front of the model, the check would prove nothing.
        "1. wrong headings": "open, too few reports reached the model"
        if not passed and arrived < MIN_ARRIVED
        else not passed,
        "2. real tables": counts["real", "right"] >= before - MAX_LOST
        and not counts["real", "wrong"],
        "3. invented tables that continue": counts["continued", "right"] >= MIN_CONTINUED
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


def require_pages(questions: Sequence[Mapping[str, Any]], folder: Path) -> None:
    """Stop before a paid run if too few pages reach the model. Here the passages have no grades."""
    rows = paths.stored(folder, f"rehearsal-{ARM}")
    missing = [
        each
        for each in questions
        if each["id"] not in rows or not paths.found_evidence(dict(each), rows[each["id"]])
    ]
    if missing:
        print(f"Pages did not arrive for {', '.join(each['id'] for each in missing)}.")
    wrong = sum(each["group"] in WRONG for each in questions)
    lost = Counter(each["group"] for each in missing)
    if wrong - sum(lost[group] for group in WRONG) < MIN_ARRIVED or lost["real"]:
        sys.exit("The check would say too little. Do not start the paid run.")


def run(selection: dict[str, Any], *, rehearsal: bool) -> None:
    folder = FOLDER / "rehearsal" if rehearsal else FOLDER
    folder.mkdir(mode=0o700, exist_ok=True)
    chosen = for_rehearsal(selection) if rehearsal else selection
    paths.write_input(folder, chosen)
    final.write_reports(folder, INVENTED)
    if rehearsal:
        final.start_arm(ARM, folder, rehearsal=True, budget=LIMIT)
        require_pages(chosen["questions"], folder)
        print("PROBE OK")
        return
    final.answer_open_questions(ARM, folder, selection, limit=LIMIT, arms=(ARM,))
    print(json.dumps({"USD by the prices in the application": spent() / 1_000_000}))
    if missing := paths.open_questions(folder, ARM, selection):
        sys.exit(f"{missing} answers are missing. Repeat the command to complete them.")
    print("LAUF OK")


def spent() -> int:
    return final.spent(FOLDER, (ARM,))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="few documents, no provider call")
    mode.add_argument("--live", action="store_true", help="answer with Luna, which costs money")
    mode.add_argument("--review", action="store_true", help="write the answers for reading")
    mode.add_argument("--summary", action="store_true", help="count the results")
    arguments = parser.parse_args()
    selection = prepare()
    if arguments.rehearse or arguments.live:
        if find_docker_executable() is None:
            sys.exit("Docker is required.")
        run(selection, rehearsal=arguments.rehearse)
        return
    rows = paths.stored(FOLDER, f"answers-{ARM}")
    if arguments.review:
        answers = for_reading(selection, rows)
        save(FOLDER / "review.json", answers)
        print(f"{len(answers)} answers to read")
        return
    if arguments.summary:
        grades_file = FOLDER / "grades.json"
        grades = json.loads(grades_file.read_bytes()) if grades_file.exists() else {}
        print(json.dumps(summary(selection, rows, grades), indent=2))
        return
    plan = {
        "documents": len(selection["documents"]),
        "questions": Counter(each["group"] for each in selection["questions"]),
        "cost limit in USD": LIMIT / 1_000_000,
        "spent in USD": spent() / 1_000_000,
        "sha256": sha256((FOLDER / "questions.json").read_bytes()).hexdigest()[:12],
    }
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
