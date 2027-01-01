# Evaluation

The [P3.1B visual reference set](visual-evidence.md) checks native text,
scans, financial charts and SEC exhibit images offline.

See the [retrieval experiment log](retrieval-experiments-2026-12.md) for the path from lexical search to Gold v1, the implemented changes and the remaining validation work.

## Short workflow commands

From the repository root, use the existing `pnpm`/`uv` toolchain without copying Docker mounts:

```shell
pnpm eval:preview
pnpm eval:preview --profile live-retrieval.example.toml --case A06
```

The default profile is `full-retrieval.example.toml`. A profile basename or a repository-relative
`eval/profiles/*.toml` path is accepted. Preview validates configuration only; it never launches
Docker, reads environment files or calls providers. `pnpm eval:run` also previews unless
`--execute` is supplied. With the normal local stack running and its API image up to date:

```shell
pnpm eval:run --execute --confirm-public-synthetic
```

This uses the same Compose files, unprivileged user, read-only source/config mounts and ignored
output mount as the longer command below. The application's normal credential loading remains
inside Docker. All archive inputs must be reviewed public/synthetic material. Existing run and
workspace budgets still apply. The wrapper does not start dependencies or rebuild images.
Optional `--profile`, repeated `--case`, and `--output outputs/portfolio-live/new-run` select a
profile, cases and a new run directory. Otherwise the directory name uses UTC plus a random suffix.
After a successful execution, the wrapper generates an offline HTML report and prints its path.

Generate a report later, or compare two completed recordings, without new provider calls:

```shell
pnpm eval:report outputs/portfolio-live/run-a
pnpm eval:compare outputs/portfolio-live/run-a outputs/portfolio-live/run-b
```

The first comparison argument is the baseline and the second is the candidate. Add
`--output outputs/evaluation-reports/new-report.html` to choose an explicit destination.
Otherwise a new file is generated under ignored `outputs/evaluation-reports/`. Existing files
are never overwritten. Open the printed HTML file locally; it needs no server, scripts or network.

The report uses each run's frozen profile, catalog, effective settings, journal and snapshot;
it does not reinterpret them using today's TOML. It verifies recorded hashes, settings, counts,
case/mode/repetition identities and successful observations' contexts. CLI case overrides are
recovered from the saved plan. Original-file checksums and current canonical eligibility are not
rechecked. Historical raw run files remain unchanged.

- Green: all expected retrieval markers found; orange: some found; red: none found.
- Execution failures are shown separately. Missing observations in a gracefully stopped run stay
  gray as `Not run`; started cases with captured usage are orange as `Interrupted`. Neither counts
  as successful.
- Discovery and abstention require manual review. Recorded answer-model outcomes are not an
  independent quality verdict. Company cards and document-title results remain in the journal.
- Per-case marker ranks, selected source aliases/pages, recorded durations and configuration are
  displayed. Raw questions, passages, model outputs and runtime identifiers are omitted. Unknown
  source aliases are replaced with neutral labels; dynamic text is HTML-escaped.
- The local detail report (`--include-passages`) shows each rejected statement with its own
  checker explanation and proposed quotes. It displays answer-level checks separately. Older
  recordings show the saved rule message when the checker explanation was not recorded.
- New recordings include provider-reported input/output tokens and estimated usage costs per
  case, mode, repetition, role and model. Estimates use the application's price policy at execution
  time, not provider invoices. The journal and manifest summaries must agree before rendering.
- Model reservations remain separate and are retained for every admitted attempt, including
  retries. Failed or unfinished model attempts without finalized usage are labeled unknown;
  partial totals are explicitly marked as the known part. Pinecone database requests are counted
  but their charges are excluded, and no token usage is invented for them.
- Older recordings show tokens and estimated usage cost as not captured, rather than zero.
  Reports never reprice old runs or backfill their usage from reservations.

Comparisons retain the existing catalog/corpus/scope/case/stage compatibility checks and require
both runs to have completed with all planned contexts recorded. They show marker gains/losses,
rank changes, added/removed passages, durations and captured token/cost totals. Candidate-pool
control remains explicit when not recorded; differences do not establish causal improvement.
Legacy snapshot-only recordings
still use the offline scorer below. Runs failing before their metadata is captured cannot produce
a full report; inspect their local manifest instead.

## Evaluation profiles and free run preview

[The commented profile](profiles/standard.example.toml) defines per-experiment settings with
descriptions, allowed values, dependencies, and offline/live constraints beside each field.
From `backend/`, validate the profile and print a free preview:

```shell
uv run --locked python -m scripts.plan_portfolio_evaluation
```

Use `--profile ../eval/profiles/standard.example.toml` to select a TOML profile explicitly under
`eval/profiles/`. Catalogs must be JSON under `eval/`; the version-1 source/case format supports
new reviewed case sets without changing the frozen 19-case scorer's admission rules. Unknown
settings/IDs, duplicates, empty selections, invalid types/ranges, and unsupported switch
combinations fail explicitly. Omitted numeric overrides inherit `config/rag.toml` and appear
in `effective_rag_settings`; the preview does not modify that file.

The command reads only the profile, catalog, and shared RAG settings. It does not load environment
files, connect to the database, initialize providers, write results, or change the website.
`execution_mode` is always `preflight_only`, even for a profile requesting a live mode.
It reports selected cases, repetition counts, fixed model/prompt identities, possible provider
roles, and prerequisites. Roles are not an attempt count or price estimate. No quality is scored.

Modes distinguish saved retrieval replay, fresh retrieval collection without answers, and full
RAG. A future full-RAG executor can reuse a compatible saved generation context to avoid new
retrieval calls. Offline planning/reranking requires recorded outputs; page/neighbor expansion
needs eligible saved candidates beyond the final selection. Missing inputs never authorize a
provider call. Provider-backed live plans require explicit positive spend/call limits; free
keyword-only discovery does not. The reviewed per-run spend ceiling remains USD 0.80.

The preview itself does not verify snapshots, running-code/source identity, provider availability,
or enforce a run budget. Offline scoring and opt-in fresh research collection are available
below. Historical commands and results are unchanged.

