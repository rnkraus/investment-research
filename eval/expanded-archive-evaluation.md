# Expanded archive evaluation

By December 8, 2026, the latest reviewed records covered **181 answerable cases and
19 insufficient-evidence cases** across two 100-case catalogs. The expanded archive
contained 131 searchable document versions.

## Retrieval

The whole-archive retrieval runs used PostgreSQL Weighted OR, OpenAI
`text-embedding-3-small`, Pinecone, and reciprocal rank fusion. The final context
held up to eight chunks. A case counted as complete when every expected evidence
target reached the final context. Reviewed equivalent passages could satisfy the
same target when they supported the fact and met the source requirement.

| Catalog | Standard retrieval | With targeted Luna follow-up |
| --- | ---: | ---: |
| First 100 cases | 83/91 answerable cases with all targets | 91/91 after reranking the eight misses |
| Second 100 cases | 90/90 answerable cases with all targets | Standard run result |

The second catalog improved from 82/90 to 90/90 with reviewed equivalents. The final
standard run took a median of 5.58 seconds per case. The retrieval reports preserve
the configurations, target counts, and comparisons.
[First catalog](whole-archive-retrieval-100.md) ·
[Second catalog](second-whole-archive-retrieval-100.md) ·
[Lexical strategy comparison](lexical-strategy-comparison.md)

## Answer and abstention outcomes

| Outcome | Latest reviewed records |
| --- | ---: |
| Accepted answers | 181/181 |
| Expected abstentions | 19/19 |

The total combines different revisions, model pairs, and targeted retests. The
latest records comprise 153 app executions and 47 live-model evaluations using
saved contexts. The review includes a wording variant for the Inferize mechanism
question. Some cases served both to diagnose failures and to check fixes. A single
full run at a fixed revision remains open.

### First-pass results and follow-ups

These records track selected batches from the Terra pilot through the Sol follow-up runs.
The additional Sol questions had already been evaluated for retrieval before their answer
runs. Each row describes its own questions, model pair, and scoring procedure.

| Batch | Answer / evidence-check models | Cases | First-pass outcome | Follow-up |
| --- | --- | ---: | --- | --- |
| Dec 5 · live pilot | GPT-5.6 Terra / GPT-5.6 Terra | 15 | 8/12 answerable cases met the review criteria. 3/3 expected abstentions. | Initial app baseline. |
| Dec 7 · answer model trial on recorded contexts | GPT-6.2 Sol / GPT-5.6 Terra | 50 | 45/50 accepted with the requested parts covered. Four rejected and one abstention. | 43/50 met the stricter detail rubric. One case used freshly retrieved context. |
| Dec 7 · additional live questions | GPT-6.2 Sol / GPT-6.2 Sol | 20 | 18/20 met the content and citation review. | Two evidence rejections were recorded for diagnosis. |
| Dec 8 · additional live questions, answer prompt v18 | GPT-6.2 Sol / GPT-6.2 Sol | 21 | 21/21 met the content and citation review. | No reruns in the batch. |
| Dec 8 · next live batch, answer prompt v18 | GPT-6.2 Sol / GPT-6.2 Sol | 20 | 20/20 met the content and citation review. | No reruns in the batch. |
| Dec 8 · next live batch, answer prompt v18 | GPT-6.2 Sol / GPT-6.2 Sol | 20 | 16/20 met the content and citation review. | Four evidence rejections were recorded for diagnosis. |
| Dec 8 · additional live questions on one revision | GPT-6.2 Sol / GPT-6.2 Sol | 25 | 24/25 accepted by the application's evidence checks. One run-budget interruption. | 25/25 accepted after retrying the interrupted case with the same code and research settings. |

All listed Sol runs used low reasoning. The 25-case batch used whole-archive hybrid retrieval
with Luna reranking disabled. The retry addressed an execution interruption, and the 25/25
score records application acceptance. The other rows explicitly identify where the answers
were also reviewed against the catalog and citations. These batches describe performance on
the tested archive and question sets. They use different case mixes and configurations.

### Final five targeted retests

The final retests used GPT-6.2 Sol with low reasoning for both generation and
evidence checking, with standard hybrid retrieval over the whole archive.

| Case | What the retest established |
| --- | --- |
| Financing terms | A passage from the same document version added maturity and the initial interest spread to the context. |
| Deal status across quarters | The answer distinguished the acquisition agreement from completion and cited both quarterly updates. |
| Reported and adjusted gross margin | The answer used one passage containing both percentages for the requested quarter. |
| Relative timing in an earnings call | The answer distinguished shipment start from expected system availability and used the call's dates to establish the quarter. |
| Explicit GAAP basis | The first retest selected the correct releases and figures. The checker rejected the unlabeled quotes. After the selector prioritized explicitly labeled GAAP rows, the answer cited a row from each release and the checker accepted the comparison. |

The five-case run produced four accepted answers before its reservation ceiling
stopped the final check. The two follow-ups focused on the remaining GAAP case.
Recorded model usage for these three runs totaled an estimated USD 0.157,
excluding Pinecone query charges.

## Why the default moved to GPT-6.2 Sol

GPT-6.2 Sol with low reasoning became the default for answer generation and evidence checking
after targeted trials showed better results on some previously difficult cases at a similar
cost to GPT-5.6 Terra. In the Inferize trial, Sol produced a complete answer accepted by the
Terra evidence checker after an earlier Terra answer had been rejected.

In a separate matched check of eight claims, both models made **8/8** expected support
judgments. Estimated model usage for the batch was **USD 0.01510 for Sol** and **USD 0.01548
for Terra**. Those costs apply to the evidence-check pilot. End-to-end cost varies with token
usage and the number of calls. [Sol model and pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol) ·
[Terra model and pricing](https://developers.openai.com/api/docs/models/gpt-5.6-terra)

Future evaluations will compare the Sol baseline with **GPT-6.1 Terra** and **GPT-6 Luna** to
see whether either can meet the same quality requirements at a lower cost. The small Terra 6.1
evidence-check pilot scored 7/8, so the follow-up should cover more cases. Evaluate answer
generation and evidence checking separately on the same saved contexts. Compare factual
coverage, citation support, abstention, latency, and cost per validated answer. A comparison
with models from other API providers is also a candidate for later evaluation.
[OpenAI model catalog](https://developers.openai.com/api/docs/models/all)

## Inspect a run

The local evaluator records each evidence target's lexical, vector, fused, and
final rank when available. It also reports rejected statements with individual
reasons, token usage, and estimated costs. Use the evaluation guide to prepare a
profile, preview its budget, and reproduce the reporting workflow with an
approved corpus. [Evaluation workflow](README.md)
