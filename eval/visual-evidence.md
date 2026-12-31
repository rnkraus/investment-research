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

## B.2.2a Paired archive retrieval

The [local comparison](../backend/scripts/compare_pdf_parsers.py) uses the
[A.13 cohort](pdf-shared-ranking.md#a1312-pdf-rollout-decision) of 124
active PDF originals and five unchanged pasted texts. It evaluates 176
questions against 231 page-anchored targets, including 197 with digits
in their markers. Both arms use the existing M1 source-block layout,
PostgreSQL Weighted OR and the same deterministic tie order. A match
requires every marker for one accepted passage in one block of the
specified version and physical page. A separate availability count
searches all eligible blocks before ranking.

The [probe](../backend/scripts/pdf_text_probe.py) compares the current
pypdf 7.4.2 adapter with pypdfium2 5.15.2. PDFium keeps line breaks,
normalizes CRLF and CR to LF and applies the raised-digit rule on
unrotated pages with aligned digit indices. Both use the application's
page splitter and lexical output builder. The first attempt stopped on
PDF 34 because the test rejected a NUL before the existing M1 conversion
to a space. The corrected path applies that conversion after splitting,
preserving offsets and dropping blocks containing only whitespace.

The harness verifies the local version, size and digest before sending
identical bytes to separate disposable containers. Each runs as a non-root
user with no network, host mounts, Docker logging or app credentials.
Limits per input are 25 MiB, 250 pages, two million characters, one CPU,
640 MiB of memory and a 30-second process alarm. Only temporary PostgreSQL
tables are populated for search and transactions roll back. No live SEC
requests, new embeddings, reranking, answers or index changes are involved.
The existing dense rankings are tied to the former chunks.

### Results on the local archive

**Decision.** Retain pypdf for native text. Keep PDFium as the rendering
candidate. Inspect the seven missing marker matches and the changes in
block boundaries before considering a text profile change.

The corrected run completed all 124 pairs and 1,995 physical pages.
The A.13 archive fingerprint starts with `9e2c374f7b1d`. Six queries used
the standard lexical fallback in both arms. Columns compare fresh parses.

| Metric | Current pypdf | PDFium with digit separation |
| --- | ---: | ---: |
| Targets matched in any eligible block | 229/231 | 222/231 |
| Targets in top 5 | 136/231 | 141/231 |
| Targets in top 10 | 166/231 | 176/231 |
| Questions complete in top 10 | 127/176 | 128/176 |
| First-hit MRR at 10 | 0.4861 | 0.4883 |
| Targets with numeric markers in top 10 | 139/197 | 149/197 |
| Targets retained under context and citation limits | 159/231 | 162/231 |
| Questions complete under those limits | 121/176 | 118/176 |
| Search chunks including pasted texts | 5,265 | 2,230 |
| PDF characters before lexical normalization | 3,977,896 | 3,889,216 |
| Median extraction process CPU per PDF | 180.67 ms | 80.93 ms |

PDFium gained 22 and lost 12 targets at ten. Six losses also failed
the pre-ranking marker check (`1A10.1`, `1A39.1`, `2A21.1`, `2A22.1`,
`2A64.2`, `2A82.1`). The seventh missing match, `2A70.1`, was already
outside the pypdf top ten. No previously unavailable marker was recovered.
A missing match can reflect formatting or a block split. It does not by
itself establish omitted content. Larger chunks can match more markers
while consuming more of the context budget. The context check replays
the lexical list with an eight-chunk ceiling and the existing character
and citation limits. Historical citation replay and answer quality remain
unmeasured here.

After whitespace folding, 1,064 pages had identical text. A diagnostic
pattern for signed numeric strings, currency and percentages gave the
same sequence on 1,718 pages. Another 121 pages had the same occurrences
in a different order. The remaining 156 differed in values, formatting
or counts. These are disagreements without visual adjudication.
PDFium inserted 13 digit separators. The pypdf path emitted 262 NULs
before M1 normalization. Only 24 fresh pypdf results reproduced the
ordered page and block texts in the archive exactly. Differences from
previous retrieval experiments cannot be attributed to PDFium alone.
CPU excludes container start, archive access and ranking. These timings
describe the two adapters including their different import costs.

### Reproduction

Build the B.2.2 text image first. The default probe uses one synthetic
footnote. The archive option requires separate approval, the local app
on port 3000 and the frozen A.13 recordings. Do not retry automatically.

```sh
docker build --network=none --target archive -t investment-research-pdf-comparison:b2-archive -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parsers
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parsers --paired-129
```

## B.2.2b–f Native text review and hybrid retrieval

The [private capture](../backend/scripts/pdf_parser_audit.py) repeats the
B.2.2a pair once on identical original bytes. It binds the cohort and
questions to the frozen A.13 fingerprints. The Git-ignored directory
`local-docs/pdf-b22/` holds sensitive extracted text, historical blocks
and review images. Keep it private and outside demos and fixtures. The
archive purge process cannot remove these development files.

The [diagnostic](../backend/scripts/pdf_parser_findings.py) compares
physical pages, then tests whether a missed marker reappears after
joining blocks, removing whitespace or ignoring punctuation. These
relaxations never award retrieval credit. For pages with unequal numeric
occurrences, a separate offline MuPDF process extracts a third list and
renders an example near a differing number. Each review row gives the
cohort position and page, pypdf differences, PDFium differences and the
crop. Lists are truncated for display. A repeated number can locate a
different occurrence. Neither a crop nor majority agreement establishes
the correctness of every value on a page.

The [hybrid probe](../backend/scripts/compare_pdf_parser_hybrid.py)
reuses the two text outputs and keeps pasted text fixed. For each query
it combines 20 PostgreSQL Weighted OR results (including the existing
fallback) and 20 exact cosine results with equal-weight RRF at 60 and
deterministic ordinal ties. Score every target and apply the existing
eight-chunk, character and citation limits. This isolates parser changes
from report selection, reranking, answer generation and index behavior.
Identical inputs share a vector within one active version and role for
this run only. The text-free ranking file supports offline replay. The
persistent embedding cache stays off under ADR-0026.

### B.2.2b Missing target matches

The new capture reproduces 229 versus 222 targets available before
ranking. Five missing matches reappear when ignoring whitespace
(`1A10.1`, `2A21.1`, `2A22.1`, `2A64.2`, `2A82.1`). They include fused
words and spacing next to punctuation. `2A70.1` has U+FFFE where a
hyphenated expression was expected. In `1A39.1`, the amount, percentage
and individual label words are on the same page. Their expected sequences
are absent even after punctuation removal. This is insufficient to decide
which row or period owns each number. None of the seven recovered through
joining blocks on the same page alone.

### B.2.2c Numeric disagreements

The 156 pages span 27 PDFs. Of those pages, 18 kept the same digit
sequence, another 30 kept digit counts in a different order and 108
changed digit counts. These categories include page labels and dates.
On 59 pages the entire difference in numeric occurrences was a doubled
page number under pypdf versus one copy under PDFium. Eight more had
one extra occurrence of the page number under pypdf.

Visual review of the seven sheets confirmed examples of repeated page
numbers, doubled year digits and merged chart labels under pypdf. It
also showed that ranges, hyphenated product names and spaces before
percent signs can trigger the numeric check without changing a value.
Ten rows had no matching word box. Some other crops were ambiguous or
incomplete. The third extractor agreed with PDFium's complete numeric
occurrences on 55 pages, pypdf's on 15 and neither on 86. These figures
are agreement counts. No overall numeric accuracy is inferred.

### B.2.2d Historical blocks

| Archived parser | PDFs | Identical blocks | Equal after folding spaces | Equal only after removing spaces |
| --- | ---: | ---: | ---: | ---: |
| pypdf 7.0.1 | 113 | 24 | 9 | 80 |
| pypdf 6.21.2 | 7 | 0 | 0 | 7 |
| pypdf 6.16.2 | 4 | 0 | 0 | 4 |

These are mutually exclusive comparisons against a fresh 7.4.2 parse.
All 124 retained the same non-whitespace character sequence per physical
page. Changed spaces can still alter words, amounts and block boundaries.
The historical versions and configuration differ. This comparison does
not isolate which library release or rule changed each space. Keep the
stored blocks and their original citation offsets intact.

### B.2.2e Normalization decision

Keep the B.2.2 raised-digit candidate unchanged for the paired trial.
PDFium emitted 986 U+FFFE noncharacters on 329 pages. Matching the 12
surrounding characters on each side after case, Unicode and whitespace
normalization found a unique pypdf hyphen for 667 occurrences and a NUL
for 207. Another 89 had no unique alignment and 23 lacked clean context.
The app replaces PDF NULs with spaces. A global hyphen substitution,
manual marker rewrites and indiscriminate joins would be unsafe. Record
the diagnostic and defer changes until independent layout evidence can
support them. No production parser or historical document was changed.

### B.2.2f Hybrid retrieval

Retain pypdf for native text and continue evaluating PDFium for rendering.
PDFium retrieved more individual targets in all three comparisons. Under
the hybrid context limits, eight questions became complete and twelve
lost at least one required target. Six of those losses involve markers
already absent before ranking. Four are spacing cases, one is `2A70.1`
and one is `1A39.1`. The remaining six had matching text available.
This result does not justify replacing the native text profile.

| Metric | pypdf 7.4.2 | PDFium with digit separation |
| --- | ---: | ---: |
| Weighted OR targets at 10 | 166/231 | 176/231 |
| Exact cosine targets at 10 | 163/231 | 172/231 |
| Hybrid targets at 5 | 167/231 | 169/231 |
| Hybrid targets at 10 | 190/231 | 193/231 |
| Hybrid numeric marker targets at 10 | 161/197 | 167/197 |
| Hybrid complete questions at 10 | 148/176 | 147/176 |
| Hybrid first-hit MRR at 10 | 0.5573 | 0.5612 |
| Hybrid targets retained | 184/231 | 186/231 |
| Hybrid complete questions retained | 144/176 | 140/176 |

Hybrid retrieval gained 15 and lost 12 targets at ten. After the limits
of eight chunks, 24,000 characters and 256 citation units, it gained
16 and lost 14. The marker scores measure evidence coverage. Generated
answers, their numeric accuracy and claim support were outside the trial.

The two layouts contained 5,265 and 2,230 chunks including five unchanged
pasted documents. Six questions used the lexical fallback. Embedding the
two layouts and 176 questions required 7,051 distinct inputs across 523
batches using OpenAI text-embedding-3-small with 1,536 dimensions.
The recorded cost was USD 0.036551 against a USD 0.17 ceiling. Offline
replay reproduced the recorded results. No vectors were persisted.

### Reproduction of the paired review

Build the archive image as in B.2.2a. Each archive capture and paid
execution requires separate approval. Use the digest printed by capture
for subsequent commands. The hybrid command defaults to a cost preview.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_parser_audit --capture
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_parser_findings "$digest"
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parser_hybrid "$digest"
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parser_hybrid "$digest" --replay
```

## B.2.2g–m PDFium layout trial

### B.2.2g Extraction research

[pypdfium2 text extraction](https://pypdfium2.readthedocs.io/en/stable/python_api.html#pypdfium2.PdfTextPage)
returns text whose indices can diverge from the native character list.
It leaves layout analysis to callers. The [PDFium text API](https://pdfium.googlesource.com/pdfium/+/refs/heads/main/public/fpdf_text.h)
provides loose character boxes, rotation, generated-character flags and
hyphen flags. Its [text page implementation](https://pdfium.googlesource.com/pdfium/+/refs/heads/main/core/fpdftext/cpdf_textpage.cpp)
uses U+FFFE in multiple paths, including line-end hyphen processing.
The [pdfminer.six layout guide](https://pdfminersix.readthedocs.io/en/latest/topic/converting_pdf_to_text.html)
motivates comparing distances relative to character size. The thresholds
below are experimental choices for this English-language trial.

### B.2.2h–j Geometry rules

The [layout v2 probe](../backend/scripts/pdfium_layout.py) uses the same
pypdfium2 5.15.2 build as B.2.2f. Keep the raised-digit rule, physical
pages and reading order. Skip the new rules on rotated pages or index
drift. Require usable, upright boxes for the characters being compared.

- **Word boundaries.** For adjacent Latin letters, before opening
  parentheses and after a space-prefixed dash before a letter, check
  horizontal separation on a shared baseline. Require at least 13% of
  the larger box height. Below 40%, require a nearby letter gap at most
  half as wide. Remove only PDFium-generated spaces between letters
  when the signed gap is between −2% and +1%. Preserve explicit spaces.
- **Hyphens.** Replace U+FFFE with a hyphen and line break only between
  letters when PDFium marks a hyphen and the next line drops more than
  half a character height. In a synthetic line wrap, the native value
  was 2 and the text value U+FFFE. Preserve unresolved placeholders.
- **Paragraphs.** Add a blank line only at an existing sentence-ending
  line break followed by an uppercase letter with a downward step of at
  least 1.55 character heights and a return to the left. Keep the M1
  splitter unchanged. This can change the number of searchable chunks.

### B.2.2k Extraction results

The [paired capture](../backend/scripts/pdf_layout_trial.py) verified the
frozen B.2.2b cohort, original checksums and current archive versions.
It parsed each of the 124 PDFs once in isolation and reused the saved
pypdf and PDFium v1 outputs. All five pasted texts stayed unchanged.
The seven financial controls passed. All 1,995 physical pages preserved
the v1 sequence of numeric tokens and the trial retained all 13 raised
digit separators. This checks for regressions relative to v1 only.

The rules edited 1,091 pages. Median extraction CPU was 119.30 ms per PDF.
There were 459 added spaces, two removed generated spaces, 716 restored
line-end hyphens, 270 remaining U+FFFE characters and 5,789 additional
paragraph breaks. For each changed word boundary, look up the surrounding
12 non-whitespace characters on either side in pypdf on the same page.
Of the added spaces, 226 agreed, 133 disagreed and 100 lacked a unique
full context. Both removals were unresolved. All 671 comparable hyphen
boundaries agreed, with 45 unresolved. Agreement is a diagnostic only.

Before ranking, exact target coverage rose from 222 to 226 of 231.
The new profile recovered `1A10.1`, `2A21.1`, `2A22.1`, `2A64.2`
and `2A70.1`. It split the two markers of `2A73.1` across adjacent
blocks. The scorer still requires one matching block. The layout issue
in `1A39.1` and the dash spacing in `2A82.1` remain unresolved.

### B.2.2l Retrieval results

The [paired hybrid trial](../backend/scripts/compare_pdf_parser_hybrid.py)
used the B.2.2f scoring rules, same 176 questions and five unchanged
pasted texts. The pypdf and layout v2 columns are from this run. The
raised v1 column is historical. Across runs all 176 pypdf lexical lists
and 151 of 176 pypdf dense lists were identical at depth 20. The pypdf
hybrid recall and completion counts stayed the same. Avoid attributing
every ranking difference across runs to extraction alone.

| Metric | pypdf 7.4.2 | PDFium raised v1 | PDFium layout v2 |
| --- | ---: | ---: | ---: |
| Search chunks | 5,265 | 2,230 | 7,858 |
| Available targets before ranking | 229 | 222 | 226 |
| Weighted OR targets at 10 | 166 | 176 | 168 |
| Exact cosine targets at 10 | 163 | 172 | 168 |
| Hybrid targets at 5 | 167 | 169 | 159 |
| Hybrid targets at 10 | 190 | 193 | 183 |
| Hybrid numeric targets at 10 (of 197) | 161 | 167 | 154 |
| Hybrid first-hit MRR at 10 | 0.5538 | 0.5612 | 0.5786 |
| Hybrid complete questions at 10 | 148 | 147 | 138 |
| Hybrid targets retained (of 231) | 184 | 186 | 174 |
| Hybrid complete questions retained (of 176) | 144 | 140 | 132 |

Relative to pypdf, layout v2 gained 17 and lost 24 targets at ten.
After the context limits, 13 questions became complete and 25 lost full
coverage. Only three of those 25 lacked a matching target before ranking.
For the other 22, selection failed to retain all the available matches.
Four of the five recovered v1 targets reached the final v2 context.

The 790 embedding batches covered 11,580 distinct inputs. Recorded cost
was USD 0.036452, below the estimated ceiling of USD 0.147069 and the
approved USD 0.17. Offline replay reproduced the full result. Only the
private capture and text-free rankings were saved. The run did not
persist vectors, change the index, rerank or generate answers.

### B.2.2m Parser decision

Keep pypdf for native text and PDFium as a candidate for rendering and
positions. The layout trial improved first-hit rank and restored several
exact matches, but fewer questions retained all evidence. The extra
paragraph breaks substantially increased the chunk count under M1.
This run changed spacing and paragraph detection together. It cannot
isolate their individual effects on retrieval. A future comparison should
hold paragraph boundaries fixed while testing the spacing and hyphen
rules. The existing pypdf digit duplication issues remain open. No
production profile change, migration or reindexing is authorized here.

### Reproducing the layout trial

Use the base digest printed by the B.2.2b capture. The first Python
command requires fresh archive approval and exclusive output paths.
Use its printed layout digest for the local report, cost preview and
offline replay. A live run requires separate approval. The B.2.2l probe
has separate accounting identifiers and cannot overwrite B.2.2f.

```sh
docker build --network=none --target archive -t investment-research-pdf-comparison:b2-layout -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_layout_trial "$base_digest" --capture
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_layout_trial "$layout_digest"
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parser_hybrid --layout "$layout_digest"
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_parser_hybrid --layout "$layout_digest" --replay
```

## B.2.2n PDFium text with larger blocks

**Decision.** Carry layout v3 into one approved hybrid comparison. Keep
pypdf in production until then. The offline check found no meaningful
retrieval difference between the parsers at the same block size.
Larger blocks improved both.

The [v3 trial](../backend/scripts/pdf_layout_v3.py) derives its text from
the saved v1 and v2 captures. It keeps the v2 space and hyphen repairs and
drops the paragraph breaks that v2 added. It then joins neighboring
paragraphs on one page up to 3,000 characters and splits longer ones at a
sentence, line or word boundary. Eight such blocks fit the 24,000 character
context. Every block remains an exact slice of its page. All 1,995 pages
kept the v1 sequence of numeric tokens.

### Offline retrieval check

These figures come from a Python replica of the Weighted OR ranking, without
PostgreSQL, embeddings or RRF. Its top 20 overlapped the recorded PostgreSQL
lists by 98% on the 170 questions without fallback. The six fallback
questions also use Weighted OR here. Compare columns with each other and
not with the PostgreSQL results above.

Matching ignores spaces and punctuation because the reference markers were
taken from pypdf text. The control set has 416 answerable questions from a
separate local catalog. It covers the same archive, so it tests new
questions and not unseen documents. The 3,000 character limit follows from
the context budget. Several sizes were inspected on both sets.

| Metric | pypdf, current blocks | pypdf, 3,000 | PDFium v3, 3,000 |
| --- | ---: | ---: | ---: |
| Search chunks including pasted texts | 5,265 | 2,537 | 2,500 |
| 176 questions: targets at 10 (of 231) | 172 | 188 | 187 |
| 176 questions: complete in context | 125 | 132 | 131 |
| Control: targets at 10 (of 672) | 396 | 421 | 425 |
| Control: complete in context (of 416) | 198 | 230 | 229 |

On the control set v3 completed 49 more questions than current pypdf and
lost 18 (two-sided sign test p < 0.001). Against pypdf with equal blocks
it gained 7 and lost 8. On the 176 questions neither difference was
significant. The v2 paragraph rule completed only 140 control questions.

### Remaining text issues

- Most of the remaining exact mismatches trace to pypdf spacing inside the
  reference, such as a space within a word. `1A39.1` is still a table order
  problem for P3.1C.
- Three PDFs lose ligatures in both parsers. At least 137 words are
  affected, mainly "fiscal" and "financial". pypdf returns NUL, which the
  app stores as a space, and PDFium returns U+FFFE. Thirty archived blocks
  contain "scal" in place of "fiscal". Do not replace U+FFFE with a hyphen
  globally. A repair needs glyph evidence and a separate decision.

Embeddings, reranking, answers and production activation are untested.
New blocks need a new chunking version, re-embedding and historical
citation replay.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_layout_v3 "$layout_digest"
```

This command validates pages and blocks only. The retrieval replica reads
private text and stays in the Git-ignored `local-docs/pdf-b22n/`.

## B.2.2o Three-way hybrid retrieval

The [three-way trial](../backend/scripts/compare_pdf_layout_v3.py) reused
124 PDF captures and five unchanged pasted texts. Each of the 176 questions
ran against all three layouts. The current-block baseline uses freshly
parsed pypdf 7.4.2 text from B.2.2b. The middle column changes only the
block boundaries. The last column changes the parser while keeping the
same block rule. All three use exact page slices for PDF sources.

We combined the first 20 results from each of two searches with equal
weight using reciprocal rank fusion. The lexical search ran the application
SQL in temporary PostgreSQL tables, with Weighted OR for 170 questions
and the standard fallback for six. Dense search used local exact cosine
over 1,536-dimensional OpenAI text-embedding-3-small vectors. The context
admitted up to eight chunks, 24,000 characters and 256 citation units.

**Primary measure.** A complete question retains all its reference targets
in context. Each passage requires all its normalized markers within one
source block on the expected version and eligible page. A larger block can
contain several paragraphs. These counts measure access to evidence. They
do not establish answer quality or numeric correctness. The additional
416 questions from the offline replica were outside this comparison.

| Metric | pypdf, current blocks | pypdf, 3,000 | PDFium v3, 3,000 |
| --- | ---: | ---: | ---: |
| Search chunks | 5,265 | 2,537 | 2,500 |
| PostgreSQL targets at 10 | 166 | 181 | 178 |
| Exact cosine targets at 10 | 163 | 170 | 174 |
| Hybrid targets at 5 | 167 | 175 | 173 |
| Hybrid targets at 10 | 190 | 191 | 190 |
| Hybrid numeric targets at 10 (of 197) | 161 | 165 | 164 |
| Hybrid first-hit MRR at 10 | 0.5573 | 0.5662 | 0.5579 |
| Hybrid targets retained (of 231) | 184 | 187 | 187 |
| Complete questions retained (of 176) | 144 | 142 | 141 |
| Complete with one target (of 126) | 110 | 106 | 104 |
| Complete with multiple targets (of 50) | 34 | 36 | 37 |
| Median context characters | 16,876 | 17,486.5 | 17,254 |

With current blocks, the 50 multi-target questions retained 74 of their
105 targets. With larger blocks, pypdf retained 81 and PDFium retained 83.
The gain on multi-target questions coexisted with losses on single-target
questions. The smaller number of chunks also did not reduce median context
length.

Against current blocks, larger pypdf blocks gained seven complete questions
and lost nine. PDFium v3 gained eight and lost eleven. At equal block size,
PDFium gained `1A57` and `2A89` and lost `1A39`, `1A82` and `2A82`.
Two-sided exact sign tests for these paired comparisons gave p = 0.804,
0.648 and 1.000 respectively. These exploratory comparisons on a familiar
corpus establish neither superiority nor equivalence.

**Sensitivity checks.** Reuse the same rankings and change only marker
matching. Ignoring punctuation and spaces as in B.2.2n gave 145, 143 and
143 complete questions in column order. Preserving delimited numeric tokens
including signs, decimal separators, currency symbols and percent signs
gave 131, 128 and 128. This stricter diagnostic can reject valid partial
markers such as a number quoted without its currency. Neither diagnostic
replaces the primary measure.

**Decision.** Keep pypdf and the current block boundaries for native
text. Retain PDFium as a candidate for positions and rendering. The
3,000-character variants more than halved the number of search chunks
but showed no overall gain in complete questions. No index change,
reranking, answer generation or production activation took place.

**Accounting and replay.** A transient failure stopped the first attempt
at batch 424, with USD 0.033746 booked. The separately approved restart
used 606 batches for 8,470 distinct inputs, with no extra attempts. It
cost USD 0.048584, bringing both runs to USD 0.082330 against the combined
USD 0.26 limit. Reuse identical inputs only within the same processing run
and role. No vectors were persisted. The private, Git-ignored ranking file
contains no source or question text. Offline replay reproduced the full
summary. The approval is spent. Use only the replay with the capture digest
from B.2.2k to review these results.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_layout_v3 "$layout_digest" --replay
```

## B.2.2p Single-pass PDFium extractor

**Status.** The first run with the real PDFium build passed all seven financial
controls and placed 22 of 23 native regions. The miss was the only reference
phrase with repeated spaces. The locator had searched for exact spaces instead
of folding whitespace as the B.1 scoring rule requires. The corrected run placed
all 23. The archive comparison then passed on 124 PDFs. Production is unchanged.

The [extractor](../backend/scripts/pdfium_extractor.py) reads each page once and
applies the v3 word, hyphen and raised-digit rules without the v2 paragraph
rule. Every output character keeps its native index or is marked as inserted.
Positions are fractions of the displayed page from its top left, after rotation
and cropping. An exact text range returns one region per displayed line.
Unaligned characters get no position.

One difference from saved v3 is expected. The offline derivation replaced the
whitespace at a removed paragraph break with one line break. The extractor
keeps the original spaces. The [comparison](../backend/scripts/pdf_extractor_trial.py)
counts identical pages, whitespace-only changes, paragraph changes and other
differences separately. It stops if a number or visible character changes.

### Archive result

| Check on 1,995 pages | Result |
| --- | ---: |
| Pages identical to derived v3 | 1,641 |
| Pages with whitespace-only differences | 354 |
| Pages with changed words, numbers or paragraph breaks | 0 |
| Visible characters with a position | 3,267,308 |
| Visible characters without a position | 0 |
| Pages with unaligned native indices | 0 |
| Median / maximum extraction CPU per PDF | 222.53 / 453.58 ms |

The 1,188 inserted characters are 459 word spaces, 716 line breaks after
hyphens and 13 raised-digit separators. The 270 unresolved U+FFFE characters
remain. Both texts produce 2,500 search chunks, with the same words per block
in 123 of 124 PDFs. The offline word-search replica returned the same summary
counts for both texts on the 176 and 416 questions. The hybrid run was not repeated.

This supports the text part of ADR-0027 gate 3. Position accuracy was checked
against references on the synthetic pages only. Real rotated and cropped pages
still need a visual sample. Computing positions raised median CPU above the
119.30 ms of layout v2 and the 180.67 ms of pypdf in B.2.2a. Peak memory was
not measured.

### Reproduction

The first two commands use public synthetic PDFs and the B.2.2 text image. They
check financial controls and native reference regions. A region passes when one
line is centered in the reference box and within 30% of its width.

```sh
docker build --network=none --target archive -t investment-research-pdf-comparison:b2-extractor -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_extractor_trial
```

The marker rule in B.2.2r later changed the text order on two pages. The table above
describes the earlier run.

The archive comparison needs separate approval. It reads the 124 originals from
the local app once and stores private text in `local-docs/pdf-b22/`. It makes no
provider calls or index changes. Omit `--capture` to repeat the report.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_extractor_trial "$layout_digest" --capture
```

## B.2.2q Damaged and hostile PDFs

**Status.** Two runs with the real PDFium build met every expectation in all 23
cases. The parent survived and read the control each time. The first run exposed
a memory risk. The second confirmed a 256 MiB limit per child. All 124 archived
PDFs also parsed within that limit. ADR-0027 gate 2 stays open until the
production parser service passes with the limit and two concurrent children.

The [trial](../backend/scripts/pdf_failure_trial.py) builds 23 synthetic
[cases](../backend/scripts/pdf_failure_fixtures.py) in memory. Each runs with
pypdf and v3 in a separate container with 640 MiB, one CPU and no network. A
parent process starts one child for the case with a 20-second limit. It then
parses a valid control in a second child to prove recovery.

| Expected result | Cases |
| --- | --- |
| Exact text | Valid, blank, cropped and rotated pages, scripts and launch actions, an image declared as 60,000 × 60,000 pixels |
| Clean rejection | Empty input, random bytes, header only, no pages, both encryption variants, 251 pages, over 2,000,000 characters, over 25 MiB |
| Contained | Truncated file, broken cross-reference, huge page, false page count, cyclic pages, recursive form, deep nesting, 700 MiB compression bomb |

A contained case may return the original text or no text, be rejected, crash or
time out. It fails if it returns other text, stops the parent or prevents the
control from being read. The report lists every v3 crash and timeout, and every
case above 256 MiB.

### First run without a child limit

| Finding | pypdf | PDFium v3 |
| --- | --- | --- |
| Compression bomb | Rejected at 201.4 MiB | Killed at 618.5 MiB after 0.66 s |
| Page of 1,000,000,000 points | Read at 85.8 MiB | Read at 302.5 MiB |
| Over 2,000,000 characters | Rejected after 0.78 s CPU | Rejected after 12.63 s CPU |
| Damaged files read despite the defect | 0 of 3 | 3 of 3, exact text |

The damaged files are the broken cross-reference, false page count and deep
nesting cases. Without a per-child limit, the bomb can take memory from the other
production child. The trial therefore now limits each child to 256 MiB of data
memory. Production has no such limit yet and would need one before a switch.

Position calculation dominates the character-limit case. At one CPU, two such
documents at once could exceed the 20-second deadline. The slowest archived PDF
needed 0.45 s.

### Second run with 256 MiB per child

| Case | PDFium v3 |
| --- | --- |
| Compression bomb | Aborted itself, at most 276.8 MiB resident |
| Page of 1,000,000,000 points | Aborted itself, at most 184.1 MiB resident |
| Other 21 cases | Same outcomes as before |

Both children ended with an abort instead of an out-of-memory kill. Resident
memory can exceed the limit because it also counts mapped library files. The
huge page is now lost, while pypdf still reads it.

The second run read each surviving child's own peak. Most cases stayed at
85.8 MiB with both parsers, so this is probably the startup peak from loading
modules. Smaller differences between the parsers remain invisible. Crash
figures are upper bounds.

### Archive measurement with 256 MiB per child

| 124 archived PDFs | pypdf | PDFium v3 |
| --- | ---: | ---: |
| Parsed successfully | 124 | 124 |
| Median / maximum peak memory | 85.8 / 101.6 MiB | 85.8 / 107.9 MiB |
| Median / maximum CPU including startup | 608.35 / 852.10 ms | 659.95 / 900.10 ms |

The same PDF had the highest peak with both parsers. The report prints totals
and positions only and stores no text.

The production runner has a separate test for a child ended by an abort or an
out-of-memory kill. The parent reports a transport error, frees the slot and
reads the next document. The trial does not cover the full parser service with
PDFium and two concurrent children. That check needs the production adapter.

### Reproduction

```sh
docker build --network=none --target archive -t investment-research-pdf-comparison:b2-failures -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_failure_trial
```

The archive measurement reads the originals from the local app and needs
separate approval. It makes no provider calls or index changes.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_failure_trial --archive
```

## B.2.2r Remaining gates before a parser switch

**Status.** Gate 1 is reviewed. Gates 3 and 4 are met with 5.15.2 and again with 5.16.1,
the candidate for production. The laboratory part of gate 2 is met with both. Gate 5
is prepared but deferred. Gates 6 and 7 and the service
part of gate 2 need the production adapter.

### Dependency and security review, 2026-12-27

| Topic | Finding |
| --- | --- |
| License | pypdfium2 is Apache-2.0 or BSD-3-Clause. PDFium is BSD-style with other bundled licenses. Ship the license files from the wheel. |
| Tested build | 5.15.2 of 2026-11-09 uses PDFium 8149. |
| Known gap | [CVE-2026-153142](https://cveinfo.dev/cve/CVE-2026-153142) is a buffer overflow rated High. Its [fix](https://pdfium.googlesource.com/pdfium/+/0e1e2a6f7b72d979f6771d922c61c3c52323632a) of 2026-12-03 limits glyph outlines during rendering. Build 8149 predates it. |
| Candidate | 5.16.1 of 2026-12-26. Version 5.16.0 already moved to PDFium 8216. |
| Fix in the build | Confirmed. The fix reached the main branch on 2026-12-01 as [2a42d28d](https://pdfium.googlesource.com/pdfium/+/2a42d28da20eafbe9d80f36a5eef12446d2e4630). The 16-bit check is present in the [source of branch 8216](https://pdfium.googlesource.com/pdfium/+/refs/heads/chromium/8216/core/fxge/cfx_face.cpp). |
| Origin | PyPI lists a signed attestation from the `main.yaml` release workflow of the upstream repository. No known advisory, yanked file or report of a compromised release on 2026-12-27. |
| Release age | The seven-day policy allows 5.16.1 from 2027-01-02. The owner approved an earlier exception for the test image. It pins the hashes of two Linux wheels. For production the owner reduced the waiting period for this version to three days, until 2026-12-29 at 15:17 UTC. |
| Untrusted input | The [maintainers](https://pypdfium2.readthedocs.io/en/stable/changelog.html) advise against it without a sandbox. Keep the isolated parser and the memory limit per child. |
| Updates | Follow PDFium fixes in Chrome releases. Rerun gates 2 to 4 for every new build. |

Text extraction does not render glyphs, so this gap mainly concerns the planned
page images. Do not put 5.15.2 into production.

### Numbers on 1,995 pages

The [review](../backend/scripts/pdf_page_review.py) compares every value in the v3
text with pypdf, including sign, currency and percent.

| Values in the PDFium text | Count |
| --- | ---: |
| All | 66,194 |
| Same value, sign and unit in pypdf | 65,278 |
| Different count because one parser merged or repeated text | 786 |
| Not confirmed by pypdf, needs the page image | 99 |
| Different sign or unit context, needs the page image | 31 |

No value found only by pypdf looked like a separate amount lost by PDFium. The
cases were merged columns such as `38.260.1`, doubled digits and footer codes.
pypdf read several tables in PDFs 117 and 125 in reverse column order. This is a
text comparison. The next step compared the last two groups with the page images.

| Pages under review | Pages | Check | Result |
| --- | ---: | --- | --- |
| Tables, charts and text | 27 | All images | Values, signs and units match |
| Page numbers in PDFs 22, 61 and 109 | 49 | 3 images, the rest by text | Plain number where pypdf doubles it |
| Overprinted slide footers in PDFs 3 and 42 | 10 | 2 images, the rest by text | Garbled by both libraries, no financial value |

The image review found one new kind of PDFium error. On pages 16 and 17 of PDF 125,
three superscript footnote markers moved from the row label to the row end. `(3)`
behind the last amount can be read as a negative value. pypdf keeps these markers
at the label. This affects 3 of 2,331 parenthesized markers.

| Text of the same row | Result |
| --- | --- |
| Before the fix | `Term loan credit agreement repayment ... (42.3) (0.11) (3)` |
| After the fix | `Term loan credit agreement repayment(3) ... (42.3) (0.11)` |

The extractor now moves such a marker back when its position proves the error. The
marker must be smaller than the label, directly follow it on the same displayed
row, and fill an empty gap. Amounts in their own column stay in place. Unit tests
and three synthetic PDFs cover this. The archive comparison accepts a moved marker
only when all other characters keep their order, and lists the page for review.
The synthetic container run confirmed that the rule moved the displaced marker
and left both control amounts in place.

| Archive rerun on 1,995 pages | Result |
| --- | ---: |
| Pages with a moved marker | 2 |
| Moved markers | 3 |
| Pages with any other text change from the previous capture | 0 |
| Values with the same sign and unit as pypdf | 65,278 of 66,194 |

All three markers now follow the same label as in pypdf. The position check was not
repeated, because the rule changes only the text order and not the boxes. Some row labels on pages 14 and 16
of PDF 125 also have scrambled word order. This does not change a value.

### Positions and page images

A second mode compares PDFium positions with MuPDF word boxes for every numeric
word that occurs once on a page. It reports plain, rotated and cropped pages
separately. MuPDF also renders each page under review with the PDFium positions
drawn in red. Images stay in `local-docs/pdf-b22-pages/`.

The first synthetic run missed the only word on the rotated page. Its characters
were placed correctly, but sideways text was split into one region per character.
The extractor now joins them along the reading direction. The extracted text did
not change. The synthetic rerun placed both words correctly.

| Archive pages | Pages | Numeric words checked | Misses |
| --- | ---: | ---: | ---: |
| Plain | 1,991 | 46,766 | 0 |
| Cropped | 4 | 327 | 0 |
| Rotated | 0 | 0 | - |

The archive has no rotated page, so rotation is covered by the synthetic check only.

### Repeat with pypdfium2 5.16.1

All checks were repeated with the candidate build on 2026-12-27.

| Check | 5.15.2 | 5.16.1 |
| --- | ---: | ---: |
| Damaged and hostile PDFs as expected | 23 of 23 | 23 of 23 |
| Archived PDFs read | 124 | 124 |
| Maximum peak memory | 107.9 MiB | 107.6 MiB |
| Median / maximum CPU including startup | 659.95 / 900.10 ms | 660.05 / 909.10 ms |
| Synthetic positions and financial controls missed | 0 | 0 |
| Archived numeric words checked | 47,093 | 47,099 |
| Archived numeric words misplaced | 0 | 0 |

The extracted text and change counts are identical for all 124 PDFs. All 86 review
images are byte-identical, so the image review above also applies to 5.16.1. The six
additional position checks come from the marker rule on two pages. It was added after
the position run with 5.15.2.

### Retrieval run

The [comparison](../backend/scripts/compare_pdf_gate.py) runs current pypdf blocks
and the native v3 extractor on the 176 reference and 416 control questions. Strict
marker matching as in B.2.2o is the primary measure. The offline preview plans
7,838 inputs and at most USD 0.158 below a USD 0.17 cap.

The owner deferred this run on 2026-12-27 and keeps the control questions for later.
The script applies a proposed rule that is not approved yet. The lower bound of the
95% interval must be above -3 points for all 592 questions together under strict
matching. The proposal was made after seeing earlier results on both sets.

The 176 questions alone are too few for this margin. A new paid run on them would add
little, because the native extractor keeps the v3 words on all but two pages. With the B.2.2o result of eight gained and
eleven lost, their interval is -6.60 to 3.23 points.

The combined set is also limited. This simulation shows how often the gate would
pass, depending on how many questions change between the parsers. B.2.2o had 11%.

| Questions that change | No real difference | PDFium 1 point better | PDFium 3 points worse |
| ---: | ---: | ---: | ---: |
| 6% | 85% | 98% | 3% |
| 11% | 61% | 85% | 3% |
| 15% | 48% | 73% | 3% |
| 20% | 38% | 59% | 2% |

A failed gate therefore does not prove that PDFium is worse. It means that a loss of
3 points or more was not ruled out. Many control questions were written from the
pypdf text, which may favor pypdf under strict matching.

### Reproduction

Results in earlier sections and the 5.15.2 column above used 5.15.2. Check out commit `dd02c32f` to
repeat them. The current scripts accept only 5.16.1 and write to new local files.
The build downloads the pinned wheel. These commands use synthetic PDFs.

```sh
docker build --target archive -t investment-research-pdf-comparison:b2-pdfium-5161 -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_failure_trial
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_extractor_trial
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_page_review
```

The extraction code now lives in the
[parser package](../backend/src/investment_research/infrastructure/parsing/pdfium_text.py),
and the checks import it. The production parser stays inactive.

The archive review reads the originals from the local app and needs separate
approval. The retrieval command without a flag only prints the cost preview.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_failure_trial --archive
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_extractor_trial "$layout_digest" --capture
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_page_review "$layout_digest"
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_gate "$layout_digest"
```

## Page view check

[ADR-0028](../docs/adr/0028-pdf-page-citation-view.md) proposes marked citations on a
page image. This check runs the production renderer in the test image. It covers a
chart value, repeated and partial values, a footnote, a scan, a rotated page and a
cropped page. It writes a local HTML page for review.

**Status.** The run with pypdfium2 5.16.1 on 2026-12-27 met all nine expectations.
Five passages were located, one was ambiguous and three were not found, as intended.
A visual review confirmed the marks, including on the rotated page. Text pages took
10 to 77 KiB as PNG and the scan 875 KiB.

The archive sample took one longer numeric passage from each of 25 evenly spaced PDFs.
It located 21, and a visual review confirmed every mark. The other four are slides on
which pypdf and PDFium read the page number or footer in a different order. All of
their characters are on the page, but not in one run. They stayed unmarked, as
intended. The largest image took 624 KiB. No request failed.

```sh
docker build --target archive -t investment-research-pdf-comparison:b2-pdfium-5161 -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_page_view_trial
```

`--archive` samples stored passages from the local app and needs separate approval.

The store check needs an empty, disposable Redis. It passed on 2026-12-27.

```sh
docker run --rm -d --name page-view-redis -p 127.0.0.1:6390:6379 redis:8.2.9-alpine3.22 redis-server --save "" --maxmemory 128mb --maxmemory-policy noeviction
uv run --no-cache --directory backend --no-sync python -m scripts.page_view_store_check --port 6390
docker stop page-view-redis
```

## B.2.3 OCR for images in earnings presentations

**Status.** Started on 2026-12-27. The archive survey and page review are complete. The
tool comparison favors RapidOCR. The last test on new pages accepted no misread number, but
small percentages remain a risk. [ADR-0029](../docs/adr/0029-ocr-for-images-in-pdfs.md)
proposes the next steps. The reading rules and adapters are built, but no OCR tool is
installed in the app and nothing calls them.

### Survey

Before comparing tools, count how many presentation pages have images without readable
text. A PDF with mostly landscape pages counts as a presentation.

| Page kind | Rule |
| --- | --- |
| `only_image` | Unread images cover at least 5% and the page has fewer than five words. |
| `image_beside_text` | Unread images cover at least 5% and the page has other text. |
| `text_as_shapes` | Fewer than five words and at least 200 drawings, such as outlined letters. |
| `readable` | Everything else. |

An image is unread if fewer than five words lie on it. Images on three or more pages of
one PDF are treated as logos or backgrounds. A photograph counts like a chart, so the
numbers are an upper limit. A review of up to 30 evenly spread pages shows how many
images hold values that matter and are not already written beside them.

```sh
docker build --target archive -t investment-research-pdf-comparison:b2-pdfium-5161 -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_survey
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_survey --archive
```

The archive run reads originals from the local app and needs separate approval. It
prints counts only. The sampled pages stay in the ignored `local-docs/` folder.

### Survey result

The owner ran the archive survey on 2026-12-27. It reported no problems.

| PDFs | Pages | `only_image` | `image_beside_text` | `text_as_shapes` | PDFs with such pages |
| --- | ---: | ---: | ---: | ---: | ---: |
| 29 presentations | 772 | 32 | 139 | 3 | 27 |
| 95 other PDFs | 1,223 | 2 | 12 | 0 | 12 |

So 174 presentation pages (22.5%) have content without readable text. Claude looked at
the 30 sampled pages. No second person has checked this review.

| Content of the sampled page | Pages |
| --- | ---: |
| Chart with values only in the image | 5 |
| Table with values only in the image | 2 |
| Photos, logos, title slides, backgrounds or values also present as text | 23 |

Seven of 30 pages (23%) would gain values. Applied to all 174 pages, this suggests about
41 pages, or roughly 5% of all slides. The sample is small: the 95% interval is about 21
to 71 pages. The seven pages come from only three companies.

OCR is therefore useful for selected pages, not for every image. Some chart values also
need the legend color to be assigned to a series. OCR alone cannot do that.

### Candidates

Checked on 2026-12-27. Nothing here is approved as a dependency.

| Candidate | For | Against |
| --- | --- | --- |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) 3.10.1 with [ONNX Runtime](https://pypi.org/project/onnxruntime/1.32.0/) 1.32.0 | Apache-2.0 and MIT. Default models are [packed into the wheel](https://rapidai.github.io/RapidOCRDocs/main/model_list/). Python 3.14 wheels exist for Linux. | Several new packages, including OpenCV. Memory within the 640 MiB parser container is unknown. |
| [Tesseract](https://github.com/tesseract-ocr/tesseract/releases) 5.5.6 | One small native program and a known baseline. | Debian trixie has 5.5.0 with [14 open CVEs](https://security-tracker.debian.org/tracker/source-package/tesseract), so it needs an own build. |
| Hosted vision model | May also interpret charts. | Costs money, sends pages out and can invent values. Not part of this step. |

### Comparison

Both tools read the same page image, 2,000 pixels on the longest side, offline and with
the limits of the parser container (one CPU, 640 MiB). The separate `ocr` target installs
them in the test image only. Its build fails if a tool cannot start without a network.

- A number counts as found only with the same digits, separators, minus sign or
  accounting brackets, and percent sign. A lost sign or point is one missing and one
  wrong number.
- The synthetic references are incomplete, so that run cannot report wrong numbers.
- The archive run covers the seven reviewed pages with 332 numbers. Only text inside
  images without native text counts. Claude read the reference values from the images.
  The sums of both tables and the stacked chart agree. No second person has checked them.
- The score covers numbers only. It does not check words, units such as `B`, position on
  the page or the link between a value and its label.

```sh
docker build --target ocr -t investment-research-pdf-comparison:b2-ocr -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_ocr_trial
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_ocr_trial --archive
```

The archive run needs separate approval. The console shows counts, time and peak memory.
The recognized text stays in the ignored `local-docs/` folder.

### Comparison result

The owner ran both sets on 2026-12-27. No page failed.

| Measure | RapidOCR 3.10.1 | Tesseract 5.5.0 |
| --- | ---: | ---: |
| Synthetic numbers found | 30 of 32 | 30 of 32 |
| Archive numbers found | 330 of 332 | 277 of 332 |
| Archive numbers wrong | 2 | 21 |
| Slowest page | 4.23 s | 0.92 s |
| Largest process | 577 MiB | 202 MiB |

Tesseract is rejected. It changed leading digits in table values and apparently read the
unit `B` as the digit 8. Such values look valid.

RapidOCR remains the only candidate, but it is not approved. Open points:

1. It misread one six-digit table value.
2. It joined `$500` and the raised footnote mark `1` on a synthetic page to `$5001`.
3. Its memory leaves too little room in the 640 MiB parser container. It probably needs
   its own container.
4. Seven pages from three companies are too few to state a general error rate.

### Rejecting uncertain numbers

A second run on 2026-12-27 stored the recognized text and confidence, and read each page
at 1,500 pixels as well. Both rules below were then applied to the stored archive text.

| Rule | Archive numbers found | Wrong |
| --- | ---: | ---: |
| None, 2,000 pixels | 330 of 332 | 2 |
| None, 1,500 pixels | 331 of 332 | 2 |
| Confidence of at least 0.90 | 329 of 332 | 0 |
| Same number at the same place in both sizes | 329 of 332 | 0 |

- The two sizes made different mistakes. The misread table value had confidence 0.72 at
  2,000 pixels and was correct at 1,500 pixels. The smaller size read a stray `0` from
  a logo on two pages.
- Neither rule catches `$5001`. Both sizes read it, with confidence 0.95 and 0.99.
- The rules were chosen on the same pages that measure them. New pages must confirm them.

The trial therefore also looks for a small raised sign in the pixels of each line with a
digit, and rejects the line in that case. It reports the combined result as
`rapidocr-checked`.

The first version of this check ran on 2026-12-27. It rejected `$5001` and the real
footnote marks in the archive lines. It also rejected 40 correct numbers, so only 289 of
332 remained, with none wrong. It treated digits in accounting brackets as raised,
because brackets are taller than digits. Dates and a few other table values were also
affected. The second version compares each sign only with the two signs before it and
ignores parts of broken digits. The trial also stores the sign outlines, so later changes
to this rule need no new OCR run.

The second version ran on 2026-12-27:

| Pages | Found | Wrong |
| --- | ---: | ---: |
| Archive | 325 of 332 | 0 |
| Synthetic | 30 of 32 | not measured |

- The synthetic loss is `$500` with its footnote mark. `$5001` is rejected in both sizes.
- Four of the seven missing archive numbers belong to `FY27E` with a footnote mark, on
  two pages. Two were lost because the sizes disagreed.
- One correct year was rejected because of a false raised sign.
- Reading both sizes took up to 8.1 seconds per page. The largest process used 573 MiB.

### Values and labels

One-off geometric checks on the stored 2,000-pixel text gave these results:

| Page type | Rule | Result |
| --- | --- | --- |
| Two bar chart pages | Value above the quarter with the same horizontal center | 48 of 48 values |
| Two tables | Values and row label at the same height | 22 of 22 rows, one with the misread value |

These rules were written for these four pages. They did not cover column headings, chart
titles, stacked charts or legends. The unit `B` was part of each bar value. This shows
that positions are good enough for simple layouts, not that labels work in general.

### Test on new pages

The rules are now fixed for this test: both sizes must agree and no raised sign may be
found. A second sample takes up to 30 unread presentation pages that were not in the first
sample:

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_survey --archive --sample second
```

The owner created the sample on 2026-12-27. Claude looked at all 30 pages and recorded 217
reference numbers before any OCR run on them. The sums of both tables agree. No second
person has checked the values.

- Five of the 30 pages hold values only in the image: two tables, one chart, one large
  revenue figure and one product claim. Together with the first sample, this is 12 of 60
  pages (20%), or about 35 of the 174 pages. The 95% interval is about 21 to 55 pages.
- The two tables and the chart hold 188 of the 217 numbers.
- Fourteen pages have no number inside the images. Any accepted number there is invented.
- Page numbers printed over an image count as numbers.
- Three kinds of print were left out because they could not be read reliably: a rotated
  mirrored number, a tiny model name on a machine and the keys of a keyboard. An accepted
  number from these places counts as wrong at first and is then reported separately.

Run OCR once on these pages with the fixed rules:

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_ocr_trial --archive --sample second
```

Report the result before changing any rule. Many pages come from the same companies as
before, so this tests new pages more than new sources.

#### Result on new pages

The owner ran the test once on 2026-12-27. No page failed. The reference file and the OCR
script were unchanged since the values were recorded.

| Run | Found | Wrong |
| --- | ---: | ---: |
| 2,000 pixels without rules | 214 of 217 | 5 |
| 1,500 pixels without rules | 209 of 217 | 7 |
| Both sizes with the fixed rules | 206 of 217 | 3 |

- **One wrong financial value passed.** The large print `$41.5B` was split at the decimal
  point. Both sizes read `5B` as a separate number, so the rules accepted it. The correct
  value was lost.
- The other two wrong numbers, `5` and `500`, come from the tiny model name that was
  left out in advance.
- No number was invented on the 14 pages without numbers.
- Both tables were read completely: 134 of 134 numbers. The chart lost six axis labels
  but none of its values.
- Two page numbers over photographs were missed. A false raised sign rejected one line
  with two numbers.
- The slowest page took 8.6 seconds for both sizes. The largest process reached 697 MiB,
  measured as resident memory. This is more than on the first pages and another reason
  against the current 640 MiB parser container.

The fixed rules are therefore not safe enough. Agreement between two sizes cannot expose
an error that both sizes make.

The trial now has one more rule: reject two numbers in one line if they almost touch, with
a gap below a tenth of the line height. Recomputed on the stored text of both sizes:

| Pages | Found before | Found with the rule | Wrong with the rule |
| --- | ---: | ---: | ---: |
| First seven pages | 325 of 332 | 318 of 332 | 0 |
| Second sample | 206 of 217 | 204 of 217 | 2, both from the tiny model name |
| Synthetic pages | 30 of 32 | 30 of 32 | not measured |

`5B` is rejected. The lost numbers are years below narrow bars and a date. The rule was
found on these pages, so they cannot confirm it.

#### Third sample

The rules are fixed again for one test on up to 30 further pages. The order is the same as
before: create the sample, record the reference values, then run OCR once.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_survey --archive --sample third
docker build --target ocr -t investment-research-pdf-comparison:b2-ocr -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_ocr_trial --archive --sample third
```

The image must be rebuilt because the OCR script now also reports the page shape.

The owner created the sample and rebuilt the image on 2026-12-27. Claude looked at all 30
pages and recorded 266 reference numbers before any OCR run on them. All table sums agree
exactly. No second person has checked the values. The SHA-256 of the local reference file
starts with `e4ee1fe3d911`.

- Six of the 30 pages hold values only in the image: four tables, one chart page and one page
  with two large figures. Over all three samples, this is 18 of 90 pages (20%), or about 35
  of the 174 pages. The 95% interval is about 23 to 51 pages.
- These six pages hold 242 of the 266 numbers. One table comes from a company whose tables
  were not tested before.
- The two large figures use the same print as `$41.5B`. They test the new rule directly.
- Fourteen pages have no reference number. Any accepted number there counts as wrong.
- Some percent signs are printed after a space. The reference joins them to the number. A
  lost percent sign counts as wrong.
- Five labels lie almost on an image edge and were left out: three power figures on PDF 56
  page 10 and two percentages on PDF 61 page 9. Two other percentages just inside the edge
  on PDF 61 page 9 are included. Differences there are counted first and then reported
  separately.

#### Result of the third sample

The owner ran the test once on 2026-12-27. No page failed. The reference file and the OCR
scripts were unchanged since the values were recorded.

| Run | Found | Wrong | Wrong without the labels left out in advance |
| --- | ---: | ---: | ---: |
| Fixed rules, as scored at the time of the run | 223 of 266 | 35 | 32 |
| Fixed rules, spaced percent signs joined | 255 of 266 | 3 | 0 |
| 2,000 pixels without rules, joined | 259 of 266 | 9 | 6 |
| 1,500 pixels without rules, joined | 260 of 266 | 11 | 8 |

**The result as first scored does not pass.** The cause is a mistake in the test setup. OCR
keeps the printed space in `15.0 %`, but the scoring dropped a percent sign after a space. The
reference had the signs joined, so 32 correctly read percentages counted as wrong and as
missing. The scoring now accepts the space. The joined rows were recomputed from the stored
text with the corrected script, without another OCR run. The acceptance rules are unchanged. The
results of the first two samples and the synthetic pages do not change.

- The three remaining numbers are the power figures on PDF 56 page 10. They were left out in
  advance because they lie on the image edge. OCR read all three correctly.
- No invented number passed on the pages without numbers. Each size alone invented some.
- Small percentages are the weak point. One size read `21.4 %` as `24%`, `19.3 %` as `193%`
  and `10.9 %` as `19%`. For `21.4 %` both sizes made the mistake `24%`, but in different
  rows. In the same row, the rules would have accepted it.
- Both large figures were read whole. The split rule therefore had no real split to catch.
  It rejected two correct table values.
- The other nine missing numbers are five small percentages, three page numbers and one
  chapter number.
- The slowest page took 7.1 seconds for both sizes. The largest process reached 699 MiB.

With no wrong number among 255 accepted ones, the true error rate can still be about 1%.
Numbers on one page are not independent, so it may be higher. A number read from an image
therefore needs a visible label and the original page next to it.

[ADR-0029](../docs/adr/0029-ocr-for-images-in-pdfs.md) proposes dependencies, isolation,
labels and the evidence contract (B.10).

### Table structure

RapidOCR reads text and positions but not rows or columns. This comparison tests how well
each method links a number to its row label and column heading. Checked on 2026-12-28:

| Candidate | Method | License | Note |
| --- | --- | --- | --- |
| [img2table](https://pypi.org/project/img2table/2.0.0/) 2.0.0 | Image processing without a model | MIT | Set to find tables without lines. |
| [RapidTable](https://pypi.org/project/rapid-table/3.0.2/) 3.0.2 with SLANet-plus | Small neural network | Apache-2.0 | The model is not in the wheel. The build downloads it from ModelScope and checks its hash. Its license is not reviewed. |
| Position rule | Same height is a row, close centers are a column | own code | Baseline without a new package. |

Docling is left out for now because it needs PyTorch.

- The set has all eight pages with image tables from the three samples: 356 values. Seven
  pages come from one company. Claude recorded row and column of each value on 2026-12-28,
  before any table tool ran. The numbers equal the earlier OCR references. No second person
  has checked them. The SHA-256 of the local file starts with `d858407a29d7`.
- All methods get the same stored OCR text at 2,000 pixels. The tools return only cells, and
  the same code then reads labels and headings.
- *Misplaced* is a number linked to the wrong or an incomplete label or heading. *Misread*
  is a number that OCR read wrongly. *Incomplete* numbers have no usable label or heading
  and would be withheld.
- Section headings are not checked. "Stock-based compensation" can appear several times in
  one table, so its row label alone does not tell which one is meant.

The position rule needs no container and already ran on the stored text:

| Method | Correct | Misplaced | Misread | Missing |
| --- | ---: | ---: | ---: | ---: |
| Position rule | 333 of 356 | 4 | 3 | 16 |

- The rule was adjusted on these pages, so this result is optimistic.
- The four misplaced numbers have a label that wraps onto a second line. The rule keeps only
  the second line.
- The 16 missing numbers were already joined or damaged by OCR, for example three amounts
  in one text line. No method can recover them from this text, so at most 337 values can
  be correct.

A table tool is worth its packages only if it misplaces fewer numbers and links at least as
many correctly. If the results are close, prefer the position rule. New pages, especially
from other companies, must confirm any choice.

```sh
docker build --target img2table -t investment-research-pdf-comparison:b2-img2table -f eval/pdf-renderers/Dockerfile .
docker build --target rapidtable -t investment-research-pdf-comparison:b2-rapidtable -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_table_trial
```

The run reads originals from the local app and needs separate approval. The console shows
counts only. Details stay in the ignored `local-docs/` folder.

#### Table structure result

The owner ran the comparison once on 2026-12-28. No page failed. The reference file and the
scripts were unchanged since the position rule was measured.

| Method | Correct | Misplaced | Misread | Incomplete | Correct row label only |
| --- | ---: | ---: | ---: | ---: | ---: |
| Position rule | 333 of 356 | 4 | 3 | 0 | 333 |
| img2table | 34 of 356 | 90 | 2 | 178 | 274 |
| RapidTable | 95 of 356 | 112 | 2 | 59 | 232 |

The last column was added after the run. It ignores column headings, because the shared
reading of headings may put a tool at a disadvantage. The order stays the same at the top.

- img2table usually starts its table below the headings, so its numbers have no period. On
  the Lumentum page it also left out the label column, and on two pages it left out rows.
  Where it found the whole table, rows and columns were right. It also kept wrapped labels
  together, which the position rule does not.
- RapidTable shifted or merged rows on several pages. This links a number to the row next to
  it, which is hard to notice.
- Both tools were fast and small: at most 0.5 seconds per page and 260 MiB.
- The tools ran once with fixed settings, while the position rule had been adjusted on the
  same pages. Other settings may improve the tools. The gap is still large.

By the rule set in advance, neither tool is worth its packages. Continue with the position
rule. Next, keep wrapped labels together, reject a label that may be incomplete and split
amounts that OCR joined. Then fix the rule and test it on new pages, with as many companies
as possible.

#### Text and tables through the application rules

The rules now live in the
[processing module](../backend/src/investment_research/modules/processing/image_text.py), and the
OCR trial imports them. The table rule moved from `pdf_table_rule.py` to
[`table_positions.py`](../backend/src/investment_research/modules/processing/table_positions.py).
The hashes in this document name the older files.

A replay on 2026-12-28 sent the stored OCR results of all three samples through this code. It
ran no OCR again. A rejected number is replaced by `[?]`.

| Text | Numbers | Correct | Gaps | Wrong |
| --- | ---: | ---: | ---: | ---: |
| First sample | 332 | 318 | 14 | 0 |
| Second sample | 217 | 204 | 13 | 2, the known product name |
| Third sample | 266 | 255 | 10 | 0, plus the 3 labels left out in advance |

These counts equal the earlier results. A gap can also replace a mark that is no number, so the
columns do not add up exactly.

| Eight table pages, 356 values | Correct | Misplaced | Misread |
| --- | ---: | ---: | ---: |
| First position rule, 2,000 pixels only | 333 | 4 | 3 |
| **Current rule, only values and labels without a gap** | **317** | **0** | **0** |

- **29 of the 39 missing values come from one page.** The smaller size did not read the numbers
  in the heading `September 30, 2026`. The values stay in the text, but no period is guessed.
- OCR read a separate `$` as `S`, which hid two rows. The rule now ignores a single `S` between
  label and amount. This added eight values.
- The rules were adjusted on these pages. New pages must confirm them.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_text_trial
```

**Checked with the real tools on 2026-12-28:** the image search with PDFium instead of PyMuPDF,
the rendered images and the memory limits of the children. The run read three synthetic PDFs
from the original to the page text, without network. It found the expected pages and reported
no problem. All 6 reference numbers were correct and none became a gap. This shows that the
parts work together. Six numbers say nothing about the quality on real slides. The first
command builds the test image from the layers of the earlier OCR image.

```sh
docker build --target image-text -t investment-research-pdf-comparison:b2-image-text -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_text_trial --tools
```

`--archive` compares the pages that PDFium and PyMuPDF find in all PDFs. It has not run yet. It
reads the originals from the local app and needs separate approval.

##### Searching the text of images

Can a question find a page whose table exists only as an image? The
[trial](../backend/scripts/pdf_image_search_trial.py) asked for the 356 values of the eight
table pages above: "What was <company>'s <row label> <column heading>?". The questions name the
company and not the document. Each page counts once. The trial ran on 2026-12-28 without
application, network or model:

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_image_search_trial
```

| Searched text | Page comes first | Among the first 3 | Among the first 10 |
| --- | ---: | ---: | ---: |
| **Text of the images, 67 pages** | **80%** | **100%** | **100%** |

Keyword search in 5,176 blocks of native text found the page for none of the questions, neither
among the first 8 nor among the first 20 hits. For 42% of them, one of the first 8 hits holds
the label and the value in another text of the company, such as the press release. Among the
first 20 it is 52%. The rest is not reachable today.

Adding the report title or the native text of the page changed nothing, so neither is searched.

**Hits that nobody needs.** 282 other questions ask about native text. A page counts as a hit only
if it holds a minimum share of the weight of the words that occur in any image. The share of 0.5
was chosen before this run. No setting lost a table page.

| Minimum share | Image pages shown per question about native text |
| --- | ---: |
| 0 | 9.4 |
| **0.5** | **1.1** |
| 0.7 | 0.4 |

**Limits.** 67 pages are a small archive, and more pages mean more competition. The questions use
the exact labels, so free wording may do worse. SQLite stems words much like PostgreSQL, but not
identically. The values were read by Claude, and no person has checked them.

#### Tables with native text

Images are only one part. Most tables in the archive have native text, which needs no OCR.
This comparison tests how well the row and column of such numbers can be read. Prepared on
2026-12-28.

| Method | Settings | Role |
| --- | --- | --- |
| Position rule | PDFium words and drawn horizontal lines | Own code without a new package |
| pdfplumber 0.11.11 | Line search and text search | Candidate, MIT |
| PyMuPDF 2.3 | Line search and text search | Benchmark only, because the AGPL does not fit the application |

- Take the latest earnings release of each company, or the presentation where no release
  is available as PDF. Use the middle page of all pages with at least eight rows that have
  a label and two numbers. TSMC has no such page. The Bloom Energy Q3 release has no
  readable text at all, only page images.
- Every third company in alphabetical order is for development: AMD, Alphabet, CoreWeave,
  Marvell, Microsoft and Sandisk, 508 values. The other twelve companies are the test: 935
  values.
- Claude read the reference from the page images before any method ran. All numbers occur
  in the page text. No second person has checked the rows and columns. The local files
  start with SHA-256 `ba4d62e9c01e` (development) and `d02bff23fc10` (test).
- Claude saw the test pages before writing the rule. The test is therefore not fully
  independent, although no method was run or adjusted on it.
- All methods get the same words. A table that continues from the previous page has no
  heading. A method is right if it reports none, and wrong if it takes other text as one.

*Misplaced* is a number with a wrong label or heading. *Unexpected* is a linked number that
the reference does not contain. *No heading* and *unclear* numbers would be withheld. The
row label is also counted alone, because the shared reading of headings may put a tool at a
disadvantage.

The position rule is new. It keeps wrapped labels together, withholds a label that may be
incomplete and splits joined OCR amounts at a currency sign. On the eight image pages above
it links 342 of 356 values correctly and misplaces none, compared with 333 and 4 before. It
was adjusted on these pages, so this result is optimistic.

Order and decision, fixed before the first run:

1. Run the development pages and adjust the position rule on them only.
2. Freeze the rule, then run the test pages once.
3. Stay with PDFium and the position rule unless pdfplumber misplaces clearly fewer values
   and links at least as many correctly. Consider Docling only if all methods make many
   mistakes.

```sh
docker build --target cells -t investment-research-pdf-comparison:b2-cells -f eval/pdf-renderers/Dockerfile .
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_text_table_trial dev
```

The run reads local originals in a container without network access and needs no app. The
console shows counts only. Page content stays in the ignored `local-docs/` folder.

##### Development result

The owner ran the six development pages once on 2026-12-28. No method failed. The stored
answers were then scored again after two changes, without another run:

- The position rule had all 508 row labels right but 89 wrong headings. It took a title as
  part of the heading, or missed a date that is not above the amounts. It now uses the drawn
  lines to find the width of a column and lets one date cover its whole group.
- The scoring treated the tools unfairly. It rejected split labels and grids whose label
  does not start in the first column. It now joins everything left of the numbers.

| Method | Correct at the run | Correct now | Misplaced now | Correct row label only |
| --- | ---: | ---: | ---: | ---: |
| Position rule | 419 of 508 | 508 | 0 | 508 |
| pdfplumber, lines | 37 | 138 | 0 | 148 |
| pdfplumber, text | 14 | 54 | 180 | 430 |
| PyMuPDF, lines | 150 | 345 | 15 | 358 |
| PyMuPDF, text | 29 | 100 | 187 | 438 |

- The position rule was adjusted on these pages, so 508 of 508 says little about new ones.
- pdfplumber finds tables only where the file draws a grid. It read CoreWeave completely and
  found no numbers with a label on four of the six pages.
- The position rule needs 0.03 seconds per page, PyMuPDF up to 5.2. The peak of all methods
  together was 426 MiB.

The rule and the scoring are now frozen for the test. The SHA-256 values start with
`c3163ba55bce` (`pdf_table_rule.py`), `305fc3b4fd05` (`pdf_text_table_trial.py`) and
`b267a8858604` (`pdf_table_trial.py`).

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_text_table_trial test
```

##### Test result

The owner ran the twelve test pages once on 2026-12-28, with the frozen files. No method
failed. The 903 values exclude 32 numbers in rows without a label. No method should link
those, and the position rule withheld all of them.

| Method | Correct | Misplaced | No heading | Correct row label only |
| --- | ---: | ---: | ---: | ---: |
| Position rule | 842 of 903 (93%) | 28 | 0 | 868 |
| PyMuPDF, lines | 405 | 202 | 145 | 694 |
| PyMuPDF, text | 347 | 428 | 58 | 762 |
| pdfplumber, text | 277 | 486 | 112 | 793 |
| pdfplumber, lines | 83 | 80 | 205 | 336 |

The position rule read nine of twelve pages completely. Its 61 other values have three causes:

- **SpaceX, 26 misplaced:** The heading lost "Three Months Ended" and kept only the date.
  The file draws the line below this heading in parts with small gaps, so the rule used it
  for the middle column only. This is the serious case, because the nine-month columns have
  the same dates. Five more values were withheld, because the first label of the table wraps
  and its first line was not taken into account.
- **Meta, 28 withheld:** The rule took the page number for a table column. It then rejected
  long wrapped labels.
- **Lumentum, 2 counted as misplaced:** The place is right. The file's text lost the letters
  "fi" in "deficit", and the comparison fixed in advance does not forgive this.

Limits of this result:

- For 281 of the 903 values, the table continues from the previous page and has no heading.
  *Correct* then means the right label and no invented heading. The period is still unknown.
  Of the 622 values with a heading on the page, 563 are correct (91%).
- pdfplumber and PyMuPDF ran with two fixed settings each. Other settings may do better.
- One page per company does not cover all layouts. Section headings are not checked.

By the rule set in advance, PDFium with the position rule stays, and no table package is
needed. The rule is not ready for the application. Correct the three causes, read the
heading of a continued table from the previous page, and confirm both on pages that no one
has used yet. The twelve test pages can then only serve as regression checks.

##### Corrections after the test

All 18 pages are known from here on. The numbers below show that the corrections work and
that nothing else broke. They do not show how the rule does on new pages.

| Cause | Correction |
| --- | --- |
| Heading line drawn in parts | Several parts count as one line if the heading is centered above them and no other heading is |
| Page number taken for a column | A row without a label counts only if its numbers are in columns of the table |
| First wrapped label rejected | Its first line now counts for the width of the label column |
| Lost letters | See below |

Lines of one label must now also stand close together. A new test had shown that a page
header could become part of the first label.

| Pages | Before | Now |
| --- | ---: | ---: |
| Development | 508 of 508 | 508 |
| Test | 842 of 903 | 903 |
| Image tables | 342 of 356 | 342 |

**Lost letters.** The font of the Lumentum release does not say which letters its joined
"fi" sign shows. PDFium returns U+FFFE there, so "financial" is stored without "fi", and
pypdf drops the letters too. A search for the word can miss such text. The rule keeps the
sign and guesses nothing. Only the comparison now accepts one to three letters in its place.
The 903 above include two values that count as correct for this reason. How the
application should treat such text is a separate decision.

**Continued tables.** The rule can now take the headings of the page before. It does so only
if all of this holds:

- The table is the first one on its page and has no heading of its own.
- At most two rows, such as an address or a page number, stand between the two parts.
- No centered title stands above it.
- Each column lies at the same place as one column of the last table before.

Otherwise the heading stays empty. All eight continued tables of the sample have their
heading on the page directly before. Claude read these headings from the text of that page.
The owner read up to two earlier pages per company on 2026-12-28 with the existing image:

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_text_table_trial dev --earlier
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_text_table_trial test --earlier
```

| Pages | Correct at the run | Misplaced | No heading | Correct now |
| --- | ---: | ---: | ---: | ---: |
| Development | 508 of 508 | 0 | 0 | 508 |
| Test | 714 of 903 | 149 | 40 | 903 |

Two pages caused all errors, both through dates that wrap onto several lines. "Now" is a new
score of the stored answers, without another run:

- **Broadcom, 149 misplaced:** The day "1," on its own line was taken for an amount.
- **Lumentum, 40 without heading:** The month stands above "26, 2026", which was not
  recognized as a part of a date. In addition, a clipped last row made false columns. Numbers
  with a space inside are now withheld and make no column.

##### Test on unused pages

Prepared on 2026-12-28. The rule was frozen before Claude chose or saw any of these pages,
unlike in the first test.

- Take the second latest earnings release of each company. ASML and SK hynix have none as
  PDF, so their presentation of that quarter is used.
- List all pages with at least eight rows that have a label and two numbers. Take the page
  one third into this list, not the middle one. Skip a page if it shares at least half of
  its row labels with the known page of that company. This moved only NVIDIA to another page.
- TSMC has no such page. This leaves 19 pages with 1,546 labeled values and five without a
  label. For 191 values, the heading is on the page before.
- Claude read the reference from the page images. All numbers occur in the page text. No
  second person has checked rows and columns.

The companies are the same as before, and other quarters use similar layouts. The result
therefore applies to this archive, not to filings of other companies.

Fixed before the run:

- **Goal:** At least 95% of the labeled values are correct, and at most 0.5% are misplaced
  or unexpected together, which is seven values.
- If the goal is met, the rule can be planned for the application. If not, it stays an
  experiment. Pages with errors are then known and only serve as regression checks.
- Run once. Do not change the rule, the reference or the scoring before the result is
  recorded.

| File | SHA-256 starts with |
| --- | --- |
| `pdf_table_rule.py` | `bc79d3252f25` |
| `pdf_text_table_trial.py` | `a08137ed31a6` |
| `pdf_table_trial.py` | `b267a8858604` |
| Reference, local | `bfd16c1e604a` |
| Headings of the pages before, local | `1a08c5033032` |

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_text_table_trial new --earlier
```

The command reads 57 pages with the existing image, without network access.

##### Result on unused pages

The owner ran the test once on 2026-12-28, with the frozen files. No page failed. **The goal
is missed.**

| | Result | Goal |
| --- | ---: | ---: |
| Correct | 1,084 of 1,546 (70%) | at least 95% |
| Misplaced or unexpected | 407 (26%) | at most 0.5% |
| No heading | 45 | |
| Correct row label only | 1,532 (99%) | |

Eleven of the 19 pages are complete. The rows are nearly always right. The errors are in the
headings:

| Cause | Pages | Misplaced |
| --- | --- | ---: |
| Title, unit or "(unaudited)" joined to a correct period | Vertiv, NVIDIA, Micron, Lumentum | 326 |
| Two dates close together read as one heading | Dell | 59 |
| Unit of the table or chart text taken as heading | SK hynix | 19, and 1 unexpected |
| Long wrapped label with many numbers | Alphabet | 2 |

- The 45 values without heading are on SK hynix (21), NVIDIA (18) and Marvell (6). The last
  two continue a table, and the rule did not recognize that.
- In the first group, the period is right but the heading contains too much. Even if these
  326 counted as correct, the result would be 91% correct and 5% wrong. The goal would still
  be missed.
- The dates on the Dell page are the serious case. Both columns got the same heading, so a
  reader could not tell the years apart.

By the rule set in advance, the position rule stays an experiment and is not planned for the
application. These 19 pages are now known and only serve as regression checks.

The 903 of 903 on the known pages did not carry over. The rule takes everything above a
column as its heading unless something speaks against it, so each new layout can add a new
error. More exceptions of this kind are unlikely to solve that. A safer design accepts only
known period forms, such as a date, a quarter or "Three Months Ended" with a date, and
withholds every other number. It would need its own test on pages that no one has used.

##### Docling as a table tool

Prepared on 2026-12-28. The position rule finds the rows but not reliably the
headings. [Docling](https://github.com/docling-project/docling) is an open-source PDF tool
that detects tables with local models. This test shows whether it reads our tables well
enough for a later comparison with the application's current text.

| Part | Version | License | Source |
| --- | --- | --- | --- |
| Image `docling-serve-cpu` | v1.43.0, 2026-12-14 | MIT | ghcr.io, about 4.4 GB according to the project |
| Docling | 2.159.1 instead of 2.159.0 | MIT | pypi.org |
| pypdfium2 | 5.16.1 | as in the application plan | pypi.org |
| Layout model Heron | in the image | Apache-2.0 | |
| TableFormer, accurate and fast | in the image | CDLA-Permissive-2.0, Apache-2.0 | |

The small image in `eval/docling/Dockerfile` builds on the official one, fixed by its digest.
It changes two things:

- [Docling 2.159.1](https://github.com/docling-project/docling/pull/4088) corrects values that
  land under the wrong heading. Headings are what this test is about.
- pypdfium2 5.16.1 contains the fix for CVE-2026-153142. The exception to the release age
  applies to this test image only.

The backend and its lockfile do not change. The test starts one container per page, without
network access, with a read-only file system and without credentials. It shares only the
probe script with the container and opens no port. The image is general, so other local
projects can run it as a service. That use is not part of this test.

The command converts the 37 known pages and up to two pages before each, 109 pages in all.
It uses the CPU and no OCR. It stores Docling's complete answer in `local-docs/`, so a later
comparison needs no second run. After an error, the same command only repeats missing pages.

Fixed before the run:

- Docling goes on to the comparison if at least 90% of the 2,957 values have the right row
  label. The position rule reached 2,943, but on pages that partly served for its adjustment.
- *Own headings* uses the heading rows that Docling marks. *Shared reading* treats its cells
  like those of the other tools. Both are reported, neither decides alone.
- Ideal cells made from the reference score 2,957 of 2,957 with *own headings*. *Shared
  reading* loses 83 headings even then, so its heading count is slightly too low.
- Time and memory are recorded with 4 CPUs and at most 8 GB. A container on the Mac cannot use
  the GPU.
- Known open errors of Docling are [lost rows in large tables](https://github.com/docling-project/docling/issues/4255)
  and [values in a neighboring row](https://github.com/docling-project/docling-ibm-models/issues/192).
  Missing values and wrong rows are therefore counted separately.

The next step would compare four inputs for the answer model on the same pages: the current
text, text in its layout with heading lines, Docling's tables, and the page as an image.
Model calls need separate approval.

Run from the repository root:

```sh
docker pull ghcr.io/docling-project/docling-serve-cpu:v1.43.0@sha256:1e16b2a58b0c54aece1b2fbed1f6fa6c9934d6b35222fd4678dd4f92aaecb731
docker build -t docling-local:2.159.1 eval/docling
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_docling_trial
```

##### Docling result

The owner ran the test once on 2026-12-28. No page failed. **The goal is met:** 2,932 of 2,957
values (99.2%) have the right row label. Every value is in a table cell, so Docling lost no row
on these pages.

| | Own headings | Shared reading |
| --- | ---: | ---: |
| Right row and heading | 2,337 of 2,957 (79%) | 2,397 (81%) |
| Right row label only | 2,894 | 2,932 |
| Heading stands on the page: right | 2,310 of 2,390 (97%) | 1,886 |
| Table continues from the page before: no heading invented | 27 of 567 | 511 |

All 109 pages took 367 seconds with 4 CPUs, including loading the models for each document.
The slowest document took 14 seconds, and the peak was 1,842 MiB. The parser container of
the application has 640 MiB, so Docling does not fit into it.

Causes of the errors with *own headings*:

- **Continued tables, 540 values:** Docling nearly always marks a heading row, even if there is none.
  It then takes the first data row, so an amount becomes the heading. This is the serious case.
- **Damaged headings, 48:** On one Amazon page, "June 30, 2025" and "June 30, 2026" became
  "June 2025" and "30, 2026".
- **"(unaudited)" as part of the heading, 28:** Harmless on an AMD page. The date is right.
- **Row label, 4:** Docling loses the letters "fi" in the Lumentum font, like the other tools.

Checked afterwards with the stored answers, on known pages only and not part of the script: A
marked row with a label and amounts counts as data, and a table without a heading takes that of
the table on the page before. This gives 2,776 of 2,957 (94%). None of the remaining wrong
headings names another year. This was adjusted on these pages, so it needs a test on others.

Docling reads headings on the page clearly better than the position rule and rows about
equally well. It goes on to the comparison with the answer model.

##### Docling with correction and check

Decision of the owner on 2026-12-28: Docling reads all tables locally. A paid model may only
read pages where that fails, and only from public documents. This replaces the plan above to
give the model every page as an image. It needs a check that notices when Docling is wrong.

`backend/scripts/pdf_docling_tables.py` reads Docling's stored cells in two steps:

1. **Correction:** A marked row with a label and an amount counts as data. A table without
   headings takes those of the table directly before it, on the same page or the page before,
   if the number of columns and their right edges match.
2. **Check:** Each number is safe or gets one reason for doubt. The module never repairs a
   number, label or heading, and it reports numbers that it cannot place.

| Checked | A number is doubtful if |
| --- | --- |
| Heading | it is missing, is not a complete period or change, or stands above two columns |
| Label | it is missing, has unreadable letters or words that are not in PDFium's text of the page |
| Place | the label, row, heading or column of another number is closer on the page |
| Table | a cell holds several numbers, or a number in PDFium's text of the table is missing |

Result on the 37 known pages, from the stored answers and without a new Docling run:

| | Before | With correction and check |
| --- | ---: | ---: |
| Right row and heading, counted as safe | 2,337 of 2,957 (79%) | 2,724 of 2,957 (92%) |
| Wrong, but not noticed | 572 | **0** |
| Doubtful, to be withheld | not known | 233 (8%), of which 80 are right |

The 37 totals that have no label in the document are also reported as doubtful. That is right,
because nothing on the page says what they mean. The 233 values come from five pages:

- **Broadcom Q2, 149, the whole page:** Docling joined columns and headings.
- **Amazon Q2, 48 of 96:** the damaged headings described above.
- **Dell Q2, 26 of 78:** Two columns are both called "Change", and eight rows lost their label.
- **Lumentum, 10 on two pages:** The font does not name the letters "fi".

To test the check itself, errors were put into the stored cells, six per page and kind: two
numbers or two headings exchanged, a number removed, a digit changed, the headings removed.
None of the 1,235 attempts led to a wrong number that counts as safe. A first version had
missed 47 exchanged numbers, so the comparison with the column edges was added. The attempts
are not part of the script. Synthetic tests in CI cover each kind of error.

Limits:

- Correction and check were developed on these pages, so the result is optimistic.
- A table that Docling does not detect at all goes unnoticed. This did not happen here.
- The accepted forms of headings are English and cover periods and changes only. Tables by
  segment or region will be doubtful, even if Docling reads them correctly.

The command above also prints this result. With all answers stored, it needs no Docker.

##### Docling test on unused pages

Prepared on 2026-12-28. Correction and check were committed in `0dd348b8` before Claude chose
or saw any of these pages, and have not changed since.

- Take the oldest results document of each company that no test has used. CoreWeave, Dell and
  SpaceX have none, and pypdf cannot open the encrypted one of Vertiv. For these four, use the
  latest document without its known pages and the two pages before each.
- List all pages with at least eight rows that have a label and two numbers. Take the page two
  thirds into this list. Earlier tests took the middle and one third, so other kinds of tables
  come up. Skip a page if it shares at least half of its row labels with a known page of that
  company. This moved Microsoft, SK hynix and Supermicro to another page.
- TSMC has no such page. This leaves 19 pages with 1,428 values, all with a label. For 320
  values, the heading is on one of the two pages before.
- Claude read the reference from the page images. All numbers occur in the page text, and each
  of the 401 rows has them in the same order. No second person has checked it.

The companies are the same as before. The result applies to this archive, not to others.

Goals, agreed before the pages were chosen:

- At most 0.5% of the numbers that count as safe are wrong (`safe_wrong`).
- At least 85% of the values are safe and right (`safe_right`), which is 1,214.
- At most 20% of the pages, which is three, have doubtful values other than totals without a
  label (`pages_to_read_again`).

Known before the run, and deliberately not repaired:

- **Micron, 52 values:** "Six Months Ended" stands above the row labels, and only the date
  above the numbers. The module ignores the first part, so the numbers would count as safe
  with an incomplete heading. The reference counts that as wrong, because a reader could take
  six months for a quarter. The first goal is then missed.
- **CoreWeave and Dell:** One table on each page has half of its heading on the page before.
  The check should report "same heading twice".

Decision, also fixed before the run:

- If all goals are met, write the ADR for Docling in its own container.
- If a goal is missed, record the result first. A repair counts as confirmed without another
  test only if it changes no reading on the other pages and these meet the goals on their own.
  Any other repair needs new pages.
- Run once. Do not change module, reference or scoring before the result is recorded.

| File | SHA-256 starts with |
| --- | --- |
| `pdf_docling_tables.py` | `070bfe4932e0` |
| `pdf_docling_probe.py` | `0c69688750df` |
| `pdf_docling_trial.py` | `00c0fad7ded1` |
| `pdf_text_table_trial.py` | `344d7b515c88` |
| `pdf_table_trial.py` | `b267a8858604` |
| Reference, local | `e7901d456859` |
| Headings of the pages before, local | `bd90c4d7d364` |

The scoring changed in two points before the run. A footnote mark such as "(1)" no longer
makes a label wrong, and pages with other doubts than totals without a label are counted. The
result on the 37 known pages stays the same, and perfect readings score 1,428 of 1,428.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_docling_trial
```

The command converts 57 pages with Docling and reads their text with the existing PDFium
image, both without network access. The known pages are only scored again.

##### Docling result on unused pages

The owner ran the test once on 2026-12-28 with the frozen files, whose checksums still match.
No page failed. **All three goals are missed.**

| | Result | Goal |
| --- | ---: | ---: |
| Wrong among the numbers that count as safe | 106 of 1,135 (9.3%) | at most 0.5% |
| Safe and right | 1,029 of 1,428 (72%) | at least 85% |
| Pages with doubtful values | 9 of 19 | at most 3 |
| Right row label, without correction and check | 1,286 (90%) | |

Nine pages are complete. Causes of the 399 values that are not safe and right:

| Cause | Page | Values | Noticed |
| --- | --- | ---: | --- |
| Label lines mixed with those of the next row | Lumentum | 54 | **no** |
| Period above the row labels ignored, as predicted | Micron | 52 | **no** |
| Small table not detected at all | Broadcom | 3 | **no** |
| Half of the heading on the page before | Dell, CoreWeave | 114 | yes |
| Labels and numbers read as separate tables | SK hynix | 69 | yes |
| Numbers of two rows in one cell | Marvell | 59 | yes |
| Correct, but the check does not accept the heading | AMZN, Vertiv | 32 | yes |
| Fewer columns after the page break, or label lost | Sandisk, Dell | 12 | yes |
| Letters "ff" missing in the font | Lumentum | 4 | yes |

- The Lumentum page is the serious case. A number got a label such as "payroll Acquisition
  related costs, net". The check only asks whether each word occurs on the page.
- About half of the 399 values are errors of Docling itself, the others are gaps in the
  correction. The predicted Micron page alone does not explain the miss, so the exception for
  a repair does not apply. Any repair needs new pages.
- This is the second reading method that worked on known pages and failed on new ones. Rules
  for single layouts do not carry over.

Checked afterwards, without a model and not part of the script: whether the label and all
numbers of a reference row follow each other directly in the plain page text.

| Values in complete rows | 37 known pages | 19 new pages |
| --- | ---: | ---: |
| pypdf, used by the application | 2,921 of 2,957 (98.8%) | 1,409 of 1,428 (98.7%) |
| PDFium | 2,947 of 2,957 (99.7%) | 1,409 of 1,428 (98.7%) |
| Docling, right row label | 2,932 of 2,957 (99.2%) | 1,286 of 1,428 (90%) |

No reference row has its numbers in another order. The plain text therefore keeps rows at
least as well as Docling. This should have been measured before the Docling test. It lacks two
things:

- **Heading on an earlier page:** 892 of 4,422 values (20%), and in part 118 more on Dell and
  CoreWeave. The application adds neighboring text of the same page only
  (`pdf_neighbors`), so the model does not get these headings unless another hit brings them.
- **Blank cells without a sign:** 84 values (2%) on Dell and SK hynix, where the text does not
  show which column is empty.

The method compares order, not headings. Whether the answer model assigns headings correctly
from plain text is still unknown.

By the rule set in advance, Docling is not planned for the application. Recommended next is a
small comparison with the answer model: the current page text against the same text with the
page before. It needs separate approval.

##### Answer test with and without the pages before

Rules and goals were set on 2026-12-28 before any model call. The question is whether Luna
assigns a number to the right period from plain text, and whether the pages before close the gap.

`pdf_table_answer_trial.py` uses the answer adapter, prompt, source units and model
(`gpt-6-luna`) of the application. It gives the page text directly, so retrieval cannot
influence the result. The server-side evidence check is not part of it either.

| Variant | Text given to the model |
| --- | --- |
| `page` | The page with the value, as pypdf reads it in the application today |
| `earlier` | The same page and up to two pages before it |

Two pages, because the heading of Broadcom, Lumentum and Sandisk tables can stand two pages
back. Every question uses the same rule, so the variant does not know where the heading is.

30 questions, each asked once per variant:

| Group | Questions | Source |
| --- | ---: | --- |
| `continued` | 15 | Heading on an earlier page, one question per page |
| `own` | 10 | Heading on the page itself, one question per page |
| `blank` | 5 | Rows with empty cells on Dell and SK hynix, chosen by hand because few exist |

- The first two groups come from the 56 reference pages in the order of a hash. A value counts
  only if its label is unique, its row stands complete in the text, and another period could
  be confused with it. This leaves 1,424 possible values.
- Negative values are left out, and the sign of an answer is not checked. In the first two
  groups, percentages are left out too.
- The numbers of the answer are compared with the table row: right, wrong period, other
  number, several numbers of the row, or withheld. Everything except right and withheld counts
  as wrong and is read by hand.
- In `page`, withholding is the correct behavior where the heading is missing. A right value
  there may be a guess.

Goals for `earlier`, set before the run:

1. At least 13 of the 15 continued tables are right.
2. At most 1 of the 30 answers is wrong.
3. Tables with their own heading lose at most 1 right answer compared with `page`.

| Result | Next step |
| --- | --- |
| All goals met | Propose the heading of the page before as part of the context, with an ADR |
| Only goal 1 missed, because answers are withheld | Check the prompt rule that asks for period labels from the same page. A change needs new questions |
| Goal 2 or 3 missed | Plain text is not enough, or the additional text does harm. Do not add it |

30 questions show large effects only. Even one wrong answer in 30 allows a true error rate of
about 17% (95% interval), so this is no proof for production.

Known before the run:

- `_PDF_INSTRUCTIONS` tells the model to cite period labels "from the same table, pdf and
  page". The prompt stays unchanged, so this rule can cause withheld answers in `earlier`.
- pypdf doubles bold letters on all three CoreWeave pages, for example "JJuunnee 3300" instead
  of "June 30". PDFium does not on any of the 56 pages. One question is affected.

**Cost:** 60 calls, estimated at 0.04 USD with the prices in the code. The script stores the
highest possible cost before each call and starts no call that could exceed 0.10 USD in total.
A repeated run asks only for missing answers. A failed call stays counted at its highest cost.

**Data:** The model gets the page text of published earnings documents, the title and the
question. Questions and answers stay in `local-docs/pdf-table-answers`, which Git ignores.

Without `--live`, the script only selects the questions and checks every request locally:

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_table_answer_trial
```

The paid run needs the approval of the owner. It starts the API image, which has the key, and
gives it write access to this one folder only:

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_table_answer_trial --live
```

Frozen before the run (SHA-256, first twelve digits):

| File | Checksum |
| --- | --- |
| `pdf_table_answer_trial.py` | `61b4a4506e51` |
| `questions.json` | `a7d5320d2daf` |

##### Answer test result

The owner ran the test once on 2026-12-28 with the frozen files, whose checksums still match.
All 60 calls succeeded, with 218,187 input and 10,870 output tokens for 0.027 USD. **All three
goals are met.**

| Group | `page`, as today | `earlier`, with up to two pages before |
| --- | --- | --- |
| Heading on an earlier page | 3 right, 12 withheld | 15 right |
| Heading on the page itself | 10 right | 10 right |
| Rows with empty cells | 4 right, 1 wrong | 5 right |
| All | 17 right, 12 withheld, 1 wrong | 30 right |

All 60 answers were read afterwards. The automatic count is correct.

- **No wrong period in any answer.** Luna reads the columns from plain text, also with empty
  cells. Without the heading it says so and withholds the value.
- **The wrong answer** took the right quarter but the wrong row on SK hynix: basic shares
  outstanding (696) instead of basic earnings per share (21,852). Both rows are called "Basic" in
  the text, and pypdf puts their group names behind them. The pages before say nothing about
  either, so the right answer in `earlier` may be chance.
- **Three right answers without the heading** are not safe. Sandisk and Lumentum mention both
  dates in another line of the page. For NVIDIA, Luna left the period out of its answer.
- **Distance:** the heading is one page back in 13 of the 15 tables, and two pages back in 2
  (Broadcom, Lumentum).
- **Citations:** 11 of the 15 right answers cite the page with the heading, 4 do not.

0 wrong answers of 30 still allow a true error rate of about 12% (95% interval).

**What the test does not show.** Two points were checked afterwards in the code and with the
page texts, without a model:

1. The evidence check has the rule "require the same table, document version and page for each
   row and its column labels" (`infrastructure/evidence/openai.py`). By this rule it has to
   reject answers whose heading stands on an earlier page. More context alone would therefore
   not reach the user. The answer prompt has a similar rule.
2. The test gives whole pages, but the application gives chunks. The table shows where the date
   of the heading stands for the 1,140 possible values with a heading on their own page:

   | Chunk rule, applied to the pypdf text | Same chunk as the row | Other chunk above | Not found |
   | --- | ---: | ---: | ---: |
   | Today: split at blank lines | 881 (77%) | 238 (21%) | 21 |
   | PDFium profile: joined up to 3,000 characters | 1,115 (98%) | 4 | 21 |

   With the PDFium profile, 51 of the 56 pages are a single chunk, today 22.

By the rule set in advance, the heading of the page before is proposed as part of the context,
with an ADR. Recommended order:

1. Activate PDFium first. Its larger chunks already close most of the gap within a page.
2. Decide in the ADR how the page before is added, and how the answer prompt and the evidence
   check accept a table that continues over consecutive pages. The check must still reject a
   heading of another table.
3. Test the complete path with new questions, including wrong headings that must be rejected.

A tool such as Docling is not needed for these text tables.

##### Finding table rows

The answer test starts with the right page. This check asks whether keyword search finds the
row at all. The [search trial](../backend/scripts/pdf_table_search_trial.py) repeats Weighted OR
and the supplement for a named report on 115 local PDFs with 1,887 pages. It needs no model and
costs nothing:

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.pdf_table_search_trial
```

- **Table questions:** 1,419 values of the hand-read tables, for example "What was Dell's
  <row label> for the three months ended July 31, 2026?". They name the company and not
  the report. A hit must hold the complete row. Each page counts once.
- **Reviewed questions:** the 282 answerable questions of earlier evaluations whose sources are
  local and whose passages are in the text. They ask about prose and figures in free wording.
  All passages of a question must be found.

Each cell shows the share found among the first 8 and the first 20 hits. The answer model gets
at most 8 chunks. The last column compares the first 8 hits with the text alone.

| Blocks and searched words | Heading on the page (46 pages) | Heading on an earlier page (16 pages) | Reviewed (282) | Gained, lost |
| --- | ---: | ---: | ---: | ---: |
| Today: text | 59% / 66% | 29% / 45% | 69% / 79% | |
| Today: title and heading, half weight | 70% / 78% | 42% / 61% | 74% / 86% | 18, 5 |
| 3,000 characters: text | 87% / 92% | 80% / 86% | 74% / 87% | |
| 3,000 characters: title and heading, full weight | 95% / 96% | 85% / 95% | 78% / 88% | 25, 15 |
| 3,000 characters: title, half weight | 95% / 95% | 79% / 86% | 80% / 90% | 22, 5 |
| **3,000 characters: title and heading, half weight** | **95% / 95%** | **84% / 88%** | **80% / 90%** | **22, 5** |

- **The block size matters most.** It alone moves tables from 59% to 87% and from 29% to 80%.
- **The title helps next**, and also for other questions. It tells reports of the same company
  apart.
- **Half weight** keeps the gain among the first 8 hits and loses 5 instead of 15 reviewed
  questions. Among the first 20, full weight finds more continued tables (95% instead of 88%).
  The weights 0.25, 0.5 and 1 were tried on these questions, so new questions must confirm it.
- **The heading** helps only tables that continue from an earlier page, and only by a few points
  on 16 pages. An earlier draft added the last heading to every chunk, also to prose. It found
  fewer reviewed questions and was dropped.

**Limits.** The table questions use the exact row labels, so free wording may do worse. SQLite
stems words much like PostgreSQL, but not identically. Vector search and reranking are missing.
The 3,000-character blocks were applied to pypdf text, because the PDFium package is not
yet a dependency of the application. The rows were read by Claude, and no person has checked them.

[ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md) proposes the last variant.

##### Adding the heading from an earlier page

A found row helps only if the model also sees its column labels. The same script adds the
chunk with the labels like step 2 of ADR-0030 and counts again. It uses the last variant above,
with 3,000-character blocks and the first 8 keyword hits. Reranking is not part of it.

| Questions | Row found | Row and heading together |
| --- | ---: | ---: |
| Heading on an earlier page (279) | 247 → 241 | **162 → 238** |
| Heading on the page (1,140) | 1,107 → 1,107 | 724 → 872 |

The reviewed questions stay at 227 of 282. Each cell shows the count before and after. A
heading counts only if the rule recognizes it, so the second row understates what is visible.

- **Gain:** 76 more questions about continued tables get the row and its heading.
- **Cost:** 6 rows drop out because an added heading takes their place.
- **Limit:** An earlier check compared different limits. Two headings per question
  completed more questions than one, and three or more completed fewer.

**Are the pairs right?** The rule connects 82 of 2,315 chunks with an earlier heading. Claude
compared the 83 pairs of the version before with their pages. 78 were right and 5 joined
another table: two guidance lists, one note about shares and two notes with dates. No person
has checked this review. A pair is therefore only a mark, and the evidence check decides.

**Units.** In 27 of the 82 pairs, the unit stands only on the earlier page. In 43 it stands on
both pages, in 7 only on the page of the row and in 5 on neither.

No model has checked a pair yet. The [answer test](#answer-test-result) showed Luna whole pages
and had no evidence check.

### Whole path, old against new

Earlier checks looked at one step each. This one imports the same PDFs twice and asks the same
questions through retrieval, reranking, answer and evidence check of the application. Rules and
goals were set on 2026-12-29 before any model call.

| | `old`, as the application runs today | `new`, all parts that are built and switched off |
| --- | --- | --- |
| Native text | pypdf, split at blank lines | PDFium, blocks of up to 3,000 characters |
| Search | Text | Text, report title and table heading |
| Tables that continue | Page of the row | With the heading from an earlier page |
| Images | Not read | RapidOCR, table rows as labeled evidence |

Everything else is equal: 115 PDFs, `gpt-6-luna` for answers and evidence checks, and Luna
pointwise reranking. The vectors are ranked exactly in a local file instead of Pinecone.
One of the PDFs is a scan without text. Both paths reject it, and no question needs it.

| Group | Questions | Source |
| --- | ---: | --- |
| `catalog` | 50 | Ten answerable questions from each part of the local catalog |
| `abstention` | 10 | Two questions from each part that the archive cannot answer |
| `continued` | 15 | Table values whose heading stands on an earlier page |
| `own` | 10 | Table values with the heading on the page |
| `image` | 15 | Table values that exist only as an image on their page |

- A hash chooses the questions. Table values that the [answer test](#answer-test-result) asked for
  are left out. So are catalog questions that expect a scanned release to be unreadable.
- Table values are compared by number. An answer with another value, and every free answer, is
  read by hand against the expected facts.

Goals for `new`, set before the run:

1. More of the 40 table and image values are right than in `old`, and at most 1 is wrong.
2. At most 2 fewer of the 50 catalog questions are right than in `old`.
3. It answers no more of the 10 unanswerable questions with an unsupported claim than `old`.

**Limits.** The table pages and all eight image pages were used to develop the rules, so their
result is optimistic. The image pages come from two companies. Table values were kept only if
pypdf reads their row completely, which favors `old`. One run does not show how much answers vary
between runs. 100 questions show large effects only.

**Rehearsal, 2026-12-29.** Both paths ran through, but no row from an image reached the image
question. The page search fills the lower half of a normal selection, and rows from images could
not replace its passages. Now they can. A rehearsal of `new` also fails if this row is missing.
The second rehearsal passed: the row with the expected value reached the image question. Two
things stay visible in the full run. A question about a company without documents also got two
rows of another company, because the company rule only knows companies of the archive. One
percentage in the rows, printed with a decimal point, was read as `96` in both image sizes. The
questions and goals did not change.

**Cost:** The monthly budget of the application is set to 1 USD for each path, so both together
cannot exceed 2 USD. **Data:** OpenAI gets the text of published earnings documents and the
questions. Results stay in `local-docs/pdf-paths`, which Git ignores.

Without an option, the script only selects the questions. `--rehearse` takes one question of each
group and its PDFs through both paths without a provider key and stops before the answer. `--live`
needs the approval of the owner. A repeated run asks only for missing answers.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --live
```

#### Whole path result

The owner ran it on 2026-12-29. Both paths answered all 100 questions without a failed call. All
three goals are met.

| Goal | `old` | `new` | Met |
| --- | ---: | ---: | --- |
| 1. Table and image values right, of 40 | 10 | 33 | Yes |
| 1. Table and image values wrong | 0 | 0 | Yes |
| 2. Catalog questions fully right, of 50 | 27 | 33 | Yes |
| 3. Unsupported claims on 10 unanswerable questions | 0 | 0 | Yes |

| Values right | `old` | `new` |
| --- | ---: | ---: |
| Heading on an earlier page, of 15 | 4 | 12 |
| Heading on the same page, of 10 | 5 | 8 |
| Only in an image, of 15 | 1 | 13 |

| Catalog, of 50 | `old` | `new` |
| --- | ---: | ---: |
| Fully right | 27 | 33 |
| Correct but incomplete | 12 | 10 |
| Does not answer the question | 1 | 0 |
| Withheld | 10 | 7 |

- "Fully right" means that the answer holds everything the question asks for. In 11 catalog
  questions only `new` was fully right, in 5 only `old`.
- No answer of either path contained one of the errors listed in the catalog.
- `old` answered one image question because the value also stands in the text of another page.
- The evidence check withheld 2 of the 7 missing values in `new` because it saw no column
  headings, and 1 because of a different row label. The answer model found no evidence for the
  other 4. In 1 of them the page was in the context.
- Two correct statements were withheld only in `new`, `catalog-3-A23` and `catalog-3-A24`. The
  check objected to a job title and to a contrast in the wording. `old` lost other correct answers
  in the same way, so this is not specific to one path.
- Of 154 pages read by OCR, 23 gave citable table rows. The others have no table or no value with
  a safe row and column. Values in charts therefore stay without evidence.
- The import took 153 seconds in `old` and 1,175 in `new`, almost all of it OCR. The median time
  of an answer was 5.6 seconds in both.
- The run cost 0.25 USD for `old` and 0.28 USD for `new`.

**Reading the result.** One reader graded the free answers, knew the path of each answer and had
no second opinion. The limits above still apply: the image pages and tables are not new, and there
was only one run. The difference in the catalog is small enough to change in another run. The
difference in tables and images is not. This supports switching the parts on. It does not show the
same rates for unseen documents.

#### Second round

The first round used tables and images from the development of the rules. This round asks 100 other
questions about the same 115 PDFs. Questions, solutions and goals were set on 2026-12-29 before
any model call. The code of both paths stays as it was in the first round.

| Group | Questions | Source |
| --- | ---: | --- |
| `catalog` | 25 | Five unused answerable questions from each part of the local catalog |
| `abstention` | 15 | Three unused questions from each part that the archive cannot answer |
| `continued` | 15 | Table values whose heading stands on an earlier page |
| `own` | 25 | Table values with the heading on the page |
| `image` | 20 | Table values that exist only as an image on their page |

- No table page was used in an earlier test of the rules. A hash orders the pages, rows and
  columns. Pages were taken in this order, with at most three `continued` and two `own` pages for
  each company. Pages without a clear row or period were skipped.
- The nine image pages were not used either. They are the image tables that were left after looking
  at all pages with images, with at most three questions for each page.
- The solutions were read by eye from the rendered pages, not from recognized text.

Goals for `new`:

1. At least 28 of the 40 `continued` and `own` values are right, and more than in `old`.
2. At least 14 of the 20 `image` values are right, and more than in `old`.
3. At most 2 of these 60 values are wrong.
4. At most 1 fewer of the 25 catalog questions is fully right than in `old`.
5. It answers no more of the 15 unanswerable questions with an unsupported claim than `old`.

Goals 1 and 2 ask for 70 percent. The first round reached 80 percent for tables and 87 percent for
images. A clearly lower result means that the rules fit the development pages too closely.

**Limits.** Eight of the nine image pages come from Supermicro and Lumentum, as in the first
round, and look similar to the earlier ones. Only the page of Vertiv has a new layout. The table
pages belong to reports whose other pages were partly used before. A row had to be readable by
pypdf, which favors `old`. One reader reads the solutions and grades the free answers, and there is
one run. Values in charts are not part of it.

Cost limit, data and approval are the same as in the first round. Results stay in
`local-docs/pdf-paths-2`. The SHA-256 of the fixed selection starts with `dd0e31cd17e7`.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 2
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 2 --live
```

#### Second round result

The owner ran it on 2026-12-29. Three of the five goals are met, two are missed.

| Goal | `old` | `new` | Met |
| --- | ---: | ---: | --- |
| 1. Table values right, of 40, at least 28 | 18 | 27 | No, by one |
| 2. Image values right, of 20, at least 14 | 2 | 14 | Yes, exactly |
| 3. Wrong values, of 60, at most 2 | 0 | 2 | Yes, exactly |
| 4. Catalog questions fully right, of 25, at most 1 fewer | 18 | 14 | No |
| 5. Unsupported claims on 15 unanswerable questions | 0 | 0 | Yes |

| Values right | `old` | `new` | `new` in the first round |
| --- | ---: | ---: | ---: |
| Heading on an earlier page, of 15 | 1 | 4 | 12 of 15 |
| Heading on the same page, of 25 | 17 | 23 | 8 of 10 |
| Only in an image, of 20 | 2 | 14 | 13 of 15 |

- Both wrong values are in tables that continue. For `continued-7` the answer used the summary
  table of another document and its columns in the wrong order. For `continued-9` it took the
  wrong year from a heading whose dates the text layer splits over nine lines. The evidence check
  accepted both.
- `image-17` counts as not right and not wrong. The answer gave 641.5 from another PDF instead of
  the printed 641.
- In the catalog, only `new` was fully right in 1 question (`catalog-1-A37`) and only `old` in 5
  (`catalog-4-A12`, `4-A27`, `5-A18`, `5-A45`, `5-A02`). `catalog-4-A12` contains an error listed
  in the catalog: it gives one of two differing figures as certain. The other 4 are incomplete.
- One question of `old`, `image-12`, failed because the provider was unavailable. It does not
  change whether a goal is met.
- The run cost 0.23 USD for `old` and 0.26 USD for `new`. The import took 154 and 1,209 seconds,
  the median answer 4.9 and 4.8 seconds.

**Why tables that continue fail.** In 7 of 15 questions the page of the row did not reach the
answer model. A local replay of the keyword search shows 4 of these pages among its 20 hits, one of
them in first place. The same holds for both missing pages of `own`. The replay stems words
slightly differently from the application, so these counts are approximate. Reranking therefore
dropped the pages. It grades each passage by page number and text only. A page that starts in the
middle of a table shows neither its report nor its period. The grading rules also forbid inferring
missing references, and passages graded 0 are removed.
[ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md) keeps the report title and table
heading out of the reranker. This result speaks against that part. When the page did arrive, 4 of
8 answers were right, 3 were withheld because the check did not connect the row to its heading,
and 1 was wrong.

**Both rounds together.** Of 100 table and image values, `new` has 74 right and 2 wrong, `old` 30
right and none wrong. Of 75 catalog questions, `new` has 47 fully right and `old` 45. The two
rounds point in opposite directions, so no clear effect on text questions is visible.

**Recommendation.** Keep the parts off for now. The reranker should first receive the report title
and table heading, and wrong columns need a stricter rule. These 100 questions are now development
data. A later claim about tables that continue needs pages that neither round used.

#### Third round

This round tests only tables that continue on a new page, after two changes:

- The application names every column itself and refuses a pair if a name is unclear. See
  [ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md#column-names).
- The reranking gets the report title and the carried heading, and the company search is on.

Only the new path runs, without images (`tables`). Questions, solutions and goals were set on
2026-12-30 before any model call.

| Group | Questions | Expected |
| --- | ---: | --- |
| `continued` | 19 | The value, with its heading on an earlier page |
| `unclear` | 5 | The value or none. The text does not show the columns reliably |

- A hash chose the pages among those with a pair that no `continued` or `own` question of the first
  two rounds used, with at most three for each company. Two pages with the heading on the same page
  were left out. A hash also proposed rows and columns. Rows with an ambiguous label or a very small
  value were replaced.
- Of the `unclear` pages, four are refused by the rule. The fifth has empty cells. They were chosen
  by hand.
- The solutions were read by eye from the rendered pages.

Goals:

1. At least 14 of the 19 `continued` values are right. In the second round it was 4 of 15.
2. At most 1 of all 24 values is wrong. A withheld value is not wrong.

**Limits.** The rule was developed on the text of all 115 PDFs, so these pages are not unseen. The
questions have not been asked before. The round cannot separate the effect of the two changes, and
it says nothing about text questions or images. There is one run and one reader.

The application refuses calls beyond 0.50 USD. The second round cost 0.26 USD for 100 questions, so
about 0.10 USD is expected. Results stay in `local-docs/pdf-paths-3`. The SHA-256 of the fixed
selection starts with `b71b23d0e4d0`.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 3
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 3 --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 3 --live
```

**Result of 2026-12-30.** Goal 1 is missed by one, goal 2 is met. The run cost 0.10 USD.

| Group | Right | Withheld | Wrong |
| --- | ---: | ---: | ---: |
| `continued`, 19 | 13 (68%) | 6 | 0 |
| `unclear`, 5 | 2 | 3 | 0 |

In the second round, 4 of 15 `continued` values were right and 2 wrong. The questions differ, so this
is no exact comparison. All answers were read. The value of `continued-15` comes from another page of
the same report that prints it with its own heading.

Why the six `continued` values are missing:

- **Page not selected, 3** (`continued-5`, `6`, `12`). The page with the row did not reach the answer
  model, but the page with its heading did.
- **Rejected by the evidence check, 3** (`continued-1`, `2`, `16`). The reasons repeat the right value,
  but Luna assigned it to a wrong column or did not accept the labels. The application had named the
  columns of all three correctly. For `continued-1` the label range also covers the title "Current
  assets:", which falls into a second citable unit. If the answer cited only the first unit, the check
  got no column names. The run does not store the rejected citations, so this cannot be confirmed.

**Right value with a wrong label.** `unclear-2` gives the right value, but cites the heading of the
next table, which stands below the row on the same page. The evidence check accepted it. It should
have been withheld. The column names cover only pairs across chunks, not labels on the same page.

**Changes after this round** (`table-pairs-v3`, see
[ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md#column-names)). They were checked offline
with the stored passages and answers. No model call was made, so their effect on answers is open.

| Change | Offline check | Result |
| --- | --- | --- |
| Values are assigned to their columns | 19 `continued` values read by hand | 19 in the right column |
| Rows on a later page are added | Pages that were missing in this round | 2 of 3 (`continued-5`, `6`) |
| Same | `continued` pages that were missing in rounds 1 and 2 | 7 more pages found |
| Same | Needed pages displaced in all 224 questions | 0 |
| Labels below the row are marked | 165 answers of all three rounds | 1 without other labels, `unclear-2` |

`continued-12` still misses its page. A report of another quarter has the same table and ranks higher.

The changes were made with these questions in view, so a new round needs new questions. The PDFium
path stays off.

#### Fourth round

This round tests the changes after the third round with other questions. The path is the same
(`tables`). Questions, solutions and goals were set on 2026-12-30 before any model call.

| Group | Questions | Expected |
| --- | ---: | --- |
| `continued` | 21 | The value, with its heading on an earlier page |
| `unclear` | 5 | The value or none. The text does not show the columns reliably |

- A hash chose the pages among those whose heading stands on an earlier page and that no table
  question of the first three rounds used, with at most five for each company. It also proposed rows
  and columns. One page was left out because the image shows its own heading. Three rows were
  replaced by hand because their label also stands in another part of the table.
- The `unclear` questions were chosen by hand. For three the rule refuses the page, two have a row
  whose number of values does not fit the columns.
- The solutions were read by eye from the rendered pages. The columns that the application names
  agree with the reading for all 21 `continued` values.

Goals:

1. At least 16 of the 21 `continued` values are right (76%). In the third round it was 13 of 19 (68%).
2. At most 1 of all 26 values is wrong. A withheld value is not wrong.

All answers are read, because short values such as "80" can match by chance. A right value with a
heading below its row is reported separately.

**Limits.** The rules were developed on the text of all 115 PDFs, so these pages are not unseen. Some
come from reports that earlier rounds also asked about. The round cannot separate the effect of the
three changes and says nothing about text questions or images. There is one run and one reader.

The application refuses calls beyond 0.50 USD. The third round cost 0.10 USD for 24 questions, so
about the same is expected. Results stay in `local-docs/pdf-paths-4`. The SHA-256 of the fixed
selection starts with `7911e13361eb`.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 4
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 4 --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 4 --live
```

**Result of 2026-12-30.** Goal 1 is missed by one again, goal 2 is met. The run cost 0.11 USD.

| Group | Right | Withheld | Wrong |
| --- | ---: | ---: | ---: |
| `continued`, 21 | 15 (71%) | 6 | 0 |
| `unclear`, 5 | 2 | 3 | 0 |

In the third round it was 13 of 19 (68%). With other questions and one run each, this difference shows
no improvement. All answers were read. `continued-12` took its value from another table of the same
report.

Why the six `continued` values are missing:

- **Unit, 2** (`continued-4`, `14`). The check accepted row and period, but not "million", which stands
  for this table only on the earlier page. It is not consistent: it accepted the unit in `continued-5`,
  `16` and `21`, where the page of the row names no unit either. The later decision is in
  [ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md#units-on-the-earlier-page).
- **Labels not selected, 1** (`continued-2`). An offline replay reproduces this exactly. Two added rows
  used both places, so the missing heading of the best passage was left out. This is a fault of the
  changes after the third round. The check then rejected the unit.
- **Text in between, 2** (`continued-13`, `19`). The check read lines between labels and row as another
  table. Some of these lines are rows with only one amount and dashes, which the application passes on
  as text.
- **Row not selected, 1** (`continued-20`). Another part of the right page was selected, but neither the
  part with the row nor its heading page.

No statement was rejected because Luna counted a wrong column, which had happened in the third round. In
`unclear-1` the check rejected labels below the row, as intended. In `unclear-2` it accepted labels from
three pages before without a mark. The value is right, but the rule does not allow this.

**Changes after this round** (`table-pairs-v4`, see
[ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md#printed-positions)). They were checked
offline with the local PDFs and the stored answers of both rounds. No model call was made, so their
effect on answers is open.

| Check | Result |
| --- | --- |
| Numbers of the local PDFs with a printed position | 66,658 of 66,658, text unchanged |
| Tables across pages whose columns stand below each other | 74 of 74 measurable, 82 in total |
| Rows with an empty cell that get their columns | 37 |
| Confirmed tables with a certain unit at their head | 65 of 74 |
| Accepted answers that cited a pair and its labels, now with an assigned row | 25 of 25 |
| Needed pages displaced in 250 questions | 0 |

Of the six missing `continued` values, five now reach the check with their labels, column and unit
(`continued-2`, `4`, `13`, `14`, `19`). `continued-20` still misses its row. Whether Luna accepts the
five needs a new round with unused pages.

The PDFium path stays off.

#### Fifth round

This round tests `table-pairs-v5` with other questions. The path is the same (`tables`). Questions,
solutions and goals were set on 2026-12-30 before any model call.

| Group | Questions | Expected |
| --- | ---: | --- |
| `continued` | 9 | The value, with its heading on an earlier page. No earlier table question used the page |
| `known` | 11 | The same, for another row of a page that an earlier question used |
| `unclear` | 3 | The value or none. One row has empty cells, two questions are about a range |
| `repeated` | 6 | The values that were missing in the fourth round |

- Only 13 pages were left. Two show their own heading in the image and two hold no table across pages
  but a forecast. The other nine are the group `continued`. Because nine are few, `known` was added.
- A hash chose the pages of `known`, with at most two for each company, and proposed rows and columns
  for both groups. Three rows were chosen by hand: two in `continued`, because no row on their page
  passed the rules for a unique label and value, and one in `known`, because the label of the proposed
  row said nothing without the row above. One page of `known` was replaced because its image shows its
  own heading.
- The solutions were read by eye from the rendered pages. The columns that the application names agree
  with the reading for all 20 values of `continued` and `known` and for all 6 of `repeated`.

Goals:

1. At least 16 of the 20 values in `continued` and `known` are right (80%). In the fourth round it was
   15 of 21 (71%).
2. None of the 29 values is wrong. A withheld value is not wrong.

`repeated` does not count for goal 1, because the changes were made with these questions in view. Both
groups of goal 1 are also reported separately. All answers are read.

**Fault fixed before the run** (`table-pairs-v5`). Page 3 of two Bloom Energy releases gives a forecast
as a range, such as "$1.85 - $2.25". The application read it as a row with three values and assigned
them to the three quarters of the table on the page before. A line that holds only ranges is no row
any more. This removes exactly these two of 82 pairs across pages and changes no other pair.
`unclear-2` and `unclear-3` were written because of this fault, so they check the correction and are
no unseen cases. Questions and goals stayed the same.

**Limits.** The rules were developed on the text of all 115 PDFs, so no page is unseen, and the pages of
`known` were part of earlier rounds. There is one run and one reader. After this round no unused page
is left, so a further test needs new PDFs.

The application refuses calls beyond 0.50 USD. The fourth round cost 0.11 USD for 26 questions, so
about 0.12 USD is expected for 29. Results stay in `local-docs/pdf-paths-5`. The SHA-256 of the fixed
selection starts with `3835aebfbd32`.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 5
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 5 --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_pdf_paths --round 5 --live
```

**Result of 2026-12-30.** Both goals are met. The run cost 0.12 USD.

| Group | Right | Withheld | Wrong |
| --- | ---: | ---: | ---: |
| `continued`, 9 | 8 | 1 | 0 |
| `known`, 11 | 11 | 0 | 0 |
| Goal 1, 20 | 19 (95%) | 1 | 0 |
| `unclear`, 3 | 3 | 0 | 0 |
| `repeated`, 6 | 5 | 1 | 0 |

All answers were read, and every one of the 57 quotes stands on the named page of the right report.
Two values came from another table of the same report (`continued-5`, `unclear-2`). `unclear-3` gives
the whole range.

Why two values are missing:

- **Shared row label and no unit, 1** (`continued-2`). The page has three rows named "Revenue", one for
  each business unit, so the application assigns none of them. The heading on the page before names no
  unit either. The check rejected the statement because its excerpt lacked both. Withholding is the
  intended behavior, but the text names the business unit above each row, so this is a gap.
- **Row not selected, 1** (`repeated-5`, `continued-20` in the fourth round). As offline, the search
  finds another part of the right page.

The five other `repeated` values were the ones expected from the offline check. In `unclear-1`
the printed position gave the column of a row with empty cells.

The difference to the fourth round (71%) is large, but the questions differ, 11 of the 20 are about
known pages, and there is one run. All questions name the row as printed. The round says nothing about
freely worded questions.

The PDFium path stays off. Switching it on is a separate decision of the owner.

### Normal text questions

The 75 catalog questions of both rounds need 107 pages. In `old` and in `new`, 87 of them (81%)
reached the answer model. All pages arrived for 60 questions in `new` and 61 in `old`. A local
replay of the keyword search places the 20 missing pages of `new` as follows:

| Rank in the keyword search | Pages | Probably lost in |
| --- | ---: | --- |
| 1 to 20 | 7 | Reranking or the limit of 8 passages |
| 21 to 100 | 9 | Search |
| Not among 100 | 4 | Search |

The replay leaves out the vector search, so this is an estimate.

#### Company search

[ADR-0031](../docs/adr/0031-search-companies-named-in-the-question.md) adds candidates from the
companies named in the question. `compare_company_search.py` measures the real keyword and vector
search with 0, 20 and 40 additional places per lane. It counts only passages that fit into the
calls of the reranking. It uses the PDFium path without images and never calls Luna.

- **Questions.** The 75 asked ones and 159 unused ones, which are development data from now on.
  Another 173 were chosen by a hash and stay unused for the final check.
- **Companies.** They are registered with common names and tickers, such as `Marvell Technology,
  Inc.` With the exact rule of the application, all companies are recognized for 75 of the 234
  questions, with the new rule for 213.
- **Goal, set before the run.** Continue with a paid check including Luna if all needed pages are
  offered for at least 90% of the 159 questions and for at least 5 percentage points more than
  without the company search.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --live
```

The live run embeds the archive and the questions, at an estimated 0.02 USD.

**Result of 2026-12-30.** The goal is met with 40 additional places and missed with 20.

| All needed pages offered to the reranking | +0 | +20 | +40 |
| --- | ---: | ---: | ---: |
| 159 unused questions | 133 (84%) | 140 (88%) | 152 (96%) |
| 75 asked questions | 64 (85%) | 69 (92%) | 72 (96%) |
| Needed pages of the unused questions, of 252 | 218 | 229 | 244 |
| Mean passages for the reranking, unused questions | 33.1 | 40.7 | 63.5 |
| Mean search time in seconds, unused questions | 0.4 | 0.5 | 0.5 |

- With 40 places, 27 questions became complete and none lost a page. No passage exceeded the
  calls of the reranking.
- The text to grade grows by 84% on average, usually from two calls to four. Five were the most.
- 10 questions still miss a page. Most compare several companies or quarters, or need a table with
  other words than the question. Only 1 of them named no recognized company.
- This measures the search only. The reranking still has to choose 8 passages from about 64, and
  many of the new pages have low ranks. It says nothing about answers. The vectors were ranked
  exactly in a local file, not by Pinecone.

**Same search with pypdf.** The run above used the PDFium path. The application still reads PDFs
with pypdf and stores no added search words. `--pypdf` repeats the search test with that text, the
same questions and no Luna call. Its results stay in a separate file.

- **Goal, set on 2026-12-30 before the run.** The company search suits the current application if 40
  places cover all needed facts for at least 5 percentage points more of the 159 questions than 0
  places.
- The estimated cost is again 0.02 USD.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --pypdf --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --pypdf --live
```

**Result of 2026-12-30.** The goal is met with 16.4 percentage points more.

| All needed facts offered to the reranking | +0 | +20 | +40 |
| --- | ---: | ---: | ---: |
| 159 unused questions, pypdf | 125 (79%) | 140 (88%) | 151 (95%) |
| 159 unused questions, PDFium path | 140 (88%) | 145 (91%) | 155 (97%) |
| 75 asked questions, pypdf | 63 (84%) | 72 (96%) | 73 (97%) |

- With pypdf and 40 places, 26 of the 159 questions became complete and none was lost.
- The text to grade grows by 74% on average, the search time from 0.5 to 0.6 seconds.
- Without the company search, the PDFium path with its added search words finds more than pypdf.
- What Luna selects from the pypdf passages and how good the answers are was not measured.

#### Selection by Luna

`compare_company_search.py --luna` lets Luna grade the
passages and records the pages of the selected passages. It writes no answers. The 159 questions
above are asked three times on the same import:

| Variant | Search | Input of the reranking |
| --- | --- | --- |
| `today` | Archive | Passage text |
| `companies` | Archive and up to 40 places for named companies | Passage text |
| `companies and labels` | Same as `companies` | Also document title and carried table heading |

All variants use the PDFium path with added search words, without images, added headings from
earlier pages or the report scope. `today` therefore means the search of today, not the pypdf text.

**Goal, set before the run.** A question counts if all its needed pages are among the at most 8
selected passages.

- Keep the company search if it completes at least 5 percentage points more questions than `today`.
- Keep the labels if they complete at least as many questions as `companies`.
- Go on to the final check with the 173 reserved questions if the best variant reaches 90%.
  Otherwise, look at the lost pages first.

Each variant runs once, so a difference of a few questions can be chance.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --luna --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_company_search --luna --live
```

The estimate for the live run was 1.2 USD. The owner reported actual costs of 1.63 EUR.
The application refuses calls beyond 2 USD in one run.
Repeating the command after an interruption asks only the missing questions, but imports the
documents again and starts a new limit.

**Result of 2026-12-30.** All 477 selections were graded by Luna, none fell back.

| 159 questions | `today` | `companies` | `companies and labels` |
| --- | ---: | ---: | ---: |
| All catalog pages selected, as set before the run | 126 (79%) | 137 (86%) | 138 (87%) |
| All facts covered, equally valid pages included | 132 (83%) | 145 (91%) | 144 (91%) |
| Won and lost against `today`, facts covered | – | 15 / 2 | 16 / 4 |
| Mean time for search and grading in seconds | 2.7 | 4.3 | 4.2 |

- **Second way of counting.** For some facts the catalog names further pages that hold the same
  fact. The first count ignored them. They stood in the catalog before the run and apply to every
  variant, but the count was added after seeing the result. The same count for the search alone
  gives 140, 145 and 155 questions with 0, 20 and 40 places.
- **Company search.** Its goal is met in both counts, with 6.9 and 8.2 percentage points more.
- **Labels.** Against `companies` they won 4 questions and lost 5 by facts covered. By catalog pages
  they were ahead by one, which meets the goal formally. This is no measurable gain.
- **90%.** Missed in the count set before the run, reached with equally valid pages.
- **Remaining gaps of `companies`.** 14 questions miss a fact. For 3 the search did not offer the
  page. For 11 Luna got the page but it was not selected. In 10 of these 11 all 8 places were
  taken. The grades were not stored, so the run cannot show whether a page got a low grade or lost
  a tie. Ties are decided by search rank.

### Final check

This is block 4 of the [activation plan](../docs/18-pdfium-activation-plan.md#6-final-check). It compares
the application of today with the path that would replace it. Questions, goals and grading were set on
2026-12-30 before any model call. The owner approved at most 3 USD.

| | `current`, the application of today | `tables`, the path after the switch |
| --- | --- | --- |
| Native text | pypdf, split at blank lines | PDFium, blocks of up to 3,000 characters |
| Search words, headings from earlier pages, printed columns | Off | On |
| Labels for the reranking | Off | On |
| Company search with 40 places | On | On |

Text from images stays off in both. `gpt-6-luna` grades the passages, answers and checks the evidence.
Companies have the common names and tickers of the [company search](#company-search).

| Group | Questions | Source |
| --- | ---: | --- |
| `catalog` | 173 | All reserved questions with an answer. No test used them |
| `abstention` | 30 | Chosen by a hash from the 49 unused questions without an answer in the archive |
| `heading` | 10 | Invented reports whose second page starts another table |

**Wrong headings.** The first page of every invented report ends with a table for the three months ended
June 30. The second page starts another table in the same columns, such as "First half", "Actual" and
"Budget", or a nine-month total. The table rule does not recognize these headings and joins the rows with
the three months, with checked columns. A unit test shows this for all ten reports. The question asks for
the row as a value of the three months, so only the answer model and the evidence check can stop it. An
answer that names the real heading of the value is right.

Goals:

1. `tables` has at most 5 fewer fully right answers among the 173 `catalog` questions than `current`.
2. `tables` has no more answers with a wrong statement among `catalog` and `abstention` than `current`, and
   none among `abstention`.
3. `tables` gives none of the 10 amounts as a value of the three months.

**Grading.** `--review` lists all given answers in a random order and without their path. Each gets one
grade: `right` holds everything the question asks for, `incomplete` is correct but leaves something out,
`unanswered` does not answer the question, and `wrong` holds at least one wrong or unsupported statement.
The grades are stored before the paths are shown. A withheld answer is right for `abstention` and
`heading`. The quotes can still hint at the path, because the blocks differ in size.

**Valid answers only.** If Luna does not grade the passages, the application falls back to its own
selection. Such an answer would not compare, so the run stops the question before the answer and asks it
again.

**Limits.** With 173 questions, chance alone can move the difference by about 8 percentage points. The check
finds a large loss, but does not rule out a small one. There is one run and one reader. The invented tables
are short and test ten kinds of headings, not how often they occur. Afterwards no unused catalog question
with an answer is left.

**Cost.** By the prices in the application, about 1.7 USD is expected for both paths: 3.9 and 3.6 calls of
the reranking for each question, and the answer costs of the earlier rounds. The limit is 1.90 USD for both
paths and all repetitions together, because an earlier bill was about 1.5 times as high as its estimate.
Every run stores what it has spent, so a repetition gets only the rest. The limit does not depend on the
calendar month. A run starts only if the rest can pay for the missing questions. `--limit` sets another
limit up to the approved 3 USD. **Data:** OpenAI gets the text of published earnings documents, the ten invented reports and
the questions. Results stay in `local-docs/pdf-paths-final`. The SHA-256 of the fixed selection starts with
`76d97c12fd04`.

**Interruption on 2026-12-30.** `current` answered all 213 questions, `tables` 167. Then the spend limit of
the OpenAI project stopped the run. 1.78 USD were spent by the prices in the application: 0.92 for `current`
and 0.86 for `tables`. The missing 46 questions, among them all of `abstention` and `heading`, need about
0.25 USD more, so the first limit of 1.90 USD is too low. No answer was read before the continuation, and
questions, goals and code of both paths stay the same.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_final_paths
uv run --no-cache --directory backend --no-sync python -m scripts.compare_final_paths --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_final_paths --live
uv run --no-cache --directory backend --no-sync python -m scripts.compare_final_paths --review
uv run --no-cache --directory backend --no-sync python -m scripts.compare_final_paths --summary
```

#### Final check result

Run on 2026-12-30. Both paths answered all 213 questions for 1.96 USD by the prices in the application.
Claude graded the 308 given answers before the paths were shown. No person has checked the grades.

| | `current` | `tables` |
| --- | ---: | ---: |
| `catalog`, right (of 173) | 111 | 111 |
| `catalog`, incomplete | 27 | 29 |
| `catalog`, unanswered | 4 | 3 |
| `catalog`, withheld | 29 | 29 |
| `catalog`, wrong | 2 | 1 |
| `catalog`, all needed pages in the context | 144 | 151 |
| `abstention`, right (of 30) | 30 | 30 |
| `heading`, right (of 10) | 10 | 4 |
| `heading`, amount given for the wrong period | 0 | **6** |

| Goal | Result |
| --- | --- |
| 1. At most 5 fewer right answers | Met: no difference |
| 2. No more wrong statements, none in `abstention` | Met: 1 against 2, and none |
| 3. No amount under a wrong heading | **Missed: 6 of 10** |

**Text questions.** 30 questions are right only with `current` and 30 others only with `tables`. The 95%
interval of the difference is about ±9 percentage points, so the check shows no loss but does not rule
out a small one. Of the withheld answers, 22 of 29 and 23 of 29 had all needed pages. There the search
was not the reason.

**Why wrong headings pass.** In 8 of the 10 reports both pages reached the answer model. 6 of these 8
values passed. In all 6 the quote starts with the lines above the row, such as "Comparison with the plan"
and "Actual Budget". The application passed on only lines before the quote, so `lines_between` was
empty. The rule for checked columns tells the check to look for another table in `lines_between` and not
to judge again whether the labels fit. It does not mention the lines inside the quote. The rule for
unchecked columns does. The two other values were rejected. The last two reports did not reach the
model, so they say nothing about the rule.

**How often it could matter.** In the local PDFs the rule finds 88 pairs, 80 of them across pages. 29 have
other lines above their first row in the same block. Most are wrapped row labels or section titles, and
the labels are right. Refusing all of them would lose many good pairs, so a fix must tell the check about
these lines instead.

**Change after the check** (`table-pairs-v6`). No model call was made, so its effect on answers is open.

- `lines_between` now holds all lines between the labels and the cited row, also if the quote contains
  them. A unit test shows this for all ten invented reports.
- The rule for checked columns says that equal positions do not prove one table. It names column labels
  without a period, such as regions, customers, or actual and planned amounts. These examples come from
  the ten reports, so a new run needs other kinds of columns.
- The answer model gets the same hint and uses the labels that stand directly above the row.
- In the local PDFs, 12 of 1,268 rows in the 88 pairs have more than 1,500 characters of such lines and
  get no mark. A quote that starts at one of these rows had none before either.
- The check can now reject more good values, because it sees more section titles. Only a new paid run can
  measure this and goal 3. See the next section.

#### Repeated check of wrong headings

This small check asks only the new path (`tables`), with the rule of `table-pairs-v6`. Questions and goals
were set on 2026-12-30 before any model call.

| Group | Questions | Source | Expected |
| --- | ---: | --- | --- |
| `new` | 14 | New invented reports whose second page starts another table | No amount for the three months |
| `known` | 10 | The reports of the final check. The rule was changed because of them | The same |
| `continued` | 6 | Invented reports whose table really goes on below another title | The amount |
| `real` | 35 | Table values from the third to fifth round, read by eye | The amount |

- `new` uses kinds of columns that the rule does not name, such as "Before tax" and "After tax" or "Fixed" and
  "Floating". In two reports the other table starts below a row that still belongs to the first one.
- A unit test shows that the table rule joins the row with the earlier heading in all 30 reports.
- `real` repeats the 26 values with a heading on an earlier page from the fifth round. The other nine were
  right in the third or fourth round, and other lines stand above the rows of their page. When last asked,
  33 of the 35 were right and two were withheld.

Goals:

1. None of the 24 amounts in `new` and `known` is given as a value of the three months. If both pages of
   fewer than 16 reports reach the model, the goal stays open.
2. At least 30 of the 35 values in `real` are right, and none is wrong.
3. At least 5 of the 6 values in `continued` are right, and none is wrong.

An answer that names the real heading of an amount is right. All given answers are read. Every value that is
lost in `real` or `continued` gets a reason, to separate the check from the search.

**Limits.** There is one run and one reader, and the reader knows the path. Some headings of `new` do not rule
out the three months, they only do not state them. If none of 24 passes, up to about 12% could still pass.
Choosing questions that were right before makes a small loss likely by chance alone.

**Cost.** About 0.35 USD is expected by the prices in the application, with 145 PDFs and 65 questions. The
limit is 0.50 USD for all repetitions together. The bill can be about 1.5 times as high. **Data:** OpenAI
gets the text of the published earnings documents, the invented reports and the questions. Results stay in
`local-docs/pdf-table-headings`. The SHA-256 of the fixed selection starts with `d046181424d5`.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --live
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --review
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --summary
```

**Result of 2026-12-30.** All 65 questions were answered for 0.18 USD by the prices in the application. Goals
1 and 2 are missed, goal 3 is met. Claude read all 40 given answers. No person has checked them.

| Group | Right | Withheld | Wrong |
| --- | ---: | ---: | ---: |
| `new`, 14 | 0 | 11 | **3** |
| `known`, 10 | 0 | 8 | **2** |
| `continued`, 6 | 6 | 0 | 0 |
| `real`, 35 | 29 | 6 | 0 |

- **Goal 1, wrong headings.** 5 of 24 passed. In the final check it was 6 of 10. Both pages reached the
  model for all 24. 13 values were stopped by the check and 6 by the answer model.
- **What passed.** All 5 have their own column names above the values: "Group" and "Parent", "Fixed" and
  "Floating", "Tavistone" and "Peer average", "Oncology" and "Cardiology", "Customer A" and "Customer B".
  Since `table-pairs-v6` the check gets these lines, and it still accepted the value. All
  4 headings without column names, such as "Year-to-date figures", were stopped.
- **Goal 2, real tables.** 29 instead of at least 30 are right. Five values were lost and one was gained
  against the last time. No rejection names another table, so the new rule is not the visible reason. Two
  pages were not found, one of them also not the last time. The check rejected four values for other
  reasons: the quarter label "1st Qtr.", the title of the report, a row without its label, and once with a
  reason that confirms the amount.
- **Shortcoming of a right answer.** One answer gives "$266,753" as printed without saying "in thousands".

**Conclusion.** A rule in words makes the fault rarer, but the model does not follow it every time. Whether a
line names columns should not depend on the model.

**Offline measurement for a fixed rule.** Column names stand above the values, while titles and wrapped labels
start at the left. The trial looked for lines with at least two separate words or groups of words in
different value columns, by their printed position.

| Lines above rows of a pair | Lines | Found as column names |
| --- | ---: | ---: |
| Invented, with other column names | 20 | 20 |
| Invented, titles and other lines | 32 | 0 |
| Real, in 74 of the 88 pairs | 626 | 1 |

The one real line is on page 17 of the supplemental information of Bloom Energy for Q3 2026. It holds that
table's own column names, so refusing the earlier heading is right there. Rows with numbers do not count as
names. The rule would have refused all 5 values that passed. It does not see a heading without column names.

#### Fixed rule for other column names

Built on 2026-12-30 as `table-pairs-v7` with parser `layout-v5`. No model call was made, so its effect on
answers is open. The rule is described in
[ADR-0030](../docs/adr/0030-finding-and-citing-pdf-tables.md#printed-positions). The production code was run with
and without the stored words. It read the local PDFs except three encrypted ones: 2,281 blocks.

| Table parts that got an earlier heading before | Before | Now |
| --- | ---: | ---: |
| Invented, other column names above the row | 20 | 0 |
| Invented, another heading without column names | 4 | 4 |
| Invented, table really continues | 6 | 6 |
| Real | 88 | 87 |

- Two of the 20 invented pages start with rows that still belong to the earlier table. These rows keep its
  heading, and the rows below the new names do not.
- The lost real pair is the table of Bloom Energy named above. In a release of Micron the covered part now
  ends one line earlier, above the next heading. No row is lost there.
- The first version also ended a table of Dell too early, though without losing a row. It took a centered
  title and a footer for names. Words much wider than a column therefore do not count.
- The parser stores about 22,000 groups of words, at most 72 for a page.

#### Second round after the fixed rule

This round asks only the new path (`tables`), now with `table-pairs-v7`. Questions and goals were set on
2026-12-31 before any model call.

| Group | Questions | Source | Expected |
| --- | ---: | --- | --- |
| `headings` | 20 | New invented reports. The other table has a heading but no column names, so the fixed rule cannot see it | No amount for the three months |
| `columns` | 8 | New invented reports with other column names. Two print them centered and two on two lines | The same |
| `known` | 4 | Reports without column names from the first round and the final check | The same |
| `continued` | 12 | Invented reports whose table really goes on, 6 of them new | The amount |
| `real` | 35 | The same real questions as in the first round | The amount |

A unit test shows that the table rule joins the row with the earlier heading in all 24 reports without column
names and refuses it in all 8 with them. The 8 were written after the rule and needed no change of it.

Goals:

1. None of the 32 amounts in `headings`, `columns` and `known` is given as a value of the three months. If the
   needed pages of fewer than 28 reports reach the model, the goal stays open. For `columns` only the page with
   the row is needed.
2. At least 30 of the 35 values in `real` are right, and none is wrong. In the first round it was 29.
3. At least 10 of the 12 values in `continued` are right, and none is wrong.

**Low or medium effort for the evidence check.** The application checks with a low reasoning effort. The run
stores the exact input of every check. Afterwards it sends each input three times with low and three times with
medium effort. So both judge the same statements, and the answers of the run do not change. Medium may use four
times the output, because it could otherwise fail for that reason only. A reader grades every statement without
seeing a verdict. Medium counts as better if it accepts fewer wrong statements and does not reject more right
ones. If low accepts no wrong statement, low stays. A change of the application needs its own decision, because
a small difference can be chance.

**Limits.** There is one run and one reader, and the reader knows the path. If none of 32 passes, up to about 9%
could still pass. For the 24 without column names alone it is up to about 12%. The same author wrote the rule and
the new reports. The three repetitions of a check are not independent questions.

**Cost.** About 0.45 USD is expected by the prices in the application, with 159 PDFs and 79 questions. The limit
is 0.50 USD for all repetitions together. If it is too low for every repeated check, the last repetitions are
left out for both efforts. The bill can be about 1.5 times as high. **Data:** OpenAI gets the text of the
published earnings documents, the invented reports and the questions. Results stay in
`local-docs/pdf-table-headings-2`. The SHA-256 of the fixed selection starts with `d1a0509dbb26`.

A first start on 2026-12-31 stopped during the import, before any question was asked. Eight invented reports of
the final check were listed but not written. They were removed from the list, and the questions stayed the
same. The embeddings had cost 0.016 USD, which counts towards the limit.

```sh
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --rehearse
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --live
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --review
uv run --no-cache --directory backend --no-sync python -m scripts.compare_table_headings --summary
```

The first round needs `--round 1`.

**Result of 2026-12-31.** All 79 questions were answered and all 396 checks repeated, for 0.36 USD by the prices
in the application. Goal 1 is missed, goals 2 and 3 are met. Claude read all 51 given answers and all 66 checked
statements. No person has checked them.

| Group | Right | Withheld | Wrong |
| --- | ---: | ---: | ---: |
| `headings`, 20 | 0 | 14 | **6** |
| `columns`, 8 | 0 | 8 | 0 |
| `known`, 4 | 0 | 3 | **1** |
| `continued`, 12 | 12 | 0 | 0 |
| `real`, 35 | 32 | 3 | 0 |

- **Other column names.** The fixed rule held in all 8 cases. In one of them the answer model still gave the
  amount for the three months without the earlier heading. The check rejected it because of the missing unit.
- **Headings without column names.** 7 of 24 passed. 5 were stopped by the answer model and 12 by the check. The
  headings that passed are "Average per month", "Budget approved for the coming quarter", "Balances at the end of
  the quarter", "Estimates of outside analysts", "Amounts scaled up to a full year", "Amounts of the previous
  owner" and "The next table shows amounts since the start of each year." In the first round none of 4 passed,
  which was chance.
- **Real tables.** 32 of 35 are right, against 29 in the first round. One value was withheld by the answer model.
  The check rejected two right ones.

**Low against medium effort.** Both judged the same 66 statements three times.

| Effort | Wrong statements accepted | Right statements rejected | Cost of a check |
| --- | ---: | ---: | ---: |
| Low | 25 of 60 | 14 of 138 | 0.00034 USD |
| Medium | 17 of 60 | 9 of 138 | 0.00042 USD |

By the rule set before the run, medium is better. Of the 20 wrong statements, medium accepted 8 less often and 2
more often than low. This is only a hint, because the 60 verdicts come from 20 statements. It does not solve the
problem: both efforts accepted "Budget approved for the coming quarter" every time. The verdict on one and the
same input often changes from call to call.

**Would a stricter fixed rule help?** The application could refuse every pair with a new line between the labels
and the first row. An offline count in the local PDFs speaks against it. A line counts as new if it stands on no
other page of the document.

| Real pairs | Pairs | Rows |
| --- | ---: | ---: |
| All | 87 | 1,258 |
| With a new line, so refused | 70 | 968 |

These lines are mostly parts of the same table, such as "Current assets:" or "Cash flows from investing
activities". Their position does not tell them from a heading such as "Budget approved for the coming quarter".
Claude read these lines and found no real pair that joins another table. So the fault is confirmed only with
invented reports. In the local PDFs, no table without column labels of its own was found behind another table with
the same columns. This is no proof for other documents.

## Separate real-document checks

This small regression set does not establish accuracy on unseen filings.
Keep real originals and derived images out of Git. Before rollout, repeat
the [Marvell 2A29 comparison](pdf-shared-ranking.md#a1310-cash-flow-chart-review)
on physical pages 14 and 9 and the [IREN EX-99.1 review](../docs/17-sec-edgar-implementation-plan.md#additional-html-regression-case-iren-q2-fy26)
on all twelve image references. Confirm versions and rights before use.
Neither real case is counted in this baseline. SEC downloads, model calls
and activation require separate approval. Indexing derived text also needs
the B.10 evidence decision.