## Run a new research evaluation

The [live example](profiles/live-retrieval.example.toml) selects A06, `retrieval_live`, standard
app retrieval, a USD 0.08 conservative model reservation ceiling and eight provider invocations.
Every setting has comments describing its values. Edit a copy under `eval/profiles/`; change
`mode` to `rag_live` to generate and validate answers, or change the case selection, models,
limits, neighbors, page expansion, company priority, decomposition or Luna reranking.
These switches build separate process-local services and do not change the website configuration.

Set `[retrieval].query_decomposition_mode` to `"off"` for Standard, `"auto"` for Automatic,
or `"always"` for the explicit Query decomposition mode. The older `decompose_query` flag
still maps `false` to Standard and `true` to explicit decomposition when no mode is provided.
The live preview shows the chosen mode and an upper bound on planner attempts within the
shared provider call budget. A completed run's HTML report shows actual planner attempts
when usage was recorded. Offline scoring checks the mode against the saved configuration.

Preview the live profile from `backend/`. This command loads no credentials and makes no calls:

```shell
uv run --locked python -m scripts.run_portfolio_evaluation \
  --profile ../eval/profiles/live-retrieval.example.toml
```

Start the normal local Compose stack and build its current API image first. From the repository
root, preview the same collector inside the API runtime, using only the necessary source/config
mounts. `--no-deps` expects the database and other local services to be running. This starts a
one-off command, not another HTTP server:

```shell
mkdir -p outputs
docker compose --env-file .env -f compose.yaml -f compose.m1-live.yaml \
  run --rm --no-deps --user "$(id -u):$(id -g)" \
  --entrypoint /app/.venv/bin/python \
  --volume "$PWD/backend/scripts:/evaluation/backend/scripts:ro" \
  --volume "$PWD/eval:/evaluation/eval:ro" \
  --volume "$PWD/config:/evaluation/config:ro" \
  --volume "$PWD/outputs:/evaluation/outputs" \
  --workdir /evaluation/backend api \
  -m scripts.run_portfolio_evaluation \
  --profile ../eval/profiles/live-retrieval.example.toml
```

After reviewing the preview and confirming that **every document in the archive** is public or
synthetic, append `--execute --confirm-public-synthetic --output outputs/portfolio-live/a06-v1`
to that command. Use a new run directory each time. The collector requires a local development
M1.5 provider configuration. It loads credentials through the application's normal runtime;
credentials, environment contents and provider exception messages are not recorded.

Both live modes execute fresh hybrid research retrieval through existing canonical eligibility
checks. `retrieval_live` prepares the **final post-preflight context** without calling either
answer or evidence-check model. Embeddings and optional query planning/Luna ranking still cost
money. `rag_live` uses the ordinary selected-model answer service and server-side validation;
it stores per-claim rejection diagnostics when available. Research requests and validated
terminal answers are persisted in the local app. Nothing is imported, deleted or reindexed.

The collector supports A/U research cases, D archive discovery, and `none`/`luna` research
reranking. Pinecone reranking, offline profiles and saved-context generation remain unsupported.
Archive discovery uses the existing keyword/semantic/hybrid service, independently of the answer
mode; it never generates answers. The collector explicitly selects `websearch` for keyword
and hybrid discovery to preserve the existing baseline. A mixed discovery profile selecting
research `weighted_or` is still rejected.

### Review retrieval ranks

Define the question and a `context_targets` entry for each required passage. The source is an
alias from the catalog's `sources` mapping. Use a physical PDF page and a short line from the
original, or use an exact chunk UUID from a retrieval diagnostic.

```json
{
  "id": "reported-revenue",
  "source": "earnings-release",
  "pages": [2],
  "markers": ["total revenue was"]
}
```

```json
{
  "id": "reported-revenue",
  "source": "earnings-release",
  "chunk_id": "00000000-0000-4000-8000-000000000001"
}
```

Use `"pages": [null]` for a plain-text source. All supplied text markers must match the same
passage after case and whitespace normalization. A chunk UUID applies to the recorded
processing version. Page and line targets are preferable for comparisons across rechunking.
Discovery cases can declare targets for passages. Company cards and title-only expectations
still require manual review.

Use `expected_quote` to save a reviewed quotation for display even when the passage is absent
from the results. A quotation is display data. The source, page, markers, or chunk UUID still
determine the match.

A target may include an `alternatives` array. Each entry uses its own `source`, `pages` and
`markers` or exact `chunk_id`, with an optional `expected_quote`. Use an alternative only when
its passage supports the same fact and meets any source requested in the question. Add each
alternative source to the case's `document_scope` for research cases. Each target contributes
one covered item even if several accepted passages match. Use separate targets for facts that
must each be present.

The HTML report shows each target's final position and labels it **Top 8**,
**Retrieved outside top 8**, or **Not retrieved in recorded results**. For new research runs it
also shows available Keyword, Vector, RRF and preflight ranks. Vector ranks describe canonical
qualified candidates. A previous selection without candidate ranks is labeled separately when a
target is missing from its context. The short `evaluation_workflow run` command writes the report
after the run. Use `evaluation_workflow report` to view the new presentation for an earlier run.

Add `--include-passages` to `evaluation_workflow run` to capture the available research
candidate texts and generate a detailed local report. Each question shows its expected quotes
once. Research shows Keyword, Semantic, Hybrid (RRF), Before context preflight, and Final
context rows for each expected passage and repetition. Archive discovery shows one row per
search mode and repetition and marks both context stages as **Not applicable**. The rank
comes first. **Top 8** describes the final context or an archive discovery result list.
Older recordings label unavailable candidate ranks explicitly.
Open the passage lists to inspect the final context and other search hits. A candidate that
appears in both search lanes is displayed once with both ranks. For an existing run, use the
option with `evaluation_workflow report` to display the passages it already recorded:

```shell
uv run --locked python -m scripts.evaluation_workflow report \
  outputs/portfolio-live/example --include-passages
```

