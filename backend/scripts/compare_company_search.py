"""Measure whether searching the companies named in a question finds more of the needed pages.

Without an option, the script selects the questions and prints the plan. It needs no Docker and
costs nothing. --rehearse runs two questions without a provider key. --live embeds the archive and
the questions with OpenAI. With --luna, both also let Luna choose the passages, which costs more, at
most LUNA_BUDGET. --pypdf reads the PDFs like the application does today. No step
answers a question. Both use a disposable Compose project and never touch the local app, its
database or the Pinecone index.
Half of the catalog questions that no earlier test used stay out of the selection for a final check.
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence, Set
from hashlib import sha256
from subprocess import CalledProcessError
from typing import Any

from scripts import compare_pdf_paths as paths
from scripts.evaluation_profiles import REPOSITORY_ROOT
from scripts.pdf_docling_trial import save
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_path_probe import SELECTION_VARIANTS
from scripts.pdf_table_search_trial import read_pages
from scripts.verify_postgres import find_docker_executable

FOLDER = LOCAL / "company-search"
QUESTIONS = FOLDER / "questions.json"
ARM, PYPDF_ARM = "text", "old"
# Micro-USD for the import and all variants. The application refuses a call beyond it.
LUNA_BUDGET = 2_000_000
# Common names and tickers, as an owner would register them.
COMPANIES = {
    "AMD": ("Advanced Micro Devices", "AMD"),
    "Amazon": ("Amazon.com, Inc.", "AMZN"),
    "ASML": ("ASML Holding", "ASML"),
    "Alphabet": ("Alphabet Inc.", "GOOGL"),
    "Bloom Energy": ("Bloom Energy", "BE"),
    "Broadcom": ("Broadcom Inc.", "AVGO"),
    "CoreWeave": ("CoreWeave, Inc.", "CRWV"),
    "Dell": ("Dell Technologies", "DELL"),
    "Lumentum": ("Lumentum Holdings", "LITE"),
    "Marvell": ("Marvell Technology, Inc.", "MRVL"),
    "Meta": ("Meta Platforms, Inc.", "META"),
    "Micron": ("Micron Technology", "MU"),
    "Microsoft": ("Microsoft Corporation", "MSFT"),
    "NVIDIA": ("NVIDIA Corporation", "NVDA"),
    "SK hynix": ("SK hynix", None),
    "Sandisk": ("Sandisk Corporation", "SNDK"),
    "SpaceX": ("SpaceX", None),
    "Supermicro": ("Supermicro", "SMCI"),
    "TSMC": ("TSMC", "TSM"),
    "Vertiv": ("Vertiv Holdings", "VRT"),
}
# Limits of the pointwise reranking: calls for each question, passages and bytes for each call.
GROUPS, COMPANY_GROUPS, GROUP_SIZE, GROUP_BYTES = 4, 6, 20, 52_000
# Quotes, id and page of one passage in the request.
PASSAGE_OVERHEAD = 40


def reserved(part: int, name: str) -> bool:
    """Decide by a hash, so that nobody chooses the questions of the final check."""
    return sha256(f"text-dev-{part}-{name}".encode()).digest()[0] % 2 == 1


def unused_questions(files: Set[str], asked: Set[str]) -> Iterator[dict[str, Any]]:
    """Take the answerable catalog questions that no test used and that are not reserved."""
    for part in range(1, paths.CATALOG_PARTS + 1):
        answers = json.loads((paths.CATALOG / f"rag-ultimate-v{part}-key.json").read_bytes())
        for case in answers["cases"]:
            evidence = [
                {"file": f"{each['document']}.pdf", "page": each["page"]}
                for each in case["evidence"]
            ]
            name = f"catalog-{part}-{case['id']}"
            if (
                case["kind"] == "answer"
                and case["category"] != paths.LEFT_OUT
                and name not in asked
                and evidence
                and all(each["file"] in files for each in evidence)
                and not reserved(part, case["id"])
            ):
                yield {
                    "id": name,
                    "group": "unused",
                    "question": case["question"],
                    "files": sorted({each["file"] for each in evidence}),
                    "evidence": evidence,
                }


def prepare() -> dict[str, Any]:
    """Select the questions once. Every later run uses the stored selection."""
    if QUESTIONS.exists():
        return dict(json.loads(QUESTIONS.read_bytes()))
    asked = [
        each | {"group": "asked"}
        for test in paths.ROUNDS.values()
        for each in paths.prepare(test)["questions"]
        if each["group"] == "catalog"
    ]
    files = sorted(read_pages())
    unused = unused_questions(set(files), {each["id"] for each in asked})
    documents: list[dict[str, str | None]] = []
    for each in paths.documents(files):
        name, ticker = COMPANIES[each["company"]]
        documents.append({**each, "company": name, "ticker": ticker})
    selection = {"documents": documents, "questions": [*asked, *unused]}
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(QUESTIONS, selection)
    return selection


def with_equal_pages(questions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Add the other pages that the catalog accepts for the same fact."""
    known: dict[str, list[dict[str, Any]]] = {}
    for part in range(1, paths.CATALOG_PARTS + 1):
        answers = json.loads((paths.CATALOG / f"rag-ultimate-v{part}-key.json").read_bytes())
        known |= {f"catalog-{part}-{case['id']}": case["evidence"] for case in answers["cases"]}
    result = []
    for question in questions:
        evidence = [
            each
            | {
                "also": [
                    {"file": f"{other['document']}.pdf", "page": other["page"]}
                    for other in fact.get("also_valid") or ()
                ]
            }
            for each, fact in zip(question["evidence"], known[question["id"]], strict=True)
        ]
        result.append({**question, "evidence": evidence})
    return result


