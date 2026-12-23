import { useEffect, useRef, useState } from "react";
import {
  apiClient,
  ApiRequestError,
  secImportCountKeys,
} from "@/lib/api/client";
import { archiveCopy } from "./copy";
import { ProcessingRetry } from "./processing-retry";
import { monitorStatus } from "./processing-state";
import {
  archived,
  archiveSnapshot,
  importProgress,
  nextImportCheck,
  type ImportItem,
  type ImportStatus,
} from "./sec-progress";
import { eligiblePositions, retrySelection } from "./sec-recovery";

const copy = archiveCopy.sec.progress;
const recovery = archiveCopy.sec.recovery;
const retryTime = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
  timeZone: "UTC",
  timeZoneName: "short",
});

function ItemStatus({
  item,
  selected,
  onToggle,
  onProcessingChange,
}: {
  readonly onProcessingChange: () => void;
  readonly item: ImportItem;
  readonly selected: boolean;
  readonly onToggle?: (position: number) => void;
}) {
  const { label, status, processing_state: state } = item;
  const tone =
    status === "FAILED"
      ? "text-danger"
      : status === "RETRY_WAIT"
        ? "text-warning"
        : "text-muted";
  return (
    <li className="space-y-1 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h5 className="min-w-0 break-words font-semibold text-ink">
          {label ? (
            <>
              {label.document_type} · {label.filing_date}
            </>
          ) : (
            <>
              {copy.document} {item.position + 1}
            </>
          )}
        </h5>
        <span className={"text-xs font-medium " + tone}>
          {copy.counts[secImportCountKeys[status]]}
        </span>
      </div>
      {label && (
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
          <span>CIK {label.cik}</span>
          <span className="break-all font-mono">{label.accession_number}</span>
          <span>
            {copy.sequence} {label.sequence}
          </span>
        </p>
      )}
      {archived(item) && (
        <p
          className={
            "text-xs font-medium " +
            (state === "SEARCHABLE"
              ? "text-success"
              : state === "FAILED"
                ? "text-danger"
                : "text-muted")
          }
        >
          {state ? copy.processing[state] : copy.processingUnknown}
        </p>
      )}
      {archived(item) && state === "FAILED" && item.document_version_id && (
        <ProcessingRetry
          key={item.document_version_id}
          versionId={item.document_version_id}
          onChange={onProcessingChange}
        />
      )}
      {item.error && (
        <p className={"text-xs " + tone}>
          {copy.errors[item.error]} {copy.attempts} · {item.attempts}
        </p>
      )}
      {item.retry_at && (
        <p className="text-xs text-muted">
          {copy.retryAt}{" "}
          <time dateTime={item.retry_at}>
            {retryTime.format(new Date(item.retry_at))}
          </time>
        </p>
      )}
      {item.can_retry && onToggle && (
        <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-ink">
          <input
            type="checkbox"
            className="accent-accent-solid"
            checked={selected}
            onChange={() => onToggle(item.position)}
          />
          {recovery.select}
          <span className="sr-only">
            {copy.document} {item.position + 1}
          </span>
        </label>
      )}
    </li>
  );
}

function Progress({
  status,
  ready,
  onRetry,
  onProcessingChange,
}: {
  readonly onProcessingChange: () => void;
  readonly status: ImportStatus;
  readonly ready: boolean;
  readonly onRetry: (positions: number[]) => void;
}) {
  const [selected, setSelected] = useState<number[]>([]);
  const eligible = ready ? eligiblePositions(status) : [];
  const positions = eligible.filter((position) => selected.includes(position));

  function toggle(position: number) {
    setSelected(
      positions.includes(position)
        ? positions.filter((other) => other !== position)
        : [...positions, position],
    );
  }

  const { total, settled, saved, searchable, processingFailed } =
    importProgress(status);
  const tone =
    status.status === "FAILED"
      ? "text-danger"
      : status.status === "PARTIAL"
        ? "text-warning"
        : "text-ink";
  return (
    <>
      <div role="status" aria-atomic="true" className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h4 className={"font-semibold " + tone}>{copy.job[status.status]}</h4>
          <span className="text-xs tabular-nums text-muted">
            {copy.outcomes} · {settled} / {total}
          </span>
        </div>
        <progress
          aria-label={copy.outcomes}
          max={total}
          value={settled}
          className="block h-2 w-full overflow-hidden rounded-full accent-accent-solid"
        />
        <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
          {Object.values(secImportCountKeys).map(
            (key) =>
              status.counts[key] > 0 && (
                <div className="flex gap-1.5" key={key}>
                  <dt>{copy.counts[key]}</dt>
                  <dd className="font-semibold tabular-nums text-ink">
                    {status.counts[key]}
                  </dd>
                </div>
              ),
          )}
        </dl>
        {saved > 0 && (
          <p className="flex flex-wrap gap-x-4 text-xs font-medium text-ink">
            <span>
              {copy.searchable} · {searchable} / {saved}
            </span>
            {processingFailed > 0 && (
              <span className="text-danger">
                {copy.processingFailed} · {processingFailed}
              </span>
            )}
          </p>
        )}
      </div>
      <ol className="max-h-80 divide-y divide-line overflow-y-auto border-y border-line">
        {status.items.map((item) => (
          <ItemStatus
            key={item.position}
            item={item}
            selected={positions.includes(item.position)}
            onProcessingChange={onProcessingChange}
            onToggle={ready ? toggle : undefined}
          />
        ))}
      </ol>
      {eligible.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted">{recovery.hint}</p>
          <button
            type="button"
            disabled={!positions.length}
            className="rounded-lg bg-accent-solid px-3 py-2 text-xs font-semibold text-on-accent hover:bg-accent-solid-hover disabled:cursor-not-allowed disabled:bg-disabled"
            onClick={() => onRetry(positions)}
          >
            {recovery.submit} · {positions.length}
          </button>
        </div>
      )}
    </>
  );
}

