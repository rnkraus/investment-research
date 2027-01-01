# ADR-0033 — Show the period line above a paragraph of an SEC document

**Status:** Proposed on 2027-01-01. The owner approved building it. It applies as soon as research
on SEC HTML is on and has no setting of its own. A
comparison of answers met its goals.

## Context

Filings often name the period once, as in `Third Quarter 2026 Highlights`, and continue with
sentences such as `Free cash flow was $4.4 billion`. A cited sentence then does not prove the period
of its number. The evidence check rejected such answers in the
[second trial](../../eval/sec-tables.md#result-of-the-second-trial), which was correct for the text
it received.

[ADR-0024](./0024-sec-html-isolation.md) publishes the text without headings, and a passage can end
between the line and the sentence. [ADR-0032](./0032-assign-sec-table-values.md) covers values in
tables only.

## Decision drivers

- never give a number a wrong period, and rather give none;
- keep the published text and stored citations unchanged, without a new import;
- no model call, and the same result for the same extraction;
- keep the cited original sentence as the only evidence of the fact.

## Options considered

1. **Find the line with fixed wording rules when a passage is used.** Proposed.
2. **Put the line into the stored passage.** Rejected. It changes chunks and embeddings and needs
   every filing to be read again. It would also mix text from two places into one quotation.
3. **Give the evidence check the whole text above the sentence.** Rejected. It costs more for every
   check, and the model would have to decide which of several periods applies.
4. **Use the report period of the filing.** Rejected. A 10-Q reports three and nine months and the
   year before, so this would often be wrong.

## Proposed decision

```mermaid
flowchart LR
    B[(Published blocks)] --> R{Paragraph with a number<br/>and without a year?}
    R -->|no| U[Unchanged]
    R -->|yes| L{Certain line above?}
    L -->|no| U
    L -->|yes| P[Period line]
    P --> A[Answer model]
    P --> E[Evidence check]
    P --> S[Source view]
```

- **Rules.** `sec-html-periods-v2` reads the document from top to bottom and remembers the last short
  line that names a period, for at most 40 paragraphs. The line ends at a new section, at a line with
  another year, and where the parser withheld text. Cover pages, page footers, titles of updates and
  presentations, lines about a table, lines with several years or amounts, and whole sentences do not
  count.
- **Loading.** The blocks of the immutable extraction are verified against the manifest like every
  other source. The line is not stored. No migration and no new import are needed.
- **Answer.** The model receives the line with the units it applies to. It cites only these units.
- **Evidence check.** The check receives the line with the cited paragraph. The line can support the
  reporting period only. A plan, a balance at another date, a value of the year before or a single
  event such as a contract does not get this period.
- **Display.** The source view shows the line above the passage and says where it comes from. The
  mark stays on the cited sentence.
- **Version.** Profiles name `sec-html-context-v2`, which stands for the table rules v2 and the
  period rules v2. Separate names exceeded the 128 characters of the stored profile versions. A unit
  test requires a new common version when one of the rules changes.

## Consequences

- Questions about such sentences can be answered without weakening the evidence check.
- Most sentences without a year stay as they are, because no certain line stands above them.
- Using a passage with such a paragraph loads the text above it from PostgreSQL.
- The line and its instruction use part of the input limit. With the limit of the application, 2 of
  21 prepared questions lose one more passage, the one with the lowest rank.
- A wrong line would support a wrong period. The model and the check are told to follow the sentence
  if it points to another time, but this is not a guarantee.
- Not included: PDF documents, a year that stands elsewhere in the same paragraph, and the segment
  that a sentence belongs to.

## Verification

- In 57 local filings, 164 paragraphs state an amount in millions or billions without a year. 55 of
  them get a line, 22 of these from another passage. All were read, and every line names the period
  of its section. A few of these sentences state a plan or a balance instead of a result, which the
  model and the check must notice. A further 130 paragraphs with other numbers get a line. A sample
  of these was read.
- The rules were written with these filings. Version 1 was then checked on 25 other documents from
  the archive of the owner, all from current reports. 46 paragraphs got a line, and every line was
  read. All reported results had the right period. But the title of an update or a slide deck also
  counted, and contracts stood below the heading of a quarter although they can be later. Version 2
  no longer uses such titles, and the model and the check must not date an event with the line.
  29 paragraphs keep their line. Nothing changed in the 57 filings. Annual and quarterly reports of
  other companies were not checked.
- Unit tests cover the rules, the model input, the evidence check and the length of the versions.
  PostgreSQL and browser tests cover loading and display.
- The [answer comparison](../../eval/sec-tables.md#third-trial-period-lines) with the real model
  showed 20 of 21 right answers instead of 16, and none with a wrong period. The evidence check
  accepted 21 of 21 right statements instead of 5. With and without the line it accepted 2 of 50
  wrong ones. With the line, one of these reports a plan as a result.
