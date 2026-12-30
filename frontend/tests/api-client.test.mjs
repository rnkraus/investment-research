import assert from "node:assert/strict";
import test from "node:test";

import {
  ApiProtocolError,
  ApiRequestError,
  ApiTransportError,
  createApiClient,
  requireLocalApiPath,
  requireLocalSourcePath,
} from "../src/lib/api/client.ts";

const DOCUMENT_ID = "10000000-0000-4000-8000-000000000001";
const VERSION_ID = "10000000-0000-4000-8000-000000000002";
const PROCESSING_RUN_ID = "10000000-0000-4000-8000-000000000003";
const RESEARCH_REQUEST_ID = "10000000-0000-4000-8000-000000000004";
const STATEMENT_ID = "10000000-0000-4000-8000-000000000005";
const EVIDENCE_SPAN_ID = "10000000-0000-7000-8000-000000000006";

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("the API client marks chat writes and leaves reads unchanged", async () => {
  const requests = [];
  const client = createApiClient(async (_path, init) => {
    requests.push(init);
    return init.method === "DELETE"
      ? new Response(null, { status: 204 })
      : jsonResponse({ items: [], next_cursor: null });
  });
  await client.listCompanies("");
  await client.conversations.remove(RESEARCH_REQUEST_ID);
  const [read, write] = requests;
  assert.equal(new Headers(read.headers).has("x-research-request"), false);
  assert.equal(write.headers["x-research-request"], "1");
  assert.equal(write.mode, "same-origin");
});

test("company pagination reuses the literal search and rejects a stalled cursor", async () => {
  const client = createApiClient(async (path) => {
    const url = new URL(path, "http://local.invalid");
    assert.equal(url.pathname, "/api/v1/companies");
    assert.equal(url.searchParams.get("assigned_only"), "true");
    assert.equal(url.searchParams.get("q"), "A&B %");
    assert.equal(url.searchParams.get("cursor"), "opaque_cursor");
    return jsonResponse({ items: [], next_cursor: "opaque_cursor" });
  });
  await assert.rejects(
    client.listCompanies("A&B %", "opaque_cursor"),
    ApiProtocolError,
  );
});

test("a company assignment response must match the requested document", async () => {
  const client = createApiClient(async () =>
    jsonResponse({
      document_id: PROCESSING_RUN_ID,
      document_version_id: VERSION_ID,
      revision: 0,
      companies: [],
    }),
  );
  await assert.rejects(
    client.getDocumentCompanies(DOCUMENT_ID),
    ApiProtocolError,
  );
});

async function collectResearch(client) {
  const events = [];
  for await (const event of client.streamResearch({
    question: "What changed?",
  })) {
    events.push(event);
  }
  return events;
}

