# Retrieval experiments through December 15, 2026

**Reserve evaluation complete.** Weighted OR, full-pool Luna Pointwise and
expansion plus Pointwise covered **5, 9 and 10 of 10** answerable reserve cases. On the 35
answerable development questions, these variants covered **25, 30 and 32**
questions completely under the original scoring rules. The largest gain came
from reranking. Expansion recovered three additional cases and lost one relative
to Pointwise alone. The extra planning cost and the small sample matter.

This is an experiment record for `feature/adaptive-retrieval` through `c090b57`.
The [research module](../backend/src/investment_research/modules/research/README.md)
describes runtime behavior. The Gold runner and results are local evaluation
artifacts. A fresh checkout alone cannot reproduce those runs.

## How the benchmark evolved

The original 50 challenge questions had **no pre-verified answer key**.
The first baseline generated answers. Later retrieval runs reused the exact
same question texts with generation disabled. Gold v1 introduced a different
set of 50 questions with reviewed evidence references.

```mermaid
flowchart TD
    Q["Challenge · 50 questions without an answer key"] --> A["Original system · full answer baseline"]
    Q --> B["Retrieval only · six modes on the same 50"]
    A --> C["Inspect answer outcomes and missing evidence"]
    B --> D["Grade passages and simulate candidate cutoffs"]
    D --> E["Implement full-pool Pointwise and fallback"]
    E --> F["Retest all 50 · retrieval only"]
    C --> G["Inspect difficult cases and test expansion"]
    F --> G
    G --> H["Gold v1 · 50 reformulated questions with references"]
    H --> I["38 development cases · seven modes"]
    H --> J["12 reserved cases · three modes tested"]
    I --> K["Review equivalent evidence separately"]
```

The two 50-question sets use different success criteria. Compare systems
within each chart. A change between charts cannot measure improvement.

## What changed in the repository

| Area | Change | Commits |
| --- | --- | --- |
| Research UI | Token usage and estimated cost, spelling suggestions with user confirmation, final ranks on citation cards, search and model controls | `8d1d601`, `0e4f2a2`, `5779304`, `c57ba25` |
| Evidence | Require explicit support for unnamed customers. Attribute earnings claims to the cited document. Accept document attribution without a speaker name when the question does not require one. | `9595bb3`, `b3a644e`, `7ef28c4`, `f29a752` |
| Reranking | Monthly quota and workspace usage, full-pool Pointwise, fallback to standard selection, UI mode and notifications | `7b575ed`, `c92fd9e`, `e951c98` |
| Evaluation | Frozen offline baseline, challenge matrix, candidate diagnostics, relevance grading and replay | `88d3205`, `cf3464f`, `3622c5d` |
| Expansion experiments | Manual multi-query fusion, then question-only and first-pass-informed planning | `fdfcd13`, `c090b57` |

The historical SpaceX retest used answer prompt v25 and checker v9. Attribution
stopped being the disputed claim. The checker still required evidence linking
an ambiguous reference to compute demand. This motivated a retrieval investigation.

## Before Gold v1

### Earlier controls and archive-wide evaluation

- **November.** A fixed-vector replay moved complete coverage from 20/30 to
  24/30 with Weighted OR. The later [44-case comparison](lexical-strategy-comparison.md)
  found all 50 expected passages across 30 scoped answerable cases. Scope and
  reused vectors limit comparisons with live archive-wide search.
- **December 2–3.** The [first archive catalog](whole-archive-retrieval-100.md)
  went from 76/91 to 83/91 complete with standard retrieval. A targeted Luna
  follow-up recovered the outstanding targets. The [second catalog](second-whole-archive-retrieval-100.md)
  went from 82/90 to 90/90 with equivalent passages accepted. These catalogs
  later supplied the reference material for Gold v1.

### SpaceX diagnostic on December 14

An archive-wide question about demand and bottlenecks retrieved the turbine
constraint on page 10. Neither original search lane returned the direct compute
demand evidence on page 12. Page 13 alone left the referent unclear.

