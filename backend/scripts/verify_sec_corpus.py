"""Collect an approved local SEC corpus once, or verify its originals offline."""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

from investment_research.modules.sec.contracts import SecResolvedDocument, normalize_cik
from investment_research.modules.sec.html_transfer import (
    MAX_HTML,
    PARSER,
    HtmlAdmission,
    HtmlReceipt,
    candidate,
)
from scripts.sec_corpus_fetch import (
    ANNUALS,
    EXPANDED,
    EXPANDED_FILES,
    HOLDOUT,
    HOLDOUT_FILES,
    LARGE_LIMIT,
    MAX_FILES,
    SAMPLE,
)

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = [
    "docker",
    "compose",
    "-f",
    "compose.yaml",
    "-f",
    "compose.sec-transfer.yaml",
    "-f",
    "compose.sec-corpus.yaml",
    "--profile",
    "sec-transfer",
]

DIRECTORY = ROOT / "tmp" / "sec-test-corpus"
EXPANDED_DIRECTORY = ROOT / "tmp" / "sec-test-corpus-expanded"
HOLDOUT_DIRECTORY = ROOT / "tmp" / "sec-holdout-v2"
PARSER_IMAGE = "investment-research-backend-parser:local"
CHILD = """
import json,signal,sys
from investment_research.infrastructure.parsing.sec_admission import admit_html
from investment_research.infrastructure.parsing.sec_html import extract_html
from investment_research.modules.sec.html_transfer import HtmlAdmission,candidate,MAX_HTML
signal.alarm(20)
body=sys.stdin.buffer.read(MAX_HTML+1)
try:
    req=HtmlAdmission.create(body,int(sys.argv[1]),MAX_HTML,2000000)
    receipt=admit_html(body,req)
    original,_=candidate(body,req)
except Exception:
    reason="admission"
    if "req" in locals():
        try:
            original,_=candidate(body,req)
            reason=extract_html(original).diagnostics.failure or reason
        except Exception:
            pass
    print(json.dumps(dict(status="REJECTED",reason=reason)))
    sys.exit(0)
result=extract_html(original)
d=result.diagnostics
held=set(result.withheld_ordinals)
print(json.dumps(dict(receipt=receipt.model_dump(),status=result.status,blocks=d.output_blocks,
    raised_digits=sum(c in "⁰¹²³⁴⁵⁶⁷⁸⁹" for b in result.blocks for c in b.text),
    patterns=len(result.patterns),withheld_blocks=len(held),
    withheld_characters=sum(len(b.text) for b in result.blocks if b.ordinal in held),
    characters=d.output_characters,warnings=dict(d.warnings),css_reasons=dict(d.css_reasons))))
"""


EXTRACTION_CHILD = """
import json,signal,sys
from hashlib import sha256
from investment_research.infrastructure.parsing.sec_html import extract_original
from investment_research.modules.sec.html_extraction import ExtractRequest,ExtractionResult
from investment_research.modules.sec.html_transfer import MAX_HTML
signal.alarm(20)
body=sys.stdin.buffer.read(MAX_HTML+1)
request=ExtractRequest.create(len(body),sha256(body).hexdigest(),MAX_HTML,2000000)
result=ExtractionResult.checked(extract_original(body,request),request)
"""

# Observe CSS categories before conversion to the wire format drops them.
# This runs only inside the disposable offline QA process.
SECTION_BASE = (
    """
from investment_research.infrastructure.parsing import sec_html
css = set()
extract = sec_html.extract_html
def observe(*args, **kwargs):
    output = extract(*args, **kwargs)
    css.update(dict(output.diagnostics.css_reasons))
    return output
sec_html.extract_html = observe
"""
    + EXTRACTION_CHILD
    + """
from collections import Counter
from investment_research.modules.processing.html_sections import (
    TAIL_BLOCKS, SectionBlock, document_sections, standard_sections
)
from investment_research.modules.processing.html_sections_v4 import classify_sections
blocks=result.publishable_blocks
inputs=[
    SectionBlock(b.ordinal,b.text,b.kind,b.continues_paragraph) for b in blocks
]
sections=classify_sections(inputs)
counts=Counter(sections.values())
"""
)

SECTIONS_CHILD = (
    SECTION_BASE
    + """
print(json.dumps(dict(published=len(blocks),about=counts["about"],
    contact=counts["contact"],disclaimer=counts["disclaimer"],footer=counts["footer"])))
"""
)