def covers(question: Mapping[str, Any], pages: Set[tuple[str, int]]) -> bool:
    """Check whether every fact has its page or an equally valid one."""
    return all(
        any((page["file"], page["page"]) in pages for page in (each, *each.get("also", ())))
        for each in question["evidence"]
    )


def graded(found: Sequence[Sequence[Any]], groups: int) -> list[Sequence[Any]]:
    """Return the passages that fit into the calls of the reranking, best rank first."""
    kept: list[Sequence[Any]] = []
    used = passages = size = 0
    for each in sorted(found, key=lambda item: item[0]):
        more = each[3] + PASSAGE_OVERHEAD
        if not used or passages == GROUP_SIZE or size + more > GROUP_BYTES:
            used, passages, size = used + 1, 0, 0
        if used > groups:
            break
        passages, size = passages + 1, size + more
        kept.append(each)
    return kept


def summary(
    questions: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Count the needed pages and the questions with all of them, before any reranking."""
    known = {each["id"]: each for each in questions}
    totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in rows:
        question = known[row["id"]]
        needed = {(each["file"], each["page"]) for each in question["evidence"]}
        kept = graded(row["found"], COMPANY_GROUPS if row["companies"] else GROUPS)
        pages = {(file, page) for _, file, page, _ in kept}
        total = totals[f"{question['group']}, +{row['limit']} for each company"]
        total["questions"] += 1
        total["all pages found"] += needed <= pages
        total["all facts covered"] += covers(question, pages)
        total["pages needed"] += len(needed)
        total["pages found"] += len(needed & pages)
        total["with a company search"] += row["companies"]
        total["passages"] += len(kept)
        total["passages left out"] += len(row["found"]) - len(kept)
        total["seconds"] += row["seconds"]
    averages = ("passages", "passages left out", "seconds")
    return {
        name: {
            key: round(value / total["questions"], 1) if key in averages else int(value)
            for key, value in total.items()
        }
        for name, total in totals.items()
    }


def selection_summary(
    questions: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Count the needed pages among the passages that Luna chose for the answer."""
    # A question that failed before is asked again, so its last row counts.
    last = {(row["variant"], row["id"]): row for row in rows}
    result: dict[str, Any] = {}
    complete: dict[str, set[str]] = {}
    for variant in dict.fromkeys(row["variant"] for row in rows):
        counts: Counter[str] = Counter()
        complete[variant] = set()
        for question in questions:
            row = last.get((variant, question["id"]))
            if row is None:
                continue
            counts[row["state"].lower()] += 1
            needed = {(each["file"], each["page"]) for each in question["evidence"]}
            pages = {(file, page) for file, page in row.get("pages", ())}
            counts["pages needed"] += len(needed)
            counts["pages chosen"] += len(needed & pages)
            counts["all pages chosen"] += needed <= pages
            if covers(question, pages):
                complete[variant].add(question["id"])
        result[variant] = dict(counts) | {"all facts covered": len(complete[variant])}
    first = next(iter(complete), None)
    for variant, names in complete.items():
        if first is not None and variant != first:
            result[variant] |= {
                f"won against {first}": len(names - complete[first]),
                f"lost against {first}": len(complete[first] - names),
            }
    return result


def unselected(questions: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]) -> int:
    """Count the selections that Luna still has to make before the variants can be compared."""
    done = {(row["variant"], row["id"]) for row in rows if row["state"] == "SELECTED"}
    names = {each["id"] for each in questions}
    return sum((variant, name) not in done for variant in SELECTION_VARIANTS for name in names)


