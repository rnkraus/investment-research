import assert from "node:assert/strict";
import test from "node:test";

import {
  ResearchSequenceError,
  applyResearchEvent,
  attachCitationSource,
  beginResearchSession,
  getResearchDisplaySteps,
  researchScopeKey,
  resolveMissingCitations,
  savedEvidenceSession,
  hasMissingCitations,
} from "../src/features/archive/research-session.ts";

const REQUEST_ID = "10000000-0000-4000-8000-000000000001";
const OTHER_REQUEST_ID = "10000000-0000-4000-8000-000000000002";
const STATEMENT_ID = "10000000-0000-4000-8000-000000000003";
const SPAN_ID = "10000000-0000-7000-8000-000000000004";
const DOCUMENT_ID = "10000000-0000-4000-8000-000000000005";
const VERSION_ID = "10000000-0000-4000-8000-000000000006";

const request = {
  question: "Revenue?",
  generation_model: "gpt-6.2-sol",
  support_model: "gpt-6.2-sol",
  lexical_strategy: "weighted_or",
  decompose_query: false,
  rerank_with_luna: false,
  context: { document_ids: ["b", "a"], temporal_mode: "CURRENT" },
};

test("the result scope tracks question, filters and the set of selected documents", () => {
  const scope = researchScopeKey(request);
  const withContext = (changes) =>
    researchScopeKey({
      ...request,
      context: { ...request.context, ...changes },
    });
  assert.equal(scope, withContext({ document_ids: ["a", "b"] }));
  assert.deepEqual(request.context.document_ids, ["b", "a"]);
  assert.notEqual(scope, researchScopeKey({ ...request, question: "Margin?" }));
  for (const filters of [
    { company_id: "company" },
    { published_from: "2026-01-01" },
    { published_to: "2026-03-31" },
    { source_attribution: "Analyst" },
    { source_attribution_kind: "username" },
  ]) {
    assert.notEqual(scope, withContext(filters));
  }
  for (const key of ["company_ids", "source_authors", "source_handles"]) {
    assert.notEqual(scope, withContext({ [key]: ["x", "y"] }));
    assert.equal(
      withContext({ [key]: ["x", "y"] }),
      withContext({ [key]: ["y", "x"] }),
    );
  }
  for (const selection of [undefined, [], ["a"]]) {
    assert.notEqual(scope, withContext({ document_ids: selection }));
  }
});

for (const mode of ["answer", "prompt_export", "sources_only"]) {
  test(`${mode} keeps the same scope when chat normalizes an empty focus`, () => {
    const form = { ...request, mode };
    const submitted = {
      ...form,
      context: { ...form.context, focus_document_ids: [], company_id: null },
    };
    const scope = researchScopeKey(form);
    assert.equal(researchScopeKey(submitted), scope);
    assert.equal(researchScopeKey({ ...form, question: " Revenue? " }), scope);

    const focused = (ids) =>
      researchScopeKey({
        ...submitted,
        context: { ...submitted.context, focus_document_ids: ids },
      });
    assert.notEqual(focused(["a"]), scope);
    assert.notEqual(focused(["a"]), focused(["b"]));
    assert.equal(focused(["a", "b"]), focused(["b", "a"]));
  });
}

test("each model and search option independently changes the result scope", () => {
  const scope = researchScopeKey(request);
  for (const change of [
    { generation_model: "gpt-6-luna" },
    { support_model: "gpt-5.6-terra" },
    { lexical_strategy: "plain_or" },
    { decompose_query: true },
    { query_decomposition_mode: "auto" },
    { rerank_with_luna: true },
  ]) {
    assert.notEqual(
      scope,
      researchScopeKey({ ...request, ...change }),
      JSON.stringify(change),
    );
  }
});