# Exact standalone block experiment. No heading tag or surrounding text required.
NOTICE_HEADINGS = (
    "forward-looking statements",
    "forward looking statements",
    "forward-looking information",
    "cautionary statement regarding forward-looking statements",
    "special note about forward-looking statements",
    "safe harbor statement",
    "safe harbour statement",
    "cautionary statements",
)

# High-recall signals, independent of production labels. Counts are by document.
QUALITY_CHILD = (
    SECTION_BASE
    + f"headings = {NOTICE_HEADINGS!r}\n"
    + r"""
import re
signals = {
    "about": re.compile(r"^about\s+\w"),
    "disclaimer": re.compile(
        r"forward[-\s\u2010\u2011\u2013]looking (?:statements?|information)|safe harbo[u]?r|"
        r"private securities litigation reform act|undue reliance"
    ),
    "contact": re.compile(
        r"^[^@]{0,80}(?:investor relations|media contacts?|investor contacts?|press contacts?)"
        r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    ),
}
forecast = re.compile(
    r"\b(?:expect|forecast|anticipate|project|target)s?\b.{0,100}(?:[$%]|\d+ (?:million|billion))"
    r"|\b(?:we|management|the company) (?:currently )?(?:expects?|anticipates?|projects?)\b"
    r"|\b(?:outlook|guidance) (?:for|is|of)\b"
)
flags = {"review_only": int(result.status == "REVIEW_REQUIRED"), "published": len(blocks)}
from datetime import datetime,UTC
from uuid import uuid4
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_publication import (
    HtmlProcessingInput, PublishedHtmlBlock
)
from investment_research.modules.processing.html_chunking import (
    HTML_CHUNK_CONFIG, V3_CONFIG, build_html_chunks
)
segments = []
scope, version, run, now = uuid4(), uuid4(), uuid4(), datetime.now(UTC)
for b in blocks:
    if not segments or b.ordinal != segments[-1][-1].block.ordinal + 1:
        segments.append([])
    block = StructureBlock(id=uuid4(),workspace_id=scope,document_version_id=version,
        processing_run_id=run,source_locator_kind="HTML_BLOCK",page_number=None,
        block_type=b.kind,ordinal=b.ordinal,text=b.text,start_character=b.start_character,
        end_character=b.end_character,created_at=now)
    cell = tuple(b.cell) if b.cell else None
    segments[-1].append(PublishedHtmlBlock(block, cell, b.continues_paragraph))
for v, labels, config in (("v2",standard_sections(inputs),None),
                           ("v3",document_sections(inputs),V3_CONFIG),
                           ("v4",sections,HTML_CHUNK_CONFIG)):
    flags["affected_"+v] = int(bool(labels))
    for name in (*signals,"footer"):
        flags[name+"_"+v+"_blocks"] = sum(label == name for label in labels.values())
    if not config or not blocks:
        continue
    source = HtmlProcessingInput(
        tuple(map(tuple, segments)), tuple(result.diagnostics.withheld_ordinals), 0,
        frozenset(labels)
    )
    packed = build_html_chunks(source,config=config)
    if not packed:
        raise ValueError("Invalid footer coverage")
    flags[v+"_chunks"] = len(packed)
    flags[v+"_characters"] = sum(len(c.text) for c in packed)
    flags[v+"_words"] = sum(len(c.text.split()) for c in packed)
if flags["review_only"]:
    for reason in css:
        flags["css_" + reason] = 1
    for reason in result.diagnostics.warnings:
        flags["review_" + reason] = 1
exact = {b.ordinal for b in blocks if b.text.casefold() in headings}
v4 = {n for n, label in sections.items() if label == "disclaimer"}
if exact or v4:
    comparison = "both" if exact and v4 else "exact_only" if exact else "v4_only"
    flags["notice_" + comparison] = 1
    if exact & v4:
        flags["notice_same_block"] = 1
    if exact - v4:
        flags["notice_new_heading"] = 1
for i,b in enumerate(blocks):
    text = b.text.casefold()
    if b.ordinal in exact:
        flags["heading_" + str(headings.index(text) + 1)] = 1
        if (b.ordinal not in v4 and i+1 < len(blocks) and blocks[i+1].ordinal == b.ordinal+1
                and forecast.search(blocks[i+1].text.casefold())):
            flags["notice_next_forecast"] = 1
    label = sections.get(b.ordinal)
    if label:
        flags[label+"_filtered"] = 1
        if forecast.search(text):
            flags["forecast_check"] = 1
    for name,pattern in signals.items():
        if not pattern.search(text):
            continue
        flags[name+"_candidate"] = 1
        if label == name:
            flags[name+"_matched"] = 1
        else:
            location = "early" if i < len(blocks)-TAIL_BLOCKS else (
                "table" if b.kind == "TABLE" else "tail"
            )
            flags[name+"_"+location] = 1
print(json.dumps(flags))
"""
)


