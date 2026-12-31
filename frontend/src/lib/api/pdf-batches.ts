import type { components } from "./generated/schema";
import { isRecord, isUuid, isProcessingRunResult } from "./response-guards.ts";
import {
  ApiProtocolError,
  requestJson,
  type FetchImplementation,
  EXTENDED_TIMEOUT_MS,
} from "./transport.ts";

export type PdfTarget = components["schemas"]["PdfTarget"];
export type BatchPreview = components["schemas"]["PdfBatchPreview"];
export type BatchResult = components["schemas"]["PdfBatchResult"];
type PdfLayoutPreview = components["schemas"]["PdfLayoutPreview"];

export const PDF_BATCH_LIMIT = 20;
const path = "/api/v1/processing-runs/pdf-batches";

export function isPdfQuote(
  v: unknown,
  versionId: string,
  runId: string,
): v is PdfLayoutPreview {
  const count = (n: unknown): n is number =>
    typeof n === "number" && Number.isSafeInteger(n) && n >= 0;
  return (
    isRecord(v) &&
    v.document_version_id === versionId &&
    v.active_run_id === runId &&
    v.preview_cost_micro_usd === 0 &&
    typeof v.can_submit === "boolean" &&
    (v.pending_run_id === null ||
      (isUuid(v.pending_run_id) &&
        v.pending_run_id !== runId &&
        !v.can_submit)) &&
    [v.preview_chunker, v.preview_config, v.embedding_config_version].every(
      (key) => typeof key === "string" && key.length > 0,
    ) &&
    count(v.current_chunks) &&
    count(v.batches) &&
    v.batches > 0 &&
    // The new text of a PDF is unknown until it is read again.
    (v.action === "reread"
      ? v.projected_chunks === null
      : count(v.projected_chunks) &&
        v.projected_chunks <= v.current_chunks &&
        v.batches <= v.projected_chunks) &&
    count(v.embedding_bytes) &&
    v.embedding_bytes > 0 &&
    count(v.single_pass_micro_usd) &&
    count(v.with_retries_micro_usd) &&
    v.with_retries_micro_usd >= v.single_pass_micro_usd &&
    count(v.remaining_micro_usd) &&
    (!v.can_submit ||
      (v.with_retries_micro_usd > 0 &&
        v.remaining_micro_usd >= v.with_retries_micro_usd))
  );
}

function selection(items: readonly PdfTarget[]) {
  if (
    items.length === 0 ||
    items.length > PDF_BATCH_LIMIT ||
    new Set(items.map((i) => i.document_version_id)).size !== items.length ||
    new Set(items.map((i) => i.expected_run)).size !== items.length ||
    !items.every((i) => isUuid(i.document_version_id) && isUuid(i.expected_run))
  )
    throw new ApiProtocolError();
  return { items };
}

function isQuote(v: unknown, targets: readonly PdfTarget[]): v is BatchPreview {
  if (
    !isRecord(v) ||
    typeof v.can_submit !== "boolean" ||
    typeof v.quote_digest !== "string" ||
    !/^[a-f0-9]{64}$/.test(v.quote_digest) ||
    !Array.isArray(v.items) ||
    v.items.length !== targets.length
  )
    return false;
  let single = 0,
    maximum = 0,
    enabled = true;
  for (const [index, target] of targets.entries()) {
    const item: unknown = v.items[index];
    if (
      !isPdfQuote(item, target.document_version_id, target.expected_run) ||
      !["layout", "embedding", "reread"].includes(item.action) ||
      typeof item.dense_index_config_version !== "string" ||
      !item.dense_index_config_version ||
      item.remaining_micro_usd !== v.remaining_micro_usd ||
      (item.action === "embedding" &&
        item.current_chunks !== item.projected_chunks)
    )
      return false;
    single += item.single_pass_micro_usd;
    maximum += item.with_retries_micro_usd;
    enabled = enabled && item.can_submit;
  }
  return (
    Number.isSafeInteger(maximum) &&
    maximum === v.with_retries_micro_usd &&
    single === v.single_pass_micro_usd &&
    typeof v.remaining_micro_usd === "number" &&
    (!v.can_submit || (enabled && maximum <= v.remaining_micro_usd))
  );
}

function isStatus(
  v: unknown,
  requestId: string,
  targets: readonly PdfTarget[],
  previous?: BatchResult,
): v is BatchResult {
  if (
    !isRecord(v) ||
    v.request_id !== requestId ||
    !Array.isArray(v.items) ||
    v.items.length !== targets.length
  )
    return false;
  const rows = v.items;
  return (
    rows.every(
      (row: unknown, i) =>
        isProcessingRunResult(row) &&
        row.document_version_id === targets[i].document_version_id &&
        row.processing_run_id !== targets[i].expected_run &&
        (!previous ||
          previous.items[i]?.processing_run_id === row.processing_run_id),
    ) && new Set(rows.map((i) => i.processing_run_id)).size === rows.length
  );
}

function post(body: unknown, signal?: AbortSignal) {
  return {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    signal,
  };
}

export function pdfBatches(fetch: FetchImplementation) {
  return {
    async preview(items: readonly PdfTarget[], signal?: AbortSignal) {
      return requestJson(
        fetch,
        path + "/preview",
        (v): v is BatchPreview => isQuote(v, items),
        post(selection(items), signal),
        EXTENDED_TIMEOUT_MS,
      );
    },
    async confirm(
      items: readonly PdfTarget[],
      quote: BatchPreview,
      requestId: string,
      signal?: AbortSignal,
    ) {
      if (!isUuid(requestId) || !isQuote(quote, items) || !quote.can_submit)
        throw new ApiProtocolError();
      const input: components["schemas"]["ConfirmPdfBatch"] = {
        ...selection(items),
        request_id: requestId,
        confirmed: true,
        quote_digest: quote.quote_digest,
        with_retries_micro_usd: quote.with_retries_micro_usd,
      };
      return requestJson(
        fetch,
        path,
        (v): v is BatchResult => isStatus(v, requestId, items),
        post(input, signal),
        EXTENDED_TIMEOUT_MS,
      );
    },
    async status(
      items: readonly PdfTarget[],
      requestId: string,
      previous?: BatchResult,
      signal?: AbortSignal,
    ) {
      if (!isUuid(requestId)) throw new ApiProtocolError();
      return requestJson(
        fetch,
        path + "/" + requestId,
        (v): v is BatchResult => isStatus(v, requestId, items, previous),
        { signal },
      );
    },
  };
}
