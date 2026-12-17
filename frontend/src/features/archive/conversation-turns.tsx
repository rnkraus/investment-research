import { WarningCard, WarningQuote } from "./rejection-diagnostic";
import { useId, useRef } from "react";
import type { Turn } from "@/lib/api/conversations";
import { ResearchProgress } from "./research-progress";
import { beginResearchSession } from "./research-session";
import { UsageDetails } from "./usage-details";

const notices: Record<
  Exclude<Turn["outcome"], "ANSWERED" | "RUNNING">,
  string
> = {
  REMOVED: "This turn was removed because a source was deleted.",
  REJECTED: "Evidence validation rejected this answer.",
  FAILED: "Research failed. No validated answer was saved.",
  INTERRUPTED: "Research was interrupted.",
  INSUFFICIENT: "The archive did not contain enough evidence.",
  OUTPUT_NOT_RETAINED:
    "The result was not retained. The original question is saved.",
  ANSWER_UNAVAILABLE: "This answer or one of its sources is unavailable.",
};

export function Interpretation({
  text,
  edit,
}: {
  text: string;
  edit: (text: string) => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLSpanElement>(null);
  function show() {
    const rect = trigger.current?.getBoundingClientRect();
    const box = panel.current;
    if (!rect || !box || box.matches(":popover-open")) return;
    box.style.left = `clamp(12px, ${rect.right}px - var(--width), 100vw - var(--width) - 12px)`;
    const above = rect.top > window.innerHeight / 2;
    box.style.top = above ? "auto" : `${rect.bottom}px`;
    box.style.bottom = above ? `${window.innerHeight - rect.top}px` : "auto";
    box.showPopover();
  }
  return (
    <span
      className="inline-flex align-middle"
      onMouseEnter={show}
      onMouseLeave={(event) => {
        if (!event.currentTarget.contains(document.activeElement))
          panel.current?.hidePopover();
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget))
          panel.current?.hidePopover();
      }}
    >
      <button
        ref={trigger}
        type="button"
        aria-label="Search interpretation"
        aria-controls={id}
        aria-describedby={id}
        onFocus={show}
        onClick={show}
        className="inline-grid size-6 place-items-center rounded-full text-subtle hover:text-accent focus-visible:outline-2 focus-visible:outline-accent"
      >
        <svg
          aria-hidden="true"
          width="16"
          height="16"
          viewBox="0 0 20 20"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
        >
          <circle cx="10" cy="10" r="8" />
          <path d="M10 9v5M10 6v.2" />
        </svg>
      </button>
      <span
        id={id}
        ref={panel}
        popover="auto"
        className="fixed inset-auto m-0 max-h-[45vh] w-(--width) overflow-auto rounded-xl border border-line bg-surface p-3 text-left text-sm leading-5 whitespace-normal text-ink shadow-lg [--width:min(20rem,calc(100vw-24px))]"
      >
        <span className="block text-xs font-medium text-subtle">
          Search interpretation
        </span>
        <span className="mt-1 block wrap-anywhere">{text}</span>
        <button
          type="button"
          className="mt-2 text-xs font-medium text-accent"
          onClick={() => {
            panel.current?.hidePopover();
            edit(text);
          }}
        >
          Edit question
        </button>
      </span>
    </span>
  );
}

export function ConversationTurns({
  turns,
  edit,
}: {
  turns: readonly Turn[];
  edit: (text: string) => void;
}) {
  return (
    <div className="space-y-9">
      {turns.map((turn) => {
        if (turn.outcome === "REMOVED")
          return (
            <p key={turn.id} className="text-sm text-subtle">
              {notices.REMOVED}
            </p>
          );
        const answer = turn.answer;
        const usage = turn.usage;
        return (
          <article className="space-y-5" key={turn.id}>
            {turn.question && (
              <div className="ml-auto w-fit max-w-[85%]">
                <p className="whitespace-pre-wrap rounded-2xl rounded-br-md bg-surface-raised px-4 py-3 leading-6">
                  {turn.question}
                  {turn.search_question &&
                    turn.search_question !== turn.question && (
                      <Interpretation text={turn.search_question} edit={edit} />
                    )}
                </p>
              </div>
            )}
            <div className="space-y-3">
              <p className="text-xs leading-5 text-subtle">
                {turn.outcome === "ANSWERED" && (
                  <span
                    className={
                      answer?.support_warnings?.length
                        ? "mr-3 font-semibold text-warning"
                        : "mr-3 font-semibold text-accent"
                    }
                  >
                    {answer?.support_warnings?.length
                      ? "Partially verified answer"
                      : "Validated answer"}{" "}
                    · {answer?.coverage}
                  </span>
                )}
                {usage?.summary ? (
                  <UsageDetails usage={usage.summary} />
                ) : usage?.status === "NONE_RECORDED" ? (
                  "No usage recorded"
                ) : (
                  "Usage unavailable"
                )}
              </p>
              {turn.outcome === "ANSWERED" &&
              answer?.validation === "VALIDATED" ? (
                <SavedStatements answer={answer} />
              ) : turn.outcome === "REJECTED" &&
                answer?.support_warnings?.length ? (
                <SavedStatements answer={answer} />
              ) : turn.outcome === "RUNNING" ? (
                <>
                  <ResearchProgress session={beginResearchSession(turn.mode)} />
                  <p className="text-xs text-subtle">
                    Refresh chat to check for results.
                  </p>
                </>
              ) : (
                turn.outcome !== "ANSWERED" && (
                  <p className="text-sm text-muted">
                    {turn.outcome === "INSUFFICIENT" &&
                    answer?.insufficient_message
                      ? answer.insufficient_message
                      : turn.outcome === "OUTPUT_NOT_RETAINED"
                        ? (turn.mode === "prompt_export"
                            ? "Prompt export · "
                            : "Sources only · ") + notices.OUTPUT_NOT_RETAINED
                        : notices[turn.outcome]}
                  </p>
                )
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}

function SavedStatements({ answer }: { answer: NonNullable<Turn["answer"]> }) {
  const rows = answer.statements.map((statement) => (
    <div key={statement.statement_id}>
      <p className="leading-7">{statement.text}</p>
      <details
        className="mt-1 text-xs text-muted"
        open={statement.citations.some((c) => c.relationship === "CONFLICTS")}
      >
        <summary className="w-fit cursor-pointer hover:text-accent">
          {statement.citations.length === 1
            ? "1 citation"
            : statement.citations.length + " citations"}
        </summary>
        <div className="mt-2 flex flex-wrap gap-3">
          {statement.citations.map((c, i) => (
            <a
              key={c.evidence_span_id}
              className={
                c.relationship === "SUPPORTS" ? "text-accent" : "text-warning"
              }
              href={"/sources/" + c.evidence_span_id}
              target="_blank"
              rel="noopener noreferrer"
            >
              {c.relationship === "SUPPORTS" ? "Source" : "Conflicting source"}{" "}
              {i + 1} ↗
            </a>
          ))}
        </div>
      </details>
    </div>
  ));
  for (const warning of answer.support_warnings ?? []) {
    rows.splice(
      warning.ordinal,
      0,
      <WarningCard
        key={"warning-" + warning.ordinal}
        text={warning.text}
        reason={warning.reason}
      >
        {warning.passages.map((passage, index) => (
          <WarningQuote
            key={index}
            index={index}
            title={passage.title}
            page={passage.page_number}
            text={passage.text}
          />
        ))}
      </WarningCard>,
    );
  }
  return rows;
}
