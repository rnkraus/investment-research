# ADR-0025 — Map SEC HTML retrieval chunks to ordered source blocks

**Status** — Accepted for gated implementation in P3.1. [Block 8.14.1](../17-sec-edgar-implementation-plan.md#8141--local-html-archive-import)
enables local archive indexing and text search. [Block 8.14.2](../17-sec-edgar-implementation-plan.md#8142--local-sec-html-chat)
enables local M1.5 answers and citation replay under a separate opt-in.

## Context and alternatives

[M1](../11-m1-contracts.md) maps each chunk to one identical block.
In the [24-document experiment](../17-sec-edgar-implementation-plan.md#blocks-731733--offline-sec-chunk-layout-experiment),
44,527 of 50,219 eligible blocks contained fewer than 100 characters.
Embedding each block and expanding neighbors later would still index
39,723 individual table fragments. Joining text without recording membership
would make repeated quotations ambiguous. A separate SEC index would
duplicate search, eligibility and deletion logic.

## Decision for the first HTML profile

Use the shared chunk set and a versioned, ordered mapping for SEC HTML.
Keep the existing single-block path for PDFs and pasted text. Keep
`sec-html-blocks-v1` as the chunker. New HTML runs default to
`sec-html-2000-64-v4` unless local notice review is enabled (v6 for new runs). Existing v1, v2 and v3 runs retain their
original coverage and remain readable with a matching chunk set. Never relabel a previously captured run.
Use a new run for reprocessing. Reject unknown or mismatched profiles.

### Standard sections in v2

Classify the last 64 published blocks before packing. Exclude only identified
company descriptions, legal notices and contact details from lexical and
embedding input. Split at exclusions. Store the complete eligible extraction
as before. Never apply footer detection to an individual retrieval hit.
If no searchable blocks remain, publish no index. The versioned rules and
limitations are in the [SEC plan](../17-sec-edgar-implementation-plan.md#8142381426--standard-sections).

### Document-wide standard sections in v3

Classify the full ordered sequence of publishable SEC HTML blocks once at
publication. Write `section_v3` (null, `about`, `contact` or `disclaimer`)
on every entry of the immutable JSON block manifest in the same transaction.
The version belongs to the layout. Extraction bytes, offsets, digests and
parser admission rules stay unchanged. Reject mixed manifests. Use the same
labels for packing and bounded reading pages, including pages starting inside
a section. A label controls visibility and indexing only. It cannot confer
evidence eligibility. Keep all v2 packing barriers and original citations.

Legacy manifests lack the field and retain the bounded reader fallback.
The v1 index remains unfiltered. Replay v2 with its original footer rules.
Use explicit reprocessing for upgrades, never an in-place backfill.

### SEC release notices and footers in v4

Persist `section_v4` instead of `section_v3` for the new layout. It adds
`footer` to the existing categories. Reject mixed keys, unknown labels and
a layout mismatch. Use the same ordinals for search and the reader. A reader
can reveal collapsed text and must still show any cited passage. The original,
extraction order, text, digests and evidence coordinates remain immutable.

Check the entire paragraph before excluding any continuation. Only in a
corroborated legal notice, ignore isolated quoted glossary words with internal
punctuation and fixed references to anticipated future events or use of
proceeds when checking for projections. Never rewrite the paragraph. Preserve
tables, gaps, ambiguous text and forecast signals. Accept repeated company
names in an inline About heading with an immediate descriptive verb, and
explicitly labeled contact addresses. Require a complete copyright notice
or a page marker next to contact or rights material for a footer. An
intervening page number can also link two verified legal paragraphs.

These are English heuristics. Neither the presence of a heading nor the
absence of a forecast signal establishes that all subsequent content is
boilerplate. Keep older runs on their original rules until a separately
confirmed reprocessing succeeds.

### Opt-in local v5 notice review

The [9.2 evaluation](../17-sec-edgar-implementation-plan.md#92--evaluate-contextual-sec-boilerplate-classification)
reserves `sec-html-2000-64-v5` and `section_v5` for the
`sec-notice-meta-v2` GPT-6 Luna prompt and deterministic guard policy.
Until P3.6, a v5 About label is informational. Include those blocks in
search, chunking and the default reading view. Earlier layouts retain
their own behavior. The holdout uses a separate billing namespace.
Changing that policy, prompt or model requires a new profile. The local
notice overlay enables the profile on API and worker together. The worker
alone receives a dedicated restricted credential. The isolated parser
remains offline. Migration 0042 enforces a single processing-owned
`SEC_NOTICE_REVIEW` reservation per run, including failed attempts.
Reserve against the monthly budget before disclosure, disable provider
retries and preserve content if the reservation or classification fails.
On deletion detach the ledger owner and retain accounting. Disabling the
overlay leaves stored v5 decisions readable.

On validated published text only, find inline signals across all three
categories and collect one preceding and four following blocks without
crossing a withheld gap. Deduplicate and prioritize direct hits before
context, with 96 whole blocks and 48,000 serialized bytes at most. Issue
at most one optional request. Keep content on missing or invalid responses,
including duplicate, missing or foreign IDs. Retain tables, continued
paragraphs, protected forecast signals and all text if nothing would remain.
Only deterministic v4 footer labels survive independently of the model.
Store the final ordinal labels with the extraction. Recheck source identity
and ownership after the external step. Never call a model on reader or
chunk replay. Do not infer labels for a missing snapshot.

### Step 10 — Local v6 notice review

Bind new opt-in runs to `sec-html-2000-64-v6`, `section_v6` and policy
`sec-notice-meta-v3`. Keep the v2 prompt, model, one-call reservation,
About treatment and v5 safeguards. Budget the actual UTF-8 envelope, including
issuer metadata, block types, escaped text and separators. Admit direct hits
before neighbors. Skip whole blocks that do not fit. No second request.

A contact proposal requires a full-line contact heading, email address or
explicit phone format. Context alone, a bare number and sentences mentioning
a contact function remain searchable. This prioritizes retention over removing
unmarked names or phone numbers. Old v5 snapshots replay with their original
key. Unstaged v5 runs use the deterministic footer fallback without calling
the new policy. A disabled overlay cannot downgrade reviewed layouts during
an upgrade. The historical v5 pilot does not establish v6 accuracy.

### Packing

Consume the verified segments from block 7.2 in order. Never cross a
segment, version, run, heading start, table boundary or table identity.
A heading starts a group and may share it with following narrative.
List items follow paragraph rules. Do not infer headings from typography.

- Greedily pack complete blocks up to 2,000 Unicode code points including
  separators and at most 64 blocks. A longer block stands alone, up to the
  parser limit of 4,000. No overlap, truncation or minimum-size padding.
- Treat consecutive physical cells of one row as a packing unit. If a row
  does not fit, start a new chunk. If it exceeds either limit alone, split
  greedily between blocks. Preserve cell coordinates and fragment identity.
  Keep a row split explicit in the mapping via the same table and row
  coordinates on adjacent chunk boundaries. Never infer units or periods.
- Insert one LF between narrative blocks or rows, one space before a
  continuation (including v3.8 list items and same-cell continuations)
  and one tab between other table fragments in a row.
  All separators are derived, including those between fragments of one cell.
  Never reconstruct missing cells, repeat headers or add metadata to this text.
- The measured profile produces 3,773 chunks with no within-row breaks.
  A cap of 32 adds 579 chunks. Removing the cap allows 254 blocks per hit.
  A 2,400 target saves another 283 chunks at cap 64 but combines more text.
  The chosen midpoint is a starting point for retrieval evaluation. These
  measurements establish neither search accuracy nor provider cost.

### Storage and publication

Store one `chunk_source_ranges` row per whole block, including singleton
HTML chunks. Record workspace, version, processing run, chunk set, chunk,
zero-based member ordinal, block ID and half-open chunk start/end in Unicode
code points. The source interval is always the entire block. Do not store
redundant block offsets or a second copy of the source text. Partial-block
mapping would require another profile.

Use composite foreign keys to bind each range to its exact scoped chunk
and block. Enforce unique member positions per chunk, unique block membership
per set, ordinals 0–63 and nonempty bounded ranges. Keep the existing required
`chunks.structure_block_id` as the first member for compatibility. It alone
cannot identify the evidence. Never fall back to the M1 reader on missing
HTML mappings. Legacy chunks require no range backfill.

Before publishing, reconstruct every chunk from the immutable extraction
manifest and check IDs, hashes, order, exact coverage, offsets, separators,
first member and limits. Each eligible block occurs once per set and no
withheld block participates. Recheck source eligibility, processing ownership
and deletion fences in the commit transaction. Reuse staged blocks. Publish
the set, chunks, mappings and ready transition atomically. A retry recognizes
the committed set or retries the entire rolled-back write. Never expose a
partially mapped set. Purge mappings with their chunks before removing blocks.
Refuse a downgrade that would leave a multi-block profile without its mapping.

### Retrieval and evidence

Rank and deduplicate by chunk. After canonical eligibility checks, resolve
all selected mappings in a bounded batch. Keep existing chunk, character,
source-unit and provider limits. A chunk with 64 members is one candidate,
not 64 new candidate slots. If necessary select fewer complete candidates
and report reduced coverage. Resolve the seven observed continuation breaks
through optional separately eligible adjacent context within the same
segment, subject to the same budget. Never join evidence across the break.

The M1.5 catalog uses `sec-html-citable-v1` for HTML handles. Extend the
existing key with candidate ID and member ordinal for HTML only.
Bind each server-issued unit ID to one canonical block and its local range.
Validate the whole mapping and exact block slice before accepting a quote.
A range touching a separator or two blocks is invalid. Claims requiring
multiple passages need distinct references. Keep the strict M1 equality
check on the legacy path. Neither a shared row nor a shared chunk proves
a financial relationship. [ADR-0032](0032-assign-sec-table-values.md) assigns row, column and unit
to a value only where the table structure is certain.
[ADR-0033](0033-show-period-line-of-sec-paragraphs.md) adds the line above a paragraph that names its
period, also from another chunk.

For example, blocks `Alpha` and `Beta` produce `Alpha\nBeta` with ranges
[0, 5) and [6, 10). Chunk range [6, 10) resolves to [0, 4) in the second
block. Reject [4, 7). Persist the block-relative span for replay under
[ADR-0020](0020-retained-answer-historical-source-access.md), independently
of later chunk sets.

### Rollout

Verify the [implementation gates](../17-sec-edgar-implementation-plan.md#block-734--chunk-mapping-decision)
before enabling any new path. Keep [ADR-0024](0024-sec-html-isolation.md)
in force, including inert display, omitted content and explicit product approval.

## P3.1A.11 — Offline PDF replacement

The approved offline trial extends ordered membership to PDFs using
`shared-blocks-preview-v2`. Pasted text and all existing single-block runs keep
their previous contract. Production continues to use the M1 PDF target.
Only synthetic tests supply both the admission switch and the worker callback.
A.13 requires separate quality acceptance and product authorization.

The free preview reads one active, searchable PDF from the current workspace.
It shows the unchanged embedding configuration, counts and conservative cost.
Confirmation binds a request ID to the version, predecessor and layout. The
server recomputes the quote under the document lock, checks the embedding
configuration, price and available budget, then inserts the replacement run
and outbox event together. A replay returns the same run. A competing update
cannot create a second pending candidate. Deletion or loss of access prevents replay.

Copy immutable page blocks under fresh IDs. Pack consecutive blocks only on
the same physical page and record every range, including singletons. A newline
separates adjacent PDF blocks. A quote must fit entirely inside one member.
The mixed reader checks page, text, order and offsets before citation replay.
Do not reparse the original or reuse vector IDs across processing runs.

The budget ledger reserves each provider attempt. The estimate covers one
indexing pass including the existing per-batch provider retries. An expired
indexing lease or exhausted provider retries require a new confirmation before
another paid pass. Keep the candidate inactive until every vector is visible.
Under the same lease recheck the original checksum, layout, current document
and predecessor, then switch the active sets and searchable state atomically.
Retain previous blocks for historical citations and failed runs for purge.

## P3.1A.12 — Offline PDF batches

Apply the A.11 switch independently to each explicitly selected PDF. Cap one
request at 20 distinct versions to bound the number of layouts read and
documents locked per transaction. Preview a consistent snapshot with one
monthly balance. Sum the per-document estimates after rounding each provider
batch. The estimate includes retries and excludes vector database fees.
Preview and confirmation reserve no funds. Each paid attempt still requires
its own budget reservation.

Bind confirmation to the ordered versions, active runs, target configurations
and quoted prices. Lock the workspace and documents in a stable order and
recompute the quote. Reject the entire selection on conflict or insufficient
remaining budget. Commit membership, candidates and outbox events atomically.
A repeated request with the same payload reads progress. Reject changed
payloads under the same request ID. Each worker promotes only its own verified
replacement. Failure leaves that PDF's prior search and citations available.

Reuse immutable page text for layout changes. For an embedding-only change,
require the existing shared layout and lexical configuration to match, and
allow only a trusted historical embedding and dense index pair. Both versions
must differ from the destination. Verify the saved chunk boundaries, text and
source ranges, then remap the same ranges to fresh block IDs. Never repack or
mix vector spaces. A reranker or prompt change alone creates no embedding work.

Keep submission and worker execution disabled in the product through A.12.
The historical pair list defaults to empty. Only offline fixtures enable
these paths. A.13 requires separate quality checks and explicit activation.

## P3.1A.13 — PDF citation context

Keep transcript turns on their verified original blocks. For generation,
shift each turn by its member's start in the joined candidate. Reject turns
crossing a member boundary. For support validation, select the cited block
by ID and use the original turn offsets. Two blocks can have identical local
offsets and different speakers.

For a verified single-page PDF candidate, check every member for numeric
table rows until the first match. Apply the existing bounded page-level
unit lookup even when the candidate starts with a heading. Retain the
ambiguity checks and attach the unit during validation only to a qualifying
numeric quote. Page units and transcript context remain supporting metadata.
A citation still resolves to an exact span in one original block.

The [acceptance comparison](../../eval/pdf-shared-ranking.md#a13--pdf-only-acceptance)
keeps the existing profile active. Resolve regressions from the paired
answer check and obtain separate owner authorization before activation.

### A.13.1–4 clarification

Make physical page boundaries and document-version scope explicit in the
generation input. Check table labels against their own page and table.
Prefer an unambiguous narrative passage where possible. These instructions
guide model judgment. The exact-span check alone cannot establish column
alignment. A signed delta computed from a proposed statement can assist
arithmetic review only. Both endpoints still require independent evidence.
These changes preserve all source anchors and require no new embeddings.
