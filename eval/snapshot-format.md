# Offline selection snapshot, version 1

The machine-readable contract is defined in
[`portfolio_snapshots.py`](../backend/scripts/portfolio_snapshots.py). Snapshots are local,
ignored JSON files under `outputs/`. The scorer reads at most 50 MiB and never connects to an
application, database, or model provider. It scores captured selections; it does not rerun a
selector, expand neighbors, rerank candidates, or fit a new generation input.

## Required top-level fields

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer `1`. |
| `catalog_sha256` | SHA-256 of the exact reviewed catalog bytes, including original questions. |
| `code_sha256` | Recorded producer-code fingerprint, not a claim that current code produced the selection. |
| `recorded_versions` | Version-name to version-identifier map; retain the producer's known versions. |
| `settings` | Explicit recorded scope, retrieval switches, reranker, model pair, and fully resolved RAG limits. |
| `sources` | Frozen source aliases, document/version UUIDs, optional titles, and original hashes where recorded. |
| `selections` | Ordered passages per case, discovery mode, and repetition. |

Settings must match the requested profile after inheritance from `config/rag.toml`.
Automatic query decomposition is recorded as `settings.query_decomposition_mode = "auto"`.
Standard and explicit decomposition retain their existing `settings.decompose_query` boolean
representation, so previous recordings remain comparable.
`settings.discovery_filters` records the explicit TOML filters for selected discovery cases;
it defaults to an empty map for legacy snapshots. Altered filters require a separate recording.
Changing `text_neighbors` in a profile does not recompute a recorded context. Use a separate
compatible recording for that variant. The scorer rejects mismatched settings rather than
mislabeling the old selection. Complete saved candidate pools and selector replay are separate work.

Each source has a unique `alias`, `document_id`, and `document_version_id`. A catalog alias must
have the catalog's exact source title. Unknown additional archive sources can retain a null
title/hash when those values were not captured; do not invent them. The report records source
count and original-hash coverage. Its corpus digest covers recorded document/version/hash
identities; it is not a live canonical-eligibility or complete source-content verification.

## Selection fields

| Field | Meaning |
| --- | --- |
| `case` | Existing catalog case ID. |
| `question` | Exact original question; no retrospective query improvement. |
| `repetition` | Integer 1..10; defaults to 1. Missing repeats are not synthesized. |
| `archive_mode` | `keyword`, `semantic`, or `hybrid` for discovery; null for research. |
| `stage` | `archive_results`, `selection_before_generation_preflight`, or `final_generation_context`. |
| `candidate_pool_sha256` | Optional hash captured from the complete original candidate pool. |
| `candidate_evidence_ranks` | Optional research-only map from target ID to ranks by stage. Stages are `lexical`, `dense`, `rrf`, `structured`, and `before_preflight`. An empty map for a target means none of the recorded candidates matched. Omitted or null means candidate ranks were unavailable. |
| `candidate_passages` | Optional research-only array of unique `passage` and `ranks` pairs. A passage uses the same fields as a selected passage. Each rank is the recorded position for a candidate stage. Null or omitted means the text pool is unavailable. |
| `selected` | Ordered list of `chunk_id`, source alias in `source`, physical PDF `page` or null, and unchanged `text`. |

Each passage may set `text_is_truncated` (default false). Only a 4000-character archive preview
may set it to true. The same chunk may appear as that exact prefix in archive search and with
longer unchanged text in the research context; other conflicting content remains invalid.
This flag describes a display preview, never evidence authorization or a synthesized full chunk.
Use `--include-passages` to capture candidate texts for a local detailed report. Candidate
passages are full, canonical chunks. They must agree with selected passages of the same identity.

Research selections contain at most eight chunks and respect their recorded chunk/character
limits. Discovery permits twenty previews. Every passage must reference a known source. Duplicate
selection keys, duplicate chunks in a selection, conflicting content under one chunk ID, and
unknown cases fail validation. Explicit document scope is checked against the selected case's
aliases. Workspace, deletion, active-version, and temporal authorization are not rechecked offline;
these files must never authorize product answers or citations.

## Scoring and comparison

Marker ranks compare the selected passages with the source and either an exact chunk UUID or
the reviewed page and normalized text. All markers for one locator must occur in the same
passage. A target may list reviewed alternative locators. A passage matching any one is
credited to that target. The final rank and the top-eight flag come from the recorded selection order.
Only answer cases contribute to the all-markers summary. Abstention targets remain context
diagnostics. Marker coverage does not grade a generated answer. Discovery can score declared
passage targets. For other discovery expectations, the report lists
their selections for manual review without inventing automatic pass/fail grades.

Comparisons require the same catalog, recorded corpus identities, selected case/mode/repetition
keys, research scope, and per-case pipeline stage. They show gained/lost markers, rank changes,
and added/removed passage fingerprints. A shared immutable chunk cannot have different content.
`same_candidate_pool` compares recorded pool hashes when both exist; null means the control was
not captured. Neither equality nor a changed selection alone establishes causal improvement.

Reports retain recorded versions and input hashes but exclude full questions, passages, and raw
runtime IDs. They are written only to new `.json` files under `outputs/`, using exclusive creation.
Existing recordings and reports are never overwritten. Review and sanitize any later public export.

Legacy bare JSONL pools and HTTP stream captures need an explicit provenance-preserving conversion.
Do not infer absent switches, fabricate corpus fingerprints, silently drop incomplete results,
or assign today's configuration to an older recording. The existing frozen JSONL scorer remains
available for its original historical format.

## Frozen run bundles for reports

Saved-run reporting uses `profile.toml`, `catalog.json`, `manifest.json`, `results.jsonl`, and the
snapshot, when captured, from one ignored run directory. Effective settings and CLI case overrides
come from the saved plan; current profiles and `config/rag.toml` are not loaded. Profile/catalog
digests, snapshot code identity, resolved settings, observation keys and journal counts must agree.
This verifies local consistency, not original-source authenticity or current authorization.

Default offline scoring still requires every requested selection. Reports may show a gracefully
stopped partial recording with missing cases marked unrun; they never synthesize missing contexts
or repetitions. Successful observations require their corresponding selections. Comparisons need
completed bundles with all planned contexts and the existing compatibility checks.

HTML summaries omit raw questions, source passages, provider output and runtime UUIDs. They escape
dynamic labels, use no scripts/external resources, label model reservations separately from spend,
and keep discovery/abstention quality explicitly unreviewed. Store generated reports under ignored
`outputs/`; review any later publication independently.
