import {
  type CompanySummary,
  type CompanyCatalogPage,
  type DocumentCompanyAssignment,
  COMPANY_ALIAS_LIMIT,
  COMPANY_ASSIGNMENT_LIMIT,
  COMPANY_PAGE_SIZE,
  type DocumentAccepted,
  type DocumentCatalogEntry,
  type DocumentSourceAttribution,
  type SourceAttributionPage,
  type DocumentCatalogPage,
  type ArchiveSearchResult,
  type DocumentListCursor,
  type DocumentDeletionResult,
  type DocumentDeletionsAccepted,
  type ProcessingRunResult,
  type ResearchModel,
  type ResearchModelOptions,
  type QuestionSpellingSuggestion,
  type EvidencePageViewResult,
  type EvidenceSpanResult,
  type ApiErrorCode,
} from "./contracts.ts";

type JsonRecord = Readonly<Record<string, unknown>>;

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SHA256_PATTERN = /^[a-f0-9]{64}$/;
const ERROR_CODES = new Set<ApiErrorCode>([
  "INVALID_REQUEST",
  "NOT_FOUND",
  "CONFLICT",
  "PAYLOAD_TOO_LARGE",
  "UNSUPPORTED_MEDIA_TYPE",
  "PROCESSING_FAILED",
  "EVIDENCE_VALIDATION_FAILED",
  "PROVIDER_UNAVAILABLE",
  "RESEARCH_CONTEXT_LIMIT",
  "CONVERSATION_STALE",
  "CONVERSATION_BUSY",
  "CONVERSATION_TURN_LIMIT",
  "SUBMISSION_KEY_REUSED",
  "CLARIFICATION_REQUIRED",
  "INTERNAL_ERROR",
]);
const PROCESSING_STATES = new Set([
  "CAPTURED",
  "PARSING",
  "LEXICAL_READY",
  "INDEXING",
  "SEARCHABLE",
  "FAILED",
]);

const RESEARCH_MODELS = new Set<ResearchModel>([
  "gpt-5.6-terra",
  "gpt-5.6-luna",
  "gpt-6-luna",
  "gpt-6.1-terra",
  "gpt-6.2-sol",
]);

export function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && UUID_PATTERN.test(value);
}

export function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function isArchiveDocumentHit(
  value: unknown,
): value is ArchiveSearchResult["documents"][number] {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isNonEmptyString(value.title) &&
    (value.original_available === undefined ||
      typeof value.original_available === "boolean") &&
    (value.published_at === null || isTimestamp(value.published_at))
  );
}

function isImageTextHit(
  value: unknown,
): value is NonNullable<ArchiveSearchResult["image_pages"]>[number] {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isNonEmptyString(value.title) &&
    isNonEmptyString(value.excerpt) &&
    (value.published_at === null || isTimestamp(value.published_at)) &&
    typeof value.page_number === "number" &&
    Number.isSafeInteger(value.page_number) &&
    value.page_number > 0
  );
}

export function isArchiveSearchResult(
  value: unknown,
): value is ArchiveSearchResult {
  return (
    isRecord(value) &&
    typeof value.has_more === "boolean" &&
    Array.isArray(value.companies) &&
    value.companies.length <= 20 &&
    value.companies.every(isCompanySummary) &&
    Array.isArray(value.documents) &&
    value.documents.length <= 20 &&
    value.documents.every(isArchiveDocumentHit) &&
    Array.isArray(value.items) &&
    value.items.length <= 20 &&
    value.items.every(
      (item: unknown) =>
        isRecord(item) &&
        isUuid(item.chunk_id) &&
        isUuid(item.document_id) &&
        isUuid(item.document_version_id) &&
        isNonEmptyString(item.title) &&
        isNonEmptyString(item.passage) &&
        (item.published_at === null || isTimestamp(item.published_at)) &&
        ((item.source_locator_kind === "PDF_PAGE" &&
          typeof item.page_number === "number" &&
          Number.isSafeInteger(item.page_number) &&
          item.page_number > 0) ||
          ((item.source_locator_kind === "TEXT_PASSAGE" ||
            item.source_locator_kind === "HTML_BLOCK") &&
            item.page_number === null)),
    ) &&
    (value.image_pages === undefined ||
      (Array.isArray(value.image_pages) &&
        value.image_pages.length <= 10 &&
        value.image_pages.every(isImageTextHit)))
  );
}

export function isResearchModel(value: unknown): value is ResearchModel {
  return (
    typeof value === "string" && RESEARCH_MODELS.has(value as ResearchModel)
  );
}

