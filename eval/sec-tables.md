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

Status: prepared, not run. Most right values that the first trial lost were rejected by the evidence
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
