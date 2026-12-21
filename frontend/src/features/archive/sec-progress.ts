import type { SecSchema } from "../../lib/api/client.ts";
import { shouldPollProcessing } from "./processing-state.ts";

export type ImportStatus = SecSchema["SecImportStatusView"];
export type ImportItem = SecSchema["SecImportStatusItem"];

export function archived(item: ImportItem) {
  return item.status === "CAPTURED" || item.status === "ALREADY_PRESENT";
}

// Only changes visible in the catalog invalidate a page, regardless of how
// often attempts, errors or scheduled retry times change in the same job.
export function archiveSnapshot({ items }: ImportStatus) {
  return items
    .filter(archived)
    .map((item) =>
      [item.document_id, item.document_version_id, item.processing_state].join(
        ":",
      ),
    )
    .join(",");
}

export function importProgress({ counts, items }: ImportStatus) {
  const saved = counts.captured + counts.already_present;
  return {
    total: items.length,
    settled: saved + counts.failed,
    saved,
    searchable: items.filter((item) => item.processing_state === "SEARCHABLE")
      .length,
    processingFailed: items.filter((item) => item.processing_state === "FAILED")
      .length,
  };
}

// The import can settle before any of its saved versions finish indexing.
export function nextImportCheck(
  { counts, items }: ImportStatus,
  now = Date.now(),
) {
  if (counts.pending || counts.running) return 2_000;
  let delay: number | null = null;
  for (const item of items) {
    if (
      archived(item) &&
      shouldPollProcessing(item.processing_state ?? undefined)
    ) {
      if (item.processing_state !== null) return 2_000;
      // Some saved versions have no processing run visible yet.
      delay = Math.min(delay ?? Infinity, 10_000);
    }
    if (item.status === "RETRY_WAIT" && item.retry_at) {
      // Only observe the scheduled retry. The worker owns its execution.
      delay = Math.min(
        delay ?? 30_000,
        Math.max(2_000, Date.parse(item.retry_at) - now),
      );
    }
  }
  return delay;
}
