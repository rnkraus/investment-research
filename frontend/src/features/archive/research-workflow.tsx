"use client";

import {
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

import { groupAdjacentCitations } from "./citation-groups";
import { CitationPreview } from "./citation-preview";
import { archiveCopy } from "./copy";
import {
  DEFAULT_KEYWORD_STRATEGY,
  KeywordStrategySelect,
} from "./keyword-strategy-select";
import { RetrievalContext } from "./retrieval-context";
import { RejectionDiagnostic } from "./rejection-diagnostic";
import { ResearchCitationItem } from "./research-citation";
import { ResearchModelSettings } from "./research-model-settings";
import { PromptExportPanel, SourcesOnlyPanel } from "./research-output-panel";
import { ResearchProgress } from "./research-progress";
import {
  acceptedSpelling,
  buildResearchRequestInput,
  formatResearchUsage,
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
  EMPTY_RESEARCH_SESSION,
  ResearchSequenceError,
  type ResearchSession,
} from "./research-session";
import { useResearchModelOptions } from "./use-research-model-options";

interface ResearchWorkflowProps {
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
    <p className="mb-2 text-xs text-muted">{formatResearchUsage(usage)}</p>
  );
}

export function ResearchWorkflow({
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
  const [question, setQuestion] = useState<string>("");
  const [spellingEdits, setSpellingEdits] =
    useState<readonly QuestionSpellingEdit[]>();
  const [searchMode, setSearchMode] = useState<SearchMode>("standard");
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

  const input = buildResearchRequestInput(
    {
      question,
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
  const scope = input && researchScopeKey(input);
  const scopeChanged = submittedScope !== undefined && scope !== submittedScope;
  const session = scopeChanged ? EMPTY_RESEARCH_SESSION : storedSession;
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

  async function runResearch(
    researchInput: ResearchRequestInput,
    controller: AbortController,
  ) {
    if (thread.current) thread.current.scrollTop = 0;
    setSubmittedScope(researchScopeKey(researchInput));
    let currentSession = beginResearchSession(researchInput.mode);
    setSession(currentSession);
    setPreviewSource(undefined);
    setErrorMessage(undefined);

    try {
      for await (const researchEvent of apiClient.streamResearch(
        researchInput,
        controller.signal,
      )) {
        if (controller.signal.aborted) return;
        currentSession = applyResearchEvent(currentSession, researchEvent);
        setSession(currentSession);
      }

      if (currentSession.status === "RUNNING") {
        throw new ResearchSequenceError();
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
        setErrorMessage(safeErrorMessage(error));
      }
    } finally {
      finishRequest(controller);
      if (researchInput.rerank_with_luna && !controller.signal.aborted) {
        refreshModelOptions();
      }
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (
      !input ||
      !modelSelectionReady ||
      requestController.current ||
      spellingEdits
    )
      return;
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
    await runResearch(input, controller);
  }

  function chooseSpelling(accept: boolean) {
    if (
      !input ||
      !modelSelectionReady ||
      requestController.current ||
      !spellingPreview
    )
      return;
    const chosen = accept ? acceptedSpelling(spellingPreview) : input.question;
    setSpellingEdits(undefined);
    setQuestion(chosen);
    void runResearch({ ...input, question: chosen }, startRequest());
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
      className="flex h-full min-h-0 flex-col px-4 pb-4"
    >
      <div
        ref={thread}
        data-testid="research-scroll"
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto flex min-h-full max-w-[50rem] flex-col py-6 wrap-anywhere">
          <div
            className={
              submittedScope === undefined && !errorMessage
                ? "my-auto text-center"
                : "sr-only"
            }
          >
            <svg
              className="mx-auto mb-4 text-accent"
              width="40"
              height="40"
              viewBox="0 0 40 40"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M4 13 20 5l16 8-16 8z" fill="var(--color-accent-tint)" />
              <path d="m4 20 16 8 16-8M4 27l16 8 16-8" />
            </svg>
            <h2
              className="text-2xl font-semibold tracking-tight"
              id="research-heading"
              tabIndex={-1}
            >
              {archiveCopy.research.heading}
            </h2>
            <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-subtle">
              {archiveCopy.research.description}
            </p>
          </div>
          {submittedScope !== undefined && !scopeChanged && (
            <p className="ml-auto max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-surface-raised px-4 py-3 text-sm leading-6">
              {question}
            </p>
          )}
          <div aria-live="polite" className="mt-7">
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
            {!scopeChanged && errorMessage !== undefined ? (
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

            {session.status === "FAILED" ? (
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
                  {session.providerUsage !== undefined && (
                    <ResearchUsageLine usage={session.providerUsage} />
                  )}
                  <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-4">
                    <h3 className="text-lg font-semibold text-ink">
                      {archiveCopy.research.resultLabel}
                    </h3>
                    <span
                      className={`rounded-full px-3 py-1 text-xs font-bold ${session.coverage === "PARTIAL" ? "bg-warning-tint text-warning" : "bg-success-tint text-success"}`}
                    >
                      {archiveCopy.research.coverageLabel}: {session.coverage}
                    </span>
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
                  {session.coverage === "PARTIAL" ? (
                    <p className="mt-4 rounded-2xl border border-warning-line bg-warning-tint px-4 py-3 text-sm text-warning">
                      {archiveCopy.research.partialCoverageNote}
                    </p>
                  ) : null}
                  <ol className="mt-5 space-y-6">
                    {session.statements.map((statement) => (
                      <li key={statement.statementId}>
                        <p className="text-base leading-7 text-ink">
                          {statement.text}
                        </p>
                        <ol className="mt-3 space-y-3">
                          {groupAdjacentCitations(statement.citations).map(
                            (group) => (
                              <ResearchCitationItem
                                group={group}
                                scope={
                                  group.first.retrievalRank
                                    ? session.retrievalContext?.[
                                        group.first.retrievalRank - 1
                                      ]?.scope
                                    : undefined
                                }
                                isBusy={isBusy}
                                key={group.first.evidenceSpanId}
                                onOpen={openCitation}
                                statementId={statement.statementId}
                              />
                            ),
                          )}
                        </ol>
                      </li>
                    ))}
                  </ol>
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
      <form
        className="mx-auto max-h-[55dvh] w-full max-w-[50rem] shrink-0 overflow-y-auto overscroll-contain rounded-2xl border border-line-strong bg-surface px-4 py-3 shadow-lg focus-within:border-accent-deep"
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
        <details className="mb-2 text-xs text-muted">
          <summary className="w-fit cursor-pointer py-1 font-semibold hover:text-accent">
            {archiveCopy.researchOutput.modes[outputMode]} · Search settings
          </summary>
          <div className="py-3">
            {" "}
            <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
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
                Luna calls this month (UTC) · {modelOptions.luna_monthly_used}{" "}
                of {modelOptions.luna_monthly_limit} used ·{" "}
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
            {session.progressStages.includes("LUNA_FALLBACK") ? (
              <p role="status" className="mt-2 text-xs">
                Luna reranking was unavailable. This search used standard
                passage selection.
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
            <fieldset
              className="mt-5"
              aria-describedby={`${outputModeId}-hint`}
            >
              <legend className="text-sm font-semibold text-muted">
                {archiveCopy.researchOutput.modeLegend}
              </legend>
              <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
                {OUTPUT_MODES.map((mode) => (
                  <label
                    className="inline-flex items-center gap-2 text-sm text-ink"
                    key={mode}
                  >
                    <input
                      checked={outputMode === mode}
                      disabled={isBusy}
                      name={outputModeId}
                      onChange={() => setOutputMode(mode)}
                      type="radio"
                      value={mode}
                    />
                    {archiveCopy.researchOutput.modes[mode]}
                  </label>
                ))}
              </div>
              <p
                className="mt-2 text-xs text-muted"
                id={`${outputModeId}-hint`}
              >
                {archiveCopy.researchOutput.modeHints[outputMode]}
              </p>
            </fieldset>
          </div>
        </details>{" "}
        <label className="sr-only" htmlFor={questionInputId}>
          {archiveCopy.research.questionLabel}
        </label>
        <textarea
          rows={1}
          className="block min-h-7 max-h-[18dvh] w-full resize-none bg-transparent text-base leading-6 text-ink outline-none placeholder:text-subtle [field-sizing:content]"
          disabled={isBusy}
          id={questionInputId}
          maxLength={2_000}
          onChange={(event) => {
            setSpellingEdits(undefined);
            setQuestion(event.target.value);
          }}
          placeholder={archiveCopy.research.questionPlaceholder}
          required
          value={question}
        />
        {spellingPreview && (
          <aside
            aria-labelledby={spellingHeadingId}
            className="mt-3 rounded-xl border border-line bg-surface px-4 py-3 text-sm text-ink"
          >
            <h3 id={spellingHeadingId} className="font-semibold">
              {archiveCopy.research.spellingHeading}
            </h3>
            <p className="mt-2 whitespace-pre-wrap">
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
        <div className="mt-2 flex flex-wrap items-end gap-3 border-t border-line pt-2">
          {modelOptions?.provider_enabled ? (
            <ResearchModelSettings
              disabled={isBusy}
              generationModel={generationModel}
              generationModels={modelOptions.generation_models}
              onGenerationModelChange={setGenerationModel}
              onSupportModelChange={setSupportModel}
              supportModel={supportModel}
              supportModels={modelOptions.support_models}
            />
          ) : null}
          <button
            className="ml-auto inline-flex items-center justify-center rounded-xl bg-accent-solid px-4 py-2.5 text-xs font-semibold text-on-accent shadow-sm transition hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-wait disabled:bg-disabled"
            disabled={
              isBusy ||
              !modelSelectionReady ||
              documentIds === undefined ||
              spellingPreview !== undefined
            }
            type="submit"
          >
            {isBusy
              ? archiveCopy.research.submitBusy
              : outputMode === "answer"
                ? archiveCopy.research.submitIdle
                : archiveCopy.researchOutput.submit[outputMode]}
          </button>
        </div>
      </form>
    </section>
  );
}