test("pointwise results have a separate scope from listwise results", () => {
  const luna = { ...request, rerank_with_luna: true };
  assert.notEqual(
    researchScopeKey(luna),
    researchScopeKey({ ...luna, luna_strategy: "pointwise" }),
  );
  const scopes = [0, 1, 2, 3].map((pointwise_min_score) =>
    researchScopeKey({
      ...luna,
      luna_strategy: "pointwise",
      pointwise_min_score,
    }),
  );
  assert.equal(new Set(scopes).size, 4);
});

function citedSession(ids) {
  return {
    ...beginResearchSession(),
    status: "COMPLETED",
    statements: ids.map((evidenceSpanId, order) => ({
      statementId: String(order),
      order,
      text: "Revenue increased.",
      citations: [
        { evidenceSpanId, relationship: "SUPPORTS", displayOrder: 0 },
      ],
    })),
  };
}

function resolvedSource(id) {
  return { evidence_span_id: id, viewer_url: `/sources/${id}` };
}

test("a failed source preserves other citations and only missing IDs are retried", async () => {
  const { signal } = new AbortController();
  let session = citedSession(["a", "b", "a", "c", "d"]);
  const update = (next) => {
    session = next;
  };
  const requests = [];
  await resolveMissingCitations(
    session,
    async (id) => {
      requests.push(id);
      if (id === "b") throw new Error("Offline");
      if (id === "c") return resolvedSource("b");
      if (id === "d")
        return { ...resolvedSource(id), viewer_url: "/sources/b" };
      return resolvedSource(id);
    },
    signal,
    update,
  );
  assert.deepEqual(requests, ["a", "b", "c", "d"]);
  const sources = () =>
    session.statements.map(
      (item) => item.citations[0].source?.evidence_span_id,
    );
  assert.deepEqual(sources(), ["a", undefined, "a", undefined, undefined]);
  requests.length = 0;
  await resolveMissingCitations(
    session,
    async (id) => {
      requests.push(id);
      return resolvedSource(id);
    },
    signal,
    update,
  );
  assert.deepEqual(requests, ["b", "c", "d"]);
  assert.deepEqual(sources(), ["a", "b", "a", "c", "d"]);
});

test("source resolution bounds concurrency and ignores late responses after cancellation", async () => {
  const controller = new AbortController();
  const pending = Promise.withResolvers();
  const started = [];
  const updates = [];
  const done = resolveMissingCitations(
    citedSession(["a", "b", "c", "d", "e"]),
    async (id, signal) => {
      assert.equal(signal, controller.signal);
      started.push(id);
      await pending.promise;
      return resolvedSource(id);
    },
    controller.signal,
    (session) => updates.push(session),
  );
  assert.deepEqual(started, ["a", "b", "c", "d"]);
  controller.abort();
  pending.resolve();
  await done;
  assert.equal(started.length, 4);
  assert.deepEqual(updates, []);
});

function statementEvent(requestId = REQUEST_ID) {
  return {
    event: "answer.statement",
    schema_version: "1.0",
    research_request_id: requestId,
    statement_id: STATEMENT_ID,
    order: 0,
    text: "Revenue increased by 22.0%.",
  };
}

function citationEvent(requestId = REQUEST_ID) {
  return {
    event: "answer.citation",
    schema_version: "1.0",
    research_request_id: requestId,
    statement_id: STATEMENT_ID,
    evidence_span_id: SPAN_ID,
    relationship: "SUPPORTS",
    display_order: 0,
  };
}

function completedEvent(requestId = REQUEST_ID, coverage = "COMPLETE") {
  return {
    event: "answer.completed",
    schema_version: "1.0",
    research_request_id: requestId,
    coverage,
  };
}

function failedEvent(requestId = REQUEST_ID) {
  return {
    event: "research.failed",
    schema_version: "1.0",
    research_request_id: requestId,
    error: {
      code: "PROVIDER_UNAVAILABLE",
      message: "The research provider is temporarily unavailable.",
      request_id: requestId,
    },
    retriable: true,
  };
}

