"use client";

import { useEffect, useRef, useState } from "react";
import {
  apiClient,
  ApiRequestError,
  type DocumentCatalogEntry,
} from "@/lib/api/client";
import {
  PDF_BATCH_LIMIT,
  type PdfTarget,
  type BatchPreview,
  type BatchResult,
} from "@/lib/api/pdf-batches";
import { documentToolbarButton, inactiveSelection } from "./document-toolbar";
import { formatCost } from "./research-request";

type Entry = { title: string; target: PdfTarget };
type Props = {
  documents: readonly DocumentCatalogEntry[];
  disabled: boolean;
  refresh: () => void;
};

const action =
  "rounded-lg border border-line px-3 py-2 font-semibold text-ink hover:bg-surface-raised disabled:cursor-not-allowed disabled:opacity-50";
const labels = {
  CAPTURED: "Queued",
  PARSING: "Preparing",
  LEXICAL_READY: "Prepared",
  INDEXING: "Indexing",
  SEARCHABLE: "Updated",
  FAILED: "Failed · previous version retained",
};

export function PdfBatchUpdates({ documents, disabled, refresh }: Props) {
  const [snapshot, setSnapshot] = useState<readonly Entry[]>();
  const [open, setOpen] = useState(false);
  const candidates = documents.flatMap((d) => {
    const current = d.processing_versions;
    return d.media_type === "application/pdf" &&
      current?.status === "OUTDATED" &&
      current.active_run_id &&
      current.active_state === "SEARCHABLE"
      ? [
          {
            title: d.title,
            target: {
              document_version_id: d.document_version_id,
              expected_run: current.active_run_id,
            },
          },
        ]
      : [];
  });
  const label = snapshot ? "Resume PDF updates" : "Update selected PDFs";
  return (
    <>
      <button
        type="button"
        className={documentToolbarButton + " " + inactiveSelection}
        disabled={disabled || (!snapshot && !candidates.length)}
        aria-label={label}
        title={
          !snapshot && documents.length && !candidates.length
            ? "No selected PDF needs an update"
            : label
        }
        onClick={() => {
          if (!snapshot) setSnapshot(candidates);
          setOpen(true);
        }}
      >
        <svg
          width="17"
          height="17"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M5 3h10l4 4v5M5 3v18h6M14 3v5h5M9 12h4M9 16h2M18 22v-8m-3 3 3-3 3 3" />
        </svg>
      </button>
      {snapshot && (
        <BatchDialog
          entries={snapshot}
          open={open}
          close={(retain, changed) => {
            setOpen(false);
            if (!retain) setSnapshot(undefined);
            if (changed) refresh();
          }}
        />
      )}
    </>
  );
}

