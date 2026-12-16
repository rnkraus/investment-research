"use client";

import {
  type ReactNode,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";

import {
  apiClient,
  type ArchiveSearchMode,
  type CompanySummary,
  type DocumentCatalogEntry,
  type DocumentListCursor,
  type DocumentListFilters,
  type LexicalSearchStrategy,
  type SourceAttributionChoice,
} from "@/lib/api/client";

import { ArchivePassageSearch } from "./archive-passage-search";

import { archiveCopy } from "./copy";
import { CompanyFilter } from "./company-filter";
import { DocumentCatalogRow } from "./document-catalog-row";
import { DocumentDeletionPanel } from "./document-deletion-panel";
import { DocumentListFilterControls } from "./document-list-filters";
import { groupCatalogDocuments, OTHER_DOCUMENT_GROUP } from "./document-groups";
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

import { ArchiveSidebarTabs } from "./archive-sidebar-tabs";
import { WorkspaceSidebar } from "./workspace-sidebar";

export function ArchiveResearch({
  header,
  newDocument,
  importPanel,
  isImportOpen,
  footer,
  refreshKey,
}: {
  readonly header: ReactNode;
  readonly newDocument: ReactNode;
  readonly importPanel: ReactNode;
  readonly isImportOpen: boolean;
  readonly footer: ReactNode;
  readonly refreshKey: string;
}) {
  const scopeName = useId();
  const [filtersVisible, setFiltersVisible] = useState(true);
  const [isListVisible, setIsListVisible] = useState(true);
  const [workspaceView, setWorkspaceView] = useState<"research" | "search">(
    "research",
  );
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
  const [companyRowKey, setCompanyRowKey] = useState<string | null>(null);
  const [documents, setDocuments] = useState<readonly DocumentCatalogEntry[]>(
    [],
  );
  const [cursor, setCursor] = useState<DocumentListCursor | null>();
  const [selection, setSelection] = useState<DocumentSelection>(
    EMPTY_DOCUMENT_SELECTION,
  );
  const [focus, setFocus] = useState<readonly DocumentCatalogEntry[]>([]);
  const [refreshCount, setRefreshCount] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [isResearching, setIsResearching] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [answerResetKey, setAnswerResetKey] = useState(0);
  const [updatedTitle, setUpdatedTitle] = useState<string>();
  const [failed, setFailed] = useState(false);
  const [selectionWasReset, setSelectionWasReset] = useState(false);
  const request = useRef<AbortController | null>(null);

  function updateDocument(
    document: DocumentCatalogEntry,
    values: Partial<
      Pick<
        DocumentCatalogEntry,
        "author_name" | "username" | "companies" | "document_type"
      >
    >,
  ) {
    setDocuments((current) =>
      current.map((entry) =>
        entry.document_id === document.document_id &&
        entry.document_version_id === document.document_version_id
          ? { ...entry, ...values }
          : entry,
      ),
    );
  }

  function updateCompanyMetadata(updated: CompanySummary) {
    setCompany((current) =>
      current?.company_id === updated.company_id ? updated : current,
    );
    setDocuments((current) =>
      current.map((entry) =>
        entry.companies?.some(
          (assigned) => assigned.company_id === updated.company_id,
        )
          ? {
              ...entry,
              companies: entry.companies.map((assigned) =>
                assigned.company_id === updated.company_id ? updated : assigned,
              ),
            }
          : entry,
      ),
    );
  }

  function selectCompany(nextCompany: CompanySummary | null) {
    setSelection(EMPTY_DOCUMENT_SELECTION);
    setCompany(nextCompany);
  }

  useEffect(() => {
    const controller = new AbortController();
    request.current?.abort();
    request.current = controller;

    async function loadFirstPage() {
      setIsLoading(true);
      setFailed(false);
      setDocuments([]);
      setCompanyRowKey(null);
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
  const focusIds = focus.map((item) => item.document_id);
  const focusConflict = focus.some(
    (item) =>
      !documents.some(
        (doc) =>
          doc.document_id === item.document_id &&
          doc.document_version_id === item.document_version_id &&
          doc.processing?.state === "SEARCHABLE",
      ) ||
      (selection.scope === "SELECTED" &&
        !documentIds?.includes(item.document_id)),
  );
  const researchDocumentIds =
    focusConflict || (focus.length > 0 && (isLoading || failed))
      ? undefined
      : isDeleting || (selection.scope === "SELECTED" && (isLoading || failed))
        ? undefined
        : documentIds;

  return (
    <div className="relative flex min-h-0 flex-1 overflow-hidden">
      <WorkspaceSidebar
        side="left"
        expanded={isListVisible}
        disabled={isDeleting}
        onToggle={() => setIsListVisible((current) => !current)}
      >
        {header}
        <ArchiveSidebarTabs>
          {newDocument}
          <section
            aria-labelledby="catalog-heading"
            data-testid="documents-scroll"
            className="min-h-0 overflow-y-auto overscroll-contain px-4 pb-5 flex-1"
          >
            <div className="flex items-start justify-between gap-3">
              <h2
                id="catalog-heading"
                className="text-base font-semibold tracking-tight text-ink"
              >
                {archiveCopy.catalog.heading}
              </h2>
              <button
                type="button"
                disabled={isLoading || isResearching || isDeleting}
                onClick={() => setRefreshCount((current) => current + 1)}
                className="shrink-0 rounded-lg border border-line-strong px-2 py-1.5 text-xs font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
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

              <div className="mt-4">
                <div className="space-y-2">
                  {groupCatalogDocuments(documents).map((group) => (
                    <details
                      className="group/documents rounded-xl border border-line bg-canvas"
                      key={group.key}
                      open={group.key === OTHER_DOCUMENT_GROUP}
                    >
                      <summary className="flex cursor-pointer list-none items-start gap-2 rounded-xl px-3 py-2.5 text-sm font-semibold text-ink hover:bg-surface-raised focus-visible:outline-2 focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
                        <span
                          aria-hidden="true"
                          className="shrink-0 text-accent transition-transform group-open/documents:rotate-90"
                        >
                          ›
                        </span>
                        <span className="min-w-0 wrap-anywhere">
                          {group.label}
                        </span>
                      </summary>
                      <ul className="divide-y divide-line border-t border-line px-3">
                        {group.documents.map((document) => {
                          const rowKey = `${group.key}:${document.document_id}`;
                          const selected = selection.documents.some(
                            (item) => item.document_id === document.document_id,
                          );
                          return (
                            <DocumentCatalogRow
                              document={document}
                              focused={focusIds.includes(document.document_id)}
                              focusDisabled={
                                isLoading ||
                                document.processing?.state !== "SEARCHABLE" ||
                                (!focusIds.includes(document.document_id) &&
                                  (focus.length >= 3 ||
                                    (selection.scope === "SELECTED" &&
                                      !selected)))
                              }
                              onFocusToggle={
                                workspaceView === "research"
                                  ? () =>
                                      setFocus((prev) =>
                                        prev.some(
                                          (item) =>
                                            item.document_id ===
                                            document.document_id,
                                        )
                                          ? prev.filter(
                                              (item) =>
                                                item.document_id !==
                                                document.document_id,
                                            )
                                          : prev.length < 3
                                            ? [...prev, document]
                                            : prev,
                                      )
                                  : undefined
                              }
                              editingCompanies={companyRowKey === rowKey}
                              key={document.document_id}
                              selected={
                                selected && selection.scope === "SELECTED"
                              }
                              selectionDisabled={
                                isLoading ||
                                !isDocumentSelectable(document) ||
                                (!selected &&
                                  selection.documents.length >=
                                    DOCUMENT_SELECTION_LIMIT)
                              }
                              onSelect={() => {
                                setSelection((current) =>
                                  toggleDocumentSelection(current, document),
                                );
                                setSelectionWasReset(false);
                              }}
                              onToggleCompanies={() =>
                                setCompanyRowKey(
                                  companyRowKey === rowKey ? null : rowKey,
                                )
                              }
                              onCategorySaved={(documentType) => {
                                if (listFilters.document_type != null) {
                                  setRefreshCount((current) => current + 1);
                                } else {
                                  updateDocument(document, {
                                    document_type: documentType,
                                  });
                                }
                              }}
                              onAttributionSaved={({
                                author_name,
                                username,
                              }) => {
                                if (sourceAttribution !== null) {
                                  setRefreshCount((current) => current + 1);
                                } else {
                                  updateDocument(document, {
                                    author_name,
                                    username,
                                  });
                                }
                                setUpdatedTitle(document.title);
                              }}
                              onAssignmentsSaved={(companies) => {
                                if (
                                  companyId !== undefined &&
                                  !companies.some(
                                    (assigned) =>
                                      assigned.company_id === companyId,
                                  )
                                ) {
                                  setRefreshCount((current) => current + 1);
                                } else {
                                  updateDocument(document, { companies });
                                }
                                setUpdatedTitle(document.title);
                              }}
                              onCompanyUpdated={updateCompanyMetadata}
                            />
                          );
                        })}
                      </ul>
                    </details>
                  ))}
                </div>
                {cursor != null ? (
                  <button
                    type="button"
                    disabled={isLoading}
                    onClick={() => void loadMore()}
                    className="mt-4 rounded-xl border border-line-strong px-4 py-2 text-sm font-semibold text-muted focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50"
                  >
                    {archiveCopy.catalog.loadMore}
                  </button>
                ) : null}
              </div>
            </fieldset>

            <div aria-live="polite" className="mt-3 text-sm text-muted">
              {updatedTitle && !isLoading && (
                <p className="wrap-anywhere text-success">
                  {archiveCopy.catalog.documentUpdated} {updatedTitle}
                </p>
              )}
              {isLoading ? (
                <p role="status">{archiveCopy.catalog.loading}</p>
              ) : null}
              {failed ? (
                <p role="alert" className="text-danger">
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
            <details className="mt-4 text-xs text-subtle">
              <summary className="cursor-pointer font-semibold focus-visible:outline-2 focus-visible:outline-accent">
                {archiveCopy.catalog.selectionHelp}
              </summary>
              <p className="mt-2 leading-5">
                {archiveCopy.catalog.selectionHint}
              </p>
            </details>
          </section>
        </ArchiveSidebarTabs>
      </WorkspaceSidebar>
      <div
        className="flex min-h-0 min-w-0 flex-col flex-1"
        id="workspace-content"
        tabIndex={-1}
      >
        <div
          className={`min-h-0 flex-1 max-lg:pt-14 ${isImportOpen ? "flex flex-col" : "hidden"} ${!isListVisible || !filtersVisible ? "pt-12" : ""}`}
        >
          {importPanel}
        </div>
        <div
          hidden={isImportOpen}
          className="flex min-h-0 flex-1 flex-col hidden:hidden"
        >
          <div
            aria-label={archiveCopy.workspace.viewsLabel}
            className="flex shrink-0 justify-center gap-1 py-3 max-lg:px-12 max-lg:[&_button]:px-2 max-lg:[&_button]:text-xs"
            role="group"
          >
            {(["research", "search"] as const).map((view) => (
              <button
                aria-pressed={workspaceView === view}
                className="rounded-lg px-3 py-2 text-sm font-semibold text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent aria-pressed:bg-surface-raised aria-pressed:text-accent"
                key={view}
                onClick={() => setWorkspaceView(view)}
                type="button"
              >
                {archiveCopy.workspace.views[view]}
              </button>
            ))}
          </div>
          <section
            aria-labelledby="search-heading"
            hidden={workspaceView !== "search" || isDeleting}
            className="min-h-0 overflow-y-auto overscroll-contain p-6"
          >
            <h2
              className="text-2xl font-semibold tracking-tight text-ink"
              id="search-heading"
            >
              {archiveCopy.workspace.views.search}
            </h2>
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
          </section>
          <div className="min-h-0 flex-1" hidden={workspaceView !== "research"}>
            <ResearchWorkflow
              key={answerResetKey}
              documents={documents}
              documentIds={researchDocumentIds}
              focusDocumentIds={focusIds}
              filters={filters}
              onBusyChange={setIsResearching}
            />
          </div>
        </div>
      </div>
      <WorkspaceSidebar
        side="right"
        expanded={filtersVisible}
        onToggle={() => setFiltersVisible((current) => !current)}
      >
        <h2 className="flex min-h-16 items-center pl-14 font-semibold">
          Filters
        </h2>
        <div
          data-testid="filters-scroll"
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-6"
        >
          <fieldset
            disabled={isResearching || isDeleting}
            className="border-b border-line pb-3"
            hidden={workspaceView !== "research"}
          >
            <legend className="text-xs font-semibold tracking-wide text-subtle uppercase">
              {archiveCopy.research.scopeLegend}
            </legend>
            <div className="mt-2 flex flex-wrap items-center gap-4 text-sm text-muted">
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
                    className="accent-accent"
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
                className="text-xs font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent disabled:text-subtle"
              >
                {archiveCopy.catalog.clearSelection}
              </button>
            </div>
            <div
              aria-live="polite"
              className="mt-2 text-xs leading-5 text-muted"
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
            <div className="mt-3 text-xs text-muted">
              <strong>
                {archiveCopy.focus.focus} · {focus.length}/3
              </strong>{" "}
              {archiveCopy.focus.hint}
              {focus.length > 0 && (
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  {focus.map((item) => (
                    <button
                      type="button"
                      className="max-w-full truncate rounded-lg border border-line px-2 py-1 text-ink"
                      key={item.document_id}
                      aria-label={archiveCopy.focus.remove + ": " + item.title}
                      onClick={() =>
                        setFocus((prev) =>
                          prev.filter(
                            (doc) => doc.document_id !== item.document_id,
                          ),
                        )
                      }
                    >
                      {item.title} ×
                    </button>
                  ))}
                  <button
                    type="button"
                    className="text-accent underline"
                    onClick={() => setFocus([])}
                  >
                    {archiveCopy.focus.clear}
                  </button>
                </div>
              )}
              {focusConflict && !isLoading && (
                <p role="alert" className="mt-2 text-warning">
                  {archiveCopy.focus.conflict}
                </p>
              )}
            </div>
          </fieldset>
          <div className="grid grid-cols-1 gap-5 py-5">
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
          {footer}
        </div>
      </WorkspaceSidebar>
    </div>
  );
}
