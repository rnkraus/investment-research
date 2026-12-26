"use client";

import { useEffect, useRef, useState } from "react";
import { apiClient, type PdfLayoutPreview } from "@/lib/api/client";
import { formatCost } from "./research-request";

export function PdfCostPreview({
  version,
  run,
}: {
  readonly version: string;
  readonly run: string;
}) {
  const request = useRef<AbortController | null>(null);
  const [view, setView] = useState<PdfLayoutPreview | "pending" | "error">();
  useEffect(() => () => request.current?.abort(), []);

  async function preview() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setView("pending");
    try {
      const result = await apiClient.previewPdfLayout(
        version,
        run,
        controller.signal,
      );
      if (!controller.signal.aborted) setView(result);
    } catch {
      if (!controller.signal.aborted) setView("error");
    } finally {
      request.current = null;
    }
  }

  return (
    <section
      aria-label="PDF embedding cost"
      className="space-y-2 border-t border-line py-3 text-xs"
    >
      <button
        type="button"
        onClick={() => void preview()}
        disabled={view === "pending"}
        className="font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
      >
        {view === "pending"
          ? "Calculating…"
          : view
            ? "Refresh cost preview"
            : "Preview PDF embedding cost"}
      </button>
      {view === "error" && (
        <p role="status">
          Preview unavailable. Refresh documents and check the active version.
        </p>
      )}
      {typeof view === "object" && (
        <div
          role="status"
          className="space-y-2 rounded-lg bg-surface-raised p-3"
        >
          <h3 className="font-semibold text-ink">
            Shared chunking · Free preview
          </h3>
          <dl className="grid grid-cols-[1fr_auto] gap-2 tabular-nums">
            <dt>Chunks now → projected</dt>
            <dd>
              {view.current_chunks.toLocaleString("en-US")} →{" "}
              {view.projected_chunks.toLocaleString("en-US")}
            </dd>
            <dt>Embedding batches</dt>
            <dd>{view.batches.toLocaleString("en-US")}</dd>
            <dt>One pass, up to</dt>
            <dd>{formatCost(view.single_pass_micro_usd)}</dd>
            <dt>With retries, up to</dt>
            <dd>{formatCost(view.with_retries_micro_usd)}</dd>
            <dt>Monthly budget left</dt>
            <dd>{formatCost(view.remaining_micro_usd)}</dd>
          </dl>
          {view.with_retries_micro_usd > view.remaining_micro_usd && (
            <p className="text-ink">
              The estimate with retries exceeds the remaining budget.
            </p>
          )}
          <p>
            Based on saved PDF text and the current embedding rate. Excludes
            vector database charges. No funds reserved or index changes made.
          </p>
        </div>
      )}
    </section>
  );
}
