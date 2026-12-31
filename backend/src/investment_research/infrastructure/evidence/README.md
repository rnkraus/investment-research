# Evidence Infrastructure

This package contains technical adapters used by the Evidence module's application-owned ports.
The adapters provide canonical source state and bounded statement-support decisions; they do not
persist, authorize, or publish generated answer content.

## Contents

| File               | Responsibility                                                             |
| ------------------ | -------------------------------------------------------------------------- |
| `__init__.py`      | Identifies the evidence-adapter package without exporting implementations. |
| `cited_images.py` | Checks and reads the stored page image behind text that was read from an image. |
| `deterministic.py` | Implements the explicit synthetic M0.0 statement-to-evidence support rule. |
| `openai.py`        | Implements bounded individual and batched OpenAI statement checks.       |
| `postgresql.py`    | Reloads scoped candidate sources and already-persisted citation sources.   |

## Canonical reload

```mermaid
flowchart LR
    REF[Proposed candidate ID] --> READER[PostgresCanonicalEvidenceSourceReader]
    CTX[Trusted WorkspaceContext] --> READER
    READER --> RC[RetrievalCandidate and Run]
    READER --> CHUNK[Chunk, ChunkSet, and ProcessingRun]
    READER --> BLOCK[StructureBlock]
    READER --> DOC[DocumentVersion and Document]
    RC --> SNAPSHOT[CanonicalEvidenceSource]
    CHUNK --> SNAPSHOT
    BLOCK --> SNAPSHOT
    DOC --> SNAPSHOT
    SNAPSHOT --> VALIDATOR[Evidence application validator]
```

Every join includes the trusted `workspace_id`, and the query also requires the caller-provided
retrieval-run and candidate identifiers to match one stored relationship. Unknown identifiers,
identifiers from another run, and inaccessible workspace data all produce the same `None` result.
The reader returns canonical facts rather than deciding whether they pass current validation rules.

The M1.5 source-ID API and the standalone `document_attribution` profile enable an additional
bounded opening-block read. It filters by the same trusted workspace, document version, and
processing-run identifiers as the candidate and reads the first three PDF blocks in ordinal order.
It preserves page-one prefixes and can also use one complete issuer disclosure sentence from
page two when both pages are present in that read. The sentence can be a forward-looking
disclaimer or a non-GAAP disclosure referring to the report or its appendix. Other sources and PDFs
without a parsed page one use the first block only. The joined ranges and separators fit within
800 Unicode code points. Each range retains its own original block and offsets through the final
validation replay.
The legacy exact-quote reader skips the additional query. Initial answer validation and final
persistence use the same context policy, so a changed range invalidates the recorded judgment.

For documents categorized as transcripts, source-ID generation and contextual validation use the
same reader to obtain speaker turns from up to 512 canonical blocks and 250,000 characters in the
selected processing run. The reader parses each version and run once per read scope. An answer
quote receives speaker and question context only when its whole range belongs to that answer
turn. A question turn provides topic context. Exact answer quotes remain the factual evidence.
Validation includes the turn context in its replay identity.

This cross-module physical read belongs in infrastructure because it must join mappings owned by
Search, Processing, and Documents. Business modules continue to avoid importing another module's
`persistence.py`.

## Citation reload

```mermaid
flowchart LR
    ID[Evidence span ID] --> READER[PostgresCanonicalEvidenceSpanReader]
    CTX[Trusted WorkspaceContext] --> READER
    READER --> SPAN[EvidenceSpan]
    SPAN --> VERSION[DocumentVersion]
    VERSION --> DOCUMENT[Document state and current version]
    SPAN --> EXISTS[Validated statement in streamed answer exists]
    DOCUMENT --> SNAPSHOT[CanonicalEvidenceSpanSource]
    EXISTS --> SNAPSHOT
    SNAPSHOT --> SERVICE[Evidence application service]
```

The citation reader filters the main query by the trusted workspace and uses a correlated `EXISTS`
query to establish whether the span participates in a validated statement whose answer reached the
`STREAMED` state. It returns the boolean and current document facts to the application service; it
does not make the authorization decision itself. A short-lived read unit of work owns the SQLAlchemy
session and never commits.

## Statement-support evaluators

The deterministic evaluator accepts only explicitly configured statement and exact-evidence pairs.
It remains useful for the frozen local fixture and deterministic tests.

