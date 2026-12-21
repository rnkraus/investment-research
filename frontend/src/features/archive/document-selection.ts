import type { DocumentCatalogEntry } from "../../lib/api/client";

export const DOCUMENT_SELECTION_LIMIT = 100;

export interface DocumentSelection {
  readonly scope: "ALL" | "SELECTED";
  readonly documents: readonly DocumentCatalogEntry[];
}

export const EMPTY_DOCUMENT_SELECTION: DocumentSelection = {
  scope: "ALL",
  documents: [],
};

export function isDocumentSelectable(document: DocumentCatalogEntry): boolean {
  return (
    document.processing === null ||
    document.processing.state === "CAPTURED" ||
    document.processing.state === "LEXICAL_READY" ||
    document.processing.state === "SEARCHABLE" ||
    document.processing.state === "FAILED"
  );
}

export function usesFilterSelection(
  selection: DocumentSelection,
  hasSourceFilter: boolean,
) {
  return hasSourceFilter && selection.scope === "ALL";
}

// Keep filter matches out of explicit research and deletion requests.
export function catalogSelection(
  selection: DocumentSelection,
  documents: readonly DocumentCatalogEntry[],
  hasSourceFilter: boolean,
): DocumentSelection {
  if (!usesFilterSelection(selection, hasSourceFilter)) return selection;
  return { scope: "ALL", documents: documents.filter(isDocumentSelectable) };
}

export function documentGroupState(
  selected: ReadonlySet<string>,
  documents: readonly DocumentCatalogEntry[],
) {
  const eligible = documents.filter(isDocumentSelectable);
  const count = eligible.filter((item) =>
    selected.has(item.document_id),
  ).length;
  return {
    disabled: eligible.length === 0,
    checked: count > 0 && count === eligible.length,
    partial: count > 0 && count < eligible.length,
  };
}

export function setDocumentGroupSelected(
  selection: DocumentSelection,
  documents: readonly DocumentCatalogEntry[],
  checked: boolean,
): DocumentSelection | undefined {
  const selected = new Map(
    selection.documents.map((item) => [item.document_id, item]),
  );
  for (const document of documents) {
    if (!isDocumentSelectable(document)) continue;
    if (checked) selected.set(document.document_id, document);
    else selected.delete(document.document_id);
  }
  if (selected.size > DOCUMENT_SELECTION_LIMIT) return undefined;
  return { scope: "SELECTED", documents: [...selected.values()] };
}

export function toggleDocumentSelection(
  selection: DocumentSelection,
  document: DocumentCatalogEntry,
): DocumentSelection {
  if (!isDocumentSelectable(document)) return selection;
  const checked = !selection.documents.some(
    (item) => item.document_id === document.document_id,
  );
  return setDocumentGroupSelected(selection, [document], checked) ?? selection;
}

export function getDeletionDocumentIds(
  selection: DocumentSelection,
): readonly string[] | undefined {
  if (
    selection.scope !== "SELECTED" ||
    selection.documents.length === 0 ||
    selection.documents.length > DOCUMENT_SELECTION_LIMIT ||
    selection.documents.some((item) => !isDocumentSelectable(item))
  ) {
    return undefined;
  }
  const ids = selection.documents.map((item) => item.document_id);
  return new Set(ids).size === ids.length ? ids : undefined;
}

export function resetDocumentSelection(
  selection: DocumentSelection,
): DocumentSelection {
  // Preserve explicit scope: an empty selection must never become an archive-wide query.
  return { scope: selection.scope, documents: [] };
}

export function isArchiveOnly(document: DocumentCatalogEntry): boolean {
  return (
    document.media_type === "text/html" && document.html_chat_enabled !== true
  );
}

export function isChatSource(document: DocumentCatalogEntry): boolean {
  return (
    !isArchiveOnly(document) && document.processing?.state === "SEARCHABLE"
  );
}

export function getResearchDocumentIds(
  selection: DocumentSelection,
): readonly string[] | undefined {
  if (selection.scope === "ALL") {
    return [];
  }
  if (
    selection.documents.length === 0 ||
    selection.documents.length > DOCUMENT_SELECTION_LIMIT ||
    selection.documents.some((item) => !isChatSource(item))
  ) {
    return undefined;
  }
  const ids = selection.documents.map((item) => item.document_id);
  return new Set(ids).size === ids.length ? ids : undefined;
}
