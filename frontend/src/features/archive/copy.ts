import type { DocumentCategory } from "@/lib/api/client";

export const archiveCopy = {
  documentCategory: {
    label: "Document category",
    all: "All categories",
    labels: {
      annual_report: "Annual report",
      quarterly_report: "Quarterly report",
      earnings_brief: "Earnings release",
      transcript: "Transcript",
      investor_presentation: "Investor presentation",
      press_release: "Press release",
      regulatory_filing: "Regulatory filing",
      research_report: "Research report",
      news_commentary: "News & commentary",
      other: "Other",
    } satisfies Record<DocumentCategory, string>,
    save: "Save category",
    saved: "Category saved.",
    failed:
      "The document category could not be saved. Try again or refresh the list.",
  },
  workspaceLabel: "Investment Research",
  localOnly: "Local workspace",
  workspace: {
    addSource: "New document",
    closeImport: "Close import",
    skipToResearch: "Skip to workspace",
    viewsLabel: "Archive workspace",
    views: { research: "Research", search: "Search archive" },
  },
  rejectionDiagnostic: {
    heading: "Rejected answer diagnostics",
    warning:
      "These claims failed validation. The selected passages show what the evidence check reviewed.",
    answerModel: "Answer model",
    supportModel: "Evidence-check model",
    supportReason: "Why the evidence-check model rejected it",
    statement: "Rejected statement",
    evidence: "Selected source passage",
    missingEvidence:
      "No matching passage is available in this request's selected context.",
    empty: "No individual statement was identified by the failed rules.",
    rules: "Failed validation checks",
    page: "Page",
  },
  retrievalContext: {
    heading: "Retrieved context",
    description:
      "Selected passages prepared for the answer model, in context order. These are not validated citations or proof that every passage was used. A failed request may stop before the model call.",
    chunks: "chunks",
    documents: "documents",
    characters: "characters",
    chunk: "Chunk",
    document: "Document",
    version: "Version",
    page: "Page",
    textSource: "Text source",
    empty: "No eligible passages were selected for this question.",
    openOriginal: "Open original",
  },
  imageMatches: {
    heading: "Found in image",
    note: "This text was read from images and can be wrong. Check it on the original page. [?] marks a number that could not be confirmed.",
  },
  imageEvidence: {
    label: "Read from image",
    note: "Software read this text from an image on this page, so it can be wrong. Compare it with the page.",
  },
  safetyNote: "Use only public, synthetic, or non-sensitive research.",
  upload: {
    heading: "Add a source",
    description:
      "Choose a source. The archive keeps the original and processes imported documents in the background.",
    modeLegend: "Source type",
    pdfMode: "Upload PDF",
    textMode: "Paste text",
    secMode: "SEC EDGAR",
    fileLabel: "PDF document",
    fileHint:
      "Choose an English PDF that is public, synthetic, or otherwise non-sensitive.",
    selectedFile: "Selected PDF",
    textLabel: "Research text",
    textHint: "Paste up to 100,000 characters of English research text.",
    textPlaceholder: "Paste the source text exactly as it should be preserved…",
    titleLabel: "Document title",
    authorLabel: "Author or organization (optional)",
    usernameLabel: "Username (optional)",
    usernamePlaceholder: "@username",
    titlePlaceholder: "Company and research document title",
    publicationDateLabel: "Publication date",
    submitIdle: "Import document",
    submitBusy: "Importing…",
  },
  sec: {
    heading: "Company filings",
    checking: "Checking SEC EDGAR availability…",
    disabled: "SEC EDGAR is turned off in this workspace.",
    alternative: "You can still upload a PDF or paste text.",
    unavailable: "Couldn’t check SEC EDGAR availability.",
    browseOnly: "This workspace allows browsing only. Imports are turned off.",
    workerUnavailable:
      "SEC imports are temporarily unavailable. Check again in a moment.",
    importInfo: "Import information",
    formats: "Supported formats",
    maxItems: "Documents per import",
    htmlLimit: "HTML size limit",
    htmlImportNotice:
      "Confirming an import may incur indexing costs. Images are omitted from HTML.",
    refresh: "Check again",
    retry: "Try again",
    company: "Company name, ticker or CIK",
    placeholder: "e.g. NVIDIA or NVDA",
    search: "Search companies",
    finding: "Searching companies…",
    choose: "Select a company to see its filings.",
    change: "Change company",
    noCompanies: "No companies found. Try a different name, ticker or CIK.",
    narrow: "Showing the first 20 matches. Refine your search to see others.",
    forms: "Form type",
    allForms: "All forms",
    exhibits: "Exhibits",
    hideImported: "Hide imported documents",
    archived: "Already in archive",
    allImported: "All imported",
    noRemaining: "No unimported documents match in the checked filings.",
    checkedIndexes: "Filing indexes checked",
    noExhibits: "No matching exhibits in the checked filings.",
    unchecked: "Filings without a primary document cannot be checked",
    checkMore: "Check next 25 filings",
    failedIndexes: "Filing indexes unavailable",
    from: "Filed from",
    to: "Filed through",
    apply: "Apply filters",
    invalidDates: "The start date must be on or before the end date.",
    loading: "Loading filings…",
    count: "Filings shown",
    filed: "Filed",
    period: "Report date",
    accession: "Accession number",
    missing: "Primary document unavailable",
    documents: "Documents",
    loadingDocuments: "Loading filing documents…",
    noDocuments: "No primary document or exhibits found.",
    documentError: "Couldn’t load the filing documents.",
    primary: "Primary document",
    exhibit: "Exhibit",
    readOnly: "Browsing only",
    notImportable: "Unavailable for import",
    formatDisabled: "Unsupported format",
    unknownSize: "HTML size unavailable",
    tooLarge: "Exceeds the HTML size limit",
    indexChanged:
      "Filing details conflict. Review the selection and reload the filing.",
    itemLimit: "Document limit reached",
    manifestLimit: "Selection size limit reached",
    selected: "Selected documents",
    selectedCount: "selected",
    review: "Review import",
    editSelection: "Edit selection",
    confirm: "Confirm import",
    submitting: "Confirming import…",
    confirmHint:
      "The selected documents will be added to your archive. Processing continues in the background if you close this panel.",
    retryConfirmation: "Retry confirmation",
    uncertain:
      "The import may already have started. Retry here to check the same request without creating a second import.",
    checkFailed:
      "Couldn’t verify import availability. No new request was sent.",
    capacity:
      "Too many imports are open. Wait for one to finish, then try again.",
    conflict:
      "The company group or import has changed. Check the selection and search again.",
    rejected:
      "The server rejected this selection. Review the documents before trying again.",
    limitsChanged:
      "The current import settings no longer allow this selection.",
    accepted: "Import accepted",
    history: {
      heading: "Recent imports",
      back: "Back to import",
      list: "Back to recent imports",
      loading: "Loading recent imports…",
      refresh: "Refresh list",
      empty: "No recent SEC imports in this workspace.",
      error: "Couldn’t load recent imports. Try again.",
      hint: "Up to 20 imports, with active jobs first.",
      documents: "Documents",
      fallback: "SEC import",
    },
    recovery: {
      select: "Select for retry",
      submit: "Retry selected",
      busy: "Checking and requesting retry…",
      hint: "Each selected document gets one additional import attempt.",
      accepted: "Retry request accepted. Check the updated file status below.",
      checkFailed: "Couldn’t verify retry eligibility. No retry was sent.",
      changed:
        "The selection is no longer eligible. Review the current file status.",
      unavailable:
        "Import delivery is unavailable. Check availability before retrying.",
      capacity:
        "Too many imports are open. Wait for one to finish before retrying.",
      rejected: "The server rejected this retry. Review the selected files.",
      uncertain:
        "The retry may have started. Check the current status before trying again.",
    },
    progress: {
      heading: "Import progress",
      loading: "Checking import status…",
      unavailable: "This import is no longer available.",
      interrupted:
        "Couldn’t read this import’s status. Check again to resume updates.",
      refresh: "Refresh status",
      outcomes: "Import outcomes",
      searchable: "Searchable",
      processingFailed: "Processing failed",
      processingUnknown: "Processing status pending",
      document: "Document",
      sequence: "File",
      attempts: "Attempts",
      retryAt: "Automatic retry scheduled for",
      job: {
        PENDING: "Waiting to start",
        RUNNING: "Importing documents",
        RETRY_WAIT: "Waiting for automatic retry",
        COMPLETED: "Import complete",
        PARTIAL: "Some documents failed to import",
        FAILED: "Import failed",
      },
      counts: {
        pending: "Pending",
        running: "In progress",
        retry_wait: "Waiting to retry",
        captured: "Newly saved",
        already_present: "Already in archive",
        failed: "Import failed",
      },
      processing: {
        CAPTURED: "Queued for processing",
        PARSING: "Extracting text",
        LEXICAL_READY: "Text extracted",
        INDEXING: "Indexing",
        SEARCHABLE: "Searchable",
        FAILED: "Processing failed",
      },
      errors: {
        SELECTION_INVALID: "The selection no longer matches the filing.",
        UNSUPPORTED_FORMAT: "This file format is not supported.",
        INVALID_ORIGINAL: "The original file failed validation.",
        SIZE_LIMIT: "The file exceeds the size limit.",
        IMPORT_BUDGET: "The import reached its download limit.",
        METADATA_BUDGET: "The filing lookup reached its limit.",
        SOURCE_CONFLICT: "This file conflicts with an archived version.",
        SOURCE_BUSY: "Another import is handling this file.",
        SOURCE_UNAVAILABLE: "The source is no longer available.",
        ACCESS_DENIED: "Access to this file was denied.",
        RATE_LIMITED: "SEC request limit reached.",
        DEPENDENCY_UNAVAILABLE: "A required service is unavailable.",
        DOWNLOAD_TIMEOUT: "The download timed out.",
        ATTEMPTS_EXHAUSTED: "Automatic attempts exhausted.",
      },
    },
    importId: "Import ID",
    another: "Choose more documents",
    remove: "Remove",
    clear: "Clear selection",
    noFilings: "No filings match these filters.",
    more: "Load more filings",
    incomplete:
      "Older filings may still be missing. Continue searching the filing history.",
    resume: "Continue search",
    expired:
      "The filing history changed or this search expired. Restart to get current results.",
    restart: "Restart search",
    throttled:
      "SEC EDGAR is receiving too many requests. Wait a moment before trying again.",
    failed: "Couldn’t load SEC results. Please try again.",
    invalid: "Check the company, form types and dates, then try again.",
    pending: "Apply your filters to update the results.",
  },
  processing: {
    heading: "Import status",
    idle: "Import a document to create a processing run.",
    waiting:
      "Processing continues automatically in the background. This status updates while the worker handles the document.",
    refresh: "Check status",
    checking: "Checking…",
    runLabel: "Processing run",
    captured: "Captured and queued for automatic processing.",
    parsing: "The isolated parser is extracting searchable text.",
    lexicalReady:
      "Text extraction is complete. Dense indexing will start next.",
    indexing: "The extracted evidence is being added to the search index.",
    ready: "Searchable evidence is ready.",
    failed: "Processing stopped safely.",
  },
  catalog: {
    heading: "Documents",
    hideUnselected: "Hide unselected",
    noSelection: "No documents selected.",
    otherSources: "Other sources",
    documentActions: "Actions for",
    documentUpdated: "Document updated:",
    metadataDetails: "Document details",
    html: "SEC HTML",
    htmlNotice:
      "The original HTML stays in the archive. Use Search archive to find passages in this filing.",
    htmlChatNotice:
      "This filing can be used in chat. Open a citation to read the source passage.",
    htmlPendingNotice:
      "The original HTML stays in the archive. Once searchable, this filing can be used in chat.",
    htmlSelection:
      "Use Search archive for SEC HTML. Deselect HTML documents to ask a chat question.",
    editSourceAttribution: "Edit source attribution",
    saveSourceAttribution: "Save source attribution",
    savingSourceAttribution: "Saving…",
    sourceAttributionSaved: "Source attribution saved.",
    sourceAttributionStale:
      "This document has changed or is unavailable. Refresh the document list.",
    sourceAttributionFailed:
      "Source attribution could not be saved. Try again.",
    loading: "Loading saved documents…",
    refresh: "Refresh documents",
    resizeDocuments: "Resize document sidebar",
    resizeHint: "Drag to resize. Double-click to reset.",
    hideDocuments: "Hide documents",
    showDocuments: "Show documents",
    clearSelection: "Clear selection",
    deleteSelected: "Delete selected documents permanently",
    retryPage: "Retry loading documents",
    empty: "No documents saved yet. Choose New document to add a source.",
    unavailable:
      "Saved documents could not be loaded. Try refreshing the list.",
    openOriginal: "Open original",
    selectDocument: "Select document",
    selected: "Selected documents",
    selectionRequired:
      "Select one or more searchable documents in Documents, or switch to all documents.",
    selectionReset:
      "The document list was refreshed. Select your documents again before asking a focused question.",
    selectionLimit: "You can select up to 100 documents at a time.",
    unknownDate: "Unknown",
    filedWithSec: "Filed with SEC",
    acceptedBySec: "Accepted by SEC",
    published: "Published",
    captured: "Captured",
    available: "Available",
    notProcessed: "No processing status",
    statuses: {
      CAPTURED: "Queued",
      PARSING: "Parsing",
      LEXICAL_READY: "Text extracted",
      INDEXING: "Indexing",
      SEARCHABLE: "Searchable",
      FAILED: "Processing failed",
    },
    originalEyebrow: "Saved original",
    originalHeading: "Original document",
    originalLoading: "Loading the integrity-checked original…",
    originalNotice:
      "This is the complete saved original, not a validated answer or a highlighted citation.",
    originalUnavailable:
      "This original could not be opened or is no longer available in this workspace.",
    openPdf: "Open PDF in a separate tab",
  },
  deletion: {
    heading: "Permanently delete selected documents?",
    warning:
      "This cannot be undone. All versions, originals, search data, and complete stored answers that used these documents will be removed, including answers that also used other documents.",
    boundary:
      "Usage accounting is retained. Previously downloaded copies, backups, local diagnostic output, and copies already sent to AI providers are not erased by this action.",
    confirm: "Permanently delete",
    cancel: "Cancel",
    checking: "Checking deletion status…",
    automaticallyUpdating:
      "Status updates automatically every five seconds for up to five minutes. You can continue using the archive.",
    automaticUpdatesStopped:
      "Automatic status updates have stopped. The count may be out of date; accepted cleanup continues independently. Check deletion status to refresh the count and resume automatic updates.",
    trackingLifetime:
      "Keep this page open to track or retry this batch. Reloading does not stop accepted deletion, but this page does not rediscover earlier batches.",
    tracking: "Permanent deletion",
    pending:
      "Accepted documents are excluded from the archive and new research. Cleanup is not yet confirmed complete. You can check again or retry the same confirmed deletion.",
    uncertain:
      "Some deletion statuses could not be confirmed. A missing response does not mean nothing was deleted. Check status before retrying; retry uses only the same confirmed document IDs.",
    dispatchPending:
      "Some cleanup jobs could not be queued. Retry the confirmed deletion to send them again.",
    rejected:
      "The server rejected this batch. No deletion was accepted by this request. Processing may still be in progress, or the selection may be out of date. Refresh the list before selecting again.",
    completed:
      "Cleanup completed for all confirmed documents, including affected stored answers and canonical search data.",
    progress: "Confirmed cleanup",
    check: "Check deletion status",
    retry: "Retry confirmed deletion",
    close: "Close deletion status",
    selection: "Documents to delete",
    clearedAnswer:
      "The previous answer view was cleared because deletion can invalidate its sources.",
  },
  research: {
    heading: "Ask the archive",
    description:
      "Ask across your saved sources. Every accepted statement links back to verified evidence.",
    scopeLegend: "Search scope",
    archiveScope: "All saved documents",
    documentScope: "Selected documents",
    scopeHint:
      "Only current, eligible evidence in this workspace is searched. The server checks source eligibility again for every question.",
    questionLabel: "Research question",
    questionPlaceholder: "What would you like to know about your sources?",
    spellingHeading: "Did you mean?",
    dismissSpelling: "Dismiss spelling suggestion",
    acceptSpelling: "Accept correction",
    rejectSpelling: "Use original",
    searchModeLabel: "Search mode",
    standardSearch: "Standard",
    automaticSearch: "Automatic",
    decomposedSearch: "Query decomposition (experimental)",
    pointwiseSearch: "Luna pointwise (experimental)",
    pointwiseHint:
      "Luna scores passages from 0 to 3 in up to four paid calls. Only passages at or above the minimum qualify. If scoring is unavailable, standard search applies without a cutoff.",
    lunaRerankedSearch: "Luna reranking (experimental)",
    lunaRerankedSearchHint:
      "Sends retrieved passages to Luna for selection before answering. Uses the standard selection if reranking is unavailable.",
    decomposedSearchHint:
      "An extra model call can add up to two keyword searches for multi-part questions.",
    automaticSearchHint:
      "Adds targeted searches when the question asks for separate pieces of evidence.",
    modelSettingsLabel: "Model settings",
    detailsLabel: "Research details",
    generationModelLabel: "Answer model",
    generationModelHint: "Drafts the answer from selected source passages.",
    supportModelLabel: "Evidence-check model",
    supportModelHint: "Checks whether each answer statement is supported.",
    terraModel: "GPT-6.1 Terra",
    legacyTerraModel: "GPT-5.6 Terra",
    lunaModel: "GPT-6 Luna",
    legacyLunaModel: "GPT-5.6 Luna",
    solModel: "GPT-6.2 Sol",
    modelOptionsLoading: "Loading available models…",
    modelOptionsUnavailable:
      "Model choices could not be loaded. Research is paused until they are available.",
    retryModelOptions: "Try loading models again",
    deterministicMode:
      "This local runtime uses deterministic research; AI model selection is unavailable.",
    submitIdle: "Ask the archive",
    submitBusy: "Researching…",
    progressHeading: "Research progress",
    progress: {
      PREPARING_QUESTION: "Preparing the question for search…",
      FINDING_PASSAGES: "Finding relevant passages…",
      DRAFTING_ANSWER: "Drafting an answer from the selected passages…",
      CHECKING_EVIDENCE: "Checking the answer and its evidence…",
    },
    resultLabel: "Validated answer",
    scopeChanged:
      "The question, sources, or research settings have changed. Restore the previous inputs to see the last result or submit a new question.",
    coverageLabel: "Evidence coverage",
    partialCoverageNote:
      "The available evidence does not fully answer the question.",
    insufficientLabel: "Insufficient evidence",
    failedLabel: "Research stopped safely",
  },
  focus: {
    focus: "Focus",
    supplementary: "Supplementary",
    conflict:
      "Some focus documents are unavailable or outside your selection. Restore the scope or remove them before searching.",
    missing: "No selected passage from",
  },
  researchOutput: {
    modeLegend: "Result",
    modes: {
      answer: "Validated answer",
      prompt_export: "Export prompt",
      sources_only: "Sources only",
    },
    modeHints: {
      answer:
        "Generates an answer and checks every statement against the original documents.",
      prompt_export:
        "Prepares the same sources as a prompt. No answer is generated and nothing is checked.",
      sources_only:
        "Lists the ranked passages the search selected. No answer is generated and nothing is checked.",
    },
    submit: {
      prompt_export: "Prepare prompt",
      sources_only: "Find sources",
    },
    skippedSteps:
      "Skipped: answer generation and evidence check. No answer-model cost.",
    sourceCount: (count: number) =>
      count === 1 ? "1 source" : `${count} sources`,
    trimmed: (count: number) =>
      count === 1
        ? "1 passage was removed to fit the context budget."
        : `${count} passages were removed to fit the context budget.`,
    fallbacks: {
      LUNA_RERANKING_UNAVAILABLE:
        "Luna reranking was unavailable; standard ranking selected these passages.",
      NO_ELIGIBLE_SOURCES:
        "The archive search found no eligible passages for this question.",
    },
    usage: {
      noneRecorded: "Retrieval: no provider charges recorded",
      unavailable: "Retrieval costs unknown",
      recordedPrefix: "Retrieval",
    },
    sources: {
      heading: "Search hits",
      notice:
        "These are ranked search hits, not confirmed evidence. Nothing here was checked against an answer.",
      empty: "No eligible passages were found for this question.",
      rank: "Rank",
      page: "Page",
      textSource: "Text source",
      published: "Published",
      publishedUnknown: "Publication date unknown",
      origin: "Found by",
      origins: {
        LEXICAL: "keyword search",
        DENSE: "semantic search",
        STRUCTURED: "structured search",
      },
      untitled: "Untitled document",
      openSource: "Open source location",
    },
    export: {
      heading: "Exported prompt",
      unverified:
        "Answers produced from this prompt outside the archive are not verified against the original documents.",
      dataNotice:
        "Copying or downloading sends archive passages outside this application. Use only public, synthetic, or non-sensitive sources.",
      chatHeading: "Chat-ready prompt",
      chatDescription:
        "Paste into a chat assistant. Markdown, numbered sources, citation rules.",
      apiHeading: "Exact API request",
      apiDescription:
        "The request body the answer call would send to the model provider. No credentials or headers.",
      apiUnavailable:
        "No API request is exported: with no eligible sources, the answer path would not call the model.",
      apiNotRenderable:
        "This runtime cannot render the exact API request for the selected model.",
      tokens: (count: number) =>
        `≈ ${new Intl.NumberFormat("en-US").format(count)} tokens (estimate)`,
      copy: "Copy",
      copied: "Copied.",
      copyFailed: "Copying failed. Select the text and copy it manually.",
      downloadMarkdown: "Download Markdown",
      downloadJson: "Download JSON",
    },
  },
  citation: {
    conflicts: "Conflicting evidence",
    resolving: "Resolving exact source…",
    resolutionFailed: "This source could not be loaded.",
    retryMissing: "Retry missing sources",
    publishedLabel: "Published",
    unknownDate: "Publication date unknown",
    pageLabel: "Page",
    textRangeLabel: "Characters",
    retrievalRank: "Retrieval rank",
    retrievalRanks: "Retrieval ranks",
    openOriginal: "Open original source",
    showCitedText: "Show cited text",
    individualCitations: "Individual citations",
    openExcerpt: "Open cited excerpt",
  },
  source: {
    eyebrow: "Verified source",
    heading: "Open the evidence in its immutable original.",
    loading: "Resolving and verifying the cited source…",
    pdfHeading: "Original PDF",
    textHeading: "Original pasted text",
    exactEvidence: "Exact cited evidence",
    pageLabel: "Physical PDF page",
    markedPage: "Marked page",
    markedPageDescription: "with the cited passage marked",
    markedPassage: "Marked passage",
    showMarkedPage: "Show marked page",
    showOriginalPdf: "Show original PDF",
    textRangeLabel: "Canonical character range",
    backToArchive: "Back to research archive",
    preview: "Source preview",
    closePreview: "Close source preview",
    openFullView: "Open full source view",
    unavailable:
      "This source could not be verified or is no longer available in this workspace.",
  },
  errors: {
    missingFile: "Choose a PDF before importing.",
    missingText: "Paste research text before importing.",
    unexpected: "The local application could not complete this request.",
  },
} as const;

export const fixtureDefaults = {
  title: "Northstar Grid Analytics Ltd. - FY2025 Earnings Brief",
  language: "en",
} as const;