| Intervention | Observed result |
| --- | --- |
| Restrict to the webcast | Page 12 reached vector and RRF rank 10, outside the eight selected chunks. |
| Search all five company documents and fuse with archive search | Original question still missed page 12. Three external-source chunks disappeared. Their relevance was unresolved. |
| Ask about selling and renting capacity | Page 12 reached dense rank 2 and final rank 4. Page 10 was absent. |
| Fuse original, customer demand and rental queries | Both survived at final ranks 5 and 7 respectively for pages 10 and 12. Using all six expansions pushed page 12 to RRF rank 24. |
| Inspect the previous PDF page | The immediate predecessor failed. Text overlap among two eligible chunks recovered page 12 at rank 4 while page 10 stayed first. No additional provider call. |
| Replay listwise Luna | The historical selection used 29,002 characters. Fitting to 24,000 retained page 12 first, then model input preflight removed page 10. |

The previous-page rule remains a single-case simulation. Standalone OR can
switch the lexical path to Websearch. Changing it to AND did not recover page 12.
The case separates candidate loss, rank loss and model input trimming.

### Challenge matrix and Pointwise

The [50 challenge questions](retrieval-challenge-v1.csv) included five
insufficient-evidence probes. The initial end-to-end run used Weighted OR with
decomposition and Luna disabled. Sol handled generation and support checks.
It recorded 26 completed answers and 24 insufficient-evidence outcomes.
Without verified reference answers, these statuses cannot establish how many
answers were correct or how many abstentions were justified.

The next six retrieval-only modes completed 50 cases
each. Websearch, always-on decomposition, automatic decomposition, listwise Luna
and always-on decomposition with Luna changed the selected chunks on 41, 12, 3,
45 and 47 cases relative to Weighted OR. A changed selection has no inherent
quality direction.

### How often did the search find useful evidence?

Each method ran on the same 50 questions. A separate model graded each selected
passage. Each question counts once, according to its strongest passage.

![Best evidence found for each of the 50 questions](figures/challenge-50.svg)

**Pointwise found useful evidence for 38 of 50 questions, up from 31 with
Weighted OR.** Of those 38, 26 had direct evidence for at least one requested
fact and 12 had only indirect or incomplete evidence. The other 12 questions
had at most background information.

For example, a comparison of two companies can earn a direct match from one
company’s revenue alone. This test measures whether the search found a useful
lead. It cannot tell us whether the final answer was complete or correct.

The Pointwise retest reused C01–C50 without generating answers. Reranking usage
was unknown for the last four cases. A separate offline simulation used the same
grades to select and evaluate passages. It found useful evidence for 37 questions
with the top 20 RRF candidates, 40 with the top 30 and 41 with the full pool.
All three simulations retained standard candidates and skipped answer preflight.

#### Seven-mode source check

Each pair of counts shows **useful / direct** out of 50. Direct is a subset
of useful. The original model panel covered every selected passage. The second
screen used issuer and period filters, targeted excerpts and source spot checks
across 701 unique question–passage pairs. Pointwise came first (347 pairs),
then 354 additional pairs. The screen was unblinded and more detailed for
Pointwise. A title filter can miss retrospective statements. Treat these
counts as exploratory, especially the direct versus partial distinction.

| Search mode | Model | Second screen | Median seconds | Recorded USD for 50 |
| --- | ---: | ---: | ---: | ---: |
| Weighted OR | 31 / 17 | 25 / 14 | 5.72 | 0.000050 |
| Websearch | 31 / 18 | 23 / 15 | 5.60 | 0.000050 |
| Decomposition Auto | 32 / 17 | 26 / 14 | 5.60 | 0.003030 |
| Decomposition Always | 32 / 18 | 26 / 15 | 6.84 | 0.034518 |
| Listwise Luna | 35 / 22 | 27 / 19 | 12.04 | 0.052076 |
| Decomposition Always + listwise Luna | 35 / 22 | 29 / 20 | 13.79 | 0.108398 |
| Full-pool Pointwise | 38 / 26 | 34 / 23 | 14.95 | 0.104748 |

