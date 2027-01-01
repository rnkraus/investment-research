import assert from "node:assert/strict";
import test from "node:test";
import {
  chatUsage,
  withRewriteUsage,
} from "../src/features/archive/research-cost.ts";
import { isResearchUsageSummary } from "../src/lib/api/research-stream.ts";

function usage(kind, amount) {
  return {
    generation_model: null,
    input_tokens: 10,
    output_tokens: 3,
    estimated_cost_micro_usd: amount,
    conservative_cost_micro_usd: 0,
    unknown_usage_attempts: 0,
    cost_by_operation_micro_usd: { [kind]: amount },
  };
}
const live = {
  researchRequestId: "a",
  status: "COMPLETED",
  providerUsage: usage("ANSWER_GENERATION", 35),
};
const saved = {
  research_request_id: "a",
  outcome: "ANSWERED",
  usage: { summary: live.providerUsage },
};

test("chat totals count a synchronized request once, ignore removed turns and stay scoped", () => {
  const total = chatUsage(
    [
      saved,
      { ...saved, research_request_id: "b" },
      { ...saved, research_request_id: "c", outcome: "REMOVED" },
    ],
    [],
    live,
  );
  assert.equal(total.estimated_cost_micro_usd, 70);
  assert.deepEqual(total.cost_by_operation_micro_usd, {
    ANSWER_GENERATION: 70,
  });
  assert.equal(chatUsage([], [], {}), undefined);
  assert.equal(
    chatUsage([{ ...saved, usage: null }], [], {}).estimated_cost_micro_usd,
    null,
  );
  assert.equal(
    chatUsage([{ ...saved, research_request_id: "b", usage: null }], [], live)
      .unknown_usage_attempts,
    1,
  );
});

test("incognito rewrites are added to measured answers and retrieval only once", () => {
  const rewrite = usage("FOLLOW_UP_REWRITE", 2);
  const answer = withRewriteUsage(live, rewrite);
  assert.equal(answer.providerUsage.estimated_cost_micro_usd, 37);
  assert.equal(answer.providerUsage.input_tokens, 20);
  const sources = withRewriteUsage(
    {
      researchRequestId: "b",
      status: "SOURCES_LISTED",
      retrievalUsage: { status: "RECORDED", summary: usage("RERANKING", 11) },
    },
    rewrite,
  );
  assert.equal(sources.retrievalUsage.summary.estimated_cost_micro_usd, 13);
  const total = chatUsage([], [{ session: answer }], sources);
  assert.equal(total.estimated_cost_micro_usd, 50);
  assert.equal(total.cost_by_operation_micro_usd.FOLLOW_UP_REWRITE, 4);
});

test("no recorded provider calls do not make a measured total partial", () => {
  const none = { status: "NONE_RECORDED", summary: null };
  const free = { ...saved, research_request_id: "b", usage: none };
  const sources = {
    researchRequestId: "b",
    status: "SOURCES_LISTED",
    retrievalUsage: none,
  };
  for (const total of [
    chatUsage([saved, free], [], sources),
    chatUsage([saved, free], [], {}),
    chatUsage([], [{ session: live }], sources),
  ]) {
    assert.equal(total.estimated_cost_micro_usd, 35);
    assert.equal(total.unknown_usage_attempts, 0);
  }
  assert.equal(chatUsage([free], [], sources), undefined);
  const unavailable = { status: "UNAVAILABLE", summary: null };
  const partial = chatUsage([saved, { ...free, usage: unavailable }], [], {});
  assert.equal(partial.estimated_cost_micro_usd, 35);
  assert.equal(partial.unknown_usage_attempts, 1);
});

test("a measured rewrite remains complete when retrieval made no provider call", () => {
  const rewrite = usage("FOLLOW_UP_REWRITE", 2);
  for (const status of ["NONE_RECORDED", "UNAVAILABLE"]) {
    const result = withRewriteUsage(
      { status: "SOURCES_LISTED", retrievalUsage: { status, summary: null } },
      rewrite,
    );
    const summary = result.retrievalUsage.summary;
    assert.equal(summary.estimated_cost_micro_usd, 2);
    assert.equal(
      summary.unknown_usage_attempts,
      status === "UNAVAILABLE" ? 1 : 0,
    );
  }
});

test("timing accepts only bounded, non-overlapping breakdowns and legacy summaries", () => {
  const base = usage("ANSWER_GENERATION", 0);
  const timing = {
    total_ms: 210,
    stages_ms: { RETRIEVAL: 20, RERANKING: 140, OTHER: 50 },
  };
  assert.ok(isResearchUsageSummary(base));
  assert.ok(isResearchUsageSummary({ ...base, timing }));
  for (const invalid of [
    { ...timing, total_ms: 211 },
    { ...timing, total_ms: Number.MAX_SAFE_INTEGER + 1 },
    { ...timing, untrusted: "text" },
    { total_ms: 0, stages_ms: {} },
    { total_ms: 1, stages_ms: { UNKNOWN: 1 } },
    { total_ms: 1, stages_ms: { RERANKING: -1, OTHER: 2 } },
  ])
    assert.equal(isResearchUsageSummary({ ...base, timing: invalid }), false);
});

test("temporary processing time includes the rewrite once without changing chat totals", () => {
  const rewrite = {
    ...usage("FOLLOW_UP_REWRITE", 0),
    timing: { total_ms: 30, stages_ms: { FOLLOW_UP_REWRITE: 30 } },
  };
  const session = {
    ...live,
    providerUsage: {
      ...live.providerUsage,
      timing: { total_ms: 120, stages_ms: { ANSWER_GENERATION: 120 } },
    },
  };
  const result = withRewriteUsage(session, rewrite);
  assert.deepEqual(result.providerUsage.timing, {
    total_ms: 150,
    stages_ms: { FOLLOW_UP_REWRITE: 30, ANSWER_GENERATION: 120 },
  });
  assert.equal(session.providerUsage.timing.total_ms, 120);
  assert.equal(chatUsage([], [], result).timing, undefined);
  assert.equal(withRewriteUsage(live, rewrite).providerUsage.timing, undefined);
});

test("cost breakdowns must match the measured total and known operations", () => {
  const valid = usage("STATEMENT_SUPPORT", 10);
  assert.ok(isResearchUsageSummary(valid));
  assert.ok(isResearchUsageSummary(usage("RERANKING", 0)));
  assert.equal(
    isResearchUsageSummary({ ...valid, estimated_cost_micro_usd: 11 }),
    false,
  );
  assert.equal(isResearchUsageSummary(usage("UNKNOWN", 10)), false);
  assert.equal(isResearchUsageSummary(usage("QUERY_PLANNING", -1)), false);
});
