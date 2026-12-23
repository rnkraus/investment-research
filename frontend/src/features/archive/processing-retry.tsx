"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  apiClient,
  type ProcessingRecovery,
  type ProcessingRunResult,
} from "@/lib/api/client";
import { monitorStatus } from "./processing-state";

export function ProcessingRetry({
  versionId,
  runId,
  fallback,
  onChange,
}: {
  readonly versionId: string;
  readonly runId?: string;
  readonly fallback?: string | null;
  readonly onChange: (status: ProcessingRunResult) => void;
}) {
  const [view, setView] = useState<ProcessingRecovery>();
  const [busy, setBusy] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const action = useRef<AbortController | null>(null);
  const monitor = useRef<ReturnType<
    typeof monitorStatus<ProcessingRecovery>
  > | null>(null);
  const notify = useEffectEvent(onChange);

  useEffect(() => {
    const current = monitorStatus(
      (signal) => apiClient.processingRecovery(versionId, null, signal),
      () => null,
      (result) => {
        setInterrupted(false);
        setView(result);
        // The version-scoped read also recovers a new HTML run after a lost POST.
        if (
          result.state !== "FAILED" ||
          (runId && result.processing_run_id !== runId)
        )
          notify(result);
      },
      () => setInterrupted(true),
      setBusy,
    );
    monitor.current = current;
    return () => {
      current.stop();
      action.current?.abort();
      action.current = null;
    };
  }, [versionId, runId]);

  async function submit() {
    if (!view?.retry || busy || action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    try {
      const result = await apiClient.processingRecovery(
        versionId,
        view.retry,
        controller.signal,
      );
      if (!controller.signal.aborted) {
        setView(result);
        onChange(result);
      }
    } catch {
      // A lost response can mean a committed job. Only read until the outcome is known.
      if (!controller.signal.aborted) {
        setInterrupted(true);
        await monitor.current?.refresh();
      }
    } finally {
      if (action.current === controller) {
        action.current = null;
        setBusy(false);
      }
    }
  }

  return (
    <div className="mt-2 space-y-2 text-xs" aria-live="polite">
      <p className="wrap-anywhere text-danger">
        {view ? view.error_summary : fallback}
      </p>
      {interrupted ? (
        <div className="space-y-1">
          <p className="text-muted">
            Processing status could not be confirmed.
          </p>
          <button
            type="button"
            className="font-semibold text-accent hover:underline"
            disabled={busy}
            onClick={() => void monitor.current?.refresh()}
          >
            Check status
          </button>
        </div>
      ) : view?.retry ? (
        <>
          <p className="text-muted">
            {view.retry.action === "reparse_html"
              ? "An updated parser can read the saved HTML again without another SEC download."
              : "Reuses saved text."}{" "}
            Embedding charges may apply.
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() => void submit()}
            className="rounded-lg border border-line-strong px-3 py-1.5 font-semibold text-accent hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-wait disabled:opacity-50"
          >
            {busy ? "Checking…" : "Retry processing"}
          </button>
        </>
      ) : null}
    </div>
  );
}