function streamClient(event) {
  return createApiClient(
    async () =>
      new Response(
        `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
        {
          headers: { "content-type": "text/event-stream" },
        },
      ),
  );
}

test("stage, relationship, and coverage accept only exact strings", async () => {
  const base = {
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
  };
  const progress = (stage) => ({ ...base, event: "research.progress", stage });
  const citation = (relationship) => ({
    ...base,
    event: "answer.citation",
    statement_id: STATEMENT_ID,
    evidence_span_id: EVIDENCE_SPAN_ID,
    relationship,
    display_order: 0,
  });
  const completed = (coverage) => ({
    ...base,
    event: "answer.completed",
    coverage,
  });
  for (const valid of [
    progress("SEARCHING_SOURCES"),
    citation("SUPPORTS"),
    completed("COMPLETE"),
  ]) {
    assert.deepEqual(await collectResearch(streamClient(valid)), [valid]);
  }
  const coercible = (value) => [
    [value],
    { toString: () => value },
    1,
    null,
    true,
    value.toLowerCase(),
  ];
  const invalid = [
    ...coercible("SEARCHING_SOURCES").map(progress),
    ...coercible("SUPPORTS").map(citation),
    ...coercible("COMPLETE").map(completed),
  ];
  for (const event of invalid) {
    await assert.rejects(
      collectResearch(streamClient(event)),
      ApiProtocolError,
    );
  }
});

function contextEvent() {
  return {
    event: "research.context",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    sources: [
      {
        retrieval_candidate_id: STATEMENT_ID,
        chunk_id: PROCESSING_RUN_ID,
        document_id: DOCUMENT_ID,
        document_version_id: VERSION_ID,
        structure_block_id: EVIDENCE_SPAN_ID,
        source_locator_kind: "PDF_PAGE",
        page_number: 4,
        text: "Exact source text.\n<script>untrusted content</script> 🌍",
      },
    ],
  };
}

function contextClient(event) {
  return createApiClient(
    async () =>
      new Response(
        `event: research.context\ndata: ${JSON.stringify(event)}\n\n`,
        { headers: { "content-type": "text/event-stream" } },
      ),
  );
}

function rejectionEvent() {
  return {
    event: "research.failed",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    error: {
      code: "EVIDENCE_VALIDATION_FAILED",
      message: "Answer failed evidence validation.",
      request_id: RESEARCH_REQUEST_ID,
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
              end_character: 5,
            },
          ],
        },
      ],
      findings: [
        {
          rule: "STATEMENT_SUPPORT",
          statement_ordinal: 0,
          reason: "Canonical evidence does not support the complete statement.",
          support_reason: "The source omits the claimed quantity.",
        },
      ],
    },
  };
}

function rejectionClient(event) {
  return createApiClient(
    async () =>
      new Response(
        `event: research.failed\ndata: ${JSON.stringify(event)}\n\n`,
        { headers: { "content-type": "text/event-stream" } },
      ),
  );
}

test("streamResearch accepts bounded rejection diagnostics and ordinary failures", async () => {
  const event = rejectionEvent();
  const statement = event.diagnostic.statements[0];
  statement.evidence = Array.from({ length: 10 }, (_, index) => ({
    retrieval_candidate_id: STATEMENT_ID,
    start_character: index * 5,
    end_character: (index + 1) * 5,
  }));
  assert.deepEqual(await collectResearch(rejectionClient(event)), [event]);
  delete event.diagnostic;
  assert.deepEqual(await collectResearch(rejectionClient(event)), [event]);
});

test("streamResearch rejects malformed or misplaced rejection diagnostics", async () => {
  const original = rejectionEvent();
  const diagnostic = original.diagnostic;
  const statement = diagnostic.statements[0];
  const range = statement.evidence[0];
  const finding = diagnostic.findings[0];
  const invalidDiagnostics = [
    { ...diagnostic, unvalidated: false },
    { ...diagnostic, answer_model: "unknown-model" },
    { ...diagnostic, support_model: "unknown-model" },
    { ...diagnostic, unexpected: true },
    { ...diagnostic, statements: [statement, statement] },
    { ...diagnostic, statements: [{ ...statement, ordinal: 8 }] },
    { ...diagnostic, statements: [{ ...statement, text: " " }] },
    { ...diagnostic, statements: [{ ...statement, text: "x".repeat(10_001) }] },
    {
      ...diagnostic,
      statements: [{ ...statement, evidence: Array(11).fill(range) }],
    },
    {
      ...diagnostic,
      statements: [
        { ...statement, evidence: [{ ...range, end_character: 0 }] },
      ],
    },
    {
      ...diagnostic,
      statements: [
        { ...statement, evidence: [{ ...range, end_character: 24_001 }] },
      ],
    },
    {
      ...diagnostic,
      statements: [
        {
          ...statement,
          evidence: [{ ...range, retrieval_candidate_id: "invalid" }],
        },
      ],
    },
    { ...diagnostic, findings: [] },
    { ...diagnostic, findings: Array(65).fill(finding) },
    { ...diagnostic, findings: [{ ...finding, rule: "UNKNOWN" }] },
    { ...diagnostic, findings: [{ ...finding, reason: " " }] },
    { ...diagnostic, findings: [{ ...finding, support_reason: " " }] },
    {
      ...diagnostic,
      findings: [{ ...finding, support_reason: "x".repeat(501) }],
    },
    { ...diagnostic, findings: [{ ...finding, rule: "EXACT_SOURCE_SPAN" }] },
  ];
  for (const invalid of invalidDiagnostics) {
    await assert.rejects(
      collectResearch(rejectionClient({ ...original, diagnostic: invalid })),
      ApiProtocolError,
    );
  }
  await assert.rejects(
    collectResearch(rejectionClient({ ...original, retriable: true })),
    ApiProtocolError,
  );
  await assert.rejects(
    collectResearch(
      rejectionClient({
        ...original,
        error: { ...original.error, code: "PROVIDER_UNAVAILABLE" },
      }),
    ),
    ApiProtocolError,
  );
});

test("streamResearch retains exact selected passages and accepts empty context", async () => {
  const event = contextEvent();
  assert.deepEqual(await collectResearch(contextClient(event)), [event]);
  event.sources[0].source_locator_kind = "PDF_IMAGE_REGION";
  assert.deepEqual(await collectResearch(contextClient(event)), [event]);
  event.sources[0].source_locator_kind = "HTML_BLOCK";
  await assert.rejects(collectResearch(contextClient(event)), ApiProtocolError);
  event.sources[0].page_number = null;
  assert.deepEqual(await collectResearch(contextClient(event)), [event]);
  event.sources = [];
  assert.deepEqual(await collectResearch(contextClient(event)), [event]);
});

test("streamResearch rejects invalid, duplicate, or oversized selected context", async () => {
  const original = contextEvent();
  const source = original.sources[0];
  const invalid = [
    { ...original, sources: undefined },
    { ...original, sources: [source, source] },
    { ...original, sources: Array(33).fill(source) },
    { ...original, sources: [{ ...source, chunk_id: "not-a-uuid" }] },
    { ...original, sources: [{ ...source, text: " " }] },
    { ...original, sources: [{ ...source, text: "x".repeat(24_001) }] },
    { ...original, sources: [{ ...source, page_number: null }] },
    { ...original, sources: [{ ...source, page_number: 0 }] },
    {
      ...original,
      sources: [{ ...source, source_locator_kind: "TEXT_PASSAGE" }],
    },
    { ...original, sources: [{ ...source, internal_setting: "unexpected" }] },
    { ...original, unexpected: true },
    {
      ...original,
      sources: [
        source,
        {
          ...source,
          chunk_id: DOCUMENT_ID,
          retrieval_candidate_id: DOCUMENT_ID,
          text: "x".repeat(24_000),
        },
      ],
    },
  ];
  for (const event of invalid) {
    await assert.rejects(
      collectResearch(contextClient(event)),
      ApiProtocolError,
    );
  }
  const unicodeContext = {
    ...original,
    sources: [{ ...source, text: "🌍".repeat(24_000) }],
  };
  assert.deepEqual(await collectResearch(contextClient(unicodeContext)), [
    unicodeContext,
  ]);
});

test("source attribution sends an explicit clear and rejects a mismatched version", async () => {
  const fields = {
    document_version_id: VERSION_ID,
    author_name: "Northstar",
    username: null,
  };
  const client = createApiClient(async (path, init) => {
    assert.equal(path, `/api/v1/documents/${DOCUMENT_ID}/source-attribution`);
    assert.equal(init.method, "PUT");
    assert.deepEqual(JSON.parse(init.body), fields);
    return jsonResponse({ ...fields, document_id: DOCUMENT_ID });
  });
  assert.deepEqual(
    await client.replaceDocumentSourceAttribution(DOCUMENT_ID, fields),
    {
      ...fields,
      document_id: DOCUMENT_ID,
    },
  );

  const mismatched = createApiClient(async () =>
    jsonResponse({
      ...fields,
      document_id: DOCUMENT_ID,
      document_version_id: DOCUMENT_ID,
    }),
  );
  await assert.rejects(
    mismatched.replaceDocumentSourceAttribution(DOCUMENT_ID, fields),
    ApiProtocolError,
  );
});

test("document category edits validate the returned document and category", async () => {
  const expected = { document_id: DOCUMENT_ID, document_type: "transcript" };
  const client = createApiClient(async (path, init) => {
    assert.equal(path, `/api/v1/documents/${DOCUMENT_ID}/category`);
    assert.equal(init.method, "PUT");
    assert.deepEqual(JSON.parse(init.body), { document_type: "transcript" });
    return jsonResponse(expected);
  });
  assert.deepEqual(
    await client.replaceDocumentCategory(DOCUMENT_ID, "transcript"),
    expected,
  );
  const mismatched = createApiClient(async () =>
    jsonResponse({ ...expected, document_type: "earnings_brief" }),
  );
  await assert.rejects(
    mismatched.replaceDocumentCategory(DOCUMENT_ID, "transcript"),
    ApiProtocolError,
  );
});

test("deleting a company requires an empty success response", async () => {
  const calls = [];
  const client = createApiClient(async (path, init) => {
    calls.push([path, init.method]);
    return new Response(null, { status: 204 });
  });
  await client.deleteCompany(DOCUMENT_ID);
  assert.deepEqual(calls, [[`/api/v1/companies/${DOCUMENT_ID}`, "DELETE"]]);
  await assert.rejects(client.deleteCompany("x"), ApiProtocolError);
  const used = createApiClient(async () =>
    jsonResponse({ error: { code: "CONFLICT", message: "Used" } }, 409),
  );
  await assert.rejects(
    used.deleteCompany(DOCUMENT_ID),
    (error) => error.status === 409,
  );
});

test("renaming a document validates the returned document and title", async () => {
  const bodies = [];
  const client = createApiClient(async (path, init) => {
    assert.equal(path, `/api/v1/documents/${DOCUMENT_ID}/title`);
    assert.equal(init.method, "PUT");
    bodies.push(JSON.parse(init.body));
    return jsonResponse({ document_id: DOCUMENT_ID, title: "Own name" });
  });
  await client.renameDocument(DOCUMENT_ID, "Own name");
  await client.renameDocument(DOCUMENT_ID, null);
  assert.deepEqual(bodies, [{ title: "Own name" }, { title: null }]);
  await assert.rejects(
    client.renameDocument(DOCUMENT_ID, "Another name"),
    ApiProtocolError,
  );
  await assert.rejects(client.renameDocument("x", "Own name"));
});

test("captureDocument sends the exact multipart API fields", async () => {
  let capturedPath;
  let capturedInit;
  const client = createApiClient(async (path, init) => {
    capturedPath = path;
    capturedInit = init;
    return jsonResponse(
      {
        document_id: DOCUMENT_ID,
        document_version_id: VERSION_ID,
        processing_run_id: PROCESSING_RUN_ID,
        processing_status_url: `/api/v1/processing-runs/${PROCESSING_RUN_ID}`,
        state: "CAPTURED",
      },
      202,
    );
  });
  const file = new File(["%PDF-1.7\n"], "earnings.pdf", {
    type: "application/pdf",
  });

  const result = await client.captureDocument({
    file,
    title: "FY2025 earnings",
    language: "en",
    documentType: "transcript",
    authorName: "Northstar Research",
    username: "@NorthstarIR",
    publishedAt: "2026-02-20T12:00:00Z",
  });

  assert.equal(capturedPath, "/api/v1/documents");
  assert.equal(capturedInit.method, "POST");
  assert.ok(capturedInit.body instanceof FormData);
  assert.equal(capturedInit.headers["x-research-request"], "1");
  assert.equal(capturedInit.headers["content-type"], undefined);
  assert.equal(capturedInit.body.get("file").name, "earnings.pdf");
  assert.equal(capturedInit.body.get("title"), "FY2025 earnings");
  assert.equal(capturedInit.body.get("language"), "en");
  assert.equal(capturedInit.body.get("document_type"), "transcript");
  assert.equal(capturedInit.body.get("author_name"), "Northstar Research");
  assert.equal(capturedInit.body.get("username"), "@NorthstarIR");
  assert.equal(capturedInit.body.get("published_at"), "2026-02-20T12:00:00Z");
  assert.equal(capturedInit.body.get("available_at"), null);
  assert.equal(result.processing_run_id, PROCESSING_RUN_ID);
});

test("capturePastedText sends the exact JSON API contract", async () => {
  let capturedPath;
  let capturedInit;
  const client = createApiClient(async (path, init) => {
    capturedPath = path;
    capturedInit = init;
    return jsonResponse(
      {
        document_id: DOCUMENT_ID,
        document_version_id: VERSION_ID,
        processing_run_id: PROCESSING_RUN_ID,
        processing_status_url: `/api/v1/processing-runs/${PROCESSING_RUN_ID}`,
        state: "CAPTURED",
      },
      202,
    );
  });

  const result = await client.capturePastedText({
    title: "Research note",
    language: "en",
    document_type: "transcript",
    published_at: "2026-02-20T12:00:00Z",
    text: "Revenue increased.",
  });

  assert.equal(capturedPath, "/api/v1/documents/text");
  assert.equal(capturedInit.method, "POST");
  assert.equal(capturedInit.headers["content-type"], "application/json");
  assert.equal(capturedInit.headers["x-research-request"], "1");
  assert.deepEqual(JSON.parse(capturedInit.body), {
    title: "Research note",
    language: "en",
    document_type: "transcript",
    published_at: "2026-02-20T12:00:00Z",
    text: "Revenue increased.",
  });
  assert.equal(result.processing_run_id, PROCESSING_RUN_ID);
});

test("API errors preserve only the safe public error contract", async () => {
  const client = createApiClient(async () =>
    jsonResponse(
      {
        error: {
          code: "NOT_FOUND",
          message: "evidence span was not found",
          request_id: RESEARCH_REQUEST_ID,
        },
      },
      404,
    ),
  );

  await assert.rejects(
    client.resolveEvidenceSpan(EVIDENCE_SPAN_ID),
    (error) => {
      assert.ok(error instanceof ApiRequestError);
      assert.equal(error.status, 404);
      assert.equal(error.code, "NOT_FOUND");
      assert.equal(error.message, "evidence span was not found");
      assert.equal(error.requestId, RESEARCH_REQUEST_ID);
      return true;
    },
  );
});

test("successful JSON responses still require the runtime contract", async () => {
  const client = createApiClient(async () =>
    jsonResponse({
      processing_run_id: PROCESSING_RUN_ID,
      state: "LEXICAL_READY",
    }),
  );

  await assert.rejects(
    client.getProcessingRun(`/api/v1/processing-runs/${PROCESSING_RUN_ID}`),
    ApiProtocolError,
  );
});

test("processing status accepts the complete M1 indexing lifecycle", async () => {
  for (const state of ["INDEXING", "SEARCHABLE"]) {
    const client = createApiClient(async () =>
      jsonResponse({
        processing_run_id: PROCESSING_RUN_ID,
        document_version_id: VERSION_ID,
        state,
        error_summary: null,
      }),
    );

    const result = await client.getProcessingRun(
      `/api/v1/processing-runs/${PROCESSING_RUN_ID}`,
    );

    assert.equal(result.state, state);
  }
});

test("research model options accept only the active runtime's allowlisted models", async () => {
  const options = {
    provider_enabled: true,
    query_decomposition_enabled: true,
    automatic_query_decomposition_enabled: true,
    generation_models: ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
    support_models: ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
  };
  let requestedPath;
  const client = createApiClient(async (path) => {
    requestedPath = path;
    return jsonResponse(options);
  });

  assert.deepEqual(await client.getResearchModelOptions(), options);
  assert.equal(requestedPath, "/api/v1/research-requests/models");

  const deterministicClient = createApiClient(async () =>
    jsonResponse({
      provider_enabled: false,
      generation_models: [],
      support_models: [],
    }),
  );
  assert.equal(
    (await deterministicClient.getResearchModelOptions()).provider_enabled,
    false,
  );
});

test("research model options reject unapproved or inconsistent values", async () => {
  for (const options of [
    {
      provider_enabled: false,
      automatic_query_decomposition_enabled: true,
      generation_models: [],
      support_models: [],
    },
    {
      provider_enabled: true,
      automatic_query_decomposition_enabled: "yes",
      generation_models: ["gpt-5.6-terra"],
      support_models: ["gpt-5.6-terra"],
    },
    {
      provider_enabled: false,
      query_decomposition_enabled: true,
      generation_models: [],
      support_models: [],
    },
    {
      provider_enabled: true,
      generation_models: ["unknown-model"],
      support_models: ["gpt-5.6-terra"],
    },
    {
      provider_enabled: true,
      generation_models: ["gpt-5.6-terra"],
      support_models: [],
    },
    {
      provider_enabled: false,
      generation_models: ["gpt-5.6-terra"],
      support_models: [],
    },
    {
      provider_enabled: true,
      generation_models: ["gpt-5.6-terra", "gpt-5.6-terra"],
      support_models: ["gpt-5.6-terra"],
    },
  ]) {
    const client = createApiClient(async () => jsonResponse(options));
    await assert.rejects(client.getResearchModelOptions(), ApiProtocolError);
  }
});

test("evidence spans accept PDF-page, image and text-passage locators", async () => {
  const locators = [
    { kind: "PDF_PAGE", page: 2 },
    { kind: "PDF_IMAGE_REGION", page: 2 },
    { kind: "TEXT_PASSAGE", start_character: 11, end_character: 29 },
  ];

  for (const locator of locators) {
    const client = createApiClient(async () =>
      jsonResponse({
        evidence_span_id: EVIDENCE_SPAN_ID,
        document_id: DOCUMENT_ID,
        document_version_id: VERSION_ID,
        document_title: "Synthetic FY2025 earnings",
        published_at: "2026-02-18T00:00:00Z",
        start_character: 0,
        end_character: 18,
        exact_text: "Revenue increased.",
        text_sha256: "a".repeat(64),
        locator,
        viewer_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original`,
      }),
    );

    const result = await client.resolveEvidenceSpan(EVIDENCE_SPAN_ID);

    assert.deepEqual(result.locator, locator);
    assert.equal(result.document_title, "Synthetic FY2025 earnings");
    assert.equal(result.published_at, "2026-02-18T00:00:00Z");
  }
});