function selectedContextEvent(requestId = REQUEST_ID) {
  return {
    event: "research.context",
    schema_version: "1.0",
    research_request_id: requestId,
    sources: [
      {
        retrieval_candidate_id: STATEMENT_ID,
        chunk_id: SPAN_ID,
        document_id: DOCUMENT_ID,
        document_version_id: VERSION_ID,
        structure_block_id: OTHER_REQUEST_ID,
        source_locator_kind: "TEXT_PASSAGE",
        page_number: null,
        text: "Revenue increased by 22.0%.\nUnchanged source text.",
      },
    ],
  };
}

function rejectedAnswerEvent() {
  return {
    ...failedEvent(),
    error: {
      code: "EVIDENCE_VALIDATION_FAILED",
      message: "Answer failed evidence validation.",
      request_id: REQUEST_ID,
    },
    retriable: false,
    diagnostic: {
      unvalidated: true,
      answer_model: "gpt-5.6-terra",
      support_model: "gpt-5.6-luna",
      statements: [
        {
          ordinal: 0,
          text: "An unvalidated claim.",
          evidence: [
            {
              retrieval_candidate_id: STATEMENT_ID,
              start_character: 0,
              end_character: 25,
            },
          ],
        },
      ],
      findings: [
        {
          rule: "STATEMENT_SUPPORT",
          statement_ordinal: 0,
          reason: "Canonical evidence does not support the complete statement.",
        },
      ],
    },
  };
}

test("rejected claims remain diagnostics rather than accepted statements and reset for a new question", () => {
  const selected = applyResearchEvent(
    beginResearchSession(),
    selectedContextEvent(),
  );
  const event = rejectedAnswerEvent();
  const rejected = applyResearchEvent(selected, event);
  assert.equal(rejected.status, "FAILED");
  assert.deepEqual(rejected.rejectionDiagnostic, event.diagnostic);
  assert.deepEqual(rejected.statements, []);
  assert.deepEqual(rejected.retrievalContext, selected.retrievalContext);
  assert.equal(beginResearchSession().rejectionDiagnostic, undefined);
});

test("rejection diagnostics require this request's selected context and valid Unicode ranges", () => {
  const event = rejectedAnswerEvent();
  assert.throws(
    () => applyResearchEvent(beginResearchSession(), event),
    ResearchSequenceError,
  );
  const context = selectedContextEvent();
  context.sources[0].text = "Café 😀 supplies computing capacity.";
  const selected = applyResearchEvent(beginResearchSession(), context);
  const statement = event.diagnostic.statements[0];
  const range = statement.evidence[0];
  for (const invalid of [
    { ...range, retrieval_candidate_id: OTHER_REQUEST_ID },
    { ...range, start_character: -1 },
    { ...range, end_character: 0 },
    { ...range, end_character: Array.from(context.sources[0].text).length + 1 },
  ]) {
    assert.throws(
      () =>
        applyResearchEvent(selected, {
          ...event,
          diagnostic: {
            ...event.diagnostic,
            statements: [{ ...statement, evidence: [invalid] }],
          },
        }),
      ResearchSequenceError,
    );
  }
  assert.throws(
    () =>
      applyResearchEvent(selected, {
        ...event,
        research_request_id: OTHER_REQUEST_ID,
      }),
    ResearchSequenceError,
  );
  const unicodeEvent = {
    ...event,
    diagnostic: {
      ...event.diagnostic,
      statements: [
        {
          ...statement,
          evidence: [{ ...range, start_character: 5, end_character: 6 }],
        },
      ],
    },
  };
  assert.equal(applyResearchEvent(selected, unicodeEvent).status, "FAILED");
  assert.equal(Array.from(context.sources[0].text).slice(5, 6).join(""), "😀");
});