Costs sum recorded model estimates. Pinecone search was unmetered and four
Pointwise cases lack reranking usage. The last row understates potential cost.

The screen found no specific support in four model-positive Pointwise selections.
C31 and C43 lacked the requested allocation or financing evidence. C42 reported
cash flow without a mechanism. C45 described spending pressure without identifying
future obligations. C24 retained partial support despite a wrong-quarter hit.
Of the other 12 model negatives, 11 had no useful selected text and C20 had
an empty selection. Archive answerability remains unresolved for these 16 cases.

All nine additional screened hits relative to Weighted OR had a usable passage
in the original candidate pool. The snapshots do not isolate ranking from
budget trimming for those nine. Conversely, specific leads for C29, C44 and
C45 were absent from all seven pools. An Alphabet passage on future purchase
commitments missing for C45 appeared for C46. None of these counts measures
correct abstention or archive-wide recall.

**Decision.** Keep hybrid search with full-pool Pointwise and standard fallback
as the preferred research configuration. Keep the eight-passage and 24,000-character
limits. Leave expansion experimental and decomposition optional. The model
panel found no extra useful cases from adding always-on decomposition to listwise
Luna at higher cost. No runtime defaults changed in this review.

#### Evidence beyond the top 20

Joining the saved Weighted OR candidates to the grouped relevance grades by
question and chunk ID yielded 155 useful question–passage pairs (grade ≥ 2)
with an RRF rank. Of these, **48/155 (31%)** ranked below the top 20, including
**15/55** direct pairs (grade 3). The tail contained useful evidence for 31/50
questions. For C05, C07, C16, C23, C25 and C44 it contained all useful hits.
Three of the 48 pairs also appeared in the standard preflight selection, leaving
45 outside the earlier reranker input pool. This measures eligibility, not how
many passages would survive final selection. The calculation uses the original
challenge panel, independently of Gold v1.

The implemented Pointwise path grades deduplicated fused and standard candidates
in up to four groups of at most 20 passages and 52,000 serialized bytes each.
Ties keep input order. Selection skips oversized passages. Failure of any group
keeps the standard selection. A failed trial can still incur charges.

### Seven difficult questions and the reason for Gold

