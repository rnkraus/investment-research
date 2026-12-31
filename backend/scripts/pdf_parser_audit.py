"""Private, read-only capture for B.2.2b-e. Never persist the input PDFs."""

import argparse
import base64
import json
import sys
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, TypeAdapter

from investment_research.modules.processing.domain import StructureBlock
from scripts import compare_pdf_dense as dense
from scripts import compare_pdf_parsers as trial
from scripts import pdf_comparison_corpus as corpus
from scripts.compare_pdf_hybrid import check_destination
from scripts.compare_pdf_renderers import proof_sheet
from scripts.pdf_diagnostics import publish, read
from scripts.pdf_financial_fixtures import CASES, financial_pdf
from scripts.pdf_number_proof import HEIGHT, WIDTH
from scripts.pdf_text_probe import Result

ROOT = Path(__file__).resolve().parents[2] / "local-docs" / "pdf-b22"
CAPTURE = ROOT / "paired.json"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    document: UUID
    category: str
    archived: tuple[StructureBlock, ...]
    parser: str
    outputs: dict[str, Result]
    reference: dict[int, list[str]]

    def source(self) -> corpus.Document:
        return corpus.Document(self.document, self.category, self.archived)


RECORDS = TypeAdapter(list[Record])


def verify_cohort(docs: list[corpus.Document], questions: list[corpus.Question]) -> None:
    digest = sha256("".join(q.case.model_dump_json() for q in questions).encode()).hexdigest()
    if digest != dense.QUESTIONS or corpus.fingerprint(docs) != dense.CORPUS:
        raise ValueError("archive or questions changed")


def load(digest: str) -> tuple[list[Record], list[corpus.Question]]:
    data = read(CAPTURE)
    if sha256(data).hexdigest() != digest:
        raise ValueError("different capture")
    records = RECORDS.validate_json(data)
    _, questions = corpus.cohort()
    verify_cohort([r.source() for r in records], questions)
    return records, questions


def parser_versions() -> dict[UUID, str]:
    scope = corpus.paired_cohort(*corpus.cohort())
    rows = corpus._execute(
        corpus._begin(scope)
        + f"""
        SELECT json_build_array(r.id,r.parser_version,r.parser_config_version,
            r.chunking_config_version)
        FROM wanted w JOIN documents d ON d.id=w.document_id AND d.current_version_id=w.version_id
        JOIN chunk_sets s ON s.workspace_id=d.workspace_id AND s.document_version_id=w.version_id
            AND s.is_active
        JOIN processing_runs r ON r.id=s.processing_run_id AND r.workspace_id=d.workspace_id
            AND r.document_version_id=w.version_id
        WHERE d.workspace_id='{corpus.SCOPE}' AND d.lifecycle_state='ACTIVE';
        ROLLBACK;
        """
    )
    return {UUID(key): "/".join(versions) for key, *versions in map(json.loads, rows.splitlines())}


def number_delta(a: str, b: str) -> tuple[list[str], list[str]]:
    left, right = (Counter(trial.NUMBER.findall(t)) for t in (a, b))
    return list((left - right).elements()), list((right - left).elements())


def proofs(
    image: str, data: bytes, requests: list[tuple[int, str, list[str]]], crops: list[list[bytes]]
) -> dict[int, list[str]]:
    reference = {}
    for i in range(0, len(requests), 32):
        group = requests[i : i + 32]
        payload = json.dumps(group).encode() + b"\n" + data
        out = trial.isolated(image, payload, "proof")
        for (page, _, _), line in zip(group, out.splitlines(), strict=True):
            index, numbers, encoded = json.loads(line)
            decoder = zlib.decompressobj()
            rgb = decoder.decompress(
                base64.b64decode(encoded, validate=True), WIDTH * HEIGHT * 3 + 1
            )
            if (
                index != page
                or not decoder.eof
                or len(rgb) != WIDTH * HEIGHT * 3
                or not all(trial.NUMBER.fullmatch(t) for t in numbers)
            ):
                raise ValueError("invalid proof")
            reference[page] = numbers
            crops.append([rgb[y : y + 3 * WIDTH] for y in range(0, len(rgb), 3 * WIDTH)])
    return reference


def capture(image: str) -> None:
    check_destination(CAPTURE)
    if any(ROOT.iterdir()):
        raise ValueError("review directory not empty")
    docs, questions, files = trial.inputs()
    verify_cohort(docs, questions)
    versions = parser_versions()
    crops: list[list[bytes]] = []
    records = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i, doc in enumerate(docs, 1):
            first = doc.blocks[0]
            parser = versions[first.processing_run_id]
            outputs = {}
            reference = {}
            if first.document_version_id in files:
                data = trial.original(doc, *files[first.document_version_id])
                jobs = {e: pool.submit(trial.parse, image, data, e) for e in trial.ENGINES}
                outputs = {e: jobs[e].result() for e in trial.ENGINES}
                requests = []
                for a, b in zip(
                    outputs["pypdf"].document.pages, outputs["pdfium"].document.pages, strict=True
                ):
                    left, right = number_delta(a.text, b.text)
                    if left or right:
                        label = (
                            f"{i:03}.{a.page_number:03} "
                            + f"{','.join(left)[:18]:18} {','.join(right)[:18]:18}"
                        )
                        requests.append((a.page_number, label, left[:3] + right[:3]))
                reference = proofs(image, data, requests, crops)
                del data
            records.append(
                Record(
                    document=doc.id,
                    category=doc.category,
                    archived=doc.blocks,
                    parser=parser,
                    outputs=outputs,
                    reference=reference,
                )
            )
            if i % 20 == 0:
                print(f"{i} versions, {len(crops)} discrepancies", file=sys.stderr, flush=True)
    payload = RECORDS.dump_json(records)
    publish(CAPTURE, payload)
    for start in range(0, len(crops), 24):
        publish(ROOT / f"review-{start // 24 + 1}.png", proof_sheet(crops[start : start + 24]))
    print(json.dumps({"pages_for_review": len(crops), "digest": sha256(payload).hexdigest()}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--capture", action="store_true")
    args = cli.parse_args()
    try:
        if args.capture:
            capture(trial.image_id())
        else:
            samples: list[list[bytes]] = []
            proofs(
                trial.image_id(),
                financial_pdf(CASES["footnote"][0]).getvalue(),
                [(1, "test", ["$500", "1"])],
                samples,
            )
            if len(set(b"".join(samples[0]))) < 2:
                raise ValueError("blank proof")
            print("Synthetic crop verified")
    except Exception as exc:
        trace = exc.__traceback__
        while trace and trace.tb_next:
            trace = trace.tb_next
        sys.exit(
            f"Stopped ({type(exc).__name__}, line {trace.tb_lineno if trace else 0}). No retry."
        )
