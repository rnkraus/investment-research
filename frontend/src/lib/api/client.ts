import type { components } from "./generated/schema";
import { conversationApi, type Admission } from "./conversations.ts";
import { pdfBatches, isPdfQuote } from "./pdf-batches.ts";
import { secApi } from "./sec.ts";
export {
  joinPages,
  type ReadingPage,
  type ReadingSource,
} from "./sec-reading.ts";
export type { SecSchema } from "./sec.ts";
export { countKeys as secImportCountKeys } from "./sec-guards.ts";
import {
  type CompanySummary,
  type CompanyCatalogPage,
  type UpdateCompanyDetailsCommand,
  type DocumentCompanyAssignment,
  type ReplaceDocumentCompaniesCommand,
  COMPANY_PAGE_SIZE,
  type DocumentAccepted,
  type DocumentCategory,
  type DocumentCategoryResult,
  type DocumentNameResult,
  type UnusedCompanies,
  type DocumentSourceAttribution,
  type ReplaceDocumentSourceAttribution,
  type SourceAttributionPage,
  type DocumentCatalogPage,
  type ArchiveSearchInput,
  type ArchiveSearchResult,
  type DocumentListCursor,
  type DocumentDeletionInput,
  type DocumentDeletionResult,
  type DocumentDeletionsAccepted,
  type ProcessingRunResult,
  type PastedTextDocumentInput,
  type ResearchRequestInput,
  type QuestionSpellingSuggestion,
  type ArchiveFilters,
  type DocumentListFilters,
  type ResearchModelOptions,
  type ResearchStreamEvent,
  type EvidencePageViewResult,
  type EvidenceSpanResult,
  type OriginalSource,
  type CaptureDocumentInput,
} from "./contracts.ts";
import {
  isRecord,
  isUuid,
  isArchiveSearchResult,
  isResearchModelOptions,
  isQuestionSpellingSuggestion,
  isDocumentAccepted,
  isProcessingRunResult,
  isCompanySummary,
  isCompanyCursor,
  isCompanyCatalogPage,
  isDocumentCompanyAssignment,
  isDocumentDeletionResult,
  isDocumentDeletionsAccepted,
  isDocumentListCursor,
  isDocumentSourceAttribution,
  isSourceAttributionCursor,
  isSourceAttributionPage,
  isDocumentCatalogPage,
  isEvidencePageViewResult,
  isEvidenceSpanResult,
} from "./response-guards.ts";
import {
  ApiProtocolError,
  ApiRequestError,
  ApiTransportError,
  type FetchImplementation,
  EXTENDED_TIMEOUT_MS,
  withRequestTimeout,
  requestError,
  requestJson,
  requireLocalApiPath,
} from "./transport.ts";
import { decodeResearchStream } from "./research-stream.ts";

export type {
  ApiErrorCode,
  ArchiveFilters,
  ArchiveSearchInput,
  ArchiveSearchMode,
  ArchiveSearchResult,
  CaptureDocumentInput,
  CompanyCatalogPage,
  CompanySummary,
  DocumentAccepted,
  DocumentCatalogEntry,
  DocumentCatalogPage,
  DocumentCategory,
  DocumentCategoryResult,
  DocumentNameResult,
  UnusedCompanies,
  DocumentCompanyAssignment,
  DocumentDeletionInput,
  DocumentDeletionResult,
  DocumentDeletionsAccepted,
  DocumentListCursor,
  DocumentListFilters,
  DocumentSourceAttribution,
  EvidencePageViewResult,
  EvidenceSpanResult,
  LexicalSearchStrategy,
  OriginalSource,
  PdfPageImage,
  PastedTextDocumentInput,
  ProcessingRunResult,
  QuestionSpellingEdit,
  ReplaceDocumentCompaniesCommand,
  ReplaceDocumentSourceAttribution,
  ResearchModel,
  ResearchContextSummary,
  ResearchModelOptions,
  ResearchOutputMode,
  ResearchPromptExport,
  ResearchRejectionDiagnostic,
  ResearchRequestInput,
  ResearchSourceHit,
  ResearchStreamEvent,
  RetrievalContextSource,
  RetrievalUsage,
  SourceAttributionChoice,
  SourceAttributionPage,
  UpdateCompanyDetailsCommand,
} from "./contracts.ts";
export { COMPANY_ALIAS_LIMIT, COMPANY_ASSIGNMENT_LIMIT } from "./contracts.ts";
export {
  ApiProtocolError,
  ApiRequestError,
  ApiTransportError,
  requireLocalApiPath,
  requireLocalSourcePath,
} from "./transport.ts";

