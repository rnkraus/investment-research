"use client";

import {
  type ReactNode,
  useEffect,
  useEffectEvent,
  useId,
  useMemo,
  useReducer,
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

import { useConversations } from "./use-conversations";
import { documentToolbarButton, inactiveSelection } from "./document-toolbar";
import { ConversationList } from "./conversation-list";
import {
  acceptsRestoredDocument,
  archiveScopeReducer,
  archiveScopeView,
  initialArchiveScope,
  scopeForImportRefresh,
} from "./archive-scope";
import { ArchivePassageSearch } from "./archive-passage-search";

import { archiveCopy } from "./copy";
import { selectionFilters } from "./archive-filters";
import { CompanyFilter } from "./company-filter";
import { OriginalViewer } from "./original-viewer";
import { DocumentInfo } from "./document-info";
import { ScopeDocuments } from "./scope-documents";
import { ContextChips, type ContextChip } from "./context-chips";
import { PdfBatchUpdates } from "./pdf-batch-updates";
import { BulkCompanyEditor } from "./bulk-company-editor";
import { DocumentCatalogRow } from "./document-catalog-row";
import {
  CompanyDetailsDialog,
  RenameDocumentDialog,
  UnusedCompaniesDialog,
} from "./sidebar-dialogs";
import { RowMenu } from "./row-menu";
import { DocumentDeletionPanel } from "./document-deletion-panel";
import {
  DocumentListFilterControls,
  ProcessingStatusFilter,
} from "./document-list-filters";
import { groupCatalogDocuments } from "./document-groups";
import { DEFAULT_KEYWORD_STRATEGY } from "./keyword-strategy-select";
import {
  DOCUMENT_SELECTION_LIMIT,
  isDocumentSelectable,
  isArchiveOnly,
  documentGroupState,
} from "./document-selection";
import { ResearchWorkflow } from "./research-workflow";
import { SourceAttributionFilter } from "./source-attribution-filter";
import { PublicationDateFilter } from "./publication-date-filter";

import { ArchiveSidebarTabs } from "./archive-sidebar-tabs";
import { WorkspaceSidebar } from "./workspace-sidebar";

export function ArchiveResearch({
  header,
  newDocument,
  importPanel,
  isImportOpen,
  closeImport,
  footer,
  refreshKey,
}: {
  readonly header: ReactNode;
  readonly newDocument: ReactNode;
  readonly importPanel: ReactNode;
  readonly closeImport: () => void;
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
  const [scopeState, dispatch] = useReducer(
    archiveScopeReducer,
    initialArchiveScope,
  );
  const {
    companies,
    attributions,
    publicationDates,
    listFilters,
    selection,
    focus,
    scopeWarning,
    notice,
  } = scopeState;
  const [archiveSearchMode, setArchiveSearchMode] =
    useState<ArchiveSearchMode>("keyword");
  const [archiveKeywordStrategy, setArchiveKeywordStrategy] =
    useState<LexicalSearchStrategy>(DEFAULT_KEYWORD_STRATEGY);
  // Renaming a company must not reset a restored document selection.
  const companyKey = companies.map((item) => item.company_id).join(",");
  const filters = useMemo(
    () => ({
      ...publicationDates,
      ...selectionFilters(
        companyKey ? companyKey.split(",") : [],
        attributions,
      ),
    }),
    [publicationDates, companyKey, attributions],
  );
  const hasPublicationFilter =
    filters.published_from != null || filters.published_to != null;
  const catalogFilters = useMemo(
    () => ({ ...filters, ...listFilters }),
    [filters, listFilters],
  );
  function changeListFilters(nextFilters: DocumentListFilters) {
    dispatch({ type: "list", filters: nextFilters });
  }
  const hasListFilter =
    listFilters.document_type != null ||
    listFilters.media_type != null ||
    listFilters.processing_state != null ||
    listFilters.version_status != null;
  const [companyEdit, setCompanyEdit] = useState<CompanySummary>();
  const [showUnused, setShowUnused] = useState(false);
  const [renaming, setRenaming] = useState<DocumentCatalogEntry>();
  const [panel, setPanel] = useState<{
    id: string;
    version: string;
    action: "edit" | "original";
  } | null>(null);
  const [pageData, setPageData] = useState<{
    filters: typeof catalogFilters;
    htmlEnabled: boolean;
    documents: readonly DocumentCatalogEntry[];
    cursor?: DocumentListCursor | null;
    others?: readonly DocumentCatalogEntry[];
    otherCursor?: DocumentListCursor | null;
    otherFailed?: boolean;
  }>();
  // Never apply a new filter's checkmarks to the previous request's rows.
  const currentPage =
    pageData?.filters === catalogFilters ? pageData : undefined;
  // Status changes update the loaded row in place. Keep the open version available
  // for inspection even after it leaves the filtered research and selection scope.
  const isOpenVersion = (doc: DocumentCatalogEntry) =>
    doc.document_id === panel?.id && doc.document_version_id === panel.version;
  const currentDoc =
    currentPage?.documents.find(isOpenVersion) ??
    currentPage?.others?.find(isOpenVersion);
  const statusFilter = listFilters.processing_state;
  const { documents, others, outsideStatusFilter } = useMemo(() => {
    const rows = currentPage?.documents ?? [];
    const others = currentPage?.others;
    if (statusFilter == null)
      return { documents: rows, others, outsideStatusFilter: false };
    const matchesStatus = (doc: DocumentCatalogEntry) =>
      (doc.processing?.state ?? "NO_STATUS") === statusFilter;
    return {
      documents: rows.filter(matchesStatus),
      others: others?.filter(matchesStatus),
      outsideStatusFilter: currentDoc && !matchesStatus(currentDoc),
    };
  }, [currentPage, currentDoc, statusFilter]);
  const cursor = currentPage?.cursor;
  function updateRows(
    transform: (
      rows: readonly DocumentCatalogEntry[],
    ) => readonly DocumentCatalogEntry[],
  ) {
    setPageData(
      (current) =>
        current && {
          ...current,
          documents: transform(current.documents),
          others: current.others && transform(current.others),
        },
    );
  }
  const {
    filterSelection,
    displayedSelection,
    selectedIds,
    hideUnselected,
    includeOthers,
    inScopeIds,
    visibleDocuments: matches,
    canPaginate,
    documentIds,
    focusConflict,
    canAddFocus,
    focusIds,
    deletionDocuments,
  } = archiveScopeView(scopeState, documents, others);
  const visibleDocuments =
    currentDoc && outsideStatusFilter ? [...matches, currentDoc] : matches;
  // Finish the filtered result first so membership always comes from the API.
  const loadingOthers = !!currentPage && !cursor && includeOthers;
  const moreOthers = loadingOthers && currentPage.otherCursor !== null;
  const groups = groupCatalogDocuments(visibleDocuments, companies, [
    ...documents,
    ...(others ?? []),
    ...(currentDoc && outsideStatusFilter ? [currentDoc] : []),
  ]);
  // Share the available width across rows, starting with five letters and one digit.
  const tickerAndCountWidth = groups.reduce(
    (width, group) =>
      Math.max(
        width,
        (group.ticker?.length ?? 0) + String(group.documents.length).length,
      ),
    6,
  );
  const companyTargets = documents.filter((doc) =>
    selectedIds.has(doc.document_id),
  );
  const showNextPage = (cursor && canPaginate) || moreOthers;
  const [refreshCount, setRefreshCount] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [isResearching, setIsResearching] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [answerResetKey, setAnswerResetKey] = useState(0);
  const [companyChanges, setCompanyChanges] = useState<number>();
  useEffect(() => {
    if (companyChanges === undefined) return;
    const timeout = setTimeout(() => setCompanyChanges(undefined), 6000);
    return () => clearTimeout(timeout);
  }, [companyChanges]);
  const [updatedTitle, setUpdatedTitle] = useState<string>();
  const [failed, setFailed] = useState(false);
  const listFailed = failed || (loadingOthers && currentPage.otherFailed);
  const request = useRef<AbortController | null>(null);
  const visitedPages = useRef(new Set<string>());
  const [selectingGroup, setSelectingGroup] = useState(false);
  const controlsLocked = isResearching || isDeleting || selectingGroup;
  const [loadingMore, setLoadingMore] = useState(false);

  const previousRefresh = useRef(refreshKey);
  const pendingRestore = useEffectEvent((fromImport: boolean) =>
    fromImport ? scopeForImportRefresh(scopeState) : scopeState.pending,
  );
  const [resetVersion, bumpReset] = useState(0);
  const [canLeaveStream, setCanLeaveStream] = useState(false);
  const chat = useConversations((detail) => {
    if (isImportOpen) closeImport();
    setPanel(null);
    setWorkspaceView("research");
    setIsResearching(false);
    setCanLeaveStream(false);
    setAnswerResetKey((n) => n + 1);
    const last = detail?.turns.at(-1);
    const context = last?.context;
    const saved =
      context?.restorable && context.filters.temporal_mode === "CURRENT"
        ? context.filters
        : undefined;
    dispatch({
      type: "chat",
      saved,
      createdAt: detail?.created_at ?? "",
      unavailable: !!last && !saved,
    });
    setIsLoading(true);
    setRefreshCount((n) => n + 1);
    window.document
      .querySelector<HTMLDialogElement>(
        'dialog[aria-label="Documents and chats"]:modal',
      )
      ?.close();
  });

  function updateDocument(
    document: DocumentCatalogEntry,
    values: Partial<
      Pick<
        DocumentCatalogEntry,
        | "title"
        | "sec_sidebar_title"
        | "author_name"
        | "username"
        | "companies"
        | "company_revision"
        | "document_type"
        | "processing"
        | "processing_versions"
      >
    >,
  ) {
    updateRows((current) =>
      current.map((entry) =>
        entry.document_id === document.document_id &&
        entry.document_version_id === document.document_version_id
          ? { ...entry, ...values }
          : entry,
      ),
    );
  }

  function updateCompanyMetadata(updated: CompanySummary) {
    dispatch({ type: "rename", company: updated });
    updateRows((current) =>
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

  function selectCompanies(next: readonly CompanySummary[]) {
    dispatch({ type: "companies", companies: next });
  }

  function selectAttributions(next: readonly SourceAttributionChoice[]) {
    dispatch({ type: "attributions", attributions: next });
  }

  useEffect(() => {
    const controller = new AbortController();
    const saved = pendingRestore(previousRefresh.current !== refreshKey);
    previousRefresh.current = refreshKey;
    request.current = controller;
    const visited = new Set<string>();
    visitedPages.current = visited;

    async function loadFirstPage() {
      setLoadingMore(false);
      setSelectingGroup(false);
      setIsLoading(true);
      setFailed(false);
      setPageData(undefined);
      setPanel(null);
      dispatch({ type: "refresh", saved });
      try {
        let page = await apiClient.listDocuments(
          undefined,
          controller.signal,
          catalogFilters,
        );
        const loaded = [...page.items];
        if (saved) {
          const required = new Set([
            ...saved.document_ids,
            ...(saved.focus_document_ids ?? []),
          ]);
          const collect = () => {
            for (const doc of page.items)
              if (acceptsRestoredDocument(saved, doc))
                required.delete(doc.document_id);
          };
          collect();
          while (
            required.size &&
            page.next_cursor &&
            !controller.signal.aborted
          ) {
            const nextKey = JSON.stringify(page.next_cursor);
            if (visited.has(nextKey)) throw new Error("Repeated archive page");
            visited.add(nextKey);
            page = await apiClient.listDocuments(
              page.next_cursor,
              controller.signal,
              catalogFilters,
            );
            loaded.push(...page.items);
            collect();
          }
          if (controller.signal.aborted) return;
        }
        if (!controller.signal.aborted) {
          if (
            page.next_cursor &&
            visited.has(JSON.stringify(page.next_cursor))
          ) {
            throw new Error("Repeated archive page");
          }
          if (saved) dispatch({ type: "loaded", saved, catalog: loaded });
          setPageData({
            filters: catalogFilters,
            htmlEnabled: page.html_filter_enabled === true,
            documents: loaded,
            cursor: page.next_cursor,
          });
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
    };
  }, [refreshKey, refreshCount, catalogFilters]);

  function changeCatalogSelection(
    target:
      | { groupKey: string; companyIds: ReadonlySet<string> }
      | { document: DocumentCatalogEntry },
    checked: boolean,
  ) {
    if (!checked && "groupKey" in target) {
      const active = companies.filter((item) =>
        target.companyIds.has(item.company_id),
      );
      if (active.length) {
        for (const company of active)
          dispatch({ type: "remove-company", companyId: company.company_id });
        return;
      }
    }
    function apply(all: readonly DocumentCatalogEntry[]) {
      const items =
        "document" in target
          ? [target.document]
          : groupCatalogDocuments(all, companies).find(
              (group) =>
                group.key === target.groupKey ||
                [...group.companyIds].some((id) => target.companyIds.has(id)),
            )?.documents;
      if (items) dispatch({ type: "check", items, checked, catalog: all });
    }
    if (cursor && (filterSelection || (checked && "groupKey" in target))) {
      void loadMore(apply);
    } else {
      apply(documents);
    }
  }

  async function loadMore(
    onComplete?: (all: readonly DocumentCatalogEntry[]) => void,
  ) {
    const controller = request.current;
    if (
      !controller ||
      controller.signal.aborted ||
      (!cursor && !moreOthers) ||
      isLoading ||
      loadingMore
    )
      return;
    const start = loadingOthers ? currentPage.otherCursor : cursor;
    const cursorKey = (value: DocumentListCursor | null | undefined) =>
      (loadingOthers ? "others:" : "") + JSON.stringify(value);
    const key = cursorKey(start);
    const visited = visitedPages.current;
    if (visited.has(key)) return;
    const pending = new Set<string>();
    const additions = new Map<string, DocumentCatalogEntry>();
    setLoadingMore(true);
    setSelectingGroup(onComplete !== undefined);
    setFailed(false);
    try {
      let next = start;
      do {
        const pageKey = cursorKey(next);
        pending.add(pageKey);
        visited.add(pageKey);
        const page = await apiClient.listDocuments(
          next ?? undefined,
          controller.signal,
          loadingOthers
            ? { ...publicationDates, ...listFilters }
            : catalogFilters,
        );
        if (controller.signal.aborted) return;
        next = page.next_cursor ?? null;
        if (next && visited.has(cursorKey(next))) {
          throw new Error("Repeated archive page");
        }
        for (const item of page.items) additions.set(item.document_id, item);
      } while (onComplete !== undefined && next);

      function merge(current: readonly DocumentCatalogEntry[]) {
        const merged = new Map(current.map((item) => [item.document_id, item]));
        for (const item of additions.values())
          merged.set(item.document_id, item);
        return [...merged.values()];
      }
      setPageData((current) => {
        if (!current || current.filters !== catalogFilters) return current;
        if (loadingOthers) {
          return {
            ...current,
            others: merge(current.others ?? []),
            otherCursor: next,
            otherFailed: false,
          };
        }
        return {
          ...current,
          documents: merge(current.documents),
          cursor: next,
        };
      });
      onComplete?.(merge(documents));
    } catch {
      if (!controller.signal.aborted) {
        for (const pageKey of pending) visited.delete(pageKey);
        if (loadingOthers) {
          setPageData(
            (current) => current && { ...current, otherFailed: true },
          );
        } else setFailed(true);
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoadingMore(false);
        setSelectingGroup(false);
      }
    }
  }

  const fetchNextPage = useEffectEvent(() => {
    if (!listFailed) void loadMore();
  });

  // Groups span non-adjacent pages. The bottom of the list may never enter
  // the viewport while a user is reading an expanded group near the top.
  useEffect(() => {
    if (showNextPage && !isLoading && !loadingMore && !listFailed) {
      fetchNextPage();
    }
  }, [
    showNextPage,
    currentPage?.otherCursor,
    isLoading,
    loadingMore,
    listFailed,
  ]);

  const researchDocumentIds =
    selectingGroup ||
    scopeState.pending ||
    scopeWarning ||
    chat.loading ||
    chat.writing ||
    (chat.active && (isLoading || failed)) ||
    focusConflict ||
    (focus.length > 0 && (isLoading || failed))
      ? undefined
      : isDeleting || (selection.scope === "SELECTED" && (isLoading || failed))
        ? undefined
        : documentIds;

  const isSelected = (doc: DocumentCatalogEntry) =>
    selectedIds.has(doc.document_id);
  const isFocused = (doc: DocumentCatalogEntry) =>
    focusIds.includes(doc.document_id);
  const selectionDisabled = (doc: DocumentCatalogEntry) =>
    isLoading ||
    !inScopeIds.has(doc.document_id) ||
    (filterSelection && (loadingMore || failed)) ||
    !isDocumentSelectable(doc) ||
    (!isSelected(doc) &&
      selection.documents.length >= DOCUMENT_SELECTION_LIMIT);
  const focusDisabled = (doc: DocumentCatalogEntry) =>
    isLoading ||
    (!isFocused(doc) &&
      (!inScopeIds.has(doc.document_id) || !canAddFocus(doc)));
  function toggleFocus(document: DocumentCatalogEntry) {
    dispatch({ type: "focus", document });
  }
  const chips: ContextChip[] = [];
  if (hasPublicationFilter)
    chips.push({
      key: "date",
      label:
        (publicationDates.published_from ?? "Any start") +
        " – " +
        (publicationDates.published_to ?? "any end"),
      remove: () => dispatch({ type: "dates", dates: {} }),
    });
  if (selection.scope === "SELECTED")
    chips.push({
      key: "selection",
      label: selection.documents.length + " selected",
      remove: () => dispatch({ type: "clear-selection" }),
    });
  for (const doc of focus)
    chips.push({
      key: doc.document_id,
      label: "Focus · " + doc.title,
      remove: () => toggleFocus(doc),
    });
  function resetContext() {
    dispatch({ type: "reset" });
  }
  return (
    <div className="relative flex min-h-0 flex-1 overflow-hidden">
      <WorkspaceSidebar
        side="left"
        expanded={isListVisible}
        disabled={isDeleting}
        onToggle={() => setIsListVisible((current) => !current)}
      >
        {header}
        <ArchiveSidebarTabs
          onChats={() => void chat.refresh()}
          chats={
            <ConversationList
              chat={chat}
              locked={
                selectingGroup ||
                isDeleting ||
                (isResearching && !canLeaveStream)
              }
            />
          }
        >
          {newDocument}
          <section
            aria-labelledby="catalog-heading"
            data-testid="documents-scroll"
            className="min-h-0 overflow-y-auto overscroll-contain scroll-pt-16 px-4 pb-5 flex-1"
          >
            <DocumentDeletionPanel
              documents={deletionDocuments}
              disabled={isLoading || failed || isResearching || selectingGroup}
              onBusyChange={setIsDeleting}
              onArchiveChanged={() => {
                // Purging opens a blank chat and reloads the catalog. Never widen
                // the deleted selection to an archive-wide search implicitly.
                chat.purge();
                dispatch({ type: "scope", scope: "SELECTED" });
              }}
              toolbar={(deleteButton) => (
                <div className="sticky top-0 z-20 grid grid-cols-[minmax(0,1fr)_auto_auto_auto_auto] items-center gap-x-1 bg-surface">
                  <h2
                    id="catalog-heading"
                    className="text-base font-semibold tracking-tight text-ink"
                  >
                    {archiveCopy.catalog.heading}
                  </h2>
                  <button
                    type="button"
                    disabled={isLoading || controlsLocked}
                    onClick={() => setRefreshCount((current) => current + 1)}
                    aria-label={archiveCopy.catalog.refresh}
                    title={archiveCopy.catalog.refresh}
                    className={documentToolbarButton}
                  >
                    <svg
                      aria-hidden="true"
                      width="17"
                      height="17"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.8"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <path d="M20 5v6h-6M20 11a8 8 0 1 0-1.6 6" />
                    </svg>
                  </button>
                  <PdfBatchUpdates
                    documents={companyTargets}
                    disabled={
                      controlsLocked ||
                      isLoading ||
                      loadingMore ||
                      listFailed ||
                      !!showNextPage
                    }
                    refresh={() => setRefreshCount((current) => current + 1)}
                  />
                  <BulkCompanyEditor
                    documents={companyTargets}
                    disabled={
                      controlsLocked ||
                      isLoading ||
                      loadingMore ||
                      listFailed ||
                      !!showNextPage
                    }
                    onSaved={(changed) => {
                      setUpdatedTitle(undefined);
                      setCompanyChanges(changed);
                      dispatch({
                        type: "refresh",
                        saved: scopeForImportRefresh(scopeState),
                      });
                      setRefreshCount((current) => current + 1);
                    }}
                  />
                  {deleteButton}

                  <div className="col-span-full mt-2 flex items-center gap-2 whitespace-nowrap text-xs leading-5">
                    <button
                      type="button"
                      disabled={
                        controlsLocked ||
                        displayedSelection.documents.length === 0
                      }
                      onClick={() => dispatch({ type: "clear-selection" })}
                      className={`font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent disabled:text-subtle disabled:no-underline disabled:cursor-not-allowed ${inactiveSelection}`}
                    >
                      {archiveCopy.catalog.clearSelection}
                    </button>
                    <label className="ml-auto flex cursor-pointer items-center gap-1.5 text-muted">
                      <input
                        type="checkbox"
                        className="size-4 accent-accent"
                        checked={hideUnselected}
                        onChange={(event) =>
                          dispatch({
                            type: "visibility",
                            hide: event.currentTarget.checked,
                          })
                        }
                      />
                      {archiveCopy.catalog.hideUnselected}
                    </label>
                  </div>
                </div>
              )}
            />
            <fieldset className="min-w-0 w-full" disabled={controlsLocked}>
              <legend className="sr-only">{archiveCopy.catalog.heading}</legend>

              {notice === "limit" &&
                selection.documents.length < DOCUMENT_SELECTION_LIMIT && (
                  <p role="alert" className="mt-2 text-sm text-muted">
                    {archiveCopy.catalog.selectionLimit}
                  </p>
                )}
              <div className="mt-4">
                <div className="space-y-2">
                  {groups.map((group) => {
                    const state = documentGroupState(
                      selectedIds,
                      group.documents.filter((doc) =>
                        inScopeIds.has(doc.document_id),
                      ),
                    );
                    return (
                      <div className="relative" key={group.key}>
                        <input
                          type="checkbox"
                          className="absolute left-2 top-1.5 z-10 size-4 cursor-pointer accent-accent disabled:cursor-not-allowed"
                          aria-label={`Select group: ${group.label}`}
                          checked={state.checked}
                          ref={(node) => {
                            if (node) node.indeterminate = state.partial;
                          }}
                          disabled={
                            isLoading ||
                            loadingMore ||
                            failed ||
                            (state.disabled && !cursor)
                          }
                          onChange={(event) => {
                            const checked = event.currentTarget.checked;
                            changeCatalogSelection(
                              {
                                groupKey: group.key,
                                companyIds: group.companyIds,
                              },
                              checked,
                            );
                          }}
                        />
                        <details className="group/documents">
                          <summary className="ml-7 flex cursor-pointer list-none items-start gap-2 rounded-lg pl-1 pr-10 py-1.5 text-xs font-semibold text-subtle hover:bg-surface-raised focus-visible:outline-2 focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
                            <span
                              aria-hidden="true"
                              className="shrink-0 text-accent transition-transform group-open/documents:rotate-90"
                            >
                              ›
                            </span>
                            <span
                              className="min-w-0 flex-1 truncate"
                              title={group.label}
                            >
                              {group.name}
                            </span>
                            <span
                              className="flex shrink-0 items-baseline gap-1 tabular-nums"
                              style={
                                group.ticker
                                  ? {
                                      minWidth: `calc(${tickerAndCountWidth} * max(1ch, 0.61em) + 0.25rem)`,
                                    }
                                  : undefined
                              }
                            >
                              {group.ticker && (
                                <span className="font-mono">
                                  {group.ticker}
                                </span>
                              )}
                              <span
                                aria-hidden="true"
                                className="ml-auto text-right"
                              >
                                {group.documents.length}
                              </span>
                            </span>
                          </summary>
                          <ul className="mt-1">
                            {group.documents.map((document) => {
                              return (
                                <DocumentCatalogRow
                                  ticker={group.ticker}
                                  key={document.document_id}
                                  document={document}
                                  active={currentDoc === document}
                                  selected={isSelected(document)}
                                  selectionDisabled={selectionDisabled(
                                    document,
                                  )}
                                  focused={isFocused(document)}
                                  focusDisabled={focusDisabled(document)}
                                  onSelect={() =>
                                    changeCatalogSelection(
                                      { document },
                                      !isSelected(document),
                                    )
                                  }
                                  onFocusToggle={
                                    workspaceView === "research"
                                      ? () => toggleFocus(document)
                                      : undefined
                                  }
                                  onRename={() => setRenaming(document)}
                                  onOpen={(action) => {
                                    if (isImportOpen) closeImport();
                                    setPanel({
                                      id: document.document_id,
                                      version: document.document_version_id,
                                      action,
                                    });
                                    window.document
                                      .querySelector<HTMLDialogElement>(
                                        'dialog[aria-label="Documents and chats"]:modal',
                                      )
                                      ?.close();
                                  }}
                                />
                              );
                            })}
                          </ul>
                        </details>
                        {group.companies.length > 0 && (
                          <div className="group absolute top-0 right-0 has-[details[open]]:z-30">
                            <RowMenu
                              label={`Actions for group ${group.label}`}
                              pinned
                              actions={group.companies.map((company) => ({
                                label:
                                  group.companies.length === 1
                                    ? "Edit company details"
                                    : `Edit ${company.name}`,
                                onSelect: () => setCompanyEdit(company),
                              }))}
                            />
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            </fieldset>

            <button
              type="button"
              className="mt-4 rounded px-2 text-xs text-subtle underline underline-offset-4 hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
              disabled={controlsLocked}
              onClick={() => setShowUnused(true)}
            >
              Unused companies
            </button>
            {showUnused && (
              <UnusedCompaniesDialog
                onDeleted={(id) => {
                  if (companies.some((item) => item.company_id === id))
                    selectCompanies(
                      companies.filter((item) => item.company_id !== id),
                    );
                }}
                onClose={() => setShowUnused(false)}
              />
            )}
            {companyEdit && (
              <CompanyDetailsDialog
                company={companyEdit}
                onSaved={updateCompanyMetadata}
                onClose={() => setCompanyEdit(undefined)}
              />
            )}
            {renaming && (
              <RenameDocumentDialog
                document={renaming}
                onRenamed={(title, restored) => {
                  // The list name of a filing comes from its metadata on the server.
                  if (restored && renaming.media_type === "text/html")
                    setRefreshCount((current) => current + 1);
                  else
                    updateDocument(renaming, {
                      title,
                      sec_sidebar_title: undefined,
                    });
                  setUpdatedTitle(title);
                }}
                onClose={() => setRenaming(undefined)}
              />
            )}
            <div aria-live="polite" className="mt-3 text-sm text-muted">
              {companyChanges !== undefined && !isLoading && (
                <p className="text-success">
                  Documents updated: {companyChanges}
                </p>
              )}
              {updatedTitle && !isLoading && (
                <p className="wrap-anywhere text-success">
                  {archiveCopy.catalog.documentUpdated} {updatedTitle}
                </p>
              )}
              {isLoading || loadingMore ? (
                <p role="status">{archiveCopy.catalog.loading}</p>
              ) : null}
              {listFailed ? (
                <p role="alert" className="text-danger">
                  {archiveCopy.catalog.unavailable}
                </p>
              ) : null}
              {listFailed && showNextPage && (
                <button
                  type="button"
                  className="mt-2 text-sm font-semibold text-accent underline"
                  onClick={() => void loadMore()}
                >
                  {archiveCopy.catalog.retryPage}
                </button>
              )}
              {!isLoading &&
              !loadingMore &&
              !listFailed &&
              !showNextPage &&
              visibleDocuments.length === 0 ? (
                <p>
                  {hideUnselected && documents.length > 0
                    ? archiveCopy.catalog.noSelection
                    : companies.length > 0 ||
                        hasPublicationFilter ||
                        attributions.length > 0 ||
                        hasListFilter
                      ? "No saved documents match the current filters."
                      : archiveCopy.catalog.empty}
                </p>
              ) : null}
              {selection.documents.length >= DOCUMENT_SELECTION_LIMIT ? (
                <p className="mt-2">{archiveCopy.catalog.selectionLimit}</p>
              ) : null}
            </div>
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
                aria-pressed={!currentDoc && workspaceView === view}
                className="rounded-lg px-3 py-2 text-sm font-semibold text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent aria-pressed:bg-surface-raised aria-pressed:text-accent"
                key={view}
                onClick={() => {
                  setPanel(null);
                  setWorkspaceView(view);
                }}
                type="button"
              >
                {archiveCopy.workspace.views[view]}
              </button>
            ))}
          </div>
          {currentDoc && !isDeleting && (
            <section
              key={
                currentDoc.document_id + ":" + currentDoc.document_version_id
              }
              className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-4"
            >
              <div className="mx-auto max-w-[50rem]">
                <header className="mb-3 flex items-start gap-3 pt-2">
                  <h2 className="min-w-0 flex-1 wrap-anywhere text-lg leading-snug font-semibold tracking-tight sm:text-xl">
                    {currentDoc.title}
                  </h2>
                  {currentDoc.original_url !== null && (
                    <button
                      className="min-h-8 text-sm text-accent"
                      type="button"
                      onClick={() =>
                        setPanel({
                          id: currentDoc.document_id,
                          version: currentDoc.document_version_id,
                          action:
                            panel?.action === "edit" ? "original" : "edit",
                        })
                      }
                    >
                      {panel?.action === "edit"
                        ? "Open original"
                        : "Edit document info"}
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label="Close document"
                    className="size-8 shrink-0 rounded-lg text-xl text-muted hover:bg-surface-raised hover:text-ink"
                    onClick={() => setPanel(null)}
                  >
                    ×
                  </button>
                </header>
                {panel?.action === "original" &&
                currentDoc.original_url !== null ? (
                  <OriginalViewer
                    embedded
                    documentId={currentDoc.document_id}
                    documentVersionId={currentDoc.document_version_id}
                  />
                ) : (
                  <DocumentInfo
                    document={currentDoc}
                    onProcessingChanged={(processing) =>
                      updateDocument(currentDoc, {
                        processing,
                        processing_versions: null,
                      })
                    }
                    onCategorySaved={(documentType) => {
                      if (listFilters.document_type != null) {
                        setRefreshCount((current) => current + 1);
                      } else {
                        updateDocument(currentDoc, {
                          document_type: documentType,
                        });
                      }
                    }}
                    onAttributionSaved={({ author_name, username }) => {
                      if (attributions.length > 0) {
                        setRefreshCount((current) => current + 1);
                      } else {
                        updateDocument(currentDoc, {
                          author_name,
                          username,
                        });
                      }
                      setUpdatedTitle(currentDoc.title);
                    }}
                    onAssignmentsSaved={(assignments, company_revision) => {
                      if (
                        companies.length > 0 &&
                        !assignments.some((assigned) =>
                          companies.some(
                            (item) => item.company_id === assigned.company_id,
                          ),
                        )
                      ) {
                        setRefreshCount((current) => current + 1);
                      } else {
                        updateDocument(currentDoc, {
                          companies: assignments,
                          company_revision,
                        });
                      }
                      setUpdatedTitle(currentDoc.title);
                    }}
                    onCompanyUpdated={updateCompanyMetadata}
                  />
                )}
              </div>
            </section>
          )}
          <section
            aria-labelledby="search-heading"
            hidden={!!currentDoc || workspaceView !== "search" || isDeleting}
            className="min-h-0 flex-1 px-4 pb-4"
          >
            <ArchivePassageSearch
              key={answerResetKey}
              documents={documents}
              filters={filters}
              mode={archiveSearchMode}
              onModeChange={setArchiveSearchMode}
              lexicalStrategy={archiveKeywordStrategy}
              onLexicalStrategyChange={setArchiveKeywordStrategy}
              disabled={controlsLocked}
              onSelectCompany={(item) => selectCompanies([...companies, item])}
            />
          </section>
          <div
            className="min-h-0 flex-1"
            hidden={!!currentDoc || workspaceView !== "research"}
          >
            <ResearchWorkflow
              contextChips={
                <ContextChips
                  chips={chips}
                  disabled={controlsLocked}
                  reset={() => {
                    resetContext();
                    bumpReset((v) => v + 1);
                  }}
                />
              }
              chat={chat}
              onAdmission={setCanLeaveStream}
              resetVersion={resetVersion}
              resetFilters={resetContext}
              scopeWarning={scopeWarning}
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
            disabled={controlsLocked}
            className="min-w-0 border-b border-line pb-5"
            hidden={workspaceView !== "research"}
          >
            <legend className="float-left mb-1 w-full text-xs font-semibold tracking-wide text-subtle uppercase">
              {archiveCopy.research.scopeLegend}
            </legend>
            <div className="clear-both flex flex-wrap items-center gap-4 text-sm text-muted">
              {(["ALL", "SELECTED"] as const).map((scope) => (
                <label
                  key={scope}
                  className="inline-flex cursor-pointer items-center gap-2"
                >
                  <input
                    type="radio"
                    name={scopeName}
                    checked={selection.scope === scope}
                    onChange={() => dispatch({ type: "scope", scope })}
                    className="accent-accent"
                  />
                  {scope === "ALL"
                    ? hasPublicationFilter || attributions.length > 0
                      ? "All documents matching the filters"
                      : companies.length === 0
                        ? archiveCopy.research.archiveScope
                        : companies.length === 1
                          ? "All documents for this company"
                          : "All documents for these companies"
                    : archiveCopy.research.documentScope}
                </label>
              ))}
            </div>
            {selection.scope === "SELECTED" && (
              <div
                aria-live="polite"
                className="mt-2 text-xs leading-5 text-muted"
              >
                {selection.documents.length > 0 && (
                  <details>
                    <summary className="cursor-pointer rounded font-medium text-accent focus-visible:outline-2 focus-visible:outline-accent">
                      {archiveCopy.catalog.selected}:{" "}
                      {selection.documents.length}.
                    </summary>
                    <ScopeDocuments documents={selection.documents} />
                  </details>
                )}
                {notice === "reset" ? (
                  <p>{archiveCopy.catalog.selectionReset}</p>
                ) : selection.documents.some(isArchiveOnly) ? (
                  <p>{archiveCopy.catalog.htmlSelection}</p>
                ) : documentIds === undefined ? (
                  <p>{archiveCopy.catalog.selectionRequired}</p>
                ) : null}
              </div>
            )}
          </fieldset>
          <div className="grid grid-cols-1 gap-4 py-5">
            <DocumentListFilterControls
              filters={listFilters}
              htmlEnabled={!!currentPage?.htmlEnabled}
              disabled={controlsLocked}
              onChange={changeListFilters}
            />
            <CompanyFilter
              companies={companies}
              disabled={controlsLocked}
              onChange={selectCompanies}
            />
            <SourceAttributionFilter
              selected={attributions}
              disabled={controlsLocked}
              onChange={selectAttributions}
            />
            <PublicationDateFilter
              key={JSON.stringify(publicationDates)}
              applied={publicationDates}
              disabled={controlsLocked}
              onApply={(dates) => dispatch({ type: "dates", dates })}
            />
          </div>
          {workspaceView === "research" && focus.length > 0 && (
            <section
              aria-label="Focus documents"
              className="min-w-0 border-t border-line pt-5 pb-3"
            >
              <h3 className="text-xs font-semibold tracking-wide text-subtle uppercase">
                Focus documents
              </h3>
              <ScopeDocuments documents={focus} />
              {focusConflict && !isLoading && (
                <p role="alert" className="mt-2 text-xs text-warning">
                  {archiveCopy.focus.conflict}
                </p>
              )}
            </section>
          )}
          <ProcessingStatusFilter
            filters={listFilters}
            disabled={controlsLocked}
            onChange={changeListFilters}
          />
          {footer}
        </div>
      </WorkspaceSidebar>
    </div>
  );
}