export function isResearchModelOptions(
  value: unknown,
): value is ResearchModelOptions {
  if (
    !isRecord(value) ||
    typeof value.provider_enabled !== "boolean" ||
    (value.query_decomposition_enabled !== undefined &&
      typeof value.query_decomposition_enabled !== "boolean") ||
    (value.automatic_query_decomposition_enabled !== undefined &&
      typeof value.automatic_query_decomposition_enabled !== "boolean") ||
    (value.luna_reranking_enabled !== undefined &&
      typeof value.luna_reranking_enabled !== "boolean") ||
    !Array.isArray(value.generation_models) ||
    !Array.isArray(value.support_models) ||
    !value.generation_models.every(isResearchModel) ||
    !value.support_models.every(isResearchModel)
  ) {
    return false;
  }

  if (!value.provider_enabled) {
    return (
      value.query_decomposition_enabled !== true &&
      value.automatic_query_decomposition_enabled !== true &&
      value.luna_reranking_enabled !== true &&
      value.generation_models.length === 0 &&
      value.support_models.length === 0
    );
  }
  return (
    value.generation_models.length > 0 &&
    value.support_models.length > 0 &&
    new Set(value.generation_models).size === value.generation_models.length &&
    new Set(value.support_models).size === value.support_models.length
  );
}

export function isNonNegativeInteger(value: unknown): value is number {
  return Number.isInteger(value) && Number(value) >= 0;
}

export function isQuestionSpellingSuggestion(
  value: unknown,
  question: string,
): value is QuestionSpellingSuggestion {
  if (
    !isRecord(value) ||
    Object.keys(value).length !== 1 ||
    !Array.isArray(value.edits) ||
    value.edits.length > 8
  ) {
    return false;
  }
  const characters = Array.from(question);
  let correctedLength = question.length;
  let previousEnd = 0;
  for (const edit of value.edits) {
    if (
      !isRecord(edit) ||
      Object.keys(edit).length !== 3 ||
      !isNonNegativeInteger(edit.start) ||
      !isNonNegativeInteger(edit.end) ||
      edit.start < previousEnd ||
      edit.end <= edit.start ||
      edit.end > characters.length ||
      typeof edit.replacement !== "string" ||
      edit.replacement.length > 128 ||
      !/^[A-Za-z]+(?:'s)?$/.test(edit.replacement)
    ) {
      return false;
    }
    const original = characters.slice(edit.start, edit.end).join("");
    if (!/^[A-Za-z]+$/.test(original) || original === edit.replacement) {
      return false;
    }
    previousEnd = edit.end;
    correctedLength += edit.replacement.length - original.length;
  }
  return correctedLength <= 2_000;
}

export function isDocumentAccepted(value: unknown): value is DocumentAccepted {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isUuid(value.processing_run_id) &&
    value.state === "CAPTURED" &&
    isNonEmptyString(value.processing_status_url)
  );
}

export function isProcessingState(value: unknown): boolean {
  return typeof value === "string" && PROCESSING_STATES.has(value);
}

export function isProcessingRunResult(
  value: unknown,
): value is ProcessingRunResult {
  return (
    isRecord(value) &&
    isUuid(value.processing_run_id) &&
    isUuid(value.document_version_id) &&
    isProcessingState(value.state) &&
    (value.error_summary === undefined ||
      value.error_summary === null ||
      isNonEmptyString(value.error_summary))
  );
}

export function isCalendarDay(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^\d{4}-\d\d-\d\d$/.test(value) &&
    Number.isFinite(Date.parse(value)) &&
    new Date(value).toISOString().startsWith(value)
  );
}

export function isTimestamp(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(
      value,
    ) &&
    Number.isFinite(Date.parse(value))
  );
}

export function isCompanySummary(value: unknown): value is CompanySummary {
  return (
    isRecord(value) &&
    isUuid(value.company_id) &&
    isNonEmptyString(value.name) &&
    Array.from(value.name).length <= 200 &&
    (value.ticker == null ||
      (typeof value.ticker === "string" &&
        /^[A-Z0-9][A-Z0-9.-]{0,19}$/.test(value.ticker))) &&
    (value.also_known_as === undefined ||
      (Array.isArray(value.also_known_as) &&
        value.also_known_as.length <= COMPANY_ALIAS_LIMIT &&
        value.also_known_as.every(
          (name: unknown) =>
            isNonEmptyString(name) && Array.from(name).length <= 200,
        ))) &&
    isTimestamp(value.created_at)
  );
}

