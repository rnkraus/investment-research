# P3.1B.1 — Visual evidence reference set

Run from the repository root with the existing locked backend environment.

```sh
uv run --directory backend --no-sync python -m scripts.verify_visual_corpus
```

The [frozen manifest](../fixtures/p3_1b/visual-v1.json) covers five physical
PDF pages and two exhibit images. The verifier checks the manifest and
seven asset digests before parsing. It accepts no document paths from the
command line. It needs no archive, browser, model, SEC connection or API key.
The backend unit suite runs this check in CI.

## What the text path can recover

The baseline uses pypdf 7.4.2 and sec-text-v3.11 with selectolax 1.0.2.
It counts exact value occurrences on a PDF page or in the parent HTML text.
It does not measure answer accuracy. A matching number can belong to a
different chart. No OCR or visual interpretation was run.

| Input | Cases | Value occurrences in text | What to check visually |
| --- | ---: | ---: | --- |
| [Quarterly slides](../fixtures/p3_1b/quarterly.pdf), page 1 | 4 | 4 | The two occurrences of 638.8 refer to different metrics and quarters. Drawing order crosses panels. |
| Same deck, page 2 | 2 | 2 | Keep the raised 1 separate from $500. Preserve the target condition and distinguish $325 million contracted. |
| [Simulated scan](../fixtures/p3_1b/scan.pdf), page 1 | 2 | 0 | This PDF has a JPEG and no text layer. Preserve the decimal, GW and negative percentage. |
| [Operations](../fixtures/p3_1b/operations.pdf), page 1 | 2 | 1 | West is repeated in prose. East appears only in the chart. The bar lengths are nearly equal. |
| Same deck, page 2 | 2 | 1 | Map the 90° rotated page back to the displayed North label. Withhold an exact value for the unlabelled South bar. |
| [Synthetic exhibit](../fixtures/p3_1b/release.htm) with [Q1](../fixtures/p3_1b/page-1.jpg) and [Q2](../fixtures/p3_1b/page-2.jpg) | 4 | 1 | Keep both similar pages, distinguish +0.05 from −0.05 percentage points and avoid double counting Q1 revenue. Ignore the repeated logo. |

Across 16 questions, 7 values have native text, 2 have overlapping text
and image evidence, 6 are image-only and 1 is unavailable. The HTML
parser reports four omitted image references including the two logos.
The scan test observes the PDF adapter before any downstream empty-text
rejection. None of the image-only values are enabled as archive evidence.

## Reference and scoring rules

These are synthetic English test materials authored for this project.
The fictional deck uses vector shapes, positioned text, a raster chart
and a rotated page. The simulated scan includes grain and JPEG compression.
The exhibit is a local HTML and image pair of pages, with no live filing.
The frozen bytes are the inputs. Generating new PDFs from extracted text
would lose the drawing order and invalidate the comparison.

- Each region is `[visible text, left, top, width, height]` in a 960 × 540
  display frame, measured from the top left after rotation. All 44 regions
  were checked visually against the displayed pages. Rescale candidate
  coordinates to this frame before comparing. The boxes cover selected
  labels and values, not a full transcription of each page.
- Bind a PDF region to its digest and one-based physical page. Bind an
  exhibit region to the HTML digest, referenced asset name and asset digest.
  Region names are local to one surface. These labels are evaluation data,
  never inputs to the extractor or sources for an answer.
- Compare value text, unit, sign, scale, period and metric separately.
  A complete case needs the value and every named context region on the
  correct surface. Record missing, misread and misassigned values separately.
  Never give credit for a correct number under the wrong label.
- For B.2 report literal matches out of 15, complete associations out of 15,
  visible region matches out of 44 and the abstention separately. Count a
  region once when its text matches after whitespace folding and its box has
  at least 0.5 intersection over union with the reference. Record raw misses
  for review, including minus signs and footnote markers. Report duplicate
  evidence for the two overlap cases and any retained logo separately.
- Compare tools on identical bytes. Record tool and model versions, CPU,
  peak memory, processing time, render resolution and failures. Separate
  rendering, text extraction and interpretation. A renderer alone cannot
  satisfy the chart association checks.

## B.2.1 PDF rendering

