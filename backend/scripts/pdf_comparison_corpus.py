"""Read the frozen evaluation cohort from the local archive in one read-only snapshot."""

import hashlib
import json
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.identity.application import FixedLocalIdentityContextProvider
from investment_research.modules.processing.application import M1_PROCESSING_PROFILE
from investment_research.modules.processing.domain import StructureBlock
from scripts.evaluation_run_artifacts import load_run
from scripts.retrieval_benchmark import BASELINE, measure
from scripts.score_portfolio_retrieval import Case

SCOPE = FixedLocalIdentityContextProvider().resolve().workspace_id


@dataclass(frozen=True)
class Question:
    key: str
    case: Case = field(repr=False)
    aliases: dict[str, UUID] = field(repr=False)


@dataclass(frozen=True)
class Document:
    id: UUID
    category: str
    blocks: tuple[StructureBlock, ...] = field(repr=False)


def cohort() -> tuple[dict[UUID, UUID], list[Question]]:
    pair = load_run(BASELINE[0]), load_run(BASELINE[1])
    results = measure(pair)
    questions = []
    versions: dict[UUID, UUID] = {}
    for i, run in enumerate(pair, 1):
        if run.scored is None:
            raise ValueError("missing frozen recording")
        sources = run.scored.snapshot.sources
        versions.update({s.document_version_id: s.document_id for s in sources})
        aliases = {s.alias: s.document_version_id for s in sources}
        for case in run.definition.cases:
            key = f"{i}{case.id}"
            if results[key].page_anchored:
                questions.append(Question(key, case, aliases))
    if (
        len(versions) != 131
        or len(questions) != 176
        or sum(len(q.case.context_targets) for q in questions) != 231
    ):
        raise ValueError("unexpected frozen benchmark size")
    return versions, questions


def query(versions: dict[UUID, UUID]) -> str:
    # Only UUIDs from the validated recording enter this statement. No free text.
    pairs = ",".join(
        f"('{UUID(str(v))}'::uuid,'{UUID(str(d))}'::uuid)" for v, d in versions.items()
    )
    return f"""
    BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
    SET LOCAL statement_timeout = '60s';
    WITH wanted(version_id, document_id) AS (VALUES {pairs})
    SELECT json_build_array(d.id,d.document_type,a.media_type,b,
        c.structure_block_id=b.id AND c.text=b.text)
    FROM wanted w
    JOIN documents d ON d.id=w.document_id AND d.current_version_id=w.version_id
    JOIN document_versions v ON v.workspace_id=d.workspace_id AND v.id=w.version_id
        AND v.document_id=d.id
    JOIN original_artifacts a ON a.workspace_id=d.workspace_id AND a.document_version_id=v.id
        AND a.checksum_sha256=v.content_sha256
    JOIN chunk_sets s ON s.workspace_id=d.workspace_id AND s.document_version_id=v.id
        AND s.is_active
        AND s.chunker_version='{M1_PROCESSING_PROFILE.chunker_version}'
        AND s.lexical_config_version='{M1_PROCESSING_PROFILE.lexical_config_version}'
    JOIN processing_runs r ON r.workspace_id=d.workspace_id AND r.document_version_id=v.id
        AND r.id=s.processing_run_id AND r.state IN ('LEXICAL_READY','SEARCHABLE')
        AND r.chunker_version=s.chunker_version
        AND r.chunking_config_version=s.chunking_config_version
        AND r.lexical_config_version=s.lexical_config_version
    JOIN structure_blocks b ON b.workspace_id=d.workspace_id
        AND b.document_version_id=v.id
        AND b.processing_run_id=r.id
    LEFT JOIN chunks c ON c.workspace_id=d.workspace_id AND c.document_version_id=v.id
        AND c.processing_run_id=r.id AND c.chunk_set_id=s.id AND c.ordinal=b.ordinal
    WHERE d.workspace_id='{SCOPE}' AND d.lifecycle_state='ACTIVE'
    ORDER BY v.id,b.ordinal;
    ROLLBACK;
    """


class CorpusMismatchError(ValueError):
    """Only content-free diagnostic counts may be shown by the CLI."""


def decode(raw: bytes, versions: dict[UUID, UUID]) -> list[Document]:
    groups: dict[UUID, list[StructureBlock]] = defaultdict(list)
    metadata: dict[UUID, tuple[str, UUID]] = {}
    for line in raw.splitlines():
        doc, category, media, data, exact = json.loads(line)
        block = StructureBlock.model_validate(data)
        version = block.document_version_id
        locator = {
            "application/pdf": SourceLocatorKind.PDF_PAGE,
            "text/plain": SourceLocatorKind.TEXT_PASSAGE,
        }[media]
        if (
            exact is not True
            or block.workspace_id != SCOPE
            or versions.get(version) != UUID(doc)
            or block.ordinal != len(groups[version])
            or block.source_locator_kind != locator
            or metadata.setdefault(version, (category, block.processing_run_id))
            != (category, block.processing_run_id)
        ):
            raise CorpusMismatchError("ineligible or inconsistent archive output")
        groups[version].append(block)
    if groups.keys() != versions.keys():
        raise CorpusMismatchError(f"eligible archive versions {len(groups)}/{len(versions)}")
    return [Document(versions[v], metadata[v][0], tuple(groups[v])) for v in sorted(groups)]


def read_archive(versions: dict[UUID, UUID]) -> list[Document]:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "sh",
            "-c",
            'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
        ],
        input=query(versions).encode(),
        capture_output=True,
        timeout=90,
        check=True,
        cwd=Path(__file__).resolve().parents[2],
    )
    return decode(result.stdout, versions)


def fingerprint(documents: list[Document]) -> str:
    digest = hashlib.sha256()
    for doc in documents:
        digest.update(json.dumps([str(doc.id), doc.category]).encode())
        for block in doc.blocks:
            digest.update(block.model_dump_json().encode())
    return digest.hexdigest()