The detailed report contains document text and questions. Keep it under ignored `outputs/`.
Legacy snapshots can show their final context and marker ranks. Candidate texts are only
available if they were recorded. Large runs can reach the 20 MiB candidate capture limit.
Affected observations retain their score and report that candidate texts are unavailable.

Searchable documents define passage scoring. A retained failed processing record does not
block collection if another searchable document resolves its required title or that title is
outside the selected cases. Wait for in-progress processing before starting an evaluation.

For all 19 cases, use [the full profile](profiles/full-retrieval.example.toml). With all three
archive modes it requests **33 observations**: 12 research contexts plus 7 discovery cases in
three modes. Selecting only `archive.modes = ["keyword"]` requests 19 observations. Repetitions
multiply these counts. Preview from `backend/`:

```shell
uv run --locked python -m scripts.run_portfolio_evaluation \
  --profile ../eval/profiles/full-retrieval.example.toml
```

Use the same profile argument in the Docker command above, with a fresh output directory for
execution. The example remains `retrieval_live`: no answer/check models are invoked. Semantic
and hybrid discovery still use bounded query embeddings and Pinecone queries.

Every selected D case requires its own `[archive.case_filters.D01]`-style table. An empty table
explicitly means no metadata filter. The tables support an exact `company_ticker` **or**
`company_name`, inclusive `published_from`/`published_to` dates, and `source_attribution` with
optional `source_attribution_kind`. Values and combinations follow the normal application
contracts. No workspace or runtime company UUID belongs in this public configuration. All company
bindings must resolve uniquely in the current workspace before any queries run; missing or
ambiguous matches abort instead of broadening the search. Bindings are checked again during the
run. Unsupported case IDs/fields and missing explicit tables fail. Descriptive catalog prose is
not parsed into filters. The reviewed question catalog itself is unchanged.

Discovery saves the applied filters, companies, title hits, passage previews and `has_more` in
the journal, including empty successful results. Snapshots retain the passages and reviewed filter
settings for offline comparison. Company-card/title expectations such as D01 need the journal;
the offline marker scorer does not grade them automatically. Keyword-only discovery can use a
zero run budget. It creates no research request and invokes neither answerer nor checker.

Each ignored run directory contains `profile.toml`, `catalog.json`, `resolved.json`, a flushed
`results.jsonl` journal, `manifest.json`, and `snapshot.json` when at least one context was captured.
The manifest records code/config/catalog identities, current document/version identities,
timings, failures and conservative provider reservations. Required titles must identify exactly
one searchable document. Catalog metadata is checked before
each case and after the run; changes stop collection. This is not an atomic database snapshot,
an original-file checksum verification or a vector-index reconciliation. Normal canonical
eligibility checks still run for every retrieval and citation.

The shared run limit applies **before** each accounted model attempt and each dense query,
including application retries. Failed attempts retain their reservations. Existing monthly
workspace accounting also applies. Pinecone database query charges are not included in the model
USD estimate; the shared invocation ceiling bounds their requests separately. Actual billed
costs can differ from reservations. A stopped run retains its partial journal and manifest.

Raw journals/snapshots include public source passages, claims and local IDs. Keep them under
ignored `outputs/`; publish only reviewed summaries. Marker matches are retrieval diagnostics,
not automatic proof of answer correctness or correct abstention. Score a completed new snapshot
with an `offline_replay` profile carrying the same resolved settings, case selection and scope.
Existing offline comparison commands below can compare the resulting recordings.

## Score and compare recorded selections offline

Set `[inputs].snapshot` to a local [version-1 JSON snapshot](snapshot-format.md), or pass
`--snapshot` as a repository-relative path under `outputs/`. From `backend/`:

```shell
uv run --locked python -m scripts.evaluate_portfolio \
  --snapshot outputs/portfolio-offline/current-contexts-v1.json
```

The reviewed local recording contains the twelve research cases, so the example profile's four
pilot cases are available. This ignored file is not shipped with the repository. Missing cases,
discovery modes, or repetitions fail explicitly. The scorer preserves original questions,
verifies catalog/settings identity, and reuses the marker matcher. It produces no answer,
abstention, or claim-support verdict. Every observation still requires semantic review.

To compare the two existing U03 recordings without reissuing the question:

```shell
uv run --locked python -m scripts.evaluate_portfolio --case U03 \
  --snapshot outputs/portfolio-offline/u03-after-date-fix-v1.json \
  --compare-profile ../eval/profiles/standard.example.toml \
  --compare-snapshot outputs/portfolio-offline/current-contexts-v1.json
```

The primary profile/snapshot is the candidate; `--compare-profile` supplies the baseline.
`--case` is an explicit optional selection override applied to both profiles. Omit it to use each
profile's include/exclude settings. Reports show gained/lost evidence markers, rank changes, and
added/removed passage fingerprints. Corpus, scope, selected observations, and saved stage must
match. Different recorded model/prompt versions remain visible; comparisons do not rejudge answers.

Pass `--output outputs/portfolio-offline/new-report.json` to write a new ignored report. An existing
file causes failure instead of overwrite. Without `--output`, the content-free report prints to
stdout. Every execution makes zero database/provider calls, and live profile modes are rejected.
The command evaluates recorded selections only: a changed retrieval switch needs a recording
produced with that switch. It cannot reconstruct missing neighbors or reranking outputs.

The initial local check scored all required markers in the pilot's three answer contexts and
confirmed that the two U03 recordings used identical selected passages. This is a check of the
offline workflow, not a fresh quality measurement or a rerun of the earlier live evaluation.

## Whole-archive retrieval benchmark

From `backend/`, run `uv run --offline --no-sync python -m scripts.retrieval_benchmark`.
This scores the two local December 3 recordings named in
[`BASELINE`](../backend/scripts/retrieval_benchmark.py). Their snapshots and frozen catalogs
are ignored local inputs. A clean clone alone cannot reproduce the numbers. No live search,
generation, provider request or archive write occurs.

