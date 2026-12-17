import type { Turn } from "@/lib/api/conversations";
import { formatResearchUsage } from "./research-request";

const notices: Record<Exclude<Turn["outcome"], "ANSWERED">, string> = {
  REMOVED: "This turn was removed because a source was deleted.",
  REJECTED: "Evidence validation rejected this answer.",
  FAILED: "Research failed. No validated answer was saved.",
  INTERRUPTED: "Research was interrupted.",
  RUNNING: "Research is still running. Refresh the chat to check again.",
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
  return (
    <details className="mt-1 text-right text-xs text-subtle">
      <summary className="cursor-pointer hover:text-accent">
        Search interpretation
      </summary>
      <p className="mt-2 text-sm text-muted">{text}</p>
      <button
        type="button"
        className="mt-1 text-accent"
        onClick={() => edit(text)}
      >
        Edit question
      </button>
    </details>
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
                </p>
                {turn.search_question &&
                  turn.search_question !== turn.question && (
                    <Interpretation text={turn.search_question} edit={edit} />
                  )}
              </div>
            )}
            <div className="space-y-3">
              <p className="text-xs leading-5 text-subtle">
                {turn.outcome === "ANSWERED" && (
                  <span className="mr-3 font-semibold text-accent">
                    Validated answer · {answer?.coverage}
                  </span>
                )}
                {usage?.summary
                  ? formatResearchUsage(usage.summary)
                  : usage?.status === "NONE_RECORDED"
                    ? "No usage recorded"
                    : "Usage unavailable"}
              </p>
              {turn.outcome === "ANSWERED" && answer?.validation === "VALIDATED"
                ? answer.statements.map((statement) => (
                    <div key={statement.statement_id}>
                      <p className="leading-7">{statement.text}</p>
                      <details
                        className="mt-1 text-xs text-muted"
                        open={statement.citations.some(
                          (c) => c.relationship === "CONFLICTS",
                        )}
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
                                c.relationship === "SUPPORTS"
                                  ? "text-accent"
                                  : "text-warning"
                              }
                              href={"/sources/" + c.evidence_span_id}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              {c.relationship === "SUPPORTS"
                                ? "Source"
                                : "Conflicting source"}{" "}
                              {i + 1} ↗
                            </a>
                          ))}
                        </div>
                      </details>
                    </div>
                  ))
                : turn.outcome !== "ANSWERED" && (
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
                  )}
            </div>
          </article>
        );
      })}
    </div>
  );
}
