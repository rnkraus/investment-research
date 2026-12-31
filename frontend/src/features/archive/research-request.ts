import type {
  ArchiveFilters,
  LexicalSearchStrategy,
  QuestionSpellingEdit,
  ResearchModel,
  ResearchModelOptions,
  ResearchOutputMode,
  ResearchRequestInput,
} from "../../lib/api/client.ts";
import { archiveCopy } from "./copy.ts";
import { pageLocation } from "./page-location.ts";
import type { ResearchCitation, ResearchSession } from "./research-session.ts";

type TemporaryTurn = {
  question: string;
  interpretation?: string;
  session: ResearchSession;
};

export function incognitoHistory(turns: readonly TemporaryTurn[]) {
  const history: NonNullable<
    ResearchRequestInput["incognito_context"]
  >["history"][number][] = [];
  for (const turn of turns.slice(-3).reverse()) {
    if (turn.session.status !== "COMPLETED") break;
    const statements = turn.session.statements.slice(0, 6);
    if (
      !statements.length ||
      statements.some(
        (s) => !s.citations.some((c) => c.relationship === "SUPPORTS"),
      )
    )
      break;
    history.unshift({
      question: turn.question,
      search_question: turn.interpretation ?? turn.question,
      statements: statements.map((s) => ({
        text: Array.from(s.text).slice(0, 600).join(""),
        references: s.citations.slice(0, 10).map((c) => c.evidenceSpanId),
      })),
    });
    if (!turn.interpretation) break;
  }
  return history;
}

export const DEFAULT_RESEARCH_MODEL: ResearchModel = "gpt-6.2-sol";

const MODEL_LABELS: Record<ResearchModel, string> = {
  "gpt-5.6-terra": archiveCopy.research.legacyTerraModel,
  "gpt-5.6-luna": archiveCopy.research.legacyLunaModel,
  "gpt-6-luna": archiveCopy.research.lunaModel,
  "gpt-6.1-terra": archiveCopy.research.terraModel,
  "gpt-6.2-sol": archiveCopy.research.solModel,
};

export function modelLabel(model: string): string {
  return (
    Object.entries(MODEL_LABELS).find(([id]) => id === model)?.[1] ?? model
  );
}

export const SEARCH_MODES = [
  "standard",
  "automatic",
  "decomposition",
  "luna",
  "pointwise",
] as const;

export const DEFAULT_POINTWISE_MIN_SCORE = 1;
export type PointwiseMinimumScore = 0 | 1 | 2 | 3;

export type SearchMode = (typeof SEARCH_MODES)[number];

export function defaultSearchMode(options?: ResearchModelOptions): SearchMode {
  return options?.luna_reranking_enabled ? "pointwise" : "standard";
}

export function isSearchMode(value: string): value is SearchMode {
  return (SEARCH_MODES as readonly string[]).includes(value);
}

export function isLunaSearchMode(mode: SearchMode): boolean {
  return mode === "luna" || mode === "pointwise";
}

export interface ResearchRequestChoices {
  readonly question: string;
  readonly incognito: boolean;
  readonly searchMode: SearchMode;
  readonly pointwiseMinScore?: PointwiseMinimumScore;
  readonly lexicalStrategy: LexicalSearchStrategy;
  readonly generationModel: ResearchModel;
  readonly supportModel: ResearchModel;
  readonly filters: ArchiveFilters;
  readonly documentIds: readonly string[] | undefined;
  /** What the request returns; defaults to a validated answer. */
  readonly focusDocumentIds?: readonly string[];
  readonly outputMode?: ResearchOutputMode;
}

/** Translate the form choices into the request the server accepts, or undefined until ready. */
export function buildResearchRequestInput(
  choices: ResearchRequestChoices,
  options: ResearchModelOptions | undefined,
): ResearchRequestInput | undefined {
  if (choices.documentIds === undefined || options === undefined) {
    return undefined;
  }
  const ids = choices.focusDocumentIds ?? [];
  if (
    ids.length > 3 ||
    new Set(ids).size !== ids.length ||
    (choices.documentIds.length &&
      ids.some((id) => !choices.documentIds?.includes(id)))
  )
    return undefined;
  const { searchMode } = choices;
  const pointwise =
    options.luna_reranking_enabled === true && searchMode === "pointwise";
  return {
    question: choices.question,
    incognito: choices.incognito,
    mode: choices.outputMode ?? "answer",
    lexical_strategy: options.provider_enabled
      ? choices.lexicalStrategy
      : undefined,
    decompose_query:
      options.query_decomposition_enabled === true &&
      searchMode === "decomposition",
    query_decomposition_mode:
      options.automatic_query_decomposition_enabled === true &&
      searchMode === "automatic"
        ? "auto"
        : undefined,
    rerank_with_luna:
      options.luna_reranking_enabled === true && isLunaSearchMode(searchMode),
    luna_strategy: pointwise ? "pointwise" : undefined,
    ...(pointwise
      ? {
          pointwise_min_score:
            choices.pointwiseMinScore ?? DEFAULT_POINTWISE_MIN_SCORE,
        }
      : {}),
    generation_model: options.provider_enabled
      ? choices.generationModel
      : DEFAULT_RESEARCH_MODEL,
    support_model: options.provider_enabled
      ? choices.supportModel
      : DEFAULT_RESEARCH_MODEL,
    context: {
      ...choices.filters,
      document_ids: choices.documentIds,
      ...(ids.length ? { focus_document_ids: [...ids].sort() } : {}),
      temporal_mode: "CURRENT",
    },
  };
}