The first digit of a case key identifies the catalog, so `2A27` means A27 in catalog 2.
The scorer checks both catalog hashes, whole-archive scope, common corpus identity, completed
retrieval observations and final contexts bounded by eight chunks and 24,000 characters.
Pass `--baseline FIRST SECOND` to replace the two run directories and
`--candidate FIRST SECOND` to measure gains and losses against them, in catalog order.
Paths are repository-relative under `outputs/`. For a changed archive, collect both arms
on the same new corpus. Keep models, filters and settings fixed except for the tested variable.
The existing paired comparison rejects differences in corpus, catalog, selection keys or stage.

### P3.1A.1 PDF retrieval baseline

The same command reports questions whose targets and all alternatives use
page numbers and text markers without pinned chunk IDs. This uses page
anchors as the PDF proxy in the December 3 recordings. It filters questions
only, leaving competing archive sources and ranks intact. Of 200 questions,
19 insufficient-evidence controls and five answerable questions without
exclusively page-based anchors remain outside this subset.

| Recorded stage | Target recall | Questions with all targets | MRR |
| --- | --- | --- | --- |
| RRF @5 | 168/231 (72.73%) | 131/176 | 0.5567 |
| RRF @10 | 186/231 (80.52%) | 146/176 | 0.5663 |
| Final @5 | 191/231 (82.68%) | 146/176 | 0.6166 |
| Final @8 | 212/231 (91.77%) | 161/176 | 0.6213 |

Count each target once at its best matching rank. MRR averages the reciprocal
rank of the first matching target per question, with zero for misses. Final
context stops at eight. Seven missed targets had a neighboring page in the
final selection. Recorded median latency was 5,613 ms.

These historical results cannot establish current production performance,
citation fidelity or numeric accuracy. Before changing defaults, compare
both chunkers on identical document versions and questions with the same
retrieval settings. Review lost targets individually and measure the remaining
[P3.1A quality criteria](../docs/16-product-roadmap.md#phase-3) separately.

### P3.1A.3 Candidate membership replay

The [offline preview](../backend/scripts/shared_chunk_preview.py) takes an
active PDF or pasted-text chunk set in a scoped test database. It repacks
canonical blocks into an inactive set, reads back every chunk and member
range, verifies the mapping and rolls back. Its synthetic candidate IDs
are only for evaluating block-local quotes. Never publish them or use
them as evidence in a saved answer. The active single-block profiles and
SEC section policies stay unchanged.

Run `uv run --directory backend --locked python -m scripts.verify_postgres`
to include both synthetic round trips in the PostgreSQL suite. They check
identical paragraphs, second-block references, separator rejection,
workspace isolation and preservation of the active set.

### P3.1A.4 Document-aware preview

The project owner confirmed the P3.1A.3 PostgreSQL suite passed on the
previous preview. The v2 comparison uses the current archive category to
choose a report or transcript configuration. Record the category with each
comparison because it is editable. Production profiles remain unchanged.

- Each physical PDF page starts a segment, including pages in slide decks.
  No visual slide detection or image interpretation is attempted.
- Recognized standalone report headings start a segment. Runs of labeled
  numeric PDF rows stay separate from prose. A scale declaration in the
  opening block can stay with immediately following rows. These hints
  establish neither column meaning nor a financial fact.
- Only transcripts use speaker boundaries. Keep a question with the first
  recognized reply where page and packing limits permit. Explicit Q/A
  labels still work outside the bounded speaker detectors. Preserve blocks
  containing multiple labels as separate, unsplit units.
- The target remains 2,000 characters and at most 64 blocks. A longer
  canonical block stands alone. All separators are outside evidence ranges.
  These synthetic grouping checks do not measure retrieval gains.

### P3.1A.5 Context across preview chunks

Use `preview_document` in the offline comparison and pass ranked chunk IDs
from that same snapshot to `select`. Record `shared-context-preview-v1`
separately from the unchanged v2 packing profile. Score direct hits separately
from added context. The caller supplies the ranking. Preview IDs expire
with the comparison and must never be reused across runs.

Within one document, consider the first four direct hits in order. Prefer
the paired question or first reply for each hit, then immediate neighbors
within the same packing segment. Only a detected transcript exchange can
bridge consecutive physical pages, with the reply beginning in the first
block on the next page. Never follow links recursively. Retain at most two
additional chunks within eight total chunks and 24,000 characters, without
displacing a direct hit. A full direct selection has no room for expansion.

Keep original passage and page coordinates. The question can clarify an
answer but cannot substantiate facts asserted in the answer. No extra text
is embedded or inserted into a source block.

### P3.1A.6 Exact citation replay

Call `PreviewSelection.citation_catalog` with the trusted workspace, request
and retrieval run. Only direct hits receive handles. Before issuing handles
the shared catalog checks complete, ordered block coverage, the first anchor,
run, locator, page, exact slices and permitted separators. SEC manifest
verification still determines the precise separator. These checks complement
the existing eligibility checks for current and retained sources.

The synthetic backend cases replay the second of two identical Unicode
passages in PDF, pasted text and SEC HTML. Run the three mocked viewer
checks against a local test frontend from the repository root:

```sh
pnpm --dir frontend test:browser -g 'pasted citation highlights|adjacent citations stay compact|SEC saved and temporary citations'
```

The PDF viewer checks the excerpt and physical page. Pasted text and SEC
HTML check the highlighted occurrence. These fixtures do not exercise live
model generation or activate preview indexing.

### P3.1A.9 Paired offline chunking comparison

After approval for the batch, run this once from the repository root with the
local Compose PostgreSQL service running and both A.1 recordings available.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_chunking --local-archive)
```

The [reader](../backend/scripts/pdf_comparison_corpus.py) validates the frozen
catalogs and retrieves only the 131 recorded document/version pairs in the
fixed local workspace in a single read-only transaction. It requires current,
active documents, matching original metadata and published single-block
chunks. A missing version stops the comparison. Never substitute newer
versions by title. The recordings identify versions but lack original hashes.
The comparison fingerprint includes current categories, run IDs and block
coordinates so edits or reprocessing affect repeatability.

For a count mismatch, append `--diagnose` to the command. This separate
read-only query reports the first failed eligibility check per version,
using one-based positions in sorted version UUID order. It reads no archive
text and performs no ranking. Affected question keys include alternative
evidence. Even an unreferenced version can change the ranking as a competitor.
The full comparison additionally verifies exact chunk and block matches.

For the local archive where positions 58 and 100 were unavailable, use
`--paired-129` instead of `--diagnose` to select the separate fixed cohort
`paired-129-v1`. The reader verifies the original identity digest before
excluding exactly those positions. All 176 questions, 231 targets and their
alternatives must remain represented. Both rankings are computed from scratch
on the same 129 versions. Missing additional versions still stop the run.
Do not compare the scores directly with the original 131-version baseline.
Without this option the full 131-version requirement remains unchanged.

The [comparison](../backend/scripts/compare_pdf_chunking.py) builds two
in-memory SQLite FTS5 indexes over those same blocks. Both use OR over
quoted word tokens, BM25 and source order for ties. Report and transcript
packing use the same category snapshot. Keep pasted text as competition.
Compare only these two arms, never their absolute scores against historical
hybrid RRF or reranked contexts.

- Score direct hits for 176 questions and 231 targets at five and ten.
  All markers of an alternative must match a single member on an eligible
  page and version. A key such as `2A27.1` identifies catalog 2, case A27,
  first target. Inspect losses individually before activation.
- Replay exact citation handles on the bounded direct prefix of up to
  eight chunks and 24,000 characters. Count reduced catalogs separately.
  Neighbor expansion, semantic support and answers are outside this run.
- Numeric marker recall covers targets whose primary markers contain a
  digit. It cannot certify sign, scale, unit or answer correctness.
- Report median local search time, projected vector count, UTF-8 input
  bytes and a byte-based embedding reservation estimate at the configured
  input price before per-batch rounding. No embeddings are purchased.
- Activation stays blocked pending production-equivalent retrieval,
  numeric answer accuracy, unsupported-claim checks, end-to-end latency,
  actual costs and review of lost evidence. Live tests need separate approval.
  The [A.13.12 decision](pdf-shared-ranking.md#a1312-pdf-rollout-decision)
  records the PDF-only comparison, matched costs and remaining rollout gates.
  The [A.17 comparison](pdf-shared-ranking.md#a17-paired-comparison) adds
  report selection and a separate question coverage judgment to both layouts.
  The [A.18 decision](pdf-shared-ranking.md#a18-rollout-decision) retains
  the active layout and the same release gates.

#### Optional document embedding reuse

After migration 0044 and a matching worker build, a separately approved live
capture in `scripts.compare_pdf_dense` or `scripts.compare_pdf_hybrid` may
use `--document-cache`. This opts the worker into [ADR-0026](../docs/adr/0026-document-embedding-cache.md).
The flag alone cannot authorize spending or repeat an earlier trial. Replay
and diagnostics do not access the cache. Preserve all one-shot identifiers,
destination checks and conservative cost ceilings. Questions still require
embeddings. Existing rank files do not seed the cache.

Indexing uses the separate process option
`build_worker_container(..., document_embedding_cache=True)` with a real
embedding provider. No deployed entry point enables it. Synthetic tests
inject the store directly and never require a paid model or external index.

#### Paired Weighted OR and BM25 run

For an approved four-arm comparison on this same cohort, run once from the root.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_chunking --local-archive --paired-129 --weighted-or)
```

