"use client";

import { ChatCost, UsageDetails } from "./usage-details";
import { chatUsage, withRewriteUsage } from "./research-cost";
import type { Admission, Preview } from "@/lib/api/conversations";
import type { Conversations } from "./use-conversations";
import { ConversationTurns, Interpretation } from "./conversation-turns";
import { IncognitoButton } from "./incognito-button";
import { IncognitoTurns, type IncognitoTurn } from "./incognito-turns";
import { FollowUpPreview } from "./follow-up-preview";
import {
  ComposerTools,
  DEFAULT_FOLLOW_UP_MODE,
  type FollowUpMode,
} from "./composer-tools";
import {
  type ReactNode,
  type FormEvent,
  type MouseEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";

import {
  ApiProtocolError,
  ApiRequestError,
  ApiTransportError,
  apiClient,
  requireLocalSourcePath,
  type ArchiveFilters,
  type DocumentCatalogEntry,
  type EvidenceSpanResult,
  type QuestionSpellingEdit,
  type ResearchOutputMode,
  type ResearchRequestInput,
  type LexicalSearchStrategy,
} from "@/lib/api/client";

import { ResearchEvidence } from "./research-evidence";
import { CitationPreview } from "./citation-preview";
import { archiveCopy } from "./copy";
import {
  DEFAULT_KEYWORD_STRATEGY,
  KeywordStrategySelect,
} from "./keyword-strategy-select";
import { RetrievalContext } from "./retrieval-context";
import { RejectionDiagnostic } from "./rejection-diagnostic";

import { ResearchModelSettings } from "./research-model-settings";
import { PromptExportPanel, SourcesOnlyPanel } from "./research-output-panel";
import { ResearchProgress } from "./research-progress";
import {
  acceptedSpelling,
  buildResearchRequestInput,
  defaultSearchMode,
  incognitoHistory,
  isLunaSearchMode,
  isModelSelectionReady,
  isSearchMode,
  spellingSegments,
  type SearchMode,
} from "./research-request";
import {
  applyResearchEvent,
  researchScopeKey,
  resolveMissingCitations,
  beginResearchSession,
  isSupportWarning,
  EMPTY_RESEARCH_SESSION,
  ResearchSequenceError,
  type ResearchSession,
} from "./research-session";
import { useResearchModelOptions } from "./use-research-model-options";

interface ResearchWorkflowProps {
  readonly chat: Conversations;
  readonly onAdmission: (ready: boolean) => void;
  readonly resetVersion: number;
  readonly resetFilters: () => void;
  readonly scopeWarning: boolean;
  readonly contextChips: ReactNode;
  readonly documents?: readonly DocumentCatalogEntry[];
  readonly focusDocumentIds?: readonly string[];
  readonly documentIds: readonly string[] | undefined;
  readonly filters: ArchiveFilters;
  readonly onBusyChange: (busy: boolean) => void;
}

function safeErrorMessage(error: unknown): string {
  if (error instanceof ApiRequestError) {
    return error.requestId
      ? `${error.message} Request ID: ${error.requestId}`
      : error.message;
  }
  if (error instanceof ApiProtocolError || error instanceof ApiTransportError) {
    return error.message;
  }
  return archiveCopy.errors.unexpected;
}

const OUTPUT_MODES: readonly ResearchOutputMode[] = [
  "answer",
  "prompt_export",
  "sources_only",
];

function ResearchUsageLine({
  usage,
}: {
  usage: NonNullable<ResearchSession["providerUsage"]>;
}) {
  return (
    <p className="mb-2 text-xs text-muted">
      <UsageDetails usage={usage} />
    </p>
  );
}

export function ResearchWorkflow({
  chat,
  onAdmission,
  resetVersion,
  resetFilters,
  scopeWarning,
  contextChips,
  documents = [],
  focusDocumentIds = [],
  documentIds,
  filters,
  onBusyChange,
}: ResearchWorkflowProps) {
  const thread = useRef<HTMLDivElement>(null);
  const questionInputId = useId();
  const spellingHeadingId = useId();
  const searchModeId = useId();
  const outputModeId = useId();
  const requestController = useRef<AbortController | null>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const previewTrigger = useRef<HTMLAnchorElement>(null);
  const acceptSpellingButton = useRef<HTMLButtonElement>(null);
  const [previewSource, setPreviewSource] = useState<EvidenceSpanResult>();
  const { question, draft: setQuestion, active } = chat;
  const incognito = active.incognito === true;
  const [temporaryTurns, setTemporaryTurns] = useState<IncognitoTurn[]>([]);
  const [followMode, setFollowMode] = useState<FollowUpMode>(
    DEFAULT_FOLLOW_UP_MODE,
  );
  const [independent, setIndependent] = useState(false);
  const [seenReset, setSeenReset] = useState(resetVersion);
  const [live, setLive] = useState<{
    question: string;
    interpretation?: string;
  }>();
  const [pending, setPending] = useState<{
    key: string;
    input: ResearchRequestInput;
    preview: Pick<Preview, "resolution">;
    clarificationMessage?: string;
  }>();
  const retry = useRef<{ key: string; submission: string } | null>(null);
  const reset =
    followMode === "off" || independent || resetVersion !== seenReset;
  const previous = active.turns.at(-1);
  const blocked =
    scopeWarning ||
    active.waiting ||
    previous?.outcome === "RUNNING" ||
    chat.loading ||
    chat.writing;
  function editQuestion(text: string) {
    if (isBusy) return;
    setSpellingEdits(undefined);
    setPending(undefined);
    setQuestion(text);
    document.getElementById(questionInputId)?.focus();
  }
  function clearContext() {
    resetFilters();
    setIndependent(true);
    setPending(undefined);
    document.getElementById(questionInputId)?.focus();
  }

  useEffect(() => {
    const node = thread.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, []);
  const [spellingEdits, setSpellingEdits] =
    useState<readonly QuestionSpellingEdit[]>();
  const [selectedSearchMode, setSearchMode] = useState<SearchMode>();
  const [outputMode, setOutputMode] = useState<ResearchOutputMode>("answer");
  const [lexicalStrategy, setLexicalStrategy] = useState<LexicalSearchStrategy>(
    DEFAULT_KEYWORD_STRATEGY,
  );
  const [submittedScope, setSubmittedScope] = useState<string>();
  const [storedSession, setSession] = useState<ResearchSession>(
    EMPTY_RESEARCH_SESSION,
  );
  const [isBusy, setIsBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string>();
  const {
    modelOptions,
    generationModel,
    setGenerationModel,
    supportModel,
    setSupportModel,
    isLoading: isLoadingModelOptions,
    failed: modelOptionsFailed,
    refresh: refreshModelOptions,
    retry: retryModelOptions,
  } = useResearchModelOptions();
  const defaultMode = defaultSearchMode(modelOptions);
  const searchMode = selectedSearchMode ?? defaultMode;

  const input = buildResearchRequestInput(
    {
      question,
      incognito,
      searchMode,
      lexicalStrategy,
      generationModel,
      supportModel,
      filters,
      documentIds,
      focusDocumentIds,
      outputMode,
    },
    modelOptions,
  );
  const intentKey = input && researchScopeKey(input);
  const shownPreview =
    pending &&
    pending.key === intentKey &&
    (incognito
      ? pending.input.incognito && !reset
      : pending.input.conversation?.conversation_id === active.id &&
        pending.input.conversation?.expected_ordinal === active.turns.length &&
        pending.input.conversation?.reset_context === reset) &&
    !isBusy
      ? pending
      : undefined;
  const scope =
    input &&
    researchScopeKey(live ? { ...input, question: live.question } : input);
  const savedSearch = active?.turns.find(
    (turn) =>
      storedSession.researchRequestId &&
      turn.research_request_id === storedSession.researchRequestId,
  )?.search_question;
  const interpretation =
    live?.interpretation ??
    (savedSearch !== live?.question ? savedSearch : undefined);
  const temporary =
    incognito &&
    live &&
    ["COMPLETED", "INSUFFICIENT", "PROMPT_EXPORTED", "SOURCES_LISTED"].includes(
      storedSession.status,
    )
      ? { ...live, session: storedSession }
      : undefined;
  const history =
    temporary && !reset ? incognitoHistory([...temporaryTurns, temporary]) : [];
  const hasPrevious = !!previous || !!temporary;
  const scopeChanged = submittedScope !== undefined && scope !== submittedScope;
  const session = scopeChanged ? EMPTY_RESEARCH_SESSION : storedSession;
  const totalUsage = chatUsage(active.turns, temporaryTurns, storedSession);
  const finalHits =
    session.sourceHits?.sources ??
    session.promptExport?.context.sources ??
    session.retrievalContext;
  const missingFocus =
    finalHits &&
    ["COMPLETED", "INSUFFICIENT", "PROMPT_EXPORTED", "SOURCES_LISTED"].includes(
      session.status,
    )
      ? documents.filter(
          (doc) =>
            focusDocumentIds.includes(doc.document_id) &&
            !finalHits.some((hit) => hit.document_id === doc.document_id),
        )
      : [];
  const spellingPreview =
    spellingEdits && spellingSegments(question, spellingEdits);

  useEffect(() => {
    if (!incognito) return;
    // Do not restore a temporary transcript from the browser back/forward cache.
    function discard(event: PageTransitionEvent) {
      if (event.persisted) chat.create();
    }
    window.addEventListener("pagehide", discard);
    return () => window.removeEventListener("pagehide", discard);
  }, [incognito, chat]);

  useEffect(() => {
    if (spellingEdits) {
      acceptSpellingButton.current?.focus();
    }
  }, [spellingEdits]);

  useEffect(() => {
    if (previewSource !== undefined) {
      previewHeading.current?.focus();
    }
  }, [previewSource]);

  function openCitation(
    event: MouseEvent<HTMLAnchorElement>,
    source: EvidenceSpanResult,
  ) {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      !window.matchMedia("(min-width: 80rem)").matches
    ) {
      return;
    }
    event.preventDefault();
    previewTrigger.current = event.currentTarget;
    setPreviewSource(source);
    if (previewSource === source) {
      previewHeading.current?.focus();
    }
  }

  function closeCitation() {
    setPreviewSource(undefined);
    previewTrigger.current?.focus();
  }

  useEffect(() => {
    return () => {
      const controller = requestController.current;
      requestController.current = null;
      controller?.abort();
    };
  }, []);

  function startRequest() {
    onAdmission(false);
    requestController.current?.abort();
    const controller = new AbortController();
    requestController.current = controller;
    setIsBusy(true);
    onBusyChange(true);
    return controller;
  }

  function finishRequest(controller: AbortController) {
    if (requestController.current !== controller) return;
    requestController.current = null;
    setIsBusy(false);
    onBusyChange(false);
    onAdmission(false);
  }

  async function loadSources(completed: ResearchSession, signal: AbortSignal) {
    await resolveMissingCitations(
      completed,
      async (id, requestSignal) => {
        const source = await apiClient.resolveEvidenceSpan(
          id,
          AbortSignal.any([requestSignal, AbortSignal.timeout(15_000)]),
        );
        return {
          ...source,
          viewer_url: requireLocalSourcePath(source.viewer_url),
        };
      },
      signal,
      setSession,
    );
  }

  async function retryMissingSources() {
    if (requestController.current || session.status !== "COMPLETED") return;
    const controller = startRequest();
    try {
      await loadSources(session, controller.signal);
    } finally {
      finishRequest(controller);
    }
  }

  async function prepare(
    researchInput: ResearchRequestInput,
    controller: AbortController,
  ) {
    setErrorMessage(undefined);
    setPending(undefined);
    if (incognito) {
      if (!temporary || reset) return runResearch(researchInput, controller);
      const key = JSON.stringify([
        temporary.session.researchRequestId,
        followMode,
        researchScopeKey(researchInput),
      ]);
      const submission =
        retry.current?.key === key
          ? retry.current.submission
          : crypto.randomUUID();
      retry.current = { key, submission };
      try {
        const resolution = await apiClient.conversations.resolveIncognito(
          {
            submission_key: submission,
            history,
            previous_search: temporary.interpretation ?? temporary.question,
            question: researchInput.question,
            context: researchInput.context,
            ai_assisted: followMode === "ai",
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (
          resolution.decision === "CLARIFICATION_REQUIRED" ||
          (resolution.decision === "RESOLVED" && followMode === "standard")
        ) {
          setPending({
            key: researchScopeKey(researchInput),
            input: researchInput,
            preview: { resolution },
          });
          finishRequest(controller);
          return;
        }
        return runResearch(
          researchInput,
          controller,
          { resolution },
          resolution.rewrite_usage,
        );
      } catch (error) {
        if (!controller.signal.aborted)
          setErrorMessage(safeErrorMessage(error));
        finishRequest(controller);
        return;
      }
    }
    const raw = researchInput.context!;
    // An empty filter in the UI is an explicit clear, not a request to silently inherit it.
    const context = {
      ...raw,
      focus_document_ids: raw.focus_document_ids ?? [],
      company_id: raw.company_id ?? null,
      source_attribution: raw.source_attribution ?? null,
      source_attribution_kind: raw.source_attribution_kind ?? null,
      published_from: raw.published_from ?? null,
      published_to: raw.published_to ?? null,
    };
    const expected_ordinal = active.turns.length;
    const key = JSON.stringify([
      active.id,
      expected_ordinal,
      reset,
      followMode,
      researchScopeKey(researchInput),
    ]);
    const submission =
      retry.current?.key === key
        ? retry.current.submission
        : crypto.randomUUID();
    const conversation = {
      submission_key: submission,
      ai_assisted: false,
      expected_ordinal,
      conversation_id: active.id,
      reset_context: reset,
    };
    let prepared = {
      ...researchInput,
      question: researchInput.question.trim(),
      context,
      conversation,
    };
    if (active.id) {
      try {
        const preview = await apiClient.conversations.resolve(
          active.id,
          {
            question: prepared.question,
            context,
            expected_ordinal,
            reset_context: reset,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        const checked = {
          ...prepared,
          conversation: {
            ...conversation,
            ai_assisted:
              followMode === "ai" &&
              !reset &&
              expected_ordinal > 0 &&
              preview.rewrite_eligible === true,
            preview_token: preview.preview_token,
          },
        };
        if (
          checked.conversation.ai_assisted ||
          (followMode === "ai" && preview.resolution.decision === "RESOLVED")
        ) {
          retry.current = { key, submission };
          return runResearch(checked, controller, preview);
        }
        if (preview.resolution.decision !== "STANDALONE") {
          setPending({
            key: researchScopeKey(researchInput),
            input: checked,
            preview,
            clarificationMessage:
              followMode === "ai" &&
              !reset &&
              preview.resolution.clarification === "AMBIGUOUS_REFERENCE"
                ? "AI rewriting is unavailable for this follow-up. No AI request was sent. Add more detail or reset the context."
                : undefined,
          });
          retry.current = { key, submission };
          finishRequest(controller);
          return;
        }
        prepared = checked;
      } catch (error) {
        if (!controller.signal.aborted)
          setErrorMessage(safeErrorMessage(error));
        finishRequest(controller);
        return;
      }
    }
    retry.current = { key, submission };
    await runResearch(prepared, controller);
  }

  async function runResearch(
    researchInput: ResearchRequestInput,
    controller: AbortController,
    preview = shownPreview?.preview,
    rewriteUsage?: ResearchSession["providerUsage"] | null,
  ) {
    let admission: Admission | undefined;
    if (
      researchInput.incognito !== incognito ||
      (incognito && researchInput.conversation)
    ) {
      setErrorMessage("Chat mode changed. Please try again.");
      finishRequest(controller);
      return;
    }
    const resolved =
      preview?.resolution.decision === "RESOLVED"
        ? (preview.resolution.search_question ?? undefined)
        : undefined;
    if (temporary) setTemporaryTurns((old) => [...old, temporary]);
    setLive({
      question: researchInput.question,
      interpretation: resolved,
    });
    setPending(undefined);
    requestAnimationFrame(() => {
      if (thread.current)
        thread.current.scrollTop = thread.current.scrollHeight;
    });

    setSubmittedScope(researchScopeKey(researchInput));
    let currentSession = beginResearchSession(researchInput.mode);
    setSession(currentSession);
    setPreviewSource(undefined);
    setErrorMessage(undefined);

    try {
      for await (const researchEvent of apiClient.streamResearch(
        incognito && resolved
          ? {
              ...researchInput,
              question: resolved,
              ...(history.length && researchInput.mode === "answer"
                ? {
                    incognito_context: {
                      original_question: researchInput.question,
                      history,
                    },
                  }
                : {}),
            }
          : researchInput,
        controller.signal,
        (event) => {
          if (controller.signal.aborted) return;
          admission = event;
          chat.admitted(event);
          retry.current = null;
          onAdmission(true);
          setIndependent(false);
          setSeenReset(resetVersion);
        },
      )) {
        if (controller.signal.aborted) return;
        currentSession = withRewriteUsage(
          applyResearchEvent(currentSession, researchEvent),
          rewriteUsage,
        );
        setSession(currentSession);
      }

      if (admission?.replayed) {
        setLive(undefined);
        setSubmittedScope(undefined);
        setSession(EMPTY_RESEARCH_SESSION);
        return;
      }
      if (currentSession.status === "RUNNING") {
        throw new ResearchSequenceError();
      }

      if (
        incognito &&
        currentSession.status !== "FAILED" &&
        !controller.signal.aborted
      ) {
        setQuestion("");
        setIndependent(false);
        setSeenReset(resetVersion);
        retry.current = null;
      }
      if (currentSession.status === "COMPLETED") {
        await loadSources(currentSession, controller.signal);
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setSession({
          ...EMPTY_RESEARCH_SESSION,
          mode: currentSession.mode,
          researchRequestId: currentSession.researchRequestId,
          retrievalContext: currentSession.retrievalContext,
        });
        if (
          !admission &&
          researchInput.conversation?.ai_assisted &&
          error instanceof ApiRequestError &&
          error.code === "CLARIFICATION_REQUIRED" &&
          preview
        ) {
          setLive(undefined);
          setSubmittedScope(undefined);
          setPending({
            key: researchScopeKey(researchInput),
            input: researchInput,
            preview,
            clarificationMessage: error.message,
          });
        } else {
          setErrorMessage(safeErrorMessage(error));
        }
      }
    } finally {
      if (admission && !controller.signal.aborted)
        await chat.sync(admission, controller.signal);
      finishRequest(controller);
      if (researchInput.rerank_with_luna && !controller.signal.aborted) {
        refreshModelOptions();
      }
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      blocked ||
      !question.trim() ||
      !input ||
      !modelSelectionReady ||
      requestController.current ||
      spellingEdits
    )
      return;
    if (shownPreview) {
      if (shownPreview.preview.resolution.decision === "RESOLVED")
        await runResearch(shownPreview.input, startRequest());
      return;
    }
    const controller = startRequest();
    const suggestion = await apiClient
      .suggestQuestionSpelling(input.question, controller.signal)
      .catch(() => undefined);
    if (controller.signal.aborted) return;
    if (suggestion && suggestion.edits.length > 0) {
      setSpellingEdits(suggestion.edits);
      finishRequest(controller);
      return;
    }
    await prepare(input, controller);
  }

  function chooseSpelling(accept: boolean) {
    if (
      blocked ||
      !question.trim() ||
      !input ||
      !modelSelectionReady ||
      requestController.current ||
      !spellingPreview
    )
      return;
    const chosen = accept ? acceptedSpelling(spellingPreview) : input.question;
    setSpellingEdits(undefined);
    setQuestion(chosen);
    void prepare({ ...input, question: chosen }, startRequest());
  }

  const missingSources =
    !isBusy &&
    session.statements.some((statement) =>
      statement.citations.some((citation) => citation.source === undefined),
    );
  const searchModeAvailable =
    modelOptions?.query_decomposition_enabled ||
    modelOptions?.automatic_query_decomposition_enabled ||
    modelOptions?.luna_reranking_enabled;
  const modelSelectionReady = isModelSelectionReady(
    modelOptions,
    generationModel,
    supportModel,
  );

  return (
    <section
      aria-labelledby="research-heading"
      className="@container relative flex h-full min-h-0 flex-col px-4 pb-4"
    >
      <header className="mx-auto mb-2 flex w-full max-w-[50rem] items-center gap-3 text-xs text-subtle">
        <strong className="min-w-0 flex-1 truncate text-sm text-muted">
          {active.title}
        </strong>
        {active.id && (
          <button
            type="button"
            disabled={isBusy || chat.loading || chat.writing}
            onClick={() => void chat.open(active.id!)}
          >
            Refresh chat
          </button>
        )}
        {incognito && (
          <IncognitoButton
            active
            disabled={isBusy || chat.loading || chat.writing}
            onClick={chat.create}
          />
        )}
      </header>
      {incognito && (
        <p className="mx-auto mb-2 w-full max-w-[50rem] text-xs leading-5 text-muted">
          Questions and answers stay out of chat history and archive storage.
          Switching chats or reloading clears this chat. Usage and source
          metadata remain. External providers may process and retain content.
        </p>
      )}
      <div
        ref={thread}
        data-testid="research-scroll"
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto flex min-h-full max-w-[50rem] flex-col py-6 wrap-anywhere">
          <div
            className={
              !hasPrevious && submittedScope === undefined && !errorMessage
                ? "my-auto text-center"
                : "sr-only"
            }
          >
            <h2
              id="research-heading"
              tabIndex={-1}
              className="text-2xl font-semibold tracking-tight"
            >
              {archiveCopy.research.heading}
            </h2>
            <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-subtle">
              {archiveCopy.research.description}
            </p>

            {!hasPrevious &&
              !question.trim() &&
              submittedScope === undefined &&
              !errorMessage && (
                <div className="mx-auto mt-6 grid max-w-lg gap-2">
                  {archiveCopy.research.starters.map((prompt) => (
                    <button
                      type="button"
                      key={prompt}
                      disabled={isBusy}
                      className="group flex items-center justify-between gap-4 rounded-xl border border-line px-4 py-3 text-left text-sm text-muted transition-colors hover:border-accent-deep hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
                      onClick={() => {
                        setSpellingEdits(undefined);
                        setQuestion(prompt);
                        document.getElementById(questionInputId)?.focus();
                      }}
                    >
                      {prompt}
                      <svg
                        width="16"
                        height="16"
                        viewBox="0 0 16 16"
                        className="shrink-0 text-subtle group-hover:text-accent"
                        aria-hidden="true"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.5"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="M4 12 12 4M4 4h8v8" />
                      </svg>
                    </button>
                  ))}
                </div>
              )}
          </div>
          {incognito ? (
            <IncognitoTurns
              documents={documents}
              turns={temporaryTurns}
              edit={editQuestion}
            />
          ) : (
            <ConversationTurns
              edit={editQuestion}
              turns={active.turns.filter(
                (t) =>
                  !session.researchRequestId ||
                  t.research_request_id !== session.researchRequestId,
              )}
            />
          )}
          {submittedScope !== undefined && !scopeChanged && (
            <p className="mt-6 ml-auto max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-surface-raised px-4 py-3 text-base leading-6 text-ink">
              {live?.question ?? question}
              {live && interpretation && (
                <Interpretation text={interpretation} edit={editQuestion} />
              )}
            </p>
          )}
          <div aria-live="polite" className="mt-7">
            {session.progressStages.includes("LUNA_FALLBACK") ? (
              <p role="status" className="mt-2 text-xs">
                Luna reranking was unavailable. This search used standard
                passage selection.
              </p>
            ) : null}
            {missingFocus.map((item) => (
              <p key={item.document_id} className="mb-2 text-sm text-muted">
                {archiveCopy.focus.missing}: {item.title}
              </p>
            ))}
            {session.status === "RUNNING" ? (
              <ResearchProgress session={session} />
            ) : null}

            {scopeChanged ? (
              <p className="text-sm text-muted">
                {archiveCopy.research.scopeChanged}
              </p>
            ) : null}
            {errorMessage !== undefined ? (
              <p
                className="rounded-2xl border border-danger-line bg-danger-tint px-4 py-3 text-sm text-danger"
                role="alert"
              >
                {errorMessage}
              </p>
            ) : null}

            {session.status === "INSUFFICIENT" ? (
              <article className="rounded-2xl border border-warning-line bg-warning-tint p-5 text-warning">
                {session.providerUsage !== undefined && (
                  <ResearchUsageLine usage={session.providerUsage} />
                )}
                <h3 className="font-semibold">
                  {archiveCopy.research.insufficientLabel}
                </h3>
                <p className="mt-2 text-sm leading-6">{session.message}</p>
              </article>
            ) : null}

            {session.status === "FAILED" &&
            session.rejectionDiagnostic &&
            isSupportWarning(session.rejectionDiagnostic, 0) ? (
              <article>
                <ResearchEvidence
                  session={session}
                  documents={documents}
                  isBusy={isBusy}
                  onOpen={openCitation}
                />
              </article>
            ) : session.status === "FAILED" ? (
              <article className="rounded-2xl border border-danger-line bg-danger-tint p-5 text-danger">
                <h3 className="font-semibold">
                  {archiveCopy.research.failedLabel}
                </h3>
                <p className="mt-2 text-sm leading-6">{session.message}</p>
                {session.rejectionDiagnostic !== undefined ? (
                  <RejectionDiagnostic
                    key={session.researchRequestId}
                    diagnostic={session.rejectionDiagnostic}
                    sources={session.retrievalContext ?? []}
                    documents={documents}
                  />
                ) : null}
              </article>
            ) : null}

            {session.status === "PROMPT_EXPORTED" &&
            session.promptExport !== undefined &&
            session.retrievalUsage !== undefined ? (
              <PromptExportPanel
                key={session.researchRequestId}
                promptExport={session.promptExport}
                usage={session.retrievalUsage}
              />
            ) : null}

            {session.status === "SOURCES_LISTED" &&
            session.sourceHits !== undefined &&
            session.retrievalUsage !== undefined ? (
              <SourcesOnlyPanel
                context={session.sourceHits}
                documents={documents}
                usage={session.retrievalUsage}
              />
            ) : null}

            {session.status === "COMPLETED" ? (
              <div
                className={
                  previewSource
                    ? "grid items-start gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]"
                    : undefined
                }
              >
                <article className="min-w-0">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums text-subtle">
                    <h3 className="inline-flex items-center gap-1 font-medium text-accent">
                      {session.rejectionDiagnostic ? (
                        "Partially verified answer"
                      ) : (
                        <>
                          <svg
                            aria-hidden="true"
                            width="14"
                            height="14"
                            viewBox="0 0 16 16"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.5"
                          >
                            <circle cx="8" cy="8" r="6.5" />
                            <path d="m5 8 2 2 4-4" />
                          </svg>
                          {archiveCopy.research.resultLabel}
                        </>
                      )}
                    </h3>
                    <span
                      className={
                        session.coverage === "PARTIAL"
                          ? "font-semibold text-warning"
                          : "text-muted"
                      }
                    >
                      {archiveCopy.research.coverageLabel}: {session.coverage}
                    </span>
                    {session.providerUsage !== undefined && (
                      <span>
                        <UsageDetails usage={session.providerUsage} />
                      </span>
                    )}
                  </div>
                  {missingSources && (
                    <button
                      type="button"
                      className="mt-3 text-sm font-semibold text-accent underline"
                      onClick={() => void retryMissingSources()}
                    >
                      {archiveCopy.citation.retryMissing}
                    </button>
                  )}
                  {session.coverage === "PARTIAL" &&
                  !session.rejectionDiagnostic ? (
                    <p className="mt-4 rounded-2xl border border-warning-line bg-warning-tint px-4 py-3 text-sm text-warning">
                      {archiveCopy.research.partialCoverageNote}
                    </p>
                  ) : null}
                  <ResearchEvidence
                    documents={documents}
                    key={session.researchRequestId}
                    session={session}
                    isBusy={isBusy}
                    onOpen={openCitation}
                  />
                </article>
                {previewSource && (
                  <CitationPreview
                    headingRef={previewHeading}
                    onClose={closeCitation}
                    source={previewSource}
                  />
                )}
              </div>
            ) : null}
          </div>
          {session.retrievalContext !== undefined ? (
            <details
              key={session.researchRequestId}
              className="mt-6 border-t border-line pt-4"
              data-testid="research-details"
            >
              <summary className="cursor-pointer text-sm font-semibold text-muted focus-visible:outline-2 focus-visible:outline-accent">
                {archiveCopy.research.detailsLabel}
              </summary>
              <RetrievalContext
                sources={session.retrievalContext}
                documents={documents}
              />
            </details>
          ) : null}
        </div>
      </div>{" "}
      <div
        className={`mx-auto max-h-[55dvh] w-full max-w-[50rem] shrink-0 overflow-y-auto overscroll-contain ${totalUsage ? "@min-[44rem]:mr-[max(8rem,calc(50%_-_25rem))] @min-[44rem]:w-[calc(100%_-_8rem)]" : ""}`}
      >
        {hasPrevious && (
          <div className="mb-2 flex items-center gap-3 text-xs text-muted">
            {scopeWarning
              ? "Saved filters cannot be restored. Reset context before sending."
              : active.waiting && !isBusy
                ? "Refresh this chat to check the last request."
                : reset
                  ? "Independent question"
                  : "Using previous turn"}
            {!isBusy && (scopeWarning || !reset) && (
              <button
                type="button"
                className="text-accent"
                onClick={clearContext}
              >
                Start fresh
              </button>
            )}
          </div>
        )}
        {chat.error && (
          <p role="alert" className="mb-2 text-sm text-warning">
            {chat.error}
          </p>
        )}
        {shownPreview && (
          <FollowUpPreview
            resolution={shownPreview.preview.resolution}
            clarificationMessage={shownPreview.clarificationMessage}
            reset={clearContext}
            edit={() =>
              editQuestion(
                shownPreview.preview.resolution.search_question ?? question,
              )
            }
            confirm={() => {
              if (!blocked && !requestController.current)
                void runResearch(shownPreview.input, startRequest());
            }}
          />
        )}
        {contextChips}
        {spellingPreview && (
          <aside
            aria-labelledby={spellingHeadingId}
            className="mb-2 rounded-xl border border-line bg-surface px-4 py-3 text-sm text-ink"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 id={spellingHeadingId} className="font-semibold">
                {archiveCopy.research.spellingHeading}
              </h3>
              <button
                aria-label={archiveCopy.research.dismissSpelling}
                className="grid size-7 place-items-center rounded-lg text-lg text-muted hover:bg-surface-raised hover:text-ink"
                onClick={() => editQuestion(question)}
                type="button"
              >
                ×
              </button>
            </div>
            <p className="mt-1 max-h-[16dvh] overflow-y-auto overscroll-contain wrap-anywhere whitespace-pre-wrap text-muted">
              {spellingPreview.map(({ start, text, changed }) =>
                changed ? (
                  <mark
                    key={start}
                    className="rounded bg-accent-tint px-0.5 text-ink"
                  >
                    {text}
                  </mark>
                ) : (
                  <span key={start}>{text}</span>
                ),
              )}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                className="rounded-lg bg-accent-solid px-3 py-1.5 font-semibold text-on-accent"
                onClick={() => chooseSpelling(true)}
                ref={acceptSpellingButton}
                type="button"
              >
                {archiveCopy.research.acceptSpelling}
              </button>
              <button
                className="rounded-lg border border-line-strong px-3 py-1.5 font-semibold text-muted"
                onClick={() => chooseSpelling(false)}
                type="button"
              >
                {archiveCopy.research.rejectSpelling}
              </button>
            </div>
          </aside>
        )}
        <form
          className="rounded-2xl border border-line-strong bg-surface px-4 py-3 shadow-lg focus-within:border-accent-deep"
          onSubmit={handleSubmit}
        >
          {isLoadingModelOptions ? (
            <p className="mt-5 text-sm text-muted" role="status">
              {archiveCopy.research.modelOptionsLoading}
            </p>
          ) : null}
          {modelOptionsFailed ? (
            <div className="mt-5 rounded-xl border border-warning-line bg-warning-tint p-4 text-sm text-warning">
              <p role="alert">{archiveCopy.research.modelOptionsUnavailable}</p>
              <button
                className="mt-2 font-semibold underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                onClick={retryModelOptions}
                type="button"
              >
                {archiveCopy.research.retryModelOptions}
              </button>
            </div>
          ) : null}
          {modelOptions?.provider_enabled === false ? (
            <p className="mt-5 text-sm text-muted">
              {archiveCopy.research.deterministicMode}
            </p>
          ) : null}
          <label className="sr-only" htmlFor={questionInputId}>
            {archiveCopy.research.questionLabel}
          </label>
          <textarea
            autoComplete={incognito ? "off" : undefined}
            spellCheck={incognito ? false : undefined}
            rows={1}
            className="block min-h-7 max-h-[18dvh] w-full resize-none bg-transparent text-base leading-6 text-ink outline-none placeholder:text-subtle [field-sizing:content]"
            disabled={isBusy}
            id={questionInputId}
            maxLength={2_000}
            onChange={(event) => {
              setSpellingEdits(undefined);
              setPending(undefined);
              setQuestion(event.target.value);
            }}
            placeholder={archiveCopy.research.questionPlaceholder}
            required
            value={question}
          />
          <div className="@container mt-2 flex flex-wrap items-end gap-2 border-t border-line pt-2">
            {modelOptions?.provider_enabled && outputMode !== "sources_only" ? (
              <ResearchModelSettings
                showSupport={outputMode === "answer"}
                disabled={isBusy}
                generationModel={generationModel}
                generationModels={modelOptions.generation_models}
                onGenerationModelChange={setGenerationModel}
                onSupportModelChange={setSupportModel}
                supportModel={supportModel}
                supportModels={modelOptions.support_models}
              />
            ) : null}
            <div className="min-w-0 basis-36">
              <label
                htmlFor={outputModeId}
                className="block text-xs font-semibold text-muted"
              >
                {archiveCopy.researchOutput.modeLegend}
              </label>
              <p className="sr-only" id={outputModeId + "-hint"}>
                {archiveCopy.researchOutput.modeHints[outputMode]}
              </p>
              <select
                id={outputModeId}
                disabled={isBusy}
                value={outputMode}
                aria-describedby={outputModeId + "-hint"}
                title={archiveCopy.researchOutput.modeHints[outputMode]}
                className="mt-1 block w-full rounded-lg border border-line-strong bg-surface px-2 py-2 text-xs focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint"
                onChange={(event) => {
                  const selected = OUTPUT_MODES.find(
                    (mode) => mode === event.target.value,
                  );
                  if (selected) setOutputMode(selected);
                }}
              >
                {OUTPUT_MODES.map((mode) => (
                  <option key={mode} value={mode}>
                    {archiveCopy.researchOutput.modes[mode]}
                  </option>
                ))}
              </select>
            </div>
            <ComposerTools
              mode={followMode}
              onModeChange={
                !isBusy
                  ? (mode) => {
                      setFollowMode(mode);
                      setIndependent(false);
                      setSeenReset(resetVersion);
                      setPending(undefined);
                    }
                  : undefined
              }
              custom={
                searchMode !== defaultMode ||
                lexicalStrategy !== DEFAULT_KEYWORD_STRATEGY
              }
            >
              {searchModeAvailable || modelOptions?.provider_enabled ? (
                <div className="text-xs text-muted">
                  <div className="grid gap-3 [&>div]:grid [&>div]:gap-1.5 [&_select]:w-full [&_select]:min-w-0 [&_label]:text-xs">
                    {modelOptions && searchModeAvailable ? (
                      <div className="flex max-w-full items-center gap-2">
                        <label
                          className="shrink-0 text-sm font-semibold text-muted"
                          htmlFor={searchModeId}
                        >
                          {archiveCopy.research.searchModeLabel}
                        </label>
                        <select
                          aria-describedby={
                            searchMode !== "standard"
                              ? `${searchModeId}-hint`
                              : undefined
                          }
                          className="min-w-0 rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint"
                          disabled={isBusy}
                          id={searchModeId}
                          onChange={(event) => {
                            const mode = event.target.value;
                            if (isSearchMode(mode)) {
                              setSearchMode(mode);
                            }
                          }}
                          value={searchMode}
                        >
                          <option value="standard">
                            {archiveCopy.research.standardSearch}
                          </option>
                          {modelOptions.automatic_query_decomposition_enabled ? (
                            <option value="automatic">
                              {archiveCopy.research.automaticSearch}
                            </option>
                          ) : null}
                          {modelOptions.query_decomposition_enabled ? (
                            <option value="decomposition">
                              {archiveCopy.research.decomposedSearch}
                            </option>
                          ) : null}
                          {modelOptions.luna_reranking_enabled ? (
                            <>
                              <option value="luna">
                                {archiveCopy.research.lunaRerankedSearch}
                              </option>
                              <option value="pointwise">
                                {archiveCopy.research.pointwiseSearch}
                              </option>
                            </>
                          ) : null}
                        </select>
                      </div>
                    ) : null}
                    {modelOptions?.provider_enabled ? (
                      <KeywordStrategySelect
                        value={lexicalStrategy}
                        onChange={setLexicalStrategy}
                        disabled={isBusy}
                      />
                    ) : null}
                  </div>
                  {isLunaSearchMode(searchMode) &&
                  modelOptions?.luna_monthly_used != null &&
                  modelOptions.luna_monthly_limit != null ? (
                    <p className="mt-2 text-xs text-muted">
                      Luna calls this month (UTC) ·{" "}
                      {modelOptions.luna_monthly_used} of{" "}
                      {modelOptions.luna_monthly_limit} used ·{" "}
                      {Math.max(
                        0,
                        modelOptions.luna_monthly_limit -
                          modelOptions.luna_monthly_used,
                      )}{" "}
                      remaining
                      {modelOptions.luna_monthly_used >=
                      modelOptions.luna_monthly_limit
                        ? " · Monthly limit reached. New searches will use standard selection."
                        : null}
                    </p>
                  ) : null}
                  {searchModeAvailable && searchMode !== "standard" ? (
                    <p
                      className="mt-2 text-xs text-muted"
                      id={`${searchModeId}-hint`}
                    >
                      {searchMode === "pointwise"
                        ? archiveCopy.research.pointwiseHint
                        : searchMode === "luna"
                          ? archiveCopy.research.lunaRerankedSearchHint
                          : searchMode === "automatic"
                            ? archiveCopy.research.automaticSearchHint
                            : archiveCopy.research.decomposedSearchHint}
                    </p>
                  ) : null}
                </div>
              ) : (
                <p className="text-sm text-muted">
                  {isLoadingModelOptions
                    ? archiveCopy.research.modelOptionsLoading
                    : "No additional search options are available for this configuration."}
                </p>
              )}
            </ComposerTools>
            <button
              className="ml-auto inline-flex size-9 shrink-0 items-center justify-center rounded-xl bg-accent-solid text-xs font-semibold text-on-accent shadow-sm transition hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-wait disabled:bg-disabled"
              disabled={
                isBusy ||
                blocked ||
                !question.trim() ||
                shownPreview?.preview.resolution.decision ===
                  "CLARIFICATION_REQUIRED" ||
                !modelSelectionReady ||
                documentIds === undefined ||
                spellingPreview !== undefined
              }
              type="submit"
            >
              <span className="sr-only">
                {isBusy
                  ? archiveCopy.research.submitBusy
                  : outputMode === "answer"
                    ? archiveCopy.research.submitIdle
                    : archiveCopy.researchOutput.submit[outputMode]}
              </span>
              <svg
                aria-hidden="true"
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M12 20V4m-7 7 7-7 7 7" />
              </svg>
            </button>
          </div>
        </form>
      </div>
      <ChatCost usage={totalUsage} />
    </section>
  );
}
