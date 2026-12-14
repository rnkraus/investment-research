import {
  type ResearchStreamEvent,
  type ResearchRejectionDiagnostic,
  type ResearchUsageSummary,
  type RetrievalContextSource,
} from "./contracts.ts";
import {
  isRecord,
  isUuid,
  isNonEmptyString,
  isResearchModel,
  isNonNegativeInteger,
  isErrorCode,
} from "./response-guards.ts";
import { ApiProtocolError } from "./transport.ts";

const RESEARCH_EVENTS = new Set([
  "research.context",
  "research.progress",
  "answer.statement",
  "answer.citation",
  "answer.completed",
  "answer.insufficient",
  "research.failed",
]);
const MAX_CONTEXT_CHUNKS = 32;

function isRetrievalContextSource(
  value: unknown,
): value is RetrievalContextSource {
  if (!isRecord(value)) {
    return false;
  }
  const fields = new Set([
    "retrieval_candidate_id",
    "chunk_id",
    "document_id",
    "document_version_id",
    "structure_block_id",
    "source_locator_kind",
    "page_number",
    "text",
  ]);
  return (
    Object.keys(value).every((key) => fields.has(key)) &&
    isUuid(value.retrieval_candidate_id) &&
    isUuid(value.chunk_id) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isUuid(value.structure_block_id) &&
    typeof value.text === "string" &&
    value.text.trim().length > 0 &&
    Array.from(value.text).length <= 24_000 &&
    ((value.source_locator_kind === "PDF_PAGE" &&
      Number.isInteger(value.page_number) &&
      Number(value.page_number) >= 1) ||
      (value.source_locator_kind === "TEXT_PASSAGE" &&
        (value.page_number === null || value.page_number === undefined)))
  );
}

function isRejectionDiagnostic(
  value: unknown,
): value is ResearchRejectionDiagnostic {
  if (
    !isRecord(value) ||
    value.unvalidated !== true ||
    !isResearchModel(value.answer_model) ||
    !isResearchModel(value.support_model) ||
    !Object.keys(value).every((key) =>
      [
        "unvalidated",
        "answer_model",
        "support_model",
        "statements",
        "findings",
      ].includes(key),
    ) ||
    !Array.isArray(value.statements) ||
    value.statements.length > 8 ||
    !Array.isArray(value.findings) ||
    value.findings.length < 1 ||
    value.findings.length > 64
  ) {
    return false;
  }
  const statementsValid = value.statements.every((item: unknown) => {
    if (
      !isRecord(item) ||
      !Object.keys(item).every((key) =>
        ["ordinal", "text", "evidence"].includes(key),
      ) ||
      !isNonNegativeInteger(item.ordinal) ||
      Number(item.ordinal) > 7 ||
      !isNonEmptyString(item.text) ||
      item.text.trim().length === 0 ||
      Array.from(item.text).length > 10_000 ||
      !Array.isArray(item.evidence) ||
      item.evidence.length > 10
    )
      return false;
    return item.evidence.every(
      (range: unknown) =>
        isRecord(range) &&
        Object.keys(range).every((key) =>
          [
            "retrieval_candidate_id",
            "start_character",
            "end_character",
          ].includes(key),
        ) &&
        isUuid(range.retrieval_candidate_id) &&
        isNonNegativeInteger(range.start_character) &&
        isNonNegativeInteger(range.end_character) &&
        Number(range.end_character) > Number(range.start_character) &&
        Number(range.end_character) <= 24_000,
    );
  });
  const rules = new Set([
    "WORKSPACE_SCOPE",
    "RETRIEVAL_CANDIDATE",
    "ACTIVE_DOCUMENT_VERSION",
    "TEMPORAL_ELIGIBILITY",
    "EXACT_SOURCE_SPAN",
    "STATEMENT_SUPPORT",
    "COVERAGE",
  ]);
  return (
    statementsValid &&
    new Set(value.statements.map((item) => item.ordinal)).size ===
      value.statements.length &&
    value.findings.every(
      (item: unknown) =>
        isRecord(item) &&
        Object.keys(item).every((key) =>
          ["rule", "statement_ordinal", "reason", "support_reason"].includes(
            key,
          ),
        ) &&
        typeof item.rule === "string" &&
        rules.has(item.rule) &&
        (item.statement_ordinal === null ||
          (isNonNegativeInteger(item.statement_ordinal) &&
            Number(item.statement_ordinal) <= 7)) &&
        isNonEmptyString(item.reason) &&
        item.reason.trim().length > 0 &&
        Array.from(item.reason).length <= 1_000 &&
        (item.support_reason == null ||
          (item.rule === "STATEMENT_SUPPORT" &&
            isNonEmptyString(item.support_reason) &&
            item.support_reason.trim().length > 0 &&
            Array.from(item.support_reason).length <= 500)),
    )
  );
}

