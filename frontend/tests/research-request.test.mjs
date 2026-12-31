import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULT_RESEARCH_MODEL,
  acceptedSpelling,
  availableModel,
  buildResearchRequestInput,
  defaultSearchMode,
  citationLocation,
  citationRankLabel,
  formatResearchUsage,
  incognitoHistory,
  isModelSelectionReady,
  isSearchMode,
  modelLabel,
  spellingSegments,
} from "../src/features/archive/research-request.ts";

const DOCUMENT_ID = "10000000-0000-4000-8000-000000000001";

test("temporary history stops at a fresh or unavailable turn and omits diagnostics", () => {
  const turn = (id, interpretation = "Resolved") => ({
    question: String(id),
    interpretation,
    session: {
      status: "COMPLETED",
      rejectedStatements: ["excluded"],
      statements: [
        {
          text: "Supported",
          citations: [
            {
              relationship: "SUPPORTS",
              evidenceSpanId: DOCUMENT_ID,
              source: "private",
            },
          ],
        },
      ],
    },
  });
  const turns = [turn(1), turn(2), turn(3), turn(4)];
  assert.deepEqual(
    incognitoHistory(turns).map((t) => t.question),
    ["2", "3", "4"],
  );
  delete turns[2].interpretation;
  assert.deepEqual(incognitoHistory(turns)[0], {
    question: "3",
    search_question: "3",
    statements: [{ text: "Supported", references: [DOCUMENT_ID] }],
  });
  turns[2].session.status = "INSUFFICIENT";
  assert.deepEqual(
    incognitoHistory(turns).map((t) => t.question),
    ["4"],
  );
  turns[3].session.statements[0].citations = [];
  assert.deepEqual(incognitoHistory(turns), []);
});

test("research defaults to pointwise only when Luna reranking is offered", () => {
  assert.equal(defaultSearchMode(), "standard");
  assert.equal(
    defaultSearchMode(options({ luna_reranking_enabled: false })),
    "standard",
  );
  assert.equal(defaultSearchMode(options()), "pointwise");
});

function options(overrides = {}) {
  return {
    provider_enabled: true,
    generation_models: ["gpt-6.2-sol", "gpt-6-luna"],
    support_models: ["gpt-6.2-sol"],
    query_decomposition_enabled: true,
    automatic_query_decomposition_enabled: true,
    luna_reranking_enabled: true,
    luna_monthly_used: null,
    luna_monthly_limit: null,
    ...overrides,
  };
}

function choices(overrides = {}) {
  return {
    question: "What was revenue?",
    incognito: false,
    searchMode: "standard",
    lexicalStrategy: "weighted_or",
    generationModel: "gpt-6-luna",
    supportModel: "gpt-6.2-sol",
    filters: { company_id: undefined },
    documentIds: [DOCUMENT_ID],
    ...overrides,
  };
}

test("research input waits for both the document scope and model options", () => {
  assert.equal(buildResearchRequestInput(choices(), undefined), undefined);
  assert.equal(
    buildResearchRequestInput(choices({ documentIds: undefined }), options()),
    undefined,
  );
});

test("incognito stays explicit across every research output mode", () => {
  for (const outputMode of ["answer", "prompt_export", "sources_only"]) {
    const input = buildResearchRequestInput(
      choices({ incognito: true, outputMode }),
      options(),
    );
    assert.equal(input.incognito, true);
    assert.equal(input.conversation, undefined);
  }
});

test("standard provider search keeps the chosen models and current scope", () => {
  const input = buildResearchRequestInput(choices(), options());
  assert.deepEqual(input, {
    question: "What was revenue?",
    incognito: false,
    mode: "answer",
    lexical_strategy: "weighted_or",
    decompose_query: false,
    query_decomposition_mode: undefined,
    rerank_with_luna: false,
    luna_strategy: undefined,
    generation_model: "gpt-6-luna",
    support_model: "gpt-6.2-sol",
    context: {
      company_id: undefined,
      document_ids: [DOCUMENT_ID],
      temporal_mode: "CURRENT",
    },
  });
});

test("the chosen output mode is sent and defaults to a validated answer", () => {
  for (const mode of ["answer", "prompt_export", "sources_only"]) {
    assert.equal(
      buildResearchRequestInput(choices({ outputMode: mode }), options()).mode,
      mode,
    );
  }
  assert.equal(buildResearchRequestInput(choices(), options()).mode, "answer");
});

test("the minimum score applies only to enabled pointwise search", () => {
  const request = (searchMode, pointwiseMinScore, enabled = true) =>
    buildResearchRequestInput(
      choices({ searchMode, pointwiseMinScore }),
      options({ luna_reranking_enabled: enabled }),
    );
  assert.equal(request("pointwise").pointwise_min_score, 1);
  for (const score of [3, 2, 1, 0]) {
    assert.equal(request("pointwise", score).pointwise_min_score, score);
    assert.equal(
      request("pointwise", score, false).pointwise_min_score,
      undefined,
    );
    for (const mode of ["standard", "luna", "decomposition", "automatic"]) {
      assert.equal(request(mode, score).pointwise_min_score, undefined);
    }
  }
});

