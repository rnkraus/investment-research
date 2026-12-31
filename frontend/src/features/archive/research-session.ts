import { secViewerPath } from "./sec-source.ts";
import type { Turn } from "@/lib/api/conversations";
import type {
  ResearchContextSummary,
  ResearchOutputMode,
  ResearchPromptExport,
  ResearchRequestInput,
  EvidenceSpanResult,
  ResearchStreamEvent,
  ResearchRejectionDiagnostic,
  RetrievalUsage,
} from "@/lib/api/client";

export function researchScopeKey(input: ResearchRequestInput): string {
  const { context } = input;
  return JSON.stringify([
    input.mode,
    input.question.trim(),
    input.generation_model,
    input.support_model,
    input.lexical_strategy,
    input.decompose_query,
    input.query_decomposition_mode,
    input.rerank_with_luna,
    input.luna_strategy,
    input.pointwise_min_score,
    context?.temporal_mode,
    context?.company_id,
    context?.company_ids?.slice().sort() ?? [],
    context?.source_authors?.slice().sort() ?? [],
    context?.source_handles?.slice().sort() ?? [],
    context?.published_from,
    context?.published_to,
    context?.source_attribution,
    context?.source_attribution_kind,
    context?.document_ids?.slice().sort(),
    context?.focus_document_ids?.slice().sort() ?? [],
  ]);
}

export type ResearchSessionStatus =
  | "IDLE"
  | "RUNNING"
  | "COMPLETED"
  | "INSUFFICIENT"
  | "FAILED"
  | "PROMPT_EXPORTED"
  | "SOURCES_LISTED";

export type ResearchProgressStage = Extract<
  ResearchStreamEvent,
  { readonly event: "research.progress" }
>["stage"];

export const RESEARCH_PROGRESS_ORDER: readonly ResearchProgressStage[] = [
  "EMBEDDING_QUESTION",
  "SEARCHING_SOURCES",
  "SELECTING_PASSAGES",
  "LUNA_FALLBACK",
  "GENERATING_ANSWER",
  "VALIDATING_EVIDENCE",
  "SAVING_RESULT",
];

export type ResearchDisplayStage =
  | "PREPARING_QUESTION"
  | "FINDING_PASSAGES"
  | "DRAFTING_ANSWER"
  | "CHECKING_EVIDENCE";

const DISPLAY_STAGE_BY_PROGRESS_STAGE: Record<
  ResearchProgressStage,
  ResearchDisplayStage
> = {
  EMBEDDING_QUESTION: "PREPARING_QUESTION",
  SEARCHING_SOURCES: "FINDING_PASSAGES",
  SELECTING_PASSAGES: "FINDING_PASSAGES",
  LUNA_FALLBACK: "FINDING_PASSAGES",
  GENERATING_ANSWER: "DRAFTING_ANSWER",
  VALIDATING_EVIDENCE: "CHECKING_EVIDENCE",
  SAVING_RESULT: "CHECKING_EVIDENCE",
};

const RESEARCH_DISPLAY_ORDER: readonly ResearchDisplayStage[] = [
  "PREPARING_QUESTION",
  "FINDING_PASSAGES",
  "DRAFTING_ANSWER",
  "CHECKING_EVIDENCE",
];

/** Stages that only the answer path reaches; output modes stop before them. */
const ANSWER_ONLY_STAGES: ReadonlySet<ResearchProgressStage> = new Set([
  "GENERATING_ANSWER",
  "VALIDATING_EVIDENCE",
  "SAVING_RESULT",
]);
const ANSWER_ONLY_DISPLAY_STAGES: ReadonlySet<ResearchDisplayStage> = new Set([
  "DRAFTING_ANSWER",
  "CHECKING_EVIDENCE",
]);

export interface ResearchDisplayStep {
  readonly stage: ResearchDisplayStage;
  readonly status: "PENDING" | "ACTIVE" | "COMPLETED";
}

export interface ResearchCitation {
  readonly evidenceSpanId: string;
  readonly secSource?: string;
  readonly relationship: "SUPPORTS" | "CONFLICTS";
  readonly displayOrder: number;
  readonly retrievalRank?: number;
  readonly source?: EvidenceSpanResult;
}

export interface ResearchStatement {
  readonly statementId: string;
  readonly order: number;
  readonly text: string;
  readonly citations: readonly ResearchCitation[];
}

