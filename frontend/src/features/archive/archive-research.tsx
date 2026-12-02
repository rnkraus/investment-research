"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";

import {
  apiClient,
  type ArchiveSearchMode,
  type CompanySummary,
  type DocumentCatalogEntry,
  type DocumentCategory,
  type DocumentListCursor,
  type DocumentListFilters,
  type LexicalSearchStrategy,
  type SourceAttributionChoice,
} from "@/lib/api/client";

import { ArchivePassageSearch } from "./archive-passage-search";
import { formatSourceAttribution } from "./source-attribution";

import { archiveCopy } from "./copy";
import { CompanyFilter } from "./company-filter";
import { DocumentCategoryEditor } from "./document-category";
import { DocumentCompanyEditor } from "./document-company-editor";
import { DocumentDeletionPanel } from "./document-deletion-panel";
import { DocumentListFilterControls } from "./document-list-filters";
import { DocumentSourceAttributionEditor } from "./document-source-attribution-editor";
import { DEFAULT_KEYWORD_STRATEGY } from "./keyword-strategy-select";
import {
  DOCUMENT_SELECTION_LIMIT,
  EMPTY_DOCUMENT_SELECTION,
  getResearchDocumentIds,
  getDeletionDocumentIds,
  isDocumentSelectable,
  resetDocumentSelection,
  toggleDocumentSelection,
  type DocumentSelection,
} from "./document-selection";
import { ResearchWorkflow } from "./research-workflow";
import { SourceAttributionFilter } from "./source-attribution-filter";
import {
  PublicationDateFilter,
  type PublicationDates,
} from "./publication-date-filter";

function displayDate(value: string | null | undefined): string {
  // Keep publication, capture, and availability distinct; never infer missing dates.
  return value == null
    ? archiveCopy.catalog.unknownDate
    : new Date(value).toISOString().slice(0, 10);
}

