"""Compare the whole way from PDF to checked answer, as it runs today and with the new parts.

Without an option, the script selects the questions and prints the plan. It needs no Docker and
costs nothing. --rehearse runs a few documents through both paths without a provider key.
--live answers all questions with Luna, which costs money, at most BUDGET for each path. Both use
disposable Compose projects and never touch the local app, its database or the Pinecone index.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from scripts import pdf_table_answer_trial as tables
from scripts.docker_secrets import COMPOSE_SECRET_FILES, disposable_compose_secret_environment
from scripts.evaluation_profiles import REPOSITORY_ROOT
from scripts.pdf_docling_trial import save
from scripts.pdf_image_search_trial import find_files, stored_lines
from scripts.pdf_ocr_trial import LOCAL
from scripts.pdf_table_search_trial import company_of, read_pages
from scripts.pdf_text_table_trial import EARLIER_PAGES, FILES, HEADINGS, ORIGINALS
from scripts.verify_postgres import (
    COMPOSE_FILE,
    find_docker_executable,
    generate_disposable_password,
    run_command,
)

FOLDER = LOCAL / "pdf-paths"
QUESTIONS = FOLDER / "questions.json"
CATALOG = REPOSITORY_ROOT / "eval" / "local"
LIVE_FILE = REPOSITORY_ROOT / "compose.m1-live.yaml"
ARMS = ("old", "new")
# Micro-USD for each path. The application refuses a call that could exceed its monthly budget.
BUDGET = 1_000_000
CATALOG_PARTS = 5
ANSWERS_PER_PART, ABSTENTIONS_PER_PART = 10, 2
TABLE_GROUPS = {"continued": 15, "own": 10}
IMAGE_QUESTIONS, IMAGE_QUESTIONS_PER_PAGE = 15, 2
# These questions expect that a scanned release is unreadable. The new path may read it.
LEFT_OUT = "ingestion-gap"
REHEARSED_PER_GROUP = 1
COMPANIES = {"META": "Meta", "NVDA": "NVIDIA", "asml": "ASML"}
PROVIDER_KEYS = (
    "INVESTMENT_RESEARCH_OPENAI_QUERY_API_KEY_SECRET_FILE",
    "INVESTMENT_RESEARCH_OPENAI_GENERATION_API_KEY_SECRET_FILE",
    "INVESTMENT_RESEARCH_OPENAI_DOCUMENT_API_KEY_SECRET_FILE",
)
INDEX_KEYS = (
    "INVESTMENT_RESEARCH_PINECONE_QUERY_API_KEY_SECRET_FILE",
    "INVESTMENT_RESEARCH_PINECONE_INDEX_API_KEY_SECRET_FILE",
)


def rank(*parts: object) -> str:
    """Order by a hash, so that nobody chooses the questions."""
    return sha256("|".join(map(str, ("pdf-paths-1", *parts))).encode()).hexdigest()


def catalog_questions(files: Sequence[str]) -> Iterator[dict[str, Any]]:
    """Take the same number from each part of the local catalog."""
    for part in range(1, CATALOG_PARTS + 1):
        catalog = json.loads((CATALOG / f"rag-ultimate-v{part}.json").read_bytes())
        answers = json.loads((CATALOG / f"rag-ultimate-v{part}-key.json").read_bytes())
        keys = {each["id"]: each for each in answers["cases"]}
        pools: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for case in catalog["cases"]:
            named = [f"{catalog['sources'][alias]}.pdf" for alias in case["document_scope"]]
            if keys[case["id"]]["category"] != LEFT_OUT and all(each in files for each in named):
                pools[case["kind"]].append(case)
        for kind, wanted in (("answer", ANSWERS_PER_PART), ("abstention", ABSTENTIONS_PER_PART)):
            pool = sorted(pools[kind], key=lambda case: rank(part, case["id"]))
            if len(pool) < wanted:
                raise ValueError(f"only {len(pool)} {kind} questions in part {part}")
            for case in pool[:wanted]:
                key = keys[case["id"]]
                yield {
                    "id": f"catalog-{part}-{case['id']}",
                    "group": "catalog" if kind == "answer" else "abstention",
                    "question": case["question"],
                    "files": [
                        f"{catalog['sources'][alias]}.pdf" for alias in case["document_scope"]
                    ],
                    "expected": key["answer"],
                    "facts": key["required_facts"],
                    "errors": key["typical_errors"],
                    "evidence": [
                        {
                            "file": f"{each['document']}.pdf",
                            "page": each["page"],
                            "markers": each["markers"],
                        }
                        for each in key["evidence"]
                    ],
                }


def table_questions(corpus: Mapping[str, Sequence[str]]) -> Iterator[dict[str, Any]]:
    """Take values that the earlier answer test did not ask for, at most one for each page."""
    asked = {each["question"] for each in json.loads(tables.QUESTIONS.read_bytes())}
    known = json.loads((LOCAL / HEADINGS).read_bytes())["columns"]
    pool: list[dict[str, Any]] = []
    for name in FILES.values():
        for page in json.loads((LOCAL / name).read_bytes())["pages"]:
            first = max(1, page["page"] - EARLIER_PAGES)
            texts = list(corpus[page["file"]][first - 1 : page["page"]])
            pool += tables.candidates(page, texts, known)
    pool = [each for each in pool if each["question"] not in asked]
    for group, wanted in TABLE_GROUPS.items():
        yield from chosen([each for each in pool if each["group"] == group], group, wanted, 1)


def image_questions(files: Mapping[int, str]) -> Iterator[dict[str, Any]]:
    """Ask for values of the reference tables that exist only as an image on their page."""
    pool = []
    for page in json.loads((LOCAL / "pdf-table-reference.json").read_bytes())["pages"]:
        place = page | {"file": files[page["pdf"]]}
        labels = Counter(row[0].casefold() for table in page["tables"] for row in table["rows"])
        for table in page["tables"]:
            for label, *values in table["rows"]:
                for index, value in enumerate(values):
                    if labels[label.casefold()] > 1 or not tables._PLAIN_AMOUNT.fullmatch(value):
                        continue
                    found = tables.entry("image", place, table["columns"], label, values, index)
                    if (
                        len(found["value"]) >= 3
                        and found["value"] not in found["others"]
                        and found["value"] not in tables.amounts(found["question"])
                    ):
                        pool.append(found)
    yield from chosen(pool, "image", IMAGE_QUESTIONS, IMAGE_QUESTIONS_PER_PAGE)


def chosen(
    pool: Sequence[dict[str, Any]], group: str, wanted: int, per_page: int
) -> Iterator[dict[str, Any]]:
    used: Counter[tuple[str, int]] = Counter()
    rows: set[tuple[str, int, str]] = set()
    picked = 0
    for each in sorted(pool, key=lambda item: rank(item["question"])):
        place = each["file"], each["page"]
        if picked == wanted:
            return
        if used[place] == per_page or (*place, each["label"]) in rows:
            continue
        used[place] += 1
        rows.add((*place, each["label"]))
        picked += 1
        yield {
            "id": f"{group}-{picked}",
            "group": group,
            "question": each["question"],
            "files": [each["file"]],
            "value": each["value"],
            "others": each["others"],
            "evidence": [{"file": each["file"], "page": each["page"], "markers": []}],
        }
    if picked < wanted:
        raise ValueError(f"only {picked} questions in group {group}")


def documents(files: Sequence[str]) -> list[dict[str, str]]:
    """Describe each PDF as the owner would when adding it to the archive."""
    result = []
    for file in files:
        name = company_of(file)
        spoken = re.search(r"transcript|earnings.call|prepared.remarks", file, re.IGNORECASE)
        result.append(
            {
                "file": file,
                "title": file.removesuffix(".pdf"),
                "company": COMPANIES.get(name, name),
                "category": "transcript" if spoken else "earnings_brief",
            }
        )
    return result


def prepare() -> dict[str, Any]:
    """Select the questions once. Every later run uses the stored selection."""
    if QUESTIONS.exists():
        return dict(json.loads(QUESTIONS.read_bytes()))
    corpus = read_pages()
    questions = [
        *catalog_questions(list(corpus)),
        *table_questions(corpus),
        *image_questions(find_files(stored_lines(), corpus)),
    ]
    selection = {"documents": documents(sorted(corpus)), "questions": questions}
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    save(QUESTIONS, selection)
    return selection


def for_rehearsal(selection: dict[str, Any]) -> dict[str, Any]:
    """Keep one question of each group and only the documents that they need."""
    questions, seen = [], Counter[str]()
    for each in selection["questions"]:
        if seen[each["group"]] < REHEARSED_PER_GROUP:
            seen[each["group"]] += 1
            questions.append(each)
    files = {file for each in questions for file in each["files"]}
    kept = [each for each in selection["documents"] if each["file"] in files]
    return {"documents": kept, "questions": questions}


def write_input(folder: Path, selection: dict[str, Any]) -> None:
    """Give the containers no expected answers."""
    questions = [{key: each[key] for key in ("id", "question")} for each in selection["questions"]]
    save(folder / "input.json", {"documents": selection["documents"], "questions": questions})


def compose_environment(
    arm: str, secrets: Mapping[str, str], keys: Path, *, rehearsal: bool
) -> dict[str, str]:
    """Pass the paths of the key files only. Pinecone always gets a placeholder."""
    placeholder = keys / "placeholder"
    placeholder.write_text("not-a-key")
    placeholder.chmod(0o444)
    replaced = (*INDEX_KEYS, *PROVIDER_KEYS) if rehearsal else INDEX_KEYS
    new = str(arm == "new").lower()
    return (
        dict(os.environ)
        | dict(secrets)
        | dict.fromkeys(replaced, str(placeholder))
        | {
            "COMPOSE_DISABLE_ENV_FILE": "1",
            "COMPOSE_PROFILES": "tools,image-text" if arm == "new" else "tools",
            "POSTGRES_DB": "investment_research",
            "POSTGRES_USER": "investment_research",
            "INVESTMENT_RESEARCH_S3_BUCKET": "pdf-path-comparison",
            "INVESTMENT_RESEARCH_WORKER_TMPFS_SIZE": "128m",
            "INVESTMENT_RESEARCH_PDF_IMAGE_TEXT": new,
            "INVESTMENT_RESEARCH_PDF_IMAGE_EVIDENCE": new,
            "INVESTMENT_RESEARCH_PINECONE_INDEX_HOST": "unused.pinecone.io",
            "INVESTMENT_RESEARCH_PROVIDER_MONTHLY_BUDGET_MICRO_USD": str(BUDGET),
            "INVESTMENT_RESEARCH_RESEARCH_PROFILE": "m1-5-citable-units",
        }
    )


def probe_command(compose: Sequence[str], step: str, arm: str, folder: Path) -> list[str]:
    """Run one step in the container of the worker or the API, with read access to the PDFs."""
    service = "worker" if step == "import" else "api"
    mounts = [
        f"{REPOSITORY_ROOT}/backend/scripts:/evaluation/backend/scripts:ro",
        f"{folder}:/evaluation-data",
    ]
    if step == "import":
        mounts.append(f"{ORIGINALS}:/originals:ro")
    command = [*compose, "run", "--rm", "--no-deps", "--no-TTY"]
    command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for mount in mounts:
        command += ["--volume", mount]
    command += ["--workdir", "/evaluation/backend", "--entrypoint", "/app/.venv/bin/python"]
    return [*command, service, "-m", "scripts.pdf_path_probe", step, arm]


def run_arm(arm: str, folder: Path, *, rehearsal: bool) -> None:
    """Build, use and always remove the project of one path."""
    project = f"investment-research-path-check-{arm}-{uuid4().hex[:8]}"
    compose = ["docker", "compose", "--project-name", project]
    compose += ["--file", str(COMPOSE_FILE), "--file", str(LIVE_FILE)]
    services = ["postgres", "redis", "parser", *(["ocr"] if arm == "new" else [])]
    passwords = {name: generate_disposable_password() for name in COMPOSE_SECRET_FILES}
    with (
        disposable_compose_secret_environment(passwords) as secrets,
        TemporaryDirectory(prefix="investment-research-path-keys-") as keys,
    ):
        environment = compose_environment(arm, secrets, Path(keys), rehearsal=rehearsal)

        def run(label: str, command: Sequence[str], *, check: bool = True) -> None:
            run_command(
                f"{arm}: {label}",
                command,
                working_directory=REPOSITORY_ROOT,
                environment=environment,
                check=check,
            )

        try:
            built = [*services, "migration", "seed", "worker", "api"]
            built.remove("postgres")
            run("build the images", [*compose, "build", *built])
            run("start the services", [*compose, "up", "--detach", "--wait", *services])
            run("create the workspace", [*compose, "run", "--rm", "seed"])
            run("create the bucket", [*compose, "run", "--rm", "seaweedfs-bootstrap"])
            extra = ["--rehearsal"] if rehearsal else []
            for step in ("import", "ask"):
                run(step, [*probe_command(compose, step, arm, folder), *extra])
        finally:
            run(
                "remove the project",
                [*compose, "down", "--volumes", "--remove-orphans"],
                check=False,
            )


def stored(folder: Path, name: str) -> dict[str, dict[str, Any]]:
    """Return the last stored row for each question."""
    path = folder / f"{name}.jsonl"
    rows = map(json.loads, path.read_text().splitlines()) if path.exists() else ()
    return {row["id"]: row for row in rows}


def open_questions(arm: str, selection: dict[str, Any]) -> int:
    rows = stored(FOLDER, f"answers-{arm}")
    done = {name for name, row in rows.items() if row["state"] != "FAILED"}
    return sum(each["id"] not in done for each in selection["questions"])


def found_evidence(question: dict[str, Any], row: dict[str, Any]) -> bool:
    """Check whether every expected page reached the answer model. It says nothing on the answer."""
    pages = {(each["file"], each["page"]) for each in row["context"]}
    return all((each["file"], each["page"]) in pages for each in question["evidence"])


def verdict(question: dict[str, Any], row: dict[str, Any]) -> str:
    """Compare printed table values. Everything else has to be read."""
    if row["state"] == "FAILED":
        return "failed"
    if row["state"] != "STREAMED":
        return "right" if question["group"] == "abstention" else "withheld"
    if "value" not in question:
        return "to read"
    # Dates of the question are not amounts.
    given = tables.amounts(row["answer"]) - tables.amounts(question["question"])
    if question["value"] not in given:
        return "other value"
    return "to read" if given & set(question["others"]) else "right"


def summary(selection: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for arm in ARMS:
        rows = stored(FOLDER, f"answers-{arm}")
        groups: dict[str, Counter[str]] = defaultdict(Counter)
        for question in selection["questions"]:
            if row := rows.get(question["id"]):
                groups[question["group"]][verdict(question, row)] += 1
                if question["evidence"]:
                    groups[question["group"]]["all pages found"] += found_evidence(question, row)
        result[arm] = {name: dict(counts) for name, counts in groups.items()}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rehearse", action="store_true", help="few documents, no provider call")
    mode.add_argument("--live", action="store_true", help="answer with Luna, which costs money")
    mode.add_argument("--summary", action="store_true", help="count the stored answers")
    arguments = parser.parse_args()
    selection = prepare()
    if arguments.summary:
        print(json.dumps(summary(selection), indent=2))
        return
    if not (arguments.rehearse or arguments.live):
        plan = {
            "documents": len(selection["documents"]),
            "questions": Counter(each["group"] for each in selection["questions"]),
            "highest cost in USD": len(ARMS) * BUDGET / 1_000_000,
            "sha256": sha256(QUESTIONS.read_bytes()).hexdigest()[:12],
        }
        print(json.dumps(plan, indent=2))
        return
    if find_docker_executable() is None:
        sys.exit("Docker is required.")
    folder = FOLDER / "rehearsal" if arguments.rehearse else FOLDER
    folder.mkdir(mode=0o700, exist_ok=True)
    write_input(folder, for_rehearsal(selection) if arguments.rehearse else selection)
    for arm in ARMS:
        if arguments.live and not open_questions(arm, selection):
            print(f"{arm}: all questions are answered")
            continue
        if arguments.rehearse:
            (folder / f"rehearsal-{arm}.jsonl").unlink(missing_ok=True)
        try:
            run_arm(arm, folder, rehearsal=arguments.rehearse)
        except CalledProcessError as error:
            sys.exit(f"{arm}: a step stopped with code {error.returncode}")
    if arguments.live:
        print(json.dumps(summary(selection), indent=2))


if __name__ == "__main__":
    main()
