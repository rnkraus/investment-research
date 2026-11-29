"""Render escaped, self-contained evaluation summaries without raw questions or source text."""

from html import escape
from pathlib import Path
from statistics import median

from investment_research.modules.operations.domain import ProviderOperationKind
from scripts.evaluate_portfolio import compare_saved
from scripts.evaluation_profiles import checked_repository_file
from scripts.evaluation_run_artifacts import RunArtifactError, SavedRun
from scripts.evaluation_usage import UsageSummary
from scripts.portfolio_snapshots import (
    EVIDENCE_TOP_K,
    RecordedSelection,
    evidence_ranks,
    selection_key,
)
from scripts.score_portfolio_retrieval import Case

_RANK_LABELS = {
    "lexical": "Keyword",
    "dense": "Vector",
    "rrf": "RRF",
    "structured": "Structured",
    "before_preflight": "Before context preflight",
}

_STYLE = """
body{font:16px/1.5 system-ui,sans-serif;color:#17202e;background:#f5f7fa;margin:0}
main{max-width:1200px;margin:auto;padding:32px}h1,h2{line-height:1.2}
.notice,section{background:white;border:1px solid #dbe1e8;border-radius:12px;
padding:20px;margin:20px 0}
.notice{border-left:5px solid #60758c}.scroll{overflow:auto}
table{width:100%;border-collapse:collapse}th,td{text-align:left;vertical-align:top;
padding:12px;border-bottom:1px solid #dbe1e8}
th{background:#eef2f7}td{overflow-wrap:anywhere}.green{color:#14532d;background:#dcfce7}
.orange{color:#7c2d12;background:#ffedd5}.red{color:#7f1d1d;background:#fee2e2}
.gray{color:#334155;background:#e2e8f0}
.badge{display:inline-block;padding:3px 9px;border-radius:6px;font-weight:600}
code{font-size:.9em}dt{font-weight:600}dd{margin:0 0 12px}.small{font-size:.9em;color:#465568}
@media(max-width:700px){main{padding:16px}th,td{padding:8px}h1{font-size:1.7rem}}
"""


def text(value: object) -> str:
    return escape(str(value), quote=True)


def badge(label: str, color: str) -> str:
    return f'<span class="badge {color}">{text(label)}</span>'


def document(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
        f"<title>{text(title)}</title><style>{_STYLE}</style></head><body><main>"
        f"<h1>{text(title)}</h1>"
        '<p class="notice">Colors measure recorded retrieval-marker coverage only. '
        "They do not establish correct answers, supported claims, citations or abstention. "
        "Archive discovery and answer quality require manual review. "
        "No provider calls were made to produce this report.</p>" + body + "</main></body></html>\n"
    )


def token_text(usage: UsageSummary | None) -> str:
    if usage is None:
        return "Not captured by this runner version"
    if usage.total("unknown_attempts") and not usage.total("reported_attempts"):
        return "Unknown"
    if usage.total("unmetered_attempts") == usage.total("attempts") and usage.groups:
        return "Not applicable (database)"
    suffix = " (known part)" if usage.total("unknown_attempts") else ""
    return f"{usage.total('input_tokens')} / {usage.total('output_tokens')}{suffix}"


def cost_text(usage: UsageSummary | None) -> str:
    if usage is None:
        return "Not captured by this runner version"
    if usage.total("unknown_attempts") and not usage.total("reported_attempts"):
        return "Unknown"
    if usage.total("unmetered_attempts") == usage.total("attempts") and usage.groups:
        return "Excluded database charges"
    suffix = " (known part)" if usage.total("unknown_attempts") else ""
    return f"USD {usage.total('estimated_usage_cost_micro_usd') / 1_000_000:.6f}{suffix}"


def completeness_text(usage: UsageSummary | None) -> str:
    if usage is None:
        return "Not captured"
    return (
        f"{usage.total('reported_attempts')} reported / "
        f"{usage.total('unknown_attempts')} unknown / "
        f"{usage.total('unmetered_attempts')} database requests excluded"
    )


