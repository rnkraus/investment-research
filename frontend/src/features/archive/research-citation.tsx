import type { MouseEvent } from "react";

import type { EvidenceSpanResult } from "@/lib/api/client";

import type { CitationGroup } from "./citation-groups";
import { archiveCopy } from "./copy";
import { formatPublicationDate } from "./publication-date";
import { citationLocation, citationRankLabel } from "./research-request";
import { formatSourceAttribution } from "./source-attribution";

interface ResearchCitationItemProps {
  readonly scope?: "focus" | "supplementary" | null;
  readonly number: number;
  readonly statementId: string;
  readonly group: CitationGroup;
  readonly isBusy: boolean;
  readonly onOpen: (
    event: MouseEvent<HTMLAnchorElement>,
    source: EvidenceSpanResult,
  ) => void;
}

/** Render one grouped citation with its original link, cited text, and individual excerpts. */
export function ResearchCitationItem({
  number,
  statementId,
  scope,
  group: { first: citation, following, text },
  isBusy,
  onOpen,
}: ResearchCitationItemProps) {
  const source = citation.source;
  const sec = source?.locator.kind === "HTML_BLOCK";
  const location = sec
    ? "SEC filing"
    : citationLocation(source?.locator, following.at(-1)?.source?.locator);
  const isSupporting = citation.relationship === "SUPPORTS";
  const rankLabel = citationRankLabel([citation, ...following]);
  const rankId = rankLabel
    ? `citation-rank-${statementId}-${citation.evidenceSpanId}`
    : undefined;
  return (
    <li className="border-l-2 border-line py-1 pl-3">
      {scope && (
        <strong className="text-xs text-accent">
          {archiveCopy.focus[scope]}
        </strong>
      )}
      {source === undefined ? (
        <p className="text-sm text-muted">
          {isBusy
            ? archiveCopy.citation.resolving
            : archiveCopy.citation.resolutionFailed}
        </p>
      ) : (
        <>
          <a
            aria-describedby={rankId}
            aria-label={`${sec ? "Open SEC source" : archiveCopy.citation.openOriginal}: ${source.document_title} · ${location}`}
            className="flex items-start justify-between gap-2 rounded-sm text-xs font-medium text-accent hover:text-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            href={source.viewer_url}
            onClick={(event) => onOpen(event, source)}
            rel="noopener noreferrer"
            target="_blank"
          >
            <span className="wrap-anywhere">
              <span aria-hidden="true" className="mr-2 text-subtle">
                {number}
              </span>
              {source.document_title}
            </span>
            <span className="flex max-w-[50%] shrink-0 flex-col items-end gap-1 text-right">
              <span className="rounded bg-accent-tint px-2 py-0.5 text-xs">
                {location}
              </span>
              {rankLabel && (
                <span className="text-xs font-medium text-subtle" id={rankId}>
                  {rankLabel}
                </span>
              )}
            </span>
          </a>
          <details
            id={"citation-" + statementId + "-" + citation.evidenceSpanId}
            className="mt-1 text-xs text-subtle"
          >
            <summary
              className={`cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-accent ${isSupporting ? "" : "text-warning"}`}
            >
              {isSupporting
                ? archiveCopy.citation.showCitedText
                : archiveCopy.citation.conflicts}
            </summary>
            <blockquote className="mt-3 border-l-2 border-accent-deep pl-3 text-sm leading-6 wrap-anywhere text-muted">
              {text}
            </blockquote>
            {source.locator.kind === "PDF_IMAGE_REGION" && (
              <p className="mt-2 text-xs leading-5 text-warning">
                {archiveCopy.imageEvidence.note}
              </p>
            )}
            <p className="mt-2 text-xs leading-5 text-subtle">
              {[
                formatSourceAttribution(source),
                source.published_at == null
                  ? archiveCopy.citation.unknownDate
                  : `${archiveCopy.citation.publishedLabel} ${formatPublicationDate(source.published_at)}`,
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
            {following.length > 0 && (
              <details className="mt-2">
                <summary className="cursor-pointer">
                  {archiveCopy.citation.individualCitations} (
                  {following.length + 1})
                </summary>
                <ol className="mt-1 space-y-1">
                  {[citation, ...following].map(
                    (excerpt, index) =>
                      excerpt.source && (
                        <li key={excerpt.evidenceSpanId}>
                          <a
                            className="font-semibold text-accent underline"
                            href={excerpt.source.viewer_url}
                            rel="noopener noreferrer"
                            target="_blank"
                          >
                            {archiveCopy.citation.openExcerpt} {index + 1}
                          </a>
                        </li>
                      ),
                  )}
                </ol>
              </details>
            )}
          </details>
        </>
      )}
    </li>
  );
}
