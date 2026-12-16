"use client";

import { useId } from "react";

import type {
  CompanySummary,
  DocumentCatalogEntry,
  DocumentCategory,
  DocumentSourceAttribution,
} from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { DocumentCategoryEditor } from "./document-category";
import { DocumentCompanyEditor } from "./document-company-editor";
import { DocumentSourceAttributionEditor } from "./document-source-attribution-editor";
import { formatSourceAttribution } from "./source-attribution";

interface DocumentCatalogRowProps {
  readonly document: DocumentCatalogEntry;
  readonly selected: boolean;
  readonly selectionDisabled: boolean;
  readonly editingCompanies: boolean;
  readonly focused?: boolean;
  readonly onFocusToggle?: () => void;
  readonly focusDisabled?: boolean;
  readonly onSelect: () => void;
  readonly onToggleCompanies: () => void;
  readonly onCategorySaved: (category: DocumentCategory) => void;
  readonly onAttributionSaved: (attribution: DocumentSourceAttribution) => void;
  readonly onAssignmentsSaved: (companies: readonly CompanySummary[]) => void;
  readonly onCompanyUpdated: (company: CompanySummary) => void;
}

function displayDate(value: string | null | undefined): string {
  return value == null
    ? archiveCopy.catalog.unknownDate
    : new Date(value).toISOString().slice(0, 10);
}

export function DocumentCatalogRow({
  document,
  selected,
  selectionDisabled,
  editingCompanies,
  onSelect,
  focused,
  onFocusToggle,
  focusDisabled,
  onToggleCompanies,
  onCategorySaved,
  onAttributionSaved,
  onAssignmentsSaved,
  onCompanyUpdated,
}: DocumentCatalogRowProps) {
  const checkboxId = useId();
  const companyPanelId = useId();
  const copy = archiveCopy.catalog;
  const categoryLabels = archiveCopy.documentCategory.labels;
  const categoryLabel = Object.hasOwn(categoryLabels, document.document_type)
    ? categoryLabels[document.document_type as DocumentCategory]
    : document.document_type;
  const attribution = formatSourceAttribution(document);
  const processing = document.processing;

  return (
    <li className="relative min-w-0 py-2">
      <div className="flex items-start gap-2 pr-9">
        <input
          aria-label={`${copy.selectDocument}: ${document.title}`}
          checked={selected}
          className="mt-1 size-4 shrink-0 accent-accent"
          disabled={selectionDisabled}
          id={checkboxId}
          onChange={onSelect}
          type="checkbox"
        />
        <label
          className="min-w-0 text-sm leading-6 font-medium wrap-anywhere text-ink"
          htmlFor={checkboxId}
        >
          {document.title}
        </label>
      </div>
      {onFocusToggle && (
        <button
          type="button"
          aria-pressed={focused}
          aria-label={archiveCopy.focus.focus + ": " + document.title}
          disabled={focusDisabled}
          onClick={onFocusToggle}
          className="ml-6 rounded-lg border border-line px-2 py-1 text-xs font-medium text-muted aria-pressed:bg-accent aria-pressed:text-white disabled:opacity-40"
        >
          {focused ? "✓ " : ""}
          {archiveCopy.focus.focus}
        </button>
      )}
      <details className="group/actions">
        <summary
          aria-label={`${copy.documentActions} ${document.title}`}
          className="absolute top-1 right-0 grid size-8 cursor-pointer list-none place-items-center rounded-lg border border-transparent text-lg leading-none text-muted hover:border-line-strong hover:bg-surface-raised hover:text-ink focus-visible:outline-2 focus-visible:outline-accent group-open/actions:bg-surface-raised [&::-webkit-details-marker]:hidden"
        >
          <span aria-hidden="true">⋯</span>
        </summary>
        <div className="mt-2 space-y-3 rounded-xl border border-line bg-surface-raised p-3 text-xs">
          <p
            className={
              processing?.state === "SEARCHABLE"
                ? "font-semibold text-success"
                : "font-semibold text-muted"
            }
          >
            {processing === null
              ? copy.notProcessed
              : copy.statuses[processing.state]}
          </p>
          {processing?.state === "FAILED" && processing.error_summary && (
            <p className="wrap-anywhere text-danger">
              {processing.error_summary}
            </p>
          )}
          <a
            aria-label={`${copy.openOriginal}: ${document.title}`}
            className="inline-block font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
            href={`/documents/${document.document_id}/versions/${document.document_version_id}`}
            rel="noopener noreferrer"
            target="_blank"
          >
            {copy.openOriginal}
          </a>
          <details className="text-muted">
            <summary className="cursor-pointer font-semibold text-accent focus-visible:outline-2 focus-visible:outline-accent">
              {copy.metadataDetails}
            </summary>
            {attribution && <p className="mt-2 wrap-anywhere">{attribution}</p>}
            <p className="mt-2">
              {categoryLabel} · {copy.published}:{" "}
              {displayDate(document.published_at)}
            </p>
            <p className="mt-2">
              {document.media_type === "application/pdf" ? "PDF" : "Text"} ·{" "}
              {document.language} · {document.byte_size.toLocaleString("en-US")}{" "}
              bytes
            </p>
            <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
              {(
                [
                  [copy.captured, document.captured_at],
                  [copy.available, document.available_at],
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
              onSaved={({ document_type }) => onCategorySaved(document_type)}
            />
          </details>
          <DocumentSourceAttributionEditor
            document={document}
            key={document.document_version_id}
            onSaved={onAttributionSaved}
          />
          <button
            aria-controls={editingCompanies ? companyPanelId : undefined}
            aria-expanded={editingCompanies}
            aria-label={`${editingCompanies ? "Close" : "Edit"} companies for ${document.title}`}
            className="font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
            onClick={onToggleCompanies}
            type="button"
          >
            {editingCompanies ? "Close companies" : "Edit companies"}
          </button>
          {editingCompanies && (
            <DocumentCompanyEditor
              documentId={document.document_id}
              documentTitle={document.title}
              onAssignmentsSaved={onAssignmentsSaved}
              onCompanyUpdated={onCompanyUpdated}
              panelId={companyPanelId}
            />
          )}
        </div>
      </details>
    </li>
  );
}
