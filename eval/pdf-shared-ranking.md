# P3.1A.9 — PDF layout decision and answer check

## Offline result

Choose the existing SEC hybrid strategy for both formats. Keep Weighted OR
(with its existing fallback), dense retrieval and equal-weight reciprocal
rank fusion. Keep BM25 experimental. This decision adds no retrieval lane.

The paired-129-v1 recording covers 176 questions with 231 evidence targets.
Pasted text remained in the competition. Two unavailable, untargeted versions
were excluded before the paired capture. The validated local recording cost
24,754 micro-USD to collect. Offline replay costs zero. It contains ordinals
and marker matches, no source text or vectors.

Use the configured 20 candidates per lane, not the ten from the exploratory
comparison. Sum 1/(60 + rank), break ties by layout ordinal, then retain
the longest prefix fitting eight chunks, 24,000 characters and 256 citation
units. The snapshot uses exhaustive cosine and ordinal ties. Production
uses Pinecone and UUID ties. This replay excludes context expansion, model
reranking and answers.

| Measure | Single block | Shared preview |
| --- | ---: | ---: |
| Recall at 5 | 166/231 | 179/231 |
| Recall at 10 | 188/231 | 199/231 |
| Complete questions at 10 | 147/176 | 151/176 |
| MRR at 10 | 0.5530 | 0.5780 |
| Numeric markers at 10 | 158/197 | 169/197 |
| Retained targets | 182/231 | 198/231 |
| Complete retained questions | 142/176 | 150/176 |
| Retained numeric markers | 153/197 | 168/197 |
| Prefix limited by characters | 21 | 25 |
| Prefix limited by citation units | 0 | 1 |
| Total vectors | 10,957 | 3,050 |

The shared layout gained 21 retained targets and lost five. Inspect each
loss before rollout. The last column is the fused rank before truncation.

| Lost target | Old rank | New rank |
| --- | ---: | ---: |
| 1A57.1 | 2 | 14 |
| 2A10.1 | 5 | 16 |
| 2A29.2 | 8 | 14 |
| 2A50.1 | 2 | 28 |
| 2A70.1 | 3 | Absent from both top-20 lanes |

Two additional top-ten losses (1A02.1 and 1A33.3) were already beyond
the old context. The preview for 2A34 stopped after five chunks at the
citation-unit limit. Fewer vectors do not imply proportional embedding
savings. The paired inputs grew from 3,961,768 to 3,969,675 UTF-8 bytes.

## A.9.5 — One-shot paired Luna diagnostic

Run the free preflight from the repository root with the local M1.5 API
and PostgreSQL services running and the original A.9.4 recording available.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_answers)
```

Only with separate live approval for the exact cohort and cost cap, run
once. This command repeats all preflight checks before the first request.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_answers --live-approved-500000)
```

Both modes reject CI. Live mode records a workspace-specific technical
request before generation. Once that request exists, the trial cannot be
started again, including after a partial failure. Investigate the reported
stage and cost ledger before considering any further experiment.

Use the five loss cases, 2A34, three gains (1A38, 1A97, 2A54) and three
unchanged retained-target controls (1A22, 1A24, 2A07). Verify the frozen
question and corpus digests and current eligibility before reconstructing
each layout from canonical blocks. Fail closed on drift. Send only approved
public or non-sensitive questions and bounded passages, including competing
pasted text if eligible. Use identical prompts and budgets, no extra
retrieval, reranking, follow-ups, new embeddings or vector writes.

For each of 12 questions and each layout, allow one GPT-6 Luna answer and
at most one Luna support check. Limit the whole experiment to 48 requests
and USD 0.50 within the workspace monthly budget. Require a conservative
preflight with current configured rates and per-call reservations before
sending anything. Stop if the bound cannot fit or a call fails. No retries.
At the [configured Luna rates](../backend/src/investment_research/infrastructure/openai_models.py),
cap each call at 90,000 reserved input units including overhead, with
2,000 output tokens per answer and 1,000 per support check. For 24 answers
and 24 checks the reservation ceiling is USD 0.468. Reject over-limit
inputs before sending them. Do not silently shorten one arm to fit.
Keep the technical cost ledger, record aggregate metrics and case IDs only.

Alternate layout order across questions. Neither prompt identifies the
layout or supplies expected answers. Re-read the exact eligible source
spans for the answer, for the support check and before scoring. The second
call judges each claim against its cited passages for support, sign, value,
scale, unit and period. Count a numeric error as unsupported. An empty
answer counts as an abstention and skips the second call. Report counts
per layout, affected case IDs, median elapsed time and total booked cost.

These are model judgments using diagnostic prompts. They cannot establish
answer completeness, appropriate abstention or independently verified
numeric accuracy. Inspect the paired cases against the source before rollout.
Investigate every regression. Block promotion for unresolved citation
failures, new unsupported claims or numeric regressions. This targeted
sample is diagnostic, not an independent estimate across the archive.

### Recorded one-shot result

The owner reported a successful free preflight and 46 live calls for
18,521 micro-USD booked against a 468,000 micro-USD ceiling. The two
abstentions explain the skipped support checks. Do not repeat this run.

| Luna diagnostic | Single block | Shared preview |
| --- | ---: | ---: |
| Questions answered | 12/12 | 10/12 |
| Answers with no flagged claims | 5/12 | 6/12 |
| Claims judged supported | 9/18 | 8/13 |
| Claims flagged as unsupported | 9/18 | 5/13 |
| Quantitative claims flagged | 7/15 | 5/13 |
| Citations | 29 | 28 |
| Median elapsed time per question (ms) | 1,888 | 1,846 |

Both layouts had five quantitative flags on the ten questions answered
by both. The baseline had two additional flags on 2A10. The preview
abstained on 2A10 and 2A70. The latter had no baseline flags. On common
questions, quantitative flags disappeared for 2A50 and 2A07 and appeared for 1A57
and 2A54. A flag can mean insufficient cited evidence for a number.
It does not establish that the number is factually wrong. The aggregate
report cannot identify the precise claim or establish answer completeness.

The recorded Weighted OR and dense rankings show where to investigate.
All eight top chunks fit both context budgets in these four pairs.
Ranks are the first matching chunk per target. A dash means no match in
either top-20 lane. Target matches do not establish which spans were cited.

| Case | Single block ranks | Shared ranks | Preview outcome |
| --- | --- | --- | --- |
| 1A57 | 2, 1 | 14, 1 | New quantitative flag |
| 2A54 | —, — | 9, 7 | Unsupported in both layouts, quantitative flag only in preview |
| 2A10 | 5 | 16 | Abstained |
| 2A70 | 3 | — | Abstained |

**Activation remains blocked.** Investigate the two new quantitative flags
and the lost answer on 2A70. Independently verified answer accuracy,
production latency and a full pipeline comparison remain open. The
preview median includes two fewer support checks. A.10 may estimate
costs without activating a layout.

