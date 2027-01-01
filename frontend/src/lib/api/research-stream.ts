import {
  type ResearchTurnEvent,
  type ResearchRequestInput,
  type ResearchContextSummary,
  type ResearchPromptExport,
  type ResearchSourceHit,
  type ResearchStreamEvent,
  type ResearchRejectionDiagnostic,
  type RetrievalUsage,
  type ResearchUsageSummary,
  type RetrievalContextSource,
} from "./contracts.ts";
import {
  isRecord,
  isUuid,
  isNonEmptyString,
  isPageLocator,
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
  "research.sources",
  "research.prompt_export",
  "research.failed",
]);
const MAX_CONTEXT_CHUNKS = 32;
const MAX_SOURCE_HIT_CHARACTERS = 100_000;
const MAX_DOCUMENT_TITLE_CHARACTERS = 300;
const SKIPPED_OUTPUT_STEPS = ["ANSWER_GENERATION", "EVIDENCE_VALIDATION"];
const RETRIEVAL_ORIGINS: ReadonlySet<string> = new Set([
  "LEXICAL",
  "DENSE",
  "STRUCTURED",
]);
const CONTEXT_FALLBACKS: ReadonlySet<string> = new Set([
  "LUNA_RERANKING_UNAVAILABLE",
  "SOURCES_TRIMMED_TO_BUDGET",
  "NO_ELIGIBLE_SOURCES",
]);
const CHAT_PROMPT_VERSION = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

/** Accept only a string from the allowed set; no coercion of arrays or objects. */
function isOneOf(value: unknown, allowed: ReadonlySet<string>): boolean {
  return typeof value === "string" && allowed.has(value);
}

function hasOnlyKeys(value: Record<string, unknown>, keys: readonly string[]) {
  return Object.keys(value).every((key) => keys.includes(key));
}

function isOptionalPositiveInteger(value: unknown, maximum?: number): boolean {
  return (
    value === null ||
    value === undefined ||
    (Number.isSafeInteger(value) &&
      Number(value) >= 1 &&
      (maximum === undefined || Number(value) <= maximum))
  );
}

function isResearchSourceHit(value: unknown): value is ResearchSourceHit {
  return (
    isRecord(value) &&
    hasOnlyKeys(value, [
      "rank",
      "retrieval_candidate_id",
      "chunk_id",
      "document_id",
      "document_version_id",
      "structure_block_id",
      "source_locator_kind",
      "page_number",
      "text",
      "document_title",
      "published_at",
      "origin",
      "scope",
    ]) &&
    Number.isSafeInteger(value.rank) &&
    Number(value.rank) >= 1 &&
    Number(value.rank) <= MAX_CONTEXT_CHUNKS &&
    isUuid(value.retrieval_candidate_id) &&
    isUuid(value.chunk_id) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isUuid(value.structure_block_id) &&
    typeof value.text === "string" &&
    value.text.length > 0 &&
    Array.from(value.text).length <= MAX_SOURCE_HIT_CHARACTERS &&
    (value.document_title == null ||
      (isNonEmptyString(value.document_title) &&
        Array.from(value.document_title).length <=
          MAX_DOCUMENT_TITLE_CHARACTERS)) &&
    (value.published_at == null ||
      (typeof value.published_at === "string" &&
        !Number.isNaN(Date.parse(value.published_at)))) &&
    validScope(value.scope) &&
    isOneOf(value.origin, RETRIEVAL_ORIGINS) &&
    ((isPageLocator(value.source_locator_kind) &&
      isOptionalPositiveInteger(value.page_number) &&
      value.page_number != null) ||
      ((value.source_locator_kind === "TEXT_PASSAGE" ||
        value.source_locator_kind === "HTML_BLOCK") &&
        value.page_number == null))
  );
}

function isResearchContextSummary(
  value: unknown,
  researchRequestId: string,
): value is ResearchContextSummary {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, [
      "research_request_id",
      "sources",
      "trimmed_source_count",
      "fallback_reasons",
      "context_chunk_limit",
      "context_character_limit",
    ]) ||
    value.research_request_id !== researchRequestId ||
    !Array.isArray(value.sources) ||
    value.sources.length > MAX_CONTEXT_CHUNKS ||
    !value.sources.every(isResearchSourceHit) ||
    !isNonNegativeInteger(value.trimmed_source_count) ||
    Number(value.trimmed_source_count) > MAX_CONTEXT_CHUNKS ||
    !Array.isArray(value.fallback_reasons) ||
    !value.fallback_reasons.every((reason) =>
      isOneOf(reason, CONTEXT_FALLBACKS),
    ) ||
    !isOptionalPositiveInteger(value.context_chunk_limit, MAX_CONTEXT_CHUNKS) ||
    !isOptionalPositiveInteger(value.context_character_limit)
  ) {
    return false;
  }
  const sources: readonly ResearchSourceHit[] = value.sources;
  return (
    sources.every((source, index) => source.rank === index + 1) &&
    new Set(sources.map((source) => source.retrieval_candidate_id)).size ===
      sources.length
  );
}

