import { useEffect, useId, useRef, useState } from "react";
import { apiClient, ApiRequestError } from "@/lib/api/client";
import { archiveCopy } from "./copy";
import type { Company, Filing } from "./sec-discovery";
import type { DocumentSelection, Draft, FilingDocument } from "./sec-selection";

const copy = archiveCopy.sec;
const action =
  "rounded text-xs font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent";

export function SecSelectedDocuments({
  items,
  onChange,
}: {
  readonly items: Draft;
  readonly onChange?: (items: Draft) => void;
}) {
  if (!items.length) return null;
  return (
    <details
      key={onChange ? "edit" : "review"}
      open={onChange ? undefined : true}
      className="mt-4 rounded-xl border border-accent-deep bg-accent-tint px-3 text-sm text-ink"
    >
      <summary className="cursor-pointer rounded py-3 font-semibold focus-visible:outline-2 focus-visible:outline-accent">
        {copy.selected} · {items.length}
      </summary>
      <ol className="max-h-60 divide-y divide-line overflow-y-auto border-y border-line">
        {items.map((item) => {
          const { source, company, form } = item;
          return (
            <li
              key={[source.cik, source.accession_number, source.sequence].join(
                "/",
              )}
              className="flex items-center justify-between gap-3 py-2"
            >
              <div className="min-w-0">
                <p className="break-words font-medium">
                  {company.name} · {form} · {source.filing_date}
                </p>
                <p className="break-all text-xs text-muted">
                  {source.document_type} · {source.filename} ·{" "}
                  {source.accession_number}
                </p>
              </div>
              {onChange && (
                <button
                  type="button"
                  className={action}
                  aria-label={[
                    copy.remove,
                    company.name,
                    source.filename,
                    source.accession_number,
                  ].join(" ")}
                  onClick={() =>
                    onChange(items.filter((entry) => entry !== item))
                  }
                >
                  {copy.remove}
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {onChange && (
        <button
          type="button"
          className={action + " my-3"}
          onClick={() => onChange([])}
        >
          {copy.clear}
        </button>
      )}
    </details>
  );
}

export type FilingIndex = readonly FilingDocument[];

export function indexError(error: unknown) {
  return error instanceof ApiRequestError && error.status === 429
    ? "throttled"
    : "documentError";
}

function size(bytes: number) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KiB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MiB";
}

function ArchiveCheck() {
  return (
    <span
      role="img"
      aria-label={copy.archived}
      title={copy.archived}
      className="inline-flex shrink-0 text-accent"
    >
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
        className="size-4"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <circle cx="12" cy="12" r="9.5" />
        <path d="m8 12 2.5 2.5 5.5-5.5" />
      </svg>
    </span>
  );
}

export function SecDocuments({
  filing,
  company,
  selection,
  documents,
  onLoaded,
}: {
  readonly documents?: FilingIndex;
  readonly onLoaded: (documents: FilingIndex) => void;
  readonly filing: Filing;
  readonly company: Company;
  readonly selection: DocumentSelection;
}) {
  const id = useId();
  const active = useRef<AbortController | null>(null);
  const [status, setStatus] = useState<
    "loading" | ReturnType<typeof indexError>
  >();
  const result = documents ?? status;
  const [open, setOpen] = useState(false);
  const count = selection.count(filing);
  const badge = count ? count + " " + copy.selectedCount : "";
  const imported =
    documents?.filter((doc) => doc.archive_status !== null).length ?? 0;
  const summary = !imported
    ? ""
    : imported === documents?.length
      ? copy.allImported
      : imported + " of " + documents?.length + " imported";

  useEffect(() => () => active.current?.abort(), []);

  async function load() {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setStatus("loading");
    try {
      const documents = await apiClient.sec.filingDocuments(
        filing,
        controller.signal,
      );
      if (!controller.signal.aborted) onLoaded(documents);
    } catch (error) {
      if (!controller.signal.aborted) setStatus(indexError(error));
    }
  }

  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        aria-label={[
          copy.documents,
          filing.form,
          filing.accession_number,
          badge,
          summary,
        ]
          .join(" ")
          .trim()}
        className="mt-2 inline-flex items-center gap-1.5 rounded text-xs font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent"
        onClick={() => {
          if (open) {
            active.current?.abort();
            if (typeof result === "string") setStatus(undefined);
          } else if (!result) void load();
          setOpen(!open);
        }}
      >
        <svg
          aria-hidden="true"
          viewBox="0 0 16 16"
          className={"size-4 transition-transform " + (open ? "rotate-90" : "")}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
        >
          <path d="M6 3.5 10.5 8 6 12.5" />
        </svg>
        {copy.documents}
        {summary && (
          <span className="inline-flex items-center gap-1 text-xs">
            {summary}
            {imported === documents?.length && <ArchiveCheck />}
          </span>
        )}
        {badge && (
          <span className="rounded-full bg-accent-tint px-2 py-0.5">
            {badge}
          </span>
        )}
      </button>
      <div
        hidden={!open}
        id={id}
        className="mt-2 rounded-xl border border-line bg-surface px-3 text-sm text-muted"
      >
        {typeof result === "string" ? (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-2 py-3"
          >
            {copy[result]}
            {result !== "loading" && (
              <button type="button" className={action} onClick={load}>
                {copy.retry}
              </button>
            )}
          </div>
        ) : (
          result &&
          (result.length ? (
            <SecDocumentList
              documents={result}
              filing={filing}
              company={company}
              selection={selection}
            />
          ) : (
            <p role="status" className="py-3">
              {copy.noDocuments}
            </p>
          ))
        )}
      </div>
    </>
  );
}

export function SecDocumentList({
  documents,
  filing,
  company,
  selection,
}: {
  readonly documents: FilingIndex;
  readonly filing: Filing;
  readonly company: Company;
  readonly selection: DocumentSelection;
}) {
  return (
    <ul className="divide-y divide-line">
      {documents.map((doc) => {
        const { checked, reason, toggle } = selection.choice(
          filing,
          doc,
          company,
        );
        return (
          <li key={doc.sequence}>
            <label
              className={
                "flex items-start gap-3 py-3 " +
                (reason ? "cursor-not-allowed" : "cursor-pointer")
              }
            >
              <input
                type="checkbox"
                className="mt-1 size-4 shrink-0 accent-accent-solid focus-visible:outline-2 focus-visible:outline-accent"
                checked={checked}
                disabled={!!reason}
                onChange={toggle}
              />
              <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  <span className="font-semibold text-ink">
                    {doc.document_type}
                  </span>
                  <span className="text-xs">
                    {doc.primary ? copy.primary : copy.exhibit}
                  </span>
                  {doc.archive_status === "PROCESSING_FAILED" && (
                    <span className="text-xs font-medium text-warning">
                      {copy.progress.processingFailed}
                    </span>
                  )}
                  {doc.size_bytes != null && (
                    <span className="ml-auto text-xs tabular-nums">
                      {size(doc.size_bytes)}
                    </span>
                  )}
                  {doc.archive_status && <ArchiveCheck />}
                </span>
                {doc.description && (
                  <span className="block break-words text-sm text-ink">
                    {doc.description}
                  </span>
                )}
                <span className="flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs">
                  <span className="break-all">{doc.filename}</span>
                  {reason && (
                    <span className="font-medium">{copy[reason]}</span>
                  )}
                </span>
              </span>
            </label>
          </li>
        );
      })}
    </ul>
  );
}
