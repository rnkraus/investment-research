import type { components } from "./generated/schema";
import {
  isRecord,
  isUuid,
  isNonEmptyString,
  isNonNegativeInteger,
} from "./response-guards.ts";
import {
  ApiProtocolError,
  requestError,
  requestJson,
  withRequestTimeout,
} from "./transport.ts";
import { isResearchUsageSummary } from "./research-stream.ts";

type Schema = components["schemas"];
export type Conversation = Schema["ConversationDetail"];
export type Summary = Schema["ConversationSummary"];
export type Turn = Schema["ConversationTurnResult"];
export type Preview = Schema["ConversationPreview"];
export type Scope = Schema["ResearchRequestContext"];
export type Admission = Schema["ResearchTurnEvent"];
const base = "/api/v1/conversations";

function summary(value: unknown): value is Summary {
  return (
    isRecord(value) &&
    isUuid(value.id) &&
    isNonEmptyString(value.title) &&
    [value.created_at, value.last_activity_at].every(
      (x) => typeof x === "string" && Number.isFinite(Date.parse(x)),
    )
  );
}
function page(value: unknown): value is Schema["ConversationPage"] {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(summary) &&
    (value.next_cursor == null || isNonEmptyString(value.next_cursor))
  );
}
function validSelection(values: unknown, valid: (value: unknown) => boolean) {
  return (
    values === undefined ||
    (Array.isArray(values) &&
      values.length <= 20 &&
      values.every(valid) &&
      new Set(values).size === values.length)
  );
}

function scope(value: unknown): value is Scope {
  return (
    isRecord(value) &&
    Array.isArray(value.document_ids) &&
    value.document_ids.every(isUuid) &&
    (value.focus_document_ids == null ||
      (Array.isArray(value.focus_document_ids) &&
        value.focus_document_ids.length <= 3 &&
        value.focus_document_ids.every(isUuid))) &&
    (value.company_id == null || isUuid(value.company_id)) &&
    validSelection(value.company_ids, isUuid) &&
    validSelection(value.source_authors, isNonEmptyString) &&
    validSelection(value.source_handles, isNonEmptyString) &&
    [
      value.published_from,
      value.published_to,
      value.source_attribution,
      value.cutoff_at,
    ].every((x) => x == null || typeof x === "string") &&
    (value.source_attribution_kind == null ||
      value.source_attribution_kind === "handle" ||
      value.source_attribution_kind === "author") &&
    isNonEmptyString(value.temporal_mode)
  );
}
function validWarnings(answer: Record<string, unknown>, outcome: unknown) {
  const warnings = answer.support_warnings;
  if (warnings === undefined) return true;
  if (
    !Array.isArray(warnings) ||
    !Array.isArray(answer.statements) ||
    !(
      outcome === "REJECTED" ||
      (outcome === "ANSWERED" && answer.coverage === "PARTIAL")
    )
  )
    return false;
  const count = warnings.length + answer.statements.length;
  let previous = -1;
  for (const warning of warnings) {
    if (
      !isRecord(warning) ||
      !isNonNegativeInteger(warning.ordinal) ||
      warning.ordinal <= previous ||
      warning.ordinal >= count ||
      !isNonEmptyString(warning.text) ||
      !isNonEmptyString(warning.reason) ||
      !Array.isArray(warning.passages) ||
      !warning.passages.length ||
      !warning.passages.every(
        (p: unknown) =>
          isRecord(p) &&
          isNonEmptyString(p.title) &&
          isNonEmptyString(p.text) &&
          (p.page_number === null ||
            (isNonNegativeInteger(p.page_number) && p.page_number > 0)),
      )
    )
      return false;
    previous = warning.ordinal;
  }
  return true;
}

function turn(value: unknown, index: number): value is Turn {
  if (
    !isRecord(value) ||
    !isUuid(value.id) ||
    value.ordinal !== index ||
    !isNonEmptyString(value.created_at) ||
    !["answer", "sources_only", "prompt_export"].some((s) => s === value.mode)
  )
    return false;
  if (value.outcome === "ANSWER_UNAVAILABLE" && value.question === null)
    return (
      value.answer === null &&
      value.context === null &&
      value.search_question === null &&
      value.usage === null
    );
  if (value.outcome === "REMOVED")
    return (
      value.state === "REMOVED" &&
      value.question === null &&
      value.answer === null &&
      value.search_question === null &&
      value.context === null &&
      value.research_request_id === null &&
      value.usage === null
    );
  if (
    !isUuid(value.research_request_id) ||
    !isNonEmptyString(value.question) ||
    (value.search_question != null && !isNonEmptyString(value.search_question))
  )
    return false;
  if (
    value.context !== null &&
    (!isRecord(value.context) ||
      typeof value.context.restorable !== "boolean" ||
      !scope(value.context.filters))
  )
    return false;
  const usage = value.usage;
  if (
    usage !== null &&
    (!isRecord(usage) ||
      !["RECORDED", "NONE_RECORDED", "UNAVAILABLE"].some(
        (s) => s === usage.status,
      ) ||
      (usage.summary != null && !isResearchUsageSummary(usage.summary)))
  )
    return false;
  const a = value.answer;
  if (isRecord(a) && !validWarnings(a, value.outcome)) return false;
  if (value.outcome === "ANSWERED") {
    return (
      value.state === "COMPLETED" &&
      isRecord(a) &&
      value.output_retained === true &&
      (a.coverage === null ||
        a.coverage === "COMPLETE" ||
        a.coverage === "PARTIAL" ||
        a.coverage === "CONFLICTING") &&
      a.validation === "VALIDATED" &&
      Array.isArray(a.statements) &&
      a.statements.length > 0 &&
      a.statements.every(
        (s: unknown) =>
          isRecord(s) &&
          isUuid(s.statement_id) &&
          isNonEmptyString(s.text) &&
          Array.isArray(s.citations) &&
          s.citations.some(
            (c: unknown) => isRecord(c) && c.relationship === "SUPPORTS",
          ) &&
          s.citations.every(
            (c: unknown) =>
              isRecord(c) &&
              isUuid(c.evidence_span_id) &&
              (c.sec_source == null || isUuid(c.sec_source)) &&
              (c.relationship === "SUPPORTS" || c.relationship === "CONFLICTS"),
          ),
      )
    );
  }
  return (
    [
      "RUNNING",
      "FAILED",
      "INTERRUPTED",
      "INSUFFICIENT",
      "REJECTED",
      "OUTPUT_NOT_RETAINED",
      "ANSWER_UNAVAILABLE",
    ].some((s) => s === value.outcome) &&
    (a === null ||
      (isRecord(a) &&
        ((value.outcome === "INSUFFICIENT" &&
          a.validation === "INSUFFICIENT") ||
          (value.outcome === "REJECTED" && a.validation === "REJECTED")) &&
        Array.isArray(a.statements) &&
        a.statements.length === 0 &&
        (a.insufficient_message == null ||
          typeof a.insufficient_message === "string")))
  );
}

