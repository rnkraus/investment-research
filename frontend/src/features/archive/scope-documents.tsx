import type { DocumentCatalogEntry } from "@/lib/api/client";

export function ScopeDocuments({
  documents,
}: {
  documents: readonly DocumentCatalogEntry[];
}) {
  if (!documents.length) return null;

  return (
    <ul className="mt-2 max-h-44 space-y-2 overflow-y-auto overscroll-contain border-l border-line pl-3 text-sm leading-5 text-muted">
      {documents.map((doc) => (
        <li key={doc.document_id} className="wrap-anywhere">
          {doc.title}
        </li>
      ))}
    </ul>
  );
}