## A.9.6 — Pointwise reranking on the same twelve pairs

Use the twelve A.9.5 questions and the same recorded inputs, answer and
support prompts, eligibility checks and citation budgets. Grade the entire
deduplicated top-20-per-lane Weighted OR and dense pool, in recorded RRF
order. There are no extra lookups for neighboring chunks, no new embeddings,
no focus pins and no index changes. This isolates reranking on the recorded
pool. It does not reproduce live Pinecone retrieval or full chat behavior.

| Before reranking | Single block | Shared preview |
| --- | ---: | ---: |
| Passages across all twelve questions | 420 | 406 |
| Targets retained for answers | 11/21 | 13/21 |
| Targets present anywhere in the pool | 15/21 | 19/21 |

These are offline marker counts. In the preview pool 1A57.1, 2A10.1 and
2A54.1 can move into context. Neither 2A29.1 nor 2A70.1 can be recovered
from this pool. The pool count is an upper bound, not a measured Luna result.

Use the application's GPT-6 Luna pointwise adapter and selector with grades
0–3, stable RRF ties, at most four groups of 20 passages and 52,000 UTF-8
bytes each per arm. Retain up to eight chunks under 24,000 characters, then
stop before exceeding 256 citation units. Abort on incomplete grades.
The evaluation never substitutes the default context for a failed ranking.

Run the free preflight with the API and PostgreSQL running. It verifies
the current pool, planned groups, remaining reranking quota, cost ceiling,
one-shot identity and local recording destination.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_answers --pointwise)
```

Only with separate live authorization, run once. This repeats the preflight
before the first reservation. At most 96 ranking calls and 48 answer and
support calls share a USD 1.04 ceiling within the workspace monthly budget.
Do not repeat a live attempt after interruption or failure.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_answers --pointwise-live-approved-1040000)
```

The Git-ignored `local-docs/pdf-pointwise-a96/rankings.json` stores grades,
retained pool positions, case IDs, timing, costs and counts, linked to the
A.9.4 file checksum. It contains no passages, questions, generated text,
archive identifiers or vectors. The following replay needs neither Docker
nor provider access. Compare gained and lost targets with A.9.5, inspect
abstentions and claim flags separately, and keep activation blocked.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_answers --pointwise-replay)
```

### Recorded pointwise result

The local recording reproduced the reported 97 calls. The 51 grading
groups cost 53,096 micro-USD of the 71,181 micro-USD booked. The remaining
46 calls generated 24 answers and checked 22 nonempty answers. The
preflight ceiling was 682,343 micro-USD. No new provider calls were made
for replay. The first two columns below use the reported A.9.5 counts.

| Twelve selected questions | Single, RRF | Shared, RRF | Single, pointwise | Shared, pointwise |
| --- | ---: | ---: | ---: | ---: |
| Targets retained | 11/21 | 13/21 | 14/21 | 18/21 |
| Questions answered | 12 | 10 | 11 | 11 |
| Answers with no flagged claims | 5 | 6 | 4 | 4 |
| Claims flagged as unsupported | 9/18 | 5/13 | 9/17 | 11/17 |
| Quantitative claims flagged | 7/15 | 5/13 | 8/17 | 10/17 |
| Median elapsed time per question (ms) | 1,888 | 1,846 | 4,132 | 4,089 |

Both pointwise arms retained all targets for nine questions and abstained
on 2A70. In the shared arm, pointwise recovered six targets and displaced
1A57.2. It recovered 2A10.1 and 2A50.1, yet the checker flagged every
claim on those two questions. On 1A97 the shared arm retained all four
targets and received three quantitative flags. The single-block arm
retained none of the four and received no flags for three claims.
The benchmark checks marker presence, while the model reviews only the
passages cited by the answer. Neither independently establishes correctness.
The recording omits answer text and claim-to-passage links, so it cannot
isolate extraction, attribution, generation or grading errors.

### Exploratory offline cutoff

Discarding already selected passages graded 0 or 1 without backfilling
gave the following results on the same twelve questions. Character counts
refer to full chunk text before citation formatting.

| Measure | Single block | Shared preview |
| --- | ---: | ---: |
| Selected passages before → after | 96 → 50 | 94 → 58 |
| Selected characters before → after | 163,148 → 87,462 | 194,172 → 111,168 |
| Retained targets before → after | 14 → 14 | 18 → 18 |

Requiring grade 3 also lost 2A29.2 in the shared arm. A grade-2 threshold
is a follow-up hypothesis. No answers were generated with this filter.

## A.9.7 — Production answer and evidence check

Replay the twelve A.9.6 pairs in the same order, without a grade cutoff.
Use the local M1.5 application's GPT-6 Luna generator and batched support
evaluator, including the production catalog, prompts, attribution context,
budget fitting, exact source checks and final revalidation. No additional
retrieval, embeddings, grading, chat history or live index writes are involved.

The active PDF contract binds one candidate to one original block. Expand
each recorded selection to those blocks in order and verify each packed
text digest. Temporary candidate ranks describe that replay order. The
32-source ceiling and the production report and metadata filters can
reduce the context further. Count these reductions separately. This
measures the current answer stage on recorded selections. It cannot
establish end-to-end equivalence to a future packed PDF index.

The free preflight runs with `(cd backend && .venv/bin/python -m scripts.compare_pdf_product)`.
The separately authorized one-shot mode uses `--live-approved-1000000`.
Allow at most one answer and one support batch per arm, 48 requests
and USD 1.00 within the monthly budget. Roll back temporary retrieval
and evidence rows, retaining only the technical request and cost ledger.
Never retry a paid attempt. Treat the owner-only, Git-ignored file
`local-docs/pdf-product-a97/review.jsonl` as sensitive. It contains questions,
input passages, generated statements, source references and support decisions.
The offline summary reads that file without an API connection.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_product --summary)
```

### A.9.7 recorded result

The approved run completed 44 calls for 25,479 micro-USD with answer prompt
`m1-5-citable-units-en-answer-prompt-v27` and validation profile
`m1-5-document-attribution-batch-validation-v11-gpt-6-luna`. Both arms had
one empty catalog (2A70) after report filtering. Neither made a provider
call for that case. No further paid attempt is authorized.

| Twelve selected questions | Single block | Shared preview |
| --- | ---: | ---: |
| Statements passing validation | 17/19 | 17/18 |
| Questions with validated claims | 9/12 | 10/12 |
| Accepted answers matching the expected core figures on review | 8/12 | 10/12 |
| Target markers in the final model context | 13/21 | 18/21 |
| Median generation and validation time (ms) | 1,878 | 2,055 |
| Cost (micro-USD) | 12,470 | 13,009 |

Review compared the retained claims with the frozen expected answers,
allowing equivalent units and rounding. This is a manual review of the
same diagnostic sample, not an independent factual accuracy estimate.
All 68 proposed citation ranges, including those on rejected statements,
matched the corresponding context text. Exact text alone does not establish
that a claim answers the question or that its citations support it.