test("search modes map to exactly one enabled server option", () => {
  const build = (searchMode, overrides) =>
    buildResearchRequestInput(choices({ searchMode }), options(overrides));
  assert.equal(build("decomposition").decompose_query, true);
  assert.equal(build("automatic").query_decomposition_mode, "auto");
  assert.equal(build("luna").rerank_with_luna, true);
  assert.equal(build("luna").luna_strategy, undefined);
  assert.equal(build("pointwise").rerank_with_luna, true);
  assert.equal(build("pointwise").luna_strategy, "pointwise");
  assert.equal(
    build("pointwise", { luna_reranking_enabled: false }).rerank_with_luna,
    false,
  );
  assert.equal(
    build("decomposition", { query_decomposition_enabled: false })
      .decompose_query,
    false,
  );
});

test("deterministic mode ignores provider-only choices", () => {
  const input = buildResearchRequestInput(
    choices(),
    options({ provider_enabled: false }),
  );
  assert.equal(input.lexical_strategy, undefined);
  assert.equal(input.generation_model, DEFAULT_RESEARCH_MODEL);
  assert.equal(input.support_model, DEFAULT_RESEARCH_MODEL);
});

test("model choices stay inside the offered models", () => {
  assert.equal(availableModel("gpt-6-luna", ["gpt-6-luna"]), "gpt-6-luna");
  assert.equal(
    availableModel("gpt-6-luna", ["gpt-6.1-terra"]),
    "gpt-6.1-terra",
  );
  assert.equal(availableModel("gpt-6-luna", []), DEFAULT_RESEARCH_MODEL);
  assert.equal(
    isModelSelectionReady(undefined, "gpt-6-luna", "gpt-6-luna"),
    false,
  );
  assert.equal(
    isModelSelectionReady(options(), "gpt-6-luna", "gpt-6.2-sol"),
    true,
  );
  assert.equal(
    isModelSelectionReady(options(), "gpt-6-luna", "gpt-6-luna"),
    false,
  );
  assert.equal(
    isModelSelectionReady(
      options({ provider_enabled: false }),
      "gpt-6-luna",
      "gpt-6-luna",
    ),
    true,
  );
});

test("search mode guard accepts only known modes", () => {
  assert.equal(isSearchMode("pointwise"), true);
  assert.equal(isSearchMode("other"), false);
});

test("model labels fall back to the server identifier", () => {
  assert.notEqual(modelLabel("gpt-6.2-sol"), "gpt-6.2-sol");
  assert.equal(modelLabel("future-model"), "future-model");
});

test("spelling segments count code points and rebuild the accepted question", () => {
  const segments = spellingSegments("🙂 revnue now", [
    { start: 2, end: 8, replacement: "revenue" },
  ]);
  assert.deepEqual(segments, [
    { start: 0, text: "🙂 ", changed: false },
    { start: 2, text: "revenue", changed: true },
    { start: 8, text: " now", changed: false },
  ]);
  assert.equal(acceptedSpelling(segments), "🙂 revenue now");
});

test("usage line reports known values and always excludes vector charges", () => {
  const text = formatResearchUsage({
    generation_model: "future-model",
    input_tokens: 1200,
    output_tokens: 34,
    estimated_cost_micro_usd: 1500,
    conservative_cost_micro_usd: 0,
    unknown_usage_attempts: 1,
  });
  assert.equal(
    text,
    "future-model · 1,200 input tokens · 34 output tokens · Est. $0.0015 · Some usage unavailable · Vector database query charges excluded",
  );
});

test("citation location spans text ranges and labels PDF pages", () => {
  const first = { kind: "TEXT_PASSAGE", start_character: 9, end_character: 20 };
  const last = { kind: "TEXT_PASSAGE", start_character: 21, end_character: 40 };
  assert.match(citationLocation(first, last), /10–40$/);
  assert.match(citationLocation(first, undefined), /10–20$/);
  assert.match(
    citationLocation({ kind: "PDF_PAGE", page: 3 }, undefined),
    / 3$/,
  );
  assert.equal(
    citationLocation({ kind: "PDF_IMAGE_REGION", page: 3 }, undefined),
    "Page 3 · Read from image",
  );
  assert.equal(citationLocation(undefined, undefined), undefined);
});

test("citation ranks are distinct, sorted, and omitted when unknown", () => {
  assert.equal(citationRankLabel([{}, {}]), undefined);
  assert.match(
    citationRankLabel([
      { retrievalRank: 4 },
      { retrievalRank: 2 },
      { retrievalRank: 4 },
    ]),
    /#2, #4$/,
  );
});

test("focus never widens the scope and the request keeps a stable order", () => {
  const second = "10000000-0000-4000-8000-000000000002";
  const build = (ids, documents = []) =>
    buildResearchRequestInput(
      choices({ documentIds: documents, focusDocumentIds: ids }),
      options(),
    );
  assert.deepEqual(build([second, DOCUMENT_ID]).context.focus_document_ids, [
    DOCUMENT_ID,
    second,
  ]);
  assert.deepEqual(build([second]).context.document_ids, []);
  assert.equal(build([second], [DOCUMENT_ID]), undefined);
  assert.equal(build([second, second]), undefined);
  assert.equal(build([second, DOCUMENT_ID, "third", "fourth"]), undefined);
  assert.equal(build([]).context.focus_document_ids, undefined);
});