/** Keep the current model when the server still offers it, else fall back to the first offer. */
export function availableModel(
  current: ResearchModel,
  offered: readonly ResearchModel[],
): ResearchModel {
  return offered.includes(current)
    ? current
    : (offered[0] ?? DEFAULT_RESEARCH_MODEL);
}

export function isModelSelectionReady(
  options: ResearchModelOptions | undefined,
  generationModel: ResearchModel,
  supportModel: ResearchModel,
): boolean {
  return (
    options !== undefined &&
    (!options.provider_enabled ||
      (options.generation_models.includes(generationModel) &&
        options.support_models.includes(supportModel)))
  );
}

export interface SpellingSegment {
  readonly start: number;
  readonly text: string;
  readonly changed: boolean;
}

/** Split a question into unchanged and suggested parts, counting Unicode code points. */
export function spellingSegments(
  question: string,
  edits: readonly QuestionSpellingEdit[],
): SpellingSegment[] {
  const characters = Array.from(question);
  const segments: SpellingSegment[] = [];
  let start = 0;
  for (const edit of edits) {
    if (edit.start > start) {
      segments.push({
        start,
        text: characters.slice(start, edit.start).join(""),
        changed: false,
      });
    }
    segments.push({ start: edit.start, text: edit.replacement, changed: true });
    start = edit.end;
  }
  if (start < characters.length) {
    segments.push({
      start,
      text: characters.slice(start).join(""),
      changed: false,
    });
  }
  return segments;
}

export function acceptedSpelling(segments: readonly SpellingSegment[]): string {
  return segments.map((part) => part.text).join("");
}

const tokenFormat = new Intl.NumberFormat("en-US");
const costFormat = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 4,
  maximumFractionDigits: 6,
});

export function formatCost(microUsd: number) {
  return costFormat.format(microUsd / 1_000_000);
}

export function usageDetails(
  usage: NonNullable<ResearchSession["providerUsage"]>,
) {
  const details: string[] = [];
  if (usage.generation_model !== null)
    details.push(modelLabel(usage.generation_model));
  if (usage.input_tokens !== null && usage.output_tokens !== null) {
    details.push(`${tokenFormat.format(usage.input_tokens)} input tokens`);
    details.push(`${tokenFormat.format(usage.output_tokens)} output tokens`);
  }
  return details;
}

export function usageWarnings(
  usage: NonNullable<ResearchSession["providerUsage"]>,
) {
  const warnings: string[] = [];
  if (usage.conservative_cost_micro_usd > 0)
    warnings.push(
      `${formatCost(usage.conservative_cost_micro_usd)} counted conservatively`,
    );
  if (usage.unknown_usage_attempts > 0) warnings.push("Some usage unavailable");
  return warnings;
}

export function formatResearchUsage(
  usage: NonNullable<ResearchSession["providerUsage"]>,
): string {
  const details = usageDetails(usage);
  if (usage.estimated_cost_micro_usd !== null)
    details.push(`Est. ${formatCost(usage.estimated_cost_micro_usd)}`);
  details.push(...usageWarnings(usage));
  details.push("Vector database query charges excluded");
  return details.join(" · ");
}

type CitationLocator = NonNullable<ResearchCitation["source"]>["locator"];

/** Label a citation group by page, or by the text range from its first to last excerpt. */
export function citationLocation(
  locator: CitationLocator | undefined,
  lastLocator: CitationLocator | undefined,
): string | undefined {
  if (locator?.kind === "PDF_PAGE" || locator?.kind === "PDF_IMAGE_REGION") {
    return pageLocation(
      archiveCopy.citation.pageLabel,
      locator.page,
      locator.kind,
    );
  }
  if (locator?.kind === "TEXT_PASSAGE") {
    const end =
      lastLocator?.kind === "TEXT_PASSAGE"
        ? lastLocator.end_character
        : locator.end_character;
    return `${archiveCopy.citation.textRangeLabel} ${locator.start_character + 1}–${end}`;
  }
  return undefined;
}

/** Name the distinct retrieval ranks of a citation group in ascending order. */
export function citationRankLabel(
  citations: readonly Pick<ResearchCitation, "retrievalRank">[],
): string | undefined {
  const ranks = Array.from(
    new Set(
      citations.flatMap(({ retrievalRank }) =>
        retrievalRank === undefined ? [] : [retrievalRank],
      ),
    ),
  ).sort((left, right) => left - right);
  if (ranks.length === 0) {
    return undefined;
  }
  const label =
    ranks.length === 1
      ? archiveCopy.citation.retrievalRank
      : archiveCopy.citation.retrievalRanks;
  return `${label} #${ranks.join(", #")}`;
}
