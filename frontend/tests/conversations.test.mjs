import assert from "node:assert/strict";
import test from "node:test";
import { ApiProtocolError, createApiClient } from "../src/lib/api/client.ts";
import { isConversation } from "../src/lib/api/conversations.ts";

const id = (n) => "10000000-0000-4000-8000-00000000000" + n;
const created_at = "2026-01-01T00:00:00Z";
const summary = {
  id: id(1),
  title: "Research",
  created_at,
  last_activity_at: created_at,
};
const conversation = {
  conversation_id: id(1),
  expected_ordinal: 0,
  submission_key: id(4),
};
const admission = {
  event: "research.turn",
  schema_version: "1.0",
  conversation_id: id(1),
  turn_id: id(2),
  ordinal: 0,
  state: "PENDING",
  replayed: false,
  research_request_id: id(3),
};
const result = {
  event: "answer.insufficient",
  schema_version: "1.0",
  research_request_id: id(3),
  coverage: "INSUFFICIENT",
  message: "Insufficient evidence.",
};
async function run(events, input = { conversation }) {
  const body = events
    .map((e) => "event: " + e.event + "\ndata: " + JSON.stringify(e) + "\n\n")
    .join("");
  const api = createApiClient(
    async () =>
      new Response(body, { headers: { "content-type": "text/event-stream" } }),
  );
  const turns = [],
    output = [];
  for await (const e of api.streamResearch(input, undefined, (t) =>
    turns.push(t),
  ))
    output.push(e);
  return { turns, output };
}
test("a chat admission is routed separately from its answer", async () => {
  assert.deepEqual(await run([admission, result]), {
    turns: [admission],
    output: [result],
  });
});
test("idempotent replay only acknowledges an existing turn", async () => {
  const replay = { ...admission, replayed: true, state: "COMPLETED" };
  assert.deepEqual(await run([replay]), { turns: [replay], output: [] });
  await assert.rejects(run([replay, result]), ApiProtocolError);
});
test("reject missing, duplicate, foreign and out-of-order chat events", async () => {
  for (const events of [
    [],
    [result],
    [admission, admission],
    [{ ...admission, ordinal: 1 }],
    [{ ...admission, conversation_id: id(7) }],
    [admission, { ...result, research_request_id: id(8) }],
  ]) {
    await assert.rejects(run(events), ApiProtocolError);
  }
  await assert.rejects(run([admission], {}), ApiProtocolError);
});
const statement = {
  statement_id: id(5),
  text: "Fact",
  citations: [{ evidence_span_id: id(6), relationship: "SUPPORTS" }],
};
const answer = {
  validation: "VALIDATED",
  coverage: "COMPLETE",
  statements: [statement],
};
const turn = {
  id: id(2),
  created_at,
  state: "COMPLETED",
  ordinal: 0,
  mode: "answer",
  research_request_id: id(3),
  question: "Question?",
  search_question: null,
  outcome: "ANSWERED",
  output_retained: true,
  usage: null,
  context: null,
  answer,
};
const valid = (...turns) => isConversation({ ...summary, turns });
test("history requires validated statements, supporting citations and unique turns", () => {
  assert.ok(valid(turn));
  for (const patch of [
    { validation: "REJECTED" },
    { statements: [] },
    { statements: [{ ...statement, citations: [] }] },
  ])
    assert.equal(valid({ ...turn, answer: { ...answer, ...patch } }), false);
  assert.equal(valid(turn, { ...turn, ordinal: 1 }), false);
  assert.equal(valid(turn, { ...turn, ordinal: 1, id: id(9) }), false);
});
test("removed turns can only be restored as content-free placeholders", () => {
  const removed = {
    ...turn,
    state: "REMOVED",
    outcome: "REMOVED",
    research_request_id: null,
    answer: null,
    question: null,
    output_retained: false,
  };
  assert.ok(valid(removed));
  assert.equal(valid({ ...removed, question: "Deleted content" }), false);
});
test("chat reads reject another conversation; previews bind to question and ordinal", async () => {
  const mock = (data) =>
    createApiClient(async () => Response.json(data)).conversations;
  await assert.rejects(
    mock({ ...summary, turns: [] }).read(id(2)),
    ApiProtocolError,
  );
  const input = { expected_ordinal: 1, question: "And 2027?" };
  const preview = {
    expected_ordinal: 1,
    preview_token: "a".repeat(64),
    resolution: {
      decision: "RESOLVED",
      original_question: input.question,
      search_question: "Sales in 2027?",
      scope: { temporal_mode: "CURRENT", document_ids: [] },
    },
  };
  assert.deepEqual(await mock(preview).resolve(id(1), input), preview);
  for (const patch of [{ expected_ordinal: 2 }, { question: "Different?" }])
    await assert.rejects(
      mock(preview).resolve(id(1), { ...input, ...patch }),
      ApiProtocolError,
    );
});

