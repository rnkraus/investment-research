# Evidence

This module owns exact source spans, statement-to-source relationships, and immutable server-side validation records. It decides whether proposed answer content is eligible for canonical storage and later output; it does not generate prose or own documents, chunks, retrieval runs, or answers.

## Contents

| File             | Responsibility                                                                     |
| ---------------- | ---------------------------------------------------------------------------------- |
| `application.py` | Revalidates generated claims and authorizes later citation resolution.             |
| `contracts.py`   | Defines canonical source snapshots, validation decisions, and resolved spans.      |
| `domain.py`      | Defines exact spans, relationships, validation rules, hashes, and invariants.      |
| `ports.py`       | Defines canonical source, citation-read, statement-support, and persistence ports. |
| `support_context.py` | Builds bounded, source-separated original attribution context for M1.5 support checks. |
| `page_view.py` | Authorizes, queues and renders disposable marked PDF pages. Off by default, never evidence. Also shows the stored image behind a citation read from an image. |
| `persistence.py` | Maps three PostgreSQL tables and implements workspace-scoped repository behavior.  |

## Evidence chain

```mermaid
flowchart LR
    AS[AnswerStatement<br/>owned by Research] --> SE[StatementEvidence]
    SE --> ES[EvidenceSpan]
    ES --> SB[StructureBlock<br/>owned by Processing]
    SB --> DV[DocumentVersion<br/>owned by Documents]
    DV --> OA[OriginalArtifact]
```

`StatementEvidence` records whether a source span `SUPPORTS` or `CONFLICTS` with a statement and preserves display order. Every canonical M0.0 answer statement requires at least one supporting relationship. Conflicting spans remain attached and attributable rather than being hidden.

The composite span-to-block foreign key includes workspace, document version, and structure-block identifiers. PostgreSQL therefore rejects a span connected to a block from another workspace or document version.

## Exact span identity

```text
StructureBlock text
       ↓ select [start_character:end_character]
EvidenceSpan.exact_text
       ↓ UTF-8 SHA-256
EvidenceSpan.text_sha256
```

Offsets are relative to the referenced structure block. A valid span has ordered offsets, matching character length, visible exact text, and the correct SHA-256 hash. Step 7 reloads the canonical block and verifies that slicing it at those offsets produces exactly the proposed text before the range becomes a validated reference.

Each span also copies the block's immutable source locator so a citation can return to the original
without depending on a chunk. A `PDF_PAGE` span requires a physical page number and has no absolute
source offsets. A `TEXT_PASSAGE` span has no page number and carries the absolute start and end
characters in the plain-text original. Domain validation and PostgreSQL constraints reject mixed
shapes such as a text passage with an invented page number.

