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

/** Show the cited original beside the answer; Escape and the close button return focus. */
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
      className="min-w-0 rounded-xl border border-line bg-surface-raised p-4"
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          onClose();
        }
      }}
    >
      <div className="flex items-start justify-between gap-3">
        <h3
          className="text-sm font-semibold text-ink"
          id={headingId}
          ref={headingRef}
          tabIndex={-1}
        >
          {archiveCopy.source.preview}
        </h3>
        <button
          aria-label={archiveCopy.source.closePreview}
          className="-mt-1 grid size-8 shrink-0 place-items-center rounded-lg border border-line-strong text-lg text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
          onClick={onClose}
          type="button"
        >
          <span aria-hidden="true">×</span>
        </button>
      </div>
      <p className="mt-2 text-sm font-medium wrap-anywhere text-ink">
        {source.document_title}
      </p>
      <a
        className="mt-2 inline-block text-xs font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
        href={source.viewer_url}
        rel="noopener noreferrer"
        target="_blank"
      >
        {archiveCopy.source.openFullView}
      </a>
      <SourceViewer
        evidenceSpanId={source.evidence_span_id}
        secSource={secSource}
        key={source.viewer_url}
        embedded
      />
    </aside>
  );
}
