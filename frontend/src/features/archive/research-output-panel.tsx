"use client";

import { UsageDetails } from "./usage-details";
import { useState } from "react";

import type {
  DocumentCatalogEntry,
  ResearchContextSummary,
  ResearchPromptExport,
  RetrievalUsage,
} from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { pageLocation } from "./page-location";
import {
  copyText,
  describeContextGaps,
  exactRequestJson,
  formatRetrievalUsage,
  missingApiRequestReason,
  promptExportFiles,
  publishedLabel,
  sourceLocationHref,
  type DownloadFile,
} from "./research-output";

const copy = archiveCopy.researchOutput;
const buttonClass =
  "rounded-lg border border-line-strong bg-surface px-3 py-1.5 text-sm font-semibold text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent";

function OutputSummary({
  context,
  usage,
}: {
  readonly context: ResearchContextSummary;
  readonly usage: RetrievalUsage;
}) {
  const gaps = describeContextGaps(context);
  return (
    <div className="text-xs leading-5 text-muted">
      <p>
        {copy.sourceCount(context.sources.length)} ·{" "}
        {usage.summary ? (
          <>
            {copy.usage.recordedPrefix} · <UsageDetails usage={usage.summary} />
          </>
        ) : (
          formatRetrievalUsage(usage)
        )}
      </p>
      <p>{copy.skippedSteps}</p>
      {gaps.length > 0 ? (
        <ul className="mt-2 list-disc pl-5 text-warning">
          {gaps.map((gap) => (
            <li key={gap}>{gap}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function CopyButton({ text }: { readonly text: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");
  return (
    <span className="inline-flex items-center gap-2">
      <button
        className={buttonClass}
        onClick={() => {
          void copyText(text).then((copied) =>
            setStatus(copied ? "copied" : "failed"),
          );
        }}
        type="button"
      >
        {copy.export.copy}
      </button>
      <span className="text-xs text-muted" role="status">
        {status === "copied"
          ? copy.export.copied
          : status === "failed"
            ? copy.export.copyFailed
            : null}
      </span>
    </span>
  );
}

function downloadFile(file: DownloadFile) {
  const url = URL.createObjectURL(
    new Blob([file.content], { type: file.mediaType }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = file.filename;
  link.click();
  URL.revokeObjectURL(url);
}

function PromptBlock({
  heading,
  description,
  text,
  tokens,
  download,
}: {
  readonly heading: string;
  readonly description: string;
  readonly text: string;
  readonly tokens: number;
  readonly download: { readonly label: string; readonly file: DownloadFile };
}) {
  return (
    <section className="mt-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="font-semibold text-ink">{heading}</h4>
        <span className="text-xs text-muted">{copy.export.tokens(tokens)}</span>
      </div>
      <p className="mt-1 text-xs text-muted">{description}</p>
      <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-canvas p-3 text-xs leading-5 text-ink">
        {text}
      </pre>
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <CopyButton text={text} />
        <button
          className={buttonClass}
          onClick={() => downloadFile(download.file)}
          type="button"
        >
          {download.label}
        </button>
      </div>
    </section>
  );
}

export function PromptExportPanel({
  promptExport,
  usage,
}: {
  readonly promptExport: ResearchPromptExport;
  readonly usage: RetrievalUsage;
}) {
  const [markdownFile, jsonFile] = promptExportFiles(promptExport);
  const requestJson = exactRequestJson(promptExport);
  const missingReason = missingApiRequestReason(promptExport);
  return (
    <article
      className="rounded-2xl border border-line bg-surface p-5"
      data-testid="prompt-export"
    >
      <h3 className="text-lg font-semibold text-ink">{copy.export.heading}</h3>
      <OutputSummary context={promptExport.context} usage={usage} />
      <p className="mt-3 rounded-xl border border-warning-line bg-warning-tint px-4 py-3 text-sm text-warning">
        {copy.export.unverified} {copy.export.dataNotice}
      </p>
      <PromptBlock
        description={copy.export.chatDescription}
        download={{ label: copy.export.downloadMarkdown, file: markdownFile }}
        heading={copy.export.chatHeading}
        text={promptExport.chat_prompt}
        tokens={promptExport.chat_prompt_estimated_tokens}
      />
      {requestJson !== undefined &&
      jsonFile !== undefined &&
      promptExport.exact_api_request_estimated_tokens != null ? (
        <PromptBlock
          description={copy.export.apiDescription}
          download={{ label: copy.export.downloadJson, file: jsonFile }}
          heading={copy.export.apiHeading}
          text={requestJson}
          tokens={promptExport.exact_api_request_estimated_tokens}
        />
      ) : (
        <section className="mt-5">
          <h4 className="font-semibold text-ink">{copy.export.apiHeading}</h4>
          <p className="mt-1 text-sm text-muted">{missingReason}</p>
        </section>
      )}
    </article>
  );
}

export function SourcesOnlyPanel({
  context,
  usage,
  documents,
}: {
  readonly context: ResearchContextSummary;
  readonly usage: RetrievalUsage;
  readonly documents: readonly DocumentCatalogEntry[];
}) {
  const labels = copy.sources;
  return (
    <article
      className="rounded-2xl border border-line bg-surface p-5"
      data-testid="sources-only"
    >
      <h3 className="text-lg font-semibold text-ink">{labels.heading}</h3>
      <OutputSummary context={context} usage={usage} />
      <p className="mt-3 rounded-xl border border-warning-line bg-warning-tint px-4 py-3 text-sm text-warning">
        {labels.notice}
      </p>
      {context.sources.length === 0 ? (
        <p className="mt-4 text-sm text-muted">{labels.empty}</p>
      ) : (
        <ol className="mt-4 space-y-4">
          {context.sources.map((hit) => {
            const href = sourceLocationHref(hit);
            const title =
              hit.document_title ??
              documents.find(
                (document) => document.document_id === hit.document_id,
              )?.title ??
              labels.untitled;
            return (
              <li
                className="rounded-xl border border-line bg-canvas p-4"
                key={hit.retrieval_candidate_id}
              >
                <p className="break-words text-sm font-semibold text-ink">
                  {hit.scope && archiveCopy.focus[hit.scope] + " · "}
                  {labels.rank} {hit.rank} · {title}
                </p>
                <p className="mt-1 text-xs text-muted">
                  {hit.page_number != null
                    ? pageLocation(
                        labels.page,
                        hit.page_number,
                        hit.source_locator_kind,
                      )
                    : hit.source_locator_kind === "HTML_BLOCK"
                      ? archiveCopy.catalog.html
                      : labels.textSource}
                  {" · "}
                  {publishedLabel(hit)}
                  {" · "}
                  {labels.origin} {labels.origins[hit.origin]}
                </p>
                <p className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface p-3 text-sm leading-6 text-ink">
                  {hit.text}
                </p>
                {href && (
                  <a
                    className="mt-3 inline-block text-sm font-semibold text-accent underline underline-offset-4"
                    href={href}
                    rel="noreferrer"
                    target="_blank"
                  >
                    {labels.openSource}
                  </a>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </article>
  );
}
