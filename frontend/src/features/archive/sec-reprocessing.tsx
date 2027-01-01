"use client";

import { useEffect, useEffectEvent, useRef, useState } from "react";
import {
  apiClient,
  ApiRequestError,
  type ProcessingRunResult,
  type SecSchema,
} from "@/lib/api/client";
import { DocumentIcon } from "./document-controls";
import { monitorStatus } from "./processing-state";
import { formatCost } from "./research-request";

type Preview = SecSchema["HtmlUpgradePreview"];
const button =
  "rounded-lg border border-line-strong px-3 py-1.5 font-semibold hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";

export function SecReprocessing({
  version,
  run,
  onChange,
}: {
  readonly version: string;
  readonly run: string;
  readonly onChange: (result: ProcessingRunResult) => void;
}) {
  const [view, setView] = useState<Preview>();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [watch, setWatch] = useState(false);
  const [error, setError] = useState(false);
  const action = useRef<AbortController | null>(null);
  const pending = useRef<string | null>(null);
  const notify = useEffectEvent(onChange);

  useEffect(
    () => () => {
      action.current?.abort();
    },
    [],
  );
  useEffect(() => {
    if (!watch) return;
    const monitor = monitorStatus(
      (signal) => apiClient.sec.previewUpgrade(version, signal),
      (result) => (result.pending_run_id ? 2000 : null),
      (result) => {
        setView(result);
        if (result.active_run_id !== run) {
          notify({
            document_version_id: version,
            processing_run_id: result.active_run_id,
            state: "SEARCHABLE",
            error_summary: null,
          });
        }
        if (result.pending_run_id) {
          pending.current = result.pending_run_id;
          setMessage(
            "Reprocessing in progress. The current text remains searchable.",
          );
          return;
        }
        if (pending.current) {
          setMessage(
            result.active_run_id === pending.current
              ? "Reprocessing complete. The updated text is searchable."
              : "Reprocessing did not replace the current text. It remains searchable.",
          );
          pending.current = null;
        }
        setWatch(false);
      },
      () => {
        setError(true);
        setWatch(false);
        setMessage(
          "Status unavailable. Check again before starting a new request.",
        );
      },
      () => {},
    );
    return monitor.stop;
  }, [watch, version, run]);

  function preview() {
    setView(undefined);
    setError(false);
    setMessage("");
    setWatch(true);
  }

  async function confirm() {
    if (
      action.current ||
      busy ||
      watch ||
      !view?.can_submit ||
      view.active_run_id !== run
    )
      return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    try {
      const accepted = await apiClient.sec.confirmUpgrade(
        view,
        crypto.randomUUID(),
        controller.signal,
      );
      if (controller.signal.aborted) return;
      pending.current = accepted.processing_run_id;
      setMessage("Checking reprocessing status…");
    } catch (e) {
      if (controller.signal.aborted) return;
      setMessage(
        e instanceof ApiRequestError && e.status === 409
          ? "The preview changed. Review the latest details."
          : "Submission could not be confirmed. Check the latest details before trying again.",
      );
    } finally {
      if (!controller.signal.aborted) {
        action.current = null;
        setBusy(false);
        setView(undefined);
        setWatch(true);
      }
    }
  }

  return (
    <section
      aria-label="SEC reprocessing"
      className={view || message ? "w-full space-y-2 text-xs" : "text-xs"}
    >
      {message && (
        <p role="status" className="text-muted">
          {message}
        </p>
      )}
      {error || !view ? (
        <button
          type="button"
          className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg border border-line-strong px-4 text-sm font-semibold text-muted hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50 @md:w-auto"
          disabled={watch}
          onClick={preview}
        >
          <DocumentIcon name="refresh" />
          {error
            ? "Check status"
            : watch
              ? "Checking…"
              : "Preview reprocessing"}
        </button>
      ) : (
        !view.pending_run_id && (
          <div className="space-y-3 rounded-xl border border-line bg-surface-raised p-4">
            <div className="flex items-center justify-between gap-2">
              <h3 className="font-semibold">Reprocessing preview</h3>
              <span className="text-muted">Free preview</span>
            </div>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt>Saved parser</dt>
              <dd className="text-right wrap-anywhere">
                {view.current_parser}
              </dd>
              {view.layout_change && (
                <>
                  <dt>Search update</dt>
                  <dd className="text-right">Exclude standard sections</dd>
                </>
              )}
              {view.current_parser !== view.target_parser && (
                <>
                  <dt>New parser</dt>
                  <dd className="text-right wrap-anywhere">
                    {view.target_parser}
                  </dd>
                </>
              )}
              <dt>Current blocks</dt>
              <dd className="text-right">
                {view.published_blocks.toLocaleString("en-US")} published ·{" "}
                {view.withheld_blocks.toLocaleString("en-US")} withheld
              </dd>
              <dt>Monthly budget left</dt>
              <dd className="text-right tabular-nums">
                {formatCost(view.remaining_micro_usd)} of{" "}
                {formatCost(view.monthly_limit_micro_usd)}
              </dd>
            </dl>
            <p className="text-muted">
              {!view.upgrade_available
                ? "This document already uses the latest parser."
                : !view.can_submit
                  ? "No monthly budget remaining."
                  : "Uses the saved HTML. Your current text stays searchable until the update succeeds. Embedding charges may apply."}
            </p>
            <div className="flex flex-wrap gap-2">
              {view.can_submit && (
                <button
                  type="button"
                  className={button + " text-accent"}
                  disabled={busy || watch || run !== view.active_run_id}
                  onClick={() => void confirm()}
                >
                  {busy ? "Submitting…" : "Confirm reprocessing"}
                </button>
              )}
              <button
                type="button"
                className={button}
                disabled={busy}
                onClick={() => {
                  setView(undefined);
                  setMessage("");
                }}
              >
                {view.can_submit ? "Cancel" : "Close"}
              </button>
            </div>
          </div>
        )
      )}
    </section>
  );
}