The top-level scores are SQLite FTS5 BM25. The `postgresql` section applies
the application's Weighted OR and Websearch statement builders to those
same two layouts. PostgreSQL derives English lexemes from the normalized
questions. Explicit Websearch syntax and queries outside the allowed term
count use the production fallback. The report lists their question keys.
Each arm computes term frequencies over its own complete eligible set.
Both engines break ties by source order instead of random preview UUIDs.

The PostgreSQL arm uses temporary tables populated via COPY and rolled
back at the end of each session. It neither writes to the archive nor
queries vector or model providers. PostgreSQL timings measure individual
ranking statements, excluding the separate query normalization pass.
SQLite timings include constructing the FTS expression. Neither measures
end-to-end production latency. `baseline_vs_bm25` and `preview_vs_bm25`
list changes going from BM25 to PostgreSQL for a fixed layout. A reduced
catalog is identified by its question key in `reduced_cases`.

#### Owner-run paired-129-v1 result

The local run used SQLite 3.53.1 and `pdf-fts5-bm25-v1` on corpus
`9e2c374f7b1de58d832be7c568aeb9820f82c713e7d619aa99464b6ab7cee365`.
Both arms used the same 176 questions and 231 targets.

| Metric | m1-source-block-v1 | shared-blocks-preview-v2 |
| --- | ---: | ---: |
| Recall@5 | 121/231 | 154/231 |
| Recall@10 | 150/231 | 182/231 |
| Complete questions @5 | 93/176 | 116/176 |
| Complete questions @10 | 114/176 | 136/176 |
| MRR@5 | 0.3842 | 0.5176 |
| MRR@10 | 0.4000 | 0.5326 |
| Numeric marker recall@10 | 127/197 | 154/197 |
| Projected vectors | 10,957 | 3,050 |
| Embedding input bytes | 3,961,768 | 3,969,675 |
| Estimated reservation (micro-USD) | 79,236 | 79,394 |
| Median local search (ms) | 2.443 | 1.865 |
| Citation units replayed | 10,137 | 18,773 |
| Reduced citation catalogs | 0 | 1 |

At five, 38 targets were gained and five lost. Three losses
(`1A24.1`, `2A54.2`, `2A63.1`) still appeared within ten. At ten, 37
targets were gained and five lost. All five losses involved numeric
markers without alternatives. Case `1A09` lost all three targets from
one source. Cases `1A53` and `2A25` each lost their only target. These
three cases therefore went from complete to zero hits. The report does
not identify the reduced catalog or explain rank changes. Inspect both
before activation. Provider spend was zero. Answer quality remains unmeasured.

