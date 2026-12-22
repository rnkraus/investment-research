import type { components } from "./generated/sec-schema";
import {
  isRecord,
  isUuid,
  isNonNegativeInteger as count,
  isNonEmptyString,
} from "./response-guards.ts";
import {
  ApiProtocolError,
  requestJson,
  type FetchImplementation,
} from "./transport.ts";

export type ReadingPage = components["schemas"]["SecReadingPage"];
type Block = components["schemas"]["ReadingBlock"];
export type ReadingSource =
  | { version: string; run: string }
  | {
      version: string;
      answer: string | null;
      reference: string;
      ordinal: number;
      text: string;
    };

function endpoint(source: ReadingSource) {
  if (!isUuid(source.version)) throw new ApiProtocolError();
  if ("run" in source) {
    if (!isUuid(source.run)) throw new ApiProtocolError();
    return (
      "/api/v1/document-versions/" + source.version + "/reading/" + source.run
    );
  }
  if (
    !isUuid(source.reference) ||
    (source.answer !== null && !isUuid(source.answer))
  )
    throw new ApiProtocolError();
  return (
    "/api/v1/" +
    (source.answer === null ? "incognito" : "answers/" + source.answer) +
    "/evidence-spans/" +
    source.reference +
    "/reading"
  );
}

function isBlock(b: unknown): b is Block {
  return (
    isRecord(b) &&
    count(b.ordinal) &&
    (b.standard_section === undefined ||
      typeof b.standard_section === "boolean") &&
    typeof b.continues_paragraph === "boolean" &&
    isNonEmptyString(b.text) &&
    b.text.length <= 8000 &&
    Array.from(b.text).length <= 4000 &&
    (b.kind === "TABLE"
      ? Array.isArray(b.cell) &&
        b.cell.length === 3 &&
        b.cell.every((n) => count(n) && n > 0 && n <= 100000)
      : (b.kind === "PARAGRAPH" ||
          b.kind === "HEADING" ||
          b.kind === "LIST_ITEM") &&
        b.cell === null)
  );
}

function sameUnit(a: Block, b: Block) {
  return (
    !!a.standard_section === !!b.standard_section &&
    a.kind === b.kind &&
    a.kind !== "HEADING" &&
    String(a.cell) === String(b.cell)
  );
}

function validPage(
  v: unknown,
  source: ReadingSource,
  page?: number,
): v is ReadingPage {
  if (
    !isRecord(v) ||
    v.document_version_id !== source.version ||
    !isUuid(v.processing_run_id) ||
    ("run" in source && v.processing_run_id !== source.run) ||
    !isNonEmptyString(v.parser) ||
    !count(v.published_blocks) ||
    !count(v.withheld_blocks) ||
    v.published_blocks + v.withheld_blocks > 20000 ||
    !count(v.omitted_images) ||
    !count(v.page) ||
    !count(v.pages) ||
    v.page >= v.pages ||
    v.pages > v.published_blocks ||
    (page !== undefined && v.page !== page) ||
    (page === undefined && "run" in source && v.page !== 0) ||
    !(v.page === 0 ? v.previous_ordinal === -1 : count(v.previous_ordinal)) ||
    !Array.isArray(v.blocks) ||
    !v.blocks.length ||
    v.blocks.length > 400 ||
    v.blocks.length + v.pages - 1 > v.published_blocks ||
    (v.pages === 1 && v.blocks.length !== v.published_blocks)
  )
    return false;
  let previous = Number(v.previous_ordinal);
  let prior: Block | undefined;
  for (const b of v.blocks) {
    if (
      !isBlock(b) ||
      b.ordinal <= previous ||
      b.ordinal >= v.published_blocks + v.withheld_blocks ||
      (b.continues_paragraph && (previous < 0 || b.ordinal !== previous + 1))
    )
      return false;
    if (b.continues_paragraph && prior && !sameUnit(prior, b)) return false;
    prior = b;
    previous = b.ordinal;
  }
  if (
    "reference" in source &&
    page === undefined &&
    !v.blocks.some(
      (b) => b.ordinal === source.ordinal && b.text === source.text,
    )
  )
    return false;
  return true;
}

export async function readPage(
  send: FetchImplementation,
  source: ReadingSource,
  signal: AbortSignal,
  page?: number,
) {
  if (page !== undefined && !count(page)) throw new ApiProtocolError();
  const path = endpoint(source) + (page === undefined ? "" : "?page=" + page);
  return requestJson(send, path, (value) => validPage(value, source, page), {
    signal,
    cache: "no-store",
    mode: "same-origin",
    redirect: "error",
    method: "GET",
  });
}

// Loaded pages must form one contiguous window in a single immutable run.
export function joinPages(pages: readonly ReadingPage[], next: ReadingPage) {
  const first = pages[0],
    last = pages.at(-1);
  if (!first || !last) return [next];
  const prepend = next.page === first.page - 1;
  if (
    next.processing_run_id !== first.processing_run_id ||
    next.document_version_id !== first.document_version_id ||
    next.parser !== first.parser ||
    next.pages !== first.pages ||
    next.published_blocks !== first.published_blocks ||
    next.withheld_blocks !== first.withheld_blocks ||
    next.omitted_images !== first.omitted_images ||
    (prepend
      ? first.previous_ordinal !== next.blocks.at(-1)?.ordinal
      : next.page !== last.page + 1 ||
        next.previous_ordinal !== last.blocks.at(-1)?.ordinal)
  )
    throw new ApiProtocolError();
  const before = prepend ? next.blocks.at(-1) : last.blocks.at(-1);
  const after = prepend ? first.blocks[0] : next.blocks[0];
  if (after.continues_paragraph && (!before || !sameUnit(before, after)))
    throw new ApiProtocolError();
  const result = prepend ? [next, ...pages] : [...pages, next];
  const loaded = result.reduce((n, p) => n + p.blocks.length, 0);
  if (
    loaded > first.published_blocks ||
    (result.length === first.pages && loaded !== first.published_blocks)
  )
    throw new ApiProtocolError();
  return result;
}