function isUsageAmount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isResearchUsageSummary(value: unknown): value is ResearchUsageSummary {
  return (
    isRecord(value) &&
    Object.keys(value).length === 6 &&
    (value.generation_model === null ||
      (typeof value.generation_model === "string" &&
        /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/.test(value.generation_model))) &&
    ((value.input_tokens === null && value.output_tokens === null) ||
      (isUsageAmount(value.input_tokens) &&
        isUsageAmount(value.output_tokens))) &&
    (value.estimated_cost_micro_usd === null ||
      isUsageAmount(value.estimated_cost_micro_usd)) &&
    isUsageAmount(value.conservative_cost_micro_usd) &&
    isUsageAmount(value.unknown_usage_attempts)
  );
}

function isResearchStreamEvent(value: unknown): value is ResearchStreamEvent {
  if (
    !isRecord(value) ||
    value.schema_version !== "1.0" ||
    !isUuid(value.research_request_id) ||
    typeof value.event !== "string" ||
    !RESEARCH_EVENTS.has(value.event)
  ) {
    return false;
  }

  switch (value.event) {
    case "research.context": {
      const sources = value.sources;
      return (
        Object.keys(value).every((key) =>
          [
            "event",
            "schema_version",
            "research_request_id",
            "sources",
          ].includes(key),
        ) &&
        Array.isArray(sources) &&
        sources.length <= MAX_CONTEXT_CHUNKS &&
        sources.every(isRetrievalContextSource) &&
        sources.reduce(
          (total, source) => total + Array.from(source.text).length,
          0,
        ) <= 24_000 &&
        new Set(sources.map((source) => source.chunk_id)).size ===
          sources.length &&
        new Set(sources.map((source) => source.retrieval_candidate_id)).size ===
          sources.length
      );
    }
    case "research.progress":
      return [
        "EMBEDDING_QUESTION",
        "SEARCHING_SOURCES",
        "SELECTING_PASSAGES",
        "LUNA_FALLBACK",
        "GENERATING_ANSWER",
        "VALIDATING_EVIDENCE",
        "SAVING_RESULT",
      ].includes(String(value.stage));
    case "answer.statement":
      return (
        isUuid(value.statement_id) &&
        isNonNegativeInteger(value.order) &&
        isNonEmptyString(value.text)
      );
    case "answer.citation":
      return (
        isUuid(value.statement_id) &&
        isUuid(value.evidence_span_id) &&
        ["SUPPORTS", "CONFLICTS"].includes(String(value.relationship)) &&
        isNonNegativeInteger(value.display_order) &&
        (value.retrieval_rank == null ||
          (isNonNegativeInteger(value.retrieval_rank) &&
            value.retrieval_rank >= 1 &&
            value.retrieval_rank <= MAX_CONTEXT_CHUNKS))
      );
    case "answer.completed":
      return (
        ["COMPLETE", "PARTIAL", "INSUFFICIENT", "CONFLICTING"].includes(
          String(value.coverage),
        ) &&
        (value.provider_usage == null ||
          isResearchUsageSummary(value.provider_usage))
      );
    case "answer.insufficient":
      return (
        value.coverage === "INSUFFICIENT" &&
        isNonEmptyString(value.message) &&
        (value.provider_usage == null ||
          isResearchUsageSummary(value.provider_usage))
      );
    case "research.failed":
      return (
        isRecord(value.error) &&
        isErrorCode(value.error.code) &&
        isNonEmptyString(value.error.message) &&
        typeof value.retriable === "boolean" &&
        (value.diagnostic === undefined ||
          value.diagnostic === null ||
          (value.error.code === "EVIDENCE_VALIDATION_FAILED" &&
            value.retriable === false &&
            isRejectionDiagnostic(value.diagnostic)))
      );
  }

  return false;
}

function parseServerSentEvent(frame: string): ResearchStreamEvent | undefined {
  let eventName: string | undefined;
  const dataLines: string[] = [];

  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) {
      eventName = line.slice("event:".length).trimStart();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trimStart());
    }
  }

  if (eventName === undefined && dataLines.length === 0) {
    return undefined;
  }
  if (eventName === undefined || dataLines.length === 0) {
    throw new ApiProtocolError();
  }

  let payload: unknown;
  try {
    payload = JSON.parse(dataLines.join("\n"));
  } catch {
    throw new ApiProtocolError();
  }
  if (!isResearchStreamEvent(payload) || payload.event !== eventName) {
    throw new ApiProtocolError();
  }
  return payload;
}

export async function* decodeResearchStream(
  response: Response,
  onActivity: () => void,
): AsyncGenerator<ResearchStreamEvent> {
  if (response.body === null) {
    throw new ApiProtocolError();
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      // Keep-alive comments count as traffic even though they emit no event.
      if (value?.byteLength) onActivity();
      buffer = (buffer + decoder.decode(value, { stream: !done })).replaceAll(
        "\r\n",
        "\n",
      );

      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const event = parseServerSentEvent(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        if (event !== undefined) {
          yield event;
        }
        boundary = buffer.indexOf("\n\n");
      }

      if (done) {
        break;
      }
    }

    if (buffer.trim()) {
      const event = parseServerSentEvent(buffer);
      if (event !== undefined) {
        yield event;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
