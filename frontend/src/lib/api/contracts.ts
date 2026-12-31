import type { components, paths } from "./generated/schema";

export type CompanySummary = components["schemas"]["CompanySummary"];
export type CompanyCatalogPage = components["schemas"]["CompanyCatalogPage"];
export type UpdateCompanyDetailsCommand =
  components["schemas"]["UpdateCompanyDetailsCommand"];
export type DocumentCompanyAssignment =
  components["schemas"]["DocumentCompanyAssignment"];
export type ReplaceDocumentCompaniesCommand =
  components["schemas"]["ReplaceDocumentCompaniesCommand"];
export const COMPANY_ASSIGNMENT_LIMIT = 20;
export const COMPANY_ALIAS_LIMIT = 20;
export const COMPANY_PAGE_SIZE = 20;

export type DocumentAccepted = components["schemas"]["DocumentAccepted"];
export type DocumentCatalogEntry = Omit<
  components["schemas"]["DocumentCatalogEntry"],
  "companies" | "company_revision"
> & {
  readonly company_revision?: number;
  // Older API builds did not project assignments on catalog entries.
  readonly companies?: readonly CompanySummary[];
};
export type DocumentCategory = components["schemas"]["DocumentCategory"];
export type UnusedCompanies = components["schemas"]["UnusedCompanies"];
export type DocumentNameResult = components["schemas"]["DocumentNameResult"];
export type DocumentCategoryResult =
  components["schemas"]["DocumentCategoryResult"];
export type DocumentSourceAttribution =
  components["schemas"]["DocumentSourceAttribution"];
export type ReplaceDocumentSourceAttribution =
  components["schemas"]["ReplaceDocumentSourceAttribution"];
export type SourceAttributionChoice =
  components["schemas"]["SourceAttributionChoice"];
export type SourceAttributionPage =
  components["schemas"]["SourceAttributionPage"];
export type DocumentCatalogPage = Omit<
  components["schemas"]["DocumentCatalogPage"],
  "items" | "html_filter_enabled"
> & {
  readonly items: readonly DocumentCatalogEntry[];
  readonly html_filter_enabled?: boolean;
};
export type ArchiveSearchInput = components["schemas"]["ArchiveSearchInput"];
export type ArchiveSearchMode = ArchiveSearchInput["mode"];
export type LexicalSearchStrategy =
  components["schemas"]["LexicalSearchStrategy"];
// Default-valued capabilities are omitted on the wire for older clients.
type TitleHit = components["schemas"]["ArchiveDocumentHit"];
export type ArchiveSearchResult = Omit<
  components["schemas"]["ArchiveSearchResult"],
  "documents"
> & {
  readonly documents: readonly (Omit<TitleHit, "original_available"> & {
    readonly original_available?: boolean;
  })[];
};
export type DocumentListCursor = components["schemas"]["DocumentListCursor"];
export type DocumentDeletionInput =
  components["schemas"]["DocumentDeletionInput"];
export type DocumentDeletionResult =
  components["schemas"]["DocumentDeletionResult"];
export type DocumentDeletionsAccepted =
  components["schemas"]["DocumentDeletionsAccepted"];
export type ProcessingRunResult = components["schemas"]["ProcessingRunResult"];
export type PastedTextDocumentInput =
  components["schemas"]["PastedTextDocumentInput"];
export type ResearchRequestInput =
  components["schemas"]["ResearchRequestInput"];
export type ArchiveFilters = Pick<
  NonNullable<ResearchRequestInput["context"]>,
  | "company_id"
  | "company_ids"
  | "source_authors"
  | "source_handles"
  | "published_from"
  | "published_to"
  | "source_attribution"
  | "source_attribution_kind"
>;
export type DocumentListFilters = Pick<
  NonNullable<paths["/api/v1/documents"]["get"]["parameters"]["query"]>,
  "document_type" | "media_type" | "processing_state" | "version_status"
>;
export type ResearchModel = components["schemas"]["ResearchModel"];
export type ResearchModelOptions =
  components["schemas"]["ResearchModelOptions"];
/** Chat identifiers, sent only for requests that carry `conversation`. */
export type ResearchTurnEvent = components["schemas"]["ResearchTurnEvent"];
/** Events of a standalone request; the stream guard still rejects `research.turn`. */
export type ResearchStreamEvent = Exclude<
  components["schemas"]["ResearchStreamEvent"],
  ResearchTurnEvent
>;
export type QuestionSpellingSuggestion =
  components["schemas"]["QuestionSpellingSuggestion"];
export type QuestionSpellingEdit =
  components["schemas"]["QuestionSpellingEdit"];
export type ResearchUsageSummary =
  components["schemas"]["ResearchUsageSummary"];
export type ResearchRejectionDiagnostic =
  components["schemas"]["ResearchRejectionDiagnostic"];
export type RetrievalContextSource = components["schemas"]["ContextPassage"];
export type ResearchOutputMode = components["schemas"]["ResearchOutputMode"];
export type ResearchSourceHit = components["schemas"]["ResearchSourceHit"];
export type ResearchContextSummary =
  components["schemas"]["ResearchContextSummary"];
export type ResearchPromptExport =
  components["schemas"]["ResearchPromptExport"];
export type RetrievalUsage = components["schemas"]["RetrievalUsage"];
export type EvidenceSpanResult = components["schemas"]["EvidenceSpanResult"];
export type EvidencePageViewResult =
  components["schemas"]["EvidencePageViewResult"];
export type PdfPageImage = components["schemas"]["PdfPageImage"];
export type ApiErrorCode = components["schemas"]["ErrorCode"];

export type OriginalSource =
  | {
      readonly kind: "PDF";
      readonly content: Blob;
    }
  | {
      readonly kind: "TEXT";
      readonly content: string;
    };

export interface CaptureDocumentInput {
  readonly companySelection?: components["schemas"]["CompanySelection"];
  readonly file: File;
  readonly title: string;
  readonly language?: string;
  readonly documentType?: DocumentCategory;
  readonly authorName?: string;
  readonly username?: string;
  readonly publishedAt?: string;
  readonly availableAt?: string;
}
