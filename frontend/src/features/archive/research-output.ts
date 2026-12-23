import type {
  ResearchContextSummary,
  ResearchPromptExport,
  ResearchSourceHit,
  RetrievalUsage,
} from "../../lib/api/client.ts";
import { archiveCopy } from "./copy.ts";
import { formatResearchUsage } from "./research-request.ts";

const copy = archiveCopy.researchOutput;

export interface DownloadFile {
  readonly filename: string;
  readonly mediaType: string;
  readonly content: string;
}

/** Label retrieval costs; unknown costs are named, never shown as zero. */
export function formatRetrievalUsage(usage: RetrievalUsage): string {
  if (usage.status === "UNAVAILABLE") {
    return copy.usage.unavailable;
  }
  if (usage.status === "NONE_RECORDED" || usage.summary == null) {
    return copy.usage.noneRecorded;
  }
  return `${copy.usage.recordedPrefix} · ${formatResearchUsage(usage.summary)}`;
}

/** Name every reason the final context differs from the best case. */
export function describeContextGaps(
  context: ResearchContextSummary,
): readonly string[] {
  return (context.fallback_reasons ?? []).map((reason) =>
    reason === "SOURCES_TRIMMED_TO_BUDGET"
      ? copy.trimmed(context.trimmed_source_count)
      : copy.fallbacks[reason],
  );
}

/** Link to the original version, at the hit's page when the original is paginated. */
export function sourceLocationHref(hit: ResearchSourceHit): string | undefined {
  if (hit.source_locator_kind === "HTML_BLOCK") return undefined;
  const path = `/documents/${encodeURIComponent(hit.document_id)}/versions/${encodeURIComponent(hit.document_version_id)}`;
  return hit.source_locator_kind === "PDF_PAGE" && hit.page_number != null
    ? `${path}?page=${hit.page_number}`
    : path;
}

/** Show the publication date only; it is never a reporting period. */
export function publishedLabel(hit: ResearchSourceHit): string {
  return hit.published_at == null
    ? copy.sources.publishedUnknown
    : `${copy.sources.published} ${hit.published_at.slice(0, 10)}`;
}

/** Explain why an export has no exact API request. */
export function missingApiRequestReason(
  promptExport: ResearchPromptExport,
): string | undefined {
  if (promptExport.exact_api_request !== null) {
    return undefined;
  }
  return promptExport.context.sources.length === 0
    ? copy.export.apiUnavailable
    : copy.export.apiNotRenderable;
}

/** Serialize the exact API request exactly as exported, for display and download. */
export function exactRequestJson(
  promptExport: ResearchPromptExport,
): string | undefined {
  return promptExport.exact_api_request === null
    ? undefined
    : `${JSON.stringify(promptExport.exact_api_request, null, 2)}\n`;
}

/** Build the Markdown and JSON downloads; filenames carry only the request ID. */
export function promptExportFiles(
  promptExport: ResearchPromptExport,
): readonly DownloadFile[] {
  const stem = `research-${promptExport.context.research_request_id}`;
  const files: DownloadFile[] = [
    {
      filename: `${stem}-prompt.md`,
      mediaType: "text/markdown;charset=utf-8",
      content: promptExport.chat_prompt,
    },
  ];
  const json = exactRequestJson(promptExport);
  if (json !== undefined) {
    files.push({
      filename: `${stem}-api-request.json`,
      mediaType: "application/json;charset=utf-8",
      content: json,
    });
  }
  return files;
}

interface ClipboardWriter {
  readonly writeText?: (text: string) => Promise<void>;
}

/** Copy text and report success; a missing API, a throw, or a rejection all report failure. */
export async function copyText(
  text: string,
  clipboard: ClipboardWriter | undefined = globalThis.navigator?.clipboard,
): Promise<boolean> {
  if (typeof clipboard?.writeText !== "function") {
    return false;
  }
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