**Decision.** Carry pypdfium2 into the native text and position comparison.
Keep Poppler as a reference. All three engines passed this narrow visual
check. PDFium had the lowest elapsed time and container memory peak here.
The application still uses pypdf. No runtime dependency, profile or
evidence policy changed.

### Results

One fresh Linux ARM64 container per engine, Python 3.14.7, one CPU, 640 MiB,
64 processes, a 20 second timeout and a read-only filesystem with 32 MiB of
temporary space. Each run rendered the same five pages once at 144 dpi
(1920 × 1080 RGB). The two SEC JPEGs need no PDF renderer.

| Renderer | Pages | Readable crops | Render elapsed | Container CPU | Peak memory |
| --- | ---: | ---: | ---: | ---: | ---: |
| pypdfium2 5.15.2, PDFium 159.0.8149.0 | 5/5 | 34/34 | 61.02 ms | 210.52 ms | 41.28 MiB |
| Poppler pdftoppm 25.03.0-5+deb13u4 | 5/5 | 34/34 | 95.39 ms | 256.36 ms | 44.53 MiB |
| PyMuPDF 2.3, MuPDF 1.28.7 | 5/5 | 34/34 | 346.71 ms | 489.88 ms | 149.23 MiB |

Render elapsed includes initial engine import or CLI startup, document open,
rendering and transfer into RGB buffers. Poppler starts once per PDF.
Container CPU and peak memory include the harness and crop checks up to
the measurement, before proof sheet encoding. These single observations
do not establish steady-state performance or limits for full filings.

The script checks dimensions, frame count and contrast in each frozen
rectangle. A separate visual inspection of all three sheets confirmed the
expected text at those locations, including both 638.8 labels, the raised
footnote, rotated slide, embedded chart and the scan's minus sign.
The rectangles were supplied by B.1. No engine had to detect a box,
transcribe a value or associate it with a quarter. Those scores remain open.

### Reproduction

From the repository root, build the local test image and run the comparison.
Only the build needs registry access. Its dedicated Docker ignore file
admits the synthetic inputs, benchmark scripts and selected modules for
the text baseline. The render target copies only its own script, the
frozen manifest and three synthetic PDFs from the repository.

```sh
docker build -t investment-research-pdf-comparison:b2 -f eval/pdf-renderers/Dockerfile .
sh eval/pdf-renderers/compare.sh
```

The [launcher](pdf-renderers/compare.sh) resolves the local image once and
starts three non-root containers without networking, capabilities or host
mounts. It prints per-engine JSON and writes a new ignored review directory
under `eval/local/`. Read the PNG strips in PDF order from the manifest's
`sha256` keys (quarterly, operations, scan), then physical page and region
order. Compare the strips to the expected text separately. Blank regions
fail the automatic check even if every page was rendered.