def for_luna(selection: Mapping[str, Any]) -> dict[str, Any]:
    """Ask only the questions that the goal counts."""
    questions = [each for each in selection["questions"] if each["group"] == "unused"]
    return {"documents": selection["documents"], "questions": questions}


def read_rows(rehearsal: bool, luna: bool = False, arm: str = ARM) -> list[dict[str, Any]]:
    folder = FOLDER / "rehearsal" if rehearsal else FOLDER
    path = folder / f"{'selected' if luna else 'found'}-{arm}.jsonl"
    if not path.exists():
        sys.exit("There is no result yet.")
    return [json.loads(line) for line in path.read_text().splitlines()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="two questions, no provider call")
    mode.add_argument("--live", action="store_true", help="embed with OpenAI, about 0.02 USD")
    mode.add_argument("--summary", action="store_true", help="count the stored results")
    parser.add_argument("--luna", action="store_true", help="let Luna choose the passages too")
    parser.add_argument("--pypdf", action="store_true", help="read the PDFs with pypdf")
    arguments = parser.parse_args()
    arm = PYPDF_ARM if arguments.pypdf else ARM
    selection = for_luna(prepare()) if arguments.luna else prepare()
    if arguments.rehearse or arguments.live:
        if find_docker_executable() is None:
            sys.exit("Docker is required.")
        folder = FOLDER / "rehearsal" if arguments.rehearse else FOLDER
        folder.mkdir(mode=0o700, exist_ok=True)
        chosen = paths.for_rehearsal(selection) if arguments.rehearse else selection
        paths.write_input(folder, chosen)
        if arguments.rehearse:
            (folder / f"selected-{arm}.jsonl").unlink(missing_ok=True)
        try:
            paths.run_arm(
                arm,
                folder,
                rehearsal=arguments.rehearse,
                use="select" if arguments.luna else "find",
                budget=LUNA_BUDGET if arguments.luna else paths.BUDGET,
            )
        except CalledProcessError as error:
            sys.exit(f"A step stopped with code {error.returncode}.")
    elif not arguments.summary:
        groups = [each["group"] for each in selection["questions"]]
        plan = {
            "documents": len(selection["documents"]),
            "questions": {name: groups.count(name) for name in sorted(set(groups))},
            "stored in": str(QUESTIONS.relative_to(REPOSITORY_ROOT)),
            "sha256": sha256(QUESTIONS.read_bytes()).hexdigest()[:12],
        }
        print(json.dumps(plan, indent=2))
        return
    rows = read_rows(arguments.rehearse, arguments.luna, arm)
    questions = with_equal_pages(selection["questions"])
    if arguments.luna:
        print(json.dumps(selection_summary(questions, rows), indent=2))
        asked = chosen["questions"] if arguments.rehearse else selection["questions"]
        open_rows = unselected(asked, rows)
        if open_rows:
            sys.exit(f"{open_rows} selections are missing. Repeat the command to complete them.")
        print("AUSWAHL OK")
        return
    if not any(row["companies"] for row in rows):
        sys.exit("No question led to a company search.")
    print(json.dumps(summary(questions, rows), indent=2))
    print("SUCHE OK")


if __name__ == "__main__":
    main()
