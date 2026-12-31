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


def _wanted(versions: dict[UUID, UUID]) -> str:
    # Only UUIDs from the validated recording enter this statement. No free text.
    pairs = ",".join(
        f"('{UUID(str(v))}'::uuid,'{UUID(str(d))}'::uuid)" for v, d in versions.items()
    )
    return f"WITH wanted(version_id, document_id) AS (VALUES {pairs})"


def _begin(versions: dict[UUID, UUID]) -> str:
    return f"""
    BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
    SET LOCAL statement_timeout = '60s';
    {_wanted(versions)}
    """


def query(versions: dict[UUID, UUID], *, with_reports: bool = False) -> str:
    metadata = ""
    if with_reports:
        # Return one ordered metadata row per version in the same read-only
        # snapshot. The block query and decode still require complete eligibility.
        metadata = f"""
        SELECT json_build_array(v.id, v.title, coalesce((
            SELECT json_agg(json_build_array(c.id, c.normalized_name, c.ticker) ORDER BY c.id)
            FROM document_companies dc
            JOIN companies c ON c.workspace_id=dc.workspace_id AND c.id=dc.company_id
            WHERE dc.workspace_id=v.workspace_id AND dc.document_id=v.document_id
                AND dc.review_status='REVIEWED'
        ), '[]'::json))
        FROM wanted w
        JOIN document_versions v ON v.workspace_id='{SCOPE}'
            AND v.id=w.version_id AND v.document_id=w.document_id
        JOIN documents d ON d.workspace_id=v.workspace_id AND d.id=v.document_id
            AND d.current_version_id=v.id AND d.lifecycle_state='ACTIVE'
        ORDER BY v.id;
        {_wanted(versions)}
        """
    return (
        _begin(versions)
        + metadata
        + f"""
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
    )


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


def _execute(statement: str) -> bytes:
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
        input=statement.encode(),
        capture_output=True,
        timeout=90,
        check=True,
        cwd=Path(__file__).resolve().parents[2],
    )
    return result.stdout


def read_archive(versions: dict[UUID, UUID]) -> list[Document]:
    return decode(_execute(query(versions)), versions)


def fingerprint(documents: list[Document]) -> str:
    digest = hashlib.sha256()
    for doc in documents:
        digest.update(json.dumps([str(doc.id), doc.category]).encode())
        for block in doc.blocks:
            digest.update(block.model_dump_json().encode())
    return digest.hexdigest()


# Only fixed reason codes may leave the metadata probe. Stop at the first failed condition.
_CHECKS = {
    "document_unavailable": "d.id IS NULL",
    "document_inactive": "d.lifecycle_state <> 'ACTIVE'",
    "version_replaced": "d.current_version_id <> w.version_id",
    "version_unavailable": "v.id IS NULL",
    "original_unavailable": "a.id IS NULL",
    "checksum_mismatch": "a.checksum_sha256 <> v.content_sha256",
    "no_active_lexical_set": "s.id IS NULL",
    "different_chunker": f"s.chunker_version <> '{M1_PROCESSING_PROFILE.chunker_version}'",
    "run_unavailable": "r.id IS NULL",
    "run_not_ready": "r.state NOT IN ('LEXICAL_READY','SEARCHABLE')",
    "profile_mismatch": """r.chunker_version <> s.chunker_version
        OR r.chunking_config_version <> s.chunking_config_version
        OR r.lexical_config_version <> s.lexical_config_version""",
    "no_source_blocks": """NOT EXISTS (SELECT 1 FROM structure_blocks b
        WHERE b.workspace_id=d.workspace_id AND b.document_version_id=v.id
        AND b.processing_run_id=r.id)""",
}


def diagnostic_query(versions: dict[UUID, UUID]) -> str:
    checks = "\n".join(f"WHEN {condition} THEN '{reason}'" for reason, condition in _CHECKS.items())
    return (
        _begin(versions)
        + f"""
    SELECT w.version_id,CASE {checks} ELSE 'eligible' END
    FROM wanted w
    LEFT JOIN documents d ON d.id=w.document_id AND d.workspace_id='{SCOPE}'
    LEFT JOIN document_versions v ON v.workspace_id=d.workspace_id AND v.id=w.version_id
        AND v.document_id=d.id
    LEFT JOIN original_artifacts a ON a.workspace_id=d.workspace_id AND a.document_version_id=v.id
    LEFT JOIN chunk_sets s ON s.workspace_id=d.workspace_id AND s.document_version_id=v.id
        AND s.is_active
        AND s.lexical_config_version='{M1_PROCESSING_PROFILE.lexical_config_version}'
    LEFT JOIN processing_runs r ON r.workspace_id=d.workspace_id AND r.document_version_id=v.id
        AND r.id=s.processing_run_id
    ORDER BY w.version_id;
    ROLLBACK;
    """
    )


def diagnose(
    raw: bytes, versions: dict[UUID, UUID], questions: list[Question]
) -> dict[str, object]:
    reasons: dict[UUID, str] = {}
    for line in raw.decode("ascii").splitlines():
        key, reason = line.split("|")
        version = UUID(key)
        if (
            version not in versions
            or version in reasons
            or (reason != "eligible" and reason not in _CHECKS)
        ):
            raise CorpusMismatchError("invalid diagnostic row")
        reasons[version] = reason
    if reasons.keys() != versions.keys():
        raise CorpusMismatchError("incomplete diagnostic result")
    missing = {version for version, reason in reasons.items() if reason != "eligible"}
    return {
        "requested": len(versions),
        "eligible": len(versions) - len(missing),
        "missing": [
            {"position": i, "reason": reasons[v]}
            for i, v in enumerate(sorted(versions), 1)
            if v in missing
        ],
        "affected_questions": [
            q.key
            for q in questions
            if any(
                q.aliases[p.source] in missing for t in q.case.context_targets for p in t.passages
            )
        ],
    }


def diagnose_archive(versions: dict[UUID, UUID], questions: list[Question]) -> dict[str, object]:
    return diagnose(_execute(diagnostic_query(versions)), versions, questions)


# Pin the sorted recording identities before interpreting the one-based diagnostic positions.
_FROZEN_PAIRS = "29ad233dc9fadcee23e95c2853d6c16121cee06c24ed6bd008ae7bfbf696ae60"
EXCLUDED_POSITIONS = (58, 100)


def paired_cohort(versions: dict[UUID, UUID], questions: list[Question]) -> dict[UUID, UUID]:
    """Define a separate, fixed cohort. Never drop a missing row during ranking."""
    ordered = sorted(versions)
    identities = "".join(f"{v}:{versions[v]}\n" for v in ordered)
    if len(ordered) != 131 or hashlib.sha256(identities.encode()).hexdigest() != _FROZEN_PAIRS:
        raise CorpusMismatchError("unexpected recording identities")
    retained = {v: versions[v] for i, v in enumerate(ordered, 1) if i not in EXCLUDED_POSITIONS}
    if any(
        q.aliases[p.source] not in retained
        for q in questions
        for target in q.case.context_targets
        for p in target.passages
    ):
        raise CorpusMismatchError("paired cohort would remove a target or alternative")
    return retained