test("evidence spans validate citation metadata and allow an unknown publication date", async () => {
  const source = {
    evidence_span_id: EVIDENCE_SPAN_ID,
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    document_title: "Synthetic FY2025 earnings",
    published_at: "2026-02-18T00:00:00Z",
    start_character: 0,
    end_character: 18,
    exact_text: "Revenue increased.",
    text_sha256: "a".repeat(64),
    locator: { kind: "PDF_PAGE", page: 2 },
    viewer_url: `/sources/${EVIDENCE_SPAN_ID}`,
  };

  for (const invalid of [
    { document_title: undefined },
    { document_title: "   " },
    { document_title: "a".repeat(301) },
    { published_at: "not-a-date" },
    { published_at: "2026-02-18T00:00:00" },
  ]) {
    const client = createApiClient(async () =>
      jsonResponse({ ...source, ...invalid }),
    );
    await assert.rejects(
      client.resolveEvidenceSpan(EVIDENCE_SPAN_ID),
      ApiProtocolError,
    );
  }

  for (const published_at of [null, undefined]) {
    const client = createApiClient(async () =>
      jsonResponse({ ...source, published_at }),
    );
    const result = await client.resolveEvidenceSpan(EVIDENCE_SPAN_ID);
    assert.equal(result.published_at, published_at);
    assert.equal(result.document_title, source.document_title);
  }
});

