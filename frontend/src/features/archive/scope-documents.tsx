import type { DocumentCatalogEntry } from "@/lib/api/client";

export function ScopeDocuments({
  documents,
  label,
  checked,
  disabled,
  toggle,
}: {
  documents: readonly DocumentCatalogEntry[];
  label: string;
  checked: (doc: DocumentCatalogEntry) => boolean;
  disabled: (doc: DocumentCatalogEntry) => boolean;
  toggle: (doc: DocumentCatalogEntry) => void;
}) {
  return (
    <div className="mt-2 max-h-44 overflow-y-auto overscroll-contain">
      {documents.map((doc) => (
        <label
          key={doc.document_id}
          className="flex min-w-0 cursor-pointer items-center gap-2 rounded-lg py-1.5 text-sm text-muted hover:text-ink has-disabled:opacity-50"
        >
          <input
            type="checkbox"
            className="shrink-0 accent-accent"
            aria-label={label + ": " + doc.title}
            checked={checked(doc)}
            disabled={disabled(doc)}
            onChange={() => toggle(doc)}
          />
          <span className="truncate" title={doc.title}>
            {doc.title}
          </span>
        </label>
      ))}
      {!documents.length && (
        <p className="py-2 text-xs text-subtle">
          No available documents in this scope.
        </p>
      )}
    </div>
  );
}
