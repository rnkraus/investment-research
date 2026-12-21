import type {
  ArchiveFilters,
  CompanySummary,
  DocumentCatalogEntry,
  DocumentListFilters,
  SourceAttributionChoice,
} from "../../lib/api/client.ts";
import type { Scope } from "../../lib/api/conversations.ts";
import { restoredAttributions } from "./archive-filters.ts";
import {
  EMPTY_DOCUMENT_SELECTION,
  catalogSelection,
  getDeletionDocumentIds,
  getResearchDocumentIds,
  resetDocumentSelection,
  setDocumentGroupSelected,
  usesFilterSelection,
  isDocumentSelectable,
  type DocumentSelection,
} from "./document-selection.ts";

type Dates = Pick<ArchiveFilters, "published_from" | "published_to">;
type Documents = readonly DocumentCatalogEntry[];
type PendingScope = Scope & {
  localSelection?: Documents;
  importRefresh?: boolean;
};

export interface ArchiveScope {
  companies: readonly CompanySummary[];
  attributions: readonly SourceAttributionChoice[];
  publicationDates: Dates;
  listFilters: DocumentListFilters;
  selection: DocumentSelection;
  focus: Documents;
  hideByChoice: boolean;
  revealOtherSources: boolean;
  notice?: "reset" | "limit";
  pending?: PendingScope;
  scopeWarning: boolean;
}

export const initialArchiveScope: ArchiveScope = {
  companies: [],
  attributions: [],
  publicationDates: {},
  listFilters: {},
  selection: EMPTY_DOCUMENT_SELECTION,
  focus: [],
  hideByChoice: false,
  revealOtherSources: false,
  scopeWarning: false,
};

type Action =
  | { type: "companies"; companies: ArchiveScope["companies"] }
  | { type: "attributions"; attributions: ArchiveScope["attributions"] }
  | { type: "dates"; dates: Dates }
  | { type: "list"; filters: DocumentListFilters }
  | { type: "rename"; company: CompanySummary }
  | { type: "visibility"; hide: boolean }
  | { type: "scope"; scope: DocumentSelection["scope"] }
  | { type: "check"; items: Documents; checked: boolean; catalog: Documents }
  | { type: "focus"; document: DocumentCatalogEntry }
  | { type: "remove-company"; companyId: string }
  | { type: "clear-selection" }
  | { type: "refresh"; saved?: PendingScope }
  | { type: "reset" }
  | { type: "chat"; saved?: Scope; createdAt: string; unavailable: boolean }
  | { type: "loaded"; saved: PendingScope; catalog: Documents };

function hasSources(state: ArchiveScope) {
  return state.companies.length > 0 || state.attributions.length > 0;
}

function canFocus(state: ArchiveScope, doc: DocumentCatalogEntry) {
  return (
    state.focus.length < 3 &&
    doc.processing?.state === "SEARCHABLE" &&
    (state.selection.scope === "ALL" ||
      state.selection.documents.some(
        (item) => item.document_id === doc.document_id,
      ))
  );
}

export function archiveScopeView(
  state: ArchiveScope,
  documents: Documents,
  others: Documents = [],
) {
  const { selection, focus } = state;
  const filterSelection = usesFilterSelection(selection, hasSources(state));
  const displayedSelection = catalogSelection(
    selection,
    documents,
    hasSources(state),
  );
  const selectedIds = new Set(
    displayedSelection.documents.map((doc) => doc.document_id),
  );
  const hideUnselected = filterSelection
    ? !state.revealOtherSources
    : state.hideByChoice;
  const includeOthers = hasSources(state) && !hideUnselected;
  const inScopeIds = new Set(documents.map((doc) => doc.document_id));
  const documentIds = getResearchDocumentIds(selection);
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
  return {
    filterSelection,
    displayedSelection,
    selectedIds,
    hideUnselected,
    includeOthers,
    inScopeIds,
    visibleDocuments: hideUnselected
      ? documents.filter((doc) => selectedIds.has(doc.document_id))
      : includeOthers
        ? [
            ...documents,
            ...others.filter((doc) => !inScopeIds.has(doc.document_id)),
          ]
        : documents,
    // Filter matches can span pages. Explicit selections are already loaded.
    canPaginate: filterSelection || !hideUnselected,
    documentIds,
    focusConflict,
    canAddFocus: (doc: DocumentCatalogEntry) => canFocus(state, doc),
    focusIds: focus.map((doc) => doc.document_id),
    deletionDocuments: getDeletionDocumentIds(selection)
      ? selection.documents
      : [],
  };
}

