# ADR-0029 — OCR for images in PDFs

**Status:** Proposed on 2026-12-27. Nothing in this ADR is approved or built. The
dependencies, the container, the evidence contract and activation each need separate
owner approval.

## Context

Some earnings presentations hold tables, charts and key figures only as images. Native
extraction cannot read them. A survey found unread images on 174 of 772 slides. A review
of 90 of these pages found values that exist only in the image on 18 of them (20%).

The [evaluation](../../eval/visual-evidence.md#b23-ocr-for-images-in-earnings-presentations)
rejected Tesseract and tested RapidOCR with fixed acceptance rules:

| Pages | Numbers found | Wrong numbers accepted |
|---|---:|---:|
| First seven pages, used to develop the rules | 318 of 332 | 0 |
| Second sample, used to develop the split rule | 204 of 217 | 2, from a tiny product name |
| Third sample, rules fixed before the run | 255 of 266 | 0 misread |

In the third sample, three correctly read labels on an image edge also counted as wrong.
They had been excluded in advance. Claude read the reference values from the pages. No
person has checked them.

Two points limit what these results allow:

- The tests scored numbers, not words, units or the link between a value and its label.
- Both image sizes misread `21.4 %` as `24%`, in different rows. In the same row, the
  rules would have accepted the error.

**Conflict with current rules.** The [domain model](../03-domain-model.md) says that
reprocessing creates derived outputs, not new source evidence, and that a span resolves
to exact source text. OCR text is a reading that can be wrong. It cannot become evidence
without an explicit change to that contract.

## Decision drivers

- never present an uncertain reading as exact source text;
- let the reader compare each value with the original page;
- no second path for untrusted PDFs and no credentials or network near native code;
- import and native text keep working when OCR fails;
- no paid provider and no page content leaving the machine.

## Options considered

**Tool**

1. **RapidOCR with ONNX Runtime.** Proposed. It runs locally on one CPU.
2. **Tesseract.** Rejected. It changed leading digits in table values.
3. **Hosted vision model.** Not part of this decision. It costs money, sends pages out
   and can invent values. It may be evaluated later for charts.

**Runtime**

1. **Own container for OCR.** Proposed.
2. **Inside the parser container.** Rejected. One OCR process used up to 699 MiB of
   resident memory. The parser has 640 MiB for two concurrent children.
3. **Inside the worker.** Rejected because it contradicts
   [ADR-0006](./0006-credential-free-parser-runtime.md).

**Use of the text**

1. **Search first, evidence later.** Proposed. Each stage has its own gates.
2. **Evidence at once.** Rejected. The link between values and labels is not tested.
3. **Search only, permanently.** Fallback if the evidence gates fail.

## Proposed decision

```mermaid
flowchart LR
    O[(Original PDF)] --> W[Worker]
    W -->|PDF| P[Parser container<br/>PDFium]
    P -->|Page image and<br/>unread regions| W
    W -->|Page image only| C[OCR container<br/>RapidOCR]
    C -->|Text, boxes,<br/>confidence| W
    W -->|Acceptance rules| D[(Derived OCR text)]
    D --> S1[Stage 1: find the page]
    D -.->|separate approval| S2[Stage 2: labeled evidence]
```

### Isolation

- The parser renders the page and reports unread image regions. The OCR container
  receives only the image, so PDF parsing stays in one place.
- The OCR container follows every runtime rule of ADR-0006. It gets its own internal
  network, shared only with the worker. The worker treats its response as untrusted.
- It processes one page at a time in a separate child process. Start with a memory limit
  of 1.5 GiB and confirm it on the real service.
- OCR runs after the native import as an optional job with its own version and status.
  Failure leaves the document searchable. Limit the pages per document.

### Reading rules

- Read only regions without native text. Native text always takes precedence.
- Read each page at 2,000 and 1,500 pixels. Accept a number only if both sizes agree at
  the same place, no raised sign is in the line and it does not almost touch another
  number.
- Store a rejected number as a visible gap, never as a guess. A sentence or row with a
  gap must not look complete.
- Record tool, model, renderer and rule versions. A change creates a new run.

### Stage 1: find the page

OCR text is searchable in a separate lane. A hit opens the original page and is labeled
"Found in image". The text never enters the answer context and cannot support a claim.
This stage stores no page image.

### Stage 2: labeled evidence

An answer may use OCR text only under this contract:

- A new locator kind, proposed as `PDF_IMAGE_REGION`, stores page, box, recognized text
  and the OCR run. It is never stored as `PDF_PAGE`. Existing spans do not change.
- The original image region is the source. The recognized text is a reading of it. This
  requires new wording in the domain model and an addition to
  [ADR-0009](./0009-stable-source-anchors.md).
- The page image used for the reading is kept as a derived object with its checksum. It
  belongs to [permanent deletion](./0019-permanent-local-document-deletion.md).
- Every such citation is labeled "Read from image" and shows the original page with the
  marked region beside the text. If the image is missing, the citation is not eligible.
- If native text states the same value, cite the native text. If they differ, show the
  conflict.
- A value without a tested link to its row, column or series is not eligible. For tables,
  own position rules create this link without another package. They linked 333 of 356
  values on eight known pages correctly and four wrongly. img2table and RapidTable were
  clearly worse. New pages must confirm the rules.
- Charts whose series are identified only by color stay excluded.

## Dependencies

Checked on 2026-12-27. They belong only in the OCR image, not in the API, worker or
parser.

| Package | License | Released | Known advisories on PyPI |
|---|---|---|---|
| rapidocr 3.10.1 | Apache-2.0, separate model licenses | 2026-12-08 | none |
| onnxruntime 1.32.0 | MIT | 2026-11-13 | none |

RapidOCR also brings opencv-python-headless, NumPy, Shapely, pyclipper, Pillow,
OmegaConf, requests and others. Their exact versions, licenses and advisories are not
reviewed yet. The models are part of the wheel, so the service needs no download.
Rendering needs pypdfium2 in the parser under
[ADR-0027](./0027-pdfium-as-single-pdf-library.md).

## Gates

**Before stage 1 is active**

1. All direct and transitive packages are pinned by hash. Licenses, including the model
   licenses, and advisories are reviewed.
2. Damaged, huge and hostile images, timeouts and memory exhaustion end in a safe state.
   They do not affect the import or other jobs.
3. Isolation tests show no credentials, no external route and no backend network.
4. OCR text cannot reach the answer context. Tests cover stale, deleted and
   foreign-workspace documents.
5. Search with OCR text finds slides that native text misses and does not push out
   native hits on the existing questions.

**Before stage 2 is active**

1. The owner accepts the evidence contract and the changes to the domain model.
2. A stricter check for small percentages is chosen, then tested with fixed rules on
   unused pages. A second person checks the reference. No misread financial value may
   be accepted.
3. Words, units and the link between values and labels pass their own test on tables and
   simple charts.
4. An approved answer sample shows no unsupported claim from OCR text.
5. A browser test opens an OCR citation and shows label, region and original page.

## Consequences

Slides with image tables become findable without trusting every digit. Later, answers can
use them with a visible warning. The project takes on a second native runtime, model
files and security updates. The worker runs one task at a time, so OCR delays other jobs.
At the measured maximum of 8.6 seconds per page, the 174 archived pages would take at
most 25 minutes.

Even with no misread number among 255 matches, an error rate of about 1% remains
possible. Labels and the original page reduce the harm. They do not remove the error.

Images in SEC HTML filings, scanned documents and languages other than English are not
covered.

## Reconsideration triggers

Reconsider if a misread financial value passes the rules, if RapidOCR or its models are no
longer maintained, if too few users open image hits, or if a vision model reads tables and
charts more reliably in an approved comparison.