export type Delivery = {
  readonly ready: boolean;
  readonly onUnavailable: () => void;
  readonly onArchiveChanged: () => void;
};

export function SecImportProgress({
  importId,
  ready,
  onUnavailable,
  onArchiveChanged,
}: Delivery & { readonly importId: string }) {
  const lastSnapshot = useRef("");
  const [notice, setNotice] = useState<
    "busy" | Awaited<ReturnType<typeof retrySelection>>
  >();
  const [revision, setRevision] = useState(0);
  const retry = useRef<AbortController | null>(null);
  const [result, setResult] = useState<
    ImportStatus | "interrupted" | "unavailable"
  >();
  const [checking, setChecking] = useState(false);
  const monitor = useRef<ReturnType<typeof monitorStatus<ImportStatus>> | null>(
    null,
  );

  useEffect(() => {
    const current = monitorStatus(
      (signal) => apiClient.sec.importStatus(importId, signal),
      nextImportCheck,
      (status) => {
        setResult(status);
        const snapshot = archiveSnapshot(status);
        if (snapshot !== lastSnapshot.current) {
          lastSnapshot.current = snapshot;
          onArchiveChanged();
        }
      },
      (error) => {
        const missing =
          error instanceof ApiRequestError && error.status === 404;
        if (missing && lastSnapshot.current) {
          lastSnapshot.current = "";
          onArchiveChanged();
        }
        setResult(missing ? "unavailable" : "interrupted");
      },
      setChecking,
    );
    monitor.current = current;
    return () => {
      retry.current?.abort();
      current.stop();
      monitor.current = null;
    };
  }, [importId, revision, onArchiveChanged]);

  async function submit(positions: number[]) {
    if (!ready || retry.current) return;
    const controller = new AbortController();
    retry.current = controller;
    monitor.current?.stop();
    setNotice("busy");
    setResult(undefined);
    try {
      const outcome = await retrySelection(
        apiClient.sec,
        importId,
        positions,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setNotice(outcome);
      if (outcome === "unavailable") onUnavailable();
    } catch (error) {
      if (!controller.signal.aborted) throw error;
    } finally {
      retry.current = null;
      if (!controller.signal.aborted) setRevision((value) => value + 1);
    }
  }

  return (
    <section
      aria-label={copy.heading}
      className="mt-3 space-y-3 border-t border-line pt-3"
    >
      {notice && (
        <p
          role="status"
          className={
            notice === "accepted" || notice === "busy"
              ? "text-ink"
              : "text-warning"
          }
        >
          {recovery[notice]}
        </p>
      )}
      {notice === "busy" ? null : typeof result === "string" ? (
        <p role="alert" className="text-danger">
          {copy[result]}
        </p>
      ) : result ? (
        <Progress
          key={ready ? eligiblePositions(result).join(",") : "disabled"}
          status={result}
          ready={ready}
          onProcessingChange={() => setRevision((value) => value + 1)}
          onRetry={submit}
        />
      ) : (
        <p role="status" className="text-muted">
          {copy.loading}
        </p>
      )}
      {result && result !== "unavailable" && (
        <button
          type="button"
          className="rounded text-xs font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-wait disabled:opacity-50"
          disabled={checking}
          onClick={() => void monitor.current?.refresh()}
        >
          {copy.refresh}
        </button>
      )}
    </section>
  );
}
