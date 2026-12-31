# Generation Infrastructure

This package contains answer-generation adapters that implement the Research module's
application-owned `AnswerGenerator` port. Generators may propose statements and source references,
but they cannot validate, persist, or publish them.

## Contents

| File                      | Responsibility                                                                          |
| ------------------------- | --------------------------------------------------------------------------------------- |
| `__init__.py`             | Identifies the generation-adapter package without exporting an implementation.          |
| `deterministic.py`        | Implements the bounded synthetic M0.0 fixture case without a model or network call.     |
| `openai.py`               | Implements the bounded M1 typed Responses API adapter behind the same application port. |
| `openai_citable_units.py` | Implements the opt-in M1.5 source-unit ID profile used by Research evaluation. Marks sources read from images and adds rules for them only then. |
| `openai_follow_up.py` | Implements the single-attempt Luna adapter for follow-up proposals. |

## Follow-up proposals

The API configures the adapter with the Luna client when query providers are configured
under `m1-5-citable-units`. Only explicitly opted-in chat submissions may call it.
Preview and history remain provider-free. The local resolver must first return `AMBIGUOUS_REFERENCE`
with an available scope. The adapter limits the latest search and new question to
512 characters each. It reserves 2,000 base input tokens including schema and framing, plus
a UTF-8 byte allowance for up to three historical turns. Historical reference aliases cannot
select current source units. Output is capped at 512 tokens.