export function ArchiveResearch({
  refreshKey,
}: {
  readonly refreshKey: string;
}) {
  const scopeName = useId();
  const documentListId = useId();
  const [isListVisible, setIsListVisible] = useState(true);
  const [company, setCompany] = useState<CompanySummary | null>(null);
  const [archiveSearchMode, setArchiveSearchMode] =
    useState<ArchiveSearchMode>("keyword");
  const [archiveKeywordStrategy, setArchiveKeywordStrategy] =
    useState<LexicalSearchStrategy>(DEFAULT_KEYWORD_STRATEGY);
  const companyId = company?.company_id;
  const [publicationDates, setPublicationDates] = useState<PublicationDates>(
    {},
  );
  const [sourceAttribution, setSourceAttribution] =
    useState<SourceAttributionChoice | null>(null);
  const filters = useMemo(
    () => ({
      ...publicationDates,
      company_id: companyId,
      source_attribution: sourceAttribution?.value,
      source_attribution_kind: sourceAttribution?.kind,
    }),
    [publicationDates, companyId, sourceAttribution],
  );
  const hasPublicationFilter =
    filters.published_from != null || filters.published_to != null;
  const [listFilters, setListFilters] = useState<DocumentListFilters>({});
  const catalogFilters = useMemo(
    () => ({ ...filters, ...listFilters }),
    [filters, listFilters],
  );
  const hasListFilter =
    listFilters.document_type != null ||
    listFilters.media_type != null ||
    listFilters.processing_state != null;
  const [companyDocumentId, setCompanyDocumentId] = useState<string | null>(
    null,
  );
  const [documents, setDocuments] = useState<readonly DocumentCatalogEntry[]>(
    [],
  );
  const [cursor, setCursor] = useState<DocumentListCursor | null>();
  const [selection, setSelection] = useState<DocumentSelection>(
    EMPTY_DOCUMENT_SELECTION,
  );
  const [refreshCount, setRefreshCount] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [isResearching, setIsResearching] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [answerResetKey, setAnswerResetKey] = useState(0);
  const [failed, setFailed] = useState(false);
  const [selectionWasReset, setSelectionWasReset] = useState(false);
  const request = useRef<AbortController | null>(null);

  function selectCompany(nextCompany: CompanySummary | null) {
    setSelection(EMPTY_DOCUMENT_SELECTION);
    setCompany(nextCompany);
  }

  function toggleDocumentList() {
    setIsListVisible(!isListVisible);
    if (isListVisible && window.matchMedia("(width < 64rem)").matches) {
      window.requestAnimationFrame(() => {
        document.getElementById("research-heading")?.scrollIntoView();
      });
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    request.current?.abort();
    request.current = controller;

    async function loadFirstPage() {
      setIsLoading(true);
      setFailed(false);
      setDocuments([]);
      setCompanyDocumentId(null);
      setCursor(undefined);
      setSelectionWasReset(true);
      setSelection(resetDocumentSelection);
      try {
        const page = await apiClient.listDocuments(
          undefined,
          controller.signal,
          catalogFilters,
        );
        if (!controller.signal.aborted) {
          setDocuments(page.items);
          setCursor(page.next_cursor);
        }
      } catch {
        if (!controller.signal.aborted) {
          setFailed(true);
        }
      } finally {
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      }
    }

    void loadFirstPage();
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [refreshKey, refreshCount, catalogFilters]);

  async function loadMore() {
    if (cursor == null || isLoading) {
      return;
    }
    const controller = new AbortController();
    request.current?.abort();
    request.current = controller;
    setIsLoading(true);
    setFailed(false);
    try {
      const page = await apiClient.listDocuments(
        cursor,
        controller.signal,
        catalogFilters,
      );
      if (!controller.signal.aborted) {
        setDocuments((current) => {
          const merged = new Map(
            current.map((item) => [item.document_id, item]),
          );
          for (const item of page.items) {
            merged.set(item.document_id, item);
          }
          return [...merged.values()];
        });
        setCursor(page.next_cursor);
      }
    } catch {
      if (!controller.signal.aborted) {
        setFailed(true);
      }
    } finally {
      if (!controller.signal.aborted) {
        setIsLoading(false);
      }
    }
  }

  const documentIds = getResearchDocumentIds(selection);
  const deletionDocumentIds = getDeletionDocumentIds(selection);
  const researchDocumentIds =
    isDeleting || (selection.scope === "SELECTED" && (isLoading || failed))
      ? undefined
      : documentIds;

  return (
    <div className="space-y-4">
      <button
        type="button"
        aria-expanded={isListVisible}
        aria-controls={documentListId}
        disabled={isDeleting}
        onClick={toggleDocumentList}
        className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-semibold text-slate-700 hover:border-teal-600 focus-visible:outline-2 focus-visible:outline-teal-700 disabled:opacity-50"
      >
        {isListVisible
          ? archiveCopy.catalog.hideDocuments
          : archiveCopy.catalog.showDocuments}
      </button>
      <div
        className={`grid items-start gap-5 ${isListVisible ? "lg:grid-cols-[20rem_minmax(0,1fr)]" : "grid-cols-1"}`}
      >
        <aside
          id={documentListId}
          hidden={!isListVisible}
          className="min-w-0 lg:sticky lg:top-6"
        >
          <section
            aria-labelledby="catalog-heading"
            className="rounded-2xl border border-slate-200 bg-white p-4"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2
                  id="catalog-heading"
                  className="text-base font-semibold tracking-tight text-slate-950"
                >
                  {archiveCopy.catalog.heading}
                </h2>
                <p className="mt-2 text-xs leading-5 text-slate-600">
                  {archiveCopy.catalog.description}
                </p>
              </div>
              <button
                type="button"
                disabled={isLoading || isResearching || isDeleting}
                onClick={() => setRefreshCount((current) => current + 1)}
                className="shrink-0 rounded-lg border border-slate-300 px-2 py-1.5 text-xs font-semibold text-slate-700 hover:border-teal-600 focus-visible:outline-2 focus-visible:outline-teal-700 disabled:opacity-50"
              >
                {archiveCopy.catalog.refresh}
              </button>
            </div>

            <DocumentListFilterControls
              filters={listFilters}
              disabled={isResearching || isDeleting}
              onChange={(nextFilters) => {
                setSelection(resetDocumentSelection);
                setListFilters(nextFilters);
              }}
            />
            <DocumentDeletionPanel
              documents={
                deletionDocumentIds === undefined ? [] : selection.documents
              }
              disabled={isLoading || failed || isResearching}
              onBusyChange={setIsDeleting}
              onArchiveChanged={() => {
                setSelection(resetDocumentSelection);
                setAnswerResetKey((current) => current + 1);
                setRefreshCount((current) => current + 1);
              }}
            />

            <fieldset disabled={isResearching || isDeleting}>
              <legend className="sr-only">{archiveCopy.catalog.heading}</legend>

              <div className="mt-4 max-h-[60dvh] overflow-y-auto overscroll-contain">
                <ul className="divide-y divide-slate-200">
                  {documents.map((document) => {
                    const selected = selection.documents.some(
                      (item) => item.document_id === document.document_id,
                    );
                    const selectable = isDocumentSelectable(document);
                    const attribution = formatSourceAttribution(document);
                    const categoryLabels = archiveCopy.documentCategory.labels;
                    const categoryLabel = Object.hasOwn(
                      categoryLabels,
                      document.document_type,
                    )
                      ? categoryLabels[
                          document.document_type as DocumentCategory
                        ]
                      : document.document_type;
                    const editingCompanies =
                      companyDocumentId === document.document_id;
                    const companyPanelId = `${documentListId}-companies-${document.document_id}`;
                    const label = `${archiveCopy.catalog.selectDocument}: ${document.title}`;
                    return (
                      <li
                        key={document.document_id}
                        className="flex items-start gap-2 py-4"
                      >
                        <input
                          type="checkbox"
                          id={`${documentListId}-${document.document_id}`}
                          aria-label={label}
                          checked={selected && selection.scope === "SELECTED"}
                          disabled={
                            isLoading ||
                            !selectable ||
                            (!selected &&
                              selection.documents.length >=
                                DOCUMENT_SELECTION_LIMIT)
                          }
                          onChange={() => {
                            setSelection((current) =>
                              toggleDocumentSelection(current, document),
                            );
                            setSelectionWasReset(false);
                          }}
                          className="mt-1 size-4 shrink-0 accent-teal-700"
                        />
                        <div className="min-w-0 flex-1">
                          <h3 className="text-sm font-semibold break-words text-slate-900">
                            <label
                              htmlFor={`${documentListId}-${document.document_id}`}
                              className={
                                selectable ? "cursor-pointer" : undefined
                              }
                            >
                              {document.title}
                            </label>
                          </h3>
                          {attribution && (
                            <p className="mt-2 break-words text-xs text-slate-600">
                              {attribution}
                            </p>
                          )}
                          <p className="mt-2 text-xs text-slate-600">
                            {categoryLabel} · {archiveCopy.catalog.published}:{" "}
                            {displayDate(document.published_at)}
                          </p>
                          <p
                            className={`mt-2 text-xs font-semibold ${document.processing?.state === "SEARCHABLE" ? "text-emerald-700" : "text-slate-600"}`}
                          >
                            {document.processing === null
                              ? archiveCopy.catalog.notProcessed
                              : archiveCopy.catalog.statuses[
                                  document.processing.state
                                ]}
                          </p>
                          <a
                            href={`/documents/${document.document_id}/versions/${document.document_version_id}`}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="mt-2 inline-block text-xs font-semibold text-teal-700 underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-teal-700"
                            aria-label={`${archiveCopy.catalog.openOriginal}: ${document.title}`}
                          >
                            {archiveCopy.catalog.openOriginal}
                          </a>
                          <details className="mt-2 text-xs text-slate-500">
                            <summary className="cursor-pointer focus-visible:outline-2 focus-visible:outline-teal-700">
                              {archiveCopy.catalog.metadataDetails}
                            </summary>
                            <p className="mt-2 text-xs text-slate-600">
                              {document.media_type === "application/pdf"
                                ? "PDF"
                                : "Text"}{" "}
                              · {document.language} ·{" "}
                              {document.byte_size.toLocaleString("en-US")} bytes
                            </p>
                            <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600">
                              {(
                                [
                                  [
                                    archiveCopy.catalog.captured,
                                    document.captured_at,
                                  ],
                                  [
                                    archiveCopy.catalog.available,
                                    document.available_at,
                                  ],
                                ] as const
                              ).map(([name, value]) => (
                                <div key={name} className="flex gap-1">
                                  <dt>{name}:</dt>
                                  <dd>{displayDate(value)}</dd>
                                </div>
                              ))}
                            </dl>
                            <DocumentCategoryEditor
                              document={document}
                              onSaved={({ document_id, document_type }) => {
                                if (listFilters.document_type != null) {
                                  setRefreshCount((current) => current + 1);
                                  return;
                                }
                                setDocuments((current) =>
                                  current.map((entry) =>
                                    entry.document_id === document_id
                                      ? { ...entry, document_type }
                                      : entry,
                                  ),
                                );
                              }}
                            />
                          </details>
                          <DocumentSourceAttributionEditor
                            key={document.document_version_id}
                            document={document}
                            onSaved={({
                              document_id,
                              document_version_id,
                              author_name,
                              username,
                            }) => {
                              if (sourceAttribution !== null) {
                                setRefreshCount((current) => current + 1);
                                return;
                              }
                              setDocuments((current) =>
                                current.map((entry) =>
                                  entry.document_id === document_id &&
                                  entry.document_version_id ===
                                    document_version_id
                                    ? { ...entry, author_name, username }
                                    : entry,
                                ),
                              );
                            }}
                          />
                          <button
                            type="button"
                            aria-expanded={editingCompanies}
                            aria-controls={
                              editingCompanies ? companyPanelId : undefined
                            }
                            aria-label={`${editingCompanies ? "Close" : "Edit"} companies for ${document.title}`}
                            className="mt-2 text-xs font-semibold text-teal-700 underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-teal-700"
                            onClick={() =>
                              setCompanyDocumentId(
                                editingCompanies ? null : document.document_id,
                              )
                            }
                          >
                            {editingCompanies
                              ? "Close companies"
                              : "Edit companies"}
                          </button>
                          {editingCompanies && (
                            <DocumentCompanyEditor
                              documentId={document.document_id}
                              documentTitle={document.title}
                              panelId={companyPanelId}
                              onAssignmentsSaved={
                                companyId === undefined
                                  ? undefined
                                  : (companies) => {
                                      if (
                                        !companies.some(
                                          (item) =>
                                            item.company_id === companyId,
                                        )
                                      ) {
                                        setRefreshCount(
                                          (current) => current + 1,
                                        );
                                      }
                                    }
                              }
                            />
                          )}
                          {document.processing?.state === "FAILED" &&
                          document.processing.error_summary ? (
                            <p className="mt-1 text-xs text-rose-700">
                              {document.processing.error_summary}
                            </p>
                          ) : null}
                        </div>
                      </li>
                    );
                  })}
                </ul>
                {cursor != null ? (
                  <button
                    type="button"
                    disabled={isLoading}
                    onClick={() => void loadMore()}
                    className="mt-4 rounded-xl border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-700 focus-visible:outline-2 focus-visible:outline-teal-700 disabled:opacity-50"
                  >
                    {archiveCopy.catalog.loadMore}
                  </button>
                ) : null}
              </div>
            </fieldset>

            <div aria-live="polite" className="mt-3 text-sm text-slate-600">
              {isLoading ? (
                <p role="status">{archiveCopy.catalog.loading}</p>
              ) : null}
              {failed ? (
                <p role="alert" className="text-rose-700">
                  {archiveCopy.catalog.unavailable}
                </p>
              ) : null}
              {!isLoading && !failed && documents.length === 0 ? (
                <p>
                  {companyId !== undefined ||
                  hasPublicationFilter ||
                  sourceAttribution !== null ||
                  hasListFilter
                    ? "No saved documents match the current filters."
                    : archiveCopy.catalog.empty}
                </p>
              ) : null}
              {selection.documents.length >= DOCUMENT_SELECTION_LIMIT ? (
                <p className="mt-2">{archiveCopy.catalog.selectionLimit}</p>
              ) : null}
            </div>
            <details className="mt-4 text-xs text-slate-500">
              <summary className="cursor-pointer font-semibold focus-visible:outline-2 focus-visible:outline-teal-700">
                {archiveCopy.catalog.selectionHelp}
              </summary>
              <p className="mt-2 leading-5">
                {archiveCopy.catalog.selectionHint}
              </p>
            </details>
          </section>
        </aside>
        <div className="min-w-0 rounded-2xl border border-slate-200 bg-white p-5 sm:p-7">
          <fieldset
            disabled={isResearching || isDeleting}
            className="border-b border-slate-200 pb-5"
          >
            <legend className="text-xs font-semibold tracking-wide text-slate-500 uppercase">
              {archiveCopy.research.scopeLegend}
            </legend>
            <div className="mt-2 flex flex-wrap items-center gap-4 text-sm text-slate-700">
              {(["ALL", "SELECTED"] as const).map((scope) => (
                <label
                  key={scope}
                  className="inline-flex cursor-pointer items-center gap-2"
                >
                  <input
                    type="radio"
                    name={scopeName}
                    checked={selection.scope === scope}
                    onChange={() => {
                      setSelection((current) => ({
                        scope,
                        documents: scope === "ALL" ? [] : current.documents,
                      }));
                      setSelectionWasReset(false);
                    }}
                    className="accent-teal-700"
                  />
                  {scope === "ALL"
                    ? hasPublicationFilter
                      ? "All documents matching the filters"
                      : companyId === undefined
                        ? archiveCopy.research.archiveScope
                        : "All documents for this company"
                    : archiveCopy.research.documentScope}
                </label>
              ))}
              <button
                type="button"
                disabled={selection.documents.length === 0}
                onClick={() => {
                  setSelection(resetDocumentSelection);
                  setSelectionWasReset(false);
                }}
                className="text-xs font-semibold text-teal-800 underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-teal-700 disabled:text-slate-400"
              >
                {archiveCopy.catalog.clearSelection}
              </button>
            </div>
            <div
              aria-live="polite"
              className="mt-2 text-xs leading-5 text-slate-600"
            >
              {selection.scope === "SELECTED" ? (
                <p>
                  {archiveCopy.catalog.selected}: {selection.documents.length}.{" "}
                  {documentIds === undefined
                    ? archiveCopy.catalog.selectionRequired
                    : ""}
                </p>
              ) : null}
              {selectionWasReset && selection.scope === "SELECTED" ? (
                <p>{archiveCopy.catalog.selectionReset}</p>
              ) : null}
            </div>
          </fieldset>
          <div className="space-y-4 border-b border-slate-200 py-4">
            <CompanyFilter
              company={company}
              disabled={isResearching || isDeleting}
              onChange={selectCompany}
            />
            <PublicationDateFilter
              applied={publicationDates}
              disabled={isResearching || isDeleting}
              onApply={(dates) => {
                setSelection(EMPTY_DOCUMENT_SELECTION);
                setPublicationDates(dates);
              }}
            />
            <SourceAttributionFilter
              selected={sourceAttribution}
              disabled={isResearching || isDeleting}
              onChange={(attribution) => {
                setSelection(EMPTY_DOCUMENT_SELECTION);
                setSourceAttribution(attribution);
              }}
            />
          </div>
          <details className="border-b border-slate-200 py-4">
            <summary className="cursor-pointer text-sm font-semibold text-slate-900 focus-visible:outline-2 focus-visible:outline-teal-700">
              Search archive
            </summary>
            <ArchivePassageSearch
              key={`${JSON.stringify(filters)}:${answerResetKey}`}
              filters={filters}
              mode={archiveSearchMode}
              onModeChange={setArchiveSearchMode}
              lexicalStrategy={archiveKeywordStrategy}
              onLexicalStrategyChange={setArchiveKeywordStrategy}
              disabled={isResearching || isDeleting}
              onSelectCompany={selectCompany}
            />
          </details>
          <ResearchWorkflow
            key={answerResetKey}
            documents={documents}
            documentIds={researchDocumentIds}
            filters={filters}
            onBusyChange={setIsResearching}
          />
        </div>
      </div>
    </div>
  );
}
