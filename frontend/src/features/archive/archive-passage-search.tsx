"use client";

import { archiveCopy } from "./copy";
import { ArchiveMatches } from "./archive-matches";
import { ComposerTool, SearchSettingsTool } from "./composer-tools";
import { useEffect, useId, useRef, useState } from "react";

import {
  apiClient,
  ApiRequestError,
  ApiTransportError,
  type ArchiveFilters,
  type ArchiveSearchMode,
  type ArchiveSearchResult,
  type DocumentCatalogEntry,
  type CompanySummary,
  type LexicalSearchStrategy,
} from "@/lib/api/client";

import {
  DEFAULT_KEYWORD_STRATEGY,
  KeywordStrategySelect,
} from "./keyword-strategy-select";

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

interface SearchProps {
  readonly documents: readonly DocumentCatalogEntry[];
  readonly filters: ArchiveFilters;
  readonly mode: ArchiveSearchMode;
  readonly onModeChange: (mode: ArchiveSearchMode) => void;
  readonly lexicalStrategy: LexicalSearchStrategy;
  readonly onLexicalStrategyChange: (strategy: LexicalSearchStrategy) => void;
  readonly disabled: boolean;
  readonly onSelectCompany: (company: CompanySummary) => void;
}

// Changing filters invalidates pending requests and results but keeps the typed query.
export function ArchivePassageSearch(props: SearchProps) {
  const [query, setQuery] = useState("");
  return (
    <SearchPanel
      key={JSON.stringify(props.filters)}
      {...props}
      query={query}
      setQuery={setQuery}
    />
  );
}

function SearchPanel({
  documents,
  filters,
  mode,
  onModeChange,
  lexicalStrategy,
  onLexicalStrategyChange,
  disabled,
  onSelectCompany,
  query,
  setQuery,
}: SearchProps & { query: string; setQuery: (value: string) => void }) {
  const queryId = useId();
  const budgetId = useId();
  const request = useRef<AbortController | null>(null);
  const [state, setState] = useState<SearchState>();
  const loading = state?.status === "LOADING";
  const paidSearch = mode !== "keyword";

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
    <div className="mx-auto flex h-full min-h-0 w-full max-w-[50rem] flex-col">
      <div className={state ? "shrink-0 pt-2 pb-4" : "my-auto py-5"}>
        <h2
          id="search-heading"
          className={
            state
              ? "sr-only"
              : "text-center text-2xl font-semibold tracking-tight text-ink"
          }
        >
          {archiveCopy.workspace.views.search}
        </h2>
        {!state && (
          <p className="mt-2 mb-7 text-center text-sm leading-6 text-subtle">
            Find companies, documents and passages.
          </p>
        )}
        <form
          className="@container rounded-2xl border border-line-strong bg-surface px-4 py-3 shadow-lg focus-within:border-accent-deep"
          onSubmit={(event) => {
            event.preventDefault();
            void search();
          }}
        >
          <div className="flex items-center gap-3">
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              aria-hidden="true"
              className="shrink-0 text-subtle"
            >
              <circle cx="10.5" cy="10.5" r="7" />
              <path d="m16 16 5 5" />
            </svg>
            <label htmlFor={queryId} className="sr-only">
              {paidSearch
                ? "Describe the passage"
                : "Ticker, title, or keywords"}
            </label>
            <input
              id={queryId}
              type="search"
              autoComplete="off"
              maxLength={300}
              value={query}
              disabled={disabled}
              placeholder={
                mode === "keyword"
                  ? "Search by ticker, title, or keywords…"
                  : mode === "hybrid"
                    ? "Search by keywords and meaning…"
                    : "Describe the passage you want to find…"
              }
              aria-describedby={paidSearch ? budgetId : undefined}
              onChange={(event) => setQuery(event.target.value)}
              className="min-h-8 min-w-0 flex-1 bg-transparent text-base text-ink outline-none placeholder:text-subtle"
            />
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1 border-t border-line pt-2">
            <div className="relative">
              <select
                aria-label="Search mode"
                value={mode}
                disabled={disabled || loading}
                onChange={(event) => {
                  const next = event.target.value;
                  onModeChange(
                    next === "semantic" || next === "hybrid" ? next : "keyword",
                  );
                  setState(undefined);
                }}
                className="h-9 cursor-pointer appearance-none rounded-lg bg-surface-raised pr-8 pl-3 text-xs font-medium text-ink hover:text-accent focus-visible:outline-2 focus-visible:outline-accent"
              >
                <option value="keyword">Keyword</option>
                <option value="semantic">Semantic</option>
                <option value="hybrid">Hybrid</option>
              </select>
              <svg
                className="pointer-events-none absolute top-3 right-2.5 text-muted"
                width="12"
                height="12"
                viewBox="0 0 12 12"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                aria-hidden="true"
              >
                <path d="m2 4 4 4 4-4" />
              </svg>
            </div>
            {mode !== "semantic" && (
              <SearchSettingsTool
                custom={lexicalStrategy !== DEFAULT_KEYWORD_STRATEGY}
              >
                <KeywordStrategySelect
                  value={lexicalStrategy}
                  disabled={disabled || loading}
                  onChange={(strategy) => {
                    onLexicalStrategyChange(strategy);
                    setState(undefined);
                  }}
                />
              </SearchSettingsTool>
            )}
            <ComposerTool
              iconOnly
              name="About archive search"
              highlight={false}
              icon={
                <>
                  <circle cx="12" cy="12" r="9" />
                  <path d="M12 11v5m0-9v.5" />
                </>
              }
            >
              <dl className="space-y-3 text-xs leading-5 text-muted">
                <div>
                  <dt className="font-semibold text-ink">Keyword</dt>
                  <dd>
                    Find tickers, titles and words. Use quotes for an exact
                    phrase.
                  </dd>
                </div>
                <div>
                  <dt className="font-semibold text-ink">Semantic</dt>
                  <dd>Find passages with a similar meaning.</dd>
                </div>
                <div>
                  <dt className="font-semibold text-ink">Hybrid</dt>
                  <dd>
                    Combine keyword and semantic matches in one ranked list.
                  </dd>
                </div>
              </dl>
            </ComposerTool>
            <button
              type="submit"
              disabled={disabled || loading || !query.trim()}
              aria-label="Find matches"
              title="Find matches"
              className="ml-auto inline-flex size-9 shrink-0 items-center justify-center rounded-full bg-accent-solid text-on-accent transition hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:bg-disabled"
            >
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                {loading ? (
                  <circle
                    cx="12"
                    cy="12"
                    r="9"
                    strokeDasharray="38 19"
                    className="origin-center motion-safe:animate-spin"
                  />
                ) : (
                  <path d="M4 12h16m-7-7 7 7-7 7" />
                )}
              </svg>
            </button>
          </div>
        </form>
        {paidSearch && (
          <p id={budgetId} className="mt-2 px-2 text-xs leading-5 text-muted">
            Searching sends your query to the embedding provider and uses the
            workspace budget.
          </p>
        )}
      </div>
      {loading && (
        <p role="status" className="py-4 text-center text-sm text-muted">
          Searching the archive…
        </p>
      )}
      {state?.status === "ERROR" && (
        <p
          role="alert"
          className="rounded-xl border border-danger-line bg-danger-tint p-4 text-sm text-danger"
        >
          {state.message}
        </p>
      )}
      {state?.status === "RESULTS" && (
        <ArchiveMatches
          result={state.result}
          query={state.query}
          mode={mode}
          documents={documents}
          filters={filters}
          disabled={disabled}
          onSelectCompany={onSelectCompany}
        />
      )}
    </div>
  );
}
