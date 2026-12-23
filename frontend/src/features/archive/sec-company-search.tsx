"use client";

import { useEffect, useRef, useState } from "react";
import { apiClient, type SecSchema } from "@/lib/api/client";
import { archiveCopy } from "./copy";
import {
  appendPage,
  defaultFilters,
  filingQuery,
  searchError,
  type Company,
  type Filters,
  type Page,
} from "./sec-discovery";
import { SecFilings } from "./sec-filings";
import type { DocumentSelection } from "./sec-selection";

const copy = archiveCopy.sec;

export function Issuer({ company }: { readonly company: Company }) {
  return (
    <span className="block min-w-0 text-left">
      <span className="block break-words text-sm font-semibold text-ink">
        {company.name}
      </span>
      <span className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
        {company.listings.map(({ ticker, exchange }) => (
          <span key={JSON.stringify([ticker, exchange])}>
            <strong className="text-accent">{ticker}</strong>
            {exchange && " · " + exchange}
          </span>
        ))}
        <span className="font-mono">CIK {company.cik}</span>
      </span>
    </span>
  );
}

export function SecCompanySearch({
  selection,
}: {
  readonly selection: DocumentSelection;
}) {
  const [term, setTerm] = useState("");
  const [companies, setCompanies] =
    useState<SecSchema["SecArchiveCompanies"]>();
  const [issuer, setIssuer] = useState<Company>();
  const [filters, setFilters] = useState<Filters>(defaultFilters);
  const [page, setPage] = useState<Page>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ReturnType<typeof searchError>>();
  const active = useRef<AbortController | null>(null);
  const lookup = useRef<HTMLInputElement>(null);

  useEffect(() => () => active.current?.abort(), []);

  // The issuer list and filing list are mutually exclusive. Invalidate the
  // current request even when an edit does not start another search.
  function cancel() {
    active.current?.abort();
    active.current = null;
    setLoading(false);
    setError(undefined);
  }

  async function run<T>(
    load: (signal: AbortSignal) => Promise<T>,
    accept: (value: T) => void,
  ) {
    cancel();
    const controller = new AbortController();
    active.current = controller;
    setLoading(true);
    try {
      const result = await load(controller.signal);
      if (!controller.signal.aborted) accept(result);
    } catch (reason) {
      if (!controller.signal.aborted) setError(searchError(reason));
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (!controller.signal.aborted) setLoading(false);
      }
    }
  }

  function filings(company: Company, criteria: Filters, previous?: Page) {
    if (!previous) setPage(undefined);
    void run(
      (signal) =>
        apiClient.sec.searchFilings(
          filingQuery(company.cik, criteria, previous),
          signal,
        ),
      (result) => {
        const merged = appendPage(previous, result);
        if (!merged) setError("expired");
        else setPage(merged);
      },
    );
  }

  return (
    <div className="mt-4 border-t border-line pt-4">
      <form
        hidden={!!issuer}
        onSubmit={(event) => {
          event.preventDefault();
          if (!term.trim() || loading || issuer) return;
          setCompanies(undefined);
          void run(
            (signal) =>
              apiClient.sec.searchCompanies(
                { term: term.trim(), limit: 20 },
                signal,
              ),
            setCompanies,
          );
        }}
      >
        <label
          className="block text-sm font-semibold text-ink"
          htmlFor="sec-company-search"
        >
          {copy.company}
        </label>
        <div className="mt-2 flex flex-wrap gap-2">
          <input
            id="sec-company-search"
            ref={lookup}
            type="search"
            autoComplete="off"
            maxLength={200}
            className="min-w-40 flex-1 rounded-xl border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-subtle focus-visible:outline-2 focus-visible:outline-accent"
            placeholder={copy.placeholder}
            value={term}
            onChange={(event) => {
              cancel();
              setCompanies(undefined);
              setTerm(event.target.value);
            }}
          />
          <button
            type="submit"
            disabled={!term.trim() || loading}
            className="rounded-xl bg-accent-solid px-4 py-2 text-sm font-semibold text-on-accent hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:bg-disabled"
          >
            {copy.search}
          </button>
        </div>
      </form>
      {issuer ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <Issuer company={issuer} />
            <button
              type="button"
              className="text-sm font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-accent"
              onClick={() => {
                cancel();
                setIssuer(undefined);
                setPage(undefined);
                setFilters(defaultFilters);
                requestAnimationFrame(() => lookup.current?.focus());
              }}
            >
              {copy.change}
            </button>
          </div>
          <SecFilings
            company={issuer}
            selection={selection}
            filters={filters}
            page={page}
            loading={loading}
            error={error}
            onChange={(next) => {
              cancel();
              setPage(undefined);
              setFilters(next);
            }}
            onSearch={(previous) => filings(issuer, filters, previous)}
          />
        </>
      ) : (
        <>
          <div role="status" className="mt-3 text-sm text-muted">
            {loading && copy.finding}
            {error && <p className="text-danger">{copy[error]}</p>}
            {companies &&
              (companies.items.length ? copy.choose : copy.noCompanies)}
            {companies && companies.total > companies.items.length && (
              <p>{copy.narrow}</p>
            )}
          </div>
          {companies && companies.items.length > 0 && (
            <ul className="mt-2 divide-y divide-line">
              {companies.items.map((company) => (
                <li key={company.cik}>
                  <button
                    type="button"
                    className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-3 hover:bg-surface-raised focus-visible:outline-2 focus-visible:outline-accent"
                    onClick={() => {
                      setIssuer(company);
                      filings(company, defaultFilters);
                    }}
                  >
                    <Issuer company={company} />
                    <span aria-hidden="true" className="text-lg text-accent">
                      ›
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