def metadata(run: SavedRun, heading: str) -> str:
    rows = run.scored.rows if run.scored else ()
    cases = {case.id: case for case in run.definition.cases}
    answers = [row for row in rows if cases[row.case].kind == "answer"]
    complete = sum(all(evidence_ranks(cases[row.case], row).values()) for row in answers)
    timings = [item.elapsed_ms for item in run.observations]
    profile = run.definition.profile
    settings = run.manifest.plan.settings
    usage = run.manifest.provider_usage
    values: dict[str, object] = {
        "Run status": run.manifest.status,
        "Recorded / planned observations": f"{len(run.observations)} / {len(run.expected_keys)}",
        "Execution failures": run.manifest.failed_observations,
        "Answer contexts with all expected markers": f"{complete} / {len(answers)}",
        "Execution mode": profile.mode,
        "Research scope": settings.scope,
        "Answer / evidence-check model": (
            f"{profile.models.answer} / {profile.models.evidence_check}"
        ),
        "Lexical / reranking": f"{settings.lexical_strategy} / {settings.reranking}",
        "Neighbors / pages / company priority": (
            f"{settings.text_neighbors} / {settings.page_expansion} / {settings.company_priority}"
        ),
        "Query decomposition": settings.effective_query_decomposition_mode.value,
        "Query planning attempts": (
            sum(
                group.attempts
                for group in usage.groups
                if group.role == ProviderOperationKind.QUERY_PLANNING
            )
            if usage is not None
            else "Not captured"
        ),
        "Lexical / dense candidate limits": (
            f"{settings.rag.retrieval.lexical_candidate_limit} / "
            f"{settings.rag.retrieval.dense_candidate_limit}"
        ),
        "Generation input overhead limit": settings.rag.generation.input_overhead_limit,
        "Context limits": (
            f"{settings.rag.context.chunk_limit} chunks / "
            f"{settings.rag.context.character_limit} characters"
        ),
        "Provider attempts": run.manifest.provider_calls,
        "Model cost reservation (not billed cost)": (
            f"USD {run.manifest.reserved_model_cost_micro_usd / 1_000_000:.6f}"
        ),
        "Provider-reported input / output tokens": token_text(run.manifest.provider_usage),
        "Estimated usage cost (not provider invoice)": cost_text(run.manifest.provider_usage),
        "Usage capture": completeness_text(run.manifest.provider_usage),
        "Median / sum of recorded request durations": (
            f"{median(timings):g} ms / {sum(timings)} ms" if timings else "Not recorded"
        ),
        "Code identity": run.manifest.code_sha256,
        "Catalog identity": run.manifest.catalog_sha256,
    }
    return (
        f"<section><h2>{text(heading)}</h2><dl>"
        + "".join(
            f"<dt>{text(label)}</dt><dd>{text(value)}</dd>" for label, value in values.items()
        )
        + "</dl><p class=small>Request durations exclude setup and report generation. "
        "Pinecone database query charges are excluded from the model reservation.</p></section>"
    )


def _marker_cell(case: Case, row: RecordedSelection) -> str:
    found = evidence_ranks(case, row)
    if case.kind == "abstention" or not found:
        label = badge("Manual review", "gray")
    else:
        count = sum(bool(ranks) for ranks in found.values())
        color = "green" if found and count == len(found) else "orange" if count else "red"
        label = badge(f"{count}/{len(found)} markers", color)
    lines = []
    for target in case.context_targets:
        ranks = found[target.id]
        candidates = row.candidate_evidence_ranks
        stages = candidates[target.id] if candidates is not None else {}
        if ranks and ranks[0] <= EVIDENCE_TOP_K:
            outcome = badge("Top 8", "green")
        elif ranks or stages:
            outcome = badge("Retrieved outside top 8", "orange")
        elif candidates is None and row.archive_mode is None:
            outcome = badge("Outside recorded context", "gray")
        else:
            outcome = badge("Not retrieved in recorded results", "red")
        place = target.source
        if target.pages:
            place += " · " + " / ".join(f"p. {page}" if page else "text" for page in target.pages)
        if target.chunk_id is not None:
            place += " · exact chunk"
        rank_label = "Result" if row.archive_mode else "Final context"
        detail = [f"{rank_label} #{', #'.join(map(str, ranks))}" if ranks else f"{rank_label} —"]
        detail.extend(
            f"{_RANK_LABELS[stage]} #{', #'.join(map(str, stages[stage]))}"
            for stage in _RANK_LABELS
            if stage in stages
        )
        if candidates is None and row.archive_mode is None:
            detail.append("Candidate ranks not recorded")
        lines.append(
            f"<div><strong>{text(target.id)}</strong> · {text(place)}<br>{outcome}"
            f"<br><small>{text(' · '.join(detail))}</small></div>"
        )
    return label + "".join(lines)


