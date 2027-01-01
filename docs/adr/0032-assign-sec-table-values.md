# ADR-0032 — Assign row, column and unit to the values of SEC tables

**Status:** Proposed on 2027-01-01. The owner approved building it. It applies as soon as research
on SEC HTML is on and has no setting of its own. A first comparison of answers met its goals.

## Context

[ADR-0024](./0024-sec-html-isolation.md) publishes each table cell as a text block of its own, and
[ADR-0025](./0025-sec-html-chunk-mapping.md) states that neither a shared row nor a shared chunk
proves a financial relationship. A cited cell therefore only contained a text such as `1,234`. The
answer model had to conclude row, period and unit from the order of the cells, and nothing checked
this conclusion on the server.

Most values of a financial table stand below two or three levels of labels, such as
`Nine Months Ended` above `September 26, 2026`. The physical cell positions stored until now do not
say which columns a label covers.

## Decision drivers

- never show or use a value with a wrong period, row or unit, and rather withhold it;
- keep the published text unchanged, so that stored citations stay valid;
- no model call, and the same result for the same extraction;
- keep the cited original cell as the only evidence.

## Options considered

1. **Store the spans of each cell and assign labels with fixed rules.** Proposed. The HTML states
   which columns a label covers.
2. **Use the rules for PDF tables from [ADR-0027](./0027-pdfium-pdf-parser.md).** Rejected. They
   derive columns from positions on the page, which HTML does not have and does not need.
3. **Let a model read the tables.** Rejected. It costs a call for each table and its result has to
   be checked again.
4. **Use the XBRL tags in the filing.** Deferred. They are exact, but earnings releases (EX-99)
   usually have none. They served as an independent check instead.

## Proposed decision

```mermaid
flowchart LR
    H[SEC HTML] --> P[Isolated parser<br/>text and spans of each cell]
    P --> M[(Manifest and blocks)]
    M --> T[Whole table<br/>checked against the manifest]
    T --> R{Labels certain?}
    R -->|yes| V[Row, column, unit]
    R -->|no| W[Value withheld]
    V --> A[Answer model]
    V --> E[Evidence check]
    V --> S[Source view]
```

- **Parser.** `sec-text-v3.12` adds `grid` to each cell in the manifest: first column, end column
  and number of rows. Text, block order and offsets are those of v3.11. An irregular table gets no
  `grid`. No migration is needed.
- **Reading.** The labels are computed when a passage is used, from the immutable extraction and
  with the rules `sec-html-tables-v2`. The whole table and up to 12 blocks above it are loaded and
  verified against the manifest. The labels are not stored. A table with more than 5,000 cells is
  not read.
- **Certain values only.** A value is withheld if its row or column has no label, if several labels
  on one level or several values share a place, if a label names two durations, if equal labels lead
  to different values, or if the parser withheld text next to the labels. The unit is given only if
  exactly one is declared for the table or its column.
- **Answer.** The answer model receives each value with its labels. It cannot cite a withheld value,
  a row label or a cell with only `$` or `%`. A passage without any citable text is left out.
- **Evidence check.** The check receives the labels together with the cited cell and rejects a
  statement with another period, row or unit.
- **Display.** The source view shows table, section, row, column, value and unit, and states that the
  labels come from the layout of the original table. The mark stays on the original cell.
- **Older extractions.** Documents read with v3.11 or earlier have no `grid` and behave as before.
  The owner reads them again with **Preview reprocessing** and **Confirm reprocessing**.

This replaces the sentence in ADR-0025 for values with a certain assignment. All other cells keep the
old rule. The labels are derived data and never evidence of their own.

## Consequences

- A change of the rules applies to new answers at once and needs no new import. The version in the
  generation, support and validation profiles shows which rules an answer used. The source view of
  an old answer shows the labels of the current rules.
- Using a passage loads its whole table from PostgreSQL.
- Withheld values can leave a question without an answer, although a reader would find it.
- Not included: a table that continues after a page break without its column labels, tables in images,
  XBRL, and computed values.

## Verification

- The text of 84 original documents with 186,829 blocks is the same with v3.11 and v3.12.
- In 45 filings, 38,561 numbers carry a period tagged by the issuer. 91% of them were assigned and
  3,487 were withheld. All deviations from the tags were reviewed. None was a value in a wrong
  column. They are, for example, opening balances whose row names a date of its own. The check does
  not cover earnings releases without tags. 45 random values from these were compared by hand.
- The share of assigned values is 79% for 8-K, 88% for 10-Q, 90.5% for 10-K and 96% for 6-K
  documents. A unit was found for about 79% of the checked values.
- Unit tests cover the rules, the model input and the evidence check. PostgreSQL tests cover the
  stored spans and the citation.
- The [answer comparison](../../eval/sec-tables.md) with the real model showed the right value for 23
  of 32 table questions instead of 5, and no wrong one. It used v1 of the rules. Version 2 ends
  a section at its own total and keeps a heading beside the column labels. Its effect on answers is
  not measured.
