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
  type ResearchModel,
  type DocumentCatalogEntry,
  type EvidenceSpanResult,
  type QuestionSpellingEdit,
  type ResearchModelOptions,
  type ResearchRequestInput,
  type LexicalSearchStrategy,
} from "@/lib/api/client";

import { formatSourceAttribution } from "./source-attribution";

import { groupAdjacentCitations } from "./citation-groups";
import { archiveCopy } from "./copy";
import {
  DEFAULT_KEYWORD_STRATEGY,
  KeywordStrategySelect,
} from "./keyword-strategy-select";
import { formatPublicationDate } from "./publication-date";
import { RetrievalContext } from "./retrieval-context";
import { RejectionDiagnostic } from "./rejection-diagnostic";
import {
  applyResearchEvent,
  researchScopeKey,
  resolveMissingCitations,
  beginResearchSession,
  EMPTY_RESEARCH_SESSION,
  getResearchDisplaySteps,
  ResearchSequenceError,
  type ResearchSession,
} from "./research-session";
import { SourceViewer } from "./source-viewer";

interface ResearchWorkflowProps {
  readonly documents?: readonly DocumentCatalogEntry[];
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

const DEFAULT_RESEARCH_MODEL: ResearchModel = "gpt-6.2-sol";
const MODEL_LABELS: Record<ResearchModel, string> = {
  "gpt-5.6-terra": archiveCopy.research.legacyTerraModel,
  "gpt-5.6-luna": archiveCopy.research.legacyLunaModel,
  "gpt-6-luna": archiveCopy.research.lunaModel,
  "gpt-6.1-terra": archiveCopy.research.terraModel,
  "gpt-6.2-sol": archiveCopy.research.solModel,
};

function modelLabel(model: string): string {
  return (
    Object.entries(MODEL_LABELS).find(([id]) => id === model)?.[1] ?? model
  );
}

const tokenFormat = new Intl.NumberFormat("en-US");
const costFormat = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 4,
  maximumFractionDigits: 6,
});

function ResearchUsageLine({
  usage,
}: {
  usage: NonNullable<ResearchSession["providerUsage"]>;
}) {
  const details: string[] = [];
  if (usage.generation_model !== null) {
    details.push(modelLabel(usage.generation_model));
  }
  if (usage.input_tokens !== null && usage.output_tokens !== null) {
    details.push(`${tokenFormat.format(usage.input_tokens)} input tokens`);
    details.push(`${tokenFormat.format(usage.output_tokens)} output tokens`);
  }
  if (usage.estimated_cost_micro_usd !== null) {
    details.push(
      `Est. ${costFormat.format(usage.estimated_cost_micro_usd / 1_000_000)}`,
    );
  }
  if (usage.conservative_cost_micro_usd > 0) {
    details.push(
      `${costFormat.format(usage.conservative_cost_micro_usd / 1_000_000)} counted conservatively`,
    );
  }
  if (usage.unknown_usage_attempts > 0) {
    details.push("Some usage unavailable");
  }
  details.push("Vector database query charges excluded");

  return <p className="mb-2 text-xs text-muted">{details.join(" · ")}</p>;
}