export interface ResearchSession {
  readonly status: ResearchSessionStatus;
  readonly mode: ResearchOutputMode;
  readonly researchRequestId?: string;
  readonly stage?: ResearchProgressStage;
  readonly progressStages: readonly ResearchProgressStage[];
  readonly coverage?: "COMPLETE" | "PARTIAL" | "CONFLICTING";
  readonly message?: string;
  readonly statements: readonly ResearchStatement[];
  readonly rejectionDiagnostic?: ResearchRejectionDiagnostic;
  readonly providerUsage?: NonNullable<
    Extract<
      ResearchStreamEvent,
      { readonly event: "answer.completed" }
    >["provider_usage"]
  >;
  readonly retrievalContext?: Extract<
    ResearchStreamEvent,
    { readonly event: "research.context" }
  >["sources"];
  /** Ranked search hits from sources-only mode; never validated evidence. */
  readonly sourceHits?: ResearchContextSummary;
  /** Exported prompts; answers produced from them are not archive-verified. */
  readonly promptExport?: ResearchPromptExport;
  readonly retrievalUsage?: RetrievalUsage;
}

export class ResearchSequenceError extends Error {
  constructor(message = "The research stream has an invalid event sequence.") {
    super(message);
    this.name = "ResearchSequenceError";
  }
}

export const EMPTY_RESEARCH_SESSION: ResearchSession = {
  status: "IDLE",
  mode: "answer",
  progressStages: [],
  statements: [],
};

/** Restore only validated statements. Review warnings stay outside the citation list. */
export function savedEvidenceSession(
  answer: NonNullable<Turn["answer"]>,
): ResearchSession {
  return {
    ...EMPTY_RESEARCH_SESSION,
    status: "COMPLETED",
    statements:
      answer.validation === "VALIDATED"
        ? answer.statements.map((statement, index) => ({
            statementId: statement.statement_id,
            order: statement.order ?? index,
            text: statement.text,
            citations: statement.citations.map((citation, position) => ({
              evidenceSpanId: citation.evidence_span_id,
              ...(citation.sec_source
                ? { secSource: citation.sec_source }
                : {}),
              relationship: citation.relationship,
              displayOrder: citation.display_order ?? position,
            })),
          }))
        : [],
  };
}

export function hasMissingCitations(session: ResearchSession) {
  return session.statements.some((statement) =>
    statement.citations.some((citation) => !citation.source),
  );
}

export function beginResearchSession(
  mode: ResearchOutputMode = "answer",
): ResearchSession {
  return {
    status: "RUNNING",
    mode,
    progressStages: [],
    statements: [],
  };
}

export function getResearchDisplaySteps(
  session: ResearchSession,
): readonly ResearchDisplayStep[] {
  const modeOrder =
    session.mode === "answer"
      ? RESEARCH_DISPLAY_ORDER
      : RESEARCH_DISPLAY_ORDER.filter(
          (stage) => !ANSWER_ONLY_DISPLAY_STAGES.has(stage),
        );
  const visibleOrder =
    session.progressStages.length > 0 &&
    session.progressStages[0] !== "EMBEDDING_QUESTION"
      ? modeOrder.slice(1)
      : modeOrder;
  const observedStages = new Set(
    session.progressStages.map(
      (stage) => DISPLAY_STAGE_BY_PROGRESS_STAGE[stage],
    ),
  );
  const activeStage =
    session.stage === undefined
      ? undefined
      : DISPLAY_STAGE_BY_PROGRESS_STAGE[session.stage];

  return visibleOrder.map((stage) => ({
    stage,
    status:
      stage === activeStage
        ? "ACTIVE"
        : observedStages.has(stage)
          ? "COMPLETED"
          : "PENDING",
  }));
}

function requireRunningSession(session: ResearchSession): void {
  if (session.status !== "RUNNING") {
    throw new ResearchSequenceError();
  }
}

function requireConsistentRequest(
  session: ResearchSession,
  event: ResearchStreamEvent,
): string {
  if (
    session.researchRequestId !== undefined &&
    session.researchRequestId !== event.research_request_id
  ) {
    throw new ResearchSequenceError();
  }
  return event.research_request_id;
}

function addStatement(
  session: ResearchSession,
  event: Extract<ResearchStreamEvent, { readonly event: "answer.statement" }>,
  researchRequestId: string,
): ResearchSession {
  if (
    session.statements.some(
      (statement) =>
        statement.statementId === event.statement_id ||
        statement.order === event.order,
    )
  ) {
    throw new ResearchSequenceError();
  }

  return {
    ...session,
    researchRequestId,
    stage: undefined,
    statements: [
      ...session.statements,
      {
        statementId: event.statement_id,
        order: event.order,
        text: event.text,
        citations: [],
      },
    ].sort((left, right) => left.order - right.order),
  };
}