- 1A97 exposed a metric mismatch. Single-block citations supported explicitly
  adjusted margins, while the reference required reported margins. The shared
  answer gave all four expected values and cited the periods and metrics.
- 2A50 passed only with the shared layout. The single-block proposal cited
  tax rates without establishing the relevant outlook period. The shared
  proposal included the outlook and the tax assumptions.
- 2A29 failed in both arms. The extracted chart text did not establish the
  association between the two figures and the requested cash flow metric.
- 2A70 lost the single-block target during report filtering. The shared pool
  already lacked that target. Investigate report matching separately.

The shared preview hit the original-block ceiling on 2A34 (32 of 202)
and 1A97 (32 of 49). On 1A38 the catalog retained 22 of 24 blocks. The
counts across both arms were 270 of 482 blocks. Do not attribute changes
from A.9.6 solely to prompts. Catalog construction, attribution and the
validation procedure changed as well. Keep the product profile unchanged.
Keep activation blocked pending a claim-level review, particularly 1A97.

## A.9.8 — Minimum score 1

Filter the saved A.9.6 selections by their original pool grades. Keep scores
1–3 in order without backfilling, before expansion to source blocks. All
24 selections retained at least one passage. Use the same questions, order,
catalog limits, Luna answer prompt v27 and batch validation v11 as A.9.7.
This comparison changes only the diagnostic selector. It does not change
the application or index.

The separately authorized run used 44 of 48 calls and 22,467 micro-USD
of the 1 USD ceiling. It reused the embeddings and reranking results.
The technical request has its own identity and duplicate guard. No further
paid attempt is authorized. Keep the owner-only, Git-ignored review file
`local-docs/pdf-product-a98/review.jsonl` private. Read its aggregate results
offline with the following command.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_product --minimum-score 1 --summary)
```

| Twelve selected questions | Single block, all → ≥1 | Shared preview, all → ≥1 |
| --- | ---: | ---: |
| Selected passages | 96 → 71 | 94 → 69 |
| Source blocks in final context | 88 → 64 | 182 → 143 |
| Target markers in final context | 13/21 → 13/21 | 18/21 → 18/21 |
| Statements passing validation | 17/19 → 18/19 | 17/18 → 14/15 |
| Questions with validated claims | 9/12 → 10/12 | 10/12 → 10/12 |
| Accepted answers matching expected core figures on review | 8/12 → 9/12 | 10/12 → 10/12 |
| Median generation and validation time (ms) | 1,878 → 1,724 | 2,055 → 1,919.5 |
| Cost (micro-USD) | 12,470 → 10,805 | 13,009 → 11,662 |

No individual target marker was gained or lost. All 72 proposed citation
ranges matched their context text. As in A.9.7, the manual comparison
allows equivalent units and rounding. The same small sample has been
used repeatedly and cannot establish general accuracy.

- Single block gained validated answers on 2A29 and 2A50. The 2A29 answer
  matched the expected figures, though the chart text remains ambiguous.
  The 2A50 citations now include the outlook period. On 2A54 validation
  caught an incorrect cash flow figure and direction. On 1A97 the answer
  again used adjusted margins instead of the requested reported margins.
- Shared preview retained the same ten validated answers by question.
  It still failed on 2A29 and both arms had empty catalogs on 2A70.
  The source payload was unchanged for eight shared cases, including
  1A97 (six accepted statements became two) and 1A22 (one became two).
  Both retained their expected core figures. Statement counts depend on
  how the model groups claims even with identical sources.

The smaller context is promising for cost. Keep activation blocked.
This run does not establish a causal accuracy improvement.

## A.13 — PDF-only acceptance

**[A.13.12 decision](#a1312-pdf-rollout-decision) — hold activation and migration.**
Retrieval improved. The first paired answer
check identified a failure on 2A34 involving evidence from two tables.
The [A.13.4 replay](#a134-paired-replay) recovered this case but left
two questions without validated claims in the replacement layout.

### Retrieval

A.9 also packed five pasted documents from 37 chunks into seven. A.12
updates only PDFs. Keep all 37 competing text chunks identical on both
sides of this comparison. The same 124 PDF versions and five pasted
versions compete for all 176 questions. The resulting layouts contain
10,957 and 3,080 chunks including pasted text.

Use equal-weight reciprocal rank fusion of PostgreSQL Weighted OR and
exact cosine ranks, each with depth 20. The stored BM25 ranks are unused
here. This isolates retrieval before reranking or answer generation. The
embedding capture completed 717 batches for 24,726 micro-USD within the
100,000 micro-USD ceiling. The live search index was untouched.

| Metric | Existing | PDF replacement |
| --- | ---: | ---: |
| Targets at 5 | 166/231 | 180/231 |
| Targets at 10 | 188/231 | 199/231 |
| All targets at 10 | 147/176 | 151/176 |
| MRR at 10 | 0.5530 | 0.5763 |
| Numeric marker targets at 10 | 158/197 | 169/197 |
| Targets after context limits | 182/231 | 198/231 |
| All targets after context limits | 142/176 | 150/176 |
| Catalogs shortened by the citable unit limit | 0 | 1 |

The context estimate applies the eight-chunk, character and citable unit
limits. Numeric markers measure retrieval only. The local Git-ignored
recording uses a separate schema and cost identity. The following replay
reads only ranks, matching IDs, lengths and trial metadata.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_hybrid --replay-pdf-only)
```

### Source and recovery checks

The local A.9 audit checked both answer profiles, the frozen questions,
version and page, reconstructed source text and exact quote offsets for
68 proposed references in A.9.7 and 72 in A.9.8. All 140 matched, including
quotes attached to rejected claims. Only the original A.9.7 format predates
the minimum score field. The offline audit of these earlier recordings is
available through `scripts.verify_pdf_acceptance --local-archive` from the
backend working directory with local archive access.

Synthetic PostgreSQL tests exercise the actual replacement path with fake
providers. They caught missing speaker and question context and missing
page units for table rows after a heading. The fixed path checks both
generation and support validation. It excludes staged or stale candidates,
retains old answer links after switching, denies foreign access, and
revokes both generations on deletion. Repeated purge reuses its receipt.
Existing recovery checks exercise failed indexing with the prior search
still active and independent progress across selected PDFs.

### A.13 paired answers on joined candidates

Use the A.13 ranks for the same twelve questions, alternating which layout
runs first. Luna grades the fused pool pointwise with a minimum score of 1.
Keep the selected PDF members together through the production catalog,
answer generation and batch validation. The replay uses the existing first
chunk as a temporary database key, rechecks the original members, their
order, version, run, page and digest, and binds them to the joined text
in memory. The first chunk alone cannot certify later quotes. Temporary
retrieval and answer transactions roll back. Only technical accounting
persists in PostgreSQL. The active index stays unchanged.