The [test image](pdf-renderers/Dockerfile) uses a fixed Python dependency
cutoff and the Debian trixie Poppler package available at build time.
Record actual versions on each run. Rebuilds can pick up distro updates.
The [PDFium bindings](https://pypdfium2.readthedocs.io/en/stable/python_api.html)
require serialization within a process. Review the specific native builds,
licenses and advisories again before any production decision.

## B.2.2 Native text and positions

**Decision.** Keep the existing pypdf text profile. Continue evaluating
PDFium for both rendering and text with the raised-digit rule. Poppler
is a useful independent position reference. The small synthetic comparison
does not justify a production replacement or two permanent extraction paths.

Run the [text comparison](../backend/scripts/compare_pdf_text.py) from the
repository root. The text target adds the current pypdf adapter, its minimal
domain dependencies, pdfplumber and the shared synthetic financial controls
to the B.2.1 test setup. It does not change the renderer target.

```sh
docker build --target text -t investment-research-pdf-comparison:b2-text -f eval/pdf-renderers/Dockerfile .
sh eval/pdf-renderers/compare.sh text
```

### Results

One corrected run under the B.2.1 container limits on Linux ARM64.
Each engine read the same five PDF pages. The PDFium preview reused the
same characters and measurements. CPU and memory refer to the container
through extraction, before the seven small control PDFs. Elapsed time
includes cold imports and the active pypdf adapter's contract validation,
or three CLI calls for Poppler. This compares the tested paths, not steady
state library speeds.

| Path | PDF value occurrences | Native regions | Financial controls | Elapsed | CPU | Peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Current pypdf 7.4.2 | 8/11 | unavailable | 7/7 | 282.80 ms | 435.65 ms | 66.20 MiB |
| PDFium via pypdfium2 5.15.2 | 7/11 | 17/23 | 4/7 | 43.28 ms | 198.24 ms | 26.79 MiB |
| Same PDFium output with digit separation | 8/11 | 18/23 | 7/7 | shared | shared | shared |
| PyMuPDF 2.3 | 8/11 | 22/23 | 4/7 | 333.15 ms | 485.69 ms | 149.67 MiB |
| Poppler 25.03.0-5+deb13u4 | 8/11 | 22/23 | 5/7 | 18.88 ms | 177.12 ms | 22.87 MiB |
| pdfplumber 0.11.11 | 7/11 | 20/23 | 4/7 | 131.15 ms | 286.20 ms | 35.55 MiB |

### Interpretation

- Eleven answerable PDF cases include three image-only values and one
  mixed slide value repeated in native prose. Eight occurrences are
  available to a text extractor. Count repeated values on a page separately.
  The scan correctly returned empty text in every path. The four exhibit
  questions, OCR, chart associations and the unlabelled bar abstention
  are outside this comparison.
- Of the 34 PDF regions, 23 contain native text. The other 11 are in the
  scan and embedded chart. The existing pypdf adapter has no word boxes.
  For the others, score contiguous whole words against each reference
  rectangle after rotation using the B.1 threshold. No word is reused.
  PyMuPDF and pdfplumber expose separate text and word outputs. Poppler
  uses the words from `pdftotext -bbox` for both. PDFium uses its text
  range and checks it against whitespace-grouped internal characters.
- All four position adapters missed the exact word sequence for the
  contracted amount ending a sentence, even when the value itself was
  present. The PDFium preview's four other misses had matching text but
  insufficient box overlap. The first capital return scored 0.492, the
  footnote marker 0.320, North 0.430 and South 0.467. Its tight glyph
  boxes and other tools' word boxes are not interchangeable. The overlap
  score alone cannot distinguish a small box from a shifted box.
- No engine placed the left panel's second value before the right panel's
  heading in the text stream. This single reading-order probe explains
  why finding the value alone cannot validate a chart association.
- The [financial controls](../backend/scripts/pdf_financial_fixtures.py)
  require exact text after whitespace folding. Raw PDFium, PyMuPDF and
  pdfplumber joined raised digits into `$5001 million`, `Rate 11/2%` and
  `Term 302 days`. Poppler split a same-baseline amount into `$50 0` and
  inserted a space before the percent sign in the fraction. On the separate
  guidance slide, raw PDFium and pdfplumber also produced `$5001`.
- The PDFium preview inserts a boundary between adjacent digits only on
  unrotated pages when the next digit moves right, is smaller and rises
  by less than the preceding font size. It uses no expected answers.
  It does not cover arbitrary rotations, crops, encodings or writing modes.

The initial comparison was discarded. The synthetic control generator had
embedded a stream directly in a page dictionary. It now writes an indirect
stream with unchanged drawing commands and expected strings. An independent
scan check now identifies the page by kind rather than assuming it is last.
Both defects have regression tests.

Before replacing pypdf, verify reading order and position mapping on
independently reviewed real PDFs, repeat the approved retrieval comparison,
check encrypted documents and resource limits, and replay historical
citations against their original stored blocks under
[ADR-0009](../docs/adr/0009-stable-source-anchors.md). A new text profile
would require explicit activation and a separate migration decision.

## Separate real-document checks

This small regression set does not establish accuracy on unseen filings.
Keep real originals and derived images out of Git. Before rollout, repeat
the [Marvell 2A29 comparison](pdf-shared-ranking.md#a1310-cash-flow-chart-review)
on physical pages 14 and 9 and the [IREN EX-99.1 review](../docs/17-sec-edgar-implementation-plan.md#additional-html-regression-case-iren-q2-fy26)
on all twelve image references. Confirm versions and rights before use.
Neither real case is counted in this baseline. SEC downloads, model calls
and activation require separate approval. Indexing derived text also needs
the B.10 evidence decision.