function isRetrievalUsage(value: unknown): value is RetrievalUsage {
  if (!isRecord(value) || !hasOnlyKeys(value, ["status", "summary"])) {
    return false;
  }
  if (value.status === "RECORDED") {
    return isResearchUsageSummary(value.summary);
  }
  return (
    (value.status === "NONE_RECORDED" || value.status === "UNAVAILABLE") &&
    value.summary == null
  );
}

function isSkippedOutputSteps(value: unknown): boolean {
  return (
    Array.isArray(value) &&
    value.length === SKIPPED_OUTPUT_STEPS.length &&
    value.every((step, index) => step === SKIPPED_OUTPUT_STEPS[index])
  );
}

function isResearchPromptExport(
  value: unknown,
  researchRequestId: string,
): value is ResearchPromptExport {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, [
      "context",
      "exact_api_request",
      "exact_api_request_estimated_tokens",
      "chat_prompt",
      "chat_prompt_version",
      "chat_prompt_estimated_tokens",
    ]) ||
    !isResearchContextSummary(value.context, researchRequestId) ||
    !isNonEmptyString(value.chat_prompt) ||
    typeof value.chat_prompt_version !== "string" ||
    !CHAT_PROMPT_VERSION.test(value.chat_prompt_version) ||
    !isNonNegativeInteger(value.chat_prompt_estimated_tokens)
  ) {
    return false;
  }
  const request = value.exact_api_request;
  if (request === null) {
    return value.exact_api_request_estimated_tokens == null;
  }
  return (
    isRecord(request) &&
    hasOnlyKeys(request, ["provider", "api", "body"]) &&
    request.provider === "openai" &&
    request.api === "responses" &&
    isRecord(request.body) &&
    isNonNegativeInteger(value.exact_api_request_estimated_tokens)
  );
}