RECHECK_CHILD = (
    EXTRACTION_CHILD
    + """
print(json.dumps(dict(parser=request.parser, digest=request.original_sha256, status=result.status,
    blocks=len(result.blocks), characters=result.diagnostics.output_characters,
    withheld=len(result.diagnostics.withheld_ordinals), published=len(result.publishable_blocks),
    empty_indents=result.diagnostics.warnings.get("text_free_indent",0))))
"""
)


LAYOUT_CHILD = (
    EXTRACTION_CHILD
    + """
print(json.dumps(dict(parser=request.parser,status=result.status,
    blocks=[[b.ordinal,b.kind,len(b.text),b.cell,b.continues_paragraph]
            for b in result.publishable_blocks]),separators=(',',':')))
"""
)


ANNUAL_CHILD = """
import sys,json,time,resource,signal
from investment_research.infrastructure.parsing.sec_html import _Reader,_RejectedError
from investment_research.modules.sec.html_transfer import HtmlLimits,_TERMINAL
signal.alarm(20)
size=int(sys.argv[1])
limits=HtmlLimits(size=25*1024*1024,nodes=600000,tables=2000,cells=100000,slots=200000,blocks=100000)
body=sys.stdin.buffer.read(limits.size+1)
if len(body)>limits.size:raise ValueError()
if len(body)!=size:
    match=_TERMINAL.search(body,max(0,len(body)-4096))
    if not match or body.lower().count(b"<script")!=1: raise ValueError()
    body=body[:match.start(1)]+body[match.end(1):]
if len(body)!=size or b"<script" in body.lower():raise ValueError()
reader=_Reader(limits)
start=time.monotonic()
try:
    status=reader.parse(body)
except _RejectedError as exc:
    status=str(exc)
print(json.dumps(dict(status=status,ms=int((time.monotonic()-start)*1000),
    peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    nodes=reader.nodes,cells=reader.cells,slots=reader.slots,tables=reader.tables,
    candidates=reader.candidates,blocks=len(reader.blocks),characters=reader.characters)))
"""


# Only used in networkless QA children. Count distinct fingerprints before
# publication decisions discard review diagnostics. Never export fingerprints.
CENSUS = """
from investment_research.infrastructure.parsing import sec_html
from investment_research.infrastructure.parsing.sec_html import _Reader
from collections import Counter
cases=Counter()
fingerprint=sec_html.fingerprint
def classify(path,reasons,*,adjacent=False):
    key=fingerprint(path,reasons,adjacent=adjacent)
    if reasons=={"ambiguous_position"}:
        cases["lifted_adjacent" if adjacent else "lifted_other"]+=1
    elif reasons=={"text-indent"}:
        props=dict(path[-1][1])
        negative=props.get("text-indent","").startswith("-")
        spaced=any(k.startswith(("padding","margin")) for k in props)
        cases["indent_negative_spaced" if negative and spaced else
              "indent_negative" if negative else "indent_other"]+=1
    elif len(reasons)==1:
        cases[next(iter(reasons))]+=1
    else:
        cases["mixed"]+=1
    return key
sec_html.fingerprint=classify
from dataclasses import replace
def shape(value,previous,ancestor):
    item=value.strip()
    clipping={"overflow","overflow-y","height","max-height","transform"}
    if any(k in clipping for _,props in ancestor for k,_ in props):
        kind="layout"
    elif item in {"®","™","©"}:
        kind="mark"
    elif item in {"*","†","‡"}:
        kind="symbol"
    elif item in {"th","st","nd","rd"} and previous.isdecimal():
        kind="ordinal"
    elif item.isascii() and item.isdecimal() and len(item)<=3:
        kind="short_digits"
    elif any(c.isdigit() for c in item):
        kind="numeric"
    elif item.isalpha():
        kind="letters"
    else:
        kind="other"
    return kind
class Simulation(_Reader):
    def text(self,value,visibility,scope,ancestor):
        if scope is not None and visibility.lifted and not visibility.raised:
            if visibility.reason: return super().text(value,visibility,scope,ancestor)
            previous=self.parts[-1][-1:] if self.parts else ""
            if shape(value,previous,ancestor) in allowed:
                visibility=replace(visibility,lifted=False)
        super().text(value,visibility,scope,ancestor)
class Census(_Reader):
    def text(self,value,visibility,scope,ancestor):
        before=self.css_reasons["position"]
        previous=self.parts[-1][-1:] if self.parts else ""
        super().text(value,visibility,scope,ancestor)
        if self.css_reasons["position"]>before:
            kind=shape(value,previous,ancestor)
            cases["rise_"+kind]+=1
    def limit_patterns(self,scope):
        observed.update(scope)
        super().limit_patterns(scope)
observed=set()
reader=Census()
if reader.parse(original)!=result.status: raise ValueError("unstable")
sec_html.fingerprint=fingerprint
recovered=set()
if allowed and not reader.review and reader.withheld:
    trial=Simulation()
    trial.parse(original)
    if trial.blocks!=reader.blocks or trial.review or not trial.withheld<=reader.withheld:
        raise ValueError("Invalid simulation")
    recovered=reader.withheld-trial.withheld
print(json.dumps(dict(recovered_blocks=len(recovered),
    recovered_characters=sum(len(reader.blocks[i].text) for i in recovered),
    observed=len(observed),overflow=int(reader.pattern_overflow),cases=cases)))
"""


