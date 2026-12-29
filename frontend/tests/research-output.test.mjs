import assert from "node:assert/strict";
import test from "node:test";

import { ApiProtocolError, createApiClient } from "../src/lib/api/client.ts";
import {
  copyText,
  describeContextGaps,
  exactRequestJson,
  formatRetrievalUsage,
  missingApiRequestReason,
  promptExportFiles,
  publishedLabel,
  sourceLocationHref,
} from "../src/features/archive/research-output.ts";
import {
  ResearchSequenceError,
  applyResearchEvent,
  beginResearchSession,
  getResearchDisplaySteps,
  researchScopeKey,
} from "../src/features/archive/research-session.ts";

const REQUEST_ID = "10000000-0000-4000-8000-000000000001";
const OTHER_REQUEST_ID = "10000000-0000-4000-8000-000000000002";
const DOCUMENT_ID = "10000000-0000-4000-8000-000000000003";
const VERSION_ID = "10000000-0000-4000-8000-000000000004";

function hit(rank = 1, overrides = {}) {
  return {
    rank,
    retrieval_candidate_id: `20000000-0000-4000-8000-${String(rank).padStart(12, "0")}`,
    chunk_id: `30000000-0000-4000-8000-${String(rank).padStart(12, "0")}`,
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    structure_block_id: `40000000-0000-4000-8000-${String(rank).padStart(12, "0")}`,
    source_locator_kind: "PDF_PAGE",
    page_number: 3,
    text: "Synthetic FY2025 revenue was $10.0 million.",
    document_title: "Synthetic annual report",
    published_at: "2026-02-20T12:00:00Z",
    origin: "LEXICAL",
    ...overrides,
  };
}

function summary(overrides = {}) {
  return {
    research_request_id: REQUEST_ID,
    sources: [hit(1), hit(2)],
    trimmed_source_count: 0,
    fallback_reasons: [],
    context_chunk_limit: 8,
    context_character_limit: 24000,
    ...overrides,
  };
}

const USAGE_SUMMARY = {
  generation_model: null,
  input_tokens: 12,
  output_tokens: 0,
  estimated_cost_micro_usd: 3,
  conservative_cost_micro_usd: 0,
  unknown_usage_attempts: 0,
};

function promptExport(overrides = {}) {
  return {
    context: summary(),
    exact_api_request: {
      provider: "openai",
      api: "responses",
      body: { model: "synthetic", input: "x" },
    },
    exact_api_request_estimated_tokens: 12,
    chat_prompt: "# Research question\n\n```text\nRevenue?\n```\n",
    chat_prompt_version: "chat-ready-research-prompt-v1",
    chat_prompt_estimated_tokens: 9,
    ...overrides,
  };
}

function sourcesEvent(overrides = {}) {
  return {
    event: "research.sources",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    context: summary(),
    retrieval_usage: { status: "NONE_RECORDED", summary: null },
    skipped_steps: ["ANSWER_GENERATION", "EVIDENCE_VALIDATION"],
    ...overrides,
  };
}

function exportEvent(overrides = {}) {
  return {
    event: "research.prompt_export",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    export: promptExport(),
    retrieval_usage: { status: "RECORDED", summary: USAGE_SUMMARY },
    skipped_steps: ["ANSWER_GENERATION", "EVIDENCE_VALIDATION"],
    ...overrides,
  };
}

function progress(stage) {
  return {
    event: "research.progress",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    stage,
  };
}

