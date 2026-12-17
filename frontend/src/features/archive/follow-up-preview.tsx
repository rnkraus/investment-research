import type { Preview } from "@/lib/api/conversations";

const reasons: Record<
  NonNullable<Preview["resolution"]["clarification"]>,
  string
> = {
  NO_REFERENT: "Include the company and topic in the question.",
  REFERENT_UNAVAILABLE:
    "The previous turn cannot be used. Ask a complete question.",
  AMBIGUOUS_PERIOD: "Specify the period and what you want to compare.",
  AMBIGUOUS_REFERENCE: "Name the company or metric you mean.",
  SCOPE_UNAVAILABLE:
    "A previous source is no longer available. Review or reset your filters.",
  SCOPE_CONFLICT:
    "The question conflicts with the selected sources. Review the filters.",
  COMPANY_CONFLICT:
    "The company changed. Name the new company and the topic explicitly.",
  QUESTION_TOO_LONG: "Shorten your question and specify the topic.",
};
export function FollowUpPreview({
  resolution,
  clarificationMessage,
  confirm,
  edit,
  reset,
}: {
  resolution: Preview["resolution"];
  clarificationMessage?: string;
  confirm: () => void;
  edit: () => void;
  reset: () => void;
}) {
  const reason = resolution.clarification;
  return (
    <aside
      className="mb-2 rounded-xl border border-line bg-surface px-4 py-3 text-sm"
      role="status"
    >
      <h3 className="font-semibold">
        {reason ? "Clarification needed" : "Search interpretation"}
      </h3>
      <p className="mt-1 wrap-anywhere text-muted">
        {reason
          ? (clarificationMessage ??
            reasons[reason] ??
            "Please clarify your question.")
          : resolution.search_question}
      </p>
      <div className="mt-2 flex gap-4 text-xs font-medium">
        {!reason && (
          <button type="button" className="text-accent" onClick={confirm}>
            Use interpretation
          </button>
        )}
        <button type="button" onClick={edit}>
          Edit question
        </button>
        <button type="button" onClick={reset}>
          Reset context
        </button>
      </div>
    </aside>
  );
}