test("selected context survives terminal outcomes and clears for the next question", () => {
  const event = selectedContextEvent();
  const selected = applyResearchEvent(beginResearchSession(), event);
  assert.deepEqual(selected.retrievalContext, event.sources);
  assert.equal(selected.status, "RUNNING");
  assert.equal(selected.statements.length, 0);
  assert.deepEqual(
    applyResearchEvent(selected, failedEvent()).retrievalContext,
    event.sources,
  );
  assert.deepEqual(
    applyResearchEvent(selected, {
      event: "answer.insufficient",
      schema_version: "1.0",
      research_request_id: REQUEST_ID,
      coverage: "INSUFFICIENT",
      message: "No supported answer.",
    }).retrievalContext,
    event.sources,
  );
  const completed = [
    statementEvent(),
    citationEvent(),
    completedEvent(),
  ].reduce(applyResearchEvent, selected);
  assert.deepEqual(completed.retrievalContext, event.sources);
  assert.equal(beginResearchSession().retrievalContext, undefined);
});

test("selected context rejects duplicate, foreign-request, and late events", () => {
  const event = selectedContextEvent();
  const selected = applyResearchEvent(beginResearchSession(), event);
  assert.throws(
    () => applyResearchEvent(selected, event),
    ResearchSequenceError,
  );
  const progress = applyResearchEvent(
    beginResearchSession(),
    progressEvent("SELECTING_PASSAGES"),
  );
  assert.throws(
    () => applyResearchEvent(progress, selectedContextEvent(OTHER_REQUEST_ID)),
    ResearchSequenceError,
  );
  for (const stage of [
    "GENERATING_ANSWER",
    "VALIDATING_EVIDENCE",
    "SAVING_RESULT",
  ]) {
    const late = applyResearchEvent(
      beginResearchSession(),
      progressEvent(stage),
    );
    assert.throws(() => applyResearchEvent(late, event), ResearchSequenceError);
  }
  assert.throws(
    () =>
      applyResearchEvent(
        applyResearchEvent(beginResearchSession(), statementEvent()),
        event,
      ),
    ResearchSequenceError,
  );
});

test("an answer session rejects prompt-export and sources-only events", () => {
  for (const event of ["research.sources", "research.prompt_export"]) {
    assert.throws(
      () =>
        applyResearchEvent(beginResearchSession(), {
          schema_version: "1.0",
          research_request_id: REQUEST_ID,
          event,
        }),
      ResearchSequenceError,
    );
  }
});

test("a context-limit failure stops progress and preserves the actionable website message", () => {
  const message =
    "Retrieved sources exceed the current research limits. Try a more focused question or select a single document.";
  const session = applyResearchEvent(
    beginResearchSession(),
    progressEvent("SELECTING_PASSAGES"),
  );
  const failure = {
    ...failedEvent(),
    error: {
      code: "RESEARCH_CONTEXT_LIMIT",
      message,
      request_id: REQUEST_ID,
    },
    retriable: false,
  };
  const result = applyResearchEvent(session, failure);

  assert.equal(result.status, "FAILED");
  assert.equal(result.stage, undefined);
  assert.equal(result.message, message);
  assert.deepEqual(result.statements, []);
  assert.throws(
    () => applyResearchEvent(result, progressEvent("GENERATING_ANSWER")),
    ResearchSequenceError,
  );
});

function progressEvent(stage, requestId = REQUEST_ID) {
  return {
    event: "research.progress",
    schema_version: "1.0",
    research_request_id: requestId,
    stage,
  };
}

test("progress tracks only stages received in increasing order", () => {
  const searching = applyResearchEvent(
    beginResearchSession(),
    progressEvent("SEARCHING_SOURCES"),
  );
  const selecting = applyResearchEvent(
    searching,
    progressEvent("SELECTING_PASSAGES"),
  );

  assert.deepEqual(selecting.progressStages, [
    "SEARCHING_SOURCES",
    "SELECTING_PASSAGES",
  ]);
  assert.equal(selecting.stage, "SELECTING_PASSAGES");
  assert.throws(
    () => applyResearchEvent(selecting, progressEvent("SEARCHING_SOURCES")),
    ResearchSequenceError,
  );
  assert.throws(
    () => applyResearchEvent(selecting, progressEvent("SELECTING_PASSAGES")),
    ResearchSequenceError,
  );
});

