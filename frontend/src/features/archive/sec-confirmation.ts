import { ApiRequestError, type SecSchema } from "../../lib/api/client.ts";
import { groups, type Draft } from "./sec-selection.ts";

export type PendingImport = {
  readonly kind: "pending";
  readonly requestId: string;
  readonly items: Draft;
};

export type SecReceipt =
  | PendingImport
  | {
      readonly kind: "accepted";
      readonly importId: string;
      readonly count: number;
    };

// Keep the original display order and an independent copy of the six identifiers.
// Neither a new index response nor an edit to the draft can alter a replay.
export function snapshot(items: Draft): PendingImport {
  if (!items.length) throw new Error("Cannot confirm an empty selection");
  return {
    kind: "pending",
    requestId: crypto.randomUUID(),
    items: structuredClone(items),
  };
}

export function importRequest(
  pending: PendingImport,
): SecSchema["SecImportRequest"] {
  return {
    request_id: pending.requestId,
    selections: pending.items.map((item) => item.source),
    company_groups: groups(pending.items),
  };
}

// A timeout, malformed success or server error can follow a committed transaction.
export function rejection(error: unknown) {
  if (!(error instanceof ApiRequestError)) return;
  switch (error.status) {
    case 409:
      return "conflict";
    case 429:
      return "capacity";
    case 400:
    case 403:
    case 404:
    case 413:
    case 415:
    case 422:
      return "rejected";
  }
}
