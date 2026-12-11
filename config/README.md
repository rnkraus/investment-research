# Local RAG tuning

Edit [rag.toml](./rag.toml) to tune normal provider-backed M1 or M1.5 research. This is
non-secret application configuration: commit intentional changes, never credentials.

| Setting | Committed value | Allowed range | Effect |
| --- | --- | --- | --- |
| `retrieval.lexical_candidate_limit` | 20 | 1–20 | Maximum keyword-search candidates before context selection |
| `retrieval.dense_candidate_limit` | 20 | 1–20 | Maximum vector-search candidates before canonical qualification |
| `context.chunk_limit` | 8 | 1–32 | Maximum unique chunks selected for the answer model. The live M1.5 profile applies an effective ceiling of 8. |
| `context.character_limit` | 24000 | 1–24000 | Combined selected source text, measured in Unicode code points |
| `generation.input_overhead_limit` | 18000 | 16000–18000 | Conservative allowance shared by source-unit preflight and answer cost reservation |
| `generation.statement_evidence_limit` | 5 | 1–10 | Maximum distinct source-unit IDs an M1.5 answer statement can cite |

Use values from 1 to 8 to compare context sizes in the default M1.5 profile. Values from
9 to 32 are accepted by the file and apply to the retained M1 profile. Compare evidence
coverage, answer support, latency, and estimated cost on the same questions.

## Data flow

```mermaid
flowchart LR
    T[config/rag.toml] --> V[Validate once at API startup]
    V --> L[Lexical candidate limit]
    V --> D[Dense candidate limit]
    L --> F[Existing fusion and deduplication]
    D --> F
    V --> C[Chunk and character limits]
    F --> C
    C --> H[Record all four limits in retrieval history]
    V --> O[Generation input overhead limit]
    O --> P[Check serialized prompt, schema, and metadata]
    V --> E[Evidence IDs per statement]
    E --> P
    O --> R[Reserve answer cost before provider access]
    C --> P
    P --> R
    R --> G[Answer model and evidence checks]
```

The count and text limits both apply. Selection uses whole chunks, does not pad results to
the configured count, and does not guarantee one result per selected document or exhaustive
coverage of every PDF page. Shared lexical/dense hits count once. Candidates must still pass
workspace, version, deletion, and temporal eligibility checks.

The 24,000-character text ceiling, 256 source-unit ceiling, source-unit metadata limits,
statement/evidence limits, provider timeouts, and cost reservations remain in force. Extra
chunks can hit a separate safety limit; this file does not disable those protections.

`generation.input_overhead_limit` covers the answer prompt, serialized metadata, schema, escaping,
and dedicated framing margins. It uses conservative UTF-8-byte accounting units, **not measured
provider tokens**. Question and source-text bytes are reserved separately, once each. All configured
answer and evidence-check model pairs use the same overhead for answer admission
and cost reservation. Equality is allowed; requests exceeding it fail before the answer call.
Raising this value increases the maximum reserved answer cost, not the monthly spending cap or
the support evaluator's separate reservation. Actual trustworthy usage is still reconciled after
the call. More requests may fit, but the change does not guarantee exhaustive retrieval or success.

## Apply a change

The API reads and validates the file at startup. Unknown keys, missing required keys, invalid
TOML, non-integer values, and out-of-range values fail startup. All three sections are required.
If `generation.statement_evidence_limit` is absent, it defaults to five. Changes apply to new
research requests without reprocessing documents or rebuilding vectors.

- Host-run API: stop and restart the existing Uvicorn process. TOML changes are not guaranteed
  to trigger Python's reload watcher.
- Existing live Compose stack, from the repository root:

  ```bash
  docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml restart api
  ```

Compose mounts the file read-only at `/config/rag.toml`. After initially installing this
feature, rebuild/start the stack normally so migration `0012_rag_context_bounds` and the new
mount are installed. Subsequent value-only edits need just the API restart above.
When adding the generation setting to an older API image, rebuild the API once before relying on
restart-only updates; the older code cannot recognize the new section.

## Reproducibility and scope

Each new retrieval run records the selector version and its four effective numeric limits,
including the chunk ceiling after the active profile applies its own bounds. Historical M0/M1
acceptance adapters and standalone M1/M1.5 baseline evaluation use their explicitly constructed
profiles. The API validates its startup file. Programmatic tests use
fixed defaults unless they inject tuning.
The committed live file sets answer overhead to 18,000. Explicitly constructed profiles default to
16,000. The generation configuration version records a non-default evidence limit, and provider
operations record the resulting reserved cost and reconciled usage separately from
retrieval history.

This file does not choose models, enable reranking, change chunking or embedding dimensions,
or set monthly provider budgets. Answer/support models remain independently selectable in the UI.
Keys and budgets retain their existing separate configuration. Increasing the text ceiling,
candidate-lane ceilings, or other hard limits requires a separately reviewed code change.

A schema downgrade to the old eight-chunk ceiling is refused if recorded retrieval runs
contain larger configured counts. Never delete real history just to force a downgrade.
