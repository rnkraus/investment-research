"use client";

import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api/client";
import { archiveCopy } from "./copy";
import { SecCompanySearch } from "./sec-company-search";
import { SecSelectedDocuments } from "./sec-documents";
import { documentSelection, type Draft, type Limits } from "./sec-selection";

const copy = archiveCopy.sec;
type Availability = "checking" | "error" | Limits | null;

function ServiceStatus({ result }: { readonly result: Availability }) {
  if (result === "checking") return <p>{copy.checking}</p>;
  if (result === "error")
    return <p className="text-danger">{copy.unavailable}</p>;
  if (result === null)
    return (
      <>
        <p className="font-medium text-ink">{copy.disabled}</p>
        <p>{copy.alternative}</p>
      </>
    );
  if (result.availability === "browse_only") return <p>{copy.browseOnly}</p>;
  if (result.availability === "worker_unavailable")
    return <p>{copy.workerUnavailable}</p>;

  return (
    <>
      <p className="flex items-center gap-2 font-medium text-success">
        <span aria-hidden="true" className="size-2 rounded-full bg-current" />
        {copy.ready}
      </p>
      <dl className="mt-4 flex flex-wrap gap-x-8 gap-y-3 border-t border-line pt-3">
        <div>
          <dt className="text-xs">{copy.formats}</dt>
          <dd className="font-medium text-ink">
            {result.enabled_formats.join(" · ").toUpperCase()}
          </dd>
        </div>
        <div>
          <dt className="text-xs">{copy.maxItems}</dt>
          <dd className="font-medium text-ink">{result.max_items}</dd>
        </div>
        {result.html_max_bytes != null && (
          <div>
            <dt className="text-xs">{copy.htmlLimit}</dt>
            <dd className="font-medium text-ink">
              {result.html_max_bytes.toLocaleString("en-US")} bytes
            </dd>
          </div>
        )}
      </dl>
    </>
  );
}

export function SecWorkspace() {
  const [selected, setSelected] = useState<Draft>([]);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Availability>("checking");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    apiClient.sec.limits(signal).then(
      (limits) => {
        if (!signal.aborted) setResult(limits);
      },
      () => {
        if (!signal.aborted) setResult("error");
      },
    );
    return () => controller.abort();
  }, [attempt]);

  return (
    <section
      aria-label={copy.heading}
      className="rounded-xl border border-line bg-canvas p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-ink">{copy.heading}</h3>
        <button
          type="button"
          className="rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-wait disabled:opacity-50"
          disabled={result === "checking"}
          onClick={() => {
            setResult("checking");
            setAttempt((current) => current + 1);
          }}
        >
          {result === "error" ? copy.retry : copy.refresh}
        </button>
      </div>
      <div
        role="status"
        aria-atomic="true"
        className="mt-3 text-sm leading-6 text-muted"
      >
        <ServiceStatus result={result} />
      </div>
      <SecSelectedDocuments items={selected} onChange={setSelected} />
      {result !== null && typeof result === "object" && (
        <SecCompanySearch
          selection={documentSelection(selected, result, setSelected)}
        />
      )}
    </section>
  );
}