test("a new answer shows all four pending steps before the first event", () => {
  assert.deepEqual(getResearchDisplaySteps(beginResearchSession()), [
    { stage: "PREPARING_QUESTION", status: "PENDING" },
    { stage: "FINDING_PASSAGES", status: "PENDING" },
    { stage: "DRAFTING_ANSWER", status: "PENDING" },
    { stage: "CHECKING_EVIDENCE", status: "PENDING" },
  ]);
});

test("six backend stages become four stable display steps", () => {
  let session = beginResearchSession();
  const stages = [
    "EMBEDDING_QUESTION",
    "SEARCHING_SOURCES",
    "SELECTING_PASSAGES",
    "GENERATING_ANSWER",
    "VALIDATING_EVIDENCE",
    "SAVING_RESULT",
  ];
  const expectedActiveSteps = [
    "PREPARING_QUESTION",
    "FINDING_PASSAGES",
    "FINDING_PASSAGES",
    "DRAFTING_ANSWER",
    "CHECKING_EVIDENCE",
    "CHECKING_EVIDENCE",
  ];

  for (const [index, stage] of stages.entries()) {
    session = applyResearchEvent(session, progressEvent(stage));
    const display = getResearchDisplaySteps(session);
    assert.equal(display.length, 4);
    assert.equal(
      display.find((step) => step.status === "ACTIVE")?.stage,
      expectedActiveSteps[index],
    );
    assert.equal(
      display.filter((step) => step.status === "COMPLETED").length,
      [0, 1, 1, 2, 3, 3][index],
    );
  }
});

test("lexical research does not show a completed embedding step", () => {
  const session = applyResearchEvent(
    beginResearchSession(),
    progressEvent("SEARCHING_SOURCES"),
  );

  assert.deepEqual(getResearchDisplaySteps(session), [
    { stage: "FINDING_PASSAGES", status: "ACTIVE" },
    { stage: "DRAFTING_ANSWER", status: "PENDING" },
    { stage: "CHECKING_EVIDENCE", status: "PENDING" },
  ]);
});

test("a statement becomes complete only after its citation arrives", () => {
  const withStatement = applyResearchEvent(
    beginResearchSession(),
    statementEvent(),
  );
  const withCitation = applyResearchEvent(withStatement, citationEvent());
  const completed = applyResearchEvent(withCitation, completedEvent());

  assert.equal(completed.status, "COMPLETED");
  assert.equal(completed.coverage, "COMPLETE");
  assert.equal(completed.statements[0].text, "Revenue increased by 22.0%.");
  assert.equal(completed.statements[0].citations[0].evidenceSpanId, SPAN_ID);
});

test("partial coverage preserves the validated answer and its citation", () => {
  const completed = applyResearchEvent(
    applyResearchEvent(
      applyResearchEvent(beginResearchSession(), statementEvent()),
      citationEvent(),
    ),
    completedEvent(REQUEST_ID, "PARTIAL"),
  );

  assert.equal(completed.status, "COMPLETED");
  assert.equal(completed.coverage, "PARTIAL");
  assert.equal(completed.statements[0].citations[0].evidenceSpanId, SPAN_ID);
});