test("evidence spans reject unknown source locator kinds", async () => {
  const client = createApiClient(async () =>
    jsonResponse({
      evidence_span_id: EVIDENCE_SPAN_ID,
      document_id: DOCUMENT_ID,
      document_version_id: VERSION_ID,
      document_title: "Synthetic FY2025 earnings",
      published_at: null,
      start_character: 0,
      end_character: 18,
      exact_text: "Revenue increased.",
      text_sha256: "a".repeat(64),
      locator: { kind: "WEB_URL", url: "https://example.com" },
      viewer_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original`,
    }),
  );

  await assert.rejects(
    client.resolveEvidenceSpan(EVIDENCE_SPAN_ID),
    ApiProtocolError,
  );
});

test("openOriginal loads only the two supported immutable source types", async () => {
  const requestedPaths = [];
  const client = createApiClient(async (path) => {
    requestedPaths.push(path);
    if (requestedPaths.length === 1) {
      return new Response(
        new Blob(["%PDF-1.7\n"], { type: "application/pdf" }),
        {
          headers: { "content-type": "application/pdf" },
        },
      );
    }
    return new Response("Revenue increased.\n", {
      headers: { "content-type": "text/plain; charset=utf-8" },
    });
  });

  const pdf = await client.openOriginal(DOCUMENT_ID, VERSION_ID);
  const text = await client.openOriginal(DOCUMENT_ID, VERSION_ID);

  assert.equal(pdf.kind, "PDF");
  assert.equal(pdf.content.size, 9);
  assert.deepEqual(text, { kind: "TEXT", content: "Revenue increased.\n" });
  assert.deepEqual(requestedPaths, [
    `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original`,
    `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original`,
  ]);
});

test("openOriginal rejects unsafe identifiers and unsupported content", async () => {
  let fetchCalls = 0;
  const invalidIdentifierClient = createApiClient(async () => {
    fetchCalls += 1;
    return new Response();
  });

  await assert.rejects(
    invalidIdentifierClient.openOriginal("../documents", VERSION_ID),
    ApiProtocolError,
  );
  assert.equal(fetchCalls, 0);

  const emptyPdfClient = createApiClient(
    async () =>
      new Response(new Blob([], { type: "application/pdf" }), {
        headers: { "content-type": "application/pdf" },
      }),
  );
  await assert.rejects(
    emptyPdfClient.openOriginal(DOCUMENT_ID, VERSION_ID),
    ApiProtocolError,
  );

  const htmlClient = createApiClient(
    async () =>
      new Response("<p>not an original</p>", {
        headers: { "content-type": "text/html" },
      }),
  );
  await assert.rejects(
    htmlClient.openOriginal(DOCUMENT_ID, VERSION_ID),
    ApiProtocolError,
  );
});

test("streamResearch decodes validated events split across network chunks", async () => {
  const frames = [
    {
      event: "research.progress",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      stage: "EMBEDDING_QUESTION",
    },
    {
      event: "research.progress",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      stage: "SEARCHING_SOURCES",
    },
    {
      event: "answer.statement",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      statement_id: STATEMENT_ID,
      order: 0,
      text: "Revenue increased.",
    },
    {
      event: "answer.citation",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      statement_id: STATEMENT_ID,
      evidence_span_id: EVIDENCE_SPAN_ID,
      relationship: "SUPPORTS",
      display_order: 0,
      retrieval_rank: 8,
    },
    {
      event: "answer.completed",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      coverage: "COMPLETE",
      provider_usage: {
        generation_model: "gpt-6.2-sol",
        input_tokens: 120,
        output_tokens: 0,
        estimated_cost_micro_usd: 0,
        conservative_cost_micro_usd: 0,
        unknown_usage_attempts: 0,
      },
    },
  ].map((event) => `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`);
  const wirePayload = `: keep-alive\n\n${frames.join("")}`.replaceAll(
    "\n",
    "\r\n",
  );
  const encoded = new TextEncoder().encode(wirePayload);
  const splitAt = wirePayload.indexOf("\r\n") + 1;
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(encoded.slice(0, splitAt));
      controller.enqueue(encoded.slice(splitAt));
      controller.close();
    },
  });
  const client = createApiClient(
    async () =>
      new Response(body, {
        status: 200,
        headers: { "content-type": "text/event-stream" },
      }),
  );

  const events = [];
  for await (const event of client.streamResearch({
    question: "What changed?",
  })) {
    events.push(event);
  }

  assert.deepEqual(
    events.map((event) => event.event),
    [
      "research.progress",
      "research.progress",
      "answer.statement",
      "answer.citation",
      "answer.completed",
    ],
  );
  assert.equal(events[3].evidence_span_id, EVIDENCE_SPAN_ID);
  assert.equal(events[3].retrieval_rank, 8);
  assert.equal(events[4].provider_usage.output_tokens, 0);
  assert.equal(events[4].provider_usage.estimated_cost_micro_usd, 0);
});

test("streamResearch rejects invalid provider usage amounts", async () => {
  const event = {
    event: "answer.completed",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    coverage: "COMPLETE",
    provider_usage: {
      generation_model: "gpt-6.2-sol",
      input_tokens: 120,
      output_tokens: 10,
      estimated_cost_micro_usd: Number.MAX_SAFE_INTEGER + 1,
      conservative_cost_micro_usd: 0,
      unknown_usage_attempts: 0,
    },
  };
  const client = createApiClient(
    async () =>
      new Response(
        `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
        {
          headers: { "content-type": "text/event-stream" },
        },
      ),
  );
  await assert.rejects(collectResearch(client), ApiProtocolError);
});

test("spelling suggestions bind safe code-point edits to the exact submitted text", async () => {
  const question = "📈 revnue in Q3";
  const edits = [{ start: 2, end: 8, replacement: "revenue" }];
  const clientFor = (responseEdits) =>
    createApiClient(async (path, init) => {
      assert.equal(path, "/api/v1/research-requests/spelling-suggestion");
      assert.equal(init.method, "POST");
      assert.deepEqual(JSON.parse(init.body), { question });
      return Response.json({ edits: responseEdits });
    });

  assert.deepEqual(await clientFor(edits).suggestQuestionSpelling(question), {
    edits,
  });
  for (const invalid of [
    [{ start: 1, end: 8, replacement: "revenue" }],
    [{ start: 12, end: 14, replacement: "Q" }],
    [edits[0], edits[0]],
    [{ ...edits[0], replacement: "revenue not" }],
  ]) {
    await assert.rejects(
      clientFor(invalid).suggestQuestionSpelling(question),
      ApiProtocolError,
    );
  }
});

test("streamResearch sends independently selected answer and support models", async () => {
  let requestPath;
  let requestBody;
  const client = createApiClient(async (path, init) => {
    requestPath = path;
    requestBody = JSON.parse(init.body);
    return new Response("", {
      status: 200,
      headers: { "content-type": "text/event-stream" },
    });
  });

  for await (const event of client.streamResearch({
    question: "What changed?",
    decompose_query: true,
    generation_model: "gpt-6-luna",
    support_model: "gpt-5.6-terra",
    context: { document_ids: [DOCUMENT_ID], temporal_mode: "CURRENT" },
  })) {
    assert.fail(`the empty test stream emitted ${event.event}`);
  }

  assert.equal(requestPath, "/api/v1/research-requests");
  assert.deepEqual(requestBody, {
    question: "What changed?",
    decompose_query: true,
    generation_model: "gpt-6-luna",
    support_model: "gpt-5.6-terra",
    context: { document_ids: [DOCUMENT_ID], temporal_mode: "CURRENT" },
  });
});

test(
  "streamResearch yields progress before the response stream closes",
  { timeout: 2_000 },
  async () => {
    const progress = {
      event: "research.progress",
      schema_version: "1.0",
      research_request_id: RESEARCH_REQUEST_ID,
      stage: "EMBEDDING_QUESTION",
    };
    let closeStream;
    const streamClosed = new Promise((resolve) => {
      closeStream = resolve;
    });
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            `event: research.progress\ndata: ${JSON.stringify(progress)}\n\n`,
          ),
        );
        void streamClosed.then(() => controller.close());
      },
    });
    const client = createApiClient(
      async () =>
        new Response(body, {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        }),
    );
    const events = client.streamResearch({ question: "What changed?" });

    try {
      const first = await events.next();
      assert.equal(first.done, false);
      assert.deepEqual(first.value, progress);
    } finally {
      closeStream();
      await events.return();
    }
  },
);