def render_run(run: SavedRun) -> str:
    observations = {item.key: item for item in run.observations}
    selections = {selection_key(row): row for row in run.scored.rows} if run.scored else {}
    cases = {case.id: case for case in run.definition.cases}
    usage_by_case: dict[tuple[str, str | None, int], UsageSummary] = {
        item.key: item.usage for item in run.manifest.usage_by_case
    }
    source_labels = {
        source.alias: source.alias
        if source.alias in run.definition.catalog.sources
        else f"Other source {index}"
        for index, source in enumerate(run.scored.snapshot.sources if run.scored else (), 1)
    }
    lines = []
    for key in run.expected_keys:
        case_id, mode, repetition = key
        observed, row = observations.get(key), selections.get(key)
        usage = usage_by_case.get(key)
        if observed is None:
            execution = (
                badge("Interrupted", "orange") if usage is not None else badge("Not run", "gray")
            )
        else:
            execution = badge(
                "Execution failed" if observed.status == "failed" else "Recorded",
                "red" if observed.status == "failed" else "gray",
            )
        markers = (
            badge("No context recorded", "gray")
            if row is None
            else _marker_cell(cases[case_id], row)
        )
        locations = (
            "; ".join(
                f"{source_labels[item.source]} p.{item.page}"
                if item.page is not None
                else source_labels[item.source]
                for item in row.selected
            )
            if row
            else ""
        )
        values = (
            text(f"{case_id} · {mode or 'research'} · repeat {repetition}"),
            execution,
            markers,
            text(observed.status if observed else "Not run"),
            text(f"{observed.elapsed_ms} ms" if observed else "—"),
            text(locations or "No selected passages"),
            text(token_text(usage)),
            text(cost_text(usage)),
            text(completeness_text(usage)),
        )
        lines.append("<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>")
    body = "<section><h2>Per-case results</h2><p class=small>Model outcomes are recorded states, "
    body += (
        "not independent quality judgments. Company cards and title hits "
        "remain in results.jsonl.</p>"
    )
    body += (
        "<div class=scroll><table><thead><tr>"
        + "".join(
            f"<th>{label}</th>"
            for label in (
                "Case / mode",
                "Execution",
                "Retrieval evidence",
                "Recorded outcome",
                "Duration",
                "Selected sources",
                "Known input / output tokens",
                "Estimated usage cost",
                "Usage capture",
            )
        )
        + "</tr></thead><tbody>"
        + "".join(lines)
        + "</tbody></table></div></section>"
    )
    body += metadata(run, "Recorded configuration and execution") + usage_roles(run)
    return document("Evaluation report", body)


def usage_roles(run: SavedRun) -> str:
    lines = []
    for case in run.manifest.usage_by_case:
        for role in case.usage.groups:
            usage = UsageSummary(groups=(role,))
            values = (
                f"{case.case} · {case.archive_mode or 'research'} · repeat {case.repetition}",
                role.role,
                f"{role.provider} / {role.model or '—'}",
                str(role.attempts),
                str(role.failed_attempts),
                token_text(usage),
                cost_text(usage),
                f"USD {role.reserved_micro_usd / 1_000_000:.6f}",
                completeness_text(usage),
            )
            lines.append("<tr>" + "".join(f"<td>{text(value)}</td>" for value in values) + "</tr>")
    if not lines:
        return ""
    headers = (
        "Case",
        "Role",
        "Provider / model",
        "Attempts",
        "Failed",
        "Known input / output tokens",
        "Estimated usage cost",
        "Reservation",
        "Usage capture",
    )
    return (
        "<section><h2>Provider usage by role and model</h2><p class=small>"
        "Estimates use provider-reported usage and the recorded application price policy. "
        "Failed or unfinished model attempts without usage remain unknown. "
        "Reservations are retained independently; Pinecone database charges are excluded. "
        "No provider invoice is verified.</p>"
        "<div class=scroll><table><thead><tr>"
        + "".join(f"<th>{label}</th>" for label in headers)
        + "</tr></thead><tbody>"
        + "".join(lines)
        + "</tbody></table></div></section>"
    )