A `PDF_IMAGE_REGION` span has the shape of a `PDF_PAGE` span, but its text is a machine reading of
an image. It is eligible only if the run recorded the switch, the reading and its page image exist
and the searched text layer of the same document is active. It is proposed and off by default, see
[ADR-0029](../../../../../docs/adr/0029-ocr-for-images-in-pdfs.md#labeled-evidence).

```mermaid
flowchart LR
    RANGE[Block-relative evidence range] --> SPAN[EvidenceSpan]
    PDF[PDF_PAGE<br/>physical page] --> SPAN
    TEXT[TEXT_PASSAGE<br/>absolute source range] --> SPAN
    SPAN --> ORIGINAL[Exact location in immutable original]
```

The canonical span identity is its workspace, document version, structure block, and character
range. Repeated answers therefore reuse one persisted `EvidenceSpan` while creating their own
`StatementEvidence` relationships:

```mermaid
flowchart LR
    PROPOSED[Validated proposed span] --> UPSERT[Insert by canonical source location]
    UPSERT -->|new location| CREATED[Store new EvidenceSpan]
    UPSERT -->|existing location| REUSE[Load existing EvidenceSpan]
    CREATED --> VERIFY[Verify source locator, exact text, and hash]
    REUSE --> VERIFY
    VERIFY --> LINK[Link the current AnswerStatement]
```

The PostgreSQL insert is conflict-safe, so concurrent answers do not rely on an unsafe
read-before-write sequence. An existing location is never reused when its source locator, exact
text, or hash differs from the validated proposal.

## Validation records

```mermaid
flowchart TD
    INPUT[Typed generated result] --> WS[Workspace scope]
    WS --> AV[Active document version]
    AV --> TIME[Temporal eligibility]
    TIME --> RC[Retrieval candidate eligibility]
    RC --> SPAN[Exact source span and hash]
    SPAN --> SUPPORT[Statement support]
    SUPPORT --> COVERAGE[Answer coverage]
    COVERAGE -->|all required rules pass| ACCEPT[Canonical answer output]
    WS -->|fail| REJECT[Reject or report insufficient]
    AV -->|fail| REJECT
    TIME -->|fail| REJECT
    RC -->|fail| REJECT
    SPAN -->|fail| REJECT
    SUPPORT -->|fail| REJECT
    COVERAGE -->|fail| REJECT
```

`StatementSupportEvaluator` returns an application-owned `StatementSupportResult`: the typed
support decision plus content-free provider usage. It cannot authorize a source, document version,
workspace, or citation range; those decisions remain with the surrounding canonical checks.

The M1.5 support profiles use `ContextualStatementSupportEvaluator`:

- `attribution` pairs each exact citation with a bounded prefix of its own original block.
- `document_attribution` pairs it with bounded opening prefixes from the same canonical workspace,
  document version, and processing run, even when the quote is on another page. PDF cover context
  can include up to three page-one blocks within the existing 800-code-point limit.

The prefixes are untrusted original text from the same document version. They may identify the
reporting company, report, or date. All other factual support, including individual speaker
attribution, must come from exact citations.
The default M1.5 API submits eligible statements together using `document_attribution`. Each
statement receives its own judgment and reason. The retained M1 evaluator checks exact quotes
individually, and the standalone M1.5 evaluator offers individual contextual checks.
[M1.5 batch contract](../../../../../docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)

Research obtains a detached canonical snapshot, evaluates outside the answer transaction, and
counts the complete contextual input in the provider reservation. It rebuilds context from fresh
canonical sources before persistence. A recorded decision can be reused only for the identical
statement, references, context text, ranges, identities, and policy. Changed context fails closed
without another provider call inside the transaction. Context does not create additional spans
or broaden the stored citation.

Each `AnswerValidation` stores the rule, target answer and optional statement, pass/fail result, safe reason, configuration version, and validation time. Failed rules require a reason. Partial unique indexes allow one result per answer-level rule and one result per statement-level rule.

## Retrieval-candidate eligibility

| Retrieval mode | Eligible origin       | Required processing state | Additional proof                                      |
| -------------- | --------------------- | ------------------------- | ----------------------------------------------------- |
| `LEXICAL`      | `LEXICAL`             | `LEXICAL_READY`           | Active chunk set and matching lexical configuration   |
| `DUAL_LANE`    | `LEXICAL` or `DENSE`  | `SEARCHABLE`              | Selected context rank and matching index configuration |

```mermaid
flowchart TD
    SOURCE[Canonical candidate source] --> MODE{Retrieval mode}
    MODE -->|LEXICAL| M0[Require lexical origin<br/>and LEXICAL_READY]
    MODE -->|DUAL_LANE| M1[Require lexical or dense origin<br/>and SEARCHABLE]
    M1 --> SELECTED[Require persisted selection_rank]
    M0 --> COMMON[Verify active chunk set<br/>and lexical version]
    SELECTED --> VERSIONS[Verify lexical, embedding,<br/>and dense-index versions]
    VERSIONS --> COMMON
    COMMON --> ELIGIBLE[Candidate may be validated as evidence]
```

M1 generation may cite only candidates chosen for its bounded context. A dense hit is never trusted
because it came from the vector provider: PostgreSQL must resolve its candidate, chunk, active
document version, processing run, selection rank, and exact configuration snapshots. Unknown,
foreign, unselected, stale, or configuration-mismatched candidates fail the same canonical
eligibility rule.

## Transaction and dependency boundary

```mermaid
flowchart LR
    RESEARCH[Research application service] --> CONTRACT[Evidence application contract]
    CONTRACT --> VALIDATOR[Evidence validator]
    VALIDATOR --> DECISION[EvidenceValidationDecision]
    DECISION -->|accepted statements only| REPO[EvidenceRepository]
    DECISION -->|rejected findings only| REPO
    REPO --> SESSION[Caller-owned SQLAlchemy Session]
    SESSION -->|flush dependency roots| SESSION
    SESSION -->|commit complete aggregate<br/>or rollback all| PG[(PostgreSQL)]
```

Evidence exposes contracts that Research may call; Evidence never imports Research persistence or application code. Its SQLAlchemy mappings use identifier-based foreign keys to module-owned tables. Every repository query and write includes the trusted workspace boundary, and repositories never commit independently.

Step 7 now reloads the complete candidate source through a workspace-scoped port and applies
workspace, retrieval-candidate, active-version, temporal, exact-span, statement-support, and coverage
rules. A rejected decision contains no coverage or statements. During the final replay,
a mixed support result can produce a separate PARTIAL decision if the failed statement
ordinals match the snapshot and every other source check passes. The retained statements
and their findings are renumbered together before persistence. The Research application maps an
accepted decision to canonical statements, exact spans, supporting relationships, and immutable
validation records in one unit of work. Insufficient and rejected outcomes persist their terminal
answer and validation findings without creating usable statements or citations.

## Tables that continue from an earlier page

With the option `table_headings`, on by default, the canonical source reader looks for the column labels
of a PDF row in the original blocks of the same processing run. It stores their position as a
`PdfTablePair`. The support context passes a pair on only if the same statement cites the row and
the complete labels. It then names the block with the labels and adds the text lines between
them and the row, also those inside the quote, up to 1,500 characters. It also adds the names of
the columns and the values assigned to them. Without
a completely cited row with assigned values, the quote gets no mark. The pair is a mark for the
check and never evidence.

If the blocks have printed positions (`value_edges`), the columns on both pages must stand below
each other. Otherwise there is no pair. There is also none if words above the row (`word_spans`) name
other columns. The positions then assign every value, also in rows with an
empty cell, and the mark carries `checked_columns`. Only such a mark can name the unit at the head of
the table, and only if the statement cites it.
The reader also returns the place of each PDF passage in its document. With it the support context
marks cited column labels that stand below a cited row. See step 3 of
[ADR-0030](../../../../../docs/adr/0030-finding-and-citing-pdf-tables.md).

## Citation resolution

```mermaid
flowchart LR
    ID[Evidence span ID] --> SERVICE[ResolveEvidenceSpanService]
    CTX[Trusted WorkspaceContext] --> SERVICE
    SERVICE --> PORT[CanonicalEvidenceSpanReader]
    PORT --> SOURCE[CanonicalEvidenceSpanSource]
    SOURCE --> ACTIVE{Active current version?}
    ACTIVE -->|no| HIDDEN[Unavailable]
    ACTIVE -->|yes| LINKED{Validated saved link or valid owner-bound temporary reference?}
    LINKED -->|no| HIDDEN
    LINKED -->|yes| RESULT[ResolvedEvidenceSpan]
```

`CanonicalEvidenceSpanSource` is a set of database facts, not an authorization result. The
application service fails closed unless the span belongs to the trusted workspace, its document is
active, its version is still current, and either a validated statement in a streamed answer
links to it or the caller presents a valid [incognito reference](../../../../../docs/04-security-and-operations.md#incognito-research).
Every failed condition raises the same application error, so callers cannot distinguish
an unknown identifier from inaccessible or stale evidence.

`ResolvedEvidenceSpan` contains the authorized domain span, its document identifier, and the title
and optional publication timestamp from that same immutable document version. Metadata is returned
only after the existing authorization and eligibility checks pass; no catalog lookup is needed.
An unknown publication date remains unknown rather than falling back to capture time. The
HTTP layer maps its immutable source locator to the discriminated `PDF_PAGE`, `PDF_IMAGE_REGION` or
`TEXT_PASSAGE` result and constructs `/sources/{evidence_span_id}` because URLs are a transport concern rather
than an Evidence domain value. It never exposes a storage URL or places exact source text in the
viewer URL.

The citation response includes display metadata when the authorized text matches its stored
block. Processing-run and block positions let the web client find consecutive excerpts.
Only whitespace between excerpts qualifies for grouping. Consecutive blocks qualify when the
excerpts reach both block boundaries within the same source location. The answer view combines
such excerpts into one card per statement and relationship, with links to each exact citation.
