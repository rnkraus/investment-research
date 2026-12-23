"use client";

import {
  type FormEvent,
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import {
  ApiProtocolError,
  ApiRequestError,
  ApiTransportError,
  apiClient,
  type DocumentAccepted,
  type DocumentCategory,
  type ProcessingRunResult,
} from "@/lib/api/client";

import { archiveCopy, fixtureDefaults } from "./copy";
import { CompanyFields } from "./document-company-editor";
import { useCompanySelection } from "./document-issuer-picker";
import { DocumentCategoryOptions } from "./document-category";
import { ProcessingRetry } from "./processing-retry";
import { monitorProcessingRun, shouldPollProcessing } from "./processing-state";
import { getLocalPublicationDate } from "./publication-date";
import type { SecReceipt } from "./sec-confirmation";
import { SecWorkspace } from "./sec-workspace";
import { readSourceAttribution } from "./source-attribution";
import { SourceAttributionFields } from "./source-attribution-fields";

type SourceInputMode = "pdf" | "text" | "sec";

// Read the browser clock after hydration; the static server page has no user timezone.
function subscribeToLocalDate(): () => void {
  return () => {};
}

function getServerPublicationDate(): string {
  return "";
}

function processingMessage(result: ProcessingRunResult): string {
  switch (result.state) {
    case "CAPTURED":
      return archiveCopy.processing.captured;
    case "PARSING":
      return archiveCopy.processing.parsing;
    case "LEXICAL_READY":
      return archiveCopy.processing.lexicalReady;
    case "INDEXING":
      return archiveCopy.processing.indexing;
    case "SEARCHABLE":
      return archiveCopy.processing.ready;
    case "FAILED":
      return result.error_summary ?? archiveCopy.processing.failed;
  }
}

function statusStyle(state: ProcessingRunResult["state"]): string {
  switch (state) {
    case "SEARCHABLE":
      return "border-success-line bg-success-tint text-success";
    case "FAILED":
      return "border-danger-line bg-danger-tint text-danger";
    case "PARSING":
    case "LEXICAL_READY":
    case "INDEXING":
      return "border-info-line bg-info-tint text-info";
    case "CAPTURED":
      return "border-warning-line bg-warning-tint text-warning";
  }
}

function safeErrorMessage(error: unknown): string {
  if (error instanceof ApiRequestError || error instanceof ApiTransportError) {
    return error.message;
  }
  return archiveCopy.errors.unexpected;
}

interface DocumentWorkflowProps {
  readonly isOpen: boolean;
  readonly onArchiveChanged: () => void;
  readonly onClose: () => void;
}

export function DocumentWorkflow({
  isOpen,
  onArchiveChanged,
  onClose,
}: DocumentWorkflowProps) {
  const companies = useCompanySelection();
  const fileInputId = useId();
  const textInputId = useId();
  const titleInputId = useId();
  const publicationDateInputId = useId();
  const uploadController = useRef<AbortController | null>(null);
  const monitor = useRef<ReturnType<typeof monitorProcessingRun> | null>(null);
  const [inputMode, setInputMode] = useState<SourceInputMode>("pdf");
  // Keep the replay key above the panel, which unmounts on close or source change.
  const [secReceipt, setSecReceipt] = useState<SecReceipt>();
  const [file, setFile] = useState<File>();
  const [text, setText] = useState("");
  const [title, setTitle] = useState<string>(fixtureDefaults.title);
  const [documentCategory, setDocumentCategory] =
    useState<DocumentCategory>("earnings_brief");
  const today = useSyncExternalStore(
    subscribeToLocalDate,
    getLocalPublicationDate,
    getServerPublicationDate,
  );
  const [selectedPublicationDate, setPublicationDate] = useState<string>();
  const publicationDate = selectedPublicationDate ?? today;
  const [accepted, setAccepted] = useState<DocumentAccepted>();
  const [processing, setProcessing] = useState<ProcessingRunResult>();
  const [isUploading, setIsUploading] = useState(false);
  const [isChecking, setIsChecking] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string>();

  useEffect(() => {
    if (accepted !== undefined) {
      onArchiveChanged();
    }
  }, [accepted, processing?.state, onArchiveChanged]);

  useEffect(() => {
    return () => {
      const controller = uploadController.current;
      uploadController.current = null;
      controller?.abort();
      monitor.current?.stop();
    };
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      inputMode === "sec" ||
      companies.busy ||
      companies.reviewing ||
      isUploading
    )
      return;
    const selection = companies.count ? companies.payload : undefined;
    if (inputMode === "pdf" && file === undefined) {
      setErrorMessage(archiveCopy.errors.missingFile);
      return;
    }
    if (inputMode === "text" && text.trim().length === 0) {
      setErrorMessage(archiveCopy.errors.missingText);
      return;
    }

    monitor.current?.stop();
    monitor.current = null;
    setIsChecking(false);
    uploadController.current?.abort();
    const controller = new AbortController();
    uploadController.current = controller;
    setIsUploading(true);
    setAccepted(undefined);
    setProcessing(undefined);
    setErrorMessage(undefined);

    try {
      const { author_name: authorName, username } = readSourceAttribution(
        event.currentTarget,
      );
      const publishedAt = publicationDate
        ? `${publicationDate}T00:00:00Z`
        : undefined;
      let result: DocumentAccepted;
      if (inputMode === "pdf") {
        if (file === undefined) {
          throw new ApiProtocolError();
        }
        result = await apiClient.captureDocument(
          {
            file,
            title,
            companySelection: selection,
            language: fixtureDefaults.language,
            documentType: documentCategory,
            authorName: authorName ?? undefined,
            username: username ?? undefined,
            publishedAt,
          },
          controller.signal,
        );
      } else {
        result = await apiClient.capturePastedText(
          {
            title,
            text,
            company_selection: selection,
            language: fixtureDefaults.language,
            document_type: documentCategory,
            author_name: authorName ?? undefined,
            username: username ?? undefined,
            published_at: publishedAt,
          },
          controller.signal,
        );
      }
      if (controller.signal.aborted) return;
      companies.reset();
      setAccepted(result);
      setProcessing({
        processing_run_id: result.processing_run_id,
        document_version_id: result.document_version_id,
        state: "CAPTURED",
        error_summary: null,
      });
      monitor.current = monitorProcessingRun(
        result,
        apiClient.getProcessingRun,
        (status) => {
          setProcessing(status);
          setErrorMessage(undefined);
        },
        (error) => setErrorMessage(safeErrorMessage(error)),
        setIsChecking,
      );
    } catch (error) {
      if (!controller.signal.aborted) {
        setErrorMessage(safeErrorMessage(error));
      }
    } finally {
      if (uploadController.current === controller) {
        uploadController.current = null;
        setIsUploading(false);
      }
    }
  }

  return (
    <section
      aria-label="Document import and processing"
      className="@container mx-auto max-w-4xl rounded-2xl border border-line bg-surface p-4 sm:p-6"
    >
      <div className="mb-5 flex items-start justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-ink">
            {archiveCopy.upload.heading}
          </h2>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">
            {archiveCopy.upload.description}
          </p>
        </div>
        <button
          className="shrink-0 rounded-lg border border-line-strong px-3 py-2 text-sm font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent"
          onClick={onClose}
          type="button"
        >
          {archiveCopy.workspace.closeImport}
        </button>
      </div>
      <fieldset className="mb-5" disabled={isUploading}>
        <legend className="text-sm font-semibold text-ink">
          {archiveCopy.upload.modeLegend}
        </legend>
        <div className="mt-2 grid grid-cols-3 gap-2 rounded-2xl bg-surface-raised p-1">
          {(
            [
              ["pdf", archiveCopy.upload.pdfMode],
              ["text", archiveCopy.upload.textMode],
              ["sec", archiveCopy.upload.secMode],
            ] as const
          ).map(([mode, label]) => (
            <label className="cursor-pointer" key={mode}>
              <input
                checked={inputMode === mode}
                className="peer sr-only"
                name="source-type"
                onChange={() => {
                  setInputMode(mode);
                  setErrorMessage(undefined);
                }}
                type="radio"
                value={mode}
              />
              <span className="block rounded-xl px-1 py-2.5 @md:px-3 text-center text-sm font-semibold text-muted transition hover:text-ink peer-checked:bg-surface peer-checked:text-ink peer-checked:shadow-sm peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent">
                {label}
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      {isOpen && inputMode === "sec" && (
        <SecWorkspace
          receipt={secReceipt}
          onReceipt={setSecReceipt}
          onArchiveChanged={onArchiveChanged}
        />
      )}
      <div
        className={
          inputMode === "sec"
            ? "hidden"
            : "grid items-start gap-6 @3xl:grid-cols-[minmax(0,1fr)_18rem]"
        }
      >
        <form className="min-w-0" onSubmit={handleSubmit}>
          <div className="space-y-5">
            <div hidden={inputMode !== "pdf"}>
              <label
                className="text-sm font-semibold text-ink"
                htmlFor={fileInputId}
              >
                {archiveCopy.upload.fileLabel}
              </label>
              <input
                accept=".pdf,application/pdf"
                className="mt-2 block w-full rounded-2xl border border-dashed border-line-strong bg-canvas px-4 py-4 text-sm text-muted file:mr-4 file:rounded-full file:border-0 file:bg-surface-raised file:px-4 file:py-2 file:text-sm file:font-semibold file:text-white hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                id={fileInputId}
                name="document"
                onChange={(event) => {
                  setFile(event.target.files?.[0]);
                  setErrorMessage(undefined);
                }}
                disabled={inputMode !== "pdf"}
                required
                type="file"
              />
              <p className="mt-2 text-xs text-subtle">
                {archiveCopy.upload.fileHint}
              </p>
            </div>
            <div hidden={inputMode !== "text"}>
              <label
                className="text-sm font-semibold text-ink"
                htmlFor={textInputId}
              >
                {archiveCopy.upload.textLabel}
              </label>
              <textarea
                className="mt-2 block min-h-48 w-full resize-y rounded-2xl border border-line-strong bg-surface px-4 py-3 text-sm leading-6 text-ink shadow-xs outline-none placeholder:text-subtle focus:border-accent-deep focus:ring-3 focus:ring-accent-tint"
                id={textInputId}
                maxLength={100_000}
                onChange={(event) => {
                  setText(event.target.value);
                  setErrorMessage(undefined);
                }}
                placeholder={archiveCopy.upload.textPlaceholder}
                disabled={inputMode !== "text"}
                required
                value={text}
              />
              <p className="mt-2 text-xs text-subtle">
                {archiveCopy.upload.textHint}
              </p>
            </div>

            <div>
              <label
                className="text-sm font-semibold text-ink"
                htmlFor={titleInputId}
              >
                {archiveCopy.upload.titleLabel}
              </label>
              <input
                className="mt-2 block w-full rounded-xl border border-line-strong bg-surface px-4 py-3 text-sm text-ink shadow-xs outline-none placeholder:text-subtle focus:border-accent-deep focus:ring-3 focus:ring-accent-tint"
                id={titleInputId}
                maxLength={300}
                onChange={(event) => setTitle(event.target.value)}
                placeholder={archiveCopy.upload.titlePlaceholder}
                required
                type="text"
                value={title}
              />
            </div>

            <fieldset disabled={isUploading} className="min-w-0">
              <CompanyFields
                draft={companies}
                key={accepted?.document_id ?? "draft"}
              />
            </fieldset>

            <label className="grid gap-2 text-sm font-semibold text-ink">
              {archiveCopy.documentCategory.label}
              <select
                className="w-full rounded-xl border border-line-strong bg-surface px-4 py-3 text-sm font-normal text-ink shadow-xs focus:border-accent-deep focus:ring-3 focus:ring-accent-tint"
                value={documentCategory}
                onChange={(event) =>
                  setDocumentCategory(event.target.value as DocumentCategory)
                }
              >
                <DocumentCategoryOptions />
              </select>
            </label>

            <SourceAttributionFields />

            <div>
              <label
                className="text-sm font-semibold text-ink"
                htmlFor={publicationDateInputId}
              >
                {archiveCopy.upload.publicationDateLabel}
              </label>
              <input
                className="mt-2 block w-full rounded-xl border border-line-strong bg-surface px-4 py-3 text-sm text-ink shadow-xs outline-none focus:border-accent-deep focus:ring-3 focus:ring-accent-tint"
                id={publicationDateInputId}
                onChange={(event) => setPublicationDate(event.target.value)}
                type="date"
                value={publicationDate}
              />
            </div>
          </div>

          {inputMode === "pdf" && file !== undefined ? (
            <p className="mt-5 rounded-xl bg-surface-raised px-4 py-3 text-sm text-muted">
              <span className="font-semibold">
                {archiveCopy.upload.selectedFile}:
              </span>{" "}
              {file.name}
            </p>
          ) : null}

          {errorMessage !== undefined ? (
            <p
              className="mt-5 rounded-xl border border-danger-line bg-danger-tint px-4 py-3 text-sm text-danger"
              role="alert"
            >
              {errorMessage}
            </p>
          ) : null}

          <button
            className="mt-6 inline-flex w-full items-center justify-center rounded-xl bg-accent-solid px-5 py-3 text-sm font-semibold text-on-accent shadow-sm transition hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:bg-disabled sm:w-auto"
            disabled={isUploading || companies.busy || companies.reviewing}
            type="submit"
          >
            {isUploading
              ? archiveCopy.upload.submitBusy
              : archiveCopy.upload.submitIdle}
          </button>
        </form>

        <section className="rounded-xl border border-line bg-canvas p-5">
          <h3 className="text-sm font-semibold text-ink">
            {archiveCopy.processing.heading}
          </h3>

          {accepted === undefined || processing === undefined ? (
            <p className="mt-3 text-sm leading-6 text-muted">
              {archiveCopy.processing.idle}
            </p>
          ) : (
            <div className="mt-4" aria-live="polite">
              <span
                className={`inline-flex rounded-full border px-3 py-1 text-xs font-bold tracking-wide ${statusStyle(processing.state)}`}
              >
                {processing.state}
              </span>
              {processing.state === "FAILED" ? (
                <ProcessingRetry
                  key={processing.processing_run_id}
                  versionId={processing.document_version_id}
                  runId={processing.processing_run_id}
                  fallback={processingMessage(processing)}
                  onChange={(result) => {
                    setProcessing(result);
                    void monitor.current?.refresh();
                  }}
                />
              ) : (
                <p className="mt-3 text-sm leading-6 text-muted">
                  {processingMessage(processing)}
                </p>
              )}
              <details className="mt-4 text-xs text-muted">
                <summary className="cursor-pointer font-semibold focus-visible:outline-2 focus-visible:outline-accent">
                  {archiveCopy.processing.runLabel}
                </summary>
                <dl className="mt-2">
                  <div>
                    <dt className="sr-only">
                      {archiveCopy.processing.runLabel}
                    </dt>
                    <dd className="break-all font-mono">
                      {processing.processing_run_id}
                    </dd>
                  </div>
                </dl>
              </details>

              {shouldPollProcessing(processing.state) ? (
                <div className="mt-6">
                  <p className="text-sm leading-6 text-muted">
                    {archiveCopy.processing.waiting}
                  </p>
                  <div className="mt-4">
                    <button
                      className="rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm font-semibold text-muted hover:border-accent-deep focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-wait disabled:opacity-50"
                      disabled={isChecking}
                      onClick={() => void monitor.current?.refresh()}
                      type="button"
                    >
                      {isChecking
                        ? archiveCopy.processing.checking
                        : archiveCopy.processing.refresh}
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
