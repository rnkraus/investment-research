# ADR-0027 — PDFium as the single production PDF library

**Status:** Accepted on 2026-12-31. PDFium reads all PDFs of the local application since that day. The owner
replaced gate 5 and accepted one known limit of gate 6, see [Acceptance gates](#acceptance-gates).
Saved citations opened after the archive was read again, see the
[result](../18-pdfium-activation-plan.md#result-of-block-5). pypdf stays installed for the way back.

## Context

Production extracts native PDF text with pypdf 7.4.2. P3.1B also needs page
rendering and character positions for OCR, chart evidence and visual citations.
pypdf does not render pages and its adapter returns no positions. Adding PDFium
only for those tasks would leave two production libraries reading the same
document, with a mapping between two text streams.

The [B.2 evaluation](../../eval/visual-evidence.md) compared both on 124 archived
PDFs. PDFium with layout v3 and 3,000-character blocks retained complete evidence
for 141 of 176 questions in hybrid retrieval. Current pypdf retained 144. PDFium
gained eight and lost eleven. This shows neither superiority nor equivalence.
A single-pass extractor has since reproduced the v3 words on all 1,995 pages.

## Decision drivers

- one text stream that shares coordinates with rendering, OCR and tables;
- exact amounts, signs, units and footnote separation;
- unchanged historical citations under [ADR-0009](./0009-stable-source-anchors.md);
- containment of untrusted PDFs under [ADR-0006](./0006-credential-free-parser-runtime.md);
- fewer production dependencies and parser rules to maintain.

## Options considered

1. **PDFium through pypdfium2 for text, positions and rendering.** Proposed. One
   library covers the planned native PDF work. It adds native C++ code.
2. **pypdf for text and PDFium for rendering and positions.** Fallback. It keeps
   the proven text path but needs a verified mapping between both streams.
3. **pypdf only.** Rejected because it cannot render pages.
4. **PyMuPDF.** Not selected because of its AGPL or commercial license.
5. **Poppler.** Not selected as the runtime. It remains a comparison tool.

## Decision

Make PDFium the target for all production PDF reading, subject to every gate.
After the rollback period pypdf remains a development dependency
for synthetic test PDFs. OCR, table interpretation and storage of positions as
evidence need their own decisions.

- **Boundary.** Keep the `DocumentParser` port and the isolated parser container.
  Load PDFium only in the per-document child process and serialize its calls.
- **Extractor.** Build text, spacing, hyphens and raised digits in one pass. Map
  each output character to its native character and box, or mark it as inserted.
  Preserve unresolved U+FFFE and never guess a character from vocabulary.
- **Versions.** Assign new parser and parser configuration versions. The parser cuts
  the blocks, and the chunker still maps each block to one chunk. PDFium and the
  3,000-character blocks were tested together, so one profile fixes both. Never
  relabel an existing run.
- **History.** Do not rewrite stored blocks, evidence spans or offsets.
  Reprocessing the immutable original creates a new run.

## Acceptance gates

Gates 1 to 4 except the service part of gate 2 have results in the
[evaluation](../../eval/visual-evidence.md#b22r-remaining-gates-before-a-parser-switch).
The inactive integration may precede the other gates, because gates 2, 6 and 7 need
it. Every gate had to pass before activation. On 2026-12-31 the owner changed two of them. Their
original text stays below:

- **Gate 5** is replaced by the goals of the [activation plan](../18-pdfium-activation-plan.md#6-final-check).
  With 111 of 173 text questions right on either path, no loss was seen. The original margin is not shown.
- **Gate 6** keeps its failed result. The remaining case is accepted as a known limit: a table without column
  names of its own that follows another table with the same number of columns. 7 of 24 invented cases passed.

1. **Dependency and security.** Pin pypdfium2 and its PDFium build. Review
   licenses, advisories, supported platforms and the update process.
2. **Failure behavior.** Damaged, encrypted, empty and oversized PDFs fail safely.
   A native crash, hang or memory exhaustion affects only its child process and
   ends in a safe terminal state after bounded retries. Measure the largest
   archived PDFs within the current parser limits.
3. **Extractor fidelity.** The single-pass extractor reproduces the layout v3 text
   on all 1,995 pages or explains each difference. Position checks cover rotated
   and cropped pages.
4. **Numbers.** All financial controls pass. Review numeric differences from pypdf
   against the rendered page. Accept no new confirmed error in a value, sign,
   unit or footnote. Known pypdf errors do not offset new ones.
5. **Retrieval.** Fix the extractor before one approved hybrid run on the 176
   questions and the 416 control questions, against current pypdf. The lower bound
   of the two-sided 95% interval for the paired difference in complete questions
   must be above −3 percentage points. Report both sets separately. The owner
   deferred the control questions on 2026-12-27. The margin, the deciding set and
   the date of the run are open owner decisions. Fix them before the run.
6. **Answers.** An approved, bounded sample through the production reranking and
   evidence checks shows no new unsupported numeric claim. **Failed** on 2026-12-30 because of
   the table pairs of ADR-0030, see the
   [final check](../../eval/visual-evidence.md#final-check-result).
7. **Citations.** Existing answers open the same stored passage and page after
   activation, reprocessing and rollback.

Failure of gate 1 or 2 stops production use of PDFium. Failure of gate 3, 4, 5, 6
or 7 selects option 2 for text unless a general fix passes the same gates. Do not
add rules for individual documents or questions.

## Rollout

The owner reduced the release age for pypdfium2 5.16.1 from seven to three days.
This exception covers no other version. The manifest has pinned it since
2026-12-29. The default profile for PDFs selects it since 2026-12-31. The parser isolation check now also parses,
surveys, renders and marks the synthetic PDF with the real library and rejects a
damaged one. It passed on 2026-12-29 and again on 2026-12-31 with `layout-v5`.
Since 2026-12-30 the catalog compares pasted text with its own profile, so a new
PDF profile does not mark it as outdated.

The [activation plan](../18-pdfium-activation-plan.md) lists the steps and the costs. Steps 1 and 2 are
done in the local application since 2026-12-31:

1. Change the default profile for new PDFs in one commit. There is no setting. Waiting
   runs keep the parser they recorded. Keep the previous image for rollback.
2. Reprocess existing PDFs in bounded batches under a separate budget. Promote
   each document only when its new index is complete. Keep the period with mixed
   block sizes short, since mixed retrieval was not evaluated.
3. Move pypdf to the development dependencies after the rollback period.

## Consequences

Text, positions and page images share one source, which simplifies highlighting,
OCR placement and table geometry. The project takes on native code, platform
builds and its own spacing rules. Security updates to PDFium become a recurring
task. Larger blocks more than halve the vector count but did not reduce median
context length. Retrieval may lose some single-passage questions.

Three archived PDFs lose ligatures such as "fi" in both libraries. This decision
does not fix them.

## Reconsideration triggers

Reconsider if pypdfium2 or its PDFium builds stop receiving timely security
updates, if isolation cannot contain native failures, if private or public uploads
change the threat model, or if a document pipeline such as Docling replaces native
extraction after its own evaluation.
