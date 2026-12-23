"use client";

import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { apiClient, type DocumentCatalogEntry } from "@/lib/api/client";

import { documentToolbarButton, inactiveSelection } from "./document-toolbar";
import { archiveCopy } from "./copy";
import {
  submitDeletionBatch,
  beginDeletionBatch,
  isDeletionComplete,
  monitorDeletionBatch,
  refreshDeletionBatch,
  type DeletionBatch,
} from "./document-deletion";

const buttonClass =
  "rounded-xl border px-4 py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";

export function DocumentDeletionPanel({
  toolbar,
  documents,
  disabled,
  onBusyChange,
  onArchiveChanged,
}: {
  readonly toolbar: (button: ReactNode) => ReactNode;
  readonly documents: readonly DocumentCatalogEntry[];
  readonly disabled: boolean;
  readonly onBusyChange: (busy: boolean) => void;
  readonly onArchiveChanged: () => void;
}) {
  const headingId = useId();
  const confirmationRef = useRef<HTMLElement>(null);
  const hintId = useId();
  const [hintDismissed, setHintDismissed] = useState(false);
  const [confirmation, setConfirmation] = useState<
    readonly DocumentCatalogEntry[] | null
  >(null);
  useEffect(() => {
    if (confirmation)
      confirmationRef.current?.scrollIntoView({ block: "start" });
  }, [confirmation]);
  const [batch, setBatch] = useState<DeletionBatch | null>(null);
  const [busy, setBusy] = useState(false);
  const [automaticallyUpdating, setAutomaticallyUpdating] = useState(false);
  const [rejected, setRejected] = useState(false);
  const operation = useRef<AbortController | null>(null);
  const tracking = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      operation.current?.abort();
      tracking.current?.abort();
    },
    [],
  );

  async function track(current: DeletionBatch) {
    if (isDeletionComplete(current)) return;
    const controller = new AbortController();
    tracking.current = controller;
    setAutomaticallyUpdating(true);
    try {
      await monitorDeletionBatch(
        current,
        apiClient,
        controller.signal,
        setBatch,
      );
    } catch {
      // Preserve the last confirmed count and expose stopped automatic tracking.
    } finally {
      if (tracking.current === controller) {
        tracking.current = null;
        if (!controller.signal.aborted) setAutomaticallyUpdating(false);
      }
    }
  }

  async function run(current: DeletionBatch, submit: boolean) {
    if (operation.current !== null) return;
    // A manual check or explicit retry replaces tracking instead of overlapping its reads.
    tracking.current?.abort();
    tracking.current = null;
    setAutomaticallyUpdating(false);
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true);
    if (submit) onBusyChange(true);
    setRejected(false);
    setConfirmation(null);
    setBatch(current);
    let archiveMayHaveChanged = false;
    let nextTrackingBatch: DeletionBatch | null = null;
    try {
      let updated = current;
      if (submit) {
        // Recheck an uncertain previous attempt before publishing another confirmed batch.
        if (current.receipts.length > 0 || batch !== null) {
          updated = await refreshDeletionBatch(
            current,
            apiClient,
            controller.signal,
          );
          setBatch(updated);
          // A retry can uncover a previously unconfirmed deletion.
          archiveMayHaveChanged =
            updated.receipts.length > current.receipts.length;
        }
        if (!isDeletionComplete(updated)) {
          const submission = await submitDeletionBatch(
            updated,
            apiClient,
            controller.signal,
          );
          if (submission.outcome === "rejected") {
            setRejected(true);
            setBatch(updated.receipts.length > 0 ? updated : null);
            return;
          }
          archiveMayHaveChanged = true;
          updated = submission.batch;
          setBatch(updated);
        }
      }
      updated = await refreshDeletionBatch(
        updated,
        apiClient,
        controller.signal,
      );
      controller.signal.throwIfAborted();
      setBatch(updated);
      nextTrackingBatch = updated;
    } catch {
      // Keep the last confirmed snapshots; cancellation or failed reads are not completion.
    } finally {
      if (!controller.signal.aborted) {
        if (archiveMayHaveChanged) onArchiveChanged();
        setBusy(false);
        if (submit) onBusyChange(false);
        operation.current = null;
        if (nextTrackingBatch !== null) void track(nextTrackingBatch);
      }
    }
  }

  const completedCount =
    batch?.receipts.filter((item) => item.state === "COMPLETED").length ?? 0;
  const complete = batch !== null && isDeletionComplete(batch);

  const unavailable =
    disabled ||
    documents.length === 0 ||
    confirmation !== null ||
    batch !== null ||
    busy;

  return (
    <>
      {toolbar(
        <div
          className="group/deletion-hint"
          onPointerEnter={() => setHintDismissed(false)}
        >
          <button
            type="button"
            aria-label={archiveCopy.catalog.deleteSelected}
            aria-disabled={unavailable}
            aria-describedby={hintId}
            onFocus={() => setHintDismissed(false)}
            onKeyDown={(event) => {
              if (event.key === "Escape") setHintDismissed(true);
            }}
            onClick={() => {
              if (unavailable) return;
              setHintDismissed(true);
              setConfirmation([...documents]);
              setRejected(false);
              onBusyChange(true);
            }}
            className={`${documentToolbarButton} ${inactiveSelection}`}
          >
            <svg
              aria-hidden="true"
              width="17"
              height="17"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M3 6h18M9 6V3h6v3m4 0-1 14a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1L5 6m5 4v7m4-7v7" />
            </svg>
          </button>
          <div
            id={hintId}
            role="tooltip"
            className={`absolute inset-x-0 top-8 z-10 hidden pt-1 ${hintDismissed || confirmation ? "" : "group-hover/deletion-hint:block group-focus-within/deletion-hint:block"}`}
          >
            <p className="rounded-lg border border-line-strong bg-surface-raised p-3 text-xs leading-5 text-ink shadow-lg">
              {archiveCopy.catalog.deleteSelected}
            </p>
          </div>
        </div>,
      )}
      {confirmation !== null ? (
        <section
          ref={confirmationRef}
          aria-labelledby={headingId}
          className="col-span-full min-w-0 mt-3 rounded-xl border border-danger-line bg-danger-tint p-4"
        >
          <h3 id={headingId} className="font-semibold text-danger">
            {archiveCopy.deletion.heading}
          </h3>
          <p className="mt-2 text-sm text-danger">
            {archiveCopy.deletion.warning}
          </p>
          <p className="mt-2 text-xs text-muted">
            {archiveCopy.deletion.boundary}
          </p>
          <p className="mt-2 text-xs text-muted">
            {archiveCopy.deletion.trackingLifetime}
          </p>
          <p className="mt-3 text-sm font-semibold">
            {archiveCopy.deletion.selection}: {confirmation.length}
          </p>
          <ul className="mt-2 max-h-40 list-inside list-disc overflow-auto text-sm">
            {confirmation.map((item) => (
              <li key={item.document_id} className="break-words">
                {item.title}
              </li>
            ))}
          </ul>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              className={`${buttonClass} border-rose-700 bg-rose-700 text-white`}
              onClick={() =>
                void run(
                  beginDeletionBatch(
                    confirmation.map((item) => item.document_id),
                  ),
                  true,
                )
              }
            >
              {archiveCopy.deletion.confirm}
            </button>
            <button
              type="button"
              disabled={busy}
              className={`${buttonClass} border-line-strong text-muted`}
              onClick={() => {
                setConfirmation(null);
                onBusyChange(false);
              }}
            >
              {archiveCopy.deletion.cancel}
            </button>
          </div>
        </section>
      ) : null}

      <div
        className="col-span-full min-w-0"
        aria-live="polite"
        aria-atomic="true"
      >
        {rejected ? (
          <p role="alert" className="mt-3 text-sm text-danger">
            {archiveCopy.deletion.rejected}
          </p>
        ) : null}
        {batch !== null ? (
          <section
            aria-label={archiveCopy.deletion.tracking}
            className="mt-3 rounded-xl border border-line-strong p-4 text-sm"
          >
            <p className="font-semibold">
              {archiveCopy.deletion.progress}: {completedCount} /{" "}
              {batch.documentIds.length}
            </p>
            <p className="mt-2">
              {complete
                ? archiveCopy.deletion.completed
                : batch.unavailableDocumentIds.length > 0
                  ? archiveCopy.deletion.uncertain
                  : archiveCopy.deletion.pending}
            </p>
            {batch.dispatchPendingDocumentIds.length > 0 ? (
              <p className="mt-2 text-warning">
                {archiveCopy.deletion.dispatchPending}
              </p>
            ) : null}
            {!busy && !rejected ? (
              <p className="mt-2 text-xs text-subtle">
                {archiveCopy.deletion.clearedAnswer}
              </p>
            ) : null}
            {!complete ? (
              <p className="mt-2 text-xs text-subtle">
                {archiveCopy.deletion.trackingLifetime}
              </p>
            ) : null}
            {busy ? (
              <p role="status" className="mt-2">
                {archiveCopy.deletion.checking}
              </p>
            ) : null}
            {!busy && !complete ? (
              <p role="status" className="mt-2 text-muted">
                {automaticallyUpdating
                  ? archiveCopy.deletion.automaticallyUpdating
                  : archiveCopy.deletion.automaticUpdatesStopped}
              </p>
            ) : null}
            <div className="mt-3 flex flex-wrap gap-2">
              {complete ? (
                <button
                  type="button"
                  disabled={busy}
                  className={`${buttonClass} border-line-strong`}
                  onClick={() => setBatch(null)}
                >
                  {archiveCopy.deletion.close}
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    disabled={busy || disabled}
                    className={`${buttonClass} border-line-strong`}
                    onClick={() => void run(batch, false)}
                  >
                    {archiveCopy.deletion.check}
                  </button>
                  <button
                    type="button"
                    disabled={busy || disabled}
                    className={`${buttonClass} border-danger-line text-danger`}
                    onClick={() => void run(batch, true)}
                  >
                    {archiveCopy.deletion.retry}
                  </button>
                </>
              )}
            </div>
          </section>
        ) : null}
      </div>
    </>
  );
}