export function isConversation(value: unknown): value is Conversation {
  if (
    !isRecord(value) ||
    !Array.isArray(value.turns) ||
    !value.turns.every(turn)
  )
    return false;
  const requests = value.turns
    .map((t) => t.research_request_id)
    .filter(Boolean);
  if (new Set(requests).size !== requests.length) return false;
  return (
    new Set(value.turns.map((t) => t.id)).size === value.turns.length &&
    summary(value)
  );
}
function preview(value: unknown): value is Preview {
  if (
    !isRecord(value) ||
    !isNonNegativeInteger(value.expected_ordinal) ||
    !isNonEmptyString(value.preview_token) ||
    !/^[a-f0-9]{64}$/.test(value.preview_token) ||
    (value.rewrite_eligible !== undefined &&
      typeof value.rewrite_eligible !== "boolean") ||
    !isRecord(value.resolution)
  )
    return false;
  const r = value.resolution;
  return (
    resolution(r) &&
    (value.rewrite_eligible !== true ||
      (r.decision === "CLARIFICATION_REQUIRED" &&
        r.clarification === "AMBIGUOUS_REFERENCE"))
  );
}
function resolution(r: unknown): r is Preview["resolution"] {
  return (
    isRecord(r) &&
    isNonEmptyString(r.original_question) &&
    (r.decision === "CLARIFICATION_REQUIRED"
      ? isNonEmptyString(r.clarification) && r.search_question === null
      : (r.decision === "RESOLVED" || r.decision === "STANDALONE") &&
        isNonEmptyString(r.search_question) &&
        scope(r.scope))
  );
}
function incognitoResolution(
  value: unknown,
): value is Schema["IncognitoResolution"] {
  return (
    resolution(value) &&
    (!("rewrite_usage" in value) ||
      value.rewrite_usage == null ||
      isResearchUsageSummary(value.rewrite_usage))
  );
}

function path(id: string) {
  if (!isUuid(id)) throw new ApiProtocolError();
  return base + "/" + id;
}
function json(
  method: string,
  body: unknown,
  signal?: AbortSignal,
): RequestInit {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    signal,
    cache: "no-store",
  };
}
export function conversationApi(fetcher: typeof fetch) {
  return {
    list(cursor?: string, signal?: AbortSignal) {
      return requestJson(
        fetcher,
        base + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""),
        page,
        { signal, cache: "no-store" },
      );
    },
    async read(id: string, signal?: AbortSignal) {
      const detail = await requestJson(fetcher, path(id), isConversation, {
        signal,
        cache: "no-store",
      });
      if (detail.id !== id) throw new ApiProtocolError();
      return detail;
    },
    async rename(id: string, title: string) {
      const updated = await requestJson(
        fetcher,
        path(id),
        summary,
        json("PATCH", { title }),
      );
      if (updated.id !== id) throw new ApiProtocolError();
      return updated;
    },
    async remove(id: string) {
      await withRequestTimeout(undefined, 30000, async (signal) => {
        const response = await fetcher(path(id), { method: "DELETE", signal });
        if (!response.ok) throw await requestError(response);
        if (response.status !== 204) throw new ApiProtocolError();
      });
    },
    async resolveIncognito(
      input: Schema["ResolveIncognitoInput"],
      signal?: AbortSignal,
    ) {
      const result = await requestJson(
        fetcher,
        base + "/incognito/resolve",
        incognitoResolution,
        json("POST", input, signal),
      );
      if (result.original_question !== input.question.trim())
        throw new ApiProtocolError();
      return result;
    },
    async resolve(
      id: string,
      input: Schema["ResolveConversationInput"],
      signal?: AbortSignal,
    ) {
      const result = await requestJson(
        fetcher,
        path(id) + "/resolve",
        preview,
        json("POST", input, signal),
      );
      if (
        result.expected_ordinal !== input.expected_ordinal ||
        result.resolution.original_question !== input.question.trim()
      )
        throw new ApiProtocolError();
      return result;
    },
  };
}
