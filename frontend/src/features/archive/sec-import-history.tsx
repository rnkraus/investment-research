import { useEffect, useState } from "react";
import {
  apiClient,
  secImportCountKeys,
  type SecSchema,
} from "@/lib/api/client";
import { archiveCopy } from "./copy";
import { SecImportProgress, type Delivery } from "./sec-import-progress";

const { history: copy, progress, importId } = archiveCopy.sec;
const date = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium",
  timeStyle: "short",
});
const action =
  "rounded text-xs font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";

type Summary = SecSchema["SecImportSummary"];

function RecentImports({ open }: { readonly open: (id: string) => void }) {
  const [jobs, setJobs] = useState<readonly Summary[] | "error">();
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    apiClient.sec.recentImports(signal).then(
      (items) => {
        if (!signal.aborted) setJobs(items);
      },
      () => {
        if (!signal.aborted) setJobs("error");
      },
    );
    return () => controller.abort();
  }, [revision]);

  return (
    <>
      <div className="flex items-center justify-between gap-2 text-xs text-muted">
        <p>{copy.hint}</p>
        <button
          type="button"
          className={action}
          disabled={!jobs}
          onClick={() => {
            setJobs(undefined);
            setRevision((value) => value + 1);
          }}
        >
          {copy.refresh}
        </button>
      </div>
      {jobs === "error" ? (
        <p className="text-danger" role="alert">
          {copy.error}
        </p>
      ) : !jobs?.length ? (
        <p className="text-muted" role="status">
          {jobs ? copy.empty : copy.loading}
        </p>
      ) : (
        <ol className="max-h-96 divide-y divide-line overflow-y-auto border-y border-line">
          {jobs.map(({ import_id, label, created_at, counts, status }) => (
            <li key={import_id}>
              <button
                type="button"
                onClick={() => open(import_id)}
                className="block w-full space-y-1 rounded-lg px-2 py-3 text-left text-xs text-muted hover:bg-canvas focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
              >
                <span className="flex flex-wrap justify-between gap-x-3 gap-y-1">
                  <span className="text-sm font-semibold text-ink">
                    {label
                      ? label.document_type + " · CIK " + label.cik
                      : copy.fallback}
                  </span>
                  <span className="font-medium text-ink">
                    {progress.job[status]}
                  </span>
                </span>
                <span className="flex flex-wrap gap-x-3 gap-y-1">
                  <time dateTime={created_at}>
                    {date.format(new Date(created_at))}
                  </time>
                  <span>
                    {copy.documents} ·{" "}
                    {Object.values(secImportCountKeys).reduce(
                      (sum, key) => sum + counts[key],
                      0,
                    )}
                  </span>
                  {counts.failed > 0 && (
                    <span className="text-danger">
                      {progress.counts.failed} · {counts.failed}
                    </span>
                  )}
                </span>
                {label && (
                  <span className="block break-all font-mono">
                    {label.accession_number} · {progress.sequence}{" "}
                    {label.sequence}
                  </span>
                )}
                <span className="sr-only">
                  {importId} {import_id}
                </span>
              </button>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

export function SecImportHistory(delivery: Delivery) {
  const [id, setId] = useState<string>();
  return (
    <section
      aria-label={copy.heading}
      className="mt-4 space-y-3 rounded-xl border border-line bg-surface p-4 text-sm"
    >
      {id ? (
        <>
          <button
            type="button"
            className={action}
            onClick={() => setId(undefined)}
          >
            {copy.list}
          </button>
          <p className="break-all text-xs text-muted">
            {importId} · <code>{id}</code>
          </p>
          <SecImportProgress importId={id} {...delivery} />
        </>
      ) : (
        <RecentImports open={setId} />
      )}
    </section>
  );
}