function BatchDialog({
  entries,
  open,
  close,
}: {
  entries: readonly Entry[];
  open: boolean;
  close: (retain: boolean, changed: boolean) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [chosen, setChosen] = useState(
    () =>
      new Set(
        entries.length <= PDF_BATCH_LIMIT
          ? entries.map((e) => e.target.document_version_id)
          : [],
      ),
  );
  const [quote, setQuote] = useState<BatchPreview>();
  const [result, setResult] = useState<BatchResult>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [consent, setConsent] = useState(false);
  const [requestId, setRequestId] = useState<string>();
  const selected = entries.filter((e) =>
    chosen.has(e.target.document_version_id),
  );
  const targets = selected.map((e) => e.target);
  const updated =
    result?.items.filter((i) => i.state === "SEARCHABLE").length ?? 0;
  const failed = result?.items.filter((i) => i.state === "FAILED").length ?? 0;
  const done = !!result && updated + failed === targets.length;
  useEffect(() => {
    const dialog = ref.current!;
    if (open) dialog.showModal();
    return () => dialog.close();
  }, [open]);
  useEffect(() => () => request.current?.abort(), []);

  function reset() {
    setQuote(undefined);
    setConsent(false);
    setError("");
  }
  async function run(task: "preview" | "submit" | "status") {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError("");
    try {
      const api = apiClient.pdfBatches;
      if (task === "preview") {
        reset();
        setQuote(await api.preview(targets, controller.signal));
      } else if (task === "submit" && quote && consent) {
        const id = requestId ?? crypto.randomUUID();
        setRequestId(id);
        setResult(await api.confirm(targets, quote, id, controller.signal));
      } else if (task === "status" && requestId) {
        setResult(
          await api.status(targets, requestId, result, controller.signal),
        );
      }
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (
        task === "preview" ||
        (task === "submit" &&
          reason instanceof ApiRequestError &&
          [404, 409, 422].includes(reason.status))
      ) {
        setRequestId(undefined);
        reset();
        setError(
          "Selection unavailable or changed. Review the PDFs and preview again.",
        );
      } else {
        setError(
          "Status unknown. Check progress again before starting another update.",
        );
      }
    } finally {
      request.current = null;
      setBusy(false);
    }
  }

  function dismiss() {
    if (!busy) close(!!requestId && !done, updated > 0);
  }
  return (
    <dialog
      ref={ref}
      aria-label="PDF updates"
      onCancel={(event) => {
        event.preventDefault();
        dismiss();
      }}
      className="m-auto max-h-[85dvh] w-[min(34rem,94vw)] overflow-y-auto rounded-2xl border border-line bg-surface p-5 text-sm text-ink shadow-xl backdrop:bg-black/50"
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">PDF updates</h2>
        <span className="text-xs text-muted">{selected.length} selected</span>
      </div>
      {!requestId && (
        <p className="mt-2 text-muted">
          Choose up to {PDF_BATCH_LIMIT} PDFs with an available update. Other
          documents are excluded. Your archive selection stays unchanged.
        </p>
      )}
      {result && (
        <div role="status" className="mt-3">
          <progress
            className="w-full accent-accent"
            value={updated + failed}
            max={targets.length}
          />
          {updated + failed} / {targets.length} finished · {updated} updated ·{" "}
          {failed} failed
        </div>
      )}
      <ul className="my-4 max-h-[35dvh] divide-y divide-line overflow-y-auto rounded-xl border border-line">
        {(requestId ? selected : entries).map(({ title, target }, index) => {
          const id = target.document_version_id;
          const checked = chosen.has(id);
          const item = quote?.items.find((i) => i.document_version_id === id);
          return (
            <li key={id} className="p-3">
              <label className="flex items-start gap-2 font-medium">
                {!requestId && (
                  <input
                    type="checkbox"
                    className="mt-1 accent-accent"
                    checked={checked}
                    disabled={
                      busy || (!checked && chosen.size >= PDF_BATCH_LIMIT)
                    }
                    onChange={() => {
                      reset();
                      const next = new Set(chosen);
                      if (checked) next.delete(id);
                      else next.add(id);
                      setChosen(next);
                    }}
                  />
                )}
                <span className="min-w-0 wrap-anywhere">{title}</span>
              </label>
              {result ? (
                <p className="mt-1 text-xs text-muted">
                  {labels[result.items[index].state]}
                </p>
              ) : (
                item && (
                  <div className="mt-1 pl-5 text-xs text-muted">
                    <p>
                      {item.projected_chunks === null
                        ? "Read the original PDF again"
                        : `${item.action === "embedding" ? "Reuse chunks" : "Shared chunking"} · ${item.current_chunks} → ${item.projected_chunks} chunks`}{" "}
                      · up to {formatCost(item.with_retries_micro_usd)}
                    </p>
                    <p className="wrap-anywhere">
                      Embedding · {item.embedding_config_version}
                    </p>
                    {item.pending_run_id && <p>Update already in progress</p>}
                  </div>
                )
              )}
            </li>
          );
        })}
      </ul>
      {quote && !result && (
        <div className="mb-4 space-y-2">
          <dl className="grid grid-cols-[1fr_auto] gap-1 tabular-nums">
            <dt>One pass, up to</dt>
            <dd>{formatCost(quote.single_pass_micro_usd)}</dd>
            <dt className="font-semibold">Total with retries, up to</dt>
            <dd>{formatCost(quote.with_retries_micro_usd)}</dd>
            <dt>Monthly budget left</dt>
            <dd>{formatCost(quote.remaining_micro_usd)}</dd>
          </dl>
          <p className="text-xs text-muted">
            Preview is free. No funds reserved. Vector database charges are
            excluded.
          </p>
          {quote.can_submit ? (
            <label className="flex items-start gap-2">
              <input
                type="checkbox"
                className="mt-1 accent-accent"
                checked={consent}
                disabled={busy || !!requestId}
                onChange={(e) => setConsent(e.currentTarget.checked)}
              />
              Update {selected.length} selected{" "}
              {selected.length === 1 ? "PDF" : "PDFs"} for up to{" "}
              {formatCost(quote.with_retries_micro_usd)} in embedding charges.
            </label>
          ) : (
            <p role="status">
              {quote.remaining_micro_usd < quote.with_retries_micro_usd
                ? "Total exceeds the remaining budget."
                : quote.items.some((i) => i.pending_run_id)
                  ? "Exclude pending updates to continue."
                  : "PDF updates are not enabled. The current versions stay searchable."}
            </p>
          )}
        </div>
      )}
      {error && (
        <p role="alert" className="mb-3">
          {error}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <button
          type="button"
          className={action}
          disabled={busy}
          onClick={dismiss}
        >
          Close
        </button>
        {requestId && error && (
          <button
            type="button"
            className={action}
            disabled={busy}
            onClick={() => close(false, true)}
          >
            Stop tracking without cancelling
          </button>
        )}
        {!requestId && (
          <button
            type="button"
            className={action}
            disabled={busy || !chosen.size}
            onClick={() => void run("preview")}
          >
            {quote ? "Refresh preview" : "Preview costs"}
          </button>
        )}
        {quote?.can_submit && !result && (
          <button
            type="button"
            className={action}
            disabled={busy || !consent}
            onClick={() => void run("submit")}
          >
            {requestId ? "Retry confirmation" : "Confirm updates"}
          </button>
        )}
        {requestId && !done && (
          <button
            type="button"
            className={action}
            disabled={busy}
            onClick={() => void run("status")}
          >
            Check progress
          </button>
        )}
      </div>
    </dialog>
  );
}
