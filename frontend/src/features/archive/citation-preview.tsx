"use client";

import { type RefObject, useId } from "react";

import type { EvidenceSpanResult } from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { SourceViewer } from "./source-viewer";

interface CitationPreviewProps {
  readonly source: EvidenceSpanResult;
  readonly secSource?: string;
  readonly headingRef: RefObject<HTMLHeadingElement | null>;
  readonly onClose: () => void;
}

/** Show the cited original in a large panel over the workspace; Escape and the close button return focus. */
export function CitationPreview({
  source,
  secSource,
  headingRef,
  onClose,
}: CitationPreviewProps) {
  const headingId = useId();
  return (
    <aside
      aria-labelledby={headingId}
      className="fixed inset-y-0 right-0 z-50 flex w-[min(66vw,76rem)] flex-col border-l border-line-strong bg-surface-raised shadow-2xl"
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          onClose();
        }
      }}
    >
      <header className="flex items-center gap-4 border-b border-line px-5 py-3">
        <div className="min-w-0 flex-1">
          <h3
            className="text-xs font-semibold text-subtle outline-none"
            id={headingId}
            ref={headingRef}
            tabIndex={-1}
          >
            {archiveCopy.source.preview}
          </h3>
          <p
            className="truncate text-base font-medium text-ink"
            title={source.document_title}
          >
            {source.document_title}
          </p>
        </div>
        <a
          className="shrink-0 text-sm font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
          href={source.viewer_url}
          rel="noopener noreferrer"
          target="_blank"
        >
          {archiveCopy.source.openFullView}
        </a>
        <button
          aria-label={archiveCopy.source.closePreview}
          className="grid size-9 shrink-0 place-items-center rounded-lg border border-line-strong text-lg text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
          onClick={onClose}
          type="button"
        >
          <span aria-hidden="true">×</span>
        </button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5">
        <SourceViewer
          evidenceSpanId={source.evidence_span_id}
          secSource={secSource}
          key={source.viewer_url}
          embedded
        />
      </div>
    </aside>
  );
}