test("streamResearch rejects an unknown progress stage", async () => {
  const frame = {
    event: "research.progress",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    stage: "UNTRUSTED_STAGE",
  };
  const client = createApiClient(
    async () =>
      new Response(
        `event: research.progress\ndata: ${JSON.stringify(frame)}\n\n`,
        {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        },
      ),
  );

  await assert.rejects(collectResearch(client), ApiProtocolError);
});

test("streamResearch accepts the safe provider-unavailable terminal event", async () => {
  const failure = {
    event: "research.failed",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    error: {
      code: "PROVIDER_UNAVAILABLE",
      message: "research provider is unavailable",
      request_id: RESEARCH_REQUEST_ID,
    },
    retriable: true,
  };
  const body = `event: research.failed\ndata: ${JSON.stringify(failure)}\n\n`;
  const client = createApiClient(
    async () =>
      new Response(body, {
        status: 200,
        headers: { "content-type": "text/event-stream" },
      }),
  );

  const events = [];
  for await (const event of client.streamResearch({
    question: "What changed?",
  })) {
    events.push(event);
  }

  assert.deepEqual(events, [failure]);
});

test("streamResearch accepts a bounded context-limit failure without treating it as a provider outage", async () => {
  const failure = {
    event: "research.failed",
    schema_version: "1.0",
    research_request_id: RESEARCH_REQUEST_ID,
    error: {
      code: "RESEARCH_CONTEXT_LIMIT",
      message:
        "Retrieved sources exceed the current research limits. Try a more focused question or select a single document.",
      request_id: RESEARCH_REQUEST_ID,
    },
    retriable: false,
  };
  const client = createApiClient(
    async () =>
      new Response(
        `event: research.failed\ndata: ${JSON.stringify(failure)}\n\n`,
        {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        },
      ),
  );

  assert.deepEqual(await collectResearch(client), [failure]);
});

