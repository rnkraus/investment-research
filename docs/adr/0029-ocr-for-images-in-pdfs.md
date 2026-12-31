# ADR-0029 — OCR for images in PDFs

**Status:** Proposed on 2026-12-27. On 2026-12-28 the owner approved building it without
turning it on. Reading, storage, search and labeled evidence are
[built and switched off](#implementation). On 2026-12-29 the owner approved the dependencies and
the container. Activation, reading the existing archive and the evidence contract each need
separate owner approval.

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
    C -->|Text, boxes,<br/>edges of the signs| W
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
  Failure leaves the document searchable. Read at most 60 pages per document at first. Pages
  that failed or were left out stay visible in the result.

### Reading rules

- Read only regions without native text. Native text always takes precedence.
- Read each page at 2,000 and 1,500 pixels. Accept a number only if both sizes agree at
  the same place, no raised sign is in the line and it does not almost touch another
  number.
- Store a rejected number as a visible gap, never as a guess. A sentence or row with a
  gap must not look complete. The gap is shown as `[?]`.
- Link a table value only if the [position rule](../../eval/visual-evidence.md#table-structure)
  finds the same row label and column heading with and without the rejected numbers. A value
  whose label or heading has a gap stays in the text, without a link.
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

## Implementation

| Part | State |
|---|---|
| Find unread images and render the page in the parser | Built |
| OCR service with one child per image, and its client | Built |
| Rules for text, gaps and table values | Built and replayed on the stored OCR results |
| Storage, deletion and the job in the worker | Built. The database tests passed on 2026-12-28 |
| Stage 1: search in the text of images, shown as "Found in image" | Built |
| Stage 2: [labeled evidence](#labeled-evidence) | Built. The database tests passed on 2026-12-28 and the browser test on 2026-12-29 |
| Packages, [container](#container), network and isolation test | Built. The isolation test passed on 2026-12-29 |

The unit tests use a fake PDFium and a fake RapidOCR. On 2026-12-28 the reading also ran with
the real tools on
[three synthetic PDFs](../../eval/visual-evidence.md#text-and-tables-through-the-application-rules).
The parser and the OCR service reject these requests unless the exact package version is
installed.

| Switch, all off by default | Effect |
|---|---|
| `COMPOSE_PROFILES=image-text` | Compose starts the OCR container |
| `INVESTMENT_RESEARCH_PDF_IMAGE_TEXT` | The worker reads images and also needs the OCR container. The API adds the hits to the archive search |
| `INVESTMENT_RESEARCH_PDF_IMAGE_EVIDENCE` | The worker also stores citable table rows with their page image |
| `image_evidence` in `ApiCompositionOptions` | Answers may use these rows. No environment variable sets it |

Set the profile and the first variable together. Without the container, the worker cannot reach
the service and stops each run after two pages. Outside of Compose, the worker also needs
`INVESTMENT_RESEARCH_OCR_ENDPOINT_URL`.

The [replay](../../eval/visual-evidence.md#text-and-tables-through-the-application-rules) linked
317 of 356 table values and none wrongly. The other 39 are missing or stay unlinked.

### Container

```mermaid
flowchart LR
    subgraph P[Network parser, internal]
        PA[parser]
    end
    subgraph O[Network ocr, internal]
        OC[ocr]
    end
    W[worker] -->|PDF| PA
    W -->|page image| OC
```

- The `ocr` target of the backend Dockerfile adds the `ocr` dependency group to the common
  runtime. No other image contains OpenCV, NumPy, Pillow or ONNX Runtime.
- The build installs wheels only and starts the engine once without a network. It fails if a
  library is missing or a model would need a download.
- The service has no secret, volume or published port. It may use 1 CPU, 1.5 GiB and
  64 processes. Its child may use 1,280 MiB of data memory.
- `scripts.verify_ocr_isolation` reads a synthetic scan from the worker through the parser and
  the OCR service. It also sends a damaged image, noise and stripes, and then reads the scan
  again. Backend, parser and internet must be unreachable from the service.
- On 2026-12-29 the service rejected the damaged image after 0.3 s. It finished noise after
  1.7 s and stripes after 1.9 s, and then read the scan again.

### Storage and job

```mermaid
flowchart LR
    I[PDF is searchable] --> T[Repair tick<br/>every 30 seconds]
    T --> R[(image_text_runs)]
    T -->|message with the run ID| W[Worker: one step]
    W -->|first step| S[List pages with images]
    W -->|every other step| P[Read one page]
    S --> D[(image_text_pages)]
    P --> D
    D -->|pages left| W
```

- **The stored run is the intent.** A message only names it. A lost or repeated message
  changes nothing, and the repair tick sends it again.
- **One message does one step.** The worker runs one task at a time, so an import or a
  deletion waits for one page at most and not for 60.
- **A failure stays small.** An unreadable page is marked and left out. If a service does
  not answer, the step is tried three times. Two such pages in a row stop the run.
- **Only new documents are read by themselves**, up to one day after their import. The
  existing archive needs the command `python -m investment_research.request_image_text`.
  It only counts. `--apply` requests the missing PDFs and `--retry-failed` reopens failed
  pages and runs.
- **Deletion:** a deleted document disappears from the search at once. The purge removes
  runs and pages together with the document version.
- **A new reader, renderer or rule version** starts a new run. The search ignores results
  of the older one.

### Search

The search reads only `image_text_pages`. A hit names document and page and has no chunk ID,
so it does not fit into the contracts of the answer path. A test also forbids imports from
that path. Each hit shows up to five complete lines, and a rejected number stays `[?]`.

The archive search shows these pages below the passages, labeled "Found in image". They form
their own list and are left out of a search by meaning.

A page appears only if it holds at least half of the weight of the words that occur in any
image. In the [offline measurement](../../eval/visual-evidence.md#searching-the-text-of-images),
the page of a table that exists only as an image came first for 80% of the questions and was
always among the first three. Keyword search in the native text never found it.

### Labeled evidence

```mermaid
flowchart LR
    R[Checked reading<br/>of one page] --> B[Rows with label,<br/>column and value]
    B --> E[(Own processing run<br/>and page image)]
    Q[Question] --> S[Search in rows]
    E --> S
    S -->|"at most 2, image unchanged"| A[Answer and<br/>evidence check]
    A --> C["Citation 'Read from image'<br/>with the marked value"]
```

- **One line per table row.** It repeats the row label and names every column:
  `Services margin | March 2026: 75.4% | March 2025: 74.7%`. One line is the smallest
  citable unit, so a value never loses its label.
- **Only linked values.** Text outside of tables, gaps and values without a tested link never
  become evidence. If a page has two different numbers under the same labels, both are left out.
- **Own processing run.** The rows have their own run, chunk set and locator kind
  `PDF_IMAGE_REGION`. Embeddings and the normal search do not see them.
- **Bound to the text layer.** A row counts only while the reading, its page image and the
  searched text layer of the same document are active. The text layer also names the document
  for the evidence check.
- **Last in the selection.** At most two rows are added at the end. They fill free space or
  replace passages of the lower half, also those that the page search added. A table and the
  heading added for it stay. If the question names one company, only its reviewed documents
  count.
- **Own instructions.** Generator and evidence check are told that software read the row. Without
  such a row, both prompts stay unchanged. Selector, prompt and validation versions record the
  switch.
- **The view needs no renderer.** It shows the stored image that was read, with the values of
  the cited row marked. Citations stay readable after the switch is turned off.

**Differences from the contract above**

| Contract | Built |
|---|---|
| Show a conflict between image and native text | The value from the image is withheld. The text layer is the better source, and nothing decides which one is right |
| No citation without its image | The image is checked before an answer uses the row. If it disappears later, the citation keeps its text and label and opens the original page without a mark |

**Known limits**

- A conflict is found by equal labels. `Q2 26` and `March 2026` are not recognized as the same
  period.
- Pages that were read before `INVESTMENT_RESEARCH_PDF_IMAGE_EVIDENCE` was on stay search-only
  until they are read again.
- A new reader or rule version keeps the old rows in use until the new reading has its first row.
  Earlier citations always keep theirs.
- The page image is stored just before the database commit. If the commit fails, the next try
  replaces the image, and permanent deletion also finds one without a row.
- The threshold and the limit of two rows were measured on a small corpus or chosen. No answer
  has been generated from such a row yet.

## Dependencies

Checked on 2026-12-29. They belong only in the OCR image, not in the API, worker or
parser. The lockfile pins every file by hash.

| Package | License | Released | Known advisories on PyPI |
|---|---|---|---|
| rapidocr 3.10.1 | Apache-2.0, also for the models | 2026-12-08 | none |
| onnxruntime 1.32.0 | MIT | 2026-11-13 | none |
| opencv-python-headless 5.1.0.95 | Apache-2.0 | 2026-11-17 | none |
| numpy 2.5.5 | BSD-3-Clause, parts under other permissive licenses | 2026-11-15 | none |
| pillow 13.0.0 | MIT-CMU | 2026-10-16 | [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9), no fixed release |
| shapely 2.2.0 | BSD-3-Clause | 2026-10-07 | none |
| omegaconf 2.4.0 | BSD-3-Clause | 2026-10-09 | none |
| pyclipper 1.4.0 | MIT, Clipper under BSL-1.0 | 2025-12-01 | none |
| tqdm 4.70.2 | MPL-2.0 and MIT | 2026-12-15 | none |
| flatbuffers 26.12.11 | Apache-2.0 | 2026-12-12 | none |
| colorlog 6.12.0 | MIT | 2026-07-23 | none |

- **NumPy** 2.6.0 appeared on 2026-12-28 and is too new for the release-age policy.
- **Pillow:** the advisory concerns only integer division in `ImageMath`. RapidOCR 3.10.1
  [opens images](https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/rapidocr/utils/load_image.py)
  without it, and the service accepts only PNG. A crash would end only the child. Update Pillow
  once the fix is released.
- **Models:** they are converted PaddleOCR models inside the wheel, so the service needs no
  download. RapidOCR lists their
  [licenses](https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md).
- requests, PyYAML, protobuf, packaging and six are already part of the backend. RapidOCR uses
  requests only for image addresses and model downloads. The service passes bytes and has no
  external network.
- The table shows the licenses of the packages. The licenses of native libraries inside the
  wheels were not reviewed. This matters before an image is given to others.

Rendering needs pypdfium2 in the parser under
[ADR-0027](./0027-pdfium-as-single-pdf-library.md).

## Gates

**Before stage 1 is active**

1. All direct and transitive packages are pinned by hash. Licenses, including the model
   licenses, and advisories are reviewed.
2. Damaged, huge and hostile images, timeouts and memory exhaustion end in a safe state.
   They do not affect the import or other jobs. *Damaged and hostile images passed in the
   container on 2026-12-29. A timeout and memory exhaustion did not occur there.*
3. Isolation tests show no credentials, no external route and no backend network. *The tests
   passed on 2026-12-29.*
4. OCR text cannot reach the answer context. Tests cover stale, deleted and
   foreign-workspace documents. *The tests passed on 2026-12-28.*
5. Search with OCR text finds slides that native text misses and does not push out
   native hits on the existing questions. *Image hits form their own list, so they cannot
   push out others. Measured offline on 67 pages. New pages must confirm it.*

**Before stage 2 is active**

1. The owner accepts the evidence contract and the changes to the domain model.
2. A stricter check for small percentages is chosen, then tested with fixed rules on
   unused pages. A second person checks the reference. No misread financial value may
   be accepted.
3. Words, units and the link between values and labels pass their own test on tables and
   simple charts.
4. An approved answer sample shows no unsupported claim from OCR text.
5. A browser test opens an OCR citation and shows label, region and original page. *The test
   passed with mocked responses on 2026-12-29.*

## Consequences

Slides with image tables become findable without trusting every digit. Later, answers can
use them with a visible warning. The project takes on a second native runtime, model
files and security updates. The worker runs one task at a time, so OCR delays other jobs by
one page each time. At the measured maximum of 8.6 seconds per page, the 174 archived pages would take at
most 25 minutes.

Even with no misread number among 255 matches, an error rate of about 1% remains
possible. Labels and the original page reduce the harm. They do not remove the error.

Images in SEC HTML filings, scanned documents and languages other than English are not
covered.

## Reconsideration triggers

Reconsider if a misread financial value passes the rules, if RapidOCR or its models are no
longer maintained, if too few users open image hits, or if a vision model reads tables and
charts more reliably in an approved comparison.
