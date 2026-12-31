"use client";

import { useId, useState, useEffect, useEffectEvent } from "react";

import { apiClient } from "@/lib/api/client";
import { SecReader } from "./sec-reader";
import { SecReprocessing } from "./sec-reprocessing";
import { ProcessingVersions } from "./processing-versions";
import { ProcessingRetry } from "./processing-retry";
import { monitorStatus, shouldPollProcessing } from "./processing-state";
import type {
  ProcessingRunResult,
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
  readonly onProcessingChanged: (status: ProcessingRunResult) => void;
  readonly onCategorySaved: (category: DocumentCategory) => void;
  readonly onAttributionSaved: (attribution: DocumentSourceAttribution) => void;
  readonly onAssignmentsSaved: (
    companies: readonly CompanySummary[],
    revision: number,
  ) => void;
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
  onProcessingChanged,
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
  const changed = useEffectEvent(onProcessingChanged);
  const run = processing?.processing_run_id;
  const version = document.document_version_id;
  const state = processing?.state;
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    if (!run || !shouldPollProcessing(state)) return;
    const watch = monitorStatus(
      (signal) =>
        apiClient.getProcessingRun(`/api/v1/processing-runs/${run}`, signal),
      (result) => (shouldPollProcessing(result.state) ? 2000 : null),
      (result) => {
        if (
          result.processing_run_id !== run ||
          result.document_version_id !== version
        ) {
          throw new Error("Processing status mismatch");
        }
        setUnavailable(false);
        if (result.state !== state) changed(result);
      },
      () => setUnavailable(true),
      () => {},
      2000,
    );
    return watch.stop;
  }, [run, version, state]);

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
      {document.media_type === "text/html" &&
        processing?.state === "SEARCHABLE" && (
          <SecReader
            key={"reading-" + version}
            version={version}
            run={processing.processing_run_id}
            title={document.title}
          />
        )}
      {document.media_type === "text/html" &&
        document.html_chat_enabled &&
        processing?.state === "SEARCHABLE" && (
          <SecReprocessing
            key={"reprocessing-" + version}
            version={version}
            run={processing.processing_run_id}
            onChange={onProcessingChanged}
          />
        )}
      {processing?.state === "FAILED" && (
        <ProcessingRetry
          key={processing.processing_run_id}
          versionId={version}
          runId={processing.processing_run_id}
          fallback={processing.error_summary}
          onChange={onProcessingChanged}
        />
      )}
      {unavailable && shouldPollProcessing(state) && (
        <p role="status">Status unavailable. Refresh the document list.</p>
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
      <ProcessingVersions
        key={document.document_type}
        comparison={document.processing_versions}
        pdfVersion={
          document.media_type === "application/pdf"
            ? document.document_version_id
            : undefined
        }
      />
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
