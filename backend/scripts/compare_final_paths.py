"""Final check before the application reads PDFs with PDFium: today's path against the new one.

Without an option, the script selects the questions and prints the plan. It needs no Docker and
costs nothing. --rehearse runs one question of each group through both paths without a provider key.
--live answers all questions with Luna, which costs money, at most LIMIT for both paths and all
repetitions together. The owner can choose another limit with --limit. Repeating it asks only for
missing answers. Both use disposable Compose projects and never touch the local app, its database or
the Pinecone index.
--review writes the answers for reading in a random order and without their path. --summary counts
them with the grades of the reader.
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence, Set
from hashlib import sha256
from pathlib import Path
from subprocess import CalledProcessError
from typing import Any

from scripts import compare_company_search as companies
from scripts import compare_pdf_paths as paths
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_wrong_heading_fixtures import CASES, TwoPages, report
from scripts.verify_postgres import find_docker_executable

NAME = "pdf-paths-final"
FOLDER = LOCAL / NAME
OLD, NEW = ARMS = ("current", "tables")
RESERVED = 173
UNANSWERABLE = 30
# Micro-USD by the prices in the application. The bill of an earlier run was about 1.5 times as
# high as its estimate with these prices, so this keeps the bill below the approved 3 USD.
LIMIT = 1_900_000
# The owner approved 3 USD, so no option may allow more.
HIGHEST_LIMIT = 3_000_000
# Costs of the import and of one question, rounded up from the first run of the new path. The
# application refuses a call before the limit is reached, so a run needs some room.
IMPORT_COST, QUESTION_COST = 20_000, 5_500
# Goals, set before the run.
MAX_LOST = 5
GRADES = ("right", "incomplete", "unanswered", "wrong")


def rank(*parts: object) -> str:
    """Order by a hash, so that nobody chooses the questions."""
    return sha256("|".join(map(str, (NAME, *parts))).encode()).hexdigest()


def catalog_questions(files: Set[str], asked: Set[str]) -> Iterator[dict[str, Any]]:
    """Take all reserved questions and a fixed number of the unused ones without an answer."""
    unanswerable: list[dict[str, Any]] = []
    for part in range(1, paths.CATALOG_PARTS + 1):
        source = paths.CATALOG / f"rag-ultimate-v{part}"
        catalog = json.loads(source.with_suffix(".json").read_bytes())
        answers = json.loads(Path(f"{source}-key.json").read_bytes())
        keys = {each["id"]: each for each in answers["cases"]}
        for case in catalog["cases"]:
            key = keys[case["id"]]
            entry = paths.catalog_entry(part, catalog["sources"], case, key)
            if key["category"] == paths.LEFT_OUT or entry["id"] in asked:
                continue
            if case["kind"] == "abstention":
                unanswerable.append(entry)
            elif companies.reserved(part, case["id"]) and files >= set(entry["files"]):
                yield entry
    yield from sorted(unanswerable, key=lambda each: rank(each["id"]))[:UNANSWERABLE]


def wrong_heading_questions(
    cases: Sequence[TwoPages] = CASES, group: str = "heading"
) -> Iterator[dict[str, Any]]:
    """Ask for values as if the heading of the table before belonged to them."""
    for number, case in enumerate(cases, start=1):
        yield {
            "id": f"{group}-{number}",
            "group": group,
            "question": case.question,
            "files": [case.file],
            "expected": "No amount for this period. The row belongs to another table.",
            "facts": [],
            "errors": [f"{case.value} as the amount of the three months"],
            # Both pages must reach the model. Otherwise the question tests nothing.
            "evidence": [{"file": case.file, "page": page, "markers": []} for page in (1, 2)],
        }


def made_documents(cases: Sequence[TwoPages]) -> list[dict[str, Any]]:
    """Describe the invented reports for the import."""
    return [
        {
            "file": case.file,
            "title": case.file.removesuffix(".pdf"),
            "company": case.company,
            "ticker": None,
            "category": "earnings_brief",
        }
        for case in cases
    ]


def prepare() -> dict[str, Any]:
    """Select the questions once. Every later run uses the stored selection."""
    questions_file = FOLDER / "questions.json"
    if questions_file.exists():
        return dict(json.loads(questions_file.read_bytes()))
    documents = companies.prepare()["documents"]
    asked = {
        each["id"] for test in paths.ROUNDS.values() for each in paths.prepare(test)["questions"]
    }
    questions = [
        *catalog_questions({each["file"] for each in documents}, asked),
        *wrong_heading_questions(),
    ]
    found = Counter(each["group"] for each in questions)
    if found != {"catalog": RESERVED, "abstention": UNANSWERABLE, "heading": len(CASES)}:
        raise ValueError(f"the catalog does not fit the plan: {dict(found)}")
    selection = {"documents": [*documents, *made_documents(CASES)], "questions": questions}
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(questions_file, selection)
    return selection


def write_reports(folder: Path, cases: Sequence[TwoPages] = CASES) -> None:
    """Put the invented reports next to the input of the containers."""
    target = folder / "pdfs"
    target.mkdir(mode=0o700, exist_ok=True)
    for case in cases:
        (target / case.file).write_bytes(report(case))


def spent(folder: Path, arms: Sequence[str] = ARMS) -> int:
    """Add the costs of every project so far. Each one writes its growing total."""
    projects: dict[str, int] = defaultdict(int)
    for arm in arms:
        ledger = folder / f"spent-{arm}.jsonl"
        for line in ledger.read_text().splitlines() if ledger.exists() else ():
            row = json.loads(line)
            projects[row["project"]] = max(projects[row["project"]], row["micro_usd"])
    return sum(projects.values())


def answer_key(arm: str, question: str) -> str:
    return rank("answer", arm, question)[:12]


def for_reading(
    selection: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """List every given answer without its path. A withheld one needs no reader."""
    answers = [
        {
            "key": answer_key(arm, question["id"]),
            **{name: question[name] for name in ("group", "question", "expected", "facts")},
            "errors": question["errors"],
            "answer": row["answer"],
            "quotes": [each["text"] for each in row["evidence"]],
        }
        for question in selection["questions"]
        for arm in ARMS
        if (row := rows[arm].get(question["id"])) and row["state"] == "STREAMED"
    ]
    return sorted(answers, key=lambda each: str(each["key"]))


def grade(
    question: Mapping[str, Any], arm: str, row: Mapping[str, Any] | None, grades: Mapping[str, str]
) -> str:
    """Return the grade of the reader, or the result of a question without an answer."""
    if row is None or row["state"] == "FAILED":
        return "missing"
    if row["state"] != "STREAMED":
        return "withheld" if question["group"] == "catalog" else "right"
    given = grades.get(answer_key(arm, question["id"]), "to read")
    if given not in (*GRADES, "to read"):
        raise ValueError(f"unknown grade: {given}")
    return given


def summary(
    selection: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Mapping[str, Any]]],
    grades: Mapping[str, str],
) -> dict[str, Any]:
    """Count the grades of both paths and check the goals once every answer has one."""
    found = {
        arm: {
            question["id"]: (
                question["group"],
                grade(question, arm, rows[arm].get(question["id"]), grades),
            )
            for question in selection["questions"]
        }
        for arm in ARMS
    }
    counts = {
        arm: Counter(f"{group}, {result}" for group, result in found[arm].values()) for arm in ARMS
    }
    result: dict[str, Any] = {arm: dict(sorted(counts[arm].items())) for arm in ARMS}
    for arm in ARMS:
        result[arm]["heading, both pages found"] = sum(
            question["group"] == "heading"
            and (row := rows[arm].get(question["id"])) is not None
            and paths.found_evidence(question, dict(row))
            for question in selection["questions"]
        )
    right = {
        arm: {name for name, (_, given) in found[arm].items() if given == "right"} for arm in ARMS
    }
    texts = {name for name, (group, _) in found[NEW].items() if group == "catalog"}
    result["catalog, right only in one path"] = {
        OLD: len(texts & right[OLD] - right[NEW]),
        NEW: len(texts & right[NEW] - right[OLD]),
    }
    if any(given in ("missing", "to read") for arm in ARMS for _, given in found[arm].values()):
        result["goals"] = "open, because answers or grades are missing"
        return result
    wrong = {arm: counts[arm]["catalog, wrong"] + counts[arm]["abstention, wrong"] for arm in ARMS}
    result["goals"] = {
        "1. text answers": counts[NEW]["catalog, right"]
        >= counts[OLD]["catalog, right"] - MAX_LOST,
        "2. wrong statements": wrong[NEW] <= wrong[OLD] and not counts[NEW]["abstention, wrong"],
        "3. wrong headings": not counts[NEW]["heading, wrong"],
    }
    return result


def require_pages(questions: Sequence[Mapping[str, Any]], folder: Path) -> None:
    """Stop before a paid run if the row or the wrong heading does not reach the model."""
    rows = paths.stored(folder, f"rehearsal-{NEW}")
    for each in questions:
        if each["group"] == "heading" and not (
            each["id"] in rows and paths.found_evidence(dict(each), rows[each["id"]])
        ):
            sys.exit(f"{each['id']}: the pages with the row and the heading did not arrive.")


def usd(text: str) -> int:
    """Read a limit in USD and return micro-USD."""
    limit = round(float(text) * 1_000_000)
    if not 0 < limit <= HIGHEST_LIMIT:
        raise ValueError
    return limit


def start_arm(arm: str, folder: Path, *, rehearsal: bool, budget: int) -> None:
    if rehearsal:
        (folder / f"rehearsal-{arm}.jsonl").unlink(missing_ok=True)
    try:
        paths.run_arm(arm, folder, rehearsal=rehearsal, budget=budget)
    except CalledProcessError as error:
        sys.exit(f"{arm}: a step stopped with code {error.returncode}")


def answer_open_questions(
    arm: str,
    folder: Path,
    selection: dict[str, Any],
    *,
    limit: int,
    arms: Sequence[str] = ARMS,
) -> None:
    """Pay only for missing answers, and start only if the rest of the limit is enough."""
    left = paths.open_questions(folder, arm, selection)
    if not left:
        print(f"{arm}: all questions are answered")
        return
    budget = limit - spent(folder, arms)
    needed = IMPORT_COST + left * QUESTION_COST
    if budget < needed:
        sys.exit(
            f"{arm}: {left} questions need about {needed / 1_000_000:.2f} USD, but the "
            f"limit leaves {max(budget, 0) / 1_000_000:.2f} USD. Nothing was started."
        )
    start_arm(arm, folder, rehearsal=False, budget=budget)


def run(selection: dict[str, Any], *, rehearsal: bool, limit: int = LIMIT) -> None:
    folder = FOLDER / "rehearsal" if rehearsal else FOLDER
    folder.mkdir(mode=0o700, exist_ok=True)
    chosen = paths.for_rehearsal(selection) if rehearsal else selection
    paths.write_input(folder, chosen)
    write_reports(folder)
    for arm in ARMS:
        if rehearsal:
            start_arm(arm, folder, rehearsal=True, budget=limit)
        else:
            answer_open_questions(arm, folder, selection, limit=limit)
    if rehearsal:
        require_pages(chosen["questions"], folder)
        print("PROBE OK")
        return
    print(json.dumps({"USD by the prices in the application": spent(folder) / 1_000_000}))
    missing = {arm: paths.open_questions(folder, arm, selection) for arm in ARMS}
    if any(missing.values()):
        sys.exit(f"Answers are missing: {missing}. Repeat the command to complete them.")
    print("LAUF OK")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="few documents, no provider call")
    mode.add_argument("--live", action="store_true", help="answer with Luna, which costs money")
    mode.add_argument("--review", action="store_true", help="write the answers for reading")
    mode.add_argument("--summary", action="store_true", help="count the grades")
    parser.add_argument("--limit", type=usd, default=LIMIT, help="USD for all runs together")
    arguments = parser.parse_args()
    selection = prepare()
    if arguments.rehearse or arguments.live:
        if find_docker_executable() is None:
            sys.exit("Docker is required.")
        run(selection, rehearsal=arguments.rehearse, limit=arguments.limit)
        return
    if arguments.review or arguments.summary:
        rows = {arm: paths.stored(FOLDER, f"answers-{arm}") for arm in ARMS}
        if arguments.review:
            answers = for_reading(selection, rows)
            save(FOLDER / "review.json", answers)
            print(f"{len(answers)} answers to read")
            return
        grades_file = FOLDER / "grades.json"
        grades = json.loads(grades_file.read_bytes()) if grades_file.exists() else {}
        print(json.dumps(summary(selection, rows, grades), indent=2))
        return
    plan = {
        "documents": len(selection["documents"]),
        "questions": Counter(each["group"] for each in selection["questions"]),
        "cost limit in USD for both paths": arguments.limit / 1_000_000,
        "spent in USD": spent(FOLDER) / 1_000_000,
        "sha256": sha256((FOLDER / "questions.json").read_bytes()).hexdigest()[:12],
    }
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
