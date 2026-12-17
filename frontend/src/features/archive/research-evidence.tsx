import type { DocumentCatalogEntry } from "@/lib/api/client";
import { StatementWarning } from "./rejection-diagnostic";
import { useRef, type ComponentProps } from "react";
import { groupAdjacentCitations } from "./citation-groups";
import { ResearchCitationItem } from "./research-citation";
import type { ResearchSession } from "./research-session";

/** Keep grouped quotes and inline numbers in the same statement order. */
export function ResearchEvidence({
  session,
  documents,
  isBusy,
  onOpen,
}: {
  session: ResearchSession;
  documents: readonly DocumentCatalogEntry[];
  isBusy: boolean;
  onOpen: ComponentProps<typeof ResearchCitationItem>["onOpen"];
}) {
  const sources = useRef<HTMLDetailsElement>(null);
  const statements = [];
  let count = 0;
  for (const statement of session.statements) {
    const groups = groupAdjacentCitations(statement.citations);
    statements.push({ statement, groups, first: count + 1 });
    count += groups.length;
  }
  const needsAttention = session.statements.some((statement) =>
    statement.citations.some(
      (citation) =>
        citation.relationship !== "SUPPORTS" || (!isBusy && !citation.source),
    ),
  );

  function showQuote(statementId: string, spanId: string) {
    const target = document.getElementById(
      "citation-" + statementId + "-" + spanId,
    );
    if (!sources.current || !(target instanceof HTMLDetailsElement)) return;
    sources.current.open = true;
    target.open = true;
    target.querySelector("summary")?.focus({ preventScroll: true });
    target.scrollIntoView({ block: "nearest" });
  }

  type Diagnostic = NonNullable<ResearchSession["rejectionDiagnostic"]>;
  type Row =
    | (typeof statements)[number]
    | { warning: Diagnostic; rejected: Diagnostic["statements"][number] };
  const rows: Row[] = [...statements];
  const warning = session.rejectionDiagnostic;
  if (warning) {
    // Restore proposal order without assigning a citation number to an unverified claim.
    for (const statement of [...warning.statements].sort(
      (a, b) => a.ordinal - b.ordinal,
    )) {
      rows.splice(statement.ordinal, 0, { warning, rejected: statement });
    }
  }

  return (
    <>
      <ol className="mt-3 space-y-3">
        {rows.map((row) => {
          if ("rejected" in row) {
            const { warning, rejected: statement } = row;
            return (
              <li key={"warning-" + statement.ordinal}>
                <StatementWarning
                  statement={statement}
                  diagnostic={warning}
                  documents={documents}
                  sources={session.retrievalContext ?? []}
                />
              </li>
            );
          }
          const { statement, groups, first } = row;
          return (
            <li key={statement.statementId}>
              <p className="text-base leading-7 text-ink">
                <span>{statement.text}</span>
                {groups.map(({ first: citation }, index) => (
                  <button
                    type="button"
                    disabled={!citation.source}
                    key={citation.evidenceSpanId}
                    title={citation.source?.document_title}
                    aria-label={"Show citation " + (first + index)}
                    onClick={() =>
                      showQuote(statement.statementId, citation.evidenceSpanId)
                    }
                    className={`ml-1 inline-flex min-w-5 justify-center rounded-full px-1 align-super text-[11px] leading-5 hover:underline disabled:opacity-50 ${citation.relationship === "SUPPORTS" ? "bg-accent-tint text-accent" : "bg-warning-tint text-warning"}`}
                  >
                    {first + index}
                  </button>
                ))}
              </p>
            </li>
          );
        })}
      </ol>
      {count > 0 && (
        <details
          ref={sources}
          open={needsAttention}
          className="group/sources mt-3"
          data-testid="answer-sources"
        >
          <summary className="inline-flex cursor-pointer list-none items-center gap-2 rounded-lg py-1 text-xs font-medium text-muted hover:text-accent">
            <span className="flex -space-x-1" aria-hidden="true">
              {Array.from({ length: Math.min(count, 3) }, (_, i) => (
                <span
                  key={i}
                  className="grid size-5 place-items-center rounded-full border border-canvas bg-accent-tint text-[11px] text-accent"
                >
                  {i + 1}
                </span>
              ))}
            </span>
            {count === 1 ? "1 source passage" : count + " source passages"}
            <svg
              className="group-open/sources:rotate-180"
              aria-hidden="true"
              width="14"
              height="14"
              viewBox="0 0 16 16"
            >
              <path
                d="m4 6 4 4 4-4"
                stroke="currentColor"
                fill="none"
                strokeWidth="1.5"
              />
            </svg>
          </summary>
          <ol className="mt-2 space-y-3">
            {statements.flatMap(({ statement, groups, first }) =>
              groups.map((group, index) => (
                <ResearchCitationItem
                  number={first + index}
                  group={group}
                  scope={
                    group.first.retrievalRank
                      ? session.retrievalContext?.[
                          group.first.retrievalRank - 1
                        ]?.scope
                      : undefined
                  }
                  isBusy={isBusy}
                  key={statement.statementId + "-" + group.first.evidenceSpanId}
                  onOpen={onOpen}
                  statementId={statement.statementId}
                />
              )),
            )}
          </ol>
        </details>
      )}
    </>
  );
}