test("unstructured research proxy failures explain the HTTP error without exposing the body", async () => {
  const client = createApiClient(
    async () =>
      new Response("private provider detail", {
        status: 500,
        headers: { "x-request-id": RESEARCH_REQUEST_ID },
      }),
  );

  await assert.rejects(collectResearch(client), (error) => {
    assert.ok(error instanceof ApiRequestError);
    assert.equal(error.status, 500);
    assert.equal(error.requestId, RESEARCH_REQUEST_ID);
    assert.match(error.message, /HTTP 500/);
    assert.match(error.message, /may have timed out/);
    assert.match(error.message, /another provider charge/);
    assert.doesNotMatch(error.message, /private provider detail/);
    return true;
  });
});

test("unknown research error codes never expose an untrusted response message", async () => {
  const client = createApiClient(async () =>
    jsonResponse(
      { error: { code: "UNKNOWN", message: "private provider detail" } },
      502,
    ),
  );

  await assert.rejects(collectResearch(client), (error) => {
    assert.ok(error instanceof ApiRequestError);
    assert.equal(error.code, undefined);
    assert.match(error.message, /HTTP 502/);
    assert.doesNotMatch(error.message, /private provider detail/);
    return true;
  });
});

test("research connection failures have a safe explanation", async () => {
  const client = createApiClient(async () => {
    throw new Error("private network detail");
  });

  await assert.rejects(collectResearch(client), (error) => {
    assert.ok(error instanceof ApiTransportError);
    assert.match(error.message, /connection to the research API failed/);
    assert.doesNotMatch(error.message, /private network detail/);
    return true;
  });
});

test("interrupted research streams have a safe explanation", async () => {
  const client = createApiClient(
    async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.error(new Error("private stream detail"));
          },
        }),
        { status: 200, headers: { "content-type": "text/event-stream" } },
      ),
  );

  await assert.rejects(collectResearch(client), (error) => {
    assert.ok(error instanceof ApiTransportError);
    assert.match(error.message, /closed before the answer finished/);
    assert.doesNotMatch(error.message, /private stream detail/);
    return true;
  });
});

test("local API paths allow protected viewer fragments and reject external targets", () => {
  const viewerPath = `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original#page=2`;

  assert.equal(requireLocalApiPath(viewerPath), viewerPath);
  assert.throws(
    () => requireLocalApiPath("https://example.com/api/v1/documents"),
    ApiProtocolError,
  );
  assert.throws(
    () => requireLocalApiPath("//example.com/api/v1/documents"),
    ApiProtocolError,
  );
  assert.throws(
    () => requireLocalApiPath("/api/v1\\documents"),
    ApiProtocolError,
  );
  assert.throws(() => requireLocalApiPath("/not-the-api"), ApiProtocolError);
});

test("local source paths require exactly one opaque evidence identifier", () => {
  const sourcePath = `/sources/${EVIDENCE_SPAN_ID}`;

  assert.equal(requireLocalSourcePath(sourcePath), sourcePath);
  for (const unsafePath of [
    `https://example.com${sourcePath}`,
    `//example.com${sourcePath}`,
    `${sourcePath}?download=true`,
    `${sourcePath}#page=2`,
    "/sources/not-a-uuid",
    `${sourcePath}/../${STATEMENT_ID}`,
    `/sources\\${EVIDENCE_SPAN_ID}`,
  ]) {
    assert.throws(() => requireLocalSourcePath(unsafePath), ApiProtocolError);
  }
});