test("only ambiguous references may advertise an AI rewrite", async () => {
  const input = { expected_ordinal: 1, question: "How did it change?" };
  const resolution = {
    original_question: input.question,
    decision: "CLARIFICATION_REQUIRED",
    clarification: "AMBIGUOUS_REFERENCE",
    search_question: null,
  };
  const resolve = (eligible, patch = {}) =>
    createApiClient(async () =>
      Response.json({
        expected_ordinal: 1,
        preview_token: "b".repeat(64),
        resolution: { ...resolution, ...patch },
        rewrite_eligible: eligible,
      }),
    ).conversations.resolve(id(1), input);
  assert.equal((await resolve(true)).rewrite_eligible, true);
  assert.equal((await resolve(false)).rewrite_eligible, false);
  await assert.rejects(resolve("true"), ApiProtocolError);
  await assert.rejects(
    resolve(true, { clarification: "SCOPE_CONFLICT" }),
    ApiProtocolError,
  );
});

test("incognito follow-ups never target saved history and reject mixed-up replies", async () => {
  const input = {
    submission_key: id(4),
    previous_search: "Revenue for Example in 2026?",
    question: "And 2027?",
    ai_assisted: true,
  };
  const resolution = {
    decision: "RESOLVED",
    original_question: input.question,
    search_question: "Revenue for Example in 2027?",
    scope: { temporal_mode: "CURRENT", document_ids: [] },
  };
  const api = createApiClient(async (url, init) => {
    assert.equal(url, "/api/v1/conversations/incognito/resolve");
    assert.equal(init.cache, "no-store");
    assert.deepEqual(JSON.parse(init.body), input);
    return Response.json(resolution);
  });
  assert.deepEqual(await api.conversations.resolveIncognito(input), resolution);
  await assert.rejects(
    createApiClient(async () =>
      Response.json({ ...resolution, original_question: "Other?" }),
    ).conversations.resolveIncognito(input),
    ApiProtocolError,
  );
  await assert.rejects(
    run([admission, result], { incognito: true }),
    ApiProtocolError,
  );
});

test("review-only warnings keep their positions and never stand in for validated citations", () => {
  const warning = {
    ordinal: 0,
    text: "Unverified",
    reason: "Not supported",
    passages: [{ title: "Report", page_number: 3, text: "Original text" }],
  };
  const partial = {
    ...answer,
    coverage: "PARTIAL",
    support_warnings: [warning],
  };
  assert.ok(valid({ ...turn, answer: partial }));
  assert.ok(
    valid({
      ...turn,
      outcome: "REJECTED",
      answer: {
        ...partial,
        coverage: null,
        validation: "REJECTED",
        statements: [],
      },
    }),
  );
  assert.equal(
    valid({ ...turn, answer: { ...partial, statements: [] } }),
    false,
  );
  for (const warnings of [
    [warning, warning],
    [{ ...warning, ordinal: 2 }],
    [{ ...warning, passages: [] }],
    [{ ...warning, reason: null }],
  ]) {
    assert.equal(
      valid({ ...turn, answer: { ...partial, support_warnings: warnings } }),
      false,
    );
  }
});