export type PdfLayoutPreview = components["schemas"]["PdfLayoutPreview"];
export type ProcessingRecovery = components["schemas"]["ProcessingRecovery"];
type RetryCommand = components["schemas"]["RetryProcessing"];

function validCommand(value: unknown): value is RetryCommand {
  return (
    isRecord(value) &&
    isUuid(value.processing_run_id) &&
    (value.action == null || value.action === "reparse_html") &&
    typeof value.attempt === "number" &&
    Number.isSafeInteger(value.attempt) &&
    value.attempt >= 1 &&
    value.attempt < 3
  );
}

const RESEARCH_TOTAL_TIMEOUT_MS = 10 * 60_000;
const CAPTURE_TIMEOUT_MESSAGE =
  "The upload timed out. The document may have been saved. Refresh the document list before retrying.";

function documentCompaniesPath(documentId: string): string {
  if (!isUuid(documentId)) {
    throw new ApiProtocolError("The document identifier is invalid.");
  }
  return `/api/v1/documents/${documentId}/companies`;
}

export function createApiClient(
  send: FetchImplementation = globalThis.fetch.bind(globalThis),
) {
  const fetchImplementation: FetchImplementation = (input, init) => {
    const method = init?.method?.toUpperCase() ?? "GET";
    if (["GET", "HEAD", "OPTIONS"].includes(method)) return send(input, init);

    const headers = new Headers(init?.headers);
    headers.set("x-research-request", "1");
    return send(input, {
      ...init,
      headers: Object.fromEntries(headers),
      mode: "same-origin",
    });
  };

  return {
    conversations: conversationApi(fetchImplementation),
    sec: secApi(fetchImplementation),
    pdfBatches: pdfBatches(fetchImplementation),
    async listCompanies(
      query: string,
      cursor?: string,
      assignedOnly = true,
    ): Promise<CompanyCatalogPage> {
      if (cursor !== undefined && !isCompanyCursor(cursor)) {
        throw new ApiProtocolError();
      }
      const params = new URLSearchParams({
        q: query,
        page_size: String(COMPANY_PAGE_SIZE),
        assigned_only: String(assignedOnly),
      });
      if (cursor !== undefined) params.set("cursor", cursor);
      const page = await requestJson(
        fetchImplementation,
        `/api/v1/companies?${params}`,
        isCompanyCatalogPage,
        { cache: "no-store" },
      );
      if (cursor !== undefined && page.next_cursor === cursor) {
        throw new ApiProtocolError("The company list did not advance.");
      }
      return page;
    },

    listUnusedCompanies(signal?: AbortSignal): Promise<UnusedCompanies> {
      return requestJson(
        fetchImplementation,
        "/api/v1/companies/unused",
        (value): value is UnusedCompanies =>
          isRecord(value) &&
          Array.isArray(value.items) &&
          value.items.length <= 100 &&
          value.items.every(isCompanySummary) &&
          typeof value.has_more === "boolean",
        { cache: "no-store", signal },
      );
    },

    /** The server refuses a company that a document uses. */
    async deleteCompany(companyId: string): Promise<void> {
      if (!isUuid(companyId))
        throw new ApiProtocolError("The company identifier is invalid.");
      await withRequestTimeout(undefined, 30_000, async (signal) => {
        const response = await fetchImplementation(
          `/api/v1/companies/${companyId}`,
          { method: "DELETE", signal },
        );
        if (!response.ok) throw await requestError(response);
        if (response.status !== 204) throw new ApiProtocolError();
      });
    },

    createCompany(name: string, ticker?: string): Promise<CompanySummary> {
      return requestJson(
        fetchImplementation,
        "/api/v1/companies",
        isCompanySummary,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ name, ticker }),
        },
      );
    },

    async updateCompanyDetails(
      companyId: string,
      changes: UpdateCompanyDetailsCommand,
    ): Promise<CompanySummary> {
      if (!isUuid(companyId))
        throw new ApiProtocolError("The company identifier is invalid.");
      const company = await requestJson(
        fetchImplementation,
        `/api/v1/companies/${companyId}`,
        isCompanySummary,
        {
          method: "PATCH",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(changes),
        },
      );
      if (company.company_id !== companyId.toLowerCase())
        throw new ApiProtocolError();
      return company;
    },

    async replaceDocumentCategory(
      documentId: string,
      category: DocumentCategory,
    ): Promise<DocumentCategoryResult> {
      if (!isUuid(documentId)) {
        throw new ApiProtocolError("The document identifier is invalid.");
      }
      return requestJson(
        fetchImplementation,
        `/api/v1/documents/${documentId}/category`,
        (value): value is DocumentCategoryResult =>
          isRecord(value) &&
          value.document_id === documentId.toLowerCase() &&
          value.document_type === category,
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ document_type: category }),
        },
      );
    },

    /** Null restores the original title. */
    async renameDocument(
      documentId: string,
      title: string | null,
    ): Promise<DocumentNameResult> {
      if (!isUuid(documentId))
        throw new ApiProtocolError("The document identifier is invalid.");
      return requestJson(
        fetchImplementation,
        `/api/v1/documents/${documentId}/title`,
        (value): value is DocumentNameResult =>
          isRecord(value) &&
          value.document_id === documentId.toLowerCase() &&
          typeof value.title === "string" &&
          value.title.length > 0 &&
          (title === null || value.title === title),
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ title }),
        },
      );
    },

    async replaceDocumentSourceAttribution(
      documentId: string,
      command: ReplaceDocumentSourceAttribution,
    ): Promise<DocumentSourceAttribution> {
      if (!isUuid(documentId) || !isUuid(command.document_version_id)) {
        throw new ApiProtocolError("The document identifier is invalid.");
      }
      const attribution = await requestJson(
        fetchImplementation,
        `/api/v1/documents/${documentId}/source-attribution`,
        isDocumentSourceAttribution,
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(command),
        },
      );
      if (
        attribution.document_id !== documentId.toLowerCase() ||
        attribution.document_version_id !==
          command.document_version_id.toLowerCase()
      ) {
        throw new ApiProtocolError("The source attribution does not match.");
      }
      return attribution;
    },

    async editDocumentCompanies(
      command: components["schemas"]["EditDocumentCompanies"],
    ) {
      return requestJson(
        fetchImplementation,
        "/api/v1/documents/companies",
        (value): value is components["schemas"]["CompanyEditResult"] =>
          isRecord(value) &&
          Number.isSafeInteger(value.changed) &&
          Number(value.changed) >= 0 &&
          Number(value.changed) <= command.targets.length,
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(command),
        },
      );
    },

    async getDocumentCompanies(
      documentId: string,
      signal?: AbortSignal,
    ): Promise<DocumentCompanyAssignment> {
      const assignment = await requestJson(
        fetchImplementation,
        documentCompaniesPath(documentId),
        isDocumentCompanyAssignment,
        { signal, cache: "no-store" },
      );
      if (assignment.document_id !== documentId.toLowerCase())
        throw new ApiProtocolError();
      return assignment;
    },

    async replaceDocumentCompanies(
      documentId: string,
      command: ReplaceDocumentCompaniesCommand,
    ): Promise<DocumentCompanyAssignment> {
      const assignment = await requestJson(
        fetchImplementation,
        documentCompaniesPath(documentId),
        isDocumentCompanyAssignment,
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(command),
        },
      );
      const expectedIds = new Set(
        command.company_ids.map((id) => id.toLowerCase()),
      );
      const groups = command.sec_groups ?? [];
      for (const group of groups)
        if (group.company_id) expectedIds.add(group.company_id.toLowerCase());
      const created = groups.filter((group) => !group.company_id);
      if (
        assignment.document_id !== documentId.toLowerCase() ||
        assignment.document_version_id !==
          command.expected_document_version_id.toLowerCase() ||
        assignment.companies.length !== expectedIds.size + created.length ||
        [...expectedIds].some(
          (id) => !assignment.companies.some((c) => c.company_id === id),
        ) ||
        groups.some(
          (group) =>
            !assignment.companies.some(
              (company) =>
                (group.company_id
                  ? company.company_id === group.company_id
                  : !expectedIds.has(company.company_id)) &&
                company.name === group.name &&
                (company.ticker ?? null) === (group.ticker ?? null),
            ),
        )
      ) {
        throw new ApiProtocolError();
      }
      return assignment;
    },

    async deleteDocuments(
      input: DocumentDeletionInput,
      signal?: AbortSignal,
    ): Promise<DocumentDeletionsAccepted> {
      if (
        !isRecord(input) ||
        Object.keys(input).length !== 2 ||
        input.confirm_permanent !== true ||
        !Array.isArray(input.document_ids) ||
        input.document_ids.length === 0 ||
        input.document_ids.length > 100 ||
        !input.document_ids.every(isUuid) ||
        new Set(input.document_ids.map((id) => id.toLowerCase())).size !==
          input.document_ids.length
      ) {
        throw new ApiProtocolError(
          "Explicit confirmed document selection is required.",
        );
      }
      const accepted = await requestJson(
        fetchImplementation,
        "/api/v1/documents/deletions",
        isDocumentDeletionsAccepted,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(input),
          cache: "no-store",
          signal,
        },
      );
      const ids = input.document_ids.map((id) => id.toLowerCase());
      if (
        accepted.items.length !== ids.length ||
        accepted.items.some((item, index) => item.document_id !== ids[index]) ||
        new Set(accepted.dispatch_pending_document_ids).size !==
          accepted.dispatch_pending_document_ids.length ||
        accepted.dispatch_pending_document_ids.some(
          (id) =>
            !accepted.items.some(
              (item) => item.document_id === id && item.state === "PENDING",
            ),
        )
      ) {
        throw new ApiProtocolError();
      }
      return accepted;
    },

    async getDocumentDeletion(
      documentId: string,
      signal?: AbortSignal,
    ): Promise<DocumentDeletionResult> {
      if (!isUuid(documentId)) {
        throw new ApiProtocolError("The document identifier is invalid.");
      }
      const result = await requestJson(
        fetchImplementation,
        `/api/v1/documents/${documentId}/deletion`,
        isDocumentDeletionResult,
        { signal, cache: "no-store" },
      );
      if (result.document_id !== documentId.toLowerCase()) {
        throw new ApiProtocolError();
      }
      return result;
    },

    searchArchive(
      input: ArchiveSearchInput,
      signal?: AbortSignal,
    ): Promise<ArchiveSearchResult> {
      return requestJson(
        fetchImplementation,
        "/api/v1/archive-search",
        isArchiveSearchResult,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(input),
          signal,
          cache: "no-store",
        },
        EXTENDED_TIMEOUT_MS,
        input.mode === "keyword"
          ? undefined
          : "The search timed out. The server may still finish. Retrying can incur another provider charge.",
      );
    },

    async findSourceAttributions(
      query: string,
      cursor?: string,
    ): Promise<SourceAttributionPage> {
      if (cursor !== undefined && !isSourceAttributionCursor(cursor)) {
        throw new ApiProtocolError();
      }
      const params = new URLSearchParams();
      if (query !== "") params.set("q", query);
      if (cursor !== undefined) params.set("cursor", cursor);
      const page = await requestJson(
        fetchImplementation,
        `/api/v1/documents/source-attributions?${params}`,
        isSourceAttributionPage,
        { cache: "no-store" },
      );
      if (cursor !== undefined && page.next_cursor === cursor) {
        throw new ApiProtocolError("The attribution list did not advance.");
      }
      return page;
    },

    async listDocuments(
      after?: DocumentListCursor,
      signal?: AbortSignal,
      filters: ArchiveFilters & DocumentListFilters = {},
    ): Promise<DocumentCatalogPage> {
      if (after !== undefined && !isDocumentListCursor(after)) {
        throw new ApiProtocolError("The document list cursor is invalid.");
      }
      const query = new URLSearchParams({ page_size: "20" });
      query.set("include_processing_versions", "true");
      for (const key of [
        "company_id",
        "published_from",
        "published_to",
        "document_type",
        "media_type",
        "processing_state",
        "version_status",
        "source_attribution",
        "source_attribution_kind",
      ] as const) {
        const value = filters[key];
        if (value != null) query.set(key, value);
      }
      for (const key of [
        "company_ids",
        "source_authors",
        "source_handles",
      ] as const) {
        for (const value of filters[key] ?? []) query.append(key, value);
      }
      if (after !== undefined) {
        query.set("after_created_at", after.created_at);
        query.set("after_document_id", after.document_id);
      }
      const page = await requestJson(
        fetchImplementation,
        `/api/v1/documents?${query}`,
        isDocumentCatalogPage,
        { signal, cache: "no-store" },
      );
      if (
        page.items.length > 20 ||
        (after !== undefined &&
          page.next_cursor?.document_id === after.document_id &&
          page.next_cursor.created_at === after.created_at)
      ) {
        throw new ApiProtocolError("The document list did not advance.");
      }
      return page;
    },

    captureDocument(
      input: CaptureDocumentInput,
      signal?: AbortSignal,
    ): Promise<DocumentAccepted> {
      const body = new FormData();
      body.set("file", input.file);
      if (input.companySelection)
        body.set("company_selection", JSON.stringify(input.companySelection));
      body.set("title", input.title);
      body.set("language", input.language ?? "en");
      if (input.documentType !== undefined) {
        body.set("document_type", input.documentType);
      }
      if (input.authorName) {
        body.set("author_name", input.authorName);
      }
      if (input.username) {
        body.set("username", input.username);
      }
      if (input.publishedAt) {
        body.set("published_at", input.publishedAt);
      }
      if (input.availableAt) {
        body.set("available_at", input.availableAt);
      }

      return requestJson(
        fetchImplementation,
        "/api/v1/documents",
        isDocumentAccepted,
        { method: "POST", body, signal },
        EXTENDED_TIMEOUT_MS,
        CAPTURE_TIMEOUT_MESSAGE,
      );
    },

    capturePastedText(
      input: PastedTextDocumentInput,
      signal?: AbortSignal,
    ): Promise<DocumentAccepted> {
      return requestJson(
        fetchImplementation,
        "/api/v1/documents/text",
        isDocumentAccepted,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(input),
          signal,
        },
        EXTENDED_TIMEOUT_MS,
        CAPTURE_TIMEOUT_MESSAGE,
      );
    },

    async previewPdfLayout(
      versionId: string,
      runId: string,
      signal?: AbortSignal,
    ): Promise<PdfLayoutPreview> {
      if (!isUuid(versionId) || !isUuid(runId)) throw new ApiProtocolError();
      return requestJson(
        fetchImplementation,
        `/api/v1/processing-runs/by-version/${versionId}/pdf-layout-preview?expected_run=${runId}`,
        (v): v is PdfLayoutPreview => isPdfQuote(v, versionId, runId),
        { signal },
      );
    },

    async confirmPdfLayout(
      quote: PdfLayoutPreview,
      requestId: string,
      signal?: AbortSignal,
    ): Promise<components["schemas"]["PdfUpgradeAccepted"]> {
      const version = quote.document_version_id;
      if (
        !quote.can_submit ||
        quote.pending_run_id !== null ||
        !isUuid(version) ||
        !isUuid(quote.active_run_id) ||
        !isUuid(requestId) ||
        quote.with_retries_micro_usd > quote.remaining_micro_usd
      )
        throw new ApiProtocolError();
      const confirmation: components["schemas"]["ConfirmPdfUpgrade"] = {
        request_id: requestId,
        expected_run: quote.active_run_id,
        preview_config: quote.preview_config,
        embedding_config_version: quote.embedding_config_version,
        with_retries_micro_usd: quote.with_retries_micro_usd,
        confirmed: true,
      };
      return requestJson(
        fetchImplementation,
        `/api/v1/processing-runs/by-version/${version}/pdf-layout-upgrade`,
        (v): v is components["schemas"]["PdfUpgradeAccepted"] =>
          isRecord(v) &&
          v.request_id === requestId &&
          v.document_version_id === version &&
          isUuid(v.processing_run_id) &&
          v.processing_run_id !== quote.active_run_id,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(confirmation),
          signal,
        },
      );
    },

    async processingRecovery(
      versionId: string,
      command: RetryCommand | null,
      signal?: AbortSignal,
    ): Promise<ProcessingRecovery> {
      if (!isUuid(versionId) || (command !== null && !validCommand(command))) {
        throw new ApiProtocolError();
      }
      return requestJson(
        fetchImplementation,
        `/api/v1/processing-runs/by-version/${versionId}/retry`,
        (value): value is ProcessingRecovery => {
          if (
            !isProcessingRunResult(value) ||
            !("retry" in value) ||
            value.document_version_id !== versionId ||
            (value.state === "FAILED"
              ? typeof value.error_summary !== "string"
              : value.error_summary !== null)
          )
            return false;
          if (command)
            return (
              value.retry === null &&
              (command.action === "reparse_html"
                ? value.state === "CAPTURED" &&
                  value.processing_run_id !== command.processing_run_id
                : value.state === "INDEXING" &&
                  value.processing_run_id === command.processing_run_id)
            );
          return (
            value.retry === null ||
            (value.state === "FAILED" &&
              validCommand(value.retry) &&
              value.retry.processing_run_id === value.processing_run_id)
          );
        },
        command
          ? {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({
                processing_run_id: command.processing_run_id,
                attempt: command.attempt,
                ...(command.action ? { action: command.action } : {}),
              }),
              signal,
            }
          : { signal },
      );
    },

    getProcessingRun(
      processingStatusUrl: string,
      signal?: AbortSignal,
    ): Promise<ProcessingRunResult> {
      return requestJson(
        fetchImplementation,
        requireLocalApiPath(processingStatusUrl),
        isProcessingRunResult,
        { signal },
      );
    },

    getResearchModelOptions(
      signal?: AbortSignal,
    ): Promise<ResearchModelOptions> {
      return requestJson(
        fetchImplementation,
        "/api/v1/research-requests/models",
        isResearchModelOptions,
        { signal },
      );
    },

    suggestQuestionSpelling(
      question: string,
      signal?: AbortSignal,
    ): Promise<QuestionSpellingSuggestion> {
      return requestJson(
        fetchImplementation,
        "/api/v1/research-requests/spelling-suggestion",
        (value): value is QuestionSpellingSuggestion =>
          isQuestionSpellingSuggestion(value, question),
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          cache: "no-store",
          body: JSON.stringify({ question }),
          signal,
        },
        1_500,
      );
    },

    async *streamResearch(
      input: ResearchRequestInput,
      signal?: AbortSignal,
      onTurn?: (turn: Admission) => void,
    ): AsyncGenerator<ResearchStreamEvent> {
      const connection = new AbortController();
      const total = AbortSignal.timeout(RESEARCH_TOTAL_TIMEOUT_MS);
      const signals = [connection.signal, total];
      if (signal) signals.push(signal);
      const combined = AbortSignal.any(signals);
      let idleTimer: ReturnType<typeof setTimeout> | undefined;
      function resetIdleTimer() {
        clearTimeout(idleTimer);
        idleTimer = setTimeout(() => connection.abort(), EXTENDED_TIMEOUT_MS);
      }
      let response: Response | undefined;
      try {
        resetIdleTimer();
        response = await fetchImplementation("/api/v1/research-requests", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(input),
          signal: combined,
        });
        if (!response.ok) {
          throw await requestError(
            response,
            `The web server did not receive a complete research response (HTTP ${response.status}). The API connection may have timed out. The server may still finish; retrying can incur another provider charge.`,
          );
        }
        yield* decodeResearchStream(
          response,
          resetIdleTimer,
          input.conversation,
          onTurn,
        );
      } catch (error) {
        signal?.throwIfAborted();
        if (combined.aborted) {
          throw new ApiTransportError(
            "The research request timed out. The server may still finish; retrying can incur another provider charge.",
          );
        }
        if (
          error instanceof ApiProtocolError ||
          error instanceof ApiRequestError
        )
          throw error;
        throw new ApiTransportError(
          response
            ? "The connection to the research API closed before the answer finished. The server may still finish; retrying can incur another provider charge."
            : "The connection to the research API failed before a response arrived. The server may still finish; retrying can incur another provider charge.",
        );
      } finally {
        clearTimeout(idleTimer);
        connection.abort();
      }
    },

    resolveEvidenceSpan(
      evidenceSpanId: string,
      signal?: AbortSignal,
    ): Promise<EvidenceSpanResult> {
      if (!isUuid(evidenceSpanId)) {
        return Promise.reject(
          new ApiProtocolError("The citation identifier is invalid."),
        );
      }
      return requestJson(
        fetchImplementation,
        `/api/v1/evidence-spans/${encodeURIComponent(evidenceSpanId)}`,
        isEvidenceSpanResult,
        { signal },
      );
    },

    /** Queue or read a marked page. Repeat the call while the state is PENDING. */
    requestPageView(
      evidenceSpanId: string,
      signal?: AbortSignal,
    ): Promise<EvidencePageViewResult> {
      if (!isUuid(evidenceSpanId)) {
        return Promise.reject(
          new ApiProtocolError("The citation identifier is invalid."),
        );
      }
      return requestJson(
        fetchImplementation,
        `/api/v1/evidence-spans/${encodeURIComponent(evidenceSpanId)}/page-view`,
        (value): value is EvidencePageViewResult =>
          isEvidencePageViewResult(value) &&
          value.evidence_span_id === evidenceSpanId,
        { method: "POST", mode: "same-origin", cache: "no-store", signal },
      );
    },

    async openOriginal(
      documentId: string,
      documentVersionId: string,
      signal?: AbortSignal,
    ): Promise<OriginalSource> {
      if (!isUuid(documentId) || !isUuid(documentVersionId)) {
        throw new ApiProtocolError("The source identifier is invalid.");
      }

      return withRequestTimeout<OriginalSource>(
        signal,
        EXTENDED_TIMEOUT_MS,
        async (requestSignal) => {
          const response = await fetchImplementation(
            `/api/v1/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(documentVersionId)}/original`,
            { signal: requestSignal, cache: "no-store" },
          );
          if (!response.ok) {
            throw await requestError(response);
          }

          const mediaType = response.headers
            .get("content-type")
            ?.split(";", 1)[0]
            .trim()
            .toLowerCase();
          if (mediaType === "application/pdf") {
            const content = await response.blob();
            if (content.size === 0) {
              throw new ApiProtocolError("The source document is empty.");
            }
            return { kind: "PDF", content };
          }
          if (mediaType === "text/plain") {
            return { kind: "TEXT", content: await response.text() };
          }
          throw new ApiProtocolError("The source media type is invalid.");
        },
      );
    },
  } as const;
}

export const apiClient = createApiClient();