export function isCompanyCursor(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_-]{1,4096}$/.test(value);
}

export function isCompanyCatalogPage(
  value: unknown,
): value is CompanyCatalogPage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= COMPANY_PAGE_SIZE &&
    value.items.every(isCompanySummary) &&
    new Set(value.items.map((company) => company.company_id)).size ===
      value.items.length &&
    (value.next_cursor == null || isCompanyCursor(value.next_cursor))
  );
}

export function isDocumentCompanyAssignment(
  value: unknown,
): value is DocumentCompanyAssignment {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    typeof value.revision === "number" &&
    Number.isSafeInteger(value.revision) &&
    value.revision >= 0 &&
    isCompanyAssignmentList(value.companies)
  );
}

function isCompanyAssignmentList(
  value: unknown,
): value is readonly CompanySummary[] {
  return (
    Array.isArray(value) &&
    value.length <= COMPANY_ASSIGNMENT_LIMIT &&
    value.every(isCompanySummary) &&
    new Set(value.map((company) => company.company_id)).size === value.length
  );
}

function isOptionalTimestamp(value: unknown): boolean {
  return value === undefined || value === null || isTimestamp(value);
}

export function isDocumentDeletionResult(
  value: unknown,
): value is DocumentDeletionResult {
  if (
    !isRecord(value) ||
    Object.keys(value).length !== 5 ||
    !isUuid(value.document_id) ||
    !isTimestamp(value.requested_at) ||
    value.status_url !== `/api/v1/documents/${value.document_id}/deletion`
  ) {
    return false;
  }
  return (
    (value.state === "PENDING" && value.completed_at === null) ||
    (value.state === "COMPLETED" &&
      isTimestamp(value.completed_at) &&
      Date.parse(value.completed_at) >= Date.parse(value.requested_at))
  );
}

export function isDocumentDeletionsAccepted(
  value: unknown,
): value is DocumentDeletionsAccepted {
  return (
    isRecord(value) &&
    Object.keys(value).length === 2 &&
    Array.isArray(value.items) &&
    value.items.length > 0 &&
    value.items.length <= 100 &&
    value.items.every(isDocumentDeletionResult) &&
    Array.isArray(value.dispatch_pending_document_ids) &&
    value.dispatch_pending_document_ids.every(isUuid)
  );
}

export function isDocumentListCursor(
  value: unknown,
): value is DocumentListCursor {
  return (
    isRecord(value) &&
    isTimestamp(value.created_at) &&
    isUuid(value.document_id)
  );
}

function hasValidSourceAttribution(value: JsonRecord): boolean {
  const { author_name: author, username: handle } = value;
  return (
    (author == null ||
      (isNonEmptyString(author) &&
        author.trim().length > 0 &&
        Array.from(author).length <= 200)) &&
    (handle == null ||
      (typeof handle === "string" && /^@?[A-Za-z0-9_]{1,15}$/.test(handle)))
  );
}

export function isDocumentSourceAttribution(
  value: unknown,
): value is DocumentSourceAttribution {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    value.author_name !== undefined &&
    value.username !== undefined &&
    hasValidSourceAttribution(value)
  );
}

export function isSourceAttributionCursor(value: unknown): value is string {
  return isNonEmptyString(value) && Array.from(value).length <= 207;
}

export function isSourceAttributionPage(
  value: unknown,
): value is SourceAttributionPage {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.length <= 20 &&
    value.items.every(
      (choice: unknown) =>
        isRecord(choice) &&
        isNonEmptyString(choice.value) &&
        (choice.kind === "author"
          ? choice.value.trim().length > 0 &&
            Array.from(choice.value).length <= 200
          : choice.kind === "handle" &&
            /^@[A-Za-z0-9_]{1,15}$/.test(choice.value)),
    ) &&
    (value.next_cursor === null || isSourceAttributionCursor(value.next_cursor))
  );
}

function isProfile(value: unknown) {
  if (!isRecord(value)) return false;
  return (
    [
      value.parser_version,
      value.parser_config_version,
      value.chunker_version,
      value.chunking_config_version,
      value.embedding_config_version,
      value.lexical_config_version,
      value.dense_index_config_version,
    ].every(
      (id) =>
        isNonEmptyString(id) &&
        id.length <= 128 &&
        /^[A-Za-z0-9][A-Za-z0-9._:-]*$/.test(id),
    ) &&
    value.ocr_version == null &&
    value.table_version == null &&
    ((value.embedding_model === null && value.embedding_dimensions === null) ||
      (isNonEmptyString(value.embedding_model) &&
        Number.isSafeInteger(value.embedding_dimensions) &&
        Number(value.embedding_dimensions) > 0))
  );
}

