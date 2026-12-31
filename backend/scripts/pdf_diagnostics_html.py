"""Inert, self-contained view of verified local PDF diagnostics."""

import re
from collections import Counter
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.pdf_comparison_corpus import Question
    from scripts.pdf_diagnostics import Diagnostic

CSS = """
*{box-sizing:border-box}
body{margin:0;color:#182b3d;background:#f3f5f8;font:15px/1.53 system-ui,sans-serif;
 font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main,nav div{max-width:1360px;margin:auto;padding:0 3%}
header{margin:36px 0 20px}
h1,h2,h3,p{margin:0 0 .65rem}
h1{font-size:clamp(28px,4vw,40px);letter-spacing:-.04em}
h2{font-size:21px;line-height:1.35;max-width:85ch}
h3{font-size:17px}
p,small,caption{color:#465b70}
small,caption,summary{font-size:13px;font-weight:600}
nav{position:sticky;top:0;background:#172d42;z-index:2}
nav div{display:flex;gap:6px;overflow:auto;align-items:center;padding-block:10px}
a{color:inherit}
nav a{font:600 14px/1.5 ui-monospace,monospace;text-decoration:none;padding:6px 10px;
 color:#f0f8ff;background:#28445f;border-radius:5px;flex:none}
nav a.review{color:#ffdc99}
nav a:hover,nav a:focus-visible{background:#436781}
section{padding:27px 0;scroll-margin-top:70px;border-bottom:1px solid #cdd8e1}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
article{border:1px solid #d5dee6;border-top:4px solid #486590;background:white;
 padding:20px;border-radius:9px;min-width:0}
article+article{border-top-color:#14766d}
.metrics{display:flex;flex-wrap:wrap;gap:8px 26px}
.metrics b{display:block;font-size:23px}
.tag{color:#335787;text-transform:uppercase;letter-spacing:.11em;font-weight:750;font-size:12px}
.good,.warn{font-weight:650;font-size:13px;border-radius:4px;padding:3px 7px;display:inline-block}
.good{background:#dcf4ea;color:#075e48}
.warn{background:#fff1d2;color:#854005}
.reference{background:#e5ebf3;padding:12px 15px;border-radius:6px;margin-bottom:15px}
details{border-top:1px solid #dce3ec;margin:12px 0 0}
summary{padding:11px 1px 3px;cursor:pointer;color:#27466b}
blockquote{border-left:3px solid #aabed6;padding-left:12px;margin:6px 0 12px;
 white-space:pre-wrap;font-size:14px}
.source{white-space:pre-wrap;font-size:14px;background:#f5f7fa;padding:12px}
.scroll{overflow:auto;max-height:465px}
table{width:100%;border-collapse:collapse;font-size:13px}
td,th{text-align:left;padding:7px 5px;border-bottom:1px solid #dce3ec;vertical-align:top}
th{background:#edf1f6;position:sticky;top:0}
caption{text-align:left;padding:9px 0}
tr.match{background:#e5f6ef}
.claim{margin:15px 0}
@media(max-width:850px){.grid{grid-template-columns:1fr} article{padding:14px}}
"""


def badge(text: str, ok: bool) -> str:
    return f'<span class="{"good" if ok else "warn"}">{escape(text)}</span>'


def overview(name: str, arm: list[Diagnostic]) -> str:
    stats = [
        (f"{sum(d.markers for d in arm)}/{sum(len(d.stages) for d in arm)}", "Targets in context"),
        (f"{sum(bool(d.result['accepted']) for d in arm)}/{len(arm)}", "Cases with claims"),
        (str(sum(d.quotes for d in arm)), "Exact quotes"),
        (str(sum(d.result["used"] for d in arm)), "Sources used"),
    ]
    metrics = "".join(f"<div><b>{v}</b><small>{k}</small></div>" for v, k in stats)
    return f'<article><h3>{name}</h3><div class="metrics">{metrics}</div></article>'


def ranking(d: Diagnostic) -> str:
    rows = []
    for c in d.candidates:
        bm, pg, dense = [
            lane.index(c.chunk) + 1 if c.chunk in lane else "-" for lane in d.ranking.lanes
        ]
        targets = ", ".join(f"T{i}" for i in c.markers)
        cells = (
            c.position,
            pg,
            dense,
            bm,
            c.grade,
            c.page or "Text",
            targets or ("Version" if c.expected_version else "-"),
            c.selected or "-",
            f"S{c.context}" if c.context else c.reason,
        )
        style = ' class="match"' if targets else ""
        rows.append(f"<tr{style}>" + "".join(f"<td>{escape(str(v))}</td>" for v in cells) + "</tr>")
    return (
        f"<details><summary>All {len(rows)} candidates in fusion order</summary>"
        '<div class="scroll" tabindex="0"><table><caption>Original ranks for Weighted OR (W), '
        "dense (D) and comparison-only BM25 (B). Version means a target document, "
        "without a matching passage. Pick is the order after Luna.</caption>"
        "<thead><tr><th>RRF</th><th>W</th><th>D</th><th>B</th><th>Luna</th>"
        "<th>Page</th><th>Target</th><th>Pick</th><th>Result</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></details>"
    )