function addCitation(
  session: ResearchSession,
  event: Extract<ResearchStreamEvent, { readonly event: "answer.citation" }>,
  researchRequestId: string,
): ResearchSession {
  let foundStatement = false;
  const statements = session.statements.map((statement) => {
    if (statement.statementId !== event.statement_id) {
      return statement;
    }
    foundStatement = true;
    if (
      statement.citations.some(
        (citation) =>
          citation.evidenceSpanId === event.evidence_span_id ||
          citation.displayOrder === event.display_order,
      )
    ) {
      throw new ResearchSequenceError();
    }
    return {
      ...statement,
      citations: [
        ...statement.citations,
        {
          evidenceSpanId: event.evidence_span_id,
          ...(event.sec_source ? { secSource: event.sec_source } : {}),
          relationship: event.relationship,
          displayOrder: event.display_order,
          retrievalRank: event.retrieval_rank ?? undefined,
        },
      ].sort((left, right) => left.displayOrder - right.displayOrder),
    };
  });

  if (!foundStatement) {
    throw new ResearchSequenceError();
  }
  return { ...session, researchRequestId, statements };
}

export function isSupportWarning(
  diagnostic: ResearchRejectionDiagnostic,
  acceptedCount: number,
) {
  const { statements, findings } = diagnostic;
  const total = acceptedCount + statements.length;
  const ordinals = new Set(statements.map((s) => s.ordinal));
  return (
    statements.length > 0 &&
    total <= 8 &&
    ordinals.size === statements.length &&
    statements.every(
      (s) =>
        s.ordinal >= 0 &&
        s.ordinal < total &&
        findings.some(
          (f) =>
            f.rule === "STATEMENT_SUPPORT" && f.statement_ordinal === s.ordinal,
        ),
    ) &&
    findings.every(
      (f) =>
        (f.rule === "COVERAGE" && f.statement_ordinal === null) ||
        (f.rule === "STATEMENT_SUPPORT" &&
          f.statement_ordinal !== null &&
          ordinals.has(f.statement_ordinal)),
    )
  );
}

export function applyResearchEvent(
  session: ResearchSession,
  event: ResearchStreamEvent,
): ResearchSession {
  requireRunningSession(session);
  const researchRequestId = requireConsistentRequest(session, event);
  if (session.mode !== "answer") {
    return applyOutputEvent(session, event, researchRequestId);
  }

  if (
    (event.event === "answer.completed" || event.event === "research.failed") &&
    event.diagnostic != null
  ) {
    if (
      (event.event === "research.failed" &&
        event.error.code !== "EVIDENCE_VALIDATION_FAILED") ||
      session.retrievalContext === undefined ||
      (event.event === "answer.completed" &&
        (event.coverage !== "PARTIAL" ||
          !isSupportWarning(event.diagnostic, session.statements.length))) ||
      event.diagnostic.statements.some((statement) =>
        statement.evidence.some((range) => {
          const source = session.retrievalContext?.find(
            (item) =>
              item.retrieval_candidate_id === range.retrieval_candidate_id,
          );
          return (
            source === undefined ||
            range.start_character < 0 ||
            range.end_character <= range.start_character ||
            range.end_character > Array.from(source.text).length
          );
        }),
      )
    ) {
      throw new ResearchSequenceError();
    }
  }
  switch (event.event) {
    case "research.context":
      if (
        session.retrievalContext !== undefined ||
        session.statements.length > 0 ||
        session.progressStages.some((stage) =>
          [
            "GENERATING_ANSWER",
            "VALIDATING_EVIDENCE",
            "SAVING_RESULT",
          ].includes(stage),
        )
      ) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        researchRequestId,
        retrievalContext: event.sources,
      };
    case "research.progress":
      if (session.statements.length > 0) {
        throw new ResearchSequenceError();
      }
      if (
        session.stage !== undefined &&
        RESEARCH_PROGRESS_ORDER.indexOf(event.stage) <=
          RESEARCH_PROGRESS_ORDER.indexOf(session.stage)
      ) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        researchRequestId,
        stage: event.stage,
        progressStages: [...session.progressStages, event.stage],
      };
    case "answer.statement":
      return addStatement(session, event, researchRequestId);
    case "answer.citation":
      return addCitation(session, event, researchRequestId);
    case "answer.completed":
      if (
        event.coverage === "INSUFFICIENT" ||
        session.statements.length === 0 ||
        session.statements.some((statement) => statement.citations.length === 0)
      ) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "COMPLETED",
        researchRequestId,
        stage: undefined,
        coverage: event.coverage,
        rejectionDiagnostic: event.diagnostic ?? undefined,
        providerUsage: event.provider_usage ?? undefined,
      };
    case "answer.insufficient":
      if (session.statements.length > 0) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "INSUFFICIENT",
        researchRequestId,
        stage: undefined,
        message: event.message,
        providerUsage: event.provider_usage ?? undefined,
      };
    case "research.sources":
    case "research.prompt_export":
      // An answer session never requests these output modes.
      throw new ResearchSequenceError();
    case "research.failed":
      if (session.statements.length > 0) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "FAILED",
        researchRequestId,
        stage: undefined,
        message: event.error.message,
        rejectionDiagnostic: event.diagnostic ?? undefined,
      };
  }
}

