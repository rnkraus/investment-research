import {
  apiClient,
  requireLocalSourcePath,
  type EvidenceSpanResult,
  type DocumentCatalogEntry,
} from "@/lib/api/client";
import {
  StatementWarning,
  WarningCard,
  WarningQuote,
} from "./rejection-diagnostic";
import {
  useRef,
  useState,
  useEffect,
  type ReactNode,
  type MouseEvent,
} from "react";
import { groupAdjacentCitations } from "./citation-groups";
import { ResearchCitationItem } from "./research-citation";
import type { ResearchSession } from "./research-session";
import type { Turn } from "@/lib/api/conversations";
import { readSecSource } from "./sec-source";
import { CitationPreview } from "./citation-preview";

export async function readCitationSource(
  id: string,
  signal: AbortSignal,
  secSource?: string,
) {
  const timeout = AbortSignal.any([signal, AbortSignal.timeout(15_000)]);
  if (secSource) return (await readSecSource(secSource, id, timeout)).citation;
  const source = await apiClient.resolveEvidenceSpan(id, timeout);
  return { ...source, viewer_url: requireLocalSourcePath(source.viewer_url) };
}

type SavedWarning = NonNullable<
  NonNullable<Turn["answer"]>["support_warnings"]
>[number];

/** Keep grouped quotes and inline numbers in the same statement order. */
export function ResearchEvidence({
  session,
  documents,
  isBusy,
  children,
  savedWarnings,
}: {
  session: ResearchSession;
  documents: readonly DocumentCatalogEntry[];
  isBusy: boolean;
  children?: ReactNode;
  savedWarnings?: readonly SavedWarning[];
}) {
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const previewTrigger = useRef<HTMLAnchorElement>(null);
  const [previewSource, setPreviewSource] = useState<EvidenceSpanResult>();
  const previewCitation =
    previewSource &&
    session.statements
      .flatMap((statement) => statement.citations)
      .find((citation) => citation.source === previewSource);
  useEffect(() => {
    if (previewSource !== undefined) {
      previewHeading.current?.focus();
    }
  }, [previewSource]);

  function openCitation(
    event: MouseEvent<HTMLAnchorElement>,
    source: EvidenceSpanResult,
  ) {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      !window.matchMedia("(min-width: 80rem)").matches
    ) {
      return;
    }
    event.preventDefault();
    previewTrigger.current = event.currentTarget;
    setPreviewSource(source);
    if (previewSource === source) {
      previewHeading.current?.focus();
    }
  }

  function closeCitation() {
    setPreviewSource(undefined);
    previewTrigger.current?.focus();
  }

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
    | { saved: SavedWarning }
    | { warning: Diagnostic; rejected: Diagnostic["statements"][number] };
  const rows: Row[] = [...statements];
  for (const saved of savedWarnings ?? [])
    rows.splice(saved.ordinal, 0, { saved });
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
    <div
      className={
        previewSource
          ? "grid items-start gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]"
          : undefined
      }
    >
      <div className="min-w-0">
        {children}
        <ol className="mt-3 space-y-3">
          {rows.map((row) => {
            if ("saved" in row) {
              const { saved } = row;
              return (
                <li key={"warning-" + saved.ordinal}>
                  <WarningCard text={saved.text} reason={saved.reason}>
                    {saved.passages.map((passage, index) => (
                      <WarningQuote
                        key={index}
                        index={index}
                        title={passage.title}
                        page={passage.page_number}
                        text={passage.text}
                      />
                    ))}
                  </WarningCard>
                </li>
              );
            }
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
                        showQuote(
                          statement.statementId,
                          citation.evidenceSpanId,
                        )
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
                    key={
                      statement.statementId + "-" + group.first.evidenceSpanId
                    }
                    onOpen={openCitation}
                    statementId={statement.statementId}
                  />
                )),
              )}
            </ol>
          </details>
        )}
      </div>
      {previewCitation?.source && (
        <CitationPreview
          headingRef={previewHeading}
          onClose={closeCitation}
          source={previewCitation.source}
          secSource={previewCitation.secSource}
        />
      )}
    </div>
  );
}