The [manual and automated pilot](README.md#exploratory-query-expansion-pilot)
used C08, C15, C17, C20, C25, C29 and C44. Manual fusion used equal-weight
RRF across hybrid lists. The automated planner generated zero to two pairs of
keyword and semantic queries. D saw the question alone. E also saw up to four
600-character excerpts. The original, D and E selected 16, 17 and 21 passages
from target titles. Manual review found partial support for SpaceX reuse in D
and E and no fully supported answer across the seven. Some question premises
could not be verified. This is why the next evaluation required evidence targets.

## Gold v1 protocol

- Rephrase 50 questions using previously reviewed references from 44 documents
  in a frozen inventory of 131 sources. The set contains ten questions each on
  facts, indirect evidence, outlook and multipart requests, five comparisons
  and five insufficient-evidence probes. The 62 reference assignments include
  near misses. Source versions are disjoint between splits. Prior exposure and
  selection from retrieved material limit independence.
- Use 38 development cases, including 35 answerable and three probes. Keep 12
  reserved, including ten answerable and two probes. Search the whole archive
  with questions only. Exclude reference labels and answers from search inputs.
- Start with up to 20 lexical and 20 dense results. Fuse with RRF, k = 60.
  Overlap and structured additions change pool size. The baseline recorded
  1,333 candidate entries across 38 cases, ranging from 20 to 42 per question.
  Select up to eight chunks within 24,000 characters, then apply generation input
  preflight. No answer generation or evidence checking in this matrix.
- Decomposition adds lexical queries. Auto detected seven explicit multi-goal
  questions. Gold expansion used question-only planning and retained the original
  query. It expanded 36/38 questions. The runner fused lists within each lane,
  kept up to 20 per lane and applied hybrid fusion. Both expansion arms reused
  the same plans. This differs from the earlier manual hybrid-list fusion.
- Recall is the mean fraction of required targets found per answerable question.
  RRF recall uses the ranked list before final selection. Complete coverage requires
  every target in the final context. A probe's near miss never proves abstention.

### Development results under the original rules

All seven modes completed 38 cases each with no omitted candidate pools.
Time is median elapsed seconds across 38 cases. Model estimates use reported
usage in USD for 38 questions. Pinecone fees are excluded.

| Mode | RRF @5 | @10 | @20 | Final recall | Complete | Seconds | Model USD | Luna fallback or skipped |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Weighted OR | 65.7% | 73.8% | 83.8% | 75.7% | 25/35 | 5.64 | 0.000038 | — |
| Expansion | 72.9% | 75.7% | 86.7% | 78.6% | 26/35 | 9.61 | 0.087380 | — |
| Auto | 65.7% | 72.4% | 82.4% | 75.7% | 25/35 | 5.70 | 0.007926 | — |
| Always | 62.9% | 75.2% | 81.0% | 71.4% | 23/35 | 7.02 | 0.037334 | — |
| Auto + Luna | 65.7% | 72.4% | 82.4% | 89.5% | 30/35 | 13.63 | 0.079108 | 3 |
| Weighted OR + Luna | 65.7% | 73.8% | 83.8% | 91.0% | 30/35 | 13.35 | 0.072273 | 3 |
| Expansion + Luna | 72.9% | 75.7% | 86.7% | 95.2% | 32/35 | 13.97 | 0.164285 | 0 |

All Luna rows here use Pointwise. The last row includes USD 0.087256 of shared
planning cost for a standalone estimate. Its observed run cost USD 0.077029
and its measured time excludes fresh planning. Each of the other Luna rows
has three attempts with unknown usage. Reservation amounts are budget controls.

Two separate runs explain earlier figures. The saved-pool Pointwise replay
reached 30/35 and 89.5% before model input preflight, with two probe fallbacks.
Its reranking-only timing cannot be compared to end-to-end retrieval. A local
Python BM25 experiment using unstemmed words reached 24/35 and 72.4% in 10.55 s.
Further BM25 runs were dropped. No PostgreSQL BM25 extension was evaluated.

### Equivalent evidence review on December 15

Expansion plus Luna recovered A16, A23 and A44 relative to Weighted OR plus
Luna, and lost A45 under the original markers. Inspection of the three incomplete
cases in the expansion arm identified four additional passages.

| Case | What the final context supported |
| --- | --- |
| A11 | Two other passages in the Inferize release explained model startup time and the cost of keeping spare GPUs running. |
| A43 | An executive statement in the same Supermicro release gave consolidated quarterly revenue. |
| A45 | The second page of the Lumentum release repeated the first page's adjusted EPS guidance. |

Applying the same four alternatives to all saved contexts produced the following
sensitivity analysis. The original scoring remains the primary comparison.

| Mode | Complete with alternatives | Final recall with alternatives |
| --- | ---: | ---: |
| Weighted OR | 26/35 | 77.1% |
| Expansion | 27/35 | 81.0% |
| Auto | 26/35 | 77.1% |
| Always | 25/35 | 74.3% |
| Auto + Luna | 31/35 | 92.9% |
| Weighted OR + Luna | 32/35 | 94.3% |
| Expansion + Luna | 35/35 | 100.0% |

![Original and revised complete coverage out of 35 for seven modes. Expansion plus Luna leads with 32 originally and 35 after review.](figures/gold-coverage.svg)

The alternatives were discovered by reviewing the winning arm. That choice can
favor it. The 35/35 result measures development-set evidence availability only.
No claim about answer accuracy, citation correctness or generalization follows.

## Reserved evaluation with frozen scoring

All 36 retrievals completed with full candidate capture and no Luna fallbacks.
Coverage uses the ten answerable questions and the original reference markers.
Median latency and estimated model cost cover all twelve requests per mode,
including fresh planning for expansion. Pinecone fees are excluded.

| Mode | Complete | RRF recall @20 | Final recall | Median | Model USD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Weighted OR | 5/10 | 80% | 50% | 5.69 s | 0.000012 |
| Weighted OR + Pointwise | 9/10 | 80% | 90% | 13.37 s | 0.023169 |
| Expansion + Pointwise | 10/10 | 100% | 100% | 17.14 s | 0.053849 |

Pointwise recovered A12, A25, A29 and A34. Expansion also recovered A07.
Neither step lost a previously complete answerable case. The incremental
expansion gain rests on one question. The control retrieved the near miss for
U03 only, both Luna modes for U05 only. The retrieval runs ended before answer generation. See `outputs/gold-v1/holdout/protocol.json` and
`outputs/gold-v1/holdout/batch-comparison.csv` for the frozen rules and results.

## Separate live abstention check

The five Gold v1 probes were submitted to the app's answer endpoint with Weighted
OR hybrid retrieval, Luna Pointwise and GPT-6.2 Sol for generation and evidence
checking. Query expansion and decomposition were off. All **5/5** saved terminal
events were `answer.insufficient`, matching the expected outcome for each case.

| Case | Requested detail absent from the reference evidence |
| --- | --- |
| U01 | Amazon Bedrock token count for Fortune 500 users |
| U02 | ASML price per NXE:3800E system |
| U03 | Absolute number of paid Game Pass accounts lost |
| U04 | Mean annual salary for permanent IREN Bundey positions |
| U05 | Exact commercial activation date for SpaceX EchoStar spectrum |

The five completed records in `outputs/gold-v1/abstention/U01.json` through
`U05.json` report estimated model costs totaling USD 0.081652. The first U02
request was interrupted and retried. Any cost of that interrupted request is
unknown. This follow-up does not change retrieval scores or establish answer
quality for the 45 answerable cases. It did not test expansion with generation.

## Next validation and local evidence trail

> **Closed on 2026-12-15.** The owner ended retrieval experimentation. Items 1–3 below are not
> scheduled; see [the product roadmap](../docs/16-product-roadmap.md#retrieval-experiments-are-closed)
> for how each is resolved. Gold v1 is frozen as the regression reference.

1. Compare Pointwise with and without expansion on additional unseen questions
   before choosing a default. Include costs and latency in the decision.
2. Review pooled alternative passages blind to mode. Preserve both original and
   revised scores.
3. Test answer accuracy and citation support on answerable cases and check
   abstention with expansion before recommending a default. Keep hybrid decomposition and cross-page
   neighbors experimental until a concrete failure justifies another comparison.

The following paths are local and ignored by Git. Keep raw passages and provider
journals out of version control.

| Evidence | Repository-relative location |
| --- | --- |
| SpaceX diagnostic | `outputs/spacex-retrieval-experiments-2026-12-14.md` |
| First end-to-end challenge run | `outputs/challenge-runs/baseline-20261214/results.jsonl` |
| Six retrieval modes and Pointwise retest | `outputs/challenge-runs/retrieval-20261214T134837Z/` and `outputs/challenge-runs/retrieval-20261214T165620Z/pointwise.jsonl` |
| Challenge and proxy grades | `outputs/challenge-runs/retrieval-20261214T165620Z/comparison.csv` and `outputs/challenge-runs/pointwise-cutoffs-v1.json` |
| Challenge source screen | `outputs/challenge-runs/review-50/mode-comparison.csv` and `reviewed-cases.csv` |
| Pilot review | `outputs/expansion-de-20261214T194344Z/quellenpruefung.md` |
| Frozen data and local runner | `outputs/gold-v1/manifest.json`, `outputs/gold-v1/batch.py` and `eval/local/retrieval-gold-v1.json` |
| Original scores and per-mode snapshots | `outputs/gold-v1/batch-comparison.csv` and `outputs/gold-v1/<variant>/snapshot.json` |
| Alternative evidence | `outputs/gold-v1/audit_alternatives.py` and `outputs/gold-v1/alternative-coverage.csv` |
