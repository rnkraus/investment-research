import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api/client";
import { archiveCopy } from "./copy";
import {
  SecDocuments,
  SecDocumentList,
  indexError,
  type FilingIndex,
} from "./sec-documents";
import type { DocumentSelection } from "./sec-selection";
import {
  formTypes,
  type Company,
  type Filters,
  type Page,
  type searchError,
} from "./sec-discovery";

const copy = archiveCopy.sec;
const dateInput =
  "mt-1 block w-full min-w-0 rounded-lg border border-line-strong bg-surface px-2 py-2 text-sm text-ink focus-visible:outline-2 focus-visible:outline-accent";
const button =
  "rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm font-semibold text-ink hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50";

interface Props {
  readonly company: Company;
  readonly selection: DocumentSelection;
  readonly filters: Filters;
  readonly onChange: (filters: Filters) => void;
  readonly onSearch: (previous?: Page) => void;
  readonly page?: Page;
  readonly loading: boolean;
  readonly error?: ReturnType<typeof searchError>;
}

export function SecFilings({
  company,
  selection,
  filters,
  onChange,
  onSearch,
  page,
  loading,
  error,
}: Props) {
  const { forms, filed_from: from, filed_to: to } = filters;
  const [exhibits, setExhibits] = useState<readonly string[]>([]);
  const invalid = !!(from && to && from > to);
  return (
    <div className="mt-4 space-y-4">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (!invalid && !loading) onSearch();
        }}
      >
        <fieldset>
          <legend className="sr-only">{copy.forms}</legend>
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              className={button}
              aria-pressed={!forms.length}
              disabled={!forms.length}
              onClick={() => onChange({ ...filters, forms: [] })}
            >
              {copy.allForms}
            </button>
            {formTypes.map((form) => (
              <label key={form} className="cursor-pointer">
                <input
                  className="peer sr-only"
                  type="checkbox"
                  checked={forms.includes(form)}
                  onChange={(event) =>
                    onChange({
                      ...filters,
                      forms: event.target.checked
                        ? [...forms, form]
                        : forms.filter((value) => value !== form),
                    })
                  }
                />
                <span className="block rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm font-medium text-muted hover:border-accent-deep peer-checked:border-accent-deep peer-checked:bg-accent-tint peer-checked:text-accent peer-focus-visible:outline-2 peer-focus-visible:outline-accent">
                  {form}
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className="flex flex-wrap items-center gap-1.5">
          <legend className="sr-only">{copy.exhibits}</legend>
          {["", "EX-99.1", "EX-99.2"].map((type) => {
            const checked = type ? exhibits.includes(type) : !exhibits.length;
            return (
              <button
                key={type}
                type="button"
                className={
                  button +
                  " aria-pressed:border-accent-deep aria-pressed:bg-accent-tint aria-pressed:text-accent"
                }
                aria-pressed={checked}
                onClick={() =>
                  setExhibits(
                    !type
                      ? []
                      : checked
                        ? exhibits.filter((value) => value !== type)
                        : [...exhibits, type],
                  )
                }
              >
                {type || copy.allDocuments}
              </button>
            );
          })}
        </fieldset>
        <div className="flex flex-wrap items-end gap-3">
          <label className="min-w-36 flex-1 text-xs font-medium text-muted">
            {copy.from}
            <input
              type="date"
              className={dateInput}
              value={from ?? ""}
              max="9999-12-31"
              onChange={(event) =>
                onChange({
                  ...filters,
                  filed_from: event.target.value || undefined,
                })
              }
            />
          </label>
          <label className="min-w-36 flex-1 text-xs font-medium text-muted">
            {copy.to}
            <input
              type="date"
              className={dateInput}
              value={to ?? ""}
              max="9999-12-31"
              onChange={(event) =>
                onChange({
                  ...filters,
                  filed_to: event.target.value || undefined,
                })
              }
            />
          </label>
          <button
            type="submit"
            className={button}
            disabled={invalid || loading}
          >
            {copy.apply}
          </button>
        </div>
        {invalid && (
          <p role="alert" className="text-sm text-danger">
            {copy.invalidDates}
          </p>
        )}
      </form>

      <div aria-busy={loading}>
        {page && page.items.length > 0 && (
          <FilingResults
            company={company}
            selection={selection}
            page={page}
            exhibits={exhibits}
          />
        )}
        <div className="mt-3 space-y-2 text-sm text-muted" role="status">
          {loading ? (
            <p>{copy.loading}</p>
          ) : error ? (
            <>
              <p className="text-danger">{copy[error]}</p>
              <button
                type="button"
                className={button}
                onClick={() => onSearch(error === "expired" ? undefined : page)}
              >
                {error === "expired" ? copy.restart : copy.retry}
              </button>
            </>
          ) : !page ? (
            !invalid && <p>{copy.pending}</p>
          ) : page.status === "complete" ? (
            !page.items.length && <p>{copy.noFilings}</p>
          ) : (
            <>
              {page.status === "incomplete" && <p>{copy.incomplete}</p>}
              <button
                type="button"
                className={button}
                onClick={() => onSearch(page)}
              >
                {page.status === "incomplete" ? copy.resume : copy.more}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// Mounted for one filing search. Appending history preserves checked indexes,
// while a fresh search or issuer change drops the entire cache.
function FilingResults({
  company,
  selection,
  page,
  exhibits,
}: Pick<Props, "company" | "selection"> & {
  readonly page: Page;
  readonly exhibits: readonly string[];
}) {
  const [indexes, setIndexes] = useState<ReadonlyMap<string, FilingIndex>>(
    new Map(),
  );
  const [failures, setFailures] = useState<
    ReadonlyMap<string, ReturnType<typeof indexError>>
  >(new Map());
  const [limit, setLimit] = useState(25);
  const filtering = exhibits.length > 0;
  const eligible = page.items.filter(
    (item) => item.is_selectable_for_discovery,
  );
  const skipped = page.items.length - eligible.length;
  const throttled = Array.from(failures.values()).includes("throttled");
  const pending =
    filtering && !throttled
      ? eligible
          .slice(0, limit)
          .find(
            (item) =>
              !indexes.has(item.accession_number) &&
              !failures.has(item.accession_number),
          )
      : undefined;
  function remember(key: string, documents: FilingIndex) {
    setIndexes((old) => new Map(old).set(key, documents));
    setFailures((old) => {
      if (!old.has(key)) return old;
      const next = new Map(old);
      next.delete(key);
      return next;
    });
  }

  // SEC submissions do not identify exhibits. Read one index at a time
  // through the rate-limited client and stop on a throttle response.
  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    const key = pending.accession_number;
    apiClient.sec
      .filingDocuments(pending, controller.signal)
      .then((documents) => {
        if (!controller.signal.aborted) remember(key, documents);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setFailures((old) => new Map(old).set(key, indexError(error)));
      });
    return () => controller.abort();
  }, [pending]);

  const rows = page.items.flatMap((item) => {
    const documents = indexes.get(item.accession_number);
    if (!filtering) return [{ item, documents }];
    const matches = documents?.filter(
      (doc) => !doc.primary && exhibits.includes(doc.document_type),
    );
    return matches?.length ? [{ item, documents: matches }] : [];
  });
  return (
    <>
      {filtering && (
        <div role="status" className="mb-3 space-y-2 text-xs text-muted">
          <p>
            {copy.checkedIndexes} · {indexes.size} / {eligible.length}
            {pending ? "…" : ""}
          </p>
          {skipped > 0 && (
            <p>
              {copy.unchecked} · {skipped}
            </p>
          )}
          {failures.size > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-warning">
              {copy.failedIndexes} · {failures.size}{" "}
              {throttled && copy.throttled}
              <button
                type="button"
                className={button}
                disabled={!!pending}
                onClick={() => setFailures(new Map())}
              >
                {copy.retry}
              </button>
            </div>
          )}
          {!pending && !throttled && eligible.length > limit && (
            <button
              type="button"
              className={button}
              onClick={() => setLimit((n) => n + 25)}
            >
              {copy.checkMore}
            </button>
          )}
          {!pending && !rows.length && indexes.size > 0 && (
            <p>{copy.noExhibits}</p>
          )}
        </div>
      )}
      {rows.length > 0 && (
        <>
          <p className="mb-2 text-xs font-semibold text-muted">
            {copy.count} · {rows.length}
          </p>
          <ul className="divide-y divide-line border-y border-line">
            {rows.map(({ item, documents }) => (
              <li
                className="flex items-start gap-3 py-3"
                key={item.accession_number}
              >
                <span className="min-w-14 rounded-md bg-surface-raised px-2 py-1 text-center text-xs font-bold text-ink">
                  {item.form}
                </span>
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="flex flex-wrap gap-x-4 text-sm font-medium text-ink">
                    <span>
                      {copy.filed}{" "}
                      <time dateTime={item.filing_date}>
                        {item.filing_date}
                      </time>
                    </span>
                    {item.report_date && (
                      <span className="text-muted">
                        {copy.period}{" "}
                        <time dateTime={item.report_date}>
                          {item.report_date}
                        </time>
                      </span>
                    )}
                  </p>
                  <p className="break-words text-xs text-muted">
                    {item.primary_document_description ?? item.primary_document}
                  </p>
                  <p className="break-all font-mono text-xs text-subtle">
                    <span className="sr-only">{copy.accession} </span>
                    {item.accession_number}
                  </p>
                  {filtering && documents ? (
                    <SecDocumentList
                      documents={documents}
                      filing={item}
                      company={company}
                      selection={selection}
                    />
                  ) : item.is_selectable_for_discovery ? (
                    <SecDocuments
                      documents={documents}
                      onLoaded={(list) => remember(item.accession_number, list)}
                      filing={item}
                      company={company}
                      selection={selection}
                    />
                  ) : (
                    <p className="text-xs text-warning">{copy.missing}</p>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