The one approved run used 50 ranking calls and 44 answer and support calls.
Ranking cost 52,914 micro-USD. Total Luna cost was 76,646 micro-USD within
the separate 1,040,000 micro-USD ceiling. Keep the owner-only review file
private. Use the local summary command for an offline audit.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_packed --summary)
```

| Twelve diagnostic questions | Existing | PDF replacement |
| --- | ---: | ---: |
| Target markers in final context | 13/21 | 18/21 |
| Questions with validated claims | 9/12 | 10/12 |
| Statements passing validation | 15/17 | 20/22 |
| Exact proposed quotes within one member | 36/36 | 47/47 |
| Median generation and validation time (ms) | 1,877.5 | 1,978 |

Exactness checks include rejected proposals. The marker check measures
each member separately. Neither proves which column a number belongs to.
These questions are a repeated diagnostic sample. Grades and answers can
vary between calls. Do not infer general accuracy from one extra answer.

- 2A34 regressed. The existing answer used the earnings release. The
  replacement proposed the expected GAAP figures but cited rows on page 6
  together with a Non-GAAP header on page 1. Both claims failed validation.
- 2A29 gained an accepted answer with the expected amounts and direction.
  The chart labels remain ambiguous. Check the original chart before
  treating this as an independently verified improvement.
- 2A54 gained an accepted answer. The baseline validator incorrectly
  rejected the difference between 925.3 and 652.2 million. Both proposals
  gave the correct decrease of 273.1 million.
- 1A97 again passed validation with adjusted margins in the baseline.
  The replacement used the expected reported margins.
- 2A70 had zero sources after report filtering on both sides. Inspect
  matching before generation. No answer provider was called for this pair.

### A.13.1–3 corrections

1. For 2A34 the release already contained self-contained prose on page 1.
   Generation v28 receives a request-local PDF alias and physical page.
   Prefer direct evidence and require coherent page, table and reporting
   basis for rows and their headers. Validation receives the page as well.
2. For 2A70 an empty manual company named Meta shadowed Meta Platforms.
   For an exact tickerless short name with no active documents anywhere
   in the workspace, allow a unique ticker match whose longer name starts
   with the same word. Require at least four ASCII letters. Only reviewed
   links within the candidate set qualify. No stored associations change.
3. For 2A54 provide a signed decimal difference for a single matching-scale
   dollar pair in the claim. The v11 support prompt still requires both
   endpoints and the correct periods, scale and metric from exact quotes.
   The arithmetic hint cannot validate a claim by itself.

### A.13.4 paired replay

Freeze the original A.13 Luna grades and selected positions at minimum
score 1. Check the rank digest, reconstruct both layouts and reapply
current report eligibility. Of 135 selected candidates, 118 reached
the final catalogs across 24 cases. No embedding or ranking calls ran.
The paired run made 46 generation and validation calls for 24,847
micro-USD against a 1,000,000 micro-USD limit. One empty catalog required
neither call. Inspect the private report offline without provider access.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_recheck --summary)
```

| Same twelve questions | Existing | PDF replacement |
| --- | ---: | ---: |
| Target markers in final context | 14/21 | 18/21 |
| Questions with validated claims | 12/12 | 10/12 |
| Statements passing validation | 19/19 | 17/18 |
| Exact proposed quotes within one member | 38/38 | 47/47 |
| Median generation and validation time (ms) | 1,891.5 | 1,876 |

- 2A34 passed on both sides using only page 1 for the proposed citations.
  Both layouts also passed 2A54 with a decrease of 273.1 million.
- 2A70 recovered one eligible source on page 19 in the existing layout.
  None of the seven selected replacement candidates survived filtering.
  A.13.5 corrected the initial diagnosis. The target report was present
  before reranking, but page 19 was absent. Keep report eligibility intact.
- 2A29 proposed the expected endpoints in both layouts. The replacement
  cited only page 14 and the checker rejected ambiguous chart alignment.
  The existing layout cited pages 14 and 9. Verify the chart independently
  before counting this as a factual regression.
- 1A97 still illustrates the limits of validation. The existing layout
  passed with adjusted margins of 10.1% and 12.8%. The replacement used
  the expected reported margins of 9.9% and 12.7%.

Hold activation and migration. These repeated cases diagnose failures.
They cannot establish overall accuracy or isolate the effect of one
prompt change. Investigate page recall for 2A70 and the chart on
2A29 before another promotion decision. Paid trials require new approval.

### A.13.5 offline diagnostic

The local report compares all twelve pairs using the A.13 ranks and
A.13.4 answers. The first step needs separate approval to read the
129-version cohort. Run it once if the bindings do not already exist.
It stores candidate identifiers, grades, pages, member order and digests
without document text. The second step reads local files only. Neither
step calls a provider. Both outputs are exclusive, owner-only files in
the Git-ignored `local-docs/pdf-hybrid-a13/` directory.

```sh
(cd backend && .venv/bin/python -m scripts.pdf_diagnostics --capture-local)
(cd backend && .venv/bin/python -m scripts.pdf_diagnostics)
```

Open `diagnostics-a135.html` locally. Keep it private. It includes
questions, benchmark answers, source text, model output and judgments.
Each panel expands to show source quotes, reviewer reasons, candidate
ranks, grades and the final text. Amber navigation links flag missing
targets, incomplete validation or differences in adjusted terminology.
The latter is a review hint. A human must still check the metric.

| Fate of each of the 21 target markers | Existing | PDF replacement |
| --- | ---: | ---: |
| Target document version outside the fused pool | 1 | 1 |
| Version present, target page outside the pool | 1 | 1 |
| Page present, required markers absent from those candidates | 4 | 0 |
| Matching candidates all scored zero | 1 | 1 |
| Lost to selection limits or later context preparation | 0 | 0 |
| Reached the generation context | 14 | 18 |

- 2A70. The existing page 19 hit ranked first in dense search, third
  after fusion and scored 3. The only replacement hit for this version
  was page 8, second in Weighted OR and sixth after fusion. It scored 0.
  The saved top 20 per lane cannot reveal the rank of page 19 below that cutoff.
- 1A57. The second target reached fusion rank 1 in the replacement layout
  and scored 0. The baseline hit at fusion rank 1 scored 3. Other passages
  still produced accepted claims in both layouts.
- 2A29. Neither pool contained the version for the first target. The
  second target reached both contexts. The rejected chart attribution
  requires independent visual review.
- 2A54. BM25 alone found the baseline targets at ranks 4 and 5. Both
  appeared in the replacement context without BM25. This comparison
  supplies no general recommendation to add another search lane.

All 135 selected candidates were reconstructed in the original order.
The 118 retained sources matched their version, page, ordered blocks and
text digest. Of the 17 omitted candidates, seven can be attributed to
report filtering and five to input limits by inference from the control
flow. Five remain ambiguous. The report never assigns an exact rule to
those five. Raw search scores, original page images and full validator
inputs cannot be recovered from these recordings. The active profile
and search index are unchanged.

