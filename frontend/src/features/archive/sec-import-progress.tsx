import { useEffect, useRef, useState } from "react";
import {
  apiClient,
  ApiRequestError,
  secImportCountKeys,
} from "@/lib/api/client";
import { archiveCopy } from "./copy";
import { monitorStatus } from "./processing-state";
import {
  archived,
  importProgress,
  nextImportCheck,
  type ImportItem,
  type ImportStatus,
} from "./sec-progress";

const copy = archiveCopy.sec.progress;
const retryTime = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
  timeZone: "UTC",
  timeZoneName: "short",
});

function ItemStatus({ item }: { readonly item: ImportItem }) {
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
    </li>
  );
}

function Progress({ status }: { readonly status: ImportStatus }) {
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
          <ItemStatus key={item.position} item={item} />
        ))}
      </ol>
    </>
  );
}

export function SecImportProgress({ importId }: { readonly importId: string }) {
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
      setResult,
      (error) =>
        setResult(
          error instanceof ApiRequestError && error.status === 404
            ? "unavailable"
            : "interrupted",
        ),
      setChecking,
    );
    monitor.current = current;
    return () => {
      current.stop();
      monitor.current = null;
    };
  }, [importId]);

  return (
    <section
      aria-label={copy.heading}
      className="mt-3 space-y-3 border-t border-line pt-3"
    >
      {typeof result === "string" ? (
        <p role="alert" className="text-danger">
          {copy[result]}
        </p>
      ) : result ? (
        <Progress status={result} />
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
