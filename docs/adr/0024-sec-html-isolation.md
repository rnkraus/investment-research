# ADR-0024 — Isolate SEC HTML and cite an inert source view

**Status:** Proposed for P3.1 Steps 5–7. Block 5.13.3 specifies the capture
policy for Step 6. Product HTML import remains disabled.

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

## Proposed decision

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
Use original coordinates for all parser mappings and citation replay.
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

### Evidence and display

- Extract a deterministic reading order from supported document content.
  Exclude scripts, styles, templates, embedded objects, hidden facts, XBRL
  headers, resources and other non-display data. Preserve displayed inline
  values without adding hidden duplicates or applying financial transformations.
  Define decoding, whitespace, entity, visibility and continuation rules with
  fixtures. Reject unsupported or ambiguous visibility and table mappings
  instead of guessing. Financial normalization belongs to P3.4.
- Persist an immutable ordered block representation for each parsed version
  and run. Introduce a discriminated `HTML_BLOCK` locator with no page number.
  Bind it to the exact document version, processing run and block ID. Retain
  source byte ranges for contributing tokens and the versioned transformation
  mapping so replay against the original can reproduce the block. Byte ranges
  are provenance only. Preserve [ADR-0009](./0009-stable-source-anchors.md)
  half-open Unicode code-point offsets relative to the stored block for evidence.
  Require `exact_text == block.text[start:end]`. Never locate citations by
  searching for the first matching string or reparsing a live SEC page.
- Keep table identity, row, column, spans, applicable header references and
  units tied to source blocks. Include relevant headers and period context in
  the viewer. Cite their own spans when needed to support a claim. Never
  concatenate inferred labels into an alleged verbatim quote.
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
   entities, merged cells, periods, units, reprocessing, workspace isolation
   and deletion. Browser tests must show no source-driven navigation, requests
   or execution, including escaped markup displayed as text. Test direct
   original access too. Enable SEC HTML only after explicit scope and security
   approval, compatible storage and API migrations, and all gates pass.

The inert view sacrifices original layout and interactive features. The benefit
is a reproducible evidence surface with no need to run SEC-provided markup.
No library, dependency or parser implementation is selected here.

## References

The admission and display rules follow OWASP guidance on
[file validation](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)
and [safe text sinks](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html).
