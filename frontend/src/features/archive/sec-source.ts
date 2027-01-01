import type { EvidenceSpanResult } from "../../lib/api/contracts.ts";
import {
  isNonNegativeInteger,
  isRecord,
  isSecCitation,
  isUuid,
} from "../../lib/api/response-guards.ts";
import { ApiProtocolError, requestJson } from "../../lib/api/transport.ts";
import { verifyTextAnchor } from "./source-anchor.ts";

interface Block {
  ordinal: number;
  kind: "PARAGRAPH" | "LIST_ITEM" | "TABLE" | "HEADING";
  text: string;
  continues_paragraph: boolean;
}

interface TableCell {
  title: string;
  unit: string | null;
  section: string | null;
  row: string;
  columns: string[];
  value: string;
}

// Private 7.9 contract. These routes are absent from the production OpenAPI schema.
interface SecView {
  citation: EvidenceSpanResult;
  answer_id: string | null;
  is_current_version: boolean;
  version_number: number;
  accession_number: string;
  document_type: string;
  block: Block;
  before: Block | null;
  after: Block | null;
  table_cell: TableCell | null;
  period_line: string | null;
  withheld_blocks: number;
  omitted_images: number;
  gap_before: boolean;
  gap_after: boolean;
}

function isBlock(value: unknown): value is Block {
  return (
    isRecord(value) &&
    isNonNegativeInteger(value.ordinal) &&
    value.ordinal < 20000 &&
    typeof value.text === "string" &&
    value.text.trim().length > 0 &&
    Array.from(value.text).length <= 4000 &&
    typeof value.continues_paragraph === "boolean" &&
    (value.kind === "PARAGRAPH" ||
      value.kind === "LIST_ITEM" ||
      value.kind === "HEADING" ||
      value.kind === "TABLE")
  );
}

function isTableCell(value: unknown): value is TableCell {
  return (
    isRecord(value) &&
    typeof value.title === "string" &&
    (value.unit === null || typeof value.unit === "string") &&
    (value.section === null || typeof value.section === "string") &&
    typeof value.row === "string" &&
    value.row.length > 0 &&
    Array.isArray(value.columns) &&
    value.columns.every((label) => typeof label === "string") &&
    typeof value.value === "string" &&
    value.value.length > 0
  );
}

function isView(value: unknown): value is SecView {
  if (
    !isRecord(value) ||
    !isSecCitation(value.citation) ||
    !isBlock(value.block)
  )
    return false;
  const { before, after, block } = value;
  return (
    (value.answer_id === null || isUuid(value.answer_id)) &&
    typeof value.is_current_version === "boolean" &&
    isNonNegativeInteger(value.version_number) &&
    value.version_number > 0 &&
    typeof value.accession_number === "string" &&
    /^\d{10}-\d{2}-\d{6}$/.test(value.accession_number) &&
    typeof value.document_type === "string" &&
    value.document_type.length > 0 &&
    value.document_type.length <= 64 &&
    (value.table_cell === null ||
      (block.kind === "TABLE" && isTableCell(value.table_cell))) &&
    (value.period_line === null ||
      (block.kind !== "TABLE" &&
        typeof value.period_line === "string" &&
        value.period_line.trim().length > 0)) &&
    isNonNegativeInteger(value.withheld_blocks) &&
    isNonNegativeInteger(value.omitted_images) &&
    typeof value.gap_before === "boolean" &&
    typeof value.gap_after === "boolean" &&
    value.withheld_blocks >=
      Number(value.gap_before) + Number(value.gap_after) &&
    (before === null
      ? value.gap_before === block.ordinal > 0
      : !value.gap_before &&
        isBlock(before) &&
        before.ordinal === block.ordinal - 1) &&
    (after === null ||
      (!value.gap_after &&
        isBlock(after) &&
        after.ordinal === block.ordinal + 1))
  );
}

export function secViewerPath(scope: string, id: string) {
  if (!isUuid(id) || !(scope === "incognito" || isUuid(scope)))
    throw new ApiProtocolError();
  return `/answers/${scope}/sources/${id}`;
}

export async function readSecSource(
  scope: string,
  id: string,
  signal: AbortSignal,
) {
  const path = secViewerPath(scope, id);
  const temporary = scope === "incognito";
  const endpoint = temporary ? "incognito" : "answers/" + scope;
  const view = await requestJson(
    fetch,
    `/api/v1/${endpoint}/evidence-spans/${id}`,
    isView,
    { signal, cache: "no-store", redirect: "error", mode: "same-origin" },
  );
  const citation = view.citation;
  if (
    view.answer_id !== (temporary ? null : scope) ||
    (temporary && !view.is_current_version) ||
    citation.evidence_span_id !== id ||
    citation.viewer_url !== (temporary ? "/sources/" + id : path)
  )
    throw new ApiProtocolError();
  const anchor = await verifyTextAnchor({
    original: view.block.text,
    startCharacter: citation.start_character,
    endCharacter: citation.end_character,
    exactText: citation.exact_text,
    textSha256: citation.text_sha256,
  });
  signal.throwIfAborted();
  return { ...view, anchor, citation: { ...citation, viewer_url: path } };
}

export type VerifiedSecSource = Awaited<ReturnType<typeof readSecSource>>;
