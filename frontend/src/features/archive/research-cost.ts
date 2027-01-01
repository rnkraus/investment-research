import type { ResearchUsageSummary as Usage } from "../../lib/api/contracts.ts";
import type { Turn } from "../../lib/api/conversations.ts";
import type { ResearchSession } from "./research-session.ts";

export function sessionUsage(session: ResearchSession) {
  return session.providerUsage ?? session.retrievalUsage?.summary ?? undefined;
}

// A confirmed absence of calls (null) differs from an unavailable report (undefined).
function measuredUsage(session: ResearchSession) {
  return (
    sessionUsage(session) ??
    (session.retrievalUsage?.status === "NONE_RECORDED" ? null : undefined)
  );
}

function sumKnown(a: number | null, b: number | null) {
  return a === null && b === null ? null : (a ?? 0) + (b ?? 0);
}

// Keep all amounts in integer micro-USD until the final display.
function combine(items: (Usage | undefined)[]): Usage {
  const costs: Record<string, number> = {};
  let estimated: number | null = null;
  let input: number | null = null;
  let output: number | null = null;
  let conservative = 0;
  let unknown = 0;
  for (const usage of items) {
    if (!usage) {
      unknown++;
      continue;
    }
    estimated = sumKnown(estimated, usage.estimated_cost_micro_usd);
    input = sumKnown(input, usage.input_tokens);
    output = sumKnown(output, usage.output_tokens);
    conservative += usage.conservative_cost_micro_usd;
    unknown += usage.unknown_usage_attempts;
    const breakdown =
      usage.cost_by_operation_micro_usd ??
      (usage.estimated_cost_micro_usd == null
        ? {}
        : { OTHER: usage.estimated_cost_micro_usd });
    for (const [kind, amount] of Object.entries(breakdown))
      costs[kind] = (costs[kind] ?? 0) + amount;
  }
  return {
    generation_model: items[0]?.generation_model ?? null,
    input_tokens: input,
    output_tokens: output,
    estimated_cost_micro_usd: estimated,
    cost_by_operation_micro_usd: costs,
    conservative_cost_micro_usd: conservative,
    unknown_usage_attempts: unknown,
  };
}

export function withRewriteUsage(
  session: ResearchSession,
  rewrite?: Usage | null,
): ResearchSession {
  if (
    !rewrite ||
    ![
      "COMPLETED",
      "INSUFFICIENT",
      "PROMPT_EXPORTED",
      "SOURCES_LISTED",
    ].includes(session.status)
  )
    return session;
  const measured = measuredUsage(session);
  const combined = combine(measured === null ? [rewrite] : [measured, rewrite]);
  // Temporary follow-ups return the pre-admission rewrite separately. Never
  // report that one step as the entire answer or include time spent confirming it.
  const timing = measured?.timing;
  const rewriteMs = rewrite.timing?.stages_ms.FOLLOW_UP_REWRITE;
  const summary =
    timing &&
    rewriteMs !== undefined &&
    timing.stages_ms.FOLLOW_UP_REWRITE === undefined
      ? {
          ...combined,
          timing: {
            total_ms: timing.total_ms + rewriteMs,
            stages_ms: { ...timing.stages_ms, FOLLOW_UP_REWRITE: rewriteMs },
          },
        }
      : combined;
  return session.retrievalUsage
    ? { ...session, retrievalUsage: { status: "RECORDED", summary } }
    : { ...session, providerUsage: summary };
}

export function chatUsage(
  turns: readonly Turn[],
  temporary: readonly { session: ResearchSession }[],
  live: ResearchSession,
) {
  const byRequest = new Map<string, Usage | null | undefined>();
  for (const turn of turns) {
    if (
      turn.research_request_id &&
      turn.outcome !== "REMOVED" &&
      turn.outcome !== "RUNNING"
    )
      byRequest.set(
        turn.research_request_id,
        turn.usage?.summary ??
          (turn.usage?.status === "NONE_RECORDED" ? null : undefined),
      );
  }
  // An admitted request may already be visible in the refreshed conversation.
  for (const { session } of [...temporary, { session: live }]) {
    const id = session.researchRequestId;
    if (!id || session.status === "RUNNING") continue;
    const measured = measuredUsage(session);
    if (!byRequest.has(id) || (!byRequest.get(id) && measured !== undefined))
      byRequest.set(id, measured);
  }
  const items = [...byRequest.values()].filter((item) => item !== null);
  return items.length ? combine(items) : undefined;
}