### A.13.6 page recall and reranker stability

The approved one-time read reconstructed both layouts from the 129
versions. For 2A70 and the second target of 1A57, follow the original
block ID and verify the full text at the member offset. Expand the
Weighted OR SQL over temporary tables and run FTS5 in memory. All four
top-20 lists for each lexical method reproduced the saved order.
The dense ranks still stop at 20. No new vectors or grades were requested.

| Target and layout | Characters | Blocks | Weighted OR | BM25 | Dense | Fusion | Luna |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2A70 existing | 646 | 1 | 44 | 54 | 1 | 3 | 3 |
| 2A70 replacement | 1,481 | 5 | 49 | 92 | >20 | Outside pool | Unscored |
| 1A57 existing | 3,256 | 1 | 1 | 25 | 1 | 1 | 3 |
| 1A57 replacement | 3,256 | 1 | 3 | 5 | 6 | 1 | 0 |

**2A70.** The page 19 passage survived intact with 519 characters before
it and 316 after it. Only dense search had supplied this passage in the
existing layout. Both the embedded text and competing candidates changed.
The saved ranks cannot isolate their effects. The replacement passage
was fourth among Weighted OR hits from its own version when restricting
the global order after scoring. This is a retrospective diagnostic.
It does not establish a rank under recomputed document frequencies.
Test a separate report-scoped lane using only the actual question and
eligible workspace metadata. Never use benchmark aliases for selection.

**1A57.** Both reconstructed inputs put the identical page 1 text first
in the first group of 20. The group payloads differed. The production
pointwise adapter requests one score per ID and disables truncation.
The saved results do not explain why Luna changed its grade. Group
composition and independent model variability remain confounded.

| Same question, version, page, ordered blocks and digest | Shared passages | Changed grade | Lost eligibility | Gained eligibility |
| --- | ---: | ---: | ---: | ---: |
| 2A70 | 32 | 2 | 1 | 1 |
| 1A57 | 26 | 5 | 2 | 2 |

Eligibility uses minimum grade 1 before chunk and character limits.
Differences are observations, not adjudicated errors. Keep the existing
cutoff. To test repeatability, compare repeated identical payloads with
controlled changes to the other passages under separate cost approval.

Read the saved aggregate and A.13.5 bindings locally with no database
access. The optional `--capture-local` mode requires fresh archive
authorization and refuses to replace an existing capture.

```sh
(cd backend && .venv/bin/python -m scripts.diagnose_pdf_losses)
```

### A.13.7 Luna pointwise stability

Replay the four frozen A.13.5 candidate lists for 1A57 and 2A70 using
the production Luna pointwise prompt and grouping. Verify active sources,
ordered blocks and text digests before grading. Five rounds rotated the
starting condition. Each round used eight original groups plus four
reordered copies of the first 1A57 group. The approved trial completed
60 calls for 82,725 micro-USD against a 360,000 micro-USD cap. It generated
no answers or embeddings and left the index unchanged.

| Identical requests across five rounds | Positions | Grade varied | Both zero and positive |
| --- | ---: | ---: | ---: |
| 1A57 existing | 38 | 1 | 0 |
| 1A57 replacement | 39 | 2 | 2 |
| 2A70 existing | 39 | 5 | 1 |
| 2A70 replacement | 38 | 6 | 5 |
| Total | 154 | 14 | 8 |

Each position counts once per layout. At minimum grade 1, eight positions
(5.2%) changed eligibility at least once before selection limits. Among
58 passages shared across layouts, five passed in a majority of rounds
in only one layout. Three of these passed five times in one layout and
zero times in the other. The surrounding passages and positions can both
change between layouts.

**1A57, second target.** The previous 3 versus 0 difference did not recur.
The controls preserved all 20 passages in the group. Reverse kept the
target first and reversed the other 19. Last moved the target to the end
without changing the relative order of the other 19. Remap IDs to their
original positions before comparing eligibility.

| Order | Existing target grades | Replacement target grades | Majority flips vs original, existing / replacement |
| --- | --- | --- | --- |
| Original | 3 3 3 3 3 | 3 3 3 3 3 | — |
| Reverse | 3 1 1 3 1 | 3 3 3 3 3 | 3 / 0 |
| Last | 3 3 3 3 3 | 3 3 3 3 3 | 1 / 2 |

The target cleared the cutoff in all 30 ratings. Other passages changed
majority eligibility after reordering. No control produced a unanimous
change across all five rounds. Variation under identical inputs limits
what these two selected questions can establish about order effects.
The trial measures repeatability, not answer correctness.

**2A70, Meta.** Page 19 scored 3 in all five existing-layout rounds.
The replacement pool contained no page 19 passage. Changing the cutoff
cannot recover it. Keep minimum grade 1 and activation blocked. Evaluate
report-scoped retrieval separately using only eligible metadata and the
question, with independent checks for ambiguous report requests.

The owner-only, Git-ignored trial report contains scores, group sizes,
condition IDs and accounting metadata. Summarize it locally with the
frozen bindings and question set, without database or provider access.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_stability --summary)
```

### A.13.8 Report-scoped retrieval

**Offline experiment.** Keep the application, active index and minimum
grade unchanged. The original 176 questions, 129 versions and 231 target
passages use the A.13 PDF-only ranking snapshot. Read titles and reviewed
company links alongside eligible blocks in one workspace-scoped read-only
snapshot. Require the original corpus and question digests.

Use the existing explicit citation request and title-period matchers.
Resolve the issuer within the paired PDF cohort using exact names,
tickers or a ticker of at least four characters matching the first word
of the company name. Require one company and one single-company report.
This experiment cannot establish uniqueness outside the cohort. Benchmark
aliases, expected answers, page numbers and target markers are available
only for scoring.

For eligible requests run PostgreSQL Weighted OR on the original question,
computing term frequencies within the whole report before limiting results.
Keep the first four global lexical hits, insert up to eight report hits,
then refill from the global list in order. Deduplicate and cap at the
original lexical count. Fuse with the unchanged dense top 20 using the
existing equal-weight RRF. Keep original results for unsupported syntax.
The pool is the complete union before reranking, with at most 40 hits.

**Full comparison.** 145 questions lacked a recognized single reference.
Of the other 31, 18 lacked a matched issuer, two had an issuer ambiguity,
one had no matching report and three had ambiguous reports. Seven resolved
to reports containing at least one target each. One used lexical fallback,
leaving six questions with a local search.

| Layout | Top 5 | Top 8 | Top 10 | Pool |
| --- | ---: | ---: | ---: | ---: |
| Existing | 166 → 166 | 183 → 183 | 188 → 188 | 208 → 209 |
| Replacement | 180 → 180 | 198 → 198 | 199 → 200 | 222 → 222 |

Only 2A63.1 crossed a measured cutoff. It entered the existing pool at
rank 12 and moved from 13 to 9 in the replacement. No target dropped
out at these cutoffs, though some individual ranks worsened. For
example, 1A10 moved from 11 to 13 in the existing layout. Replacement
Recall@10 rose from 86.15% to 86.58%. These counts measure retrieval
before the model or any answer validation.

**Separate Meta diagnostic.** The original matcher treated a Q3 2026
follow-up call transcript and the earnings call transcript as possible
matches for 2A70. Preserve the full comparison above. In a separate
one-question check, exclude titles marked as follow-ups when the
question explicitly asks for an earnings call. Leave multiple remaining
reports unresolved. Use the reviewed title match to select the version.
Reconstruct its contiguous chunk positions from saved fusion hits,
checking document, version, run, page, ordered blocks and text digest.

| Page 19 target | Original fusion | Report-only Weighted OR | Revised fusion |
| --- | ---: | ---: | ---: |
| Existing | 3 | 1 | 1 |
| Replacement | Absent | 2 | 11 |

Rank 11 admits the replacement passage to the reranking pool. Its grade
and final selection remain unknown. The call distinction was designed
after inspecting this case. Check it on independent examples before any
product change. No model calls, new embeddings or archive writes occurred.

Read both private, text-free reports without database access. A new
`--capture-local` requires separate authorization for the full comparison
and refuses to overwrite the previous recording.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_reports)
```

