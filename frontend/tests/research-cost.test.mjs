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
