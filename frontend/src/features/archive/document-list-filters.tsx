import type { DocumentListFilters } from "@/lib/api/client";

import { versionLabels } from "./processing-versions";
import { archiveCopy } from "./copy";
import { DocumentCategoryOptions } from "./document-category";

const selectClass =
  "w-full min-w-0 rounded-lg border border-line-strong bg-surface px-2 py-1.5 text-sm font-normal tracking-normal text-ink normal-case disabled:opacity-50";

type ListFilterProps = {
  readonly filters: DocumentListFilters;
  readonly disabled: boolean;
  readonly onChange: (filters: DocumentListFilters) => void;
};

export function DocumentListFilterControls({
  filters,
  disabled,
  onChange,
  htmlEnabled,
}: ListFilterProps & { readonly htmlEnabled: boolean }) {
  return (
    <fieldset
      disabled={disabled}
      className="min-w-0 space-y-4 text-xs text-muted"
    >
      <legend className="sr-only">Document list filters</legend>
      <label className="grid min-w-0 gap-2 font-semibold tracking-wide text-subtle uppercase">
        {archiveCopy.documentCategory.label}
        <select
          className={selectClass}
          value={filters.document_type ?? ""}
          onChange={(event) =>
            onChange({
              ...filters,
              document_type: (event.target.value ||
                undefined) as DocumentListFilters["document_type"],
            })
          }
        >
          <option value="">{archiveCopy.documentCategory.all}</option>
          <DocumentCategoryOptions />
        </select>
      </label>

      <label className="grid min-w-0 gap-2 font-semibold tracking-wide text-subtle uppercase">
        Source format
        <select
          className={selectClass}
          value={filters.media_type ?? ""}
          onChange={(event) =>
            onChange({
              ...filters,
              media_type: (event.target.value ||
                undefined) as DocumentListFilters["media_type"],
            })
          }
        >
          <option value="">All formats</option>
          <option value="application/pdf">PDF</option>
          <option value="text/plain">Pasted text</option>
          {(htmlEnabled || filters.media_type === "text/html") && (
            <option value="text/html">{archiveCopy.catalog.html}</option>
          )}
        </select>
      </label>
      <p className="text-xs leading-5 text-subtle">
        These filters apply to the document list only.
      </p>
    </fieldset>
  );
}

export function ProcessingStatusFilter({
  filters,
  disabled,
  onChange,
}: ListFilterProps) {
  return (
    <fieldset
      disabled={disabled}
      className="min-w-0 space-y-4 border-t border-line py-5 text-xs text-muted"
    >
      <label className="grid min-w-0 gap-2 font-semibold tracking-wide text-subtle uppercase">
        Processing status
        <select
          className={selectClass}
          value={filters.processing_state ?? ""}
          onChange={(event) =>
            onChange({
              ...filters,
              processing_state: (event.target.value ||
                undefined) as DocumentListFilters["processing_state"],
            })
          }
        >
          <option value="">All statuses</option>
          {Object.entries(archiveCopy.catalog.statuses).map(
            ([state, label]) => (
              <option key={state} value={state}>
                {label}
              </option>
            ),
          )}
          <option value="NO_STATUS">{archiveCopy.catalog.notProcessed}</option>
        </select>
      </label>
      <label className="grid min-w-0 gap-2 font-semibold tracking-wide text-subtle uppercase">
        Update status
        <select
          className={selectClass}
          value={filters.version_status ?? ""}
          onChange={(event) =>
            onChange({
              ...filters,
              version_status: (event.target.value ||
                undefined) as DocumentListFilters["version_status"],
            })
          }
        >
          <option value="">All versions</option>
          {Object.entries(versionLabels).map(([status, label]) => (
            <option key={status} value={status}>
              {label}
            </option>
          ))}
        </select>
      </label>
    </fieldset>
  );
}