#### Paired lexical diagnostics and fusion (A.9.2)

The subsequent owner-run PostgreSQL comparison on the same fingerprint used
170 Weighted OR queries and six Websearch fallbacks. Recall@5 went from
137 to 150 of 231 targets and recall@10 from 164 to 185. MRR@10 rose
from 0.4861 to 0.5123. Preview gained 22 targets at ten and lost
`1A42.2`. Reduced catalogs occurred for `1A87` (PostgreSQL baseline),
`2A33` (PostgreSQL preview) and `2A06` (BM25 preview). Of the preview
targets, 163 appeared in both top tens, 19 only in BM25 and 22 only in
PostgreSQL. The 204-target union permits up to 20 results per question.
It is not a measured fusion score at ten.

After batch approval, run the following once from the repository root.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_chunking --local-archive --paired-129 --weighted-or --rrf)
```

Rank each layout once per engine to depth 20. For fusion, sum 1/(60+rank)
for the first ten hits of each lane, counting each chunk once in the
output. Exact ties use source order. All three methods have 20 input
slots and are scored at five and ten. Overlap can shorten the fused list.
Fusion timings sum both depth-20 probes and the merge, excluding setup.
`loss_ranks` compares target positions for losses at either cutoff. A null
rank means absent from the probed list. The packing check requires the
same complete ordered block set. `context_limits` separates losses caused
by the character ceiling from losses at the citation-unit ceiling.
`retained_member_hits` measures marker matches in retained chunks. It does
not establish that a single citation supports an answer.

#### Paired semantic retrieval (A.9.3)

The default command only plans the batches from the scoped local archive.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_dense --paired-129)
```

Only with separate approval for **all** 129 versions including pasted text,
the 176 questions and the paid run, append `--live-approved-170000`.
This one-shot experiment requires local development API and worker containers
with the live embedding profile. It verifies the recorded questions and
archive fingerprints, deduplicates exact inputs within each processing run
and reuses query vectors across layouts. Each role uses its own configured
OpenAI adapter and monthly reservation service. The sum of byte-based
reservations including batch rounding must fit USD 0.17. A prior reservation
blocks a repeat. Do not retry an interrupted run. Only accounting persists.

Rank the in-memory vectors by exhaustive cosine similarity with source
order for ties. Timings separate embedding from local ranking. This
measures neither Pinecone latency nor approximate-index recall. No
Pinecone writes, answer generation, reranking or production changes.
The host rechecks the archive fingerprint before releasing live results.

The owner-run A.9.3 trial completed 717 batches for 24,754 micro-USD.
Exact cosine recall@10 improved from 164 to 177 of 231 targets. On the
same cohort the A.9.2 lexical fusion improved from 176 to 188. These
reports contain aggregate scores, insufficient to reconstruct rankings.

#### Reusable hybrid ranking experiment (A.9.4)

Use the repository root. The following commands are **offline replay**.
Missing or damaged data stops replay without starting a new collection.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid)
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid --weights 1 1 2)
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid --fixed-budget)
```

The default compares all seven nonempty subsets of BM25, PostgreSQL
Weighted OR (including its Websearch fallbacks) and exact cosine retrieval.
Use three integer weights in that order, each from 0 to 1000, with at least
one positive. Zero disables a lane. Sum weight/(60+rank) per chunk with
exact ties broken by layout ordinal. Compare the same 176 questions for
both layouts. The default uses ten candidates per active lane, configurable
with `--depth 1..20`. The separate `--fixed-budget` control uses 18 slots
total (18, 9 or 6 per lane), without backfilling duplicate hits. The
`adding_bm25_at_10` delta compares PostgreSQL plus dense with all three
lanes. Repeated weight experiments are exploratory, not a held-out test.

**One-time collection only with separate live and batch authorization.**
The two commands below check A.9.4 startup and then perform a paid capture.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid --diagnose)
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid --collect-approved-100000)
```

This trial uses the same fixed corpus, question set and monthly accounting
as A.9.3, a distinct one-shot reservation identity and a USD 0.10 ceiling.
It checks the destination, computes both lexical rankings and verifies
chunk citation mappings before embedding. Do not retry after an interruption.
The host verifies the archive again before publishing the local file.

`local-docs/pdf-hybrid-a94/rankings.json` is private, Git-ignored and
created without replacing existing files. It contains the top 20 ordinals
per lane, layout and question, marker matches, numeric flags, character and
citation-unit counts, versions, fingerprints and cost. It excludes text,
actual vectors, credentials and provider responses. The checksum detects
accidental edits. Keep the file local and remove it when the cohort must
be retired. Replay measures retrieval on this historical snapshot only.
It never establishes source eligibility for current answers.

#### Paired Luna answer diagnostic (A.9.5)

The [decision record and run instructions](pdf-shared-ranking.md) describe
the 12 fixed questions, free preflight, separate one-shot live approval,
workspace cost ceiling and interpretation of model judgments. This check
reuses the recorded PostgreSQL and dense rankings. It does not create
embeddings or change the search index.

#### Pointwise reranking (A.9.6)

