import { HistoryEvidence } from "./history-evidence";
import type { DocumentCatalogEntry } from "@/lib/api/client";
import { sessionUsage } from "./research-cost";
import { Interpretation } from "./conversation-turns";
import { UsageDetails } from "./usage-details";
import type { ResearchSession } from "./research-session";

export type IncognitoTurn = {
  question: string;
  interpretation?: string;
  session: ResearchSession;
};

export function IncognitoTurns({
  turns,
  documents,
  edit,
}: {
  turns: readonly IncognitoTurn[];
  documents: readonly DocumentCatalogEntry[];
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
          ? (session.rejectionDiagnostic
              ? "Partially verified answer · "
              : "Validated answer · ") + session.coverage
          : session.status === "PROMPT_EXPORTED"
            ? "Prompt exported"
            : session.status === "SOURCES_LISTED"
              ? "Sources listed"
              : session.message}
        {sessionUsage(session) && (
          <>
            {" "}
            · <UsageDetails usage={sessionUsage(session)} />
          </>
        )}
      </p>
      {session.status === "COMPLETED" && (
        <HistoryEvidence initial={session} documents={documents} />
      )}
    </article>
  ));
}