The adapter returns reported usage even for a refusal, incomplete generation or invalid
proposal. Missing usage raises an error. A parsed proposal remains untrusted and cannot
authorize retrieval, select filters or supply evidence. The caller enforces the
[operation and accounting requirements](../../../../scripts/README.md#follow-up-experiment-baseline)
and passes the result through [research validation](../../modules/research/README.md#follow-up-rewrite-validation)
with a fresh local resolution.

## Trust boundary

```mermaid
flowchart LR
    APP[Research application] --> PORT[AnswerGenerator port]
    FIXTURE[Deterministic fixture adapter] -. implements .-> PORT
    OPENAI[Bounded OpenAI adapter] -. implements .-> PORT
    SOURCES[Ordered retrieval sources] --> PORT
    PORT --> PROPOSAL[Unvalidated generated answer]
    PROPOSAL --> VALIDATOR[Server-side evidence validator]
    VALIDATOR -->|accepted only| OUTPUT[Persisted and publishable answer]
```

Pydantic validation makes the generator result schema-valid: fields have bounded types, evidence
offsets have the proposed text's length, and insufficient coverage contains no statements. It does
not make the result evidence-valid. The later validator must reload canonical records and prove the
workspace, active document version, retrieval-candidate membership, exact text and hash, statement
support, and answer coverage before persistence or output.

## M0.0 deterministic adapter

`DeterministicFixtureAnswerGenerator` recognizes one configured synthetic acceptance question. It
returns the configured statement only when the configured evidence text occurs exactly in an
ordered retrieval source. The proposed citation retains the selected candidate identifier and the
exact range within that source. An unknown question or missing passage returns explicit
`INSUFFICIENT` coverage with no statements.

`M0_0_FIXTURE_ANSWER_CASE` is the typed runtime configuration for the one answerable proof case, and
`M0_0_INSUFFICIENT_MESSAGE` is the application-owned safe fallback text. Their values mirror
[`fixtures/m0_0/manifest.yaml`](../../../../../fixtures/m0_0/manifest.yaml), which remains the
fixture and acceptance specification. M0.0 does not add a runtime YAML dependency merely to build
the deterministic adapter; the final acceptance suite is responsible for detecting manifest drift.

This adapter is deliberately M0.0-only. A later approved AI-provider adapter may replace it behind
the same port, while deterministic tests and server-side evidence validation remain.

## M1 OpenAI adapter

`OpenAIAnswerGenerator` makes one foreground, retry-free Responses API call with
the selected `gpt-6.2-sol`, `gpt-6.1-terra`, or `gpt-6-luna` model, low reasoning, `store=false`, no tools,
strict structured output, a 60-second
operation timeout, and at most 2,000 output tokens. Its application contract admits no more than
eight selected sources, 24,000 combined source characters, eight statements, and two evidence
references per statement.
The legacy `gpt-5.6-luna` ID remains available for explicitly pinned runs.

```mermaid
flowchart LR
    INPUT[Bounded AnswerGenerationInput] --> ALLOWLIST[Request ID, question,<br/>candidate ID, source text]
    ALLOWLIST --> API[OpenAI Responses API<br/>no tools, no storage]
    API --> SCHEMA[Strict provider schema<br/>candidate ID + exact text]
    SCHEMA --> RANGE[Resolve one unique substring<br/>to a half-open range]
    RANGE --> PROPOSAL[UnvalidatedGeneratedAnswer]
    PROPOSAL --> CANONICAL[Canonical evidence validation]
```

The serialized provider payload omits document, version, chunk, and structure-block identifiers
because the model needs only the candidate identifier that it may cite. Instructions explicitly
treat the question and source text as untrusted data and forbid general-knowledge completion.
The model does not count source characters. The adapter derives offsets only for an exact substring
that occurs once in the cited selected source; missing, repeated, or foreign references fail closed.
The application's later canonical evidence validation remains mandatory.
Provider connection, configuration, schema, incomplete-output, and refusal failures become safe
application-owned errors without preserving provider messages as public details.
Failures also emit a bounded `answer_generation.provider_failed.<model>.<reason>` event in the API
log. Its reason is an application-owned code such as `output_limit` or
`quote_not_found`; prompts, source text, provider messages, and raw responses are omitted.

The adapter never selects credentials by itself. `ApiSettings` loads the API-role generation
credential, and the API composition root selects this adapter only when the complete M1 query and
generation provider configuration is present. It then owns and closes the adapter for the process
lifetime. When that configuration is absent, the deterministic fixture adapter remains selected.
Normal CI therefore performs no provider network calls; a separate explicit live-provider smoke
check owns any real-provider verification.

<a id="standalone-m15-source-unit-id-adapter"></a>

## M1.5 source-unit ID adapter

`OpenAICitableUnitAnswerGenerator` reuses `OpenAIAnswerGenerator`'s bounded request, token-usage
validation, safe failure mapping, and explicitly injected local-output callbacks. Its prompt,
schema, and evidence resolution are separate extension points; M1's exact-substring behavior and
version identifiers remain unchanged. The evaluation runner can select this profile explicitly
with `--answer-policy citable_units`. The provider-backed local API uses this adapter by default
through its source-ID research profile.
The [Step 2 contract](../../../../../docs/13-m1-5-rag-quality-plan.md#step-2-contract--citable-units-v1)
governs comparison and adoption.

The adapter requires `CitableAnswerGenerationInput`, whose trusted workspace, request, ordered
sources, and canonical catalog must agree. It revalidates that input before requesting generation.
The v4 provider input pairs each offered short handle (`id`, such as `u1` or `u2`) directly with its
exact unit text, in original source and range order. Character offsets remain server-side.
`before` on each unit and `after` on each source preserve the original boundary whitespace.
These compact field names reduce repeated input metadata within the existing reservation. Concatenating the
separators and unit texts reproduces the complete block without a second full-text copy. Those
separators are not citable units. This removes the need for the model to associate offsets with
passages, but does not prove that its selected passage supports its claim. The strict provider
schema defines the current request's short handles once in a shared `SourceUnitId` enum. Each
statement selects up to the configured evidence limit, never quote text, offsets, or candidate identifiers.
The limit defaults to five and can range from one to ten. Server-side membership
and duplicate checks remain independent of schema compliance. Handles are assigned in catalog
order and mapped back to the existing request-scoped UUIDs before exact-range resolution. The same
handle may mean a different unit in another request; no shared alias state or global lookup exists.

```mermaid
flowchart LR
    INPUT[Scoped canonical catalog and question] --> PREFLIGHT[Validate scope and input reservation]
    PREFLIGHT --> INPUT_V4[Short handles paired with exact original unit text]
    INPUT_V4 --> MODEL[One bounded Responses call]
    MODEL --> IDS[Statements with source-unit IDs]
    IDS --> MAP[Map current-request handles to internal UUIDs]
    MAP --> RESOLVE[Resolve exact catalog ranges and text]
    RESOLVE --> PROPOSAL[Existing unvalidated answer contract]
    PROPOSAL --> VALIDATE[Mandatory canonical and support validation]
```

Catalog preparation admits at most 256 units. Preflight measures UTF-8 bytes for the serialized
metadata, prompt, and schema, reserving 512 additional units each for SDK schema expansion and
request framing. The [live configuration](../../../../../config/README.md) reserves 18,000 units
for this overhead. Explicitly constructed profiles default to 16,000. Question and source text
have separate reservations. If optional transcript metadata does not fit, the adapter omits those
annotations while retaining the source units. Input that still exceeds the limit cannot reach the
generation provider. Research and the evaluation budget wrapper both preflight before reserving
model spend. An empty catalog takes the insufficient-result path without generation or support.

`citable_answer_profile` pairs the compact v4 generator with the
`m1-5-citable-units-en-answer-prompt-v29` prompt. The generation configuration identifies the
selected model, low reasoning effort, and prompt revision. The prompt requires issuer and
metric alignment and disallows borrowing a calculation from another issuer based on a
matching amount. A non-default evidence limit adds an
`-evidence-N` suffix. Historical source-unit and prompt comparisons retain the versions recorded in
the [RAG quality plan](../../../../../docs/13-m1-5-rag-quality-plan.md#pdf-citation-precision-amendment--block-1-2026-10-09).
For paginated sources the compact transport includes a request-local PDF alias per document
version and the physical page. Prefer self-contained prose over disconnected table labels.
Require rows and their period labels to belong to the same table, PDF and page. Withhold
ambiguous chart values and keep reported and adjusted figures distinct. Cite both endpoints
of a change. Label requested calculations as calculated.

With the option `table_headings`, on by default, a source can carry `continued_table`. It names the units
with the column labels on an earlier page and the last row they apply to. It also names the columns
from left to right and lists the rows whose columns are unclear. `assigned_values` pairs the values of
the row that the question names, and of rows with an empty cell, with their columns. `unit` and
`unit_source_units` name the unit at the head of the same table and where to cite it, if the printed
positions confirm the pair. Only then does the prompt allow
labels from that page. Every statement must cite the row and all label units, and values from unclear
rows are withheld. Labels directly above a row in its own source take precedence.
The configuration and prompt versions get the suffix `-table-pairs-v8` while the option is on.

The prompt and statement schema description require independently understandable claims with
supported subject, metric, period, and units where needed. Earnings releases and transcripts use
document attribution with the supplied archive title. The document is the grammatical subject.
When a sentence spans units, cite all parts needed for its subject, qualifiers and predicate.
Speaker names require a user request and evidence. A selected quote with a reference such as
"that means" needs a cited unit that resolves it. Customer lists keep the names or
descriptions in the cited evidence and require explicit support for disclosure claims such as
"unnamed". An absent name supplies no such support. Four unrelated synthetic examples show
financial claims, unsupported inference, partial coverage, and conflicting reports; their facts
cannot become evidence for a real request. A pronoun inside a self-contained statement is not
rejected by a word blacklist. Missing evidence must use the existing insufficient path rather
than an unrelated quote supporting an archive-wide absence claim. These are model instructions,
not semantic guarantees; canonical and statement-support validation remain mandatory. Offline tests
cover short-handle/text pairing, per-request alias reuse, unknown and malformed handles, repeated
wording, separate sources, Unicode, PDF line breaks, exact block
reconstruction, unchanged context/reservation bounds, and escaped-input overflow before a call.
Live quality still requires an explicitly authorized comparison.
`create_openai_citable_unit_answer_generator` disables
SDK retries and owns its client just like M1. A known ID still permits an unsupported proposal;
only subsequent support and canonical validation can make it publishable. No migration,
reprocessing, historical-citation rewrite, API, or frontend change is introduced here.