function mockDeadline(t, expectedMs) {
  const deadline = new AbortController();
  t.mock.method(AbortSignal, "timeout", (milliseconds) => {
    assert.equal(milliseconds, expectedMs);
    return deadline.signal;
  });
  return () => deadline.abort(new DOMException("deadline", "TimeoutError"));
}

function stalledFetch(_path, { signal }) {
  return new Promise((_, reject) => {
    signal.throwIfAborted();
    signal.addEventListener("abort", () => reject(signal.reason), {
      once: true,
    });
  });
}

test("a stalled model request times out without cancelling its caller", async (t) => {
  const expire = mockDeadline(t, 30_000);
  const caller = new AbortController();
  const pending = createApiClient(stalledFetch).getResearchModelOptions(
    caller.signal,
  );
  expire();
  await assert.rejects(pending, ApiTransportError);
  assert.equal(caller.signal.aborted, false);
});

test("explicit cancellation preserves the caller's reason", async () => {
  const caller = new AbortController();
  const pending = createApiClient(stalledFetch).listDocuments(
    undefined,
    caller.signal,
  );
  caller.abort();
  await assert.rejects(pending, (error) => error === caller.signal.reason);
});

test("the status deadline covers a stalled JSON body after headers", async (t) => {
  const expire = mockDeadline(t, 30_000);
  const client = createApiClient(async (path, init) => ({
    ok: true,
    json() {
      const reading = stalledFetch(path, init);
      expire();
      return reading;
    },
  }));
  await assert.rejects(
    client.getProcessingRun(`/api/v1/processing-runs/${PROCESSING_RUN_ID}`),
    ApiTransportError,
  );
});

test("an upload timeout warns about uncertain acceptance and never resubmits", async (t) => {
  const expire = mockDeadline(t, 120_000);
  const fetch = t.mock.fn(stalledFetch);
  const pending = createApiClient(fetch).capturePastedText({
    text: "Synthetic text",
  });
  expire();
  await assert.rejects(pending, /may have been saved/);
  assert.equal(fetch.mock.callCount(), 1);
});

test("the download deadline covers an incomplete original", async (t) => {
  const expire = mockDeadline(t, 120_000);
  const client = createApiClient(async (path, init) => ({
    ok: true,
    headers: new Headers({ "content-type": "application/pdf" }),
    blob() {
      const reading = stalledFetch(path, init);
      expire();
      return reading;
    },
  }));
  await assert.rejects(
    client.openOriginal(DOCUMENT_ID, VERSION_ID),
    ApiTransportError,
  );
});

test("a paid archive search timeout warns before retry", async (t) => {
  const expire = mockDeadline(t, 120_000);
  const pending = createApiClient(stalledFetch).searchArchive({
    query: "Revenue",
    mode: "hybrid",
  });
  expire();
  await assert.rejects(pending, /another provider charge/);
});

test("research keep-alives reset the idle deadline without emitting events", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let stream;
  let signal;
  const client = createApiClient(async (_, init) => {
    signal = init.signal;
    return new Response(
      new ReadableStream({
        start(controller) {
          stream = controller;
          signal.addEventListener("abort", () =>
            controller.error(signal.reason),
          );
        },
      }),
    );
  });
  const pending = collectResearch(client);
  await new Promise(setImmediate);
  t.mock.timers.tick(100_000);
  stream.enqueue(new TextEncoder().encode(": keep-alive\n\n"));
  await new Promise(setImmediate);
  t.mock.timers.tick(119_999);
  assert.equal(signal.aborted, false);
  t.mock.timers.tick(1);
  await assert.rejects(pending, /timed out.*another provider charge/);
});

test("research has an overall deadline even if the server never sends headers", async (t) => {
  const expire = mockDeadline(t, 600_000);
  const pending = collectResearch(createApiClient(stalledFetch));
  expire();
  await assert.rejects(pending, /timed out.*another provider charge/);
});

test("processing recovery validates version, failed attempt and receipt before retrying", async () => {
  const request = { processing_run_id: PROCESSING_RUN_ID, attempt: 1 };
  const failed = {
    document_version_id: VERSION_ID,
    processing_run_id: PROCESSING_RUN_ID,
    state: "FAILED",
    error_summary: "Embedding authentication failed.",
    retry: request,
  };
  const accepted = {
    ...failed,
    state: "INDEXING",
    error_summary: null,
    retry: null,
  };
  const calls = [];
  let reply = failed;
  const client = createApiClient(async (path, init) => {
    assert.equal(
      path,
      `/api/v1/processing-runs/by-version/${VERSION_ID}/retry`,
    );
    calls.push(init);
    return jsonResponse(reply, init.method === "POST" ? 202 : 200);
  });
  assert.deepEqual(await client.processingRecovery(VERSION_ID, null), failed);
  assert.equal(calls[0].body, undefined);
  await assert.rejects(
    client.processingRecovery(VERSION_ID, { ...request, attempt: 0 }),
    ApiProtocolError,
  );
  await assert.rejects(
    client.processingRecovery("../secret", null),
    ApiProtocolError,
  );
  assert.equal(calls.length, 1);
  reply = accepted;
  await client.processingRecovery(VERSION_ID, request);
  assert.deepEqual(JSON.parse(calls[1].body), request);
  assert.equal(calls[1].headers["x-research-request"], "1");
  for (const invalid of [
    { ...failed, document_version_id: DOCUMENT_ID },
    { ...failed, retry: { ...request, processing_run_id: DOCUMENT_ID } },
    { ...failed, retry: { ...request, attempt: 3 } },
    { ...failed, state: "SEARCHABLE", error_summary: null },
  ]) {
    reply = invalid;
    await assert.rejects(
      client.processingRecovery(VERSION_ID, null),
      ApiProtocolError,
    );
  }
  const reparse = { ...request, action: "reparse_html" };
  reply = accepted;
  await assert.rejects(
    client.processingRecovery(VERSION_ID, reparse),
    ApiProtocolError,
  );
  reply = { ...accepted, state: "CAPTURED" };
  await assert.rejects(
    client.processingRecovery(VERSION_ID, reparse),
    ApiProtocolError,
  );
  reply = { ...reply, processing_run_id: DOCUMENT_ID };
  await client.processingRecovery(VERSION_ID, reparse);
  assert.deepEqual(JSON.parse(calls.at(-1).body), reparse);
  await assert.rejects(
    client.processingRecovery(VERSION_ID, request),
    ApiProtocolError,
  );
  reply = { ...failed, retry: { ...request, action: "download" } };
  await assert.rejects(
    client.processingRecovery(VERSION_ID, null),
    ApiProtocolError,
  );
  reply = { ...accepted, processing_run_id: DOCUMENT_ID };
  await assert.rejects(
    client.processingRecovery(VERSION_ID, request),
    ApiProtocolError,
  );
});