### A.13.9 Earnings call selection and citation checks

Keep the A.13.8 full comparison as the control. For explicit earnings
call requests, exclude titles marked as follow-ups before testing for a
single eligible report. In the A.13.9 v2 experiment the remaining title
must identify an earnings call or earnings conference call. A synthetic
test showed that a lone investor day, results video or generic transcript
could otherwise be selected. Keep ties and unclear titles on the global path.
Do not infer the original call from a question that also mentions a
follow-up. Do not select by evaluation alias, expected page or answer.

Synthetic checks cover six title spellings, ambiguous main transcripts,
multiple issuers, a missing main call, a different year and generic call
requests. The offline replay compares all decisions to the original
resolver and checks unchanged cases against the prior ranking report.
Count other call requests separately from the known 2A70 example.
Preserve only the two revised 2A70 pools as ordered block identifiers,
source metadata and text digests. The ordinary question set supplies
the question at replay time.

The paired test uses the same pointwise minimum grade 1 for both layouts.
Check the source again before grading and verify the exact selected
members against the generation context. Report the target's fusion rank,
grade, selection rank, context membership and citations attached to
accepted statements separately. Count a target citation only when the
entire quote falls inside the original block containing the expected
marker. A neighbouring block can belong to the same packed passage.
Report separately how many of those exact quotes contain the full
normalized marker. Stop if duplicate statements with identical wording
were only partially accepted and their references cannot be distinguished.
Review the content of both answers against the source before drawing
conclusions about coverage.

The local archive comparison and the live question pair each require
separate approval. Only the latter uses providers. Keep both reports
private and Git-ignored. Neither path activates a new search profile.

**Offline result.** The single replay used 176 questions, 129 versions
and 231 target passages. Only 1A80 and 2A70 changed from ambiguous to
resolved. Both selected reports contained the expected target. Of the 13
call requests besides 2A70, two resolved, nine lacked a matched issuer,
one had an ambiguous issuer and one had an ambiguous report. Only 1A80
independently exercised a new resolution.

| Target | Existing rank, A.13.8 → A.13.9 | Replacement rank, A.13.8 → A.13.9 |
| --- | ---: | ---: |
| 1A80.1 | 9 → 1 | 2 → 2 |
| 2A70.1 | 3 → 1 | Absent → 11 |

| Targets retrieved, A.13.8 → A.13.9 | Top 5 | Top 8 | Top 10 | Full pool |
| --- | ---: | ---: | ---: | ---: |
| Existing | 166 → 167 | 183 → 184 | 188 → 188 | 209 → 209 |
| Replacement | 180 → 180 | 198 → 198 | 200 → 200 | 222 → 223 |

No target dropped out at these cutoffs. The replacement top-ten gain for
2A63.1 over global retrieval was already present in A.13.8. The new
2A70.1 hit at rank 11 became available to the reranker beyond the top ten.

**Paired Luna result for 2A70 only.** The trial used the exact question
and both ordered 39-candidate pools from the reviewed capture. At minimum grade 1,
each answer received three passages. The page 19 target scored 3 and
ranked first after reranking in both layouts.

| Check | Existing | Replacement |
| --- | ---: | ---: |
| Statements accepted / proposed | 1/1 | 1/2 |
| Exact quotes across all proposals | 2/2 | 2/2 |
| Accepted citations in the target block | 2 | 1 |
| Accepted quotes containing the full marker | 1 | 1 |

Both accepted answers covered the two expected measures, running jobs on
off-peak or spare capacity and using smaller models. The evidence check
rejected an additional inference-efficiency claim in the replacement.
Its exact quote is included only in the proposal count. This single
question cannot establish general answer quality or reranking stability.