// Only a deliberate user action may widen an explicit document scope.
function clearDocumentSelection(state: ArchiveScope): ArchiveScope {
  return {
    ...state,
    notice: undefined,
    selection: EMPTY_DOCUMENT_SELECTION,
    companies: initialArchiveScope.companies,
    attributions: initialArchiveScope.attributions,
    revealOtherSources: false,
    hideByChoice: false,
  };
}

function companyIds(documents: Documents) {
  return new Set(
    documents.flatMap((doc) =>
      (doc.companies ?? []).map((company) => company.company_id),
    ),
  );
}

// A narrower catalog is reloaded by the API. Revalidate explicit choices against
// that response instead of silently selecting every document of the remaining firms.
function narrowCompanies(
  state: ArchiveScope,
  companies: ArchiveScope["companies"],
  selection: DocumentSelection,
): ArchiveScope {
  if (selection.scope === "ALL") {
    if (!companies.length && !state.attributions.length)
      return clearDocumentSelection(state);
    return { ...state, companies, notice: undefined };
  }
  if (!selection.documents.length) return clearDocumentSelection(state);
  return {
    ...state,
    companies,
    selection,
    notice: undefined,
    pending: {
      temporal_mode: "CURRENT",
      document_ids: selection.documents.map((doc) => doc.document_id),
      localSelection: selection.documents,
    },
  };
}

// Keep exact versions across import notifications. A previous interrupted
// restoration (including a chat switch) takes precedence over the visible rows.
export function scopeForImportRefresh(
  state: ArchiveScope,
): PendingScope | undefined {
  if (state.pending) return state.pending;
  const { selection, focus } = state;
  if (
    !selection.documents.length &&
    (!focus.length || selection.scope === "SELECTED")
  )
    return;
  return {
    temporal_mode: "CURRENT",
    document_ids: selection.documents.map((doc) => doc.document_id),
    focus_document_ids: focus.map((doc) => doc.document_id),
    localSelection: [...selection.documents, ...focus],
    importRefresh: true,
  };
}

export function acceptsRestoredDocument(
  saved: PendingScope,
  doc: DocumentCatalogEntry,
) {
  if (!saved.localSelection) return doc.processing?.state === "SEARCHABLE";
  return (
    (saved.importRefresh || isDocumentSelectable(doc)) &&
    saved.localSelection.some(
      (item) =>
        item.document_id === doc.document_id &&
        item.document_version_id === doc.document_version_id,
    )
  );
}