function isVersionComparison(value: unknown) {
  if (
    !isRecord(value) ||
    !isProfile(value.target) ||
    !Array.isArray(value.changed_stages) ||
    value.changed_stages.length > 5 ||
    new Set(value.changed_stages).size !== value.changed_stages.length ||
    !value.changed_stages.every(
      (stage: unknown) =>
        typeof stage === "string" &&
        [
          "parser",
          "chunking",
          "embedding",
          "lexical_index",
          "dense_index",
        ].includes(stage),
    )
  )
    return false;
  const changes = value.changed_stages.length;
  if (value.status === "NO_ACTIVE")
    return (
      value.active === null &&
      value.active_run_id === null &&
      value.active_state === null &&
      changes === 0 &&
      value.review_reason === null
    );
  if (
    !isProfile(value.active) ||
    !isUuid(value.active_run_id) ||
    (value.active_state !== "LEXICAL_READY" &&
      value.active_state !== "SEARCHABLE")
  )
    return false;
  if (value.status === "REVIEW_REQUIRED")
    return (
      value.review_reason === "protected_sec_review" ||
      value.review_reason === "unknown_embedding" ||
      value.review_reason === "inconsistent_layout"
    );
  return (
    value.review_reason === null &&
    value.status === (changes ? "OUTDATED" : "CURRENT")
  );
}

function isDocumentCatalogEntry(value: unknown): value is DocumentCatalogEntry {
  return (
    isRecord(value) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isNonEmptyString(value.title) &&
    Array.from(value.title).length <= 300 &&
    isNonEmptyString(value.language) &&
    typeof value.document_type === "string" &&
    value.document_type.length <= 64 &&
    /^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/.test(value.document_type) &&
    Number.isSafeInteger(value.byte_size) &&
    Number(value.byte_size) > 0 &&
    isTimestamp(value.created_at) &&
    isTimestamp(value.captured_at) &&
    isOptionalTimestamp(value.published_at) &&
    isOptionalTimestamp(value.available_at) &&
    hasValidSourceAttribution(value) &&
    (value.company_revision === undefined ||
      (Number.isSafeInteger(value.company_revision) &&
        Number(value.company_revision) >= 0)) &&
    (value.companies === undefined ||
      isCompanyAssignmentList(value.companies)) &&
    (value.processing === null ||
      (isProcessingRunResult(value.processing) &&
        value.processing.document_version_id === value.document_version_id)) &&
    (value.processing_versions == null ||
      isVersionComparison(value.processing_versions)) &&
    (value.sec_dates == null ||
      (value.media_type !== "text/plain" &&
        isRecord(value.sec_dates) &&
        (value.sec_dates.filing_date === null ||
          isCalendarDay(value.sec_dates.filing_date)) &&
        (value.sec_dates.acceptance_datetime === null ||
          isTimestamp(value.sec_dates.acceptance_datetime)))) &&
    (value.sec_sidebar_title == null ||
      (value.media_type !== "text/plain" &&
        isNonEmptyString(value.sec_sidebar_title) &&
        value.sec_sidebar_title.length <= 100)) &&
    (value.sec_title == null ||
      (value.media_type !== "text/plain" &&
        isNonEmptyString(value.sec_title) &&
        Array.from(value.sec_title).length <= 250)) &&
    (value.html_chat_enabled == null ||
      (value.media_type === "text/html" && value.html_chat_enabled === true)) &&
    (value.media_type === "text/html"
      ? value.original_url === null
      : (value.media_type === "application/pdf" ||
          value.media_type === "text/plain") &&
        value.original_url ===
          `/api/v1/documents/${value.document_id}/versions/${value.document_version_id}/original`)
  );
}

export function isDocumentCatalogPage(
  value: unknown,
): value is DocumentCatalogPage {
  if (
    !isRecord(value) ||
    (value.html_filter_enabled !== undefined &&
      typeof value.html_filter_enabled !== "boolean") ||
    !Array.isArray(value.items) ||
    value.items.length > 100 ||
    !value.items.every(isDocumentCatalogEntry) ||
    new Set(value.items.map((item) => item.document_id)).size !==
      value.items.length
  ) {
    return false;
  }
  if (value.next_cursor === undefined || value.next_cursor === null) {
    return true;
  }
  const last = value.items.at(-1);
  return (
    isDocumentListCursor(value.next_cursor) &&
    last !== undefined &&
    value.next_cursor.document_id === last.document_id &&
    value.next_cursor.created_at === last.created_at
  );
}

