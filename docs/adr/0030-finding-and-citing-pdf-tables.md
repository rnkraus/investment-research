# ADR-0030 — Finding and citing PDF tables

**Status:** Accepted on 2026-12-31. All four steps are on by default in the code, together with PDFium. The
owner approved steps 1 to 3 on 2026-12-28, and step 4, [printed positions](#printed-positions) and the use of a
[unit on the earlier page](#units-on-the-earlier-page) on 2026-12-30. The owner accepted one known limit, see
[Gates](#gates). The PDFs of the local application were read again on the same day.

## Context

PDF tables are stored as plain text. A row such as `Operating costs 4,321 8,765` names
neither the report nor the period. Keyword search therefore often misses it, and the model
cannot tell which column a value belongs to if the heading stands on an earlier page.

The [evaluation](../../eval/visual-evidence.md#finding-table-rows) measured each step alone:

| Step | Today | Best tested variant |
|---|---:|---:|
| Row among the first 8 keyword hits, heading on the same page | 59% | 95% |
| Row among the first 8 keyword hits, heading on an earlier page | 29% | 84% |
| Right answers if the heading stands on an earlier page | 3 of 15 | 15 of 15 |

Most of the search gain comes from the 3,000-character blocks of
[ADR-0027](./0027-pdfium-as-single-pdf-library.md), which reach 87% and 80% alone.

**Conflict with a current rule.** The evidence check requires a row and its column labels on
the same page. It has to reject right answers about tables that continue on the next page.
On 2026-12-28 the owner accepted an exception for passages that the application recognized as
a pair, if the answer cites both.

## Decision drivers

- find table rows without making other questions worse;
- keep added words out of source text, citations, answers and the evidence check;
- never let the heading of another table prove a value;
- no change for existing chunks until they are reprocessed;
- no further service, model or dependency.

## Options considered

**Search words**

1. **Report title and missing table heading in a separate field, at half weight.** Proposed.
2. **The same words at full weight.** Rejected. It lost 15 reviewed questions instead of 5.
   It found no more table rows among the first 8 hits, but more continued ones among the
   first 20 (95% instead of 88%).
3. **Add the words to the chunk text.** Rejected. A chunk must remain an exact copy of its
   source block.
4. **Let a model describe each chunk.** Not needed for the measured gap. It costs money for
   every document and can invent content.

**Heading on an earlier page**

1. **Add the chunk that holds the heading as its own source.** Proposed. It can be cited and
   opened.
2. **Copy the heading into the chunk of the row.** Rejected. The citation would show text
   that does not stand on that page.

**Column of a value**

1. **Let the evidence check judge labels, columns, unit and the text in between.** Used first. In the
   third and fourth round it withheld 12 of 40 right values and gave different verdicts for the same
   kind of table.
2. **Assign the values by their printed position.** Proposed. It can be checked without a model, and
   the citations stay the same.
3. **Use Docling or a hosted service.** Rejected for now. In our test Docling often took the first row
   of a continued table as its heading, and it needs more memory than the parser has. Microsoft also
   [merges such tables with own rules](https://github.com/Azure-Samples/document-intelligence-code-samples)
   after reading them.

## Proposed decision

```mermaid
flowchart LR
    B[PDF chunks] --> R{Rows without<br/>own heading?}
    R -->|no| T[Report title]
    R -->|yes| H[Report title and<br/>earlier heading]
    T --> C[(search_context)]
    H --> C
    C -->|half weight| K[Keyword search]
    X[(Chunk text)] -->|full weight| K
    X --> V[Vector search]
    K --> S[Selected chunks<br/>after reranking]
    V --> S
    S -->|step 2| P[Add chunk<br/>with the heading]
    P --> M[Answer cites<br/>row and labels]
    M -->|step 3| E[Evidence check<br/>of the pair]
```

### Step 1: search words

- Store the added words in `chunks.search_context`, with their own generated `tsvector`. The
  existing text and its vector do not change.
- Every PDF chunk gets the title of its document version. Rows that stand above the first
  heading of their chunk also get the last heading before them, from at most two pages back.
- In Weighted OR, a word that stands only in the added words counts half. Only the chunk
  text decides how rare a word is. Websearch and Simple OR ignore the added words.
- The heading rule can pick the heading of another table. The words may therefore only
  influence the ranking. No API response, answer prompt or evidence check receives them. Only
  the reranking can, with step 4.
- A new chunking configuration fixes the rule. Chunks of other configurations have no added
  words and keep their ranking. Pasted text and SEC HTML are not covered.
- Embeddings still use the chunk text alone. Adding the words there needs its own paid
  comparison.

### Step 2: chunk with the heading

- If a selected chunk has rows without their own heading, add the chunk that holds the
  heading. It must belong to the same document version and active chunk set. Recheck all
  eligibility rules.
- Use a stricter rule than step 1, because a pair can support a claim. Refuse it in these cases:
  - The usual number of columns differs.
  - The labels do not name exactly one period or change for every column. See
    [Column names](#column-names).
  - Another period stands between the heading and the row. A row label that names a date, such as
    "issued (as of July 3, 2026", is not a heading and does not count.
  - More than 1,500 characters of other text stand between them.
  - The heading stands more than two pages before the row.
  - The printed columns of both parts do not stand below each other. See
    [Printed positions](#printed-positions). This applies to the evidence, not to the selection.
- Add it after reranking, directly before the chunk with the row. The limits of 8 chunks and
  24,000 characters stay. A question gets at most two added headings. Each can displace only
  lower-ranked chunks that belong to no pair. If the user pinned documents, a heading uses
  free space only.
- The labels may stand on the last lines of a page, with all their rows on the next one.
- It also works the other way round. If a selected chunk holds the labels and the question names a
  row of a later chunk, add that chunk directly behind the labels:
  - All words of the row label must stand in the question. Words such as "total" or "net" alone are
    not enough. The longest label wins.
  - The same pair rule and eligibility checks apply, up to two pages ahead.
  - Nothing is added if the labels stand above a better matching row in their own chunk.
  - These chunks share the limit of two additions with the headings. The part for the row that the
    question names best comes first. Between equal ones, the heading comes first.
- Mark both sources as a pair in the model input. The application computes the mark from the
  original blocks. The model cannot create it.

#### Column names

A PDF often splits a heading into many short lines, such as "November", "2, August 3," and
"2025 2025". In round 2 of the path comparison, a model joined such parts to the wrong year. The
application therefore puts months, days and years together itself, in their reading order:

```mermaid
flowchart LR
    L[Labels on the<br/>earlier page] --> N[One name<br/>per column]
    N --> Q{As many names<br/>as values?}
    Q -->|no| W[No pair,<br/>value is withheld]
    Q -->|yes| V{Row has a value<br/>for every column?}
    V -->|no| W2[Row is listed<br/>as unclear]
    V -->|yes| A[Value may be used<br/>with its name]
```

- "Three Months Ended" and "Year Ended" are assigned only if repeated dates show where the second
  group starts. Any other doubt refuses the pair.
- Both the answer model and the evidence check get the names from left to right. The names explain
  the labels and are no evidence. The statement must still cite the original labels.
- A row with an empty cell has fewer values than columns. The text does not say which cell is empty.
  If the printed positions do not show it either, both models get these rows as unclear and must
  withhold their values. If no row of a quote has assigned values, the application gives the quote no
  mark.
- The application also pairs the values with the names, such as "Taxes | June 30, 2031: (12) | June
  30, 2030: 35", because a model can miscount columns. The answer model gets this for the row that
  the question names, unless several rows share that label. The evidence check gets it for quoted
  rows that share a number with the statement. It is no evidence.
  The answer model also gets the rows with an empty cell, because counting misleads there.
- A forecast such as "EPS: $1.85 - $2.25" reads like two amounts beside an empty cell. A line that
  holds nothing but such ranges is no row and never gets columns, even if its parts stand exactly
  below them. One currency or percent sign is enough, as in "$1.85 - 2.25" or "58 - 60%". Without any
  sign, "103 - 126" is usually a row with an empty cell. In the local PDFs, all 46 lines with one
  range that has both signs are forecasts.
- Only the labels must be cited. Titles between them and the first row, such as "Assets", go to the
  evidence check as text in between.

#### Printed positions

Numbers of one column share their right edge, also on the next page. The PDFium parser therefore
stores the right edge of every number and dash with its block, in parts of the page width
(`structure_blocks.value_edges`, migration `0049_value_edges`). Since `layout-v5` it also stores where
words stand that do not start on the left side (`word_spans`, migration `0051_word_spans`). The text
of the blocks does not change.

```mermaid
flowchart LR
    T[Text rules find<br/>labels for a row] --> P{Columns of both pages<br/>below each other?}
    P -->|no| W[No pair,<br/>value is withheld]
    P -->|yes| N{Other column names<br/>above the row?}
    N -->|yes| W
    N -->|no| A[Position decides<br/>the column of each value]
    P -->|not known| O[Text rules only,<br/>no unit]
    A --> C[Check compares the statement<br/>with the finished row]
```

- The usual edges of all columns may differ by at most 1% of the page width. A value must stand
  within 2% of exactly one column, and the order must fit. Otherwise its row is unclear.
- Positions never replace the text rules. In the local PDFs, 38 of 86 other tables with the same
  number of columns in the same report use the same edges.
- A number far left of the first column, such as "(1)", belongs to the label.
- Lines whose values stand in the columns are rows and no longer count as text in between.
- If the labels stand at the end of a page without a row below them, there is nothing to compare. The
  text rules then decide alone, as before.
- The check gets the mark `checked_columns` and other rules. It takes the column from the assigned
  row. It rejects a statement if the text between the labels and the row starts another table or names
  other columns. Since `table-pairs-v6` this text includes lines above the row that stand in the quote
  itself, because the final check showed that such headings passed.

- **Other column names.** Since `table-pairs-v7` the application refuses the earlier heading itself if
  words above the row stand over at least two value columns, such as "Group" and "Parent". Rows above
  such a line keep the heading. Titles that start on the left, words much wider than a column and
  values such as "NM" or "12 bps" are no column names. Names on lines directly below each other count
  together. This was added because the evidence check saw such names and still accepted 5 of 24 values.
- The rule needs at least two columns with known positions. It does not see a new table without column
  names. For that, the evidence check stays responsible.
- A page with more than one group of words per eight characters stores none, so that an untrusted PDF
  cannot fill the bounded answer of the parser.

#### Units on the earlier page

27 of 82 pairs name their unit, such as "in millions", only on the earlier page. On 2026-12-30 the
owner accepted such a unit if all of this is true:

- The printed positions confirm the pair.
- It is the only unit in the labels or up to six lines beside them, with no table row in between.
- No other unit stands between the labels and the last row.
- The statement cites it, besides the row and the labels.

It covers amounts and share counts, not percentages, and keeps its exceptions such as per-share data.
In every other case the labels supply no unit.

### Step 3: evidence check

- Accept column labels from an earlier page only for a marked pair, and only if the same
  statement cites the row and the complete labels. The application checks this before the
  model does. Otherwise the check gets no mark and the old rule applies.
- The check also gets the text lines between the labels and the row. It must confirm that the
  number and order of the columns fit and that no other table starts in between. If this is
  unclear, it rejects the claim.
- Column labels apply only to rows below them. If a statement cites a row and labels that start
  after it in the same document, the application gives the check their positions. The check must
  then reject a value that has no other cited labels. A PDF page whose text stores a heading after
  its rows therefore loses these values. This order comes from the text, not from the layout.
- All other rules for tables stay. For units see
  [Units on the earlier page](#units-on-the-earlier-page).
- The added rules reach a model only if its input contains a pair. All recorded versions of
  selection, prompts and checks get their own suffix while the switch is on.

Steps 2 and 3 share the switch `table_headings` in the process-local composition options. It
is on by default since 2026-12-31 and has no effect without citable units and page expansion.

### Step 4: labels for the reranking

Luna grades each passage alone. A row without company, period or heading can therefore get a low
grade although it holds the answer.

- Send the document title and the heading that step 1 carried from an earlier page as separate
  fields next to the passage, each cut to 300 characters. The passage text does not change.
- The instructions treat both as untrusted data. The evidence must stand in the text. A fitting
  title or heading alone gets the lowest grade.
- Labels affect only which passages are selected. A wrong heading can cost a place, but it cannot
  support a claim.
- Read the labels under the eligibility rules of the search. The title is available for every
  document, the heading only for chunks with added words.
- The switch is `passage_labels` in the composition options, on by default since 2026-12-31. The selector version
  then contains `:luna-labels-v1`, and the reranking configuration is
  `openai-gpt-6-luna-pointwise-labels-v1`.

## Gates

**Before step 1 is active**

1. The PostgreSQL tests pass, including migration of existing chunks and an unchanged
   ranking without added words.
2. PDFium is active, or both changes are evaluated together. The search gain was measured
   with its block size, but on pypdf text.
3. An approved run through keyword search, vector search and reranking on questions that
   were not used here shows more table rows and no loss on other questions. The owner sets
   the margin before the run, as in ADR-0027 gate 5.

**Before steps 2 and 3 are active**

1. The owner accepts the changed evidence rule. Done on 2026-12-28.
2. The owner decides whether a unit from the earlier page counts. Done on 2026-12-30.
3. The PostgreSQL tests of the lookup and the pair pass. They cover deleted, stale and
   foreign-workspace sources.
4. An approved run with new questions includes tables whose earlier heading is wrong. No such
   answer may pass. **Failed** on 2026-12-30: 6 of 10 passed, see the
   [final check](../../eval/visual-evidence.md#final-check-result). With
   `table-pairs-v6` it was still [5 of 24](../../eval/visual-evidence.md#repeated-check-of-wrong-headings).
   With the fixed rule of `table-pairs-v7` none of 8 passed with other column names, but
   [7 of 24](../../eval/visual-evidence.md#second-round-after-the-fixed-rule) without them.
   On 2026-12-31 the owner accepted this remaining case as a known limit. It was found in invented reports
   only, and in 6 of the 7 cases the quote itself shows the other heading.
5. A browser test opens both citations of a pair and shows the row and the heading. Done on 2026-12-30
   with a mocked API in `frontend/e2e/table-citations.spec.ts`.

**Before step 4 is active**

1. The PostgreSQL test of the labels passes.
2. The approved [selection test](../../eval/visual-evidence.md#selection-by-luna) shows that labels
   do not select fewer complete sets of pages than the same search without them. Run on
   2026-12-30: no measurable gain and no loss. The labels are on since 2026-12-31 nevertheless, because the
   table rounds and the final check measured the path with them.

## Consequences

Rows become findable by company, report and period. Each chunk stores up to 800 more
characters and a second small vector. Existing PDFs profit only after reprocessing.
Because the chunk text does not change, this needs no new embeddings beyond those of the
switch to PDFium.

Wrong search words can move a chunk up or down in the ranking. They cannot support a claim.

A pair can be wrong as well. In a manual review of 83 pairs under the first rule, 5 joined a row with
the heading of another table. The rule with column names changed the pairs in the local PDFs from 82
to 90. 12 are new, mostly because their labels stand at the end of a page or on many short lines. 4
were dropped because their labels do not fit. On the pages of 19 pairs, a reader compared one
column name each with the rendered page. All 19 agree. The pairs cover 1,158 rows with at
least two values, and 52 rows are listed as unclear. The effect on answers is measured
in the [third round](../../eval/visual-evidence.md#third-round).

With printed positions, 74 of 80 pairs across pages are confirmed and none is refused. 65 of them have
a certain unit at their head. 37 rows with an empty cell get their columns, and 35 rows stay unclear.
The assignment now rests on the application. If it is wrong, the check will hardly notice, because it
no longer judges the labels. That is why text rules and positions must both agree. All numbers come
from the PDFs used to build the rules. In the
[fifth round](../../eval/visual-evidence.md#fifth-round), 19 of 20 answers were right, one was withheld
and none was wrong.

Only documents that PDFium reads again get positions. Blocks from pypdf have none and keep the text
rules.

The half weight was chosen from three values on the same questions that measured it. The
heading adds little beyond the title: 84% instead of 79% on 16 pages with continued tables.

Tables inside images are covered by [ADR-0029](./0029-ocr-for-images-in-pdfs.md).

## Reconsideration triggers

Reconsider the heading rule if the full run shows no gain over the title alone. Reconsider
the weight if new questions lose other hits. Reconsider table recognition if a tool links
rows and columns of unseen PDFs without errors.