def simulation_rules(choices: str | None) -> str:
    """Pass only fixed, independently checked categories to the offline child."""
    if choices is None:
        return "allowed=()\n"
    if len(choices) != 12 or set(choices) - set("0123"):
        raise ValueError("Invalid pilot choices")
    allowed = tuple(k for k, c in zip(("mark", "ordinal"), choices[:2], strict=True) if c == "1")
    return f"allowed={allowed!r}\n"


def inspect_html(
    body: bytes,
    size: int,
    *,
    layout: bool = False,
    notice_ticker: str | None = None,
    sections: bool = False,
    quality: bool = False,
    review: bool = False,
    recheck_six: bool = False,
    annual: bool = False,
    census: bool = False,
    suggestions: str | None = None,
) -> dict[str, Any]:
    """Layout mode accepts retained originals and emits only block metadata."""
    if notice_ticker is not None:
        from scripts.verify_sec_notices import code

        notice_code = code(notice_ticker)
    else:
        notice_code = None
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--log-driver",
            "none",
            "--user",
            "65532:65532",
            "--memory",
            "640m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--entrypoint",
            "/app/.venv/bin/python",
            "investment-research-sec-311-check:local" if recheck_six else PARSER_IMAGE,
            "-B",
            "-c",
            notice_code
            if notice_code
            else RECHECK_CHILD
            if recheck_six
            else Path(__file__).with_name("sec_review_child.py").read_text()
            if review
            else QUALITY_CHILD
            if quality
            else SECTIONS_CHILD
            if sections
            else ANNUAL_CHILD
            if annual
            else LAYOUT_CHILD
            if layout
            else CHILD + "\n" + simulation_rules(suggestions) + CENSUS
            if census
            else CHILD,
            str(size),
        ],
        input=body,
        capture_output=True,
        timeout=35,
        check=True,
    )
    if len(proc.stdout) > (1_500_000 if layout or notice_code else 8192):
        raise ValueError("Invalid parser response")
    first, _, extra = proc.stdout.partition(b"\n")
    report: dict[str, Any] = json.loads(first)
    if census and report["status"] != "REJECTED":
        counters = json.loads(extra)
        cases = counters.pop("cases")
        if (
            not isinstance(cases, dict)
            or not set(cases)
            <= {
                "rise_layout",
                "rise_mark",
                "rise_symbol",
                "rise_ordinal",
                "rise_short_digits",
                "rise_numeric",
                "rise_letters",
                "rise_other",
                "lifted_adjacent",
                "lifted_other",
                "indent_negative_spaced",
                "indent_negative",
                "indent_other",
                "mixed",
                "position",
                "tiny_font",
                "clipped_height",
                "strikethrough",
                "font",
            }
            or any(type(n) is not int or not 0 < n <= 100000 for n in cases.values())
        ):
            raise ValueError("Invalid diagnostic classes")
        report["cases"] = cases
        chars = counters.pop("recovered_characters")
        if type(chars) is not int or not 0 <= chars <= 2000000:
            raise ValueError("Invalid recovered character count")
        report["recovered_characters"] = chars
        if set(counters) != {"observed", "overflow", "recovered_blocks"} or any(
            type(v) is not int or not 0 <= v <= 100000 for v in counters.values()
        ):
            raise ValueError("Invalid pattern counts")
        report.update(counters)
    elif extra.strip():
        raise ValueError("Unexpected parser output")
    return report