The offline run used zero provider calls. The paired run booked 5,548
micro-USD of the 150,000 micro-USD limit across eight calls, including
four pointwise groups. No new embeddings, index writes or activation.
Read the saved summaries locally without repeating either test.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_calls && .venv/bin/python -m scripts.compare_pdf_call_answers)
```

### A.13.10 Cash flow chart review

**Decision for 2A29.** Both A.13.4 proposals gave the correct amounts
and direction. Only the existing layout delivered a validated answer.
Keep that difference in answer availability. The replacement lost no
numeric accuracy on the proposed endpoints. Keep the original automated
verdicts and the manual review separate.

**Independent check.** The evaluation snapshot lacked original digests.
All three local PDF hashes matched the SHA-256 digests of the active
archive versions in the same workspace. We inspected the presentation
offline and checked each quarter's release separately.

| Source | Observation |
| --- | --- |
| S130, physical page 14 | The left chart measures operating cash flow in USD millions. Its middle bar is Q1 FY2027 at 638.8 and its right bar is Q2 FY2027 at 605.5. The adjacent chart measures capital return. |
| S130, physical page 9 | The cash flow panel reports 606 million and a 5% sequential decrease, both rounded. |
| S052 and S054, physical page 1 of each | The respective quarterly releases independently state the two exact amounts in prose. |

The change calculated from the displayed amounts is −33.3 million USD,
or approximately −5.21% relative to Q1. Page 9 supports the rounded
percentage. The absolute difference in the replacement proposal is a
calculation from the endpoints.

**Evidence path.** Both candidate pools lacked S052. Both generation
contexts contained the expected S054 passage. Neither proposal cited
either release. The existing proposal cited pages 14 and 9 of S130.
The replacement cited two passages on page 14. The flattened text mixes
values and quarter labels from two charts. It lacks the horizontal
positions that associate each number with a bar. Independent inspection
can confirm the values without giving the text validator that information.

The following command reads the recorded rankings, bound blocks and
A.13.4 answers locally. It emits no document text. Source numbers are
local to each layout. A target match requires the recorded version,
page and full normalized marker in one verified quote. An alternative
source can support a correct answer without matching that benchmark.

```sh
(cd backend && .venv/bin/python -m scripts.pdf_diagnostics --case 2A29)
```

Prioritize retrieval of both periods' explicit statements and check
whether the answer cites them. Keep chart interpretation in P3.1B. No change
to scoring, prompts, validation or the active index. No provider calls.

### A.13.11 Reported and adjusted margins

**Decision for 1A97.** The question requests reported net sales and gross
margin for two fiscal quarters. Both A.13.4 answers passed statement
validation. Only the replacement answered both quarters on the requested
basis. The existing answer explicitly labelled its margins non-GAAP.
Record a scope error for that answer even though its citations support
the adjusted values. Preserve the recorded validation outcomes.

All four local PDF hashes matched their active archive versions in the
same workspace. An isolated check of page 1 of both earnings releases
confirmed the four expected passages. The two presentations label their
gross margins non-GAAP on the cited pages.

| Quarter | Release net sales | Release gross margin | Presentation revenue | Presentation non-GAAP gross margin |
| --- | ---: | ---: | ---: | ---: |
| Q3 FY2026 | $10.2 billion | 9.9% | $10,243 million | 10.1% (page 9) |
| Q1 FY2027 | $19.9 billion | 12.7% | $19,946 million | 12.8% (page 12) |

The presentation amounts round to the release amounts at the displayed
precision. The margins differ by 0.2 and 0.1 percentage points. The
reported increase was 2.8 percentage points versus 2.7 on the adjusted
basis, calculated from the displayed figures.

**Where the answers diverged**

- Existing layout. Only the Q3 margin marker reached the candidate pool,
  at fusion rank 38. It scored zero. The other three markers were absent
  even though the pool contained passages from the right pages. Neither
  requested margin appeared in the generation context. Both accepted
  statements cited the presentations.
- Replacement. The two release passages ranked first and fourth after
  fusion. Both scored 3 and entered the context first and second. Both
  adjusted figures were also available. The accepted quotes covered all
  four expected release markers, each on the correct version and page.

**Why both passed.** The generator marked each answer complete. The
support check received the statements and their evidence. This comparison
does not specify an observation date, so the optional observation question
was absent. The coverage check accepted the generator's completeness
assessment once all statements passed. That leaves a gap between support
for an explicitly labelled metric and fulfillment of the requested basis.

The offline trace counts accepted statements that explicitly mention an
adjusted gross margin when the question asks for reported gross margin
only. It separately counts statements where the same adjusted percentage
appears in an attached quote. The counts were 2 and 2 for the existing
layout, 0 and 0 for the replacement. This narrow wording check flags cases
for review. It cannot certify the accounting basis or period on its own.

```sh
(cd backend && .venv/bin/python -m scripts.pdf_diagnostics --case 1A97)
```

Keep the evidence checks intact. For rollout, assess question fulfillment
separately. When only adjusted figures are supported, the reported part
must remain unanswered. This review used saved outputs and no new provider
calls, prompt changes or index writes.

### A.13.12 PDF rollout decision

**Keep `m1-source-block-v1` active.** Retain `shared-blocks-preview-v2`
as the PDF candidate. Keep single and batch submission and worker promotion
disabled. The comparison improved retrieval but lost two delivered answers.
The [rollout criteria](README.md#p31a9-paired-offline-chunking-comparison)
also require production-equivalent retrieval and end-to-end measurements.
This decision uses existing recordings and reviews only.

#### Evidence for the decision

Use the [PDF-only comparison](#retrieval) with 124 PDFs and five unchanged
pasted documents. The twelve [A.13.4 pairs](#a134-paired-replay) share the
same generation and validation profiles and pointwise cutoff of 1. They
were selected for diagnosis and repeatedly inspected. Keep the results
of the later report-scoped experiment separate.

| Measure | Existing | PDF candidate |
| --- | ---: | ---: |
| Retrieval@5, before reranking | 166/231 | 180/231 |
| Retrieval@10, before reranking | 188/231 | 199/231 |
| MRR@10 | 0.5530 | 0.5763 |
| Numeric markers@10 | 158/197 | 169/197 |
| Projected vectors including unchanged text | 10,957 | 3,080 |
| Exact proposed quotes in a single member | 38/38 | 47/47 |
| Statements rejected by the support check | 0/19 | 1/18 |
| Questions with at least one accepted statement | 12/12 | 10/12 |
| Delivered answers matching the requested core figures, manual review | 10/11 | 10/11 |
| Median generation and validation, 11 common contexts | 1,866 ms | 1,924 ms |
| Generation and validation cost, 11 common contexts | $0.011961 | $0.012327 |

**Question fulfillment.** Compare accepted statements with the requested
metric, period, basis, direction and reference figures, allowing equivalent
units and rounding to the reference precision. Count a missing answer as
a miss. The eleven quantitative questions exclude only the qualitative
2A70. This is a review of core figures. It cannot certify every secondary
claim or estimate an archive-wide unsupported-claim rate.

| Cases | Finding |
| --- | --- |
| 1A22, 1A24, 1A38, 1A57, 2A07, 2A10, 2A34, 2A50, 2A54 | Both delivered the requested core figures. For 1A57 alternative evidence survived despite a missed target marker. |
| 1A97 | Only the candidate delivered both reported margins. The existing answer accurately cited adjusted figures and missed the requested basis. |
| 2A29 | Only the existing layout delivered the answer. The candidate proposed correct figures. Its sole statement failed support validation because the flattened chart did not establish the alignment. |
| 2A70 | Only the existing layout delivered the two requested measures. The candidate had an empty context. A.13.9 recovered the passage with a separate retrieval change on one live question. That result cannot replace the original pair. |

**Cost and latency.** Compare the same eleven questions for which both
layouts had input, keeping the rejected answer in the comparison. The
empty 2A70 catalog skipped generation and support. Including it makes the
candidate look cheaper and faster in the original twelve-question summary.
The candidate used 58 ms more at the median and $0.000366 more in total.
The 71.9% reduction in projected vector count does not establish embedding
or migration savings. The replay used exact cosine and ordinal ties.
It did not measure the complete production path through Pinecone.

Read the saved comparison locally. The `paired` section reports availability
changes by case and the common-context costs and times. The recorded live
flag and costs refer to A.13.4. This command makes no provider calls.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_recheck --summary)
```

#### Reopening the decision

1. Evaluate one fixed search configuration on both layouts. Check that
   explicit earnings calls remain distinct from follow-ups and that both
   quarterly releases can supply direct evidence for cash flow. Keep the
   chart checks and minimum score intact.
