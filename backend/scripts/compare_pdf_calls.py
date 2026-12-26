"""A.13.9 offline replay. Keep the two revised Meta pools private and text-free."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from traceback import extract_tb
from typing import Any

from investment_research.modules.evidence.contracts import BoundCandidate
from investment_research.modules.search.report_source_context import requested_citation_report
from scripts import compare_pdf_reports as reports
from scripts import pdf_diagnostics as audit
from scripts import pdf_hybrid_replay as ranks
from scripts.compare_pdf_chunking import candidates
from scripts.compare_pdf_hybrid import check_destination, preview_candidates
from scripts.pdf_product_probe import Hit

KEY = "2A70"
ARMS = ("baseline", "preview")
POLICY = "pdf-report-calls-a139-v1"
REPORT = reports.REPORT.with_name("call-pools-a139.json")


def binding(c: BoundCandidate) -> Hit:
    s = c.source
    blocks = [m.block for m in c.members]
    if (
        not blocks
        or "\n".join(b.text for b in blocks) != s.text
        or any(
            b.document_version_id != s.document_version_id
            or b.page_number != s.page_number
            or b.processing_run_id != blocks[0].processing_run_id
            for b in blocks
        )
    ):
        raise ValueError("invalid mapping")
    return Hit(
        document=s.document_id,
        version=s.document_version_id,
        run=blocks[0].processing_run_id,
        blocks=[b.id for b in blocks],
        page=s.page_number,
        separators="\n" * (len(blocks) - 1),
        digest=sha256(s.text.encode()).hexdigest(),
        grade=0,
    )


def capture() -> dict[str, Any]:
    check_destination(REPORT)
    snapshot, questions, docs, catalog = reports.inputs()
    prior = json.loads(audit.read(reports.REPORT))
    if prior["policy"] != reports.POLICY or prior["questions"] != len(questions):
        raise ValueError("wrong control")
    scopes = {}
    changed = {}
    others: Counter[str] = Counter()
    for q in questions:
        question = q.case.question
        previous = reports.resolve(question, catalog)
        current = reports.resolve(question, catalog, distinguish_calls=True)
        if previous != current:
            changed[q.key] = [previous[0], current[0]]
        request = requested_citation_report(question)
        if request and request.format == "call" and q.key != KEY:
            others[current[0]] += 1
        if current[1] is not None:
            scopes[q.key] = current[1]
    result: dict[str, Any] = dict(
        policy=POLICY,
        questions=len(questions),
        versions=len(docs),
        changes=changed,
        other_call_requests=others,
        activation="blocked",
        provider_calls=0,
    )
    pools: dict[str, list[Hit]] = {}
    for name, layout, chunks in (
        ("baseline", snapshot.baseline, [c for d in docs for c in candidates(d, False)]),
        ("preview", snapshot.preview, preview_candidates(docs, pdf_only=True)),
    ):
        if len(chunks) != (10957 if name == "baseline" else 3080):
            raise ValueError("layout drift")

        def observe(key: str, pool: list[BoundCandidate], label: str = name) -> None:
            if key == KEY:
                pools[label] = [binding(c) for c in pool]

        arm = reports.compare(layout, chunks, questions, scopes, observe=observe)
        rows = arm.pop("cases")
        for key in (set(rows) | set(prior[name]["cases"])) - changed.keys():
            if json.loads(json.dumps(rows.get(key))) != prior[name]["cases"].get(key):
                raise ValueError("unexplained ranking drift")
        arm["changed_cases"] = {key: rows.get(key) for key in changed}
        result[name] = arm
    payload = audit.POOLS.dump_json(pools)
    return dict(
        result=result,
        pools=json.loads(payload),
        digest=sha256(payload).hexdigest(),
        ranks=sha256(audit.read(ranks.PDF_CACHE)).hexdigest(),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--capture-local", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CI"):
        parser.error("local only")
    if args.capture_local:
        audit.publish(REPORT, json.dumps(capture()).encode())
    data = json.loads(audit.read(REPORT))
    if data["result"]["policy"] != POLICY:
        raise ValueError("wrong report")
    print(json.dumps(data["result"], indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        frame = extract_tb(error.__traceback__)[-1]
        raise SystemExit(
            f"Stopped ({type(error).__name__}, {frame.name}, line {frame.lineno})."
        ) from None
