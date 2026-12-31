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
            {view.action === "reread"
              ? "Read the original PDF again"
              : "Shared chunking"}{" "}
            · Free preview
          </h3>
          <p className="break-all">
            Embedding version · {view.embedding_config_version}
          </p>
          <dl className="grid grid-cols-[1fr_auto] gap-2 tabular-nums">
            <dt>Chunks now → projected</dt>
            <dd>
              {view.current_chunks.toLocaleString("en-US")} →{" "}
              {view.projected_chunks?.toLocaleString("en-US") ??
                "known after reading"}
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
            Based on saved PDF text and the current embedding rate. The preview
            reserves no funds and excludes vector database charges.
            {view.action === "reread" &&
              " The update stops before any charge if the PDF has more text than this estimate allows."}
          </p>
          <PdfUpgrade quote={view} />
        </div>
      )}
    </section>
  );
}

function PdfUpgrade({ quote }: { readonly quote: PdfLayoutPreview }) {
  const [confirmed, setConfirmed] = useState(false);
  const [candidate, setCandidate] = useState(quote.pending_run_id);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<
    "SEARCHABLE" | "FAILED" | "error" | "working"
  >();
  const controller = useRef<AbortController | null>(null);
  const requestId = useRef<string | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  async function submitOrCheck() {
    if (controller.current || (!candidate && !confirmed)) return;
    const pending = new AbortController();
    controller.current = pending;
    setBusy(true);
    try {
      if (candidate) {
        const result = await apiClient.getProcessingRun(
          `/api/v1/processing-runs/${candidate}`,
          pending.signal,
        );
        if (
          result.processing_run_id !== candidate ||
          result.document_version_id !== quote.document_version_id
        )
          throw new Error("Unrelated processing status");
        if (!pending.signal.aborted)
          setStatus(
            result.state === "SEARCHABLE" || result.state === "FAILED"
              ? result.state
              : "working",
          );
      } else {
        requestId.current ??= crypto.randomUUID();
        const result = await apiClient.confirmPdfLayout(
          quote,
          requestId.current,
          pending.signal,
        );
        if (!pending.signal.aborted) {
          setCandidate(result.processing_run_id);
          setStatus("working");
        }
      }
    } catch {
      if (!pending.signal.aborted) setStatus("error");
    } finally {
      controller.current = null;
      if (!pending.signal.aborted) setBusy(false);
    }
  }

  if (status === "SEARCHABLE")
    return <p>Update complete. Refresh documents to see the active version.</p>;
  if (status === "FAILED")
    return (
      <p>
        Update failed. The previous version is still searchable. Refresh the
        preview before trying again.
      </p>
    );
  if (!candidate && !quote.can_submit)
    return quote.remaining_micro_usd >= quote.with_retries_micro_usd ? (
      <p>PDF updates are not enabled. The current version stays searchable.</p>
    ) : null;
  return (
    <div className="space-y-2 border-t border-line pt-2">
      {candidate ? (
        <p>Update in progress. The current version stays searchable.</p>
      ) : (
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            checked={confirmed}
            disabled={busy}
            onChange={(event) => setConfirmed(event.target.checked)}
          />
          <span>
            Update only this PDF. Embeddings may cost up to{" "}
            {formatCost(quote.with_retries_micro_usd)} including retries.
          </span>
        </label>
      )}
      {status === "error" && (
        <p role="alert">
          Status unknown. Check again or refresh the preview before starting
          another update.
        </p>
      )}
      <button
        className="font-semibold text-accent underline underline-offset-4 disabled:opacity-50"
        type="button"
        disabled={busy || (!candidate && !confirmed)}
        onClick={() => void submitOrCheck()}
      >
        {busy
          ? "Please wait…"
          : candidate
            ? "Check update status"
            : "Confirm PDF update"}
      </button>
    </div>
  );
}