The [paired pointwise diagnostic](pdf-shared-ranking.md#a96--pointwise-reranking-on-the-same-twelve-pairs)
uses the same questions and prompts with the full recorded RRF pool.
It has a separate one-shot budget and records grades for offline replay.

#### Production answer and evidence check (A.9.7)

The [product replay](pdf-shared-ranking.md#a97--production-answer-and-evidence-check)
reuses the two recorded pointwise selections. Its local review file contains
source text and generated claims. Never commit or publish it.

The [minimum-score comparison](pdf-shared-ranking.md#a98--minimum-score-1)
uses the same selections and production prompts after dropping score-zero
passages. The same handling rules apply to its separate local review file.

### Frozen baseline, scored December 14, 2026

Both runs used 131 document versions. The 30-case diagnostic subset uses five cases per
group, including known failures. It overlaps the full set and cannot serve as a blind test.

| Group | Cases | All targets found | Targets in RRF | Before preflight | Final targets |
|---|---:|---:|---:|---:|---:|
| Full set | 200 | 165/181 | 215 | 220 | 220/240 |
| Financial facts | 5 | 5/5 | 5 | 5 | 5/5 |
| Demand and outlook | 5 | 5/5 | 4 | 5 | 5/5 |
| Risks and constraints | 5 | 5/5 | 5 | 7 | 7/7 |
| Adjacent page probes | 5 | 0/5 | 8 | 3 | 3/10 |
| Comparisons | 5 | 5/5 | 8 | 10 | 10/10 |
| Insufficient evidence | 5 | Manual | — | — | — |

Final recall is the number of unique catalog targets matched across all answerable cases
divided by their total. Matching uses the frozen source, location, markers and any encoded
alternatives. A target counts once even if multiple chunks match. RRF includes every recorded
fusion rank. Structured additions may supply targets beyond this pool. The 19 negative controls
require manual review. Passage relevance is not exhaustively labeled, so precision and correct
abstention cannot be inferred. The median recorded context used 8 chunks and 15,614 characters.
Median historical elapsed time was 5,616 ms. Recorded model estimates totaled USD 0.000200,
excluding Pinecone charges.

The [second catalog review](second-whole-archive-retrieval-100.md) accepted equivalent
passages for all eight incomplete cases, yielding 90/90 versus 82/90 under the frozen markers.
Keep this judgment separate from the automatic score. In particular, a missing marker does
not establish missing evidence.

Seven missed targets had a selected passage one page away in the same source. Four were
already in RRF (1A26, 1A33, 2A27, 2A35). Two in 2A54 were on the previous page and one in
2A76 on the following page outside recorded RRF. Count each target once across directions.
These are opportunities to inspect, not proof of continuity. Before changing selection,
review topic and speaker boundaries, verify the actual needed spans on unseen transcripts,
and examine every displaced target. Use the SpaceX example only as a known regression case.

## Recorded evaluations

- [Expanded archive evaluation](expanded-archive-evaluation.md) summarizes the recorded retrieval,
  answer, and abstention outcomes across two 100-case catalogs and the five final targeted retests.
- [Retrieval progress on a second set of 100 questions](second-whole-archive-retrieval-100.md)
  records the improvement from 82 to 90 fully evidenced questions with reviewed equivalents
  in a single standard run after adding source-period follow-up and context reservation.
- [Whole-archive retrieval progress across 100 cases](whole-archive-retrieval-100.md) records
  the SQL speedups, scoped retrieval changes, and final standard-plus-Luna evidence coverage.
- [Lexical retrieval comparison across 44 cases](lexical-strategy-comparison.md) compares
  Weighted OR, Simple OR, and Websearch in archive Keyword search and fixed-vector RAG replay.
- [Quarter comparison follow-up](quarter-comparison-follow-up.md) records the improvement
  from 17 to 20 complete retrieval cases and the three targeted live answer checks.
- [Values of SEC tables](sec-tables.md) compares answers with and without the row, column
  and unit of each value: 23 instead of 5 of 32 table questions answered correctly.
- [Observation-date follow-up](observation-date-followup.md) records the targeted U03
  correction, unchanged eight-chunk context, successful abstention, and its verification limits.
- [November 17 RAG and archive-search evaluation](rag-archive-current-run.md) records the repeat
  of all 19 cases with Terra/Terra and additional hybrid discovery requests: nine complete
  answer cases, two of three expected abstentions, and the remaining date/search gaps.
- [First app run on public sources](first-app-run.md) covers archive search, cited answers, and
  abstention across 19 reviewed cases. It includes expected results, observed gaps, and timings.
- [Retrieval and reranking follow-up](retrieval-and-reranking.md) records the search
  experiments, the fixed-pool Luna comparison, and separate runtime checks.
- [Neighbor context app evaluation](neighbor-context-app-run.md) records the 19-case
  whole-archive run with bounded neighboring text and Terra/Terra, including remaining
  discovery and abstention-message gaps.
- [Individual and batched evidence checks](../docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)
  compares judgments, calls, latency, token use, and estimated cost on seven fixed synthetic
  statements using Luna.
- [M1.5 synthetic evaluation](../docs/14-m1-5-portfolio.md#3-recorded-evaluation-not-a-general-accuracy-claim)
  records the earlier source-unit and citation checks on a different corpus and model configuration.

## Portfolio baseline catalog

[Catalog v1](portfolio-cases-v1.json) records the original 19 questions, discovery filters,
document scopes, and expected outcomes. The nine answer cases specify evidence markers by source
and page. The three abstention cases include contextual landmarks for manual review. The whole-archive
replay used a more specific A06 query, which is recorded separately from the original question.

From `backend/`, score a local saved whole-archive retrieval export:

```shell
uv run --locked python -m scripts.score_portfolio_retrieval /path/to/saved-pools.jsonl
```

The command reads a JSONL export with all twelve research cases. Each row contains `case`,
`question`, `selector`, ordered selected IDs in `app`, and `candidates` with `id`, `title`,
`page` (or null for pasted text), and `text`. Keep saved candidate pools and passage text
local. The command makes zero database or provider calls and prints only evidence-marker ranks,
case IDs, selector versions, and input digests. A match requires the expected source title and
page and every marker in the same selected passage, with case and whitespace normalization.

The saved export describes selection **before generation preflight**. The eight-passage selection
can shrink when the app prepares the actual model input. Marker hits are a diagnostic for this
recorded extraction. Review alternate passages manually if their wording differs. The seven
discovery cases use their own search expectations. Grade abstention, answer completeness, and
actual citation support using an end-to-end run.

## Four-case app pilot

The pilot uses A05 (Citi financing), A06 (Inferize), A09 (operating ARR), and U03
(unreported November 6 ARR). It uses the original catalog questions and selected-document
scopes. The prepared bodies select Terra for both model roles and standard search. Start the
local API with the source-ID profile so it uses batched evidence checks. Record the code
revision and active RAG configuration with the results.

Create an ignored local JSON map from source aliases to the verified current
`document_id` and `document_version_id` of each reviewed original. Include `N-CITI`,
`N-INF`, `I-Q1`, `I-NEW`, and `X-CHANOS`. From `backend/`, prepare the request bodies
and preview the maximum number of provider attempts:

```shell
uv run --locked python -m scripts.inspect_portfolio_pilot /path/to/sources.json
```

Pass `--case A09` to print only that case's request body for the normal
`POST /api/v1/research-requests` endpoint. After checking the budget, submit that body once
to the local API and retain the unmodified SSE response. In the browser, the request and the
stream are visible in the Network panel. Inspect the saved response locally:

```shell
uv run --locked python -m scripts.inspect_portfolio_pilot /path/to/sources.json \
  --case A09 --stream /path/to/A09.sse
```

The inspector scores `research.context` after the application fits the input. It verifies
the document and version of each selected passage, reports marker ranks and terminal status,
and counts linked statements and citations. Open each citation and review the claim against
its original. Record citation validity, factual completeness, and provider usage separately.
The pilot requires correct source links, support for every published claim, and an
insufficient-evidence result for U03. Grade completeness separately.

Both commands are offline. The attempt preview assumes one submission per case and includes
the configured transient retrieval retry. The API applies its workspace budget to actual
provider reservations. Review available budget before submitting the pilot and record the usage
ledger afterward. Keep raw streams, local IDs, and unreviewed results out of Git.

## Weighted OR lexical retrieval experiment

Local source-ID research with RRF defaults to `weighted_or` for plain queries. A chunk
can match any query lexeme. Its score sums the inverse document frequency of each distinct
matched lexeme, where the corpus consists of the eligible chunks in the query's scope. The
formula is `ln(1 + (N - df + 0.5) / (df + 0.5))`, with `N` eligible chunks and `df` eligible
chunks containing the lexeme. Queries using explicit phrases, `OR`, or exclusions, and
queries outside the one-to-16-lexeme range, use the existing `websearch` strategy.
Evaluation profiles select the strategy explicitly. Keep `websearch` for runs that include
archive discovery, and select only research cases to evaluate `weighted_or` in the live runner.

The 2026-11-17 pilot replay used the original document scopes, the same saved Pinecone hits,
and the existing RRF and context expansion. The comparison measures ranks in the eight
selected passages before generation preflight. It made no provider calls.

| Case | `websearch` | `weighted_or` |
| --- | --- | --- |
| A05 · Citi financing | Size/lender at 1, maturity/spread at 5 | Size/lender at 1, maturity/spread at 3 |
| A06 · Inferize | Platform at 1 | Platform at 1, cold-start bottleneck at 7. GPU-idle mechanism appears at lexical rank 9 and stays outside the final selection. |
| A09 · Operating ARR | All three markers at 2 | All three markers at 3 |
| U03 · Missing November 6 ARR | September-only evidence at 7 | September-only evidence falls outside the selection. Neither variant showed evidence for November 6 in the reviewed scope. |

In a separate lexical-adapter control for D07, both strategies returned five stem matches in
the IREN scope and zero exact `Inferize` matches. The experiment measured retrieval only.
In a later fixed-vector replay of 36 research cases, Weighted OR increased the number of
expected targets in the final context from 40/55 to 46/55 and fully covered answer cases from
20/30 to 24/30. One previously complete case lost a target. The replay reused the original
document scopes and measured retrieval only. Archive-wide latency and answer quality remain
separate checks.

The [44-case comparison](lexical-strategy-comparison.md) adds Simple OR and measures archive
latency and final RAG evidence coverage on the later reviewed catalog.

## Exploratory query expansion pilot

The seven cases in [query-expansion-pilot.csv](query-expansion-pilot.csv) are selected
difficult cases from [retrieval-challenge-v1.csv](retrieval-challenge-v1.csv). They are
development examples with unverified answerability. Keep them separate from a held-out
quality gate. The manual expansions were written after inspecting prior results.

Run from `backend/`. Preview the paid experiments without provider calls:

```sh
uv run python -m scripts.expansion_pointwise
uv run python -m scripts.expansion_de
```

The first preview needs all 21 saved archive lists under `outputs/expansion-pilot/`.
Use the following live commands only with a reviewed public or synthetic archive.
The manual collector uses the local API on port 8000 and can issue 21 billable hybrid
searches. The other two commands use the development Compose stack.

```sh
uv run python -m scripts.expansion_pilot --collect-missing --confirm-public-synthetic
uv run python -m scripts.expansion_pointwise --execute --confirm-public-synthetic
uv run python -m scripts.expansion_de --execute --confirm-public-synthetic
```

- The manual collector fuses 20-hit lists with equal-weight RRF (k=60), breaks ties
  by chunk ID and writes comparison files. Without flags it reuses saved lists and
  regenerates those summaries. Use an empty pilot directory for a different corpus.
- Pointwise compares Q0 to Q0 plus both manual queries. Its journal checks the input
  signature and replays completed selections on resume. Pending reservations count
  toward the USD 0.20 cap. Partial scores never substitute for a completed trial.
- The automated run uses fresh Q0 results. D sees only the question. E sees the same
  question and up to four Q0 excerpts of 600 characters each. Each planner produces
  zero to two keyword and semantic query pairs. Both arms retain Q0. Each run creates
  a new timestamped directory under `outputs/` and has a USD 0.80 reservation cap.
  Pinecone fees are outside the model caps. A new run starts a new budget.
- The pointwise CSV reports reranking cost and latency only. See `usage.json` for
  automated run accounting and the per-arm JSON files for queries and candidate lists.
  The experiment stops before answer preflight, generation and verification.

On December 14, 2026 the automated pilot selected 16, 17 and 21 passages from
target titles for Q0, D and E respectively. A title match is a diagnostic only.
Manual review found partial support for the SpaceX reuse question in D and E,
and no fully supported answer across the seven questions. Several premises could
not be verified in the reviewed reports. Keep expansion experimental. For the next
comparison freeze independently verified evidence and judge new passages separately
from the reranker's own grades. Do not commit provider journals or source passages.
