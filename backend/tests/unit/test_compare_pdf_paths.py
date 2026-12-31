"""Checks of the comparison of both PDF paths. They need no Docker and no provider."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from investment_research import bootstrap
from investment_research.composition_options import ApiCompositionOptions
from investment_research.infrastructure.search.deterministic_index import (
    DeterministicSqliteDenseIndex,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.application import (
    M1_PROCESSING_PROFILE,
    PDF_PROCESSING_PROFILE,
    PDF_SEARCH_CONTEXT_PROFILE,
)
from investment_research.modules.processing.domain import ProcessingState
from investment_research.modules.processing.ports import DocumentParserError, ParserTransportError
from investment_research.modules.search.application import build_dense_index_vector
from investment_research.modules.search.contracts import (
    M1_EMBEDDING_DIMENSIONS,
    DenseIndexWriteRequest,
    DenseRetrievalQuery,
    EmbeddingVector,
)
from investment_research.modules.search.domain import RetrievalFilters
from scripts import compare_pdf_paths as compare
from scripts import pdf_path_probe as probe

CONTEXT = WorkspaceContext(user_id=uuid4(), workspace_id=uuid4())
CONFIG = M1_PROCESSING_PROFILE.embedding_config_version
FIRST, SECOND = compare.ROUNDS[1], compare.ROUNDS[2]
INDEX_CONFIG = M1_PROCESSING_PROFILE.dense_index_config_version


def vector(*values: float) -> tuple[float, ...]:
    return (*values, *([0.0] * (M1_EMBEDDING_DIMENSIONS - len(values))))


def question(group: str = "own", **more: Any) -> dict[str, Any]:
    return {
        "id": f"{group}-1",
        "group": group,
        "question": "What was revenue for the three months ended June 30, 2026?",
        "files": ["a.pdf"],
        "evidence": [{"file": "a.pdf", "page": 2, "markers": []}],
        "value": "1234",
        "others": ["987"],
        **more,
    }


def test_the_local_retriever_ranks_like_the_acceptance_index(tmp_path: Path) -> None:
    index = DeterministicSqliteDenseIndex(tmp_path / "index.sqlite3")
    versions = [uuid4(), uuid4()]
    chunks = [uuid4(), uuid4(), uuid4()]
    written = [
        build_dense_index_vector(
            CONTEXT,
            chunk_id=chunk,
            document_version_id=version,
            chunk_set_id=uuid4(),
            embedding=EmbeddingVector(
                input_id=chunk, embedding_config_version=CONFIG, values=vector(*values)
            ),
            dense_index_config_version=INDEX_CONFIG,
        )
        for chunk, version, values in zip(
            chunks, [versions[0], versions[1], versions[1]], [(3, 1), (1, 1), (0, 2)], strict=True
        )
    ]
    index.upsert(
        CONTEXT,
        DenseIndexWriteRequest(dense_index_config_version=INDEX_CONFIG, vectors=tuple(written)),
    )
    local = probe.LocalDenseRetriever(index.database_path)

    def query(scope: tuple[UUID, ...] | None) -> DenseRetrievalQuery:
        return DenseRetrievalQuery(
            query_vector=vector(1, 0.2),
            filters=RetrievalFilters(),
            embedding_config_version=CONFIG,
            dense_index_config_version=INDEX_CONFIG,
            candidate_limit=2,
            document_version_ids=scope,
        )

    for scope in (None, (versions[1],)):
        expected, found = (each.retrieve(CONTEXT, query(scope)) for each in (index, local))
        assert [hit.chunk_id for hit in found] == [hit.chunk_id for hit in expected]
        assert [hit.raw_score for hit in found] == pytest.approx(
            [hit.raw_score for hit in expected]
        )
    assert local.retrieve(CONTEXT, query(())) == ()


@pytest.mark.parametrize("arm", ["old", "new"])
def test_the_composition_is_replaced_only_for_the_run(
    arm: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe, "DATA", tmp_path)

    def wired(name: str) -> Any:
        return getattr(bootstrap, name)

    before = wired("create_openai_embedding_provider")
    with probe.composition(arm, rehearsal=False):
        expected = PDF_SEARCH_CONTEXT_PROFILE if arm == "new" else M1_PROCESSING_PROFILE
        assert wired("PDF_PROCESSING_PROFILE") == expected
        assert wired("create_openai_embedding_provider") is before
        writer = wired("create_pinecone_dense_index_writer")(
            api_key="", index_host="", operation_timeout_seconds=1
        )
        assert isinstance(writer, DeterministicSqliteDenseIndex)
    with probe.composition(arm, rehearsal=True):
        assert wired("create_openai_embedding_provider") is not before
    assert wired("PDF_PROCESSING_PROFILE") is PDF_PROCESSING_PROFILE
    assert wired("create_openai_embedding_provider") is before


@pytest.mark.parametrize("rehearsal", [True, False])
def test_only_a_live_run_can_reach_a_model_key(rehearsal: bool, tmp_path: Path) -> None:
    environment = compare.compose_environment("new", {}, tmp_path, rehearsal=rehearsal)
    placeholder = str(tmp_path / "placeholder")
    assert all(environment[name] == placeholder for name in compare.INDEX_KEYS)
    replaced = [environment.get(name) == placeholder for name in compare.PROVIDER_KEYS]
    assert all(replaced) if rehearsal else not any(replaced)
    assert environment["COMPOSE_DISABLE_ENV_FILE"] == "1"
    assert environment["INVESTMENT_RESEARCH_PROVIDER_MONTHLY_BUDGET_MICRO_USD"] == "1000000"


def test_only_the_new_path_reads_images(tmp_path: Path) -> None:
    environments = []
    for arm in compare.ARMS:
        keys = tmp_path / arm
        keys.mkdir()
        environments.append(compare.compose_environment(arm, {}, keys, rehearsal=True))
    old, new = environments
    for name in ("INVESTMENT_RESEARCH_PDF_IMAGE_TEXT", "INVESTMENT_RESEARCH_PDF_IMAGE_EVIDENCE"):
        assert (old[name], new[name]) == ("false", "true")
    assert "image-text" not in old["COMPOSE_PROFILES"]
    assert "image-text" in new["COMPOSE_PROFILES"]


def test_the_containers_get_no_expected_answer(tmp_path: Path) -> None:
    selection = {"documents": [], "questions": [question(expected="secret", facts=["secret"])]}
    compare.write_input(tmp_path, selection)
    text = (tmp_path / "input.json").read_text()
    assert set(json.loads(text)["questions"][0]) == {"id", "question"}
    assert "secret" not in text


@pytest.mark.parametrize(
    ("state", "answer", "expected"),
    [
        ("STREAMED", "Revenue was $1,234 in the quarter ended June 30, 2026.", "right"),
        ("STREAMED", "Revenue was $987.", "other value"),
        ("STREAMED", "Revenue rose from $987 to $1,234.", "to read"),
        ("INSUFFICIENT", None, "withheld"),
        ("REJECTED", None, "withheld"),
        ("FAILED", None, "failed"),
    ],
)
def test_table_values_are_compared(state: str, answer: str | None, expected: str) -> None:
    assert compare.verdict(question(), {"state": state, "answer": answer}) == expected


def test_free_answers_are_read_and_refusals_count_for_unanswerable_questions() -> None:
    free = {key: value for key, value in question("catalog").items() if key != "value"}
    refused = {"state": "INSUFFICIENT", "answer": None}
    assert compare.verdict(free, {"state": "STREAMED", "answer": "Text"}) == "to read"
    assert compare.verdict(free, refused) == "withheld"
    assert compare.verdict(free | {"group": "abstention"}, refused) == "right"


def test_a_failed_question_is_asked_again(tmp_path: Path) -> None:
    path = tmp_path / "answers-old.jsonl"
    rows = [{"id": "a", "state": "STREAMED"}, {"id": "b", "state": "FAILED"}]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert list(probe.finished(path)) == ["a"]
    assert list(probe.finished(tmp_path / "missing.jsonl")) == []


def test_questions_are_spread_over_pages_and_rows() -> None:
    pool = [
        question(label=f"row {row}", page=page, file="a.pdf", question=f"{page} {row} {column}")
        for page in (1, 2)
        for row in range(3)
        for column in range(2)
    ]
    picked = list(compare.chosen(FIRST, pool, "image", 4, 2))
    assert [each["evidence"][0]["page"] for each in picked].count(1) == 2
    assert picked == list(compare.chosen(FIRST, list(reversed(pool)), "image", 4, 2))
    with pytest.raises(ValueError, match="only 4"):
        list(compare.chosen(FIRST, pool, "image", 5, 2))


def test_rounds_keep_their_files_apart_and_choose_differently() -> None:
    assert FIRST.questions != SECOND.questions
    assert FIRST.folder not in SECOND.folder.parents
    assert FIRST.rank("a") != SECOND.rank("a")
    assert SECOND.rank("a") == SECOND.rank("a")
    assert len({each.folder for each in compare.ROUNDS.values()}) == len(compare.ROUNDS)
    assert len({each.name for each in compare.ROUNDS.values()}) == len(compare.ROUNDS)


@pytest.mark.parametrize("number", [3, 4, 5])
def test_a_table_round_runs_only_the_table_path_and_its_reader_uses_the_new_parts(
    number: int,
) -> None:
    tables = compare.ROUNDS[number]
    assert FIRST.arms == SECOND.arms == ("old", "new")
    assert tables.arms == ("tables",) and tables.budget == 500_000
    assert set(probe.ANSWER_OPTIONS) <= set(probe.ARMS)
    options = ApiCompositionOptions(**probe.ANSWER_OPTIONS["tables"])
    assert options.table_headings and options.passage_labels and options.company_search == 40
    assert not options.image_evidence
    # The old arms keep the options from before the change to PDFium.
    for arm in ("old", "current"):
        old = ApiCompositionOptions(**probe.ANSWER_OPTIONS[arm])
        assert not (old.table_headings or old.passage_labels or old.image_evidence)


def test_a_new_table_question_uses_the_heading_and_value_of_its_column() -> None:
    value = {
        "group": "continued",
        "file": "Example-FY2026-Release.pdf",
        "page": 7,
        "label": "Net income",
        "values": ["$1,234", "987"],
        "index": 1,
        "column": "Three Months Ended June 28, 2025",
    }
    [found] = compare.new_table_questions(SECOND, [value])
    assert found["id"] == "continued-1"
    assert "for the three months ended June 28, 2025?" in found["question"]
    assert (found["value"], found["others"]) == ("987", ["1234"])
    assert found["evidence"] == [{"file": value["file"], "page": 7, "markers": []}]


def test_the_second_round_repeats_no_catalog_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kinds = ["answer"] * 16 + ["abstention"] * 6
    for part in range(1, compare.CATALOG_PARTS + 1):
        cases = [
            {"id": f"Q{number}", "kind": kind, "question": f"{part} {number}", "document_scope": []}
            for number, kind in enumerate(kinds)
        ]
        keys = [
            {
                "id": each["id"],
                "category": "table",
                "answer": "",
                "required_facts": [],
                "typical_errors": [],
                "evidence": [],
            }
            for each in cases
        ]
        catalog = tmp_path / f"rag-ultimate-v{part}"
        catalog.with_suffix(".json").write_text(json.dumps({"sources": {}, "cases": cases}))
        Path(f"{catalog}-key.json").write_text(json.dumps({"cases": keys}))
    monkeypatch.setattr(compare, "CATALOG", tmp_path)
    first = {each["id"] for each in compare.catalog_questions(FIRST, [])}
    second = {each["id"] for each in compare.catalog_questions(SECOND, [], first)}
    assert (len(first), len(second)) == (60, 40)
    assert not first & second


def test_a_rehearsal_fails_if_no_row_from_an_image_arrives(tmp_path: Path) -> None:
    results = tmp_path / "rehearsal-new.jsonl"

    def write(kind: str) -> None:
        rows = [
            {"id": "own-1", "context": [{"kind": "PDF_PAGE"}]},
            {"id": "image-1", "context": [{"kind": "PDF_PAGE"}, {"kind": kind}]},
        ]
        results.write_text("".join(json.dumps(row) + "\n" for row in rows))

    write("PDF_IMAGE_REGION")
    probe.require_image_sources(results)
    write("PDF_PAGE")
    with pytest.raises(SystemExit, match="image-1"):
        probe.require_image_sources(results)


def test_the_count_of_citable_parts_reads_their_table() -> None:
    assert "FROM image_evidence GROUP BY" in " ".join(str(probe.PARTS_PER_PAGE).split())


def test_a_pdf_without_text_does_not_stop_the_import() -> None:
    worker, job = MagicMock(), MagicMock()
    execute = worker.execute_processing_job_service.execute
    execute.side_effect = DocumentParserError("isolated parser rejected the document")
    assert probe.import_state(worker, job) is ProcessingState.FAILED
    execute.side_effect = ParserTransportError("isolated parser failed internally")
    with pytest.raises(ParserTransportError):
        probe.import_state(worker, job)