The M1 OpenAI adapter independently evaluates one complete statement against one or two exact
canonical evidence texts. Its input is limited to 24,000 code points, and its strict response schema
contains only `supported: bool`. The request uses the independently selected `gpt-6.2-sol`,
`gpt-6.1-terra`, or `gpt-6-luna` model with low reasoning, a
30-second timeout, provider storage disabled, no tools, no background execution, and SDK retries
disabled. Its prompt, adapter, and configuration versions are separate from answer generation.
The legacy `gpt-5.6-luna` ID remains available for explicitly pinned runs.

```mermaid
flowchart LR
    STATEMENT[Generated complete statement] --> INPUT[Bounded StatementSupportInput]
    EVIDENCE[Exact canonical evidence text] --> INPUT
    INPUT --> ADAPTER[StatementSupportEvaluator adapter]
    ADAPTER --> DECISION[StatementSupportDecision]
    DECISION --> VALIDATOR[EvidenceValidator]
    CANONICAL[Workspace, version, time, retrieval, and exact-span checks] --> VALIDATOR
    VALIDATOR --> OUTPUT[Accept aggregate or fail closed]
```

The evaluator is independent from the answer generator, so a generator cannot approve its own
output. A positive provider decision cannot authorize a citation, document, workspace, range, or
answer. The application-owned `EvidenceValidator` combines the decision with all canonical checks
and releases content only when the complete aggregate passes.

The M1.5 source-ID API uses `evaluate_contextual_batch` for all eligible statements in one
request, with their own exact quotes and document context. It requires one judgment and
bounded reason per submitted ordinal. Missing, repeated, or unexpected ordinals invalidate
the batch. The same-document context can identify the company, report, or date. The v13 checker also receives
the canonical archive title for the cited version when available. It can identify a
named document, including the company label, reporting period and document type.
It cannot establish authorship, publication date or factual claims. Conflicts and
ambiguous attribution still require rejection. A speaker name is only required
for claims about a specific speaker, and ambiguous pronouns still need evidence. Each other
factual detail requires exact quoted support. Standalone M1.5 evaluation retains individual
`attribution` and `document_attribution` options.

The v14 batch validation profile includes physical PDF page numbers with the quotes.
The checker must reject unclear column alignment, conflicting reporting bases and ambiguous
chart labels. For a single `from $X million ... to $Y million` pair with matching scales,
`claim_arithmetic` provides the signed decimal result of Y minus X. Supported scales are
thousand, million, billion and trillion. This hint comes from the claim. The checker must
separately establish both values, periods, metric and units from the cited passages.

With the option `table_headings`, on by default, a quote can carry `continued_table`. It names the cited
block with the column labels on an earlier page and lists the text lines between them and the row, also
if the quote contains them. `columns` names
the columns from left to right, and `unclear_rows` lists rows with more or fewer values than columns.
Only then does the checker get rules that allow labels from another page. It must reject the claim if
the columns do not fit, the value stands in an unclear row or another table starts in between.
`assigned_values` pairs the values of quoted rows that share a number with
the statement with their columns, so the checker need not count. It is no evidence.

With `checked_columns`, the printed positions on both pages agree. The checker then gets other rules:
it takes the column from `assigned_values`, looks for another table only in these lines
and may use `unit`, the
cited unit at the head of the same table. Without it, the labels supply no unit. A quote with rows
can also carry `labels_below`, the positions of cited column labels that stand after these rows in the
document. They never apply to the rows. The validation and accounting versions get the suffix
`-table-pairs-v8` while the option is on.

If a claim cites several quotes of one original block with at most 300 characters between them, the
later quote carries `preceding_quote` with the original text in between. Only then does the checker
get rules for it. The text shows who is speaking and what a reference points to. It is no evidence.

The checker rejects a written-out metric with several meanings, such as ARR, unless the evidence
states that meaning. The bare abbreviation passes.

For recognized observation-date questions, the API also supplies the original bounded question.
Document-support prompt v2 rejects a merely related historical value as an answer to another
observation date. The question is untrusted data and supplies no evidence. Other explicitly
requested subparts can retain their own supported dates. The question is included in cost
reservation and in the recorded-input identity used during the final canonical recheck.
[M1.5 batch contract](../../../../../docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)

`openai.py` never loads credentials itself. `ApiSettings` supplies the API-role generation
credential, and the API composition root selects this evaluator only together with the complete M1
query and generation provider configuration. The container owns and closes its client separately
from the answer generator. Without that configuration, the deterministic evaluator remains active.
Provider failures are classified into application-owned categories before they reach the API, and
normal CI performs no provider network calls.