2. Compare the same questions end to end, including retrieval, reranking,
   validation, latency and booked costs. Review new losses, unsupported
   claims and numeric errors. Check whether each answer addresses the
   requested basis even when every citation is valid. The scope check is
   useful to both layouts. No change to provider inputs is approved here.
3. Keep the [source and recovery checks](#source-and-recovery-checks) in
   force. Separate approval is required for live evaluation, activation
   and a budget for replacing existing PDFs.

### A.14 Report selection in research

The process-local `ApiCompositionOptions(report_scope=True)` experiment
uses the same issuer, title and merge functions as A.13.9. It defaults
to off. There is no HTTP switch, change to archive discovery, reindexing
or new provider request. Use the same option on both sides of a future
paired comparison.

For page-context RRF, preserve ticker case on the original effective question.
Skip generated subqueries. Apply the supplement only to Weighted OR with
valid terms, an explicit dated quarterly reference and more than four
global hits. Explicit web syntax and the existing term limit keep their
ordinary fallback. Read PDF metadata across the eligible scope, including
versions absent from the global top hits. Require one reviewed issuer and
one single-issuer report. For an explicit earnings call, distinguish follow-ups
and require a clear main call title. Keep global results on ambiguity or
if more than 256 reviewed PDF links would have to be considered.

Reapply workspace, active version, processing, document, company, attribution
and date eligibility before computing frequencies within the selected PDF.
Keep the first four global hits, insert up to eight local hits and refill in
global order. Deduplicate by chunk ID and retain the original count. Overlaps
keep their global raw score. Fusion uses ranks. The mixed reader validates
chunk membership for both reads. Each focus scope and post-reranking check
repeats resolution within its own eligible documents. The recorded selector
suffix `:pdf-report-v1` identifies the enabled policy including fallback runs.
The dense lane, RRF weights, grade threshold and evidence rules stay fixed.

In the synthetic PostgreSQL fixture six follow-up hits fill the global
limit. Both readers recover the main call at rank five. An excluded main
call, duplicate qualifying title or incomplete catalog leaves the scoped
control unchanged. These checks cover candidate selection. The A.13.12
answer and rollout gates remain open.

### A.15 and A.16 Evidence and question coverage

Defer the proposed preference for quarterly release prose. Keep the same
ranking rules across metrics. Carry the adjacent cash-flow charts in 2A29
into P3.1B and P3.1C to test whether a citation can establish which value
belongs to which period.

The [experimental batch profile](../docs/13-m1-5-rag-quality-plan.md#batched-statement-support-in-the-local-api)
checks each claim against its citations, then evaluates the supported
claims together against the question. This uses the same model call.
The server can downgrade complete coverage or reject the answer. Preserve
the distinction between a supported fact and an answer on the requested
basis. The default application profile stays unchanged.

### A.17 Paired comparison

Use the 124 PDFs and five unchanged pasted texts from A.13. Compare both
layouts with A.14 report selection, Weighted OR and the saved exact-cosine
rankings at equal RRF weights. Nine questions resolved to one report.
Rebuild any previously unseen supplemental chunk's size and citation units
from the matching local blocks before freezing the pools. The initial local
capture stopped on a missing size before any provider request.

| Before Luna | Existing | PDF candidate |
| --- | ---: | ---: |
| Targets at five | 167/231 | 180/231 |
| Targets at ten | 188/231 | 200/231 |
| Questions with all targets at ten | 147/176 | 152/176 |
| MRR at ten | 0.5633 | 0.5784 |
| Targets in the full pool | 209/231 | 223/231 |

Within each layout, adding report selection lost no target at five, ten
or in the pool. It added 1A80.1 at five and 2A63.1 in the existing pool.
For the candidate it added 2A63.1 at ten and 2A70.1 in the pool.

The paired diagnostic used the same twelve previously inspected questions,
Luna pointwise minimum 1, generation prompt v28 and fulfillment v1. Both
layouts had context on all twelve questions. The two experimental changes
apply to both arms. Changes since A.13.4 cannot be attributed to either
change alone.

| Diagnostic measure | Existing | PDF candidate |
| --- | ---: | ---: |
| Target markers in the answer context | 14/21 | 20/21 |
| Exact proposed quotes inside a single member | 40/40 | 37/37 |
| Accepted statements | 18/20 | 18/20 |
| Complete / partial / no delivered answer | 9 / 1 / 2 | 10 / 1 / 1 |
| Delivered answers matching requested core figures | 8/11 | 10/11 |
| Median generation and validation | 2,381.5 ms | 2,407 ms |
| Median sum of ranking, generation and validation per question | 4,711 ms | 4,198.5 ms |
| Generation and validation cost | $0.012864 | $0.013243 |

The 98 calls cost $0.078348 including $0.052241 for ranking. Timing
excludes retrieval and embedding. Marker counts measure context availability.
Exact ranges establish quote location. Neither metric alone establishes
whether the answer addressed the question.

Apply the A.13.12 core-figure review to the eleven quantitative cases.
Count missing answers as misses. Both delivered the requested figures on
1A22, 1A24, 1A38, 2A07, 2A10, 2A34, 2A50 and 2A54. The existing layout
answered 2A54 with alternative evidence despite missing both target markers.
Review the remaining cases individually.

| Case | Outcome |
| --- | --- |
| 1A57 | Only the candidate established the requested consolidated operating income for both periods. The existing quotes left the consolidation basis unclear. |
| 1A97 | The existing answer supplied revenue and adjusted margins. The coverage check marked it partial. The candidate supplied the requested reported margins and revenue in both periods. |
| 2A29 | Both missed one target and withheld the answer. The correct values appeared in proposals, but flattened chart text left their period alignment ambiguous. |
| 2A70 | Both retrieved the target. The existing answer gave both requested measures. The candidate's proposed link between the measures and compute efficiency failed support. The remaining accepted statement was general and the answer was partial. |

The two private files in `local-docs/pdf-hybrid-a13/` remain outside Git.
`selection-a17.json` binds the pools to the saved rankings. The probe checks
the approved trial digest before provider access. `review-a17.jsonl` contains
private excerpts and judgments. Read aggregate results without provider calls
or archive access using the following command.

```sh
(cd backend && .venv/bin/python -m scripts.compare_pdf_rollout --summary)
```

### A.18 Rollout decision

**Hold.** Keep `m1-source-block-v1` active. Leave report selection, the new
assessment, PDF replacement and worker promotion disabled by default.
The candidate gained two complete answers and lost one. Meta demonstrates
why counting any accepted statement as a success hides a regression.
The twelve cases are a diagnostic set with repeated prior inspection.
They cannot establish an archive-wide accuracy improvement.

Retain the shared candidate for the next comparison. Check the Meta citation
in context and revisit Marvell with chart and table evidence. Use an
independent question sample and measure the production-equivalent route
including Pinecone, full latency, costs, lost answers and unsupported claims.
Keep the existing source, rollback and recovery gates. Activation and a
migration budget each require separate approval.