export function isEvidenceSpanResult(
  value: unknown,
): value is EvidenceSpanResult {
  return validSpan(value) && isEvidenceLocator(value.locator);
}

export function isEvidencePageViewResult(
  value: unknown,
): value is EvidencePageViewResult {
  if (!isRecord(value) || !isUuid(value.evidence_span_id)) return false;
  if (value.state === "READY") return isPdfPageImage(value.image);
  return (
    (value.state === "PENDING" || value.state === "UNAVAILABLE") &&
    value.image == null
  );
}

function isPdfPageImage(value: unknown): boolean {
  return (
    isRecord(value) &&
    [value.page, value.width, value.height].every(
      (size) => Number.isSafeInteger(size) && Number(size) >= 1,
    ) &&
    Array.isArray(value.regions) &&
    value.regions.every(isPageRegion) &&
    (value.passage === "LOCATED"
      ? value.regions.length > 0
      : (value.passage === "NOT_FOUND" || value.passage === "AMBIGUOUS") &&
        value.regions.length === 0) &&
    typeof value.png_base64 === "string" &&
    // The PNG signature in base64
    value.png_base64.startsWith("iVBORw0KGgo") &&
    /^[A-Za-z0-9+/]+={0,2}$/.test(value.png_base64)
  );
}

function isPageRegion(value: unknown): boolean {
  if (!isRecord(value)) return false;
  const { left, top, right, bottom } = value;
  return (
    [left, top, right, bottom].every(
      (edge) => typeof edge === "number" && edge >= 0 && edge <= 1,
    ) &&
    Number(left) < Number(right) &&
    Number(top) < Number(bottom)
  );
}

export function isSecCitation(value: unknown): value is EvidenceSpanResult {
  return (
    validSpan(value) &&
    isRecord(value.locator) &&
    value.locator.kind === "HTML_BLOCK" &&
    isUuid(value.locator.structure_block_id) &&
    value.adjacency == null
  );
}

function validSpan(value: unknown): value is JsonRecord {
  return (
    isRecord(value) &&
    isUuid(value.evidence_span_id) &&
    isUuid(value.document_id) &&
    isUuid(value.document_version_id) &&
    isNonEmptyString(value.document_title) &&
    value.document_title.trim().length > 0 &&
    Array.from(value.document_title).length <= 300 &&
    hasValidSourceAttribution(value) &&
    isOptionalTimestamp(value.published_at) &&
    isNonNegativeInteger(value.start_character) &&
    Number.isInteger(value.end_character) &&
    Number(value.end_character) > Number(value.start_character) &&
    isNonEmptyString(value.exact_text) &&
    typeof value.text_sha256 === "string" &&
    SHA256_PATTERN.test(value.text_sha256) &&
    isNonEmptyString(value.viewer_url) &&
    (value.adjacency == null || isEvidenceAdjacency(value.adjacency))
  );
}

function isEvidenceAdjacency(value: unknown): boolean {
  return (
    isRecord(value) &&
    isUuid(value.processing_run_id) &&
    isNonNegativeInteger(value.block_ordinal) &&
    typeof value.starts_block === "boolean" &&
    typeof value.ends_block === "boolean" &&
    typeof value.following_whitespace === "string" &&
    value.following_whitespace.length <= 128 &&
    /^[\p{White_Space}\u001c-\u001f]*$/u.test(value.following_whitespace)
  );
}

/** A place on a PDF page: its text, or an image that software read. */
export function isPageLocator(kind: unknown): boolean {
  return kind === "PDF_PAGE" || kind === "PDF_IMAGE_REGION";
}

function isEvidenceLocator(
  value: unknown,
): value is EvidenceSpanResult["locator"] {
  if (!isRecord(value)) {
    return false;
  }
  if (isPageLocator(value.kind)) {
    return Number.isInteger(value.page) && Number(value.page) >= 1;
  }
  if (value.kind === "TEXT_PASSAGE") {
    return (
      isNonNegativeInteger(value.start_character) &&
      Number.isInteger(value.end_character) &&
      Number(value.end_character) > Number(value.start_character)
    );
  }
  return false;
}

export function isErrorCode(value: unknown): value is ApiErrorCode {
  return typeof value === "string" && ERROR_CODES.has(value as ApiErrorCode);
}