def location(ticker: str, target: SecResolvedDocument, *, expanded: bool = False) -> Path:
    filing, doc = target.filing, target.document
    cik, forms = (EXPANDED if expanded else SAMPLE)[ticker]
    if (
        filing.cik != normalize_cik(cik)
        or filing.form not in forms
        or doc.cik != filing.cik
        or doc.accession_number != filing.accession_number
        or not doc.is_selectable
        or not doc.filename.lower().endswith((".htm", ".html"))
        or doc.document_type not in {filing.form, "EX-99.1", "EX-99.2"}
        or not doc.size_bytes
        or doc.size_bytes > MAX_HTML
    ):
        raise ValueError("Invalid corpus identity")
    return Path(ticker, filing.form, f"{filing.accession_number}-{doc.sequence}.html.bin")


def collect(directory: Path, frames: bytes) -> None:
    holdout = directory == HOLDOUT_DIRECTORY
    expanded = holdout or directory == EXPANDED_DIRECTORY
    stream = BytesIO(frames)
    entries: list[dict[str, Any]] = []
    seen = set()
    report = {
        "created": datetime.now(UTC).isoformat(),
        "version": 1,
        "entries": entries,
        "oversized": 0,
    }
    oversized = 0
    while line := stream.readline(16384):
        header = json.loads(line)
        if "stop" in header:
            print(
                "Transfer stopped",
                header["stop"] if str(header["stop"]).isidentifier() else "error",
            )
            raise RuntimeError("SEC transfer stopped")
        ticker = header["ticker"]
        if ticker not in (HOLDOUT if holdout else EXPANDED if expanded else SAMPLE):
            raise ValueError("Unexpected issuer")
        if "oversized" in header:
            oversized += header["oversized"]
            continue
        if len(entries) >= (
            HOLDOUT_FILES if holdout else EXPANDED_FILES if expanded else MAX_FILES
        ):
            raise ValueError("Document budget exceeded")
        if "failure" in header:
            entries.append({"ticker": ticker, "status": "TRANSFER_FAILED"})
            report["oversized"] = oversized
            save_manifest(directory, report)
            continue
        target = SecResolvedDocument.model_validate_json(json.dumps(header["target"]))
        relative = location(ticker, target, expanded=expanded)
        key = target.document.accession_number, "" if expanded else target.document.filename
        if key in seen:
            raise ValueError("Duplicate document")
        seen.add(key)
        size = target.document.size_bytes
        length = header["length"]
        if not size or not 0 < length <= MAX_HTML:
            raise ValueError("Invalid transfer size")
        body = stream.read(length)
        if len(body) != length:
            raise ValueError("Incomplete transfer")
        result = inspect_html(body, size)
        entry = dict(ticker=ticker, target=header["target"], **result)
        if result["status"] != "REJECTED":
            request = HtmlAdmission.create(body, size, MAX_HTML, 2000000)
            original, receipt = candidate(body, request)
            if receipt != HtmlReceipt.model_validate(result["receipt"]):
                raise ValueError("Inconsistent parser receipt")
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(original)
            path.chmod(0o400)
            entry["path"] = str(relative)
        entries.append(entry)
        print(ticker, target.document.document_type, result["status"], flush=True)
        report["oversized"] = oversized
        save_manifest(directory, report)


def save_manifest(directory: Path, report: dict[str, Any]) -> None:
    temp = directory / "manifest.next"
    temp.write_text(json.dumps(report, indent=2) + "\n")
    temp.replace(directory / "manifest.json")