def answers(d: Diagnostic) -> str:
    row = d.result
    locators = row["locators"]
    ids = {loc["candidate"]: i for i, loc in enumerate(locators, 1)}
    accepted: Counter[str] = Counter(row["accepted"])
    parts = []
    for i, statement in enumerate(row["proposal"]["statements"]):
        text = statement["text"]
        ok = accepted[text] > 0
        if ok:
            accepted[text] -= 1
        judgment = row["support"].get(str(i))
        reason = judgment.get("reason") if judgment else None
        quotes = []
        for ref in statement["evidence"]:
            n = ids[ref["retrieval_candidate_id"]]
            page = locators[n - 1]["page"]
            label = f"Page {int(page)}" if page else "Pasted text"
            quotes.append(
                f"<small>S{n} · {label} · characters {int(ref['start_character'])}-"
                f"{int(ref['end_character'])} (end excluded)</small>"
                f"<blockquote>{escape(ref['exact_text'])}</blockquote>"
            )
        status = badge("Accepted" if ok else "Withheld", ok)
        parts.append(
            f'<div class="claim">{status} {escape(text)}'
            f"<details><summary>Evidence and review · {len(quotes)} quotes</summary>"
            f"<p>{escape(reason or 'No support reason recorded.')}</p>"
            f"{''.join(quotes)}</details></div>"
        )
    if not parts:
        missing = row["proposal"].get("missing_information") or "No claim proposed."
        parts.append(f"<p>{escape(missing)}</p>")
    for step in ("failures", "final_failures"):
        for finding in row[step]:
            parts.append(
                f"<p>{escape(step.replace('_', ' '))} · {escape(finding['rule'])} "
                f"{escape(finding['reason'] or '')}</p>"
            )
    return "".join(parts)


def context(d: Diagnostic) -> str:
    sources = []
    for i, item in enumerate(d.result["context"]["sources"], 1):
        title = item.get("report_title") or "Source"
        page = f" · p. {int(item['page'])}" if item.get("page") else ""
        text = "".join(u["before"] + u["text"] for u in item["units"]) + item["after"]
        sources.append(
            f"<details><summary>S{i} · {escape(title)}{page}</summary>"
            f'<div class="source">{escape(text)}</div></details>'
        )
    if not sources:
        return ""
    return (
        f"<details><summary>Final source text · {len(sources)}</summary>"
        f"{''.join(sources)}</details>"
    )


def panel(name: str, d: Diagnostic) -> str:
    row = d.result
    stages = []
    for i, stage in enumerate(d.stages, 1):
        bm = [j for j, idx in enumerate(d.ranking.bm25, 1) if idx in d.ranking.matches[i - 1]]
        suffix = f" · BM25 #{bm[0]}" if bm and stage != "In context" else ""
        stages.append(badge(f"T{i} · {stage}{suffix}", stage == "In context"))
    return (
        f"<article><h3>{name} &nbsp;{badge(d.outcome, d.outcome == 'Validated')}</h3>"
        f"<p>{len(d.candidates)} fused → {int(row['blocks'])} selected → {int(row['used'])} used"
        f" · {int(row['elapsed_ms']):,} ms · {int(row['cost_micro_usd']):,} µUSD</p>"
        f"{' '.join(stages)}{answers(d)}{ranking(d)}{context(d)}</article>"
    )


def render(pairs: list[tuple[Question, Diagnostic, Diagnostic]]) -> str:
    links = ['<a href="#top">Summary</a>']
    sections = []
    for q, a, b in pairs:
        key = escape(q.key)
        bases = [
            bool(re.search(r"\b(non[- ]?gaap|adjusted)\b", " ".join(d.result["accepted"]), re.I))
            for d in (a, b)
        ]
        review = bases[0] != bases[1] or any(
            d.outcome != "Validated" or d.markers < len(d.stages) for d in (a, b)
        )
        links.append(f'<a class="{"review" if review else ""}" href="#{key}">{key}</a>')
        targets = []
        for i, t in enumerate(q.case.context_targets, 1):
            pages = sorted({str(page or "text") for p in t.passages for page in p.pages})
            targets.append(
                f"T{i} · {escape(t.id)} · p. {escape(', '.join(pages) or 'unspecified')}"
            )
        flag = (
            badge("Review reporting basis · adjusted wording differs", False)
            if bases[0] != bases[1]
            else ""
        )
        sections.append(
            f'<section id="{key}"><div class="tag">{key}</div><h2>{escape(q.case.question)}</h2>'
            f'<div class="reference"><strong>Benchmark</strong> &nbsp;{escape(q.case.expected)}'
            f"<br><small>{' &nbsp; / &nbsp; '.join(targets)}</small> {flag}</div>"
            f'<div class="grid">{panel("Existing", a)}{panel("PDF replacement", b)}</div></section>'
        )
    cost = sum(d.result["cost_micro_usd"] for _, a, b in pairs for d in (a, b))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PDF retrieval review · A.13.5</title><style>{CSS}</style></head>
<body id="top"><nav aria-label="Cases"><div>{"".join(links)}</div></nav><main>
<header><div class="tag">Private · A.13.5 / Offline review</div>
<h1>PDF retrieval review</h1>
<p>{len(pairs)} paired questions · Frozen Luna grades ≥ 1 ·
Historical answer and review cost ${cost / 1_000_000:.6f}</p>
<div class="grid">{overview("Existing", [a for _, a, _ in pairs])}
{overview("PDF replacement", [b for _, _, b in pairs])}</div>
</header><p>Amber links flag cases for review. A target is a passage marker in a specific version.
A validated claim can still use the wrong metric. Check the benchmark, quotes and basis.</p>
<details><summary>How to read the comparison</summary>
<p>Weighted OR and dense search contribute up to 20 results each. The fused pool excludes
BM25-only results. Relative ranks outside the saved lists and raw search scores are unavailable.
Luna applies the score cutoff before the eight-source and 24,000-character limits.
Context preparation covers report filters and input limits. Inferred labels follow from
selection order and the request type. The exact filter decisions were not recorded.
Source numbers refer to the current panel. The recorded text omits original page graphics.
Quotes include rejected proposals. Adjusted wording is a lexical review flag only.</p></details>
{"".join(sections)}</main></body></html>"""