async function decode(event) {
  const client = createApiClient(
    async () =>
      new Response(
        `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
        {
          headers: { "content-type": "text/event-stream" },
        },
      ),
  );
  const events = [];
  for await (const item of client.streamResearch({ question: "Revenue?" })) {
    events.push(item);
  }
  return events;
}

test("valid sources-only and prompt-export events pass the stream guard", async () => {
  assert.deepEqual(await decode(sourcesEvent()), [sourcesEvent()]);
  assert.deepEqual(await decode(exportEvent()), [exportEvent()]);
  const empty = exportEvent({
    export: promptExport({
      context: summary({
        sources: [],
        fallback_reasons: ["NO_ELIGIBLE_SOURCES"],
      }),
      exact_api_request: null,
      exact_api_request_estimated_tokens: null,
    }),
  });
  assert.deepEqual(await decode(empty), [empty]);
});

test("malformed output events fail closed", async () => {
  const malformed = [
    sourcesEvent({ extra: true }),
    sourcesEvent({
      context: summary({ research_request_id: OTHER_REQUEST_ID }),
    }),
    sourcesEvent({ context: summary({ sources: [hit(2), hit(1)] }) }),
    sourcesEvent({
      context: summary({ sources: [hit(1, { origin: "WEB" })] }),
    }),
    sourcesEvent({
      context: summary({ sources: [hit(1, { page_number: null })] }),
    }),
    sourcesEvent({
      context: summary({
        sources: [hit(1, { document_title: "x".repeat(301) })],
      }),
    }),
    sourcesEvent({ context: summary({ fallback_reasons: ["GUESSED"] }) }),
    sourcesEvent({ retrieval_usage: { status: "RECORDED", summary: null } }),
    sourcesEvent({
      retrieval_usage: { status: "UNAVAILABLE", summary: USAGE_SUMMARY },
    }),
    sourcesEvent({ skipped_steps: ["ANSWER_GENERATION"] }),
    exportEvent({
      export: promptExport({ exact_api_request_estimated_tokens: null }),
    }),
    exportEvent({
      export: promptExport({
        exact_api_request: null,
        exact_api_request_estimated_tokens: 4,
      }),
    }),
    exportEvent({
      export: promptExport({
        exact_api_request: {
          provider: "openai",
          api: "responses",
          body: {},
          headers: { authorization: "synthetic" },
        },
      }),
    }),
    exportEvent({ export: promptExport({ chat_prompt: "" }) }),
  ];
  for (const event of malformed) {
    await assert.rejects(decode(event), ApiProtocolError);
  }
});

test("origin and fallback reasons must be strings, never coerced values", async () => {
  const invalid = [["LEXICAL"], { toString: () => "LEXICAL" }, 1, null, true];
  for (const origin of invalid) {
    await assert.rejects(
      decode(
        sourcesEvent({ context: summary({ sources: [hit(1, { origin })] }) }),
      ),
      ApiProtocolError,
    );
  }
  for (const reason of [["NO_ELIGIBLE_SOURCES"], 1, null, {}]) {
    await assert.rejects(
      decode(
        sourcesEvent({ context: summary({ fallback_reasons: [reason] }) }),
      ),
      ApiProtocolError,
    );
  }
  await assert.rejects(
    decode(
      sourcesEvent({
        context: summary({ fallback_reasons: "NO_ELIGIBLE_SOURCES" }),
      }),
    ),
    ApiProtocolError,
  );
});

test("an output session accepts retrieval progress and its own terminal event", () => {
  let session = beginResearchSession("sources_only");
  session = applyResearchEvent(session, progress("SEARCHING_SOURCES"));
  session = applyResearchEvent(session, progress("SELECTING_PASSAGES"));
  session = applyResearchEvent(session, sourcesEvent());
  assert.equal(session.status, "SOURCES_LISTED");
  assert.deepEqual(session.sourceHits, summary());
  assert.equal(session.retrievalUsage.status, "NONE_RECORDED");
  assert.equal(session.statements.length, 0);

  const exported = applyResearchEvent(
    beginResearchSession("prompt_export"),
    exportEvent(),
  );
  assert.equal(exported.status, "PROMPT_EXPORTED");
  assert.deepEqual(exported.promptExport, promptExport());
});

test("an output session rejects answer events, generation stages, and the other mode", () => {
  const statement = {
    event: "answer.statement",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    statement_id: OTHER_REQUEST_ID,
    order: 0,
    text: "An answer.",
  };
  const context = {
    event: "research.context",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    sources: [],
  };
  for (const event of [
    statement,
    context,
    progress("GENERATING_ANSWER"),
    progress("VALIDATING_EVIDENCE"),
    exportEvent(),
  ]) {
    assert.throws(
      () => applyResearchEvent(beginResearchSession("sources_only"), event),
      ResearchSequenceError,
    );
  }
  assert.throws(
    () =>
      applyResearchEvent(beginResearchSession("prompt_export"), sourcesEvent()),
    ResearchSequenceError,
  );
  const done = applyResearchEvent(
    beginResearchSession("sources_only"),
    sourcesEvent(),
  );
  assert.throws(
    () => applyResearchEvent(done, sourcesEvent()),
    ResearchSequenceError,
  );
  assert.throws(
    () =>
      applyResearchEvent(
        applyResearchEvent(
          beginResearchSession("sources_only"),
          progress("SEARCHING_SOURCES"),
        ),
        sourcesEvent({
          research_request_id: OTHER_REQUEST_ID,
          context: summary({ research_request_id: OTHER_REQUEST_ID }),
        }),
      ),
    ResearchSequenceError,
  );
});

test("an output failure ends the session without a rejection diagnostic", () => {
  const failed = applyResearchEvent(beginResearchSession("prompt_export"), {
    event: "research.failed",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    error: {
      code: "CONFLICT",
      message: "Archive sources changed during the request. Retry the request.",
      request_id: null,
    },
    retriable: true,
  });
  assert.equal(failed.status, "FAILED");
  assert.equal(
    failed.message,
    "Archive sources changed during the request. Retry the request.",
  );
});

test("output modes show only the retrieval display steps", () => {
  const session = applyResearchEvent(
    beginResearchSession("prompt_export"),
    progress("EMBEDDING_QUESTION"),
  );
  assert.deepEqual(
    getResearchDisplaySteps(session).map((step) => step.stage),
    ["PREPARING_QUESTION", "FINDING_PASSAGES"],
  );
});

test("the result scope changes with the output mode", () => {
  const input = {
    question: "Revenue?",
    mode: "answer",
    generation_model: "gpt-6.2-sol",
    support_model: "gpt-6.2-sol",
    context: { document_ids: [], temporal_mode: "CURRENT" },
  };
  assert.notEqual(
    researchScopeKey(input),
    researchScopeKey({ ...input, mode: "sources_only" }),
  );
});

test("retrieval costs are labeled and unknown costs are never zero", () => {
  assert.equal(
    formatRetrievalUsage({ status: "UNAVAILABLE", summary: null }),
    "Retrieval costs unknown",
  );
  assert.equal(
    formatRetrievalUsage({ status: "NONE_RECORDED", summary: null }),
    "Retrieval: no provider charges recorded",
  );
  const recorded = formatRetrievalUsage({
    status: "RECORDED",
    summary: { ...USAGE_SUMMARY, unknown_usage_attempts: 1 },
  });
  assert.match(recorded, /^Retrieval · /);
  assert.match(recorded, /Some usage unavailable/);
  assert.doesNotMatch(recorded, /\$0\.0000\b/);
});

test("context gaps are named explicitly", () => {
  assert.deepEqual(
    describeContextGaps(
      summary({
        trimmed_source_count: 2,
        fallback_reasons: [
          "LUNA_RERANKING_UNAVAILABLE",
          "SOURCES_TRIMMED_TO_BUDGET",
        ],
      }),
    ),
    [
      "Luna reranking was unavailable; standard ranking selected these passages.",
      "2 passages were removed to fit the context budget.",
    ],
  );
  assert.deepEqual(describeContextGaps(summary()), []);
});

test("source links open the original at its page and dates stay publication dates", () => {
  assert.equal(
    sourceLocationHref(hit(1)),
    `/documents/${DOCUMENT_ID}/versions/${VERSION_ID}?page=3`,
  );
  assert.equal(
    sourceLocationHref(
      hit(1, { source_locator_kind: "TEXT_PASSAGE", page_number: null }),
    ),
    `/documents/${DOCUMENT_ID}/versions/${VERSION_ID}`,
  );
  assert.equal(
    sourceLocationHref(hit(1, { source_locator_kind: "PDF_IMAGE_REGION" })),
    `/documents/${DOCUMENT_ID}/versions/${VERSION_ID}?page=3`,
  );
  assert.equal(
    sourceLocationHref(
      hit(1, { source_locator_kind: "HTML_BLOCK", page_number: null }),
    ),
    undefined,
  );
  assert.equal(publishedLabel(hit(1)), "Published 2026-02-20");
  assert.equal(
    publishedLabel(hit(1, { published_at: null })),
    "Publication date unknown",
  );
});

test("downloads contain the exact exported text and request under request-only filenames", () => {
  const exported = promptExport();
  const [markdown, json] = promptExportFiles(exported);
  assert.equal(markdown.filename, `research-${REQUEST_ID}-prompt.md`);
  assert.equal(markdown.content, exported.chat_prompt);
  assert.equal(json.filename, `research-${REQUEST_ID}-api-request.json`);
  assert.deepEqual(JSON.parse(json.content), exported.exact_api_request);
  assert.equal(json.content, exactRequestJson(exported));
  assert.equal(missingApiRequestReason(exported), undefined);
});

test("an export without an API request explains why and offers only Markdown", () => {
  const empty = promptExport({
    context: summary({
      sources: [],
      fallback_reasons: ["NO_ELIGIBLE_SOURCES"],
    }),
    exact_api_request: null,
    exact_api_request_estimated_tokens: null,
  });
  assert.equal(promptExportFiles(empty).length, 1);
  assert.match(missingApiRequestReason(empty), /no eligible sources/);
  const unrenderable = promptExport({
    exact_api_request: null,
    exact_api_request_estimated_tokens: null,
  });
  assert.match(missingApiRequestReason(unrenderable), /cannot render/);
});

test("copying reports failure when the clipboard is missing, throws, or rejects", async () => {
  const written = [];
  assert.equal(
    await copyText("prompt", {
      writeText: async (text) => {
        written.push(text);
      },
    }),
    true,
  );
  assert.deepEqual(written, ["prompt"]);
  assert.equal(await copyText("prompt", undefined), false);
  assert.equal(await copyText("prompt", {}), false);
  assert.equal(
    await copyText("prompt", {
      writeText: () => {
        throw new Error("synchronous failure");
      },
    }),
    false,
  );
  assert.equal(
    await copyText("prompt", {
      writeText: () => Promise.reject(new Error("permission denied")),
    }),
    false,
  );
});

test("focus labels are strict and change result identity", async () => {
  const withRole = (scope) =>
    sourcesEvent({ context: summary({ sources: [hit(1, { scope })] }) });
  for (const scope of ["focus", "supplementary"])
    assert.deepEqual(await decode(withRole(scope)), [withRole(scope)]);
  for (const scope of ["unknown", ["focus"], true])
    await assert.rejects(decode(withRole(scope)), ApiProtocolError);
  const key = (ids) =>
    researchScopeKey({
      question: "Revenue?",
      context: { focus_document_ids: ids },
    });
  assert.notEqual(key([]), key([DOCUMENT_ID]));
  assert.equal(key([DOCUMENT_ID, VERSION_ID]), key([VERSION_ID, DOCUMENT_ID]));
});
