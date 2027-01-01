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
import {
  DocumentIcon,
  DocumentRowLabel,
  documentRow,
} from "./document-controls";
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
  const html = document.media_type === "text/html";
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
    <div className="@container space-y-5 text-sm" data-testid="document-info">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm text-subtle">
        <span
          className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${state === "SEARCHABLE" ? "bg-success-tint text-success" : state === "FAILED" ? "bg-danger-tint text-danger" : "bg-surface-raised text-muted"}`}
        >
          <span
            aria-hidden="true"
            className="size-1.5 rounded-full bg-current"
          />
          {processing === null
            ? copy.notProcessed
            : copy.statuses[processing.state]}
        </span>
        <span>
          {document.media_type === "application/pdf"
            ? "PDF"
            : html
              ? copy.html
              : "Text"}{" "}
          · {document.language} · {document.byte_size.toLocaleString("en-US")}{" "}
          bytes
        </span>
      </div>
      {html && (
        <div className="space-y-3 pb-1">
          {processing?.state === "SEARCHABLE" && (
            <div className="flex flex-col gap-2.5 @md:flex-row @md:flex-wrap">
              <SecReader
                key={"reading-" + version}
                version={version}
                run={processing.processing_run_id}
                title={document.title}
              />
              {document.html_chat_enabled && (
                <SecReprocessing
                  key={"reprocessing-" + version}
                  version={version}
                  run={processing.processing_run_id}
                  onChange={onProcessingChanged}
                />
              )}
            </div>
          )}
          <p className="flex items-start gap-2 text-[0.8125rem] leading-5 text-subtle">
            <DocumentIcon name="info" />
            {document.html_chat_enabled
              ? state === "SEARCHABLE"
                ? copy.htmlChatNotice
                : copy.htmlPendingNotice
              : copy.htmlNotice}
          </p>
        </div>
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
      <div className="divide-y divide-line overflow-clip rounded-xl border border-line bg-surface">
        <details open className="group/row">
          <summary className={documentRow}>
            <DocumentRowLabel icon="details">
              {copy.metadataDetails}
            </DocumentRowLabel>
          </summary>
          <div className="space-y-5 px-4 pt-1 pb-5 sm:px-5">
            {attribution && (
              <p className="wrap-anywhere text-muted">{attribution}</p>
            )}
            <dl className="grid gap-3 @sm:grid-cols-3">
              {(
                [
                  [copy.published, document.published_at],
                  [copy.captured, document.captured_at],
                  [copy.available, document.available_at],
                ] as const
              ).map(([name, value]) => (
                <div
                  key={name}
                  className="flex items-center justify-between gap-1 @sm:flex-col @sm:items-start"
                >
                  <dt className="text-xs font-medium text-subtle">{name}</dt>
                  <dd
                    className={
                      value == null ? "text-subtle" : "tabular-nums text-ink"
                    }
                  >
                    {displayDate(value)}
                  </dd>
                </div>
              ))}
            </dl>
            <DocumentCategoryEditor
              document={document}
              onSaved={({ document_type }) => onCategorySaved(document_type)}
            />
          </div>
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
        <div>
          <button
            aria-controls={editingCompanies ? companyPanelId : undefined}
            aria-expanded={editingCompanies}
            aria-label={`${editingCompanies ? "Close" : "Edit"} companies for ${document.title}`}
            className={`group/row ${documentRow}`}
            onClick={() => setEditingCompanies(!editingCompanies)}
            type="button"
          >
            <DocumentRowLabel icon="companies">
              {editingCompanies ? "Close companies" : "Edit companies"}
            </DocumentRowLabel>
          </button>
          {editingCompanies && (
            <div className="px-4 pb-4 sm:px-5">
              <DocumentCompanyEditor
                documentId={document.document_id}
                documentTitle={document.title}
                onAssignmentsSaved={onAssignmentsSaved}
                onCompanyUpdated={onCompanyUpdated}
                panelId={companyPanelId}
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
