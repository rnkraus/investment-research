"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";

import {
  apiClient,
  ApiRequestError,
  ApiTransportError,
  type ArchiveFilters,
  type ArchiveSearchMode,
  type ArchiveSearchResult,
  type CompanySummary,
  type LexicalSearchStrategy,
} from "@/lib/api/client";

import { KeywordStrategySelect } from "./keyword-strategy-select";
import { formatPublicationDate } from "./publication-date";

import { FILTER_LIMIT } from "./archive-filters";

type SearchState =
  | { readonly status: "LOADING" }
  | { readonly status: "ERROR"; readonly message: string }
  | {
      readonly status: "RESULTS";
      readonly query: string;
      readonly result: ArchiveSearchResult;
    };

function searchErrorMessage(error: unknown, mode: ArchiveSearchMode): string {
  if (error instanceof ApiTransportError) return error.message;
  if (mode !== "keyword" && error instanceof ApiRequestError) {
    if (error.status === 429) {
      return "The workspace provider budget is exhausted. Keyword search is still available.";
    }
    if (error.status === 503) {
      return mode === "hybrid"
        ? "Hybrid search is unavailable. Keyword search is still available."
        : "Semantic search is unavailable. Keyword search is still available.";
    }
  }
  return "Archive search failed. Try again.";
}

