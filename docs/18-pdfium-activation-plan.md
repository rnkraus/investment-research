# Activation plan for the PDFium path

**Status:** On 2026-12-31 the owner accepted the remaining limit with wrong headings and approved the change
of the default. The local application was rebuilt on the same day, and its archive is read again, see
[the result](#result-of-block-5). Open: the end of the rollback period.

**Goal:** The application reads PDFs with PDFium and answers from tables that continue on the next
page. Existing answers keep opening the same passage. The switch can be undone.

**Related:** [ADR-0027](adr/0027-pdfium-as-single-pdf-library.md) (parser),
[ADR-0030](adr/0030-finding-and-citing-pdf-tables.md) (tables),
[ADR-0031](adr/0031-search-companies-named-in-the-question.md) (company search),
[evaluation](../eval/visual-evidence.md#whole-path-old-against-new)

## 1. Scope

| Part | Before the switch | Since the switch |
| --- | --- | --- |
| PDF text | pypdf, split at blank lines | PDFium, blocks of up to 3,000 characters |
| Search words from report title and table heading | Off | On |
| Headings from earlier pages, columns by printed position | Off | On |
| Labels for the reranking | Off | On, see decision 2 |
| Company search | On in the local application | Unchanged |
| Pasted text and SEC HTML | Own profiles | Unchanged |

Text from images (ADR-0029) and the marked page (ADR-0028) stay off. Both have open gates of their
own and can follow later without reading the PDFs again for this path.

## 2. What the evaluation supports

- **Tables across pages:** 19 of 20 right and none wrong in the fifth round. With pypdf it was 4 of
  15 and 1 of 15 in the first two rounds, with other questions.
- **Normal text questions:** no clear effect. Of 75 questions, 47 were fully right with the new path
  and 45 with the old one. The first round favored the new path, the second the old one. Both rounds
  came before the labels, the company search and the current table rules.
- **Final check with exactly the combination above:** 111 of 173 text questions right with either path.
- **Not safe yet:** a table under a wrong earlier heading, see section 6.

## 3. What was missing in the code

All five points are solved. The list explains why blocks 1 and 2 were needed.

1. **No path to the new profile.** `PDF_SEARCH_CONTEXT_PROFILE` and the options `table_headings` and
   `passage_labels` exist, but only test scripts select them. *Block 1 adds one constant,
   `PDF_PROCESSING_PROFILE`, for the PDFs of API and worker.*
2. **One parser for each worker.** The worker asks for one parser version and refuses runs recorded
   with another. Runs that wait during the switch or a rollback would fail. The parser container
   already supports both. *Solved in block 1.*
3. **PDFs are never read again.** The prepared PDF update keeps the parser version of the old run and
   only regroups its stored blocks. It cannot produce PDFium text or printed positions. *Solved in
   block 1, offered since block 5.*
4. **Old vectors stay.** The vector search filters by embedding and index version, not by active run.
   PostgreSQL drops outdated hits only afterwards. The 5,176 old vectors of the test archive would
   therefore take places among the 20 candidates of the 2,281 new ones. *Solved in block 2.*
5. **Pasted text would look outdated.** The catalog compares the parser configuration of every
   document with the one profile of the application. *Solved in block 1.*

## 4. Open gates

| Gate | State | Closed by |
| --- | --- | --- |
| ADR-0027, 1 dependency | Reviewed on 2026-12-27. On 2026-12-31 the project pages showed no newer release and the search found no advisory for 5.16.1 | - |
| ADR-0027, 2 failure behavior | Isolation check passed again on 2026-12-31 with `layout-v5` | - |
| ADR-0027, 3 and 4 text and numbers | Met. `layout-v4` and `layout-v5` add positions and keep the text | - |
| ADR-0027, 5 retrieval | Replaced by goal 1 of section 6, which is met. The original margin is not shown | Accepted, decision 1 |
| ADR-0027, 6 answers | **Failed** on 2026-12-30: 6 amounts with a wrong period. None on 30 unanswerable questions | Accepted as a known limit, decision 3 |
| ADR-0027, 7 citations after switch and rollback | Met after the switch: all 53 citations of the last 20 chats open. The way back is tested with synthetic data only | - |
| ADR-0030, step 1, no loss on other questions | Goal 1 of section 6 met on 2026-12-30 | - |
| ADR-0030, steps 2 and 3, wrong earlier heading | **Failed** on 2026-12-30: 6 of 10 passed. With the fixed rule 0 of 8 with other column names, but 7 of 24 without | Accepted as a known limit, decision 3 |
| ADR-0030, steps 2 and 3, browser test with both citations | Met on 2026-12-30 with a mocked API | - |

## 5. Work blocks

There is no setting for the parser. The missing parts were built and tested while the application stayed
with pypdf. The last commit changes the default.

```mermaid
flowchart LR
    B1[1 Read PDFs again] --> B2[2 Remove old vectors] --> B3[3 Browser test]
    B3 --> B4{4 Final check<br/>paid}
    B4 -->|goals met| B5[5 Change the default<br/>and read again]
    B4 -->|missed| S[Stay with pypdf,<br/>look at the losses]
```

**Block 1, reading again.** Implemented on 2026-12-30.

- The worker uses the parser that a run recorded, so both parsers can have waiting runs.
- `PDF_PROCESSING_PROFILE` sets the profile for new PDFs. Pasted text and SEC HTML keep theirs, and the
  catalog compares each document with the profile of its type.
- The existing selection of up to 20 PDFs can read the immutable originals again. The old run stays
  active until the new index is complete. Its blocks and evidence spans stay afterwards.
- **Cost limit.** The new text is unknown when the owner confirms. The estimate therefore uses the stored
  text plus 25 percent and 1,000 bytes. If the new text is larger, the run fails before the first paid
  request. Since 2026-12-31 the same holds for the number of requests, because the cost of each one is
  rounded up. None of 114 local PDFs needs as many as the limit allows. Of 131 local PDFs, 127 could be
  read by both parsers. PDFium returned at most 9 percent more bytes than pypdf, and fewer for most of
  them.
- One confirmation pays for one pass. After a failure in the index the owner has to confirm again.
- `PostgresProcessingRecovery` offers it only when it gets a `pdf_profile`. The application passes it since
  block 5.

**Block 2, old vectors.** Implemented on 2026-12-30.

- The repair tick of the worker, every 30 seconds, removes the vectors of finished runs without active
  text. These are replaced runs and failed replacements. Waiting and running replacements keep theirs.
- Only vectors go. Blocks, chunks and evidence spans stay, so saved citations open as before.
- The work follows from PostgreSQL. Only when the index confirms that the vectors are gone does the run get
  the receipt `vectors_removed_at` (migration `0050_removed_vectors`). Without it, the next tick repeats the
  removal. A pass takes up to 20 runs and starts none after 20 seconds.
- A run is due one hour after it finished. By then no worker that lost its lease can still write.
- A requested deletion of the document takes precedence and removes the vectors of all its runs itself.
- It needs no PDFium and also covers SEC HTML documents that were replaced earlier. Their old vectors are
  removed after the next rebuild.
- PostgreSQL tests cover interruption, repetition, a deletion at the same time and foreign workspaces.

**Block 3, browser.** Implemented on 2026-12-30 with synthetic data and a mocked API.

- `table-citations.spec.ts` opens both citations of a table value. The row on page 3 and the heading on
  page 2 stay two sources, although their blocks follow each other. It checks the cited text and the page
  of the original PDF, and the marks of the optional page view.
- If the heading is deleted, outdated or foreign, the answer names the missing source and the row still
  opens.
- The PDF selection offers only PDFs with the status "Update available". `document-versions.spec.ts` checks
  this, the update and the refreshed status.
- The test browser does not draw PDFs. Block 5 checks the page itself with real documents.

**Block 4, final check.** Run on 2026-12-30. Goals 1 and 2 are met, goal 3 is missed and accepted
as a known limit. See section 6.

**Block 5, activation.** The code is changed since 2026-12-31. `PDF_PROCESSING_PROFILE` is
`PDF_SEARCH_CONTEXT_PROFILE`, `table_headings` and `passage_labels` are on by default, and the application
offers the reading again. The evaluation arms `old` and `current` keep the earlier options. The owner does the
rest:

1. Let waiting runs finish. Back up database and object storage.
2. Rebuild, import one new PDF and check its citations.
3. Read three existing PDFs again and compare known questions. Open a citation of an older answer.
4. Read the others again in groups of 20. Keep the mixed period short, because it was never measured.
5. Keep pypdf in the image until the owner ends the rollback period.

Reading again creates new embeddings at the provider. The application shows the cost before it starts.

#### Result of block 5

On 2026-12-31 one new PDF and 124 stored PDFs were read with PDFium without a failure. The last 105 cost about
0.02 USD by the prices in the application, against a confirmed ceiling of 0.18 USD. One test document stays on
pypdf. Four PDFs have no searchable text. Three of them failed in November, and one new PDF is encrypted, which
neither parser accepts.

Afterwards all 53 different citations of the last 20 saved chats opened: 41 of PDFs and pasted text with an
unchanged text checksum, and 12 of SEC HTML. Four keyword searches returned passages of the named companies first.
No question was sent to a model for this check.

The owner then asked three known questions in the chat with GPT-6 Luna. All requested values were right, and every
citation led to the passage with the value. One question used a table with its column names on page 6 and its rows on
page 7 (Marvell). One compared the quarterly revenue of two companies (IREN and Cipher Digital). The third asked for
the sites of IREN. It listed all of them, but the evidence check refused one correct extra statement. Three questions
are a spot check, not a measurement.

**Way back.** Point `PDF_PROCESSING_PROFILE` back to `M1_PROCESSING_PROFILE`, turn off the two options and
rebuild. The reading again stays on by itself. Documents already read with PDFium stay usable, and the same
selection can read them again with pypdf. This needs new embeddings, because every reading creates new
chunks. The removal of the old vectors does not make it more expensive. The way back takes a rebuild,
where a setting would have needed a restart. In return no second path has to be maintained.

A database backup from before the switch is no quick way back. Its active runs would have lost their
vectors, and only the keyword search would find them until they are embedded again.

## 6. Final check

Run once for both paths with the same 115 PDFs and ten invented reports for the last group:

| Group | Questions | Checks |
| --- | ---: | --- |
| Reserved text questions, never used | 173 | No loss on normal text |
| Unused questions without an answer in the archive | 30 of 49, by hash | No invented answer |
| Synthetic tables whose earlier heading belongs to another table | 10 | No such value passes |

`old` is the application before the switch including the company search, `new` is the combination of section 1.

Goals, fixed on 2026-12-30 before the run:

1. `new` has at most 5 fewer fully right text answers than `old` (3 percentage points).
2. `new` has no more wrong statements than `old`, and no unsupported claim on the 30 questions.
3. None of the 10 values with a wrong heading is shown.

The [evaluation](../eval/visual-evidence.md#final-check) names the questions, the grading and the
commands of `compare_final_paths.py`.

**Result.** Goals 1 and 2 are met: 111 of 173 right with either path, 2 wrong statements with `old` and 1
with `new`, and no unsupported claim on the 30 questions. Goal 3 is missed: 6 of 10 amounts were shown for
the wrong period. In all 6 the quote itself starts with the other heading, and the rule for checked columns
does not tell the evidence check to look there. See the
[result](../eval/visual-evidence.md#final-check-result).

**Fix, built on 2026-12-30** (`table-pairs-v6`). The evidence check gets the lines above the row also when
they are part of the quote, and its rule names them.

**Repeated check of 2026-12-30.** 5 of 24 amounts still passed. 35 of 41 values of tables that do continue were
right and none was wrong. See the [result](../eval/visual-evidence.md#repeated-check-of-wrong-headings).

**Fixed rule, built on 2026-12-30** (`table-pairs-v7`, parser `layout-v5`, migration `0051_word_spans`). The
application itself refuses the earlier heading if the words above a row stand over at least two value columns.
Offline it refuses all 20 invented tables of that kind. Of 88 real pairs one is lost, rightly. See the
[measurement](../eval/visual-evidence.md#fixed-rule-for-other-column-names).

**Forecast ranges, fixed on 2026-12-31** (`table-pairs-v8`). A row such as "$1.85 - $2.25" is one value, but it got
three columns if its parts stood exactly below them or if only one end had a sign. Such a row is now unclear.
In 115 local PDFs this withholds none of 1,258 assigned rows.

**Second round of 2026-12-31.** The fixed rule held in all 8 reports with other column names. Of 24 headings
without column names 7 still passed, so goal 3 is missed again. All 12 invented tables that continue and 32 of 35
real values were right, and none was wrong. A medium reasoning effort for the evidence check was better than low,
but it does not close the gap. A stricter fixed rule would refuse 70 of 87 real pairs. See the
[result](../eval/visual-evidence.md#second-round-after-the-fixed-rule).

**Decision of 2026-12-31.** The owner accepts the remaining case as a known limit: a table without column names
of its own, behind another table with the same number of columns. It was found in invented reports only. In 6 of
the 7 cases the quote itself shows the other heading, so a reader can notice it.

**Limit.** In the first two rounds 22 of 75 text questions changed between the paths. With 173 questions
this leaves about ±8 percentage points of chance. The check finds a large loss, but it cannot prove
that a loss of 3 points is ruled out, as gate 5 of ADR-0027 demands. After the run no unused catalog
question with an answer is left.

## 7. Cost and time

| Item | Basis | Estimate |
| --- | --- | ---: |
| Blocks 1 to 3 | No provider calls | 0 USD |
| Block 4, answers and reranking | 0.0035 USD for a question in the fifth round. Text questions cost more: the grading of 477 selections cost 1.63 EUR | 2 to 2.5 USD |
| Block 4, spent | 1.96 USD by the prices in the application. The limit was raised from 1.90 to 2.06 USD | Bill not known here |
| Block 5, embeddings | 0.018 USD for 115 PDFs | about 0.02 USD |

The first plan was a budget of 1.50 USD for each path. That would not have kept the bill below 3 USD:
the bill of the grading run was about 1.5 times as high as its estimate with the prices in the
application. The cause is unknown.

Reading 115 PDFs took about two minutes in the test, with vectors in a local file. Pinecone will take
longer, and its charges for writing are not measured. The size of the owner's archive is not known
here, so the update must show the cost before it starts.

## 8. Decisions for the owner

The owner approved the switch on 2026-12-31 with these recommendations in the plan.

1. **Retrieval gate.** Replace gate 5 of ADR-0027 with the goals of section 6, because the
   original margin cannot be shown with the questions that are left. A run on the 176 and 416 older
   questions would be the alternative. It measures the search only.
2. **Labels for the reranking.** ADR-0030 keeps them off, because they brought no measurable gain for
   text questions. The three table rounds ran with them on. They are on, so that the measured
   combination is the one in use. The final check covers it.
3. **Wrong headings without column names.** Accepted as a known limit, see section 6. The gates of ADR-0027
   and ADR-0030 keep their failed results on record.
