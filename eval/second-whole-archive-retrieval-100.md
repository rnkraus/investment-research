# Retrieval progress on a second set of 100 questions

On December 3, 2026, the final standard retrieval run found complete evidence for
**90 of 90 answerable questions** after including reviewed equivalent passages.
The initial standard run found complete evidence for 82 of 90 under the same review.
The final result comes from one completed run with Luna reranking disabled.
This catalog is separate from the [first 100-case catalog](whole-archive-retrieval-100.md).

## Setup and scoring

- The second catalog comprised 90 answerable questions with 107 evidence targets,
  plus 10 questions with deliberately insufficient evidence. The three full runs
  used the same 131 searchable document versions, catalog, and retrieval profile.
- PostgreSQL Weighted OR and Pinecone dense retrieval with `text-embedding-3-small`
  supplied up to 20 candidates each to RRF. Automatic company prioritization and
  page and neighbor follow-ups were enabled. The runs used the whole archive with
  no manual filters. Query decomposition was off.
- Coverage measures the final post-preflight context, limited to eight chunks
  and 24,000 characters. The automatic score uses the original source, location,
  and text markers. The reviewed score also credits previously checked passages
  that substantiate the same fact and satisfy the question's source requirements.

## Full-run results

| Standard retrieval configuration | Original targets complete | Complete with reviewed equivalents | Targets found with reviewed equivalents | Median per case |
| --- | ---: | ---: | ---: | ---: |
| Initial baseline | 75/90 | 82/90 | 98/107 | 5.65 s |
| After source-period follow-up and paired-amount checks | 78/90 | 86/90 | 103/107 | 5.59 s |
| After reserving qualifying RRF evidence | **82/90** | **90/90** | **107/107** | **5.58 s** |

The final run completed all 100 cases in **9 min 28 s** with zero execution failures.
It made 100 query embedding calls and 100 Pinecone queries. Estimated model usage
was USD 0.0001, with Pinecone charges excluded.

## What changed

1. **Review the context before changing retrieval.** Seven of the 15 initially
   incomplete cases already had complete support elsewhere in the final context.
   The documented alternatives include another page in the requested report and,
   where the question allows it, an equivalent official presentation.
2. **Test reranking on the eight remaining cases.** A separate Luna run recovered
   four complete cases. All four had the required passage in the fused candidate
   list. Among the other four, some passages never reached that list and others
   fell outside the pool passed to Luna. The eight-case median rose from 6.35 s
   to 14.39 s. Estimated model usage for the Luna run was USD 0.0183.
3. **Separate source period from forecast period.** The local follow-up resolves
   the named report or call first, then searches it for the requested period and
   metric. Sequential forecast questions can use a qualifying continuation on
   the next PDF page. Paired GAAP and adjusted forecasts must link both amounts to
   the requested metric. These changes recovered A30, A61, A63, and A76.
4. **Reserve one slot for qualifying fused evidence.** For supported single-quarter
   requests, the selector checks the first 20 RRF candidates for the requested
   company, report period, and evidence. It reserves a slot when the existing
   context lacks a qualifying passage. An explicitly requested presentation must
   match the document title. A03, A10, A11, and A79 moved from RRF ranks 6, 5, 8,
   and 9 respectively to final rank 1. No previously retrieved target was lost
   in the final full run compared with the preceding run.

The [research module guide](../backend/src/investment_research/modules/research/README.md#live-source-id-context-expansion)
describes the selection policy. The final implementation was verified at commit `c8f6880`.

## Interpretation and records

This is a retrieval result for a catalog reused during tuning. The ten
insufficient-evidence cases all returned their expected topical context.
The evaluation stopped at context preparation, before answer generation and
evidence checking. Answer accuracy, citation accuracy, and abstention behavior
require separate measurements.

The catalog, profiles, candidate snapshots, and HTML reports are stored locally
under ignored paths.