test("PDF cost preview only accepts a free read for the requested version and active run", async () => {
  const view = {
    document_version_id: VERSION_ID,
    active_run_id: PROCESSING_RUN_ID,
    current_chunks: 40,
    can_submit: false,
    pending_run_id: null,
    projected_chunks: 20,
    embedding_bytes: 48001,
    batches: 2,
    preview_config: "shared-report-2000-64-preview-v2",
    preview_chunker: "shared-blocks-preview-v2",
    embedding_config_version: "embedding-v1",
    single_pass_micro_usd: 961,
    with_retries_micro_usd: 1922,
    remaining_micro_usd: 0,
    preview_cost_micro_usd: 0,
  };
  let reply = view;
  const client = createApiClient(async (path, init) => {
    assert.equal(
      path,
      `/api/v1/processing-runs/by-version/${VERSION_ID}/pdf-layout-preview?expected_run=${PROCESSING_RUN_ID}`,
    );
    assert.equal(init.method ?? "GET", "GET");
    assert.equal(init.body, undefined);
    return jsonResponse(reply);
  });
  const preview = () => client.previewPdfLayout(VERSION_ID, PROCESSING_RUN_ID);
  assert.deepEqual(await preview(), view);
  for (const changes of [
    { active_run_id: DOCUMENT_ID },
    { document_version_id: DOCUMENT_ID },
    { batches: 0 },
    { projected_chunks: 41 },
    { can_submit: true },
    { pending_run_id: PROCESSING_RUN_ID },
    { preview_cost_micro_usd: 1 },
    { remaining_micro_usd: -1 },
    { with_retries_micro_usd: 960 },
    { single_pass_micro_usd: 1.5 },
  ]) {
    reply = { ...view, ...changes };
    await assert.rejects(preview(), ApiProtocolError);
  }
  // Only a PDF that is read again has an unknown number of new chunks.
  const reread = { ...view, action: "reread", projected_chunks: null };
  reply = reread;
  assert.deepEqual(await preview(), reread);
  for (const changes of [
    { projected_chunks: 20 },
    { batches: 0 },
    { action: "layout" },
  ]) {
    reply = { ...reread, ...changes };
    await assert.rejects(preview(), ApiProtocolError);
  }
  await assert.rejects(
    client.previewPdfLayout(VERSION_ID, "../run"),
    ApiProtocolError,
  );
});

test("PDF batch totals, source runs and progress stay bound to the reviewed documents", async () => {
  const targets = [
    { document_version_id: VERSION_ID, expected_run: PROCESSING_RUN_ID },
  ];
  const item = {
    document_version_id: VERSION_ID,
    active_run_id: PROCESSING_RUN_ID,
    action: "embedding",
    current_chunks: 2,
    projected_chunks: 2,
    can_submit: true,
    pending_run_id: null,
    batches: 1,
    embedding_bytes: 200,
    preview_config: "report",
    preview_chunker: "shared",
    embedding_config_version: "embedding-v1",
    dense_index_config_version: "dense-v1",
    single_pass_micro_usd: 4,
    with_retries_micro_usd: 8,
    remaining_micro_usd: 10,
    preview_cost_micro_usd: 0,
  };
  const quote = {
    items: [item],
    quote_digest: "a".repeat(64),
    single_pass_micro_usd: 4,
    with_retries_micro_usd: 8,
    remaining_micro_usd: 10,
    can_submit: true,
  };
  let reply = quote;
  let calls = 0;
  const api = createApiClient(async () => {
    calls++;
    return jsonResponse(reply);
  }).pdfBatches;
  for (const invalid of [[], [...targets, ...targets]])
    await assert.rejects(api.preview(invalid), ApiProtocolError);
  await assert.rejects(
    api.confirm(targets, { ...quote, with_retries_micro_usd: 1 }, DOCUMENT_ID),
    ApiProtocolError,
  );
  assert.equal(calls, 0);
  reply = {
    ...quote,
    items: [{ ...item, action: "reread", projected_chunks: null }],
  };
  assert.deepEqual(await api.preview(targets), reply);
  reply = quote;
  assert.deepEqual(await api.preview(targets), quote);
  for (const changes of [
    { items: [{ ...item, projected_chunks: 1 }] },
    { items: [{ ...item, active_run_id: DOCUMENT_ID }] },
    { single_pass_micro_usd: 3 },
    { remaining_micro_usd: 5 },
    { quote_digest: "" },
  ]) {
    reply = { ...quote, ...changes };
    await assert.rejects(api.preview(targets), ApiProtocolError);
  }
  const row = {
    document_version_id: VERSION_ID,
    processing_run_id: STATEMENT_ID,
    state: "INDEXING",
  };
  const progress = { request_id: DOCUMENT_ID, items: [row] };
  reply = progress;
  assert.deepEqual(await api.confirm(targets, quote, DOCUMENT_ID), progress);
  for (const changes of [
    { items: [] },
    { request_id: RESEARCH_REQUEST_ID },
    { items: [{ ...row, processing_run_id: RESEARCH_REQUEST_ID }] },
    { items: [{ ...row, document_version_id: DOCUMENT_ID }] },
  ]) {
    reply = { ...progress, ...changes };
    await assert.rejects(
      api.status(targets, DOCUMENT_ID, progress),
      ApiProtocolError,
    );
  }
});
