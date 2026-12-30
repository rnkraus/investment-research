# ADR-0031 — Search the companies named in the question

**Status:** Proposed on 2026-12-30. The owner approved building it on the same day. The
setting `INVESTMENT_RESEARCH_COMPANY_SEARCH` turns it on for the API and stays off by default. No
request can change it. After the measurement with pypdf, the owner turned it on in the local
application on 2026-12-30. The effect on answers is still open.

## Context

The search takes 20 keyword and 20 vector candidates from the whole archive. The company in a
question only moves passages up that were already found, by at most two places, and only if the
question names exactly one company.

In the [end-to-end comparison](../../eval/visual-evidence.md#normal-text-questions), 81% of the
pages that 75 text questions need reached the answer model. All pages arrived for 60 questions.
Documents of other companies often held the places. A free replay of the keyword search shows how
often all needed pages are among the candidates:

| Keyword candidates | 75 asked questions | 159 unused questions |
|---|---:|---:|
| 20 from the archive | 77% | 71% |
| 60 from the archive | 92% | 86% |
| 20 from the archive and up to 40 for each named company | 97% | 90% |

The replay leaves out the vector search and the reranking. The
[measurement](../../eval/visual-evidence.md#company-search) with both lanes offered all needed pages
to the reranking for 96% of the 159 questions instead of 84%. The effect on the passages that Luna
selects was measured [later](../../eval/visual-evidence.md#selection-by-luna). The effect on the
answers is not measured yet. With the pypdf text that the application uses today, the same search
covers all needed facts for 95% of these questions instead of 79%.

## Decision drivers

- find the pages of the named company, also for comparisons of several companies;
- keep sources of other companies eligible, because they can hold the evidence;
- never override a scope that the user chose;
- no model call to understand the question, and no change while it is off.

## Options considered

1. **Search the archive and, in addition, each named company.** Proposed.
2. **Limit the search to the named company.** Rejected. It hides what one company says about
   another, and a wrongly recognized name would lose the right pages.
3. **Take more candidates from the whole archive.** Simpler, but it found fewer pages with more
   passages to grade.
4. **Let a model write further search queries.** Deferred. It costs a call for each question.

## Proposed decision

```mermaid
flowchart LR
    Q[Question] --> A[Search the archive<br/>20 per lane]
    Q --> N{Registered companies<br/>named?}
    N -->|1 to 5| C[Search each company<br/>same question and vector]
    N -->|none or more| A
    A --> M[Take the best hits in turn]
    C --> M
    M --> R[Fusion and reranking]
```

- **Recognition.** Compare the question with the registered companies of the workspace: exact
  name, ticker, or a capitalized short name of at least four characters that starts the name of
  exactly one company. `Marvell` finds `Marvell Technology, Inc.` This rule applies to this search
  only. Follow-up questions keep their exact rule.
- **Further names.** The owner can enter up to 20 further names for each company, such as `TSMC` for
  a company registered with the ticker `TSM`. An entry in capitals matches only in capitals, like a
  ticker. Any other entry matches as entered or capitalized. Follow-up questions and the company
  priority in the ranking use them too, also while this search is off. A name belongs to one
  company only and may not be the name or ticker of another. It is never evidence and does not
  affect SEC matching, which uses the registered name and ticker. A company without documents can
  still hold a name, so the owner can list these companies and delete them one by one. They are
  not deleted automatically, because a company is often created shortly before its first document.
- **Scope.** Every other filter stays in force. A company, author or focus document that the user
  chose turns the additional search off.
- **Merging.** Take the best hit of the archive and of each company in turn, separately for
  keywords and vectors. All archive hits stay. The companies share up to 40 additional places per
  lane. A shared hit keeps its archive score.
- **Reranking.** The pointwise reranking may use six calls instead of four. If more passages
  remain, the lowest ranks get no grade. Without a company search, nothing is ever left out.
- **Record.** The selector version ends in `:company-search-v1`, and the run stores the longer
  lanes. The recognized company is not stored as a filter, because the user did not choose it.

The setting adds 40 places. The process-local option `ApiCompositionOptions(company_search=...)`
takes precedence, so a measurement does not depend on the setting. 0 turns the search off. The
search needs no new import or index and can be turned off again at any time.

## Consequences

- One more keyword and vector query for each named company. The question is embedded once.
- More reranking calls, in the measurement usually four instead of two. The graded text grew by 84%,
  which raises the cost and uses more of the monthly quota.
- A vector query accepts 100 document versions. For a company with more, it covers the newest 100.
  The keyword search has no such limit.
- Other names, such as products (`Azure`), are only recognized after the owner enters them as
  further names. People are not recognized. These questions are searched as before.
  Later idea of the owner, not scheduled: Luna proposes further names on request, and the owner
  confirms each one.

## Verification

- Unit tests cover merging, limits, precedence of the user's scope and unchanged runs while off.
- PostgreSQL tests cover recognition, workspace isolation and eligibility for both readers.
- The [measurement](../../eval/visual-evidence.md#company-search) compares 0, 20 and 40 additional
  places without calling Luna. The questions of the final check stay unused until then.
- The [selection test](../../eval/visual-evidence.md#selection-by-luna) compares the
  passages that Luna selects. All needed facts were covered for 91% of the 159 questions instead of
  83%. Most remaining gaps now arise in the selection of 8 passages, not in the search.
