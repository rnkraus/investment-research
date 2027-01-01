# ADR-0024 — Isolate SEC HTML and cite an inert source view

**Status:** Approved in P3.1 block 6.2 for gated implementation. The
[versioned text contract](#block-level-original-verification) supersedes
the B+ byte-range design from 6.1.29–32. [Block 8.14.1](../17-sec-edgar-implementation-plan.md#8141--local-html-archive-import)
authorizes local opt-in SEC HTML capture, isolated processing, indexing and
archive text search. [Block 8.14.2](../17-sec-edgar-implementation-plan.md#8142--local-sec-html-chat)
authorizes provider-backed research on eligible extracted text in the explicitly
enabled local M1.5 API. General HTML uploads and raw reads remain disabled.

## Context

The [security baseline](../04-security-and-operations.md#5-safe-document-ingestion)
currently admits PDF and pasted text. The [private parser protocol](../../backend/src/investment_research/infrastructure/parsing/http_protocol.py)
supports PDF in v1 and PDF and plain text in v2. EDGAR discovery parses a
bounded index to verify filenames. That operation does not authorize an HTML
original, extract evidence or establish that a document is safe to display.

The [recorded filing sample](../17-sec-edgar-implementation-plan.md#block-416--format-strategy-and-live-acceptance)
supports HTML as the primary SEC target. Keep PDF as an additional supported
format. A synthetic PDF can exercise the capture pipeline but cannot prove
that a real HTML filing can be imported.

SEC filings can contain markup, external references, inline XBRL and complex
tables. Rendering original or sanitized filing HTML in the application would
require a separate browser security boundary. Parsing inside the credentialed
worker exposes its privileges to complex inputs. Flattening filings to pasted
text loses cell context and the connection to the captured bytes.

## Step 6 design

### Admission and capture

- Limit this extension to explicitly selected SEC originals verified under
  [ADR-0022](./0022-sec-import-execution.md) and [ADR-0023](./0023-sec-document-identity.md).
  Keep arbitrary URLs, HTML uploads and generic URL ingestion disabled.
  Keep index discovery independent of import readiness.
- The worker constructs a fixed HTTPS archive target from verified identifiers.
  Apply existing SEC admission, deadlines and retry accounting. Reject redirects,
  unexpected encodings, empty or oversized bodies and inconsistent media.
  Enforce actual streamed bytes independently of headers. A suffix or MIME
  type alone cannot establish that the response is a filing. Reject provider
  error pages, viewer wrappers and ambiguous formats before successful capture.
- Preserve exact original bytes, byte count, SHA-256 and scoped provenance in
  the existing immutable archive. Use private bounded staging for validation.
  Clean up rejected input and reconcile uncertain commits. Never replace the
  original with decoded text. Recheck workspace, version, digest and deletion
  eligibility before processing or publishing derived results.

### SEC HTML capture policy

The [two live comparisons](../17-sec-edgar-implementation-plan.md#block-5132--compare-the-published-document-bytes)
matched different parts of the published submissions. The direct HTML is
the basis for capture. Fetch only the verified selected file. Keep complete
submission downloads in the separately authorized diagnostic. Never use a
failed validation to trigger a larger download or select another document.

Distinguish the **transfer** (all response body bytes of the successful
attempt) from the **original** (the exact document bytes admitted below).
Validate HTTP framing against the transfer. Require a positive index size
for HTML. Apply [ADR-0022](./0022-sec-import-execution.md) limits to all
received bytes, including any delivery script and failed attempts. Never
reserve only the index size or credit removed bytes against the job budget.

Apply the versioned policy `sec-html-v1` before capture:

1. **Unchanged.** If the transfer matches the index size and contains no
   script marker, preserve every byte. A transformation header by itself
   never authorizes removal.
2. **Single delivery script.** Require a positive size delta, exactly one
   case-insensitive literal `<script` marker across the response, and the
   narrow terminal signature measured in block 5.13.1. Within the final
   4 KiB, match an empty element with optional `type="text/javascript"`
   followed by a double-quoted root-relative multi-segment source path.
   Allow only ASCII letters, digits, underscore, hyphen and tilde in nonempty
   path segments. Reject extra attributes, URLs with authorities, file
   extensions, queries and fragments. The element must immediately precede
   the closing body and HTML tags apart from ASCII whitespace. Allow only
   whitespace and an optional closing TEXT/DOCUMENT pair after those tags.
   Omit precisely the element's byte range if its length equals the entire
   delta. Preserve surrounding whitespace, encodings, line endings and
   document wrappers. Never add, remove or reconstruct XBRL framing.
3. **Reject everything else.** No size tolerance, global script removal,
   decoding and reserialization, or heuristics based on the issuer.
   A header, filename, matching length or digest alone cannot validate a
   filing. Release staging, settle actual consumption and report a safe
   item failure. Continue eligible siblings.

Both admitted forms require isolated structural validation before storage.
The isolated parser must confirm any exclusion is a real terminal element
in the input, outside comments, quoted values and other inert text. It
must reject remaining active content. The worker checks the bounded range
against the staged transfer and policy, derives the candidate by byte copy,
and verifies that the accepted original size and digest match the exact
bytes validated for extraction. Keep the parser credential-free. Never
execute a script or request its source. Diagnostic matches alone cannot
authorize a capture.

Store one immutable original in object storage. Bind its SHA-256 and size,
the index size, successful transfer SHA-256 and size, policy version, action
and optional half-open exclusion range in transfer byte coordinates to the
same scoped source/version transaction. For unchanged input the two pairs
must agree and the range must be absent. Discard transfer staging on every
exit. Do not retain a second raw object, script path or cookies. The raw
digest records the observation but cannot reconstruct discarded bytes.
Keep transfer coordinates separate from the canonical text offsets used for citations.
Reprocess from stored bytes without applying the delivery rule again.
Purge the associated provenance with its source.

### Extraction boundary

Reuse the [credential-free parser](./0006-credential-free-parser-runtime.md)
and its restricted child process. The worker sends bounded bytes and versioned
non-secret limits to a fixed private endpoint. Introduce a new protocol version
for HTML. Preserve v1 and v2 behavior, including rejection of HTML. No parser
access to storage, broker, provider credentials, external networks or host
files. No browser engine, script execution, remote resources, external entities
or stylesheet fetching. Do not follow links or resolve XBRL references online.

Enforce independent request, output, time, CPU, memory and concurrency limits.
Bound nesting, nodes, attributes, extracted characters, blocks, tables, spans
and expanded cells before allocation. Fail closed on overflow or unsupported
encoding. Define concrete ceilings and test the boundaries before activation.
The worker bounds the response before decoding, validates the protocol and
configuration versions, block order, text ranges, cell references and aggregate
counts, and accepts only a complete valid result. Return safe failure categories
without raw input, parser exceptions or source text in logs and traces.

### Parser design for block 6.2

The isolated [extractor](../../backend/src/investment_research/infrastructure/parsing/sec_html.py)
uses Selectolax 1.0.2 with Lexbor for HTML5 tree construction. Pin the
native dependency, audit upgrades and repeat extraction controls on change.
The 6.1.33 allowlists missed entire documents. Tolerate unfamiliar wrappers
and formatting while retaining strict admission, resource and output controls.
Chromium remains an isolated QA reference only. No library may fetch resources.

Parse UTF-8 strictly after bounded envelope handling. Walk the repaired DOM
in order. Skip technical subtrees, hidden facts, hidden attributes, display
none and zero opacity. Track inherited visibility, transparent color and
zero font size separately. Preserve visible inline XBRL, including ix:exclude
and visible references to hidden facts, without following references.
Record excluded nodes by reason and warnings without content. CSS heuristics
cannot certify visibility. Stylesheet risks, non-local unresolved style effects,
mostly excluded text, empty output or sparse output (under one visible
character per 1,000 bytes for inputs of at least 4 KiB) require review.
Unknown wrappers and omitted images warn. Failures return no blocks.
Neither review nor failure qualifies for automatic indexing.

The 6.2.2 baseline used `sec-text-v3.3/selectolax-1.0.2`. The initial
6.7 revision uses `sec-text-v3.4/selectolax-1.0.2`.
Allow ordinary text indents up to 72 pt, 96 px, 1 in or 6 em/rem.
Negative values require sufficient same-unit left padding or margin on
the element. One approved exception covers a centered div with explicit,
equal left and right point padding where their sum exactly compensates the
negative point indent. Require a single center alignment, no competing
horizontal spacing and no inline width, clipping or overflow override.
Ambiguous spacing requires review. A bounded two-axis
translation alone warns without requiring review only when its entire
subtree contributes no non-whitespace text. Retain all other exclusions.

The approved 6.7.6 revision uses `sec-text-v3.5/selectolax-1.0.2`.
When the sole unresolved effect on a div, paragraph, heading or physical
cell is indentation, withhold all its candidate blocks, including nested
content, paragraph continuations and every fragment of an affected cell.
An empty cell with no visible contribution and no output block can only
warn about that indent. Keep full review for unbounded effects, global
warnings or no remaining usable blocks. Admission and resource failures
still reject the entire document.

The 8.14.5 revision uses `sec-text-v3.6/selectolax-1.0.2`. Recognize
simple inline `font` declarations with a literal pt or px size, an optional
single weight or style and literal family names. Apply declaration order
and `!important` across shorthand and `font-size`. A zero size still
excludes text. Unresolved shorthand, functions, line heights and risky
stylesheets still require review. Apply the empty-cell warning rule also
to an isolated paragraph outside a cell when its only unresolved effect is
indentation and its subtree contributes neither visible text nor a block.
This does not admit any text from an ambiguously indented paragraph.

Revision 8.14.6 preserves raised ASCII digits as Unicode superscript digits
in visible text before block creation. Recognize `sup` and direct inline
`vertical-align: super` on supported inline elements, including nested
formatting and links. Respect inline declaration order and priority. A
parenthesized numeric marker in a single text node already has delimiters
and retains its digits. Do not treat table cell alignment as superscript.
The parser preserves the typography without inferring footnote meaning.
This v3.7 rule did not interpret relative positioning.

The v3.8 revision recognizes an inline relative upward shift of up to
8 pt or px on supported elements. Convert one to three adjacent ASCII
digits following a digit, percent sign or raised digit. Preserve numeric
parentheses. Withhold ambiguous lifted text. Also flag negative positioned
offsets, clipped zero heights, nonzero absolute font sizes below one px
or pt, and strike-through markup. Known white foregrounds warn without
assuming a background. These checks do not model a complete CSS cascade.
Allow literal font shorthand with positive integral px or pt line height.
Ignore technical metadata and CSS when comparing hidden and visible text.

For local font, position, clipping, strike or indent uncertainty, exclude
the enclosing delimited unit, including its continuations and cell fragments.
Group by digest of tag, inline presentation, class and ancestor context.
Never store raw styles or use a digest as an authorization to publish.
In v3.8, exceeding 64 groups or 20,000 memberships forced full review.
The following v3.9 decision supersedes that diagnostic overflow policy.

Revision 8.14.12.3 makes the complete set of withheld ordinals authoritative.
Record each affected unit even if the diagnostic budget is exhausted. Bound
detailed groups to 64 and their combined memberships to 20,000. Set
`patterns_truncated` only when a bound is reached and details are omitted.
Require sorted, unique group members within the exclusion set. Without
truncation the union must equal that set. Even after truncation withhold
complete cells and continuations. Global uncertainty, an unbounded problem
or no eligible blocks still requires full review. The admission and text
limits remain unchanged.

Build diagnostic fingerprints from reason-specific inline layout properties
and ancestor tags and properties, including immediate digit adjacency for
ambiguous lifted runs. Canonicalize simple decimal values, declaration case,
order and repeated same-property priorities. Do not equate these keys with
rendering equivalence or reuse a decision to release text. No external
model runs in extraction or publication.

In v3.10, within a bounded local block, preserve isolated ®, ™ or ©
and lowercase st, nd, rd or th immediately after a decimal digit without
a separating space. This only exempts the ambiguous relative upward shift
described above. Do not apply it when the element or an ancestor declares
overflow, overflow-y, height, max-height or transform. Never remove other
reasons for withholding a block, infer missing digits or rewrite a suffix.
This is a typography rule, not a validation of ordinal spelling.

On partial success the private response retains complete candidates for
validation. Diagnostics bind sorted unique withheld ordinals to a
`withheld_indent` or `withheld_css` warning. Publish only eligible blocks with unchanged
ordinals and offsets. Keep gaps explicit to avoid fabricating contiguous
evidence. The browser comparison still measures all candidates. Report
published coverage independently and disclose omissions before research
or display. This change does not enable indexing.
The [live evaluation](../17-sec-edgar-implementation-plan.md#blocks-6266--text-import-behind-the-activation-gate)
uses a separate browser policy. Its metadata checks do not authorize import.

Revision 8.14.32 uses v3.11. Apply the existing text-free paragraph
indent warning to div elements outside table cells. Require indentation
to be the sole unresolved effect on that element, no increase in visible
non-whitespace characters and no emitted block across the whole subtree.
Preserve separate child warnings, all withheld ordinals and document-wide
review. This exception cannot release text or change any source offsets.

These are extraction controls, not admission. Before activating the private
protocol, verify strict media, framing and active-content checks independently
of HTML5 tree repair, including discarded nodes and malformed input.

#### Private v3 operations

Extend the [existing transport](./0006-credential-free-parser-runtime.md)
with private `POST /internal/v3/parse` for `text/html` bytes only.
Keep v1/v2 routes, schemas and media checks unchanged. Use a strict ASCII
JSON metadata header with protocol, operation, parser, configuration, policy
versions, effective limits and input size and SHA-256. Include index size
only for admission. No archive IDs, URLs, filenames, credentials or caller
paths. Reject duplicate or unknown fields and mismatched versions or hashes.

| Operation | Input | Successful bounded JSON result |
| --- | --- | --- |
| `admit` (6.3) | Staged transfer | Validate under `sec-html-v1`. Return both size/hash pairs, action and optional transfer exclusion range only. |
| `extract` (6.4) | Integrity-checked original | Return ordered blocks, diagnostics and the versioned binding below. |

Block 6.3 implements only `admit` with configuration `sec-admit-v1`.
The receipt echoes the exact request metadata and is limited to 4,096 bytes.
Admission shares the v2 child capacity. Structural checks and an extraction
preflight run in the child. Require a nonempty result and reject failed
extraction. Admission alone never authorizes indexing or evidence use.
Keep the execution toggle off and the HTML dependencies unwired in the
product runtime until the activation gates pass.

Block 6.4 adds `extract` with configuration `sec-text-normalization-v1`.
The parser receives the retained original without transfer metadata or
archive identifiers. Use `sec-text-v3.12:selectolax-1.0.2` in the processing
profile, whose version grammar excludes slashes. The protocol and manifest
retain the exact parser string `sec-text-v3.12/selectolax-1.0.2`. From v3.12, the manifest also
stores the columns and rows that each cell covers, under [ADR-0032](0032-assign-sec-table-values.md).
Read published v3.5, v3.6, v3.7, v3.8, v3.9, v3.10 and v3.11 results only with their matching processing
profiles and unchanged normalization. Never mix revisions or relabel output.
Return fixed diagnostic counters, warning and exclusion categories. Keep
detailed CSS and directive inventories in the QA tools. A rejected operation
returns a safe error. Review results persist diagnostics without any blocks.
Successful results commit a manifest and immutable HTML blocks together.
Only the offline service can stage these results on captured runs. This
does not advance the run to lexical readiness or dispatch an indexing job.

Require complete results bound to operation, fingerprints and versions.
The worker validates status, counts, cell positions, monotonic ranges and
recomputed text hashes. Reject redirects, partial or stale responses and
unknown failures. Digests do not authenticate a compromised parser.

#### Initial HTML ceilings

These are test ceilings for Step 6. Apply lower configured or remaining
budgets first. Never enlarge PDF/text limits to fit HTML.

| Resource | Ceiling |
| --- | --- |
| Transfer and original | 4 MiB each, additionally subject to ADR-0022. Count the delivery element against the transfer ceiling. Framing inspection is limited to 4 KiB at each end. |
| Extraction traversal | 100,000 visited DOM nodes including excluded nodes, depth 64, 64 DOM attributes per tag, 1,024 bytes per inline style. The native DOM is built first, so process limits must also protect construction. |
| Tables | 256 tables, 20,000 physical cells and 30,000 total expanded slots, span 1–99 per axis. The 6.7 sample measured up to 28,398 slots across 13,072 physical cells. Count products without materializing a grid. |
| Text | 20,000 candidate blocks including exclusions, 4,000 Unicode code points per canonical block and 2,000,000 total per pass. Count candidate text before local exclusions. No clipping. |
| Wire | 1,024 metadata bytes. Admission and safe errors at most 4 KiB. Extraction at most 64 KiB + 512 bytes per allowed block + 6 bytes per allowed code point using UTF-8 JSON with literal non-ASCII characters. Bound serialized bytes before sending and before decoding. |
| Isolation | Existing local parser container, 1 CPU, 640 MiB and 64 processes. Share the existing two child slots across versions. At most 20 seconds per child and 30 seconds per worker call, shortened by applicable deadlines. Terminate and reap on timeout. |

Retain non-root, read-only filesystem, bounded temporary storage, dropped
capabilities and private parser network requirements from ADR-0006. Verify
limits at the boundary and one over, concurrent peak memory, cancellation,
and network and credential isolation in the real container before live use.

#### Capture and recovery

Extend the [SEC capture unit of work](../../backend/src/investment_research/infrastructure/database/sec_capture.py)
with a distinct HTML input. Hold no database locks over transfer, parser
or storage I/O. After admission the worker checks the transfer digest,
policy and narrow suffix range, copies the approved bytes and recomputes
the original digest and size before immutable storage. Recheck the source
claim, lease and deletion fence at finalization. Commit scoped provenance,
both fingerprints, document/version and artifact metadata, source and
issuer links, item outcome and one durable processing intent together in
PostgreSQL. Settle actual transfer consumption exactly once on every path.

The object write precedes this transaction. On uncertain commit reconcile
under the source fence before retry or compensation. Delete only the exact
unreferenced object after confirmed rollback. Retain unresolved objects
for reconciliation. Apply [first-capture reuse](./0023-sec-document-identity.md#html-transfer-differences-and-recovery)
and purge rules. Clear private staging on every exit. Extraction failures
after commit affect processing state only. Retry from the retained original
without fetching again or applying delivery removal twice.

### Block-level original verification

For SEC HTML, extend [ADR-0009](./0009-stable-source-anchors.md) to
`HTML_BLOCK` without a page number. Preserve the immutable original and
its SHA-256. Bind an immutable extraction to workspace, document version,
processing run, original digest, parser/library and normalization version.
Each block has a run-local ID, zero-based ordinal, kind, text and text digest.
Extraction emits ordinals before persistence assigns IDs. Use one LF between
blocks for document offsets. The separator is never a citation target.
Split overlong paragraphs, list items and physical cells at the last normalized space within the limit.
Mark subsequent pieces with `continues_paragraph`. Replacing the LF before
each continuation with one space reconstructs the normalized unit
without changing offsets. Preserve this distinction in the future protocol
and storage. Never split inside a word or silently truncate a cell. Reject
oversized unsplittable blocks. All pieces count toward the output limits.

Decode entities once, collapse ASCII HTML whitespace and NBSP to a space,
trim those spaces, and retain punctuation, case, signs and digits. Inline
fragments add no separator. A line break contributes whitespace. Use the
existing paragraph, heading, list item and table kinds. Separate physical
cells, counting empty cells in one-based table/row/cell positions. Never
invent Markdown, infer financial relationships or expand spans in the text.
[ADR-0032](0032-assign-sec-table-values.md) derives labels separately. Ambiguous
nested tables fail. Gaps can split a cell into distinct text fragments.

Require exact equality between the quotation and the stored block slice
at half-open Unicode code-point offsets. Validate bounds and the full
run and source binding on the server. Never search another block, chunk
or newer run for a replacement. This proves quotation fidelity to the
versioned extraction. It cannot prove browser visibility, perfect extraction
or semantic support. Original byte offsets and a second production reader
are no longer required. Keep quality comparisons separate from evidence.

### Evidence and display

- Keep source order and block boundaries. Do not stitch across excluded
  regions, hidden facts or disconnected XBRL continuations.
- The SEC reader may style or split an unchanged text unit for display and
  align complete table rows by value count. Cell coordinates are physical
  positions, without row or column spans. This display-only assignment
  infers no financial relationship. Never use it as a period, unit or grouping
  for evidence, search or model input. Only [ADR-0032](0032-assign-sec-table-values.md)
  assigns these to a value, from the stored spans. [ADR-0033](0033-show-period-line-of-sec-paragraphs.md)
  adds a line that names the period of a paragraph. Keep uncertain rows unaligned and
  omissions visible. Intersect marks with the original character ranges.
- Return scoped typed data through FastAPI. Build the viewer with application
  components and escaped text nodes. No raw HTML response, iframe, HTML
  injection, direct storage link, embedded resource or source-controlled URL.
  Apply this to previews, archive views, original access and saved answers.
  Keep retrieved text untrusted by runtime models. Enforce active eligibility
  for new retrieval and [answer-bound historical access](./0020-retained-answer-historical-source-access.md)
  for saved evidence. Purge mappings and blocks with their source.

## Rollout and verification

1. **Step 5** proves the shared import path with synthetic PDFs. In the
   product path reject disabled HTML per item before original download.
   Never relabel it as text, queue an unsupported capture or report success.
   Keep supported siblings eligible. A separate, explicitly authorized
   diagnostic may exercise the same bounded download transport on verified
   HTML selections. Give it no archive or capture credentials. Stream to a
   disposable sink, discard all bytes on every exit and report only safe
   transport metrics. For the opt-in size investigation only, count literal
   script markers across reads and match a fixed byte signature in a rolling
   4 KiB suffix. Report only counts, sizes and presence of the transformation
   header. Discard the suffix on exit. A separate opt-in comparison for the
   two pinned samples may also stream the complete text submission, scan its
   line-delimited dissemination envelope and report SHA-256 fingerprints of
   the direct response, the adjusted byte stream and the unique matching
   document block. When the selected TEXT starts and ends with standalone
   XBRL wrapper lines, separately fingerprint the exact bytes between them.
   Retain the full block fingerprint and identify the matching scope explicitly.
   Exclude only the measured script from the adjusted hash.
   Do not decode content or expose any document bytes. A match applies only
   to the measured pair and cannot authorize normalization or capture.
   No HTML parsing, rendering, persistence of originals, jobs,
   AI calls or product override. A successful transfer proves transport only.
2. **Step 6** implements the isolated format and versioned representation
   behind the gate. Use synthetic originals. Test malformed input, active
   markup, network and file references, hidden facts, expansion limits, timeouts,
   forged responses and cleanup. Prove confinement with the real parser
   container and preserve the existing PDF and text suites. Only then run
   a separately approved live import in a disposable, isolated test stack.
   Verify immutable capture, scoped provenance and reproducible extraction
   through the real import path with external AI and indexing disabled.
   Clean up test state and keep product HTML access closed.
3. **Step 7** proves exact citation replay, repeated text, supplementary Unicode,
   entities, block exclusions, cell boundaries, reprocessing, workspace
   isolation and deletion. Browser tests must show no source-driven navigation, requests
   or execution, including escaped markup displayed as text. Test direct
   original access too. Enable SEC HTML only after explicit scope and security
   approval, compatible storage and API migrations, and all gates pass.

The inert view sacrifices original layout and interactive features. The benefit
is a reproducible evidence surface with no need to run SEC-provided markup.
Selectolax adds native parsing code to the isolated processing path.

## References

The admission and display rules follow OWASP guidance on
[file validation](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)
and [safe text sinks](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html).
