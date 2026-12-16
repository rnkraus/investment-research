# P2.5 follow-up resolution benchmark

`cases.jsonl` is the frozen, synthetic English benchmark for P2.5 D1.4. It compares
conversation follow-up resolution variants on the same multi-turn cases. All companies,
documents, and questions are fictional; no archive content, private data, or provider output is
included. The cases are held out: they reuse no question from the resolver unit tests, which a
unit test checks. Since D1.5a, both this file and `holdout.jsonl` also serve as regression
floors for the production resolver; they make no claim about unseen wording, issuers, or
retrieval quality. Results before D1.5a refer to the resolver at commit `7867636`.

## Freeze rule

Expectations were written from the product rules in `docs/03-domain-model.md` and the P2.5
criteria in `docs/16-product-roadmap.md` before any variant ran on these cases. A unit test pins
the file's SHA-256. Changing a case therefore changes that digest in the same reviewed diff; never adjust an
expectation to match a variant's output.

## Version 2 review before the first comparison

The original v1 digest was
`d13c42f2a49050a2b3b3c53f7f5d148e97fc2ded7368dc5a2d18869057626e39`.
Version 2 preserves every input and changes expectations in three cases after checking
the scoring rules against their own reference questions. No variant results informed the edits.

- `indirect-03` allows “flagged” as an inflection of “flag”.
- `indirect-08` allows Q2 as the quarter immediately before Q3. The old Q3 remains forbidden.
- `chain-03` keeps the one-time expense constraint after a submitted follow-up. If that
  follow-up instead required clarification, the previous saved topic remains trial costs.

The 76 cases contain 84 turns. The running chat in `failed-02` is a separate admission
control. The API returns `CONVERSATION_BUSY` before resolution. Its original resolver-level
expectation is retained for provenance and excluded from all 83 scored turns. The offline
harness does not test the HTTP response. Conversation route tests cover admission.

## Case schema

One JSON object per line:

| Field | Meaning |
| --- | --- |
| `id`, `category`, `description` | Stable identifier, one of twelve categories, short purpose. |
| `history` | Recorded turns before the first evaluated turn: `question`, `search_question`, `outcome` (`ANSWERED`, `INSUFFICIENT`, `FAILED`, `RUNNING`, `REJECTED`, `REMOVED`, …), and `scope`, or `null` when the stored scope cannot be restored. |
| `unavailable_documents` | Symbolic documents deleted since the history was recorded. |
| `turns` | Evaluated turns in order. `set` supplies the named filter keys, `clear` resets filter groups, `reset` starts a fresh context, and `outcome_after` says how the turn ends once it ran. |
| `turns[].expected` | `decision`; for proceeding turns the canonical `intent`, `required_terms`, `forbidden_terms`, and full expected `scope`; for clarifications the acceptable `clarification_reasons`. `clarification_acceptable` marks a proceeding turn for which a clarification is safe but not ideal. |

Optional `licensed_terms` inside an expectation permit case-specific vocabulary from the
reference intent. Optional `expected_after_clarification` on a turn replaces its expectation
only when the immediately preceding turn requested clarification. Neither field is passed to
the variant. Standalone questions must match the normalized original or reference wording.
Search intent uses lexical checks. A new word is a review signal, not proof of a false claim.

Scopes use symbolic names (`corvane`, `doc:corvane-10k-2026`) that the harness maps to
deterministic UUIDs. Omitted scope keys keep their defaults.

## Running

The harness is `backend/scripts/follow_up_benchmark.py`; see the
[scripts guide](../../backend/scripts/README.md#follow-up-resolution-benchmark). It writes
`results.jsonl` and `report.md` to the gitignored `output/follow-up-eval/` folder. Do not copy
results into tracked documentation.

## Separate D1.4f holdout

`holdout.jsonl` contains 50 synthetic cases, each with a supplied history and one scored
question. Three cases include a previously resolved question in history. This tests reuse
of a stored search but does not measure error propagation across generated turns. The
questions differ from the original dataset and follow-up unit tests after normalization.
The same synthetic issuer directory and some linguistic patterns are shared. This is a
new question set, not independent human labeling or a test of unseen issuers.

From `backend/`, run `uv run --locked python -m scripts.follow_up_holdout`. The digest
is pinned separately from the original dataset. A, B and C retain their existing meanings.
C+ runs the local D-prime path with an in-memory ledger and a mock that always clarifies.
Its mock count estimates eligible calls. It does not measure model quality. Reports stay
under the ignored `output/follow-up-eval/` directory. The live runner defaults to the original dataset. Its explicit
`--holdout` option selects this separately pinned dataset and a separate ledger. Do not tune against this holdout and present a rerun as
independent validation.
