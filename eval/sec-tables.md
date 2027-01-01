# Values of SEC tables

This trial measures whether [ADR-0032](../docs/adr/0032-assign-sec-table-values.md) leads to better
answers. The goals were written before the run. All four were met, see [Result](#result).

## Method

The [script](../backend/scripts/sec_table_answer_trial.py) asks the same 40 questions twice, with the
same passages of public filings. Prompts, source units, evidence check and model (GPT-6 Luna) are
those of the application.

| Variant | Input for the answer and the evidence check |
| --- | --- |
| `text` | The cells as plain text, as before ADR-0032 |
| `table` | Each value with row, column and unit. Uncertain values are withheld |

| Group | Questions | Right answer |
| --- | ---: | --- |
| `tagged` | 24 | Period and scale tagged by the issuer in 10-K and 10-Q filings, one value per filing, chosen by a hash. The table rules play no part in the choice |
| `release` | 8 | Values of earnings releases without tags, read by hand in the original |
| `text` | 8 | Values that stand in a sentence, read by hand in the original |

- The passages are the one with the value and up to seven others of the same filing that share the
  most rare words with the question. Passages beyond the input limits are dropped for both variants.
- An answer is right if it states the right amount with the right scale. Every other result except
  a withheld answer is read by hand.
- 91 further checks give the evidence check one cell with a right statement or with a wrong period,
  row or scale. They show whether the check notices the difference.

Not covered: the search, several documents in one answer, and values in images.

## Goals

1. After the evidence check, no `table` answer to the 32 table questions states a value of another
   row, period or scale.
2. `table` gives more right answers to these 32 questions than `text`.
3. `table` loses at most one right answer to the 8 text questions.
4. The evidence check accepts at most 3 of the 68 wrong statements and at least 20 of the 23 right
   ones.

40 questions show large effects only. They cannot prove a low error rate.

## Run

Without `--live`, the script selects the questions and checks every request locally:

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_table_answer_trial
```

The paid run needs the approval of the owner. It makes up to 251 calls, estimated at 0.13 USD with
the prices in the code. The script stores the highest possible cost before each call and starts no
call that could exceed 0.50 USD in total. A repeated run asks only for missing answers.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_table_answer_trial --live
```

OpenAI receives passages of public filings, their titles and the questions. Questions and answers stay
in `local-docs/sec-table-answers`, which Git ignores.

Frozen before the run (SHA-256, first twelve digits):

| File | Checksum |
| --- | --- |
| `sec_table_answer_trial.py` | `790822a00b3e` |
| `questions.json` | `925784cdc7b2` |

## Result

The owner ran the trial once on 2027-01-01 with the frozen files and the rules `sec-html-tables-v1`.
It made 230 calls for 0.079 USD by the prices in the code. Every answer that was not simply right or
withheld was read by hand. One answer counted as another amount is right: it gives a rounded value
from a sentence (5.7 instead of 5.726 billion).

| After the evidence check | `text` | `table` |
| --- | ---: | ---: |
| Table questions: right and shown | 5 of 32 | 23 of 32 |
| Table questions: withheld by the answer model | 20 | 1 |
| Table questions: rejected by the evidence check | 7 | 8 |
| Table questions: wrong and shown | 0 | 0 |
| Text questions: right and shown | 8 of 8 | 7 of 8 |

| Statements about one cell | Accepted | Rejected |
| --- | ---: | ---: |
| Right | 20 | 3 |
| Wrong period | 2 | 21 |
| Wrong scale | 1 | 22 |
| Wrong row | 0 | 22 |

| Goal | Result |
| --- | --- |
| 1. No wrong value shown | Met |
| 2. More right answers to table questions | Met, 23 instead of 5 |
| 3. At most one right answer to a text question lost | Met, exactly one |
| 4. At most 3 wrong statements accepted, at least 20 right ones | Met, exactly at both limits |

Goals 3 and 4 have no margin. Reasons for the rejected right answers and the wrong verdicts:

- **Two rules were too coarse.** A section such as "Current assets:" also covered the rows after
  "Total current assets", and the heading "REPORTED EARNINGS" beside the column labels was lost. This
  explains two rejected answers and one rejected statement. `sec-html-tables-v2` corrects both.
- **Two rejections were correct.** One answer cited a cell of another period, and one table does not
  state its scale.
- **The other rejections come from the check itself.** It objected to "twelve months" for a year, to
  a missing currency sign, or to the name of the company.
- **All three accepted wrong statements** have a reason that names the right period or scale.
  In one case the reason calls the statement unsupported, but the verdict accepts it.

### Rules after the run

`sec-html-tables-v2` was compared with v1 on the 57 local filings, without a model. Row, columns and
shown value are the same for every value that both versions read. Of 47,618 values, 1,856 lose
a section that had already ended, 3,359 get the heading beside the column labels, 50 are read in
addition and 4 are withheld. The questions above led to these corrections, so they cannot prove
their effect. That needs new questions.

## Second trial: reasoning effort of the evidence check

Status: run once, the application keeps `low`, see [Result](#result-of-the-second-trial). Most right values that the first trial lost were rejected by the evidence
check itself. This trial measures whether the effort `medium` judges better than `low`, which the
application uses. It also shows the corrected rules on new questions.

### Method

The [script](../backend/scripts/sec_check_effort_trial.py) asks 39 new questions once, with labels
and the rules `sec-html-tables-v2`. The check then judges every answer and 214 statements about one
cell with both efforts. Input, prompt and model are the same. `medium` may write four times as much,
because reasoning counts as output.

| Group | Values | Use |
| --- | ---: | --- |
| `tagged` | 27 | Question, and one right and up to three wrong statements about the cell |
| `cell` | 27 | Only the statements, from another row of the same filings |
| `release` | 6 | Question, read by hand in the original |
| `text` | 6 | Question about a sentence, read by hand in the original |

- No row of the first trial is used again. A hash chooses the tagged values.
- Tagged values are skipped if their labels state no scale or no year. Rejecting a right statement
  about them could be correct. This uses the table rules, so the trial does not measure how often
  labels are missing.
- Answers that are not simply right or withheld are read by hand before the verdicts are compared.
- The effort that goes first changes by a hash, because the second call may be faster.

### Decision

The application changes to `medium` only if all four points hold. Otherwise it keeps `low`.

1. `medium` accepts no more wrong statements and answers than `low`.
2. `medium` accepts at least 4 more right statements and answers than `low`.
3. The median check takes at most 3 seconds longer.
4. `medium` loses no more checks to errors than `low`.

A change would also need a larger output limit in the application. Independent of the effort, no
answer with a wrong value may pass the check.

### Run

Without `--live`, the script selects the questions and checks every request locally:

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_check_effort_trial
```

The paid run needs the approval of the owner. It makes up to 545 calls, estimated at 0.15 to 0.19
USD from the costs of the first trial. It starts no call that could exceed 0.50 USD in total by the
prices in the code. A repeated run asks only for missing results.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_check_effort_trial --live
```

Frozen before the run (SHA-256, first twelve digits):

| File | Checksum |
| --- | --- |
| `sec_check_effort_trial.py` | `d04a71dff5a0` |
| `questions-effort.json` | `381b4cac59a1` |

### Result of the second trial

The owner ran the trial once on 2027-01-01 with the frozen files. It made 545 calls for 0.147 USD by
the prices in the code. No check was lost. **The application keeps `low`**, because point 2 of the
decision is not met.

| | `low` | `medium` |
| --- | ---: | ---: |
| Right statements about one cell accepted | 47 of 54 | 47 of 54 |
| Wrong statements about one cell accepted | 2 of 160 | 0 of 160 |
| Right answers shown | 33 of 39 | 31 of 39 |
| Answers rejected | 5 | 7 |
| Answers with the wrong value shown | 1 | 1 |
| Median seconds for each check | 0.74 | 0.79 |
| Micro-USD for each check | 229 | 269 |

| Point of the decision | Result |
| --- | --- |
| 1. No more wrong ones accepted | Met, 1 instead of 3 |
| 2. At least 4 more right ones accepted | **Not met**, 78 instead of 80 |
| 3. At most 3 seconds longer | Met |
| 4. No more lost checks | Met |

The separate goal that no wrong value is shown was missed once. Asked for the consolidated revenues
of Financial Products, the model cited the column "Financial Products" (3,592) instead of
"Consolidated" (2,932). Its statement is true for the cited cell and does not say "consolidated".
The check does not see the question, so neither effort could notice it.

Reasons for the rejections:

- **The titles of this trial were not those of the application.** They were written like "MU 10-K
  2026-09-03". The check read the date as a publication date that it must not accept from a title, or
  did not take a ticker for the name of the company. This explains 5 of the 12 rejections with `low`
  and 8 of the 14 with `medium`. The application uses titles such as "Cipher Digital Inc. Current
  Report 2026-11", with the company name and without a day. The first trial had the same flaw. The
  real rate of wrong rejections is probably lower, but that is not measured. Without these cases
  `medium` accepts only one right statement more than `low`, so the decision does not change.
- **Sentences without their period.** Two of the six text answers were rejected because the cited
  sentence names no period. It stands in a heading above, which the check does not get. This also
  applies to the application. In the 57 local filings, 191 of 2,461 sentences with a dollar amount
  in millions or billions have no year in their paragraph. [ADR-0033](../docs/adr/0033-show-period-line-of-sec-paragraphs.md)
  shows the line above if it is certain.
- **Correct or defensible.** One answer cited the cell of another period. In two cases the amount is
  a deferred tax asset or a change, and the statement did not say so.

## Third trial: period lines

Status: run once, the line stays, see [Result](#result-of-the-third-trial). Some sentences state a number without their period, which stands in a line
above. This trial measures whether giving this line to the model and the check
([ADR-0033](../docs/adr/0033-show-period-line-of-sec-paragraphs.md)) leads to more right answers, and
whether the check then accepts wrong periods.

### Method

The [script](../backend/scripts/sec_period_line_trial.py) asks 21 questions about such sentences
twice, `without` and `with` the line. Passages, prompts, model and evidence check are otherwise the
same. The titles and the input limit are those of the application. The check also judges 71 prepared
statements with and without the line, each about one cited paragraph.

| Statement | Number |
| --- | ---: |
| Right | 21 |
| Right value, same period of another year | 21 |
| Right value, another length or quarter | 21 |
| Plan or balance of another time, reported for the period of the line | 5 |
| Value of another time from the same sentence | 3 |

- All sentences were read by hand in ten filings. A hash gave their order. A filing has at most
  three questions. Sentences that do not name their segment or metric were skipped.
- The rules for the line were written with the same filings. The trial therefore shows how the model
  uses a right line, not how often the line is right.
- Single events such as contracts, which the line must not date, are not part of this trial.
- The period of every shown answer is read by hand. The script compares amounts only.

### Decision

1. The check accepts no more wrong statements with the line than without it, and no shown answer
   gives a wrong period or amount. If this fails, the line is not released until it is corrected.
2. At least 4 more right answers are shown with the line.
3. The check accepts no fewer right statements with the line.

If only point 2 or 3 fails, the line brings no proven benefit and the owner decides whether to remove
it.

### Run

Without `--live`, the script builds the questions and checks every request locally:

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_period_line_trial
```

The paid run needs the approval of the owner. It makes up to 226 calls, estimated at 0.08 USD by the
prices in the code. An earlier bill was about 1.5 times such an estimate. The script starts no call
that could exceed 0.50 USD in total. A repeated run asks only for missing results.

```bash
uv run --no-cache --directory backend --no-sync python -m scripts.sec_period_line_trial --live
```

Frozen before the run (SHA-256, first twelve digits):

| File | Checksum |
| --- | --- |
| `sec_period_line_trial.py` | `e3ecf8adb864` |
| `questions-period.json` | `66c5afb049f6` |

### Result of the third trial

The owner ran the trial once on 2027-01-01 with the frozen files and the rules `sec-html-context-v2`.
It made 226 calls for 0.065 USD by the prices in the code. No call was lost. Every answer was read by
hand. **The line stays**, because all three points of the decision are met.

| | `without` | `with` |
| --- | ---: | ---: |
| Right answers shown | 16 of 21 | 20 of 21 |
| Right answers rejected | 5 | 1 |
| Answers with a wrong period or amount shown | 0 | 0 |
| Right statements accepted | 5 of 21 | 21 of 21 |
| Wrong statements accepted | 2 of 50 | 2 of 50 |

The script counts two more answers of each variant as another amount. They are right: they give the
exact value from a table (8.234 billion and 23,276 million) instead of the rounded one in the
sentence.

- **Point 2 is met without margin**, with exactly 4 more right answers. The model often cites the
  heading itself if it is in the same passage, so many answers pass without the line as well. The
  prepared statements cite only the paragraph and show the effect more clearly.
- **Wrong statements without the line:** the check twice accepted the year before. It took the month
  in the document title for the fiscal year. This did not happen with the line.
- **Wrong statements with the line:** once the verdict accepts nine months although its own reason
  says that they are not established. Once "is investing approximately $700 million" passed as
  an investment made in the quarter. The instruction not to report a plan as a result of the period
  is therefore not always followed. The other four such statements were rejected.
- **The one rejected answer** also cited parts of a table heading, which the check could not connect
  to the comparison of two years.

21 questions from nine filings show a large effect only. They cannot prove a low error rate.