export function ArchivePassageSearch({
  filters,
  mode,
  onModeChange,
  lexicalStrategy,
  onLexicalStrategyChange,
  disabled,
  onSelectCompany,
}: {
  readonly filters: ArchiveFilters;
  readonly mode: ArchiveSearchMode;
  readonly onModeChange: (mode: ArchiveSearchMode) => void;
  readonly lexicalStrategy: LexicalSearchStrategy;
  readonly onLexicalStrategyChange: (strategy: LexicalSearchStrategy) => void;
  readonly disabled: boolean;
  readonly onSelectCompany: (company: CompanySummary) => void;
}) {
  const selectedIds = filters.company_id
    ? [filters.company_id]
    : (filters.company_ids ?? []);
  const queryId = useId();
  const modeId = useId();
  const request = useRef<AbortController | null>(null);
  const [query, setQuery] = useState("");
  const [state, setState] = useState<SearchState>();
  const loading = state?.status === "LOADING";
  const paidSearch = mode !== "keyword";
  const result = state?.status === "RESULTS" ? state.result : undefined;

  useEffect(() => () => request.current?.abort(), []);

  async function search() {
    const term = query.trim();
    if (!term || loading || disabled) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "LOADING" });
    try {
      const result = await apiClient.searchArchive(
        {
          ...filters,
          query: term,
          mode,
          lexical_strategy: mode === "semantic" ? undefined : lexicalStrategy,
        },
        controller.signal,
      );
      if (!controller.signal.aborted)
        setState({ status: "RESULTS", query: term, result });
    } catch (error) {
      if (!controller.signal.aborted)
        setState({ status: "ERROR", message: searchErrorMessage(error, mode) });
    }
  }

  return (
    <div className="mt-3 space-y-3">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          void search();
        }}
      >
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={modeId} className="text-sm font-semibold text-muted">
            Search mode
          </label>
          <select
            id={modeId}
            value={mode}
            disabled={disabled || loading}
            onChange={(event) => {
              onModeChange(
                event.target.value === "semantic" ||
                  event.target.value === "hybrid"
                  ? event.target.value
                  : "keyword",
              );
              setState(undefined);
            }}
            className="rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm"
          >
            <option value="keyword">Keyword</option>
            <option value="semantic">Semantic</option>
            <option value="hybrid">Hybrid</option>
          </select>
        </div>
        {mode !== "semantic" && (
          <KeywordStrategySelect
            value={lexicalStrategy}
            onChange={(strategy) => {
              onLexicalStrategyChange(strategy);
              setState(undefined);
            }}
            disabled={disabled || loading}
          />
        )}
        <p className="text-sm text-muted">
          {mode === "hybrid"
            ? "Combine keyword and semantic matches in one ranked list. Submitting sends the query to the configured embedding provider and uses the workspace budget."
            : paidSearch
              ? "Describe the passage you want to find. Submitting sends the query to the configured embedding provider and uses the workspace budget."
              : "Search by ticker, document title, or keywords. Use quotation marks to find a phrase in the text."}{" "}
          The selected company and publication dates narrow the matches.
        </p>
        <label htmlFor={queryId} className="text-sm font-semibold text-muted">
          {paidSearch ? "Describe the passage" : "Ticker, title, or keywords"}
        </label>
        <div className="mt-1 flex flex-wrap gap-2">
          <input
            id={queryId}
            type="search"
            value={query}
            maxLength={300}
            disabled={disabled}
            onChange={(event) => setQuery(event.target.value)}
            className="min-w-40 flex-1 rounded-lg border border-line-strong px-3 py-2 text-sm"
          />
          <button
            type="submit"
            disabled={disabled || loading || !query.trim()}
            className="rounded-lg border border-line-strong px-3 py-2 text-sm font-semibold text-accent hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
          >
            Find matches
          </button>
        </div>
      </form>
      {loading && (
        <p role="status" className="text-sm">
          Searching the archive…
        </p>
      )}
      {state?.status === "ERROR" && (
        <p role="alert" className="text-sm text-danger">
          {state.message}
        </p>
      )}
      {state?.status === "RESULTS" && result && (
        <section aria-label="Archive search results" className="space-y-3">
          <p role="status" className="text-sm text-muted">
            {result.companies.length ||
            result.documents.length ||
            result.items.length
              ? `Matches for “${state.query}”.`
              : `No matches for “${state.query}”.`}
          </p>
          {result.companies.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-ink">Companies</h3>
              <ul className="space-y-2">
                {result.companies.map((company) => (
                  <li
                    key={company.company_id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-line p-3 text-sm"
                  >
                    <span>
                      {company.name}
                      {company.ticker ? ` (${company.ticker})` : ""}
                    </span>
                    <button
                      type="button"
                      disabled={
                        disabled ||
                        selectedIds.length >= FILTER_LIMIT ||
                        selectedIds.includes(company.company_id)
                      }
                      onClick={() => onSelectCompany(company)}
                      aria-label={
                        selectedIds.includes(company.company_id)
                          ? undefined
                          : `Use as company filter for ${company.name}`
                      }
                      className="font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
                    >
                      {selectedIds.includes(company.company_id)
                        ? "Company selected"
                        : "Use as company filter"}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {result.documents.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-ink">Documents</h3>
              <ul className="space-y-2">
                {result.documents.map((document) => {
                  const date = formatPublicationDate(document.published_at);
                  return (
                    <li
                      key={document.document_id}
                      className="rounded-xl border border-line p-3"
                    >
                      <Link
                        href={`/documents/${document.document_id}/versions/${document.document_version_id}`}
                        className="text-sm font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
                      >
                        {document.title}
                      </Link>
                      {date && (
                        <p className="mt-1 text-xs text-muted">
                          Published {date}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
          {result.items.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-ink">
                {mode === "hybrid"
                  ? "Hybrid passages"
                  : paidSearch
                    ? "Semantic passages"
                    : "Text passages"}
              </h3>
              {result.has_more && (
                <p className="text-xs text-muted">
                  Refine the search to narrow the passage matches.
                </p>
              )}
              <ol className="space-y-3">
                {result.items.map((hit) => {
                  const original = `/documents/${hit.document_id}/versions/${hit.document_version_id}`;
                  const page = hit.page_number;
                  const location =
                    page === null ? "Pasted text" : `Page ${page}`;
                  const date = formatPublicationDate(hit.published_at);
                  return (
                    <li
                      key={hit.chunk_id}
                      className="rounded-xl border border-line p-3"
                    >
                      <h4 className="text-sm font-semibold text-ink">
                        {hit.title}
                      </h4>
                      <p className="mt-1 text-xs text-muted">
                        {location}
                        {date ? ` · Published ${date}` : ""}
                      </p>
                      <p className="mt-2 text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
                        {hit.passage}
                      </p>
                      <Link
                        href={
                          page === null ? original : `${original}?page=${page}`
                        }
                        className="mt-2 inline-block text-sm font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
                      >
                        Open original
                      </Link>
                    </li>
                  );
                })}
              </ol>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