function spellingSegments(
  question: string,
  edits: readonly QuestionSpellingEdit[],
) {
  const characters = Array.from(question);
  const segments: { start: number; text: string; changed: boolean }[] = [];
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

export function ResearchWorkflow({
  documents = [],
  documentIds,
  filters,
  onBusyChange,
}: ResearchWorkflowProps) {
  const questionInputId = useId();
  const spellingHeadingId = useId();
  const searchModeId = useId();
  const generationModelId = useId();
  const supportModelId = useId();
  const previewId = useId();
  const requestController = useRef<AbortController | null>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const previewTrigger = useRef<HTMLAnchorElement>(null);
  const acceptSpellingButton = useRef<HTMLButtonElement>(null);
  const [previewSource, setPreviewSource] = useState<EvidenceSpanResult>();
  const [question, setQuestion] = useState<string>("");
  const [spellingEdits, setSpellingEdits] =
    useState<readonly QuestionSpellingEdit[]>();
  const [searchMode, setSearchMode] = useState<
    "standard" | "automatic" | "decomposition" | "luna" | "pointwise"
  >("standard");
  const [lexicalStrategy, setLexicalStrategy] = useState<LexicalSearchStrategy>(
    DEFAULT_KEYWORD_STRATEGY,
  );
  const [submittedScope, setSubmittedScope] = useState<string>();
  const [storedSession, setSession] = useState<ResearchSession>(
    EMPTY_RESEARCH_SESSION,
  );
  const [isBusy, setIsBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string>();
  const [modelOptions, setModelOptions] = useState<ResearchModelOptions>();
  const [generationModel, setGenerationModel] = useState<ResearchModel>(
    DEFAULT_RESEARCH_MODEL,
  );
  const [supportModel, setSupportModel] = useState<ResearchModel>(
    DEFAULT_RESEARCH_MODEL,
  );
  const [isLoadingModelOptions, setIsLoadingModelOptions] = useState(true);
  const [modelOptionsFailed, setModelOptionsFailed] = useState(false);
  const [modelOptionsRequestId, setModelOptionsRequestId] = useState(0);

  const input: ResearchRequestInput | undefined =
    documentIds === undefined || modelOptions === undefined
      ? undefined
      : {
          question,
          lexical_strategy: modelOptions.provider_enabled
            ? lexicalStrategy
            : undefined,
          decompose_query:
            modelOptions.query_decomposition_enabled === true &&
            searchMode === "decomposition",
          query_decomposition_mode:
            modelOptions.automatic_query_decomposition_enabled === true &&
            searchMode === "automatic"
              ? "auto"
              : undefined,
          rerank_with_luna:
            modelOptions.luna_reranking_enabled === true &&
            (searchMode === "luna" || searchMode === "pointwise"),
          luna_strategy:
            modelOptions.luna_reranking_enabled === true &&
            searchMode === "pointwise"
              ? "pointwise"
              : undefined,
          generation_model: modelOptions.provider_enabled
            ? generationModel
            : DEFAULT_RESEARCH_MODEL,
          support_model: modelOptions.provider_enabled
            ? supportModel
            : DEFAULT_RESEARCH_MODEL,
          context: {
            ...filters,
            document_ids: documentIds,
            temporal_mode: "CURRENT",
          },
        };
  const scope = input && researchScopeKey(input);
  const scopeChanged = submittedScope !== undefined && scope !== submittedScope;
  const session = scopeChanged ? EMPTY_RESEARCH_SESSION : storedSession;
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
    const controller = new AbortController();
    void apiClient
      .getResearchModelOptions(controller.signal)
      .then((options) => {
        if (controller.signal.aborted) {
          return;
        }
        setModelOptions(options);
        setGenerationModel((current) =>
          options.generation_models.includes(current)
            ? current
            : (options.generation_models[0] ?? DEFAULT_RESEARCH_MODEL),
        );
        setSupportModel((current) =>
          options.support_models.includes(current)
            ? current
            : (options.support_models[0] ?? DEFAULT_RESEARCH_MODEL),
        );
        setIsLoadingModelOptions(false);
      })
      .catch(() => {
        if (controller.signal.aborted) {
          return;
        }
        setModelOptionsFailed(true);
        setIsLoadingModelOptions(false);
      });
    return () => controller.abort();
  }, [modelOptionsRequestId]);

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
    setSubmittedScope(researchScopeKey(researchInput));
    let currentSession = beginResearchSession();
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
          researchRequestId: currentSession.researchRequestId,
          retrievalContext: currentSession.retrievalContext,
        });
        setErrorMessage(safeErrorMessage(error));
      }
    } finally {
      finishRequest(controller);
      if (researchInput.rerank_with_luna && !controller.signal.aborted) {
        setModelOptionsRequestId((value) => value + 1);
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
    const chosen = accept
      ? spellingPreview.map((part) => part.text).join("")
      : input.question;
    setSpellingEdits(undefined);
    setQuestion(chosen);
    void runResearch({ ...input, question: chosen }, startRequest());
  }

  const missingSources =
    !isBusy &&
    session.statements.some((statement) =>
      statement.citations.some((citation) => citation.source === undefined),
    );
  const visibleProgressSteps = getResearchDisplaySteps(session);
  const searchModeAvailable =
    modelOptions?.query_decomposition_enabled ||
    modelOptions?.automatic_query_decomposition_enabled ||
    modelOptions?.luna_reranking_enabled;
  const modelSelectionReady =
    modelOptions !== undefined &&
    (!modelOptions.provider_enabled ||
      (modelOptions.generation_models.includes(generationModel) &&
        modelOptions.support_models.includes(supportModel)));

  function retryModelOptions() {
    setModelOptions(undefined);
    setModelOptionsFailed(false);
    setIsLoadingModelOptions(true);
    setModelOptionsRequestId((current) => current + 1);
  }

  return (
    <section aria-labelledby="research-heading" className="pt-6">
      <h2
        className="text-3xl font-semibold tracking-tight text-ink"
        id="research-heading"
        tabIndex={-1}
      >
        {archiveCopy.research.heading}
      </h2>
      <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">
        {archiveCopy.research.description}
      </p>

      <form className="mt-5" onSubmit={handleSubmit}>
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
                  searchMode !== "standard" ? `${searchModeId}-hint` : undefined
                }
                className="min-w-0 rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint"
                disabled={isBusy}
                id={searchModeId}
                onChange={(event) => {
                  const mode = event.target.value;
                  if (
                    mode === "standard" ||
                    mode === "automatic" ||
                    mode === "decomposition" ||
                    mode === "luna" ||
                    mode === "pointwise"
                  ) {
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
        {(searchMode === "luna" || searchMode === "pointwise") &&
        modelOptions?.luna_monthly_used != null &&
        modelOptions.luna_monthly_limit != null ? (
          <p className="mt-2 text-xs text-muted">
            Luna calls this month (UTC) · {modelOptions.luna_monthly_used} of{" "}
            {modelOptions.luna_monthly_limit} used ·{" "}
            {Math.max(
              0,
              modelOptions.luna_monthly_limit - modelOptions.luna_monthly_used,
            )}{" "}
            remaining
            {modelOptions.luna_monthly_used >= modelOptions.luna_monthly_limit
              ? " · Monthly limit reached. New searches will use standard selection."
              : null}
          </p>
        ) : null}
        {session.progressStages.includes("LUNA_FALLBACK") ? (
          <p role="status" className="mt-2 text-xs">
            Luna reranking was unavailable. This search used standard passage
            selection.
          </p>
        ) : null}
        {searchModeAvailable && searchMode !== "standard" ? (
          <p className="mt-2 text-xs text-muted" id={`${searchModeId}-hint`}>
            {searchMode === "pointwise"
              ? archiveCopy.research.pointwiseHint
              : searchMode === "luna"
                ? archiveCopy.research.lunaRerankedSearchHint
                : searchMode === "automatic"
                  ? archiveCopy.research.automaticSearchHint
                  : archiveCopy.research.decomposedSearchHint}
          </p>
        ) : null}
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
        <label
          className="mt-5 block text-sm font-semibold text-ink"
          htmlFor={questionInputId}
        >
          {archiveCopy.research.questionLabel}
        </label>
        <textarea
          className="mt-2 block min-h-28 w-full resize-y rounded-xl border border-line-strong bg-canvas px-4 py-3 text-base leading-7 text-ink outline-none placeholder:text-subtle focus:border-accent focus:ring-3 focus:ring-accent-tint"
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
        <div className="mt-5 flex flex-wrap items-end justify-between gap-4">
          <button
            className="inline-flex items-center justify-center rounded-xl bg-accent-solid px-5 py-3 text-sm font-semibold text-on-accent shadow-sm transition hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-wait disabled:bg-disabled"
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
              : archiveCopy.research.submitIdle}
          </button>
          {modelOptions?.provider_enabled ? (
            <fieldset
              className="ml-auto grid w-full min-w-0 max-w-sm grid-cols-2 gap-3"
              disabled={isBusy}
            >
              <legend className="sr-only">
                {archiveCopy.research.modelSettingsLabel}
              </legend>
              <div className="min-w-0">
                <label
                  className="block text-xs font-semibold text-muted"
                  htmlFor={generationModelId}
                >
                  {archiveCopy.research.generationModelLabel}
                </label>
                <p className="sr-only" id={`${generationModelId}-hint`}>
                  {archiveCopy.research.generationModelHint}
                </p>
                <select
                  aria-describedby={`${generationModelId}-hint`}
                  className="mt-1 block w-full rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint disabled:opacity-50"
                  id={generationModelId}
                  onChange={(event) => {
                    const selected = modelOptions.generation_models.find(
                      (model) => model === event.target.value,
                    );
                    if (selected !== undefined) {
                      setGenerationModel(selected);
                    }
                  }}
                  value={generationModel}
                >
                  {modelOptions.generation_models.map((model) => (
                    <option key={model} value={model}>
                      {modelLabel(model)}
                    </option>
                  ))}
                </select>
              </div>
              <div className="min-w-0">
                <label
                  className="block text-xs font-semibold text-muted"
                  htmlFor={supportModelId}
                >
                  {archiveCopy.research.supportModelLabel}
                </label>
                <p className="sr-only" id={`${supportModelId}-hint`}>
                  {archiveCopy.research.supportModelHint}
                </p>
                <select
                  aria-describedby={`${supportModelId}-hint`}
                  className="mt-1 block w-full rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint disabled:opacity-50"
                  id={supportModelId}
                  onChange={(event) => {
                    const selected = modelOptions.support_models.find(
                      (model) => model === event.target.value,
                    );
                    if (selected !== undefined) {
                      setSupportModel(selected);
                    }
                  }}
                  value={supportModel}
                >
                  {modelOptions.support_models.map((model) => (
                    <option key={model} value={model}>
                      {modelLabel(model)}
                    </option>
                  ))}
                </select>
              </div>
            </fieldset>
          ) : null}
        </div>
      </form>

      <div aria-live="polite" className="mt-7">
        {session.status === "RUNNING" ? (
          <div className="rounded-2xl bg-info-tint px-4 py-4 text-sm text-info">
            <h3 className="font-semibold">
              {archiveCopy.research.progressHeading}
            </h3>
            {session.stage === undefined ? (
              <p className="mt-2" role="status">
                {archiveCopy.research.starting}
              </p>
            ) : (
              <ol className="mt-3 space-y-2" role="list">
                {visibleProgressSteps.map((step, index) => {
                  const completed = step.status === "COMPLETED";
                  const active = step.status === "ACTIVE";
                  return (
                    <li
                      aria-current={active ? "step" : undefined}
                      className={`flex items-start gap-3 ${active ? "font-semibold" : completed ? "text-info" : "text-subtle"}`}
                      key={step.stage}
                    >
                      <span
                        aria-hidden="true"
                        className={`flex size-6 shrink-0 items-center justify-center rounded-full text-xs ${active ? "bg-sky-800 text-white" : completed ? "bg-info-tint text-info" : "bg-surface text-subtle"}`}
                      >
                        {completed ? "✓" : index + 1}
                      </span>
                      <span>{archiveCopy.research.progress[step.stage]}</span>
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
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
                        ({ first: citation, following, text }) => {
                          const source = citation.source;
                          const locator = source?.locator;
                          const lastLocator = following.at(-1)?.source?.locator;
                          const location =
                            locator?.kind === "PDF_PAGE"
                              ? `${archiveCopy.citation.pageLabel} ${locator.page}`
                              : locator?.kind === "TEXT_PASSAGE"
                                ? `${archiveCopy.citation.textRangeLabel} ${locator.start_character + 1}–${lastLocator?.kind === "TEXT_PASSAGE" ? lastLocator.end_character : locator.end_character}`
                                : undefined;
                          const isSupporting =
                            citation.relationship === "SUPPORTS";
                          const ranks = Array.from(
                            new Set(
                              [citation, ...following].flatMap(
                                ({ retrievalRank }) =>
                                  retrievalRank === undefined
                                    ? []
                                    : [retrievalRank],
                              ),
                            ),
                          ).sort((left, right) => left - right);
                          const rankLabel =
                            ranks.length === 0
                              ? undefined
                              : `${ranks.length === 1 ? archiveCopy.citation.retrievalRank : archiveCopy.citation.retrievalRanks} #${ranks.join(", #")}`;
                          const rankId = rankLabel
                            ? `citation-rank-${statement.statementId}-${citation.evidenceSpanId}`
                            : undefined;
                          return (
                            <li
                              className="rounded-xl border border-line bg-canvas px-3 py-2.5"
                              key={citation.evidenceSpanId}
                            >
                              {source === undefined ? (
                                <p className="text-sm text-muted">
                                  {isBusy
                                    ? archiveCopy.citation.resolving
                                    : archiveCopy.citation.resolutionFailed}
                                </p>
                              ) : (
                                <>
                                  <a
                                    aria-describedby={rankId}
                                    aria-label={`${archiveCopy.citation.openOriginal}: ${source.document_title} · ${location}`}
                                    className="flex items-start justify-between gap-2 rounded-sm text-sm font-semibold text-accent hover:text-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                                    href={source.viewer_url}
                                    onClick={(event) =>
                                      openCitation(event, source)
                                    }
                                    rel="noopener noreferrer"
                                    target="_blank"
                                  >
                                    <span className="wrap-anywhere">
                                      {source.document_title}
                                    </span>
                                    <span className="flex max-w-[50%] shrink-0 flex-col items-end gap-1 text-right">
                                      <span className="rounded bg-accent-tint px-2 py-0.5 text-xs">
                                        {location}
                                      </span>
                                      {rankLabel && (
                                        <span
                                          className="text-xs font-medium text-subtle"
                                          id={rankId}
                                        >
                                          {rankLabel}
                                        </span>
                                      )}
                                    </span>
                                  </a>
                                  <details className="mt-2 text-xs text-subtle">
                                    <summary
                                      className={`cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-accent ${isSupporting ? "" : "text-warning"}`}
                                    >
                                      {isSupporting
                                        ? archiveCopy.citation.showCitedText
                                        : archiveCopy.citation.conflicts}
                                    </summary>
                                    <blockquote className="mt-3 border-l-2 border-accent-deep pl-3 text-sm leading-6 wrap-anywhere text-muted">
                                      {text}
                                    </blockquote>
                                    <p className="mt-2 text-xs leading-5 text-subtle">
                                      {[
                                        formatSourceAttribution(source),
                                        source.published_at == null
                                          ? archiveCopy.citation.unknownDate
                                          : `${archiveCopy.citation.publishedLabel} ${formatPublicationDate(source.published_at)}`,
                                      ]
                                        .filter(Boolean)
                                        .join(" · ")}
                                    </p>
                                    {following.length > 0 && (
                                      <details className="mt-2">
                                        <summary className="cursor-pointer">
                                          {
                                            archiveCopy.citation
                                              .individualCitations
                                          }{" "}
                                          ({following.length + 1})
                                        </summary>
                                        <ol className="mt-1 space-y-1">
                                          {[citation, ...following].map(
                                            (excerpt, index) =>
                                              excerpt.source && (
                                                <li
                                                  key={excerpt.evidenceSpanId}
                                                >
                                                  <a
                                                    className="font-semibold text-accent underline"
                                                    href={
                                                      excerpt.source.viewer_url
                                                    }
                                                    rel="noopener noreferrer"
                                                    target="_blank"
                                                  >
                                                    {
                                                      archiveCopy.citation
                                                        .openExcerpt
                                                    }{" "}
                                                    {index + 1}
                                                  </a>
                                                </li>
                                              ),
                                          )}
                                        </ol>
                                      </details>
                                    )}
                                  </details>
                                </>
                              )}
                            </li>
                          );
                        },
                      )}
                    </ol>
                  </li>
                ))}
              </ol>
            </article>
            {previewSource && (
              <aside
                aria-labelledby={previewId}
                className="min-w-0 rounded-xl border border-line bg-surface-raised p-4"
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    closeCitation();
                  }
                }}
              >
                <div className="flex items-start justify-between gap-3">
                  <h3
                    className="text-sm font-semibold text-ink"
                    id={previewId}
                    ref={previewHeading}
                    tabIndex={-1}
                  >
                    {archiveCopy.source.preview}
                  </h3>
                  <button
                    aria-label={archiveCopy.source.closePreview}
                    className="-mt-1 grid size-8 shrink-0 place-items-center rounded-lg border border-line-strong text-lg text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-accent"
                    onClick={closeCitation}
                    type="button"
                  >
                    <span aria-hidden="true">×</span>
                  </button>
                </div>
                <p className="mt-2 text-sm font-medium wrap-anywhere text-ink">
                  {previewSource.document_title}
                </p>
                <a
                  className="mt-2 inline-block text-xs font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
                  href={previewSource.viewer_url}
                  rel="noopener noreferrer"
                  target="_blank"
                >
                  {archiveCopy.source.openFullView}
                </a>
                <SourceViewer
                  evidenceSpanId={previewSource.evidence_span_id}
                  key={previewSource.evidence_span_id}
                  embedded
                />
              </aside>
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
    </section>
  );
}
