"""Render escaped evaluation summaries and opt-in local passage reports."""

from collections.abc import Sequence
from html import escape
from pathlib import Path
from statistics import median

from investment_research.modules.evidence.contracts import ValidationFinding
from investment_research.modules.evidence.domain import ValidationRule
from investment_research.modules.operations.domain import ProviderOperationKind
from investment_research.modules.research.contracts import UnvalidatedEvidenceReference
from scripts.evaluate_portfolio import compare_saved
from scripts.evaluation_profiles import checked_repository_file
from scripts.evaluation_run_artifacts import RunArtifactError, SavedObservation, SavedRun
from scripts.evaluation_usage import UsageSummary
from scripts.portfolio_snapshots import (
    EVIDENCE_TOP_K,
    CandidateStage,
    RecordedPassage,
    RecordedSelection,
    evidence_ranks,
    passage_matches_locator,
    selection_key,
)
from scripts.score_portfolio_retrieval import Case, EvidencePassage, Target

_RANK_LABELS: dict[CandidateStage, str] = {
    "lexical": "Keyword",
    "dense": "Vector",
    "rrf": "RRF",
    "structured": "Structured",
    "before_preflight": "Before context preflight",
}
_RESEARCH_SEARCH_STAGES: dict[CandidateStage, str] = {
    "lexical": "Keyword (lexical)",
    "dense": "Semantic (vector)",
    "rrf": "Hybrid (RRF)",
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
.case{border-bottom:1px solid #dbe1e8;padding:16px 0}
.case:last-child{border-bottom:0}.case h3{margin:4px 0 12px}
.target{margin:8px 0;padding:10px 12px;background:#f5f7fa;border-radius:6px}
.mode-results{list-style:none;padding:0;margin:6px 0 0}
.mode-results li{display:flex;align-items:baseline;gap:6px 10px;flex-wrap:wrap;padding:4px 0}
details{padding:8px 0}summary{cursor:pointer;font-weight:600}
blockquote{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 12px;padding:4px 12px;
border-inline-start:3px solid #7890a8}
.passages{padding-inline-start:24px}.passages li+li{margin-top:16px}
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
        "Evidence limit per statement": (
            settings.rag.generation.statement_evidence_limit
            if "statement_evidence_limit" in settings.rag.generation.model_fields_set
            else "Not recorded"
        ),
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


def _target_quote(target: EvidencePassage, rows: tuple[RecordedSelection, ...]) -> str:
    if target.expected_quote is not None:
        return (
            f"<small>Expected quote</small><blockquote>{text(target.expected_quote)}</blockquote>"
        )
    match = min(
        (
            passage
            for row in rows
            for passage in (*row.selected, *(item.passage for item in row.candidate_passages or ()))
            if passage_matches_locator(passage, target)
        ),
        key=lambda passage: passage.text_is_truncated,
        default=None,
    )
    if match is not None:
        label = "Recorded passage preview" if match.text_is_truncated else "Recorded source passage"
        return f"<small>{label}</small><blockquote>{text(match.text)}</blockquote>"
    if target.markers:
        return "<small>Reviewed text markers</small>" + "".join(
            f"<blockquote>{text(marker)}</blockquote>" for marker in target.markers
        )
    return "<small>Expected passage text unavailable in this recording.</small>"


def _target_place(target: EvidencePassage, source_title: str) -> str:
    place = source_title
    if target.pages:
        place += " · " + " / ".join(f"p. {page}" if page else "text" for page in target.pages)
    if target.chunk_id is not None:
        place += " · exact chunk"
    return place


def _alternative_quotes(
    target: Target, rows: tuple[RecordedSelection, ...], titles: dict[str, str]
) -> str:
    if not target.alternatives:
        return ""
    contents = []
    for locator in target.alternatives:
        title = titles.get(locator.source, locator.source)
        contents.append(
            f"<div><strong>{text(_target_place(locator, title))}</strong>"
            f"<div>{_target_quote(locator, rows)}</div></div>"
        )
    return (
        f"<details><summary>Equivalent passages ({len(target.alternatives)})</summary>"
        f"{''.join(contents)}</details>"
    )


def _target_outcome(ranks: list[int], *, candidate_found: bool, candidate_unknown: bool) -> str:
    if ranks and ranks[0] <= EVIDENCE_TOP_K:
        return badge("Top 8", "green")
    if ranks or candidate_found:
        return badge("Retrieved outside top 8", "orange")
    if candidate_unknown:
        return badge("Outside recorded context", "gray")
    return badge("Not retrieved in recorded results", "red")


def _target_result(target: Target, row: RecordedSelection, ranks: list[int]) -> str:
    candidates = row.candidate_evidence_ranks
    stages = candidates[target.id] if candidates is not None else {}
    candidate_unknown = candidates is None and row.archive_mode is None
    outcome = _target_outcome(
        ranks, candidate_found=bool(stages), candidate_unknown=candidate_unknown
    )
    rank_label = "Result" if row.archive_mode else "Final context"
    detail = [f"{rank_label} #{', #'.join(map(str, ranks))}" if ranks else f"{rank_label} —"]
    detail.extend(
        f"{_RANK_LABELS[stage]} #{', #'.join(map(str, stages[stage]))}"
        for stage in _RANK_LABELS
        if stage in stages
    )
    if candidate_unknown:
        detail.append("Candidate ranks not recorded")
    return f"{outcome} <small>{text(' · '.join(detail))}</small>"


def _rank_position(ranks: Sequence[int]) -> str:
    return badge(f"Rank #{', #'.join(map(str, ranks))}", "gray")


def _rank_with_coverage(ranks: list[int]) -> str:
    coverage = _target_outcome(ranks, candidate_found=False, candidate_unknown=False)
    return f"{_rank_position(ranks)} {coverage}"


def _rank_row(label: str, result: str) -> str:
    return f"<li><strong>{text(label)}</strong> {result}</li>"


def _archive_target_result(row: RecordedSelection | None, ranks: list[int]) -> str:
    if row is None:
        return badge("Rank not recorded", "gray")
    return _rank_with_coverage(ranks) if ranks else badge("Not retrieved", "red")


def _research_target_results(
    target: Target, row: RecordedSelection | None, final_ranks: list[int], repeat_label: str
) -> str:
    candidates = row.candidate_evidence_ranks if row is not None else None
    stages = candidates[target.id] if candidates is not None else {}
    rows = []
    for stage, label in _RESEARCH_SEARCH_STAGES.items():
        ranks = stages.get(stage)
        if ranks:
            result = _rank_position(ranks)
        elif candidates is None:
            result = badge("Rank not recorded", "gray")
        else:
            result = badge("Not retrieved", "red")
        rows.append(_rank_row(label + repeat_label, result))
    if structured := stages.get("structured"):
        rows.append(
            _rank_row(_RANK_LABELS["structured"] + repeat_label, _rank_position(structured))
        )
    if final_ranks:
        outcome = _rank_with_coverage(final_ranks)
    elif row is None:
        outcome = badge("Rank not recorded", "gray")
    else:
        outcome = badge("Outside final context", "orange" if stages else "gray")
    rows.append(_rank_row("Final context" + repeat_label, outcome))
    return "".join(rows)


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
        place = " or ".join(_target_place(locator, locator.source) for locator in target.passages)
        lines.append(
            f'<div class="target"><strong>{text(target.id)}</strong> · {text(place)}<br>'
            f"{_target_result(target, row, found[target.id])}</div>"
        )
    return label + "".join(lines)


def _passage_item(passage: RecordedPassage, source_title: str, ranks: str) -> str:
    location = f"{source_title} · page {passage.page}" if passage.page is not None else source_title
    preview = " · preview" if passage.text_is_truncated else ""
    return (
        f"<li><strong>{text(location)}</strong><br><small>{text(ranks + preview)}"
        f" · <code>{text(passage.chunk_id)}</code></small>"
        f"<blockquote>{text(passage.text)}</blockquote></li>"
    )


def _passage_details(label: str, items: list[str]) -> str:
    contents = (
        '<ul class="passages">' + "".join(items) + "</ul>" if items else "<p>No passages.</p>"
    )
    return f"<details><summary>{label} ({len(items)})</summary>{contents}</details>"


def _passage_lists(row: RecordedSelection, titles: dict[str, str]) -> str:
    candidate_ranks = {item.passage.chunk_id: item.ranks for item in row.candidate_passages or ()}

    def item(passage: RecordedPassage, position: str = "") -> str:
        ranks = candidate_ranks.get(passage.chunk_id, {})
        labels = ([position] if position else []) + [
            f"{label} #{ranks[stage]}" for stage, label in _RANK_LABELS.items() if stage in ranks
        ]
        title = titles.get(passage.source, passage.source)
        return _passage_item(passage, title, " · ".join(labels))

    first = row.selected[:EVIDENCE_TOP_K]
    name = "Top 8 search results" if row.archive_mode else "Final context"
    rank_name = "Result" if row.archive_mode else "Final context"
    context_items = [item(passage, f"{rank_name} #{rank}") for rank, passage in enumerate(first, 1)]
    other_items = [
        item(passage, f"Result #{rank}")
        for rank, passage in enumerate(row.selected[EVIDENCE_TOP_K:], EVIDENCE_TOP_K + 1)
    ]
    shown = {passage.chunk_id for passage in row.selected}
    other_items += [
        item(candidate.passage)
        for candidate in sorted(
            row.candidate_passages or (),
            key=lambda candidate: (
                "rrf" not in candidate.ranks,
                candidate.ranks.get("rrf", min(candidate.ranks.values())),
            ),
        )
        if candidate.passage.chunk_id not in shown
    ]
    if row.archive_mode is None and row.candidate_passages is None:
        other = '<p class="small">Candidate texts are unavailable for this observation.</p>'
    else:
        other = _passage_details("Other recorded search hits", other_items)
    return _passage_details(name, context_items) + other


def _rejection_reason(finding: ValidationFinding) -> str:
    if finding.support_reason is not None:
        detail = f"Checker reason: {finding.support_reason}"
    else:
        detail = finding.reason or ""
        if finding.rule is ValidationRule.STATEMENT_SUPPORT:
            detail += " · Checker explanation was not recorded."
    return f"<li><strong>{text(finding.rule.value)}</strong> · {text(detail)}</li>"


def _rejected_quote(
    reference: UnvalidatedEvidenceReference,
    row: RecordedSelection | None,
    titles: dict[str, str],
) -> str:
    passages = row.selected if row is not None else ()
    locations = {
        (passage.source, passage.page)
        for passage in passages
        if passage.text[reference.start_character : reference.end_character] == reference.exact_text
    }
    place = ""
    if len(locations) == 1:
        ((source, page),) = locations
        page_label = f" · p. {page}" if page is not None else ""
        place = f"<small>{text(titles.get(source, source) + page_label)}</small>"
    return f"{place}<blockquote>{text(reference.exact_text)}</blockquote>"


def _rejection_details(
    observation: SavedObservation | None,
    row: RecordedSelection | None,
    titles: dict[str, str],
) -> str:
    if observation is None or observation.status != "REJECTED":
        return ""
    heading = "<h4>Rejected answer diagnostics</h4>"
    if observation.rejected_proposal is None or observation.rejection is None:
        return heading + "<p>Per-statement diagnostics were not recorded.</p>"
    failed = [finding for finding in observation.rejection.findings if not finding.passed]
    entries = []
    for ordinal, statement in enumerate(observation.rejected_proposal.statements):
        reasons = "".join(
            _rejection_reason(finding) for finding in failed if finding.statement_ordinal == ordinal
        )
        if reasons:
            quotes = "".join(_rejected_quote(ref, row, titles) for ref in statement.evidence)
            entries.append(
                f'<div class="target"><strong>Rejected statement {ordinal + 1}</strong>'
                f"<p>{text(statement.text)}</p><ul>{reasons}</ul>"
                f"<details><summary>Proposed source passages</summary>{quotes}</details></div>"
            )
    general = "".join(
        _rejection_reason(finding) for finding in failed if finding.statement_ordinal is None
    )
    if general:
        entries.append(f"<p>Answer-level checks</p><ul>{general}</ul>")
    return heading + "".join(entries)


def _render_detailed_run(run: SavedRun) -> str:
    observations = {item.key: item for item in run.observations}
    selections = {selection_key(row): row for row in run.scored.rows} if run.scored else {}
    titles = dict(run.definition.catalog.sources)
    if run.scored:
        titles.update(
            {source.alias: source.title or source.alias for source in run.scored.snapshot.sources}
        )
    modes: tuple[str | None, ...] = (None, "keyword", "semantic", "hybrid")
    groups: dict[str, list[tuple[str, str | None, int]]] = {
        case.id: [] for case in run.definition.cases
    }
    for key in run.expected_keys:
        groups[key[0]].append(key)
    entries = []
    for case in run.definition.cases:
        keys = sorted(groups[case.id], key=lambda key: (modes.index(key[1]), key[2]))
        targets: dict[str, list[str]] = {target.id: [] for target in case.context_targets}
        details = []
        rows = []
        for key in keys:
            _, mode, repetition = key
            observed, row = observations.get(key), selections.get(key)
            repeat_label = (
                f" · repeat {repetition}" if run.definition.profile.repetitions > 1 else ""
            )
            mode_label = (mode or "research").capitalize() + repeat_label
            status = (
                f"{observed.status} · {observed.elapsed_ms} ms"
                if observed is not None
                else "Not run"
            )
            found = evidence_ranks(case, row) if row is not None else {}
            for target in case.context_targets:
                ranks = found.get(target.id, [])
                if mode is None:
                    result = _research_target_results(target, row, ranks, repeat_label)
                else:
                    result = _rank_row(mode_label, _archive_target_result(row, ranks))
                targets[target.id].append(result)
            passages = (
                _passage_lists(row, titles) if row is not None else "<p>No passages recorded.</p>"
            )
            diagnostics = _rejection_details(observed, row, titles)
            details.append(
                f'<div><p class="small">{text(mode_label)} · {text(status)}</p>'
                f"{diagnostics}{passages}</div>"
            )
            if row is not None:
                rows.append(row)
        if case.kind == "discovery":
            unavailable = badge("Not applicable", "gray")
            for results in targets.values():
                results.extend(
                    _rank_row(label, unavailable)
                    for label in ("Before context preflight", "Final context")
                )
        evidence = "".join(
            f'<div class="target"><strong>{text(target.id)}</strong> · '
            f"{text(_target_place(target, titles.get(target.source, target.source)))}"
            f"<div>{_target_quote(target, tuple(rows))}</div>"
            f"{_alternative_quotes(target, tuple(rows), titles)}"
            f'<ul class="mode-results">{"".join(targets[target.id])}</ul></div>'
            for target in case.context_targets
        )
        entries.append(
            f'<article class="case"><div class="small">{text(case.id)}</div>'
            f"<h3>{text(case.question)}</h3>{evidence}{''.join(details)}</article>"
        )
    body = (
        '<section><h2>Questions and evidence</h2><p class="small">'
        "Local report. Contains questions and document passages. Research ranks show stages "
        "of one request. Archive search modes show results from separate requests, "
        "without preparing a model context.</p>" + "".join(entries) + "</section>"
    )
    body += metadata(run, "Recorded configuration and execution") + usage_roles(run)
    return document("Evaluation report", body)


def render_run(run: SavedRun, *, include_passages: bool = False) -> str:
    if include_passages:
        return _render_detailed_run(run)
    observations = {item.key: item for item in run.observations}
    selections = {selection_key(row): row for row in run.scored.rows} if run.scored else {}
    cases = {case.id: case for case in run.definition.cases}
    usage_by_case: dict[tuple[str, str | None, int], UsageSummary] = {
        item.key: item.usage for item in run.manifest.usage_by_case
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
        values = (
            text(f"{case_id} · {mode or 'research'} · repeat {repetition}"),
            execution,
            markers,
            text(observed.status if observed else "Not run"),
            text(f"{observed.elapsed_ms} ms" if observed else "—"),
            text(len(row.selected) if row else "—"),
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
                "Selected passages",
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