def render_comparison(baseline: SavedRun, candidate: SavedRun) -> str:
    if baseline.scored is None or candidate.scored is None:
        raise RunArtifactError("comparison requires recorded selections in both runs")
    if baseline.manifest.status != "completed" or candidate.manifest.status != "completed":
        raise RunArtifactError("comparison requires completed runs")
    if len(baseline.scored.rows) != len(baseline.expected_keys) or len(
        candidate.scored.rows
    ) != len(candidate.expected_keys):
        raise RunArtifactError("comparison requires every planned context in both runs")
    comparison = compare_saved(candidate.scored, baseline.scored)
    changes = comparison["comparisons"]
    if not isinstance(changes, list):
        raise RunArtifactError("comparison did not produce rows")
    before = {selection_key(row): row for row in baseline.scored.rows}
    after = {selection_key(row): row for row in candidate.scored.rows}
    cases = {case.id: case for case in candidate.definition.cases}
    bt = {item.key: item.elapsed_ms for item in baseline.observations}
    ct = {item.key: item.elapsed_ms for item in candidate.observations}
    bs = {item.key: item.status for item in baseline.observations}
    cs = {item.key: item.status for item in candidate.observations}
    bu = {item.key: item.usage for item in baseline.manifest.usage_by_case}
    cu = {item.key: item.usage for item in candidate.manifest.usage_by_case}
    lines = []
    for change in changes:
        key = change["case"], change["archive_mode"], change["repetition"]
        old, new = before[key], after[key]
        delta = (
            "Gained: "
            + ", ".join(change["gained_evidence_markers"] or ["none"])
            + "; lost: "
            + ", ".join(change["lost_evidence_markers"] or ["none"])
        )
        ranks = "; ".join(
            f"{name}: {value['before']} → {value['after']}"
            for name, value in change["rank_changes"].items()
        )
        pool = (
            "not recorded"
            if change["same_candidate_pool"] is None
            else str(change["same_candidate_pool"])
        )
        values = (
            text(f"{key[0]} · {key[1] or 'research'} · repeat {key[2]}"),
            _marker_cell(cases[key[0]], old),
            _marker_cell(cases[key[0]], new),
            text(delta + ("; ranks: " + ranks if ranks else "")),
            text(f"+{len(change['added_passages'])} / -{len(change['removed_passages'])}"),
            text(f"{bt.get(key, '—')} → {ct.get(key, '—')} ms"),
            text(f"{bs[key]} → {cs[key]}"),
            text(pool),
            text(f"{token_text(bu.get(key))} → {token_text(cu.get(key))}"),
            text(f"{cost_text(bu.get(key))} → {cost_text(cu.get(key))}"),
        )
        lines.append("<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>")
    body = metadata(baseline, "Baseline") + metadata(candidate, "Candidate")
    body += "<section><h2>Recorded differences</h2><p>Observed differences do not prove a causal "
    body += (
        "improvement or better answers. Inspect model/configuration versions "
        "and candidate-pool control.</p>"
    )
    body += (
        "<div class=scroll><table><thead><tr>"
        + "".join(
            f"<th>{label}</th>"
            for label in (
                "Case / mode",
                "Before",
                "After",
                "Evidence changes",
                "Added / removed passages",
                "Duration",
                "Recorded outcome",
                "Same candidate pool",
                "Known tokens before / after",
                "Estimated usage cost before / after",
            )
        )
        + "</tr></thead><tbody>"
        + "".join(lines)
        + "</tbody></table></div></section>"
    )
    return document("Evaluation comparison", body)


def write_report(reference: str, rendered: str) -> Path:
    path = checked_repository_file(reference, subtree="outputs", suffixes=(".html",))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(rendered)
    return path