export function archiveScopeReducer(
  state: ArchiveScope,
  action: Action,
): ArchiveScope {
  switch (action.type) {
    case "companies":
    case "attributions":
    case "dates": {
      const changed =
        action.type === "companies"
          ? { companies: action.companies }
          : action.type === "attributions"
            ? { attributions: action.attributions }
            : { publicationDates: action.dates };
      return {
        ...state,
        ...changed,
        revealOtherSources:
          action.type === "dates" ? state.revealOtherSources : false,
        pending: undefined,
        notice: undefined,
        selection: EMPTY_DOCUMENT_SELECTION,
      };
    }
    case "list":
      return {
        ...state,
        listFilters: action.filters,
        pending: undefined,
        selection: resetDocumentSelection(state.selection),
        notice: "reset",
      };
    case "refresh":
      return {
        ...state,
        pending: action.saved ?? state.pending,
        selection: resetDocumentSelection(state.selection),
        notice: action.saved ? undefined : "reset",
      };
    case "rename":
      return {
        ...state,
        companies: state.companies.map((item) =>
          item.company_id === action.company.company_id ? action.company : item,
        ),
      };
    case "visibility":
      if (usesFilterSelection(state.selection, hasSources(state))) {
        return { ...state, revealOtherSources: !action.hide };
      }
      return { ...state, hideByChoice: action.hide };
    case "remove-company": {
      const companies = state.companies.filter(
        (item) => item.company_id !== action.companyId,
      );
      if (companies.length === state.companies.length) return state;
      const remaining = new Set(companies.map((item) => item.company_id));
      const documents = state.selection.documents.filter(
        (doc) =>
          !doc.companies?.some(
            (item) => item.company_id === action.companyId,
          ) || doc.companies.some((item) => remaining.has(item.company_id)),
      );
      return narrowCompanies(state, companies, {
        ...state.selection,
        documents,
      });
    }
    case "clear-selection":
      return clearDocumentSelection(state);
    case "scope":
      return {
        ...state,
        notice: undefined,
        selection:
          action.scope === "ALL"
            ? EMPTY_DOCUMENT_SELECTION
            : { scope: "SELECTED", documents: [] },
      };
    case "check": {
      if (!action.items.some(isDocumentSelectable)) return state;
      const base = catalogSelection(
        state.selection,
        action.catalog,
        hasSources(state),
      );
      const next = setDocumentGroupSelected(base, action.items, action.checked);
      if (!next) return { ...state, notice: "limit" };
      if (!action.checked && base.documents.length && !next.documents.length)
        return clearDocumentSelection(state);
      if (!action.checked && state.companies.length) {
        const removed = companyIds(action.items);
        const retained = companyIds(next.documents);
        const companies = state.companies.filter(
          ({ company_id }) =>
            !removed.has(company_id) || retained.has(company_id),
        );
        if (companies.length !== state.companies.length)
          return narrowCompanies(state, companies, next);
      }
      return { ...state, selection: next, notice: undefined };
    }
    case "focus": {
      const doc = action.document;
      const remaining = state.focus.filter(
        (item) => item.document_id !== doc.document_id,
      );
      if (remaining.length !== state.focus.length)
        return { ...state, focus: remaining };
      if (!canFocus(state, doc)) return state;
      return { ...state, focus: [...state.focus, doc] };
    }
    case "reset":
      return { ...initialArchiveScope, listFilters: state.listFilters };
    case "chat": {
      const saved = action.saved;
      if (!saved)
        return { ...initialArchiveScope, scopeWarning: action.unavailable };
      const ids = saved.company_id
        ? [saved.company_id]
        : (saved.company_ids ?? []);
      return {
        ...initialArchiveScope,
        pending: saved,
        selection: saved.document_ids.length
          ? { scope: "SELECTED", documents: [] }
          : EMPTY_DOCUMENT_SELECTION,
        companies: ids.map((company_id) => ({
          company_id,
          created_at: action.createdAt,
          name: "Company " + company_id.slice(0, 8),
        })),
        attributions: restoredAttributions(saved),
        publicationDates: {
          published_from: saved.published_from,
          published_to: saved.published_to,
        },
        scopeWarning: Boolean(
          saved.source_attribution && !saved.source_attribution_kind,
        ),
      };
    }
    case "loaded": {
      if (state.pending !== action.saved) return state;
      const byId = new Map(
        action.catalog
          .filter((doc) => acceptsRestoredDocument(action.saved, doc))
          .map((doc) => [doc.document_id, doc]),
      );
      const ids = action.saved.document_ids;
      const focusIds = action.saved.focus_document_ids ?? [];
      if ([...ids, ...focusIds].some((id) => !byId.has(id))) {
        return { ...state, pending: undefined, scopeWarning: true };
      }
      const available = action.catalog.flatMap((doc) => doc.companies ?? []);
      return {
        ...state,
        pending: undefined,
        notice: undefined,
        companies: state.companies.map(
          (item) =>
            available.find(
              (company) => company.company_id === item.company_id,
            ) ?? item,
        ),
        selection: ids.length
          ? { scope: "SELECTED", documents: ids.map((id) => byId.get(id)!) }
          : EMPTY_DOCUMENT_SELECTION,
        focus:
          action.saved.localSelection && !action.saved.importRefresh
            ? state.focus
            : focusIds.map((id) => byId.get(id)!),
      };
    }
  }
}
