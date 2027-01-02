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

const stageNames = {
  FOLLOW_UP_REWRITE: "Follow-up rewrite",
  QUERY_PLANNING: "Query planning",
  QUERY_EMBEDDING: "Query embedding",
  RETRIEVAL: "Retrieval & preparation",
  RERANKING: "Reranking",
  ANSWER_GENERATION: "Answer generation",
  STATEMENT_SUPPORT: "Evidence check",
  OTHER: "Other processing",
};

function duration(ms: number) {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(2)} s`;
}

function ProcessingTime({ timing }: { timing: NonNullable<Usage["timing"]> }) {
  const panelId = useId();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen(!open)}
        className="ml-2 inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded px-1 align-middle font-medium text-muted tabular-nums hover:bg-surface-raised hover:text-accent focus-visible:outline-accent"
      >
        <svg
          aria-hidden="true"
          width="13"
          height="13"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        >
          <circle cx="8" cy="8" r="6.5" />
          <path d="M8 4.5V8l2.5 1.5" />
        </svg>
        <span className="sr-only">Processing time</span>
        {duration(timing.total_ms)}
        <svg
          aria-hidden="true"
          width="12"
          height="12"
          viewBox="0 0 12 12"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          className={open ? "rotate-180" : ""}
        >
          <path d="m2 4 4 4 4-4" />
        </svg>
      </button>
      <span
        id={panelId}
        hidden={!open}
        className="mt-2 mb-1 block w-full max-w-sm rounded-xl border border-line bg-surface px-3 py-2.5 text-left text-xs leading-5 text-muted tabular-nums"
      >
        <span className="flex items-center justify-between gap-3 border-b border-line pb-1.5 font-semibold text-ink">
          <span>Processing time</span>
          <span>{duration(timing.total_ms)}</span>
        </span>
        {Object.entries(stageNames).map(([key, label]) => {
          const ms = timing.stages_ms[key];
          if (ms === undefined || (key === "OTHER" && ms === 0)) return null;
          return (
            <span
              key={key}
              className="mt-1.5 grid grid-cols-[minmax(0,1.8fr)_minmax(1.5rem,1fr)_4rem] items-center gap-2"
            >
              <span>{label}</span>
              <span
                aria-hidden="true"
                className="h-1 overflow-hidden rounded-full bg-surface-raised"
              >
                <span
                  className="block h-full rounded-full bg-accent"
                  style={{
                    width: timing.total_ms
                      ? `${(100 * ms) / timing.total_ms}%`
                      : "0%",
                  }}
                />
              </span>
              <span className="text-right text-ink">{duration(ms)}</span>
            </span>
          );
        })}
        <span className="mt-2 block border-t border-line pt-1.5 text-subtle">
          Parallel calls count once. Includes server processing only.
        </span>
      </span>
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
      {usage.timing && <ProcessingTime timing={usage.timing} />}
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
