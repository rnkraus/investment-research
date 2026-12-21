"use client";

import { useId, useState } from "react";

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

interface DocumentInfoProps {
  readonly document: DocumentCatalogEntry;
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

export function DocumentInfo({
  document,
  onCategorySaved,
  onAttributionSaved,
  onAssignmentsSaved,
  onCompanyUpdated,
}: DocumentInfoProps) {
  const [editingCompanies, setEditingCompanies] = useState(false);
  const companyPanelId = useId();
  const copy = archiveCopy.catalog;
  const categoryLabels = archiveCopy.documentCategory.labels;
  const categoryLabel = Object.hasOwn(categoryLabels, document.document_type)
    ? categoryLabels[document.document_type as DocumentCategory]
    : document.document_type;
  const attribution = formatSourceAttribution(document);
  const processing = document.processing;

  return (
    <div className="space-y-5 text-sm" data-testid="document-info">
      {document.media_type === "text/html" && (
        <p className="rounded-lg bg-surface-raised p-3 text-muted">
          {document.html_chat_enabled ? copy.htmlChatNotice : copy.htmlNotice}
        </p>
      )}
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
        <p className="wrap-anywhere text-danger">{processing.error_summary}</p>
      )}
      <details open className="rounded-xl border border-line p-4 text-muted">
        <summary className="cursor-pointer font-semibold text-accent focus-visible:outline-2 focus-visible:outline-accent">
          {copy.metadataDetails}
        </summary>
        {attribution && <p className="mt-2 wrap-anywhere">{attribution}</p>}
        <p className="mt-2">
          {categoryLabel} · {copy.published}:{" "}
          {displayDate(document.published_at)}
        </p>
        <p className="mt-2">
          {document.media_type === "application/pdf"
            ? "PDF"
            : document.media_type === "text/html"
              ? copy.html
              : "Text"}{" "}
          · {document.language} · {document.byte_size.toLocaleString("en-US")}{" "}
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
        onClick={() => setEditingCompanies(!editingCompanies)}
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
  );
}