def verify(directory: Path) -> None:
    entries = json.loads((directory / "manifest.json").read_bytes())["entries"]
    holdout = directory == HOLDOUT_DIRECTORY
    expanded = holdout or directory == EXPANDED_DIRECTORY
    accessions = set()
    paths = set()
    success = 0
    for entry in entries:
        if "path" not in entry:
            continue
        target = SecResolvedDocument.model_validate_json(json.dumps(entry["target"]))
        if expanded and target.filing.accession_number in accessions:
            raise ValueError("Duplicate accession")
        accessions.add(target.filing.accession_number)
        path = directory / location(entry["ticker"], target, expanded=expanded)
        if (
            path != directory / entry["path"]
            or path.resolve() != path
            or path in paths
            or path.stat().st_size != target.document.size_bytes
        ):
            raise ValueError("Invalid corpus path or size")
        paths.add(path)
        # Only the offline reader accepts historical v3.3-v3.10 receipts. The size,
        # range and digest constraints are identical. Never rewrite provenance.
        data = entry["receipt"]
        request = data["request"]
        if request["parser"] in {
            "sec-text-v3.3/selectolax-1.0.2",
            "sec-text-v3.4/selectolax-1.0.2",
            "sec-text-v3.5/selectolax-1.0.2",
            "sec-text-v3.6/selectolax-1.0.2",
            "sec-text-v3.7/selectolax-1.0.2",
            "sec-text-v3.8/selectolax-1.0.2",
            "sec-text-v3.9/selectolax-1.0.2",
            "sec-text-v3.10/selectolax-1.0.2",
        }:
            data = {**data, "request": {**request, "parser": PARSER}}
        receipt = HtmlReceipt.model_validate(data)
        if (
            receipt.original_size != path.stat().st_size
            or receipt.request.index_size != receipt.original_size
            or sha256(path.read_bytes()).hexdigest() != receipt.original_sha256
        ):
            raise ValueError("Invalid original")
        success += entry["status"] in ("SUCCESS", "SUCCESS_WITH_WARNINGS")
    print(json.dumps(dict(attempts=len(entries), originals=len(paths), extracted=success)))
    if holdout:
        if (
            not paths
            or len(entries) > HOLDOUT_FILES
            or any(e["ticker"] not in HOLDOUT for e in entries)
        ):
            raise RuntimeError("Invalid holdout")
    elif expanded:
        if (
            len(entries) != EXPANDED_FILES
            or not paths
            or any(
                "path" not in entry and entry["status"] not in {"REJECTED", "TRANSFER_FAILED"}
                for entry in entries
            )
        ):
            raise RuntimeError("Incomplete expanded corpus")
    elif not 20 <= len(paths) <= len(entries) <= MAX_FILES:
        raise RuntimeError("Incomplete corpus")


def audit_sections(directory: Path, *, quality: bool = False) -> None:
    """Replay approved originals inside the isolated parser. Export counts only."""
    from collections import Counter

    from scripts.sec_reference_metrics import CSS_REASONS, WARNINGS

    verify(directory)

    total: Counter[str] = Counter()
    groups: dict[str, Counter[str]] = {}
    allowed = (
        {
            f"{name}_{metric}"
            for name in ("about", "contact", "disclaimer")
            for metric in ("filtered", "candidate", "matched", "early", "table", "tail")
        }
        | {
            "forecast_check",
            "notice_both",
            "notice_exact_only",
            "notice_v4_only",
            "notice_same_block",
            "notice_new_heading",
            "notice_next_forecast",
            "review_only",
            "affected_v2",
            "affected_v3",
            "affected_v4",
            "footer_filtered",
        }
        | {f"heading_{i}" for i in range(1, len(NOTICE_HEADINGS) + 1)}
        | {"css_" + key for key in CSS_REASONS}
        | {"review_" + key for key in WARNINGS}
    )
    for entry in json.loads((directory / "manifest.json").read_bytes())["entries"]:
        if "path" not in entry:
            continue
        target = SecResolvedDocument.model_validate_json(json.dumps(entry["target"]))
        path = directory / location(
            entry["ticker"], target, expanded=directory == EXPANDED_DIRECTORY
        )
        if path.resolve() != path or path.stat().st_size != target.document.size_bytes:
            raise ValueError("Invalid corpus path or size")
        body = path.read_bytes()
        if sha256(body).hexdigest() != entry["receipt"]["original_sha256"]:
            raise ValueError("Invalid original")
        if quality:
            flags = inspect_html(body, len(body), quality=True).copy()
            count = flags.pop("published", None)
            totals = {
                name + "_" + version + "_blocks": flags.pop(name + "_" + version + "_blocks", 0)
                for name in ("about", "contact", "disclaimer", "footer")
                for version in ("v2", "v3", "v4")
            }
            layout_counts = {
                f"{v}_{metric}": flags.pop(f"{v}_{metric}", 0)
                for v in ("v3", "v4")
                for metric in ("chunks", "characters", "words")
            }
            if (
                type(count) is not int
                or any(type(n) is not int or not 0 <= n <= 2100000 for n in layout_counts.values())
                or any(
                    not (int(count > 0) <= layout_counts[v + "_chunks"] <= count)
                    for v in ("v3", "v4")
                )
                or any(type(n) is not int or not 0 <= n <= count for n in totals.values())
                or sum(n for k, n in totals.items() if "_v4_" in k) >= max(1, count)
                or sum(n for k, n in totals.items() if "_v3_" in k) >= max(1, count)
                or not 0 <= count <= 100000
                or not set(flags) <= allowed
                or any(type(n) is not int or n not in (0, 1) for n in flags.values())
                or flags.get("review_only") != int(count == 0)
            ):
                raise ValueError("Invalid quality metrics")
            group = "exhibits" if target.document.document_type.startswith("EX-") else "primary"
            counters = groups.setdefault(group, Counter())
            counters.update(flags)
            counters.update({k: v for k, v in layout_counts.items() if v})
            counters.update({k: v for k, v in totals.items() if v})
            counters.update(documents=1, published=count)
            continue
        report = inspect_html(body, len(body), sections=True)
        if set(report) != {"published", "about", "contact", "disclaimer", "footer"} or any(
            type(n) is not int or not 0 <= n <= 100000 for n in report.values()
        ):
            raise ValueError("Unexpected section counters")
        published = report["published"]
        excluded = report["about"] + report["contact"] + report["disclaimer"] + report["footer"]
        if excluded and excluded >= published:
            raise ValueError("Invalid footer coverage")
        total.update(report)
        total["documents"] += 1
        total["review_only"] += int(not published)
        total["affected"] += int(bool(excluded))
    print(json.dumps(groups if quality else dict(total), sort_keys=True))