function validScope(scope: unknown) {
  return (
    scope === undefined ||
    scope === null ||
    scope === "focus" ||
    scope === "supplementary"
  );
}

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
    "scope",
  ]);
  return (
    validScope(value.scope) &&
    Object.keys(value).every((key) => fields.has(key)) &&
    isUuid(value.retrieval_candidate_id) &&
    isUuid(value.chunk_id) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isUuid(value.structure_block_id) &&
    typeof value.text === "string" &&
    value.text.trim().length > 0 &&
    Array.from(value.text).length <= 24_000 &&
    ((isPageLocator(value.source_locator_kind) &&
      Number.isInteger(value.page_number) &&
      Number(value.page_number) >= 1) ||
      ((value.source_locator_kind === "TEXT_PASSAGE" ||
        value.source_locator_kind === "HTML_BLOCK") &&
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

const costOperations = new Set([
  "QUERY_EMBEDDING",
  "FOLLOW_UP_REWRITE",
  "QUERY_PLANNING",
  "RERANKING",
  "ANSWER_GENERATION",
  "STATEMENT_SUPPORT",
]);

const timingStages = new Set([...costOperations, "RETRIEVAL", "OTHER"]);

function validTiming(timing: unknown) {
  if (
    !isRecord(timing) ||
    Object.keys(timing).length !== 2 ||
    !isUsageAmount(timing.total_ms) ||
    !isRecord(timing.stages_ms)
  )
    return false;
  const stages = Object.entries(timing.stages_ms);
  if (stages.length === 0) return false;
  let total = 0;
  for (const [key, elapsed] of stages) {
    if (!timingStages.has(key) || !isUsageAmount(elapsed)) return false;
    total += elapsed;
  }
  return total === timing.total_ms;
}

function validBreakdown(value: Record<string, unknown>) {
  const timed = Object.hasOwn(value, "timing");
  if (timed && value.timing !== null && !validTiming(value.timing))
    return false;
  const size = Object.keys(value).length - Number(timed);
  if (!Object.hasOwn(value, "cost_by_operation_micro_usd")) return size === 6;
  const costs = value.cost_by_operation_micro_usd;
  if (!isRecord(costs) || size !== 7) return false;
  let total = 0;
  for (const [operation, amount] of Object.entries(costs)) {
    if (!costOperations.has(operation) || !isUsageAmount(amount)) return false;
    total += amount;
  }
  return total === value.estimated_cost_micro_usd;
}

export function isResearchUsageSummary(
  value: unknown,
): value is ResearchUsageSummary {
  return (
    isRecord(value) &&
    validBreakdown(value) &&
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
      return isOneOf(
        value.stage,
        new Set([
          "EMBEDDING_QUESTION",
          "SEARCHING_SOURCES",
          "SELECTING_PASSAGES",
          "LUNA_FALLBACK",
          "GENERATING_ANSWER",
          "VALIDATING_EVIDENCE",
          "SAVING_RESULT",
        ]),
      );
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
        (value.sec_source == null ||
          value.sec_source === "incognito" ||
          isUuid(value.sec_source)) &&
        isOneOf(value.relationship, new Set(["SUPPORTS", "CONFLICTS"])) &&
        isNonNegativeInteger(value.display_order) &&
        (value.retrieval_rank == null ||
          (isNonNegativeInteger(value.retrieval_rank) &&
            value.retrieval_rank >= 1 &&
            value.retrieval_rank <= MAX_CONTEXT_CHUNKS))
      );
    case "answer.completed":
      return (
        (value.diagnostic == null ||
          (value.coverage === "PARTIAL" &&
            isRejectionDiagnostic(value.diagnostic))) &&
        isOneOf(
          value.coverage,
          new Set(["COMPLETE", "PARTIAL", "INSUFFICIENT", "CONFLICTING"]),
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
    case "research.sources":
      return (
        hasOnlyKeys(value, [
          "event",
          "schema_version",
          "research_request_id",
          "context",
          "retrieval_usage",
          "skipped_steps",
        ]) &&
        isResearchContextSummary(value.context, value.research_request_id) &&
        isRetrievalUsage(value.retrieval_usage) &&
        isSkippedOutputSteps(value.skipped_steps)
      );
    case "research.prompt_export":
      return (
        hasOnlyKeys(value, [
          "event",
          "schema_version",
          "research_request_id",
          "export",
          "retrieval_usage",
          "skipped_steps",
        ]) &&
        isResearchPromptExport(value.export, value.research_request_id) &&
        isRetrievalUsage(value.retrieval_usage) &&
        isSkippedOutputSteps(value.skipped_steps)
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

function parseServerSentEvent(
  frame: string,
): ResearchStreamEvent | ResearchTurnEvent | undefined {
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
  if (
    eventName === "research.turn" &&
    isRecord(payload) &&
    payload.event === eventName &&
    payload.schema_version === "1.0" &&
    isUuid(payload.turn_id) &&
    isUuid(payload.conversation_id) &&
    isNonNegativeInteger(payload.ordinal) &&
    typeof payload.replayed === "boolean" &&
    (payload.state === "PENDING" ||
      payload.state === "COMPLETED" ||
      payload.state === "FAILED" ||
      payload.state === "REMOVED") &&
    (payload.state === "REMOVED"
      ? payload.research_request_id === null
      : isUuid(payload.research_request_id)) &&
    (payload.replayed || payload.state === "PENDING")
  ) {
    return payload as ResearchTurnEvent;
  }
  if (!isResearchStreamEvent(payload) || payload.event !== eventName) {
    throw new ApiProtocolError();
  }
  return payload;
}

export async function* decodeResearchStream(
  response: Response,
  onActivity: () => void,
  conversation?: ResearchRequestInput["conversation"],
  onTurn?: (turn: ResearchTurnEvent) => void,
): AsyncGenerator<ResearchStreamEvent> {
  let turn: ResearchTurnEvent | undefined;
  function parseFrame(frame: string) {
    const event = parseServerSentEvent(frame);
    if (!event) return;
    if (event.event === "research.turn") {
      if (
        !conversation ||
        turn ||
        event.ordinal !== conversation.expected_ordinal ||
        (conversation.conversation_id &&
          conversation.conversation_id !== event.conversation_id)
      )
        throw new ApiProtocolError();
      turn = event;
      onTurn?.(event);
      return;
    }
    if (
      conversation &&
      (!turn ||
        turn.replayed ||
        turn.research_request_id !== event.research_request_id)
    )
      throw new ApiProtocolError();
    return event;
  }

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
        const event = parseFrame(buffer.slice(0, boundary));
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
      const event = parseFrame(buffer);
      if (event !== undefined) {
        yield event;
      }
    }
    if (conversation && !turn) throw new ApiProtocolError();
  } finally {
    reader.releaseLock();
  }
}