test("authorized PDF and text sources attach only to their matching citation", () => {
  const completed = applyResearchEvent(
    applyResearchEvent(
      applyResearchEvent(beginResearchSession(), statementEvent()),
      citationEvent(),
    ),
    completedEvent(),
  );
  const sources = [
    {
      evidence_span_id: SPAN_ID,
      document_id: DOCUMENT_ID,
      document_version_id: VERSION_ID,
      document_title: "Synthetic PDF earnings",
      published_at: "2026-02-18T00:00:00Z",
      start_character: 10,
      end_character: 24,
      exact_text: "Revenue grew.",
      text_sha256: "a".repeat(64),
      locator: { kind: "PDF_PAGE", page: 2 },
      viewer_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original#page=2`,
    },
    {
      evidence_span_id: SPAN_ID,
      document_id: DOCUMENT_ID,
      document_version_id: VERSION_ID,
      document_title: "Synthetic pasted text",
      published_at: null,
      start_character: 0,
      end_character: 14,
      exact_text: "Revenue grew.",
      text_sha256: "a".repeat(64),
      locator: {
        kind: "TEXT_PASSAGE",
        start_character: 31,
        end_character: 45,
      },
      viewer_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original#chars=31,45`,
    },
  ];

  for (const source of sources) {
    const resolved = attachCitationSource(completed, source);

    assert.deepEqual(resolved.statements[0].citations[0].source, source);
  }
});

test("an insufficient result remains explicit and contains no statements", () => {
  const result = applyResearchEvent(beginResearchSession(), {
    event: "answer.insufficient",
    schema_version: "1.0",
    research_request_id: REQUEST_ID,
    coverage: "INSUFFICIENT",
    message: "The archive does not contain sufficient evidence.",
  });

  assert.equal(result.status, "INSUFFICIENT");
  assert.equal(result.statements.length, 0);
  assert.match(result.message, /sufficient evidence/);
});

test("a safe provider failure becomes terminal without answer content", () => {
  const result = applyResearchEvent(beginResearchSession(), failedEvent());

  assert.equal(result.status, "FAILED");
  assert.equal(result.researchRequestId, REQUEST_ID);
  assert.equal(
    result.message,
    "The research provider is temporarily unavailable.",
  );
  assert.equal(result.statements.length, 0);
});

test("a failure cannot turn already streamed prose into a partial answer", () => {
  const session = applyResearchEvent(beginResearchSession(), statementEvent());

  assert.throws(
    () => applyResearchEvent(session, failedEvent()),
    ResearchSequenceError,
  );
});

test("a citation cannot arrive before its answer statement", () => {
  assert.throws(
    () => applyResearchEvent(beginResearchSession(), citationEvent()),
    ResearchSequenceError,
  );
});

test("one stream cannot switch to a different research request", () => {
  const session = applyResearchEvent(beginResearchSession(), statementEvent());

  assert.throws(
    () => applyResearchEvent(session, citationEvent(OTHER_REQUEST_ID)),
    ResearchSequenceError,
  );
});

test("completion rejects statements that have no citation", () => {
  const session = applyResearchEvent(beginResearchSession(), statementEvent());

  assert.throws(
    () => applyResearchEvent(session, completedEvent()),
    ResearchSequenceError,
  );
});

test("terminal research sessions reject later events", () => {
  const completed = applyResearchEvent(
    applyResearchEvent(
      applyResearchEvent(beginResearchSession(), statementEvent()),
      citationEvent(),
    ),
    completedEvent(),
  );

  assert.throws(
    () => applyResearchEvent(completed, statementEvent()),
    ResearchSequenceError,
  );
});