export function attachCitationSource(
  session: ResearchSession,
  source: EvidenceSpanResult,
): ResearchSession {
  if (session.status !== "COMPLETED") {
    throw new ResearchSequenceError();
  }

  let foundCitation = false;
  const statements = session.statements.map((statement) => ({
    ...statement,
    citations: statement.citations.map((citation) => {
      if (citation.evidenceSpanId !== source.evidence_span_id) {
        return citation;
      }
      foundCitation = true;
      return { ...citation, source };
    }),
  }));

  if (!foundCitation) {
    throw new ResearchSequenceError();
  }
  return { ...session, statements };
}

const MAX_SOURCE_REQUESTS = 4;

export async function resolveMissingCitations(
  session: ResearchSession,
  readSource: (
    id: string,
    signal: AbortSignal,
    secSource?: string,
  ) => Promise<EvidenceSpanResult>,
  signal: AbortSignal,
  onUpdate: (session: ResearchSession) => void,
) {
  if (session.status !== "COMPLETED") throw new ResearchSequenceError();
  const missing = new Map<string, string | undefined>();
  for (const statement of session.statements) {
    for (const citation of statement.citations) {
      const id = citation.evidenceSpanId;
      if (missing.has(id) && missing.get(id) !== citation.secSource)
        throw new ResearchSequenceError();
      if (!citation.source) missing.set(id, citation.secSource);
    }
  }

  let current = session;
  const pending = missing.entries();
  async function resolveNext() {
    while (!signal.aborted) {
      const next = pending.next();
      if (next.done) return;
      const [id, scope] = next.value;
      let source: EvidenceSpanResult;
      try {
        source = await readSource(id, signal, scope);
      } catch {
        // Keep this citation unresolved for a targeted retry.
        continue;
      }
      if (signal.aborted) return;
      if (
        source.evidence_span_id !== id ||
        (source.locator?.kind === "HTML_BLOCK") !== !!scope ||
        source.viewer_url !==
          (scope ? secViewerPath(scope, id) : `/sources/${id}`)
      ) {
        continue;
      }
      current = attachCitationSource(current, source);
      onUpdate(current);
    }
  }
  const workers = Math.min(MAX_SOURCE_REQUESTS, missing.size);
  await Promise.all(Array.from({ length: workers }, resolveNext));
}

/** Accept only retrieval progress, then exactly one terminal event of the requested mode. */
function applyOutputEvent(
  session: ResearchSession,
  event: ResearchStreamEvent,
  researchRequestId: string,
): ResearchSession {
  switch (event.event) {
    case "research.progress":
      if (
        ANSWER_ONLY_STAGES.has(event.stage) ||
        (session.stage !== undefined &&
          RESEARCH_PROGRESS_ORDER.indexOf(event.stage) <=
            RESEARCH_PROGRESS_ORDER.indexOf(session.stage))
      ) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        researchRequestId,
        stage: event.stage,
        progressStages: [...session.progressStages, event.stage],
      };
    case "research.sources":
      if (session.mode !== "sources_only") {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "SOURCES_LISTED",
        researchRequestId,
        stage: undefined,
        sourceHits: event.context,
        retrievalUsage: event.retrieval_usage,
      };
    case "research.prompt_export":
      if (session.mode !== "prompt_export") {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "PROMPT_EXPORTED",
        researchRequestId,
        stage: undefined,
        promptExport: event.export,
        retrievalUsage: event.retrieval_usage,
      };
    case "research.failed":
      if (event.diagnostic != null) {
        throw new ResearchSequenceError();
      }
      return {
        ...session,
        status: "FAILED",
        researchRequestId,
        stage: undefined,
        message: event.error.message,
      };
    default:
      // Output modes never generate, validate, or disclose answer context.
      throw new ResearchSequenceError();
  }
}
