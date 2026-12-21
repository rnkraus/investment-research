import { ApiRequestError, type apiClient } from "../../lib/api/client.ts";
import type { ImportStatus } from "./sec-progress.ts";

type RecoveryApi = Pick<
  typeof apiClient.sec,
  "limits" | "importStatus" | "retryImport"
>;

// Positions belong to the original manifest. Purge can leave gaps in the list.
export function eligiblePositions(status: ImportStatus) {
  return status.items
    .filter((item) => item.can_retry)
    .map((item) => item.position);
}

export async function retrySelection(
  api: RecoveryApi,
  importId: string,
  positions: readonly number[],
  signal: AbortSignal,
) {
  if (!positions.length || new Set(positions).size !== positions.length)
    return "changed";
  let sent = false;
  try {
    const limits = await api.limits(signal);
    signal.throwIfAborted();
    if (limits?.availability !== "ready") return "unavailable";
    const current = await api.importStatus(importId, signal);
    signal.throwIfAborted();
    const eligible = eligiblePositions(current);
    if (!positions.every((position) => eligible.includes(position)))
      return "changed";

    sent = true;
    await api.retryImport(importId, { positions }, signal);
    return "accepted";
  } catch (error) {
    signal.throwIfAborted();
    if (!sent) return "checkFailed";
    if (error instanceof ApiRequestError) {
      switch (error.status) {
        case 404:
        case 409:
          return "changed";
        case 429:
          return "capacity";
        case 503:
          return "unavailable";
        case 400:
        case 403:
        case 422:
          return "rejected";
      }
    }
    // A lost response can follow a committed retry. Only read status afterwards.
    return "uncertain";
  }
}