def audit(directory: Path, suggestions: str | None = None) -> None:
    """Compare extraction outcomes without replacing historical expectations."""
    verify(directory)
    entries = json.loads((directory / "manifest.json").read_bytes())["entries"]
    from collections import Counter

    from scripts.sec_reference_metrics import CSS_REASONS, WARNINGS

    counts: Counter[str] = Counter()
    for index, entry in enumerate(entries):
        if "path" not in entry:
            continue
        body = (directory / entry["path"]).read_bytes()
        result = inspect_html(body, len(body), census=True, suggestions=suggestions)
        if result["status"] == "REJECTED":
            counts["rejected"] += 1
            print(index, "REJECTED")
            continue
        receipt = HtmlReceipt.model_validate(result["receipt"])
        if receipt.original_sha256 != entry["receipt"]["original_sha256"]:
            raise ValueError("Original mismatch")
        if result["status"] not in {"SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED"}:
            raise ValueError("Unknown extraction status")

        if not set(result["warnings"]) <= WARNINGS or not set(result["css_reasons"]) <= CSS_REASONS:
            raise ValueError("Unknown diagnostic")
        if not all(
            type(count) is int and 0 <= count <= 2000000
            for count in (
                result["raised_digits"],
                result["patterns"],
                result["blocks"],
                result["characters"],
                result["withheld_characters"],
                result["withheld_blocks"],
                *result["warnings"].values(),
                *result["css_reasons"].values(),
            )
        ):
            raise ValueError("Invalid diagnostic count")
        counts.update(
            recovered_blocks=result["recovered_blocks"],
            recovered_characters=result["recovered_characters"],
            observed=result["observed"],
            overflow=result["overflow"],
            withheld=result["withheld_blocks"],
        )
        counts.update(result["cases"])
        counts[result["status"]] += 1
        counts["raised_digits"] += result["raised_digits"]
        counts["patterns"] += result["patterns"]
        counts["characters"] += result["characters"]
        if result["status"].startswith("SUCCESS"):
            counts["eligible_characters"] += result["characters"] - result["withheld_characters"]
        print(
            index,
            result["status"],
            result["observed"],
            result["overflow"],
            result["raised_digits"],
            result["withheld_blocks"],
            result["warnings"],
            result["css_reasons"],
            flush=True,
        )
    print(json.dumps(dict(counts)))


def recheck(directory: Path) -> None:
    """Recompute expectations from retained originals, keeping original receipts."""
    verify(directory)
    manifest = directory / "manifest.json"
    baseline = manifest.read_bytes()
    report = json.loads(baseline)
    for entry in report["entries"]:
        if "path" not in entry:
            continue
        body = (directory / entry["path"]).read_bytes()
        result = inspect_html(body, len(body))
        if result["status"] == "REJECTED":
            raise ValueError("Original failed re-admission")
        observed = HtmlReceipt.model_validate(result.pop("receipt"))
        if (
            observed.action != "unchanged"
            or observed.original_sha256 != entry["receipt"]["original_sha256"]
        ):
            raise ValueError("Replay changed the original")
        entry.update(result, extraction_parser=PARSER)
        print(entry["ticker"], entry["status"], entry.get("css_reasons", {}))
    if report == json.loads(baseline):
        return
    with (directory / f"manifest-{sha256(baseline).hexdigest()}.json").open("xb") as backup:
        backup.write(baseline)
    save_manifest(directory, report)


