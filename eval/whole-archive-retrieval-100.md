# Whole-archive retrieval progress across 100 cases

The December 2–3, 2026 evaluation began with a run stopped after 50 of 100 cases.
The final standard retrieval run found every expected passage for **83 of 91 answerable
questions**, up from **76 of 91** in the first completed run. Luna reranking recovered all
remaining targets across the eight outstanding questions in a separate follow-up.

## Setup and scoring

- The catalog had **91 answerable cases and nine insufficient-evidence cases**. The archive
  contained **131 searchable document versions** throughout the compared runs.
- Research searched the whole archive with automatic company prioritization. Cases used
  the original questions, with zero manual company, document, or date filters.
- PostgreSQL Weighted OR and Pinecone dense retrieval with `text-embedding-3-small`
  supplied up to 20 candidates each to equal-weight reciprocal rank fusion with `k = 60`.
  The standard selector used page and neighbor follow-ups, with query decomposition off.
  The final context was capped at eight chunks and 24,000 characters.
- The scorer matched each expected target against its reviewed source, location, and text
  markers in the final post-preflight context. A question was complete when every target
  matched. A reviewed equivalent passage could satisfy the same target without increasing
  the denominator.
- The reported coverage totals use the **133 targets for answerable questions**. The nine
  insufficient-evidence cases went through retrieval and remain outside these totals.
  The evaluation ended at context preparation, before answer generation and evidence checking.

## Results

| Run | Cases recorded | Answerable questions with all targets | Answerable targets in final context | Median per recorded case |
| --- | ---: | ---: | ---: | ---: |
| First attempt, stopped after 50 cases | 50/100 | 44/50 | 74/81 | 39.85 s |
| First completed standard run, after SQL optimizations | 100/100 | 76/91 | 111/133 | 5.61 s |
| Final standard run, with scoped retrieval improvements and reviewed alternatives | 100/100 | 83/91 | 123/133 | 5.69 s |
| Luna reranking on the remaining eight cases | 8/8 | 8/8 | 14/14 | 12.13 s |
| **Combined evaluation, standard first and Luna only for misses** | **100 unique cases** | **91/91** | **133/133** | Separate run times |

Across the same first 50 cases, the first completed run kept the original **44/50**
complete questions and **74/81** targets while reducing median elapsed time to **5.67 s**.
The two completed standard runs took **11 min 28 s** and **12 min 33 s**. The final standard
run gained seven complete questions, and every previously complete question remained complete.

## Changes and what each check established

| Change | Verification |
| --- | --- |
| **Unfiltered Weighted OR query plan.** Fix the join order for the ranking statement inside a read-only savepoint, then restore the session setting. | Local lexical probes dropped from about five seconds to under 90 ms with identical results. A targeted live retest of A05 and A53 kept both final contexts and showed that A53 still spent most of its time elsewhere. |
| **PDF neighbor lookup.** Materialize the predecessor and successor keys for the selected anchors before checking canonical eligibility. | In a read-only comparison with identical saved anchors, A53 returned the same four neighbors in **9.4 ms**, down from **28.6 s**. A05 returned the same two neighbors in **8.8 ms**, down from **37.8 ms**. These measurements cover the neighbor query. |
| **Initial Luna comparison.** Retry all 15 misses from the first completed run. | The original rubric went from **4/26 to 9/26 targets**, with five newly complete questions. Luna ran for 12 cases. Three candidate payloads exceeded the 52,000-byte input limit and used standard selection. |
| **Bound oversized Luna pools.** Remove the lowest-ranked extra RRF candidates until the serialized input fits and keep the standard selection available. | A33 and A53 preserved their target candidates in the local probe. Both sent a Luna request in the live retest. A33 rose from **1/3 to 2/3** targets under the original rubric and A53 from **0/1 to 1/1**. |
| **Explicit quarter and metric coverage.** Recognize shared ordinal wording such as “first and third quarters.” Within the scoped reports, prefer the requested currency and growth basis or the reported and adjusted EPS values. For net sales and gross margin comparisons, reserve evidence for both metrics in each quarter. | Fixed-candidate replays gained both targets in each of A98 and A99 and all four targets in A97, using the same eight-chunk limit. |
| **Single-quarter follow-up.** Scope numeric or descriptive requests to the resolved company, reporting quarter, and explicitly requested call when applicable. Allow a descriptive transcript match without a quantity. Prefer a reported profitability percentage directly linked to its stated driver when the question asks for both. | Fixed-candidate replays brought the expected passages into the top eight for A67, A71, A86, and A87. The full standard rerun confirmed these four gains and the three quarter-comparison gains. |
| **Reviewed equivalent passages.** Accept five additional source-and-location matches across A33, A63, and A86 while keeping their original questions and expected facts. | Rescoring earlier Luna recordings counted the already present equivalent evidence and made all three cases complete in their respective recordings. Rescoring the first completed standard run kept its **76/91** questions and **111/133** targets. |

The SQL changes preserve the ranking and eligibility rules for their operations.
The targeted probes, fixed-candidate replays, and live runs measure different stages
and workloads. The [search adapter guide](../backend/src/investment_research/infrastructure/search/README.md)
and [research module guide](../backend/src/investment_research/modules/research/README.md)
describe the implemented behavior.

## Final targeted rerank

The remaining standard misses were **A05, A10, A26, A33, A42, A53, A63, and A80**.
All ten missing targets already appeared in the standard RRF pool at ranks 9–18.
The follow-up kept the same code, corpus, catalog, and RAG settings and changed the
reranking setting to Luna. The recorded input ranks matched in five of eight cases
and varied in three. All eight reranker calls succeeded and every expected target
reached the final context. The subset improved from **4/14 to 14/14** targets.

The eight-case pass took **1 min 58 s**. Its median rose from **5.62 s** under standard
retrieval to **12.13 s** with Luna. Estimated model usage for both final passes was
**USD 0.0161**, based on provider-reported usage and the application's price configuration.
The two passes recorded 108 retrieval observations, including the eight repeated cases,
and zero execution failures. Pinecone query charges and provider invoices are outside
the usage estimate.

The combined score describes a reviewed **standard run followed by an explicit rerank
of known misses**. It measures coverage on a development catalog reused during tuning.
Automatic routing, answer quality, citation quality, abstention, and performance on
held-out questions remain separate measurements.

## Local records

The run manifests, frozen catalog and profile, per-case journals, snapshots, and HTML
reports are kept under ignored `outputs/`. The reviewed 100-case catalog and run profiles
are local. This summary records aggregate measurements without copying document passages
or runtime identifiers into the repository.
