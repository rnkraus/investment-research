import { useId, useState } from "react";
import { createPortal } from "react-dom";
import type { ResearchUsageSummary as Usage } from "../../lib/api/contracts";
import { formatCost, usageDetails, usageWarnings } from "./research-request";

const labels: Record<string, string> = {
  FOLLOW_UP_REWRITE: "Follow-up rewrite",
  QUERY_PLANNING: "Query planning",
  QUERY_EMBEDDING: "Query embedding",
  RERANKING: "Reranking",
  ANSWER_GENERATION: "Answer generation",
  STATEMENT_SUPPORT: "Evidence check",
  OTHER: "Unitemized usage",
};

function Price({ usage }: { usage: Usage }) {
  const id = useId();
  const [position, setPosition] = useState<{
    left: number;
    top?: number;
    bottom?: number;
  }>();
  function open(button: HTMLButtonElement) {
    const rect = button.getBoundingClientRect();
    setPosition({
      left: Math.max(8, Math.min(rect.left, window.innerWidth - 288)),
      ...(rect.top > window.innerHeight / 2
        ? { bottom: window.innerHeight - rect.top + 6 }
        : { top: rect.bottom + 6 }),
    });
  }
  const amount = usage.estimated_cost_micro_usd;
  if (amount === null) return <>Cost unavailable</>;
  return (
    <>
      <button
        type="button"
        className="cursor-help rounded font-medium tabular-nums underline decoration-dotted underline-offset-4 hover:text-ink focus-visible:outline-accent"
        aria-describedby={position ? id : undefined}
        onMouseEnter={(e) => open(e.currentTarget)}
        onMouseLeave={() => setPosition(undefined)}
        onFocus={(e) => open(e.currentTarget)}
        onBlur={() => setPosition(undefined)}
        onClick={(e) => open(e.currentTarget)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setPosition(undefined);
        }}
      >
        Est. {formatCost(amount)}
      </button>
      {position &&
        createPortal(
          <span
            id={id}
            role="tooltip"
            style={position}
            className="pointer-events-none fixed z-[100] w-[280px] max-w-[95vw] rounded-xl border border-line-strong bg-surface p-3 text-xs leading-5 text-ink shadow-lg"
          >
            <strong>Estimated cost</strong>
            {Object.entries(labels).map(([key, label]) => {
              const cost = usage.cost_by_operation_micro_usd?.[key];
              return cost == null ? null : (
                <span className="flex justify-between gap-2" key={key}>
                  {label}
                  <span className="tabular-nums">{formatCost(cost)}</span>
                </span>
              );
            })}
            {!usage.cost_by_operation_micro_usd && (
              <span className="block">Breakdown unavailable</span>
            )}
            <span className="mt-1 flex justify-between border-t border-line pt-1 font-semibold">
              Total<span>{formatCost(amount)}</span>
            </span>
            {usageWarnings(usage).map((w) => (
              <span className="block text-muted" key={w}>
                {w}
              </span>
            ))}
            <span className="block text-subtle">Pinecone excluded</span>
          </span>,
          document.body,
        )}
    </>
  );
}

export function UsageDetails({ usage }: { usage?: Usage }) {
  if (!usage) return null;
  const details = usageDetails(usage);
  const warnings = usageWarnings(usage);
  return (
    <>
      {details.length ? details.join(" · ") + " · " : ""}
      <Price usage={usage} />
      {warnings.length ? " · " + warnings.join(" · ") : ""}
    </>
  );
}

export function ChatCost({ usage }: { usage?: Usage }) {
  if (!usage) return null;
  return (
    <div className="mt-2 self-end text-right text-xs leading-5 text-muted @min-[44rem]:absolute @min-[44rem]:right-4 @min-[44rem]:bottom-4 @min-[44rem]:w-28">
      <span className="mr-2 @min-[44rem]:mr-0 @min-[44rem]:block">
        Chat total
      </span>
      <Price usage={usage} />
      {usage.unknown_usage_attempts > 0 &&
        usage.estimated_cost_micro_usd !== null && (
          <span className="ml-1">(partial)</span>
        )}
    </div>
  );
}