test("partial support warnings cannot replace or renumber validated citations", () => {
  const cited = [
    selectedContextEvent(),
    statementEvent(),
    citationEvent(),
  ].reduce(applyResearchEvent, beginResearchSession());
  const { diagnostic } = rejectedAnswerEvent();
  const event = { ...completedEvent(REQUEST_ID, "PARTIAL"), diagnostic };
  const partial = applyResearchEvent(cited, event);
  assert.equal(partial.status, "COMPLETED");
  assert.equal(partial.rejectionDiagnostic.statements[0].ordinal, 0);
  assert.deepEqual(partial.statements, cited.statements);
  assert.equal(partial.statements[0].citations[0].evidenceSpanId, SPAN_ID);
  assert.throws(
    () => applyResearchEvent(cited, { ...event, coverage: "COMPLETE" }),
    ResearchSequenceError,
  );
  const statement = diagnostic.statements[0];
  const range = statement.evidence[0];
  for (const patch of [
    { findings: [{ ...diagnostic.findings[0], rule: "WORKSPACE_SCOPE" }] },
    { statements: [{ ...statement, ordinal: 4 }] },
    {
      statements: [
        { ...statement, evidence: [{ ...range, end_character: 500 }] },
      ],
    },
    {
      statements: [
        {
          ...statement,
          evidence: [{ ...range, retrieval_candidate_id: OTHER_REQUEST_ID }],
        },
      ],
    },
  ]) {
    assert.throws(
      () =>
        applyResearchEvent(cited, {
          ...event,
          diagnostic: { ...diagnostic, ...patch },
        }),
      ResearchSequenceError,
    );
  }
});

test("history restores citation buttons without treating review warnings as citations", async () => {
  const answer = {
    validation: "VALIDATED",
    support_warnings: [{ ordinal: 0, text: "Unverified" }],
    statements: [
      {
        statement_id: STATEMENT_ID,
        order: 0,
        text: "Verified",
        citations: [
          {
            evidence_span_id: SPAN_ID,
            display_order: 0,
            relationship: "SUPPORTS",
          },
          {
            evidence_span_id: OTHER_REQUEST_ID,
            display_order: 1,
            relationship: "CONFLICTS",
          },
        ],
      },
    ],
  };
  const session = savedEvidenceSession(answer);
  assert.equal(session.statements.length, 1);
  assert.equal(session.statements[0].statementId, STATEMENT_ID);
  assert.deepEqual(
    session.statements[0].citations.map((c) => [
      c.evidenceSpanId,
      c.displayOrder,
      c.relationship,
    ]),
    [
      [SPAN_ID, 0, "SUPPORTS"],
      [OTHER_REQUEST_ID, 1, "CONFLICTS"],
    ],
  );
  assert.equal(hasMissingCitations(session), true);
  let restored = session;
  await resolveMissingCitations(
    session,
    async (id) => resolvedSource(id),
    new AbortController().signal,
    (next) => {
      restored = next;
    },
  );
  assert.equal(hasMissingCitations(restored), false);
  assert.equal(
    restored.statements[0].citations[0].source.viewer_url,
    `/sources/${SPAN_ID}`,
  );
  assert.deepEqual(
    savedEvidenceSession({ ...answer, validation: "REJECTED" }).statements,
    [],
  );
});

test("streamed SEC references retain answer scope and reject another viewer", async () => {
  for (const scope of [OTHER_REQUEST_ID, "incognito"]) {
    const session = [
      statementEvent(),
      { ...citationEvent(), sec_source: scope },
      completedEvent(),
    ].reduce(applyResearchEvent, beginResearchSession());
    const path = "/answers/" + scope + "/sources/" + SPAN_ID;
    const calls = [];
    let resolved = session;
    for (const viewer_url of [
      "/sources/" + SPAN_ID,
      "/answers/" + REQUEST_ID + "/sources/" + SPAN_ID,
      path,
    ]) {
      await resolveMissingCitations(
        session,
        async (id, signal, owner) => {
          calls.push([id, owner]);
          return {
            evidence_span_id: id,
            viewer_url,
            locator: { kind: "HTML_BLOCK", structure_block_id: STATEMENT_ID },
          };
        },
        new AbortController().signal,
        (next) => {
          resolved = next;
        },
      );
      assert.equal(hasMissingCitations(resolved), viewer_url !== path);
    }
    assert.deepEqual(calls, Array(3).fill([SPAN_ID, scope]));
    assert.equal(resolved.statements[0].citations[0].source.viewer_url, path);
  }
});