def measure_annuals(frames: bytes) -> None:
    from scripts.sec_reference_metrics import FAILURES

    stream = BytesIO(frames)
    complete = True
    for ticker, (_, _, size) in ANNUALS.items():
        header = json.loads(stream.readline(16384))
        length = header.get("length")
        if (
            header.get("ticker") != ticker
            or type(length) is not int
            or not size <= length <= LARGE_LIMIT
        ):
            raise ValueError("Unexpected annual report")
        body = stream.read(length)
        if len(body) != length:
            raise ValueError("Short transfer")
        result = inspect_html(body, size, annual=True)
        status = result.pop("status")
        if status not in FAILURES | {"SUCCESS", "SUCCESS_WITH_WARNINGS", "REVIEW_REQUIRED"} or (
            set(result)
            != {
                "ms",
                "peak_kib",
                "nodes",
                "cells",
                "slots",
                "tables",
                "candidates",
                "blocks",
                "characters",
            }
            or any(type(n) is not int or not 0 <= n <= LARGE_LIMIT for n in result.values())
        ):
            raise ValueError("Unknown annual metric")
        print(ticker, status, result, flush=True)
        complete &= status.startswith("SUCCESS")
    if stream.read(1) or not complete:
        raise RuntimeError("Annual acceptance incomplete")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", action="store_true")
    group.add_argument("--live-annuals", action="store_true")
    group.add_argument("--section-quality", action="store_true")
    group.add_argument("--sections", action="store_true")
    group.add_argument("--audit", action="store_true")
    group.add_argument("--verify", action="store_true")
    group.add_argument("--recheck", action="store_true")
    cli.add_argument("--expanded", action="store_true")
    cli.add_argument("--suggestions")
    args = cli.parse_args()
    if args.suggestions is not None and not args.audit:
        cli.error("--suggestions requires --audit")
    directory = EXPANDED_DIRECTORY if args.expanded else DIRECTORY
    if directory.resolve() != directory:
        raise SystemExit("Unexpected corpus location")
    if args.live_annuals:
        if os.environ.get("CI") or args.expanded:
            raise SystemExit(2)
        sample = b"<html><body><p>Annual</p></body></html>"
        if inspect_html(sample, len(sample), annual=True)["status"] != "SUCCESS":
            raise RuntimeError("Annual preflight failed")
        producer = subprocess.run(
            [*COMPOSE, "run", "--rm", "--no-deps", "-T", "--pull", "never", "sec-transfer"],
            cwd=ROOT,
            input=b"collect-sec-annual-v1\n",
            capture_output=True,
            timeout=320,
            check=True,
        )
        measure_annuals(producer.stdout)
        return
    if args.live:
        if os.environ.get("CI") or (directory.exists() and any(directory.iterdir())):
            raise SystemExit("Live collection requires a fresh local directory outside CI")
        sample = b"<html><body><p>Visible text</p></body></html>"
        if inspect_html(sample, len(sample))["status"] != "SUCCESS":
            raise RuntimeError("Parser preflight failed")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory / "collection.started").touch(exist_ok=False)
        producer = subprocess.run(
            [*COMPOSE, "run", "--rm", "--no-deps", "-T", "--pull", "never", "sec-transfer"],
            cwd=ROOT,
            input=b"collect-sec-expanded-v1\n" if args.expanded else b"collect-sec-corpus-v1\n",
            capture_output=True,
            timeout=320,
        )
        collect(directory, producer.stdout)
        if producer.returncode:
            raise RuntimeError("Transfer failed. Do not retry automatically")
    if args.section_quality:
        if args.expanded:
            cli.error("--section-quality checks both samples")
        for sample_dir in (DIRECTORY, EXPANDED_DIRECTORY):
            if sample_dir.resolve() != sample_dir:
                raise ValueError("Unexpected corpus location")
            audit_sections(sample_dir, quality=True)
        return
    if args.sections:
        audit_sections(directory)
        return
    if args.audit:
        audit(directory, args.suggestions)
        return
    if args.recheck:
        recheck(directory)
    verify(directory)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(type(error).__name__, file=sys.stderr)
        sys.exit(1)
