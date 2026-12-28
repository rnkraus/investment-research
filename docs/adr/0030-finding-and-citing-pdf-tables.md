# ADR-0030 — Finding and citing PDF tables

**Status:** Proposed on 2026-12-28. The owner approved starting with table search on the same
day. Step 1 is built and inactive: no setting selects its profile. Steps 2 and 3 are not
built. Activation, paid runs and reprocessing need separate approval.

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

## Decision drivers

- find table rows without making other questions worse;
- keep added words out of source text, citations and model input;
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
    K --> S[Selected chunk]
    V --> S
    S -.->|step 2| P[Add chunk<br/>with the heading]
    P -.->|step 3| E[Evidence check<br/>of the pair]
```

### Step 1: search words

- Store the added words in `chunks.search_context`, with their own generated `tsvector`. The
  existing text and its vector do not change.
- Every PDF chunk gets the title of its document version. Rows that stand above the first
  heading of their chunk also get the last heading before them, from at most two pages back.
- In Weighted OR, a word that stands only in the added words counts half. Only the chunk
  text decides how rare a word is. Websearch and Simple OR ignore the added words.
- The heading rule can pick the heading of another table. The words may therefore only
  influence the ranking. No API response, prompt, reranker or evidence check receives them.
- A new chunking configuration fixes the rule. Chunks of other configurations have no added
  words and keep their ranking. Pasted text and SEC HTML are not covered.
- Embeddings still use the chunk text alone. Adding the words there needs its own paid
  comparison.

### Step 2: chunk with the heading

- If a selected chunk has rows without their own heading, add the chunk that holds the
  heading. Use the same rule, document version and active chunk set. Recheck all
  eligibility rules.
- Place it directly before the chunk with the row. The limits of 8 chunks and 24,000
  characters stay.
- Mark both sources as a pair in the model input. The application sets this mark. The
  model cannot create it.

### Step 3: evidence check

- Accept column labels from an earlier page only for a marked pair, and only if the answer
  cites both passages.
- The check must confirm that the number and order of the columns fit and that no other
  heading stands between them. If this is unclear, reject the claim.
- All other rules for tables stay, including the rule for units.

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

1. The owner accepts the changed evidence rule.
2. New questions include tables whose earlier heading is wrong. No such answer may pass.
3. A browser test opens both citations of a pair and shows the row and the heading. Tests
   cover stale, deleted and foreign-workspace sources.

## Consequences

Rows become findable by company, report and period. Each chunk stores up to 800 more
characters and a second small vector. Existing PDFs profit only after reprocessing.
Because the chunk text does not change, this needs no new embeddings beyond those of the
switch to PDFium.

A wrong heading can move a chunk up or down in the ranking. It cannot support a claim.

The half weight was chosen from three values on the same questions that measured it. The
heading adds little beyond the title: 84% instead of 79% on 16 pages with continued tables.

Tables inside images are covered by [ADR-0029](./0029-ocr-for-images-in-pdfs.md).

## Reconsideration triggers

Reconsider the heading rule if the full run shows no gain over the title alone. Reconsider
the weight if new questions lose other hits. Reconsider table recognition if a tool links
rows and columns of unseen PDFs without errors.
