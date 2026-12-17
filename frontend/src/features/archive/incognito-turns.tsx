import { Interpretation } from "./conversation-turns";
import { formatResearchUsage } from "./research-request";
import type { ResearchSession } from "./research-session";

export type IncognitoTurn = {
  question: string;
  interpretation?: string;
  session: ResearchSession;
};

export function IncognitoTurns({
  turns,
  edit,
}: {
  turns: readonly IncognitoTurn[];
  edit: (text: string) => void;
}) {
  return turns.map(({ question, interpretation, session }) => (
    <article key={session.researchRequestId} className="mb-8 space-y-4">
      <p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-surface-raised px-4 py-3">
        {question}
        {interpretation && <Interpretation text={interpretation} edit={edit} />}
      </p>
      <p className="text-xs text-subtle">
        {session.status === "COMPLETED"
          ? "Validated answer · " + session.coverage
          : session.status === "PROMPT_EXPORTED"
            ? "Prompt exported"
            : session.status === "SOURCES_LISTED"
              ? "Sources listed"
              : session.message}
        {session.providerUsage &&
          " · " + formatResearchUsage(session.providerUsage)}
      </p>
      {session.statements.map((statement) => (
        <p key={statement.statementId} className="leading-7">
          {statement.text}
          {statement.citations.map((c) => (
            <a
              key={c.evidenceSpanId}
              href={"/sources/" + c.evidenceSpanId}
              target="_blank"
              rel="noopener noreferrer"
              className="ml-1 text-xs text-accent"
            >
              {c.relationship === "CONFLICTS" ? "Conflicting source" : "Source"}{" "}
              {c.displayOrder} ↗
            </a>
          ))}
        </p>
      ))}
    </article>
  ));
}
