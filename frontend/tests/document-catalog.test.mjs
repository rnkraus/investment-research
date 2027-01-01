import assert from "node:assert/strict";
import test from "node:test";

import {
  ApiProtocolError,
  ApiRequestError,
  createApiClient,
} from "../src/lib/api/client.ts";
import {
  EMPTY_DOCUMENT_SELECTION,
  getResearchDocumentIds,
  getDeletionDocumentIds,
  resetDocumentSelection,
  toggleDocumentSelection,
  catalogSelection,
  documentGroupState,
  setDocumentGroupSelected,
} from "../src/features/archive/document-selection.ts";

import { documentDates } from "../src/features/archive/document-dates.ts";
import { groupCatalogDocuments } from "../src/features/archive/document-groups.ts";
import {
  archiveScopeReducer as reduceScope,
  archiveScopeView as view,
  initialArchiveScope as initialScope,
  scopeForImportRefresh,
} from "../src/features/archive/archive-scope.ts";
import {
  selectionFilters,
  restoredAttributions,
} from "../src/features/archive/archive-filters.ts";

const DOCUMENT_ID = "10000000-0000-4000-8000-000000000001";
const VERSION_ID = "10000000-0000-4000-8000-000000000002";
const RUN_ID = "10000000-0000-4000-8000-000000000003";
const CREATED_AT = "2026-10-11T09:15:00.123456Z";

test("archive search posts filters privately and validates all result groups", async () => {
  const input = { query: '"capacity expansion"', published_from: "2026-10-01" };
  const hit = {
    chunk_id: RUN_ID,
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    title: "Synthetic report",
    published_at: CREATED_AT,
    source_locator_kind: "PDF_PAGE",
    page_number: 2,
    passage: "Capacity expansion remained on track.",
  };
  const company = {
    company_id: "10000000-0000-4000-8000-000000000004",
    name: "Synthetic Grid",
    ticker: "SGRD",
    created_at: CREATED_AT,
  };
  const document = {
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    title: "Synthetic report",
    published_at: CREATED_AT,
  };
  const payload = {
    companies: [company],
    documents: [document],
    items: [hit],
    has_more: false,
  };
  const client = createApiClient(async (url, options) => {
    assert.equal(url, "/api/v1/archive-search");
    assert.equal(options.method, "POST");
    assert.equal(options.cache, "no-store");
    assert.deepEqual(JSON.parse(options.body), input);
    return new Response(JSON.stringify(payload));
  });
  assert.deepEqual(await client.searchArchive(input), payload);
  hit.source_locator_kind = "HTML_BLOCK";
  await assert.rejects(client.searchArchive(input), ApiProtocolError);
  hit.page_number = null;
  document.original_available = false;
  assert.deepEqual(await client.searchArchive(input), payload);
  document.original_available = "false";
  await assert.rejects(client.searchArchive(input), ApiProtocolError);
  delete document.original_available;
  hit.source_locator_kind = "PDF_PAGE";
  hit.page_number = 0;
  await assert.rejects(client.searchArchive(input), ApiProtocolError);
  hit.page_number = 2;
  document.document_version_id = "invalid";
  await assert.rejects(client.searchArchive(input), ApiProtocolError);
  document.document_version_id = VERSION_ID;
  company.company_id = "invalid";
  await assert.rejects(client.searchArchive(input), ApiProtocolError);
});

test("archive search accepts pages found in images only with a page and a text", async () => {
  const page = {
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    title: "Synthetic slides",
    published_at: null,
    page_number: 7,
    excerpt: "Gross margin | 41.2% | [?]",
  };
  const search = async (image_pages) => {
    const payload = {
      companies: [],
      documents: [],
      items: [],
      has_more: false,
      image_pages,
    };
    const client = createApiClient(
      async () => new Response(JSON.stringify(payload)),
    );
    return (await client.searchArchive({ query: "margin" })).image_pages;
  };

  assert.deepEqual(await search([page]), [page]);
  for (const wrong of [
    "text",
    [{ ...page, page_number: 0 }],
    [{ ...page, page_number: null }],
    [{ ...page, excerpt: "" }],
    [{ ...page, document_id: "invalid" }],
    Array(11).fill(page),
  ]) {
    await assert.rejects(search(wrong), ApiProtocolError);
  }
});

function entry(overrides = {}) {
  return {
    document_id: DOCUMENT_ID,
    document_version_id: VERSION_ID,
    title: "Saved synthetic source",
    language: "en",
    document_type: "earnings_brief",
    media_type: "application/pdf",
    byte_size: 1024,
    created_at: CREATED_AT,
    captured_at: CREATED_AT,
    published_at: null,
    available_at: null,
    processing: {
      processing_run_id: RUN_ID,
      document_version_id: VERSION_ID,
      state: "SEARCHABLE",
      error_summary: null,
    },
    original_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${VERSION_ID}/original`,
    ...overrides,
  };
}

test("company groups retain distinct issuers and show shared documents once per group", () => {
  const full = {
    company_id: RUN_ID,
    name: "ADVANCED MICRO DEVICES, INC.",
    ticker: "AMD",
  };
  const short = { company_id: VERSION_ID, name: "AMD", ticker: null };
  const shared = entry({ companies: [short, full] });
  const [group] = groupCatalogDocuments([shared]);
  assert.equal(group.label, "Advanced Micro Devices (AMD)");
  assert.equal(group.name, "Advanced Micro Devices");
  assert.equal(group.ticker, "AMD");
  assert.deepEqual(group.documents, [shared]);
  assert.deepEqual([...group.companyIds], [VERSION_ID, RUN_ID]);
  const other = {
    company_id: DOCUMENT_ID,
    name: "Another COMPANY Corp.",
    ticker: "AMD",
  };
  const groups = groupCatalogDocuments([
    shared,
    entry({ document_id: RUN_ID, companies: [other] }),
  ]);
  assert.equal(groups.length, 3);
  assert.ok(groups.some((item) => item.label === "Another Company (AMD)"));
  const multi = groupCatalogDocuments([
    entry({ companies: [full, { ...other, ticker: "OTHER" }] }),
  ]);
  assert.deepEqual(
    multi.map((item) => item.ticker),
    ["AMD", "OTHER"],
  );
  const [plain] = groupCatalogDocuments([
    entry({ companies: [{ ...short, name: "INC Research Ltd." }] }),
  ]);
  assert.equal(plain.label, "Inc Research Ltd.");
  assert.equal(plain.name, "Inc Research Ltd.");
  assert.equal(plain.ticker, null);
});

test("company labels preserve the recorded Limited or Ltd suffix and ticker casing", () => {
  for (const suffix of [" Limited", " Ltd", " Ltd.", ", LTD."]) {
    const company = {
      company_id: RUN_ID,
      name: "QRNX" + suffix,
      ticker: "QRNX",
    };
    const [group] = groupCatalogDocuments([entry({ companies: [company] })]);
    assert.equal(group.name, company.name);
    assert.equal(group.label, company.name + " (QRNX)");
    assert.equal(group.ticker, "QRNX");
  }
});

function clientWithPage(page) {
  return createApiClient(
    async () =>
      new Response(JSON.stringify(page), {
        headers: { "content-type": "application/json" },
      }),
  );
}

test("SEC dates keep the filing day, convert acceptance to Eastern time and preserve capture", async () => {
  const sec_dates = {
    filing_date: "2026-11-05",
    acceptance_datetime: "2026-11-05T21:32:00Z",
  };
  const pdf = entry({ sec_dates, captured_at: "2026-12-22T13:05:00Z" });
  const page = { items: [pdf] };
  assert.deepEqual(await clientWithPage(page).listDocuments(), page);
  assert.deepEqual(documentDates(pdf), [
    { label: "Filed with SEC", value: "2026-11-05" },
    { label: "Accepted by SEC", value: "2026-11-05 16:32 ET" },
    { label: "Captured", value: "2026-12-22" },
  ]);
  const summer = entry({
    sec_dates: {
      filing_date: "2026-07-07",
      acceptance_datetime: "2026-07-07T01:10:00Z",
    },
    published_at: "2026-07-06T21:30:00Z",
    available_at: "2026-07-06T21:31:00Z",
  });
  assert.deepEqual(
    documentDates(summer).map(({ value }) => value),
    [
      "2026-07-07",
      "2026-07-06 21:10 ET",
      "2026-10-11",
      "2026-07-06",
      "2026-07-06",
    ],
  );
  assert.deepEqual(
    documentDates(
      entry({ sec_dates: { ...sec_dates, acceptance_datetime: null } }),
    ).map(({ label }) => label),
    ["Filed with SEC", "Captured"],
  );
  assert.deepEqual(
    documentDates(entry({ media_type: "text/html", original_url: null })),
    [{ label: "Captured", value: "2026-10-11" }],
  );
  assert.deepEqual(
    documentDates(entry()).map(({ label }) => label),
    ["Published", "Captured", "Available"],
  );
  for (const invalid of [
    entry({ media_type: "text/plain", sec_dates }),
    entry({ sec_dates: { ...sec_dates, filing_date: "2026-02-30" } }),
    entry({
      sec_dates: { ...sec_dates, acceptance_datetime: "2026-11-05T16:32:00" },
    }),
    entry({ sec_dates: {} }),
  ]) {
    await assert.rejects(
      clientWithPage({ items: [invalid] }).listDocuments(),
      ApiProtocolError,
    );
  }
});

test("HTML metadata requires a null original link and a typed filter capability", async () => {
  const html = entry({
    media_type: "text/html",
    original_url: null,
    sec_title: "Q3 2026 Results",
  });
  const page = { items: [html], html_filter_enabled: true };
  assert.deepEqual(await clientWithPage(page).listDocuments(), page);
  for (const invalid of [
    { ...page, html_filter_enabled: "false" },
    { items: [{ ...html, html_chat_enabled: "true" }] },
    { items: [entry({ html_chat_enabled: true })] },
    { items: [entry({ sec_sidebar_title: 1 })] },
    { items: [entry({ media_type: "text/plain", sec_sidebar_title: "10-K" })] },
    { items: [{ ...html, sec_title: "" }] },
    { items: [{ ...html, sec_title: "x".repeat(251) }] },
    { items: [entry({ media_type: "text/plain", sec_title: "Results" })] },
    { items: [{ ...html, original_url: undefined }] },
    { items: [{ ...html, original_url: "https://example.test/filing" }] },
    { items: [entry({ original_url: null })] },
    { items: [entry({ media_type: "text/plain", original_url: null })] },
    { items: [entry({ media_type: ["text/plain"] })] },
  ])
    await assert.rejects(
      clientWithPage(invalid).listDocuments(),
      ApiProtocolError,
    );
});

test("catalog sends filters with both exact cursor fields, no cache, and cancellation", async () => {
  const cursor = {
    created_at: "2026-10-11T10:00:00.123456+01:00",
    document_id: RUN_ID,
  };
  const controller = new AbortController();
  let receivedPath;
  let receivedInit;
  const page = {
    items: [entry()],
    next_cursor: { created_at: CREATED_AT, document_id: DOCUMENT_ID },
  };
  const client = createApiClient(async (path, init) => {
    receivedPath = path;
    receivedInit = init;
    return new Response(JSON.stringify(page));
  });
  const filters = {
    document_type: "transcript",
    media_type: "text/plain",
    processing_state: "NO_STATUS",
    version_status: "NO_ACTIVE",
  };
  assert.deepEqual(
    await client.listDocuments(cursor, controller.signal, filters),
    page,
  );
  const query = new URL(receivedPath, "http://local.invalid");
  assert.equal(query.pathname, "/api/v1/documents");
  assert.deepEqual(Object.fromEntries(query.searchParams), {
    page_size: "20",
    include_processing_versions: "true",
    ...filters,
    after_created_at: cursor.created_at,
    after_document_id: cursor.document_id,
  });
  assert.equal(receivedInit.cache, "no-store");
  assert.equal(receivedInit.signal.aborted, false);
  controller.abort();
  assert.equal(receivedInit.signal.reason, controller.signal.reason);
});

test("catalog accepts empty, text, pending, missing, and failed processing snapshots", async () => {
  assert.deepEqual(
    await clientWithPage({ items: [], next_cursor: null }).listDocuments(),
    { items: [], next_cursor: null },
  );
  for (const state of [
    null,
    "CAPTURED",
    "PARSING",
    "LEXICAL_READY",
    "INDEXING",
    "SEARCHABLE",
    "FAILED",
  ]) {
    const document = entry({
      media_type: "text/plain",
      processing:
        state === null
          ? null
          : {
              processing_run_id: RUN_ID,
              document_version_id: VERSION_ID,
              state,
              error_summary:
                state === "FAILED" ? "Processing stopped safely." : null,
            },
    });
    assert.deepEqual(
      (await clientWithPage({ items: [document] }).listDocuments()).items,
      [document],
    );
  }
});

test("catalog title limits count Unicode code points as the backend does", async () => {
  const title = "🧪".repeat(300);
  assert.equal(
    (await clientWithPage({ items: [entry({ title })] }).listDocuments())
      .items[0].title,
    title,
  );
  await assert.rejects(
    clientWithPage({ items: [entry({ title: `${title}x` })] }).listDocuments(),
    ApiProtocolError,
  );
});

test("catalog validates reviewed company lists when the API provides them", async () => {
  const company = {
    company_id: RUN_ID,
    name: "Synthetic company",
    ticker: "SYN",
    created_at: CREATED_AT,
  };
  const document = entry({ companies: [company] });
  assert.deepEqual(
    (await clientWithPage({ items: [document] }).listDocuments()).items,
    [document],
  );
  await assert.rejects(
    clientWithPage({
      items: [entry({ companies: [company, company] })],
    }).listDocuments(),
    ApiProtocolError,
  );
});

test("catalog rejects invalid metadata and mismatched status or original routes", async () => {
  for (const overrides of [
    { document_id: "not-a-uuid" },
    { document_version_id: "invalid" },
    { title: "" },
    { language: "" },
    { document_type: "invalid-category!" },
    { byte_size: 0 },
    { byte_size: 1.5 },
    { media_type: "text/html" },
    { created_at: "yesterday" },
    { captured_at: "2026-10-11T09:15:00" },
    { published_at: "not-a-date" },
    { available_at: "not-a-date" },
    { processing: undefined },
    {
      processing: {
        processing_run_id: RUN_ID,
        document_version_id: RUN_ID,
        state: "SEARCHABLE",
      },
    },
    {
      processing: {
        processing_run_id: RUN_ID,
        document_version_id: VERSION_ID,
        state: "UNKNOWN",
      },
    },
    { original_url: "https://example.com/original" },
    {
      original_url: `/api/v1/documents/${DOCUMENT_ID}/versions/${RUN_ID}/original`,
    },
    { original_url: `${entry().original_url}?token=private` },
  ]) {
    await assert.rejects(
      clientWithPage({ items: [entry(overrides)] }).listDocuments(),
      ApiProtocolError,
    );
  }
});

test("catalog rejects duplicate documents, oversized pages, and invalid continuation cursors", async () => {
  for (const page of [
    { items: [entry(), entry()] },
    {
      items: Array.from({ length: 21 }, (_, index) =>
        entry({
          document_id: `10000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
          original_url: `/api/v1/documents/10000000-0000-4000-8000-${String(index).padStart(12, "0")}/versions/${VERSION_ID}/original`,
        }),
      ),
    },
    {
      items: [],
      next_cursor: { created_at: CREATED_AT, document_id: DOCUMENT_ID },
    },
    {
      items: [entry()],
      next_cursor: { created_at: CREATED_AT, document_id: RUN_ID },
    },
    {
      items: [entry()],
      next_cursor: { created_at: "invalid", document_id: DOCUMENT_ID },
    },
    { items: [entry()], next_cursor: "invalid" },
  ]) {
    await assert.rejects(
      clientWithPage(page).listDocuments(),
      ApiProtocolError,
    );
  }
});

test("catalog rejects a non-advancing cursor and invalid requests without fetching", async () => {
  const cursor = { created_at: CREATED_AT, document_id: DOCUMENT_ID };
  await assert.rejects(
    clientWithPage({ items: [entry()], next_cursor: cursor }).listDocuments(
      cursor,
    ),
    ApiProtocolError,
  );
  let fetches = 0;
  const client = createApiClient(async () => {
    fetches += 1;
    throw new Error("must not fetch");
  });
  await assert.rejects(
    client.listDocuments({ created_at: "invalid", document_id: DOCUMENT_ID }),
    ApiProtocolError,
  );
  assert.equal(fetches, 0);
});

test("catalog failure never exposes an unstructured server response", async () => {
  const client = createApiClient(
    async () => new Response("private detail", { status: 500 }),
  );
  await assert.rejects(client.listDocuments(), (error) => {
    assert.ok(error instanceof ApiRequestError);
    assert.doesNotMatch(error.message, /private detail/);
    return true;
  });
});

test("all-source scope is explicit; empty focused scope never expands to all sources", () => {
  assert.deepEqual(getResearchDocumentIds(EMPTY_DOCUMENT_SELECTION), []);
  assert.equal(
    getResearchDocumentIds({ scope: "SELECTED", documents: [] }),
    undefined,
  );
  const selected = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, entry());
  assert.deepEqual(getResearchDocumentIds(selected), [DOCUMENT_ID]);
  assert.equal(
    getResearchDocumentIds(toggleDocumentSelection(selected, entry())),
    undefined,
  );
  assert.deepEqual(resetDocumentSelection(selected), {
    scope: "SELECTED",
    documents: [],
  });
});

test("HTML chat requires the server capability and a searchable version", async () => {
  const html = entry({
    media_type: "text/html",
    original_url: null,
    html_chat_enabled: true,
  });
  const result = await clientWithPage({ items: [html] }).listDocuments();
  assert.deepEqual(result.items, [html]);
  const selected = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, html);
  assert.deepEqual(getResearchDocumentIds(selected), [DOCUMENT_ID]);
  assert.equal(view(initialScope, [html]).canAddFocus(html), true);
  const pending = {
    ...html,
    processing: { ...html.processing, state: "CAPTURED" },
  };
  assert.equal(view(initialScope, [pending]).canAddFocus(pending), false);
  assert.equal(
    getResearchDocumentIds({ scope: "SELECTED", documents: [pending] }),
    undefined,
  );
});

test("HTML stays selectable for deletion without widening an explicit chat scope", () => {
  const html = entry({ media_type: "text/html", original_url: null });
  const selected = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, html);
  assert.deepEqual(getDeletionDocumentIds(selected), [DOCUMENT_ID]);
  assert.equal(getResearchDocumentIds(selected), undefined);
  const mixed = toggleDocumentSelection(
    selected,
    entry({ document_id: VERSION_ID }),
  );
  assert.equal(getResearchDocumentIds(mixed), undefined);
  assert.equal(view(initialScope, [html]).canAddFocus(html), false);
  assert.equal(
    reduceScope(initialScope, { type: "focus", document: html }),
    initialScope,
  );
  assert.deepEqual(
    getResearchDocumentIds(toggleDocumentSelection(mixed, html)),
    [VERSION_ID],
  );
});

test("multiple selected sources preserve their exact IDs independently of the visible page", () => {
  const first = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, entry());
  const second = toggleDocumentSelection(first, entry({ document_id: RUN_ID }));
  assert.deepEqual(getResearchDocumentIds(second), [DOCUMENT_ID, RUN_ID]);
  assert.deepEqual(
    getResearchDocumentIds(toggleDocumentSelection(second, entry())),
    [RUN_ID],
  );
  assert.equal(
    getResearchDocumentIds({
      scope: "SELECTED",
      documents: [entry(), entry()],
    }),
    undefined,
  );
});

test("clearing several selected documents keeps focused scope and does not mutate the previous selection", () => {
  const thirdId = "20000000-0000-4000-8000-000000000003";
  const selected = [DOCUMENT_ID, RUN_ID, thirdId].reduce(
    (current, document_id) =>
      toggleDocumentSelection(current, entry({ document_id })),
    EMPTY_DOCUMENT_SELECTION,
  );
  assert.deepEqual(getResearchDocumentIds(selected), [
    DOCUMENT_ID,
    RUN_ID,
    thirdId,
  ]);
  const cleared = resetDocumentSelection(selected);
  assert.deepEqual(cleared, { scope: "SELECTED", documents: [] });
  assert.equal(getResearchDocumentIds(cleared), undefined);
  assert.equal(selected.documents.length, 3);
  assert.deepEqual(
    resetDocumentSelection(EMPTY_DOCUMENT_SELECTION),
    EMPTY_DOCUMENT_SELECTION,
  );
});

test("parsing and indexing cannot be selected for research or deletion", () => {
  for (const state of ["PARSING", "INDEXING"]) {
    const document = entry({
      processing: state === null ? null : { ...entry().processing, state },
    });
    assert.equal(
      toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, document),
      EMPTY_DOCUMENT_SELECTION,
    );
    assert.equal(
      getResearchDocumentIds({ scope: "SELECTED", documents: [document] }),
      undefined,
    );
    assert.equal(
      getDeletionDocumentIds({ scope: "SELECTED", documents: [document] }),
      undefined,
    );
  }
});

test("queued and text-extracted sources are selectable for deletion but never research", () => {
  for (const state of ["CAPTURED", "LEXICAL_READY"]) {
    const document = entry({ processing: { ...entry().processing, state } });
    const selected = toggleDocumentSelection(
      EMPTY_DOCUMENT_SELECTION,
      document,
    );
    assert.deepEqual(getDeletionDocumentIds(selected), [DOCUMENT_ID]);
    assert.equal(getResearchDocumentIds(selected), undefined);
    const mixed = toggleDocumentSelection(
      selected,
      entry({ document_id: RUN_ID }),
    );
    assert.deepEqual(getDeletionDocumentIds(mixed), [DOCUMENT_ID, RUN_ID]);
    assert.equal(getResearchDocumentIds(mixed), undefined);
    assert.deepEqual(toggleDocumentSelection(selected, document).documents, []);
  }
});

test("failed and unprocessed documents are deletable but never admitted to research", () => {
  for (const processing of [null, { ...entry().processing, state: "FAILED" }]) {
    const selected = toggleDocumentSelection(
      EMPTY_DOCUMENT_SELECTION,
      entry({ processing }),
    );
    assert.deepEqual(getDeletionDocumentIds(selected), [DOCUMENT_ID]);
    assert.equal(getResearchDocumentIds(selected), undefined);
    const mixed = toggleDocumentSelection(
      selected,
      entry({ document_id: RUN_ID }),
    );
    assert.deepEqual(getDeletionDocumentIds(mixed), [DOCUMENT_ID, RUN_ID]);
    assert.equal(getResearchDocumentIds(mixed), undefined);
  }
});

test("deletion never interprets all scope or an empty focused scope as a batch", () => {
  assert.equal(getDeletionDocumentIds(EMPTY_DOCUMENT_SELECTION), undefined);
  assert.equal(
    getDeletionDocumentIds({ scope: "ALL", documents: [entry()] }),
    undefined,
  );
  assert.equal(
    getDeletionDocumentIds({ scope: "SELECTED", documents: [] }),
    undefined,
  );
  assert.equal(
    getDeletionDocumentIds({
      scope: "SELECTED",
      documents: [entry(), entry()],
    }),
    undefined,
  );
});

test("selection is bounded at 100, but removing an existing source remains possible", () => {
  const documents = Array.from({ length: 100 }, (_, index) =>
    entry({
      document_id: `20000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
    }),
  );
  const selection = { scope: "SELECTED", documents };
  assert.equal(getResearchDocumentIds(selection).length, 100);
  assert.equal(getDeletionDocumentIds(selection).length, 100);
  assert.equal(toggleDocumentSelection(selection, entry()), selection);
  assert.equal(
    toggleDocumentSelection(selection, documents[0]).documents.length,
    99,
  );
  assert.equal(
    getResearchDocumentIds({
      scope: "SELECTED",
      documents: [...documents, entry()],
    }),
    undefined,
  );
  assert.equal(
    getDeletionDocumentIds({
      scope: "SELECTED",
      documents: [...documents, entry()],
    }),
    undefined,
  );
});

test("multi-select catalog and research share exact filters and repeat parameters across pages", async () => {
  const choices = [
    { kind: "author", value: "Sam Lee" },
    { kind: "handle", value: "@Pat" },
    { kind: "handle", value: "@Sam" },
  ];
  const filters = selectionFilters([VERSION_ID, DOCUMENT_ID], choices);
  assert.deepEqual(filters, {
    company_ids: [DOCUMENT_ID, VERSION_ID],
    source_authors: ["Sam Lee"],
    source_handles: ["@Pat", "@Sam"],
  });
  assert.deepEqual(restoredAttributions(filters), choices);
  const client = createApiClient(async (url) => {
    const query = new URL(url, "http://localhost").searchParams;
    for (const [k, v] of Object.entries(filters))
      assert.deepEqual(query.getAll(k), v);
    return new Response(JSON.stringify({ items: [], next_cursor: null }));
  });
  await client.listDocuments(undefined, undefined, filters);
  await client.listDocuments(
    { created_at: CREATED_AT, document_id: DOCUMENT_ID },
    undefined,
    filters,
  );
  const single = selectionFilters([DOCUMENT_ID], choices.slice(0, 1));
  assert.equal(single.company_id, DOCUMENT_ID);
  assert.deepEqual(restoredAttributions(single), choices.slice(0, 1));
});

test("group checkboxes reflect shared selections and skip busy documents", () => {
  const shared = entry();
  const other = entry({ document_id: RUN_ID });
  const busy = entry({
    document_id: VERSION_ID,
    processing: { state: "PARSING" },
  });
  const group = [shared, other, busy];
  const initial = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, shared);
  assert.equal(
    documentGroupState(
      view({ ...initialScope, selection: initial }, group).selectedIds,
      group,
    ).partial,
    true,
  );
  assert.equal(
    documentGroupState(
      view({ ...initialScope, selection: initial }, group).selectedIds,
      [busy],
    ).disabled,
    true,
  );
  const selected = setDocumentGroupSelected(initial, group, true);
  assert.deepEqual(getResearchDocumentIds(selected), [DOCUMENT_ID, RUN_ID]);
  assert.equal(
    documentGroupState(
      view({ ...initialScope, selection: selected }, group).selectedIds,
      group,
    ).checked,
    true,
  );
  const remaining = setDocumentGroupSelected(selected, [shared], false);
  assert.deepEqual(getDeletionDocumentIds(remaining), [RUN_ID]);
  const cleared = setDocumentGroupSelected(remaining, group, false);
  assert.equal(cleared.scope, "SELECTED");
  assert.equal(getResearchDocumentIds(cleared), undefined);
});

test("group selection respects the unique document limit atomically", () => {
  const group = Array.from({ length: 100 }, (_, i) =>
    entry({ document_id: String(i) }),
  );
  const initial = toggleDocumentSelection(EMPTY_DOCUMENT_SELECTION, entry());
  assert.equal(setDocumentGroupSelected(initial, group, true), undefined);
  assert.deepEqual(getResearchDocumentIds(initial), [DOCUMENT_ID]);
  const full = setDocumentGroupSelected(
    initial,
    [entry(), ...group.slice(1)],
    true,
  );
  assert.equal(full.documents.length, 100);
});

test("source filters check eligible matches without creating explicit IDs", () => {
  const docs = [
    entry(),
    entry({ document_id: RUN_ID }),
    entry({ document_id: VERSION_ID, processing: { state: "INDEXING" } }),
  ];
  assert.equal(
    catalogSelection(EMPTY_DOCUMENT_SELECTION, docs, false),
    EMPTY_DOCUMENT_SELECTION,
  );
  const filtered = catalogSelection(EMPTY_DOCUMENT_SELECTION, docs, true);
  assert.equal(
    documentGroupState(
      new Set(filtered.documents.map((doc) => doc.document_id)),
      docs,
    ).checked,
    true,
  );
  assert.deepEqual(getResearchDocumentIds(filtered), []);
  assert.equal(getDeletionDocumentIds(filtered), undefined);
  const refined = setDocumentGroupSelected(filtered, [docs[0]], false);
  assert.deepEqual(getResearchDocumentIds(refined), [RUN_ID]);
  assert.equal(catalogSelection(refined, docs, true), refined);
  const cleared = resetDocumentSelection(refined);
  assert.deepEqual(catalogSelection(cleared, docs, true).documents, []);
});

test("filter matches are not capped or silently truncated when refining a large group", () => {
  const docs = Array.from({ length: 102 }, (_, i) =>
    entry({ document_id: String(i) }),
  );
  const filtered = catalogSelection(EMPTY_DOCUMENT_SELECTION, docs, true);
  assert.equal(filtered.documents.length, 102);
  assert.equal(
    setDocumentGroupSelected(filtered, docs.slice(0, 1), false),
    undefined,
  );
  assert.equal(
    setDocumentGroupSelected(filtered, docs.slice(0, 2), false).documents
      .length,
    100,
  );
});

const matches = [entry(), entry({ document_id: RUN_ID })];
const companyFilter = {
  type: "companies",
  companies: [{ company_id: VERSION_ID, name: "Grid" }],
};
const sourceFilter = {
  type: "attributions",
  attributions: [{ kind: "handle", value: "@Pat" }],
};
const checkFirst = {
  type: "check",
  items: [matches[0]],
  catalog: matches,
  checked: true,
};

test("filter selection controls visibility, checks and pagination until the final source is cleared", () => {
  let state = initialScope;
  assert.equal(view(state, matches).hideUnselected, false);
  for (const action of [
    companyFilter,
    sourceFilter,
    { type: "companies", companies: [] },
    { ...sourceFilter, attributions: [{ kind: "author", value: "Pat" }] },
  ]) {
    state = reduceScope(state, action);
    const result = view(state, matches);
    assert.equal(result.hideUnselected, true);
    assert.equal(result.canPaginate, true);
    assert.equal(documentGroupState(result.selectedIds, matches).checked, true);
    assert.deepEqual(result.documentIds, []);
    assert.deepEqual(result.deletionDocuments, []);
    state = reduceScope(state, { type: "visibility", hide: false });
    assert.equal(view(state, matches).hideUnselected, false);
  }
  state = reduceScope(state, { type: "attributions", attributions: [] });
  assert.equal(view(state, matches).hideUnselected, false);
  assert.equal(view(state, matches).selectedIds.size, 0);
});

test("manual visibility survives filters and explicit refinement keeps the other pages", () => {
  const hidden = reduceScope(initialScope, { type: "visibility", hide: true });
  const filtered = reduceScope(hidden, companyFilter);
  const refined = reduceScope(filtered, { ...checkFirst, checked: false });
  const result = view(refined, matches);
  assert.deepEqual(result.visibleDocuments, [matches[1]]);
  assert.deepEqual(result.documentIds, [RUN_ID]);
  assert.equal(result.canPaginate, false);
  assert.equal(result.filterSelection, false);
  const shown = reduceScope(refined, { type: "visibility", hide: false });
  assert.deepEqual(view(shown, matches).visibleDocuments, matches);
  assert.deepEqual(view(shown, matches).documentIds, [RUN_ID]);
  const all = reduceScope(shown, { type: "scope", scope: "ALL" });
  assert.equal(view(all, matches).hideUnselected, true);
  assert.equal(
    view(reduceScope(filtered, { type: "companies", companies: [] }), matches)
      .hideUnselected,
    true,
  );
  assert.deepEqual(reduceScope(filtered, { type: "reset" }), initialScope);
});

test("dates reset document IDs while list filters and refresh preserve explicit scope", () => {
  const selected = reduceScope(initialScope, checkFirst);
  for (const action of [
    { type: "dates", dates: { published_from: "2026-01-01" } },
    { type: "dates", dates: {} },
  ]) {
    const next = view(reduceScope(selected, action), matches);
    assert.deepEqual(next.documentIds, []);
    assert.equal(next.hideUnselected, false);
  }
  for (const action of [
    { type: "list", filters: { media_type: "text/plain" } },
    { type: "refresh" },
  ]) {
    const state = reduceScope(selected, action);
    assert.equal(view(state, matches).documentIds, undefined);
    assert.equal(state.notice, "reset");
    assert.deepEqual(view(state, matches).deletionDocuments, []);
  }
});

test("automatic import refresh revalidates exact selected and focused versions without broadening scope", () => {
  const selected = reduceScope(initialScope, checkFirst);
  const focused = reduceScope(selected, {
    type: "focus",
    document: matches[0],
  });
  const saved = scopeForImportRefresh(focused);
  const loading = reduceScope(focused, { type: "refresh", saved });
  assert.equal(scopeForImportRefresh(loading), saved);
  assert.equal(view(loading, []).documentIds, undefined);
  const catalog = [matches[1], { ...matches[0], title: "Updated title" }];
  const restored = reduceScope(loading, { type: "loaded", saved, catalog });
  assert.deepEqual(view(restored, catalog).documentIds, [DOCUMENT_ID]);
  assert.deepEqual(view(restored, catalog).focusIds, [DOCUMENT_ID]);
  assert.equal(restored.focus[0].title, "Updated title");
  for (const replacement of [[], [entry({ document_version_id: RUN_ID })]]) {
    const invalid = reduceScope(loading, {
      type: "loaded",
      saved,
      catalog: replacement,
    });
    assert.equal(invalid.scopeWarning, true);
    assert.equal(view(invalid, replacement).documentIds, undefined);
    assert.equal(scopeForImportRefresh(invalid), undefined);
  }
  assert.equal(
    scopeForImportRefresh(reduceScope(initialScope, companyFilter)),
    undefined,
  );
});

test("focus and eligibility follow selection, version changes and the three-document cap", () => {
  const selected = reduceScope(initialScope, checkFirst);
  const focus = (document) => ({ type: "focus", document });
  assert.equal(reduceScope(selected, focus(matches[1])), selected);
  const focused = reduceScope(selected, focus(matches[0]));
  assert.equal(view(focused, matches).focusConflict, false);
  assert.equal(
    view(focused, [entry({ document_version_id: RUN_ID })]).focusConflict,
    true,
  );
  const cleared = reduceScope(focused, { ...checkFirst, checked: false });
  assert.equal(view(cleared, matches).focusConflict, false);
  assert.deepEqual(view(cleared, matches).focusIds, [DOCUMENT_ID]);
  const restricted = reduceScope(cleared, {
    ...checkFirst,
    items: [matches[1]],
  });
  assert.equal(view(restricted, matches).focusConflict, true);
  assert.equal(
    view(reduceScope(restricted, focus(matches[0])), matches).focusConflict,
    false,
  );
  const full = [...matches, entry({ document_id: VERSION_ID })].reduce(
    (state, doc) => reduceScope(state, focus(doc)),
    initialScope,
  );
  assert.equal(reduceScope(full, focus(entry({ document_id: "extra" }))), full);
});

test("chat restoration derives checks from saved scope and ignores stale completions", () => {
  const saved = {
    company_ids: [VERSION_ID],
    source_handles: ["@Pat"],
    document_ids: [],
    focus_document_ids: null,
  };
  const restore = (saved) =>
    reduceScope(initialScope, {
      type: "chat",
      saved,
      createdAt: CREATED_AT,
      unavailable: false,
    });
  const loaded = (state, saved, catalog = matches) =>
    reduceScope(state, { type: "loaded", saved, catalog });
  const filtered = loaded(restore(saved), saved);
  assert.equal(view(filtered, matches).hideUnselected, true);
  assert.equal(filtered.attributions[0].value, "@Pat");
  assert.deepEqual(view(filtered, matches).deletionDocuments, []);
  const explicit = {
    ...saved,
    document_ids: [RUN_ID],
    focus_document_ids: [RUN_ID],
  };
  const pending = restore(explicit);
  assert.equal(view(pending, matches).documentIds, undefined);
  assert.equal(loaded(pending, saved), pending);
  const ready = view(loaded(pending, explicit), matches);
  assert.deepEqual(ready.documentIds, [RUN_ID]);
  assert.deepEqual(ready.focusIds, [RUN_ID]);
  assert.deepEqual([...ready.selectedIds], [RUN_ID]);
  const missing = loaded(pending, explicit, [matches[0]]);
  assert.equal(missing.scopeWarning, true);
  assert.equal(view(missing, matches).documentIds, undefined);
  const reset = reduceScope(pending, { type: "reset" });
  assert.equal(loaded(reset, explicit), reset);
});

test("revealing other sources is display-only, deduplicated and reversible", () => {
  const hidden = reduceScope(initialScope, companyFilter);
  const reveal = reduceScope(hidden, { type: "visibility", hide: false });
  const filtered = [matches[0]];
  const shown = view(reveal, filtered, matches);
  assert.deepEqual(shown.visibleDocuments, matches);
  assert.deepEqual([...shown.selectedIds], [DOCUMENT_ID]);
  assert.equal(shown.inScopeIds.has(RUN_ID), false);
  assert.deepEqual(shown.deletionDocuments, []);
  assert.deepEqual(shown.documentIds, []);
  assert.equal(reveal.companies, hidden.companies);
  assert.equal(view(reveal, [], matches).visibleDocuments.length, 2);
  assert.equal(view(reveal, [], matches).selectedIds.size, 0);
  const again = reduceScope(reveal, { type: "visibility", hide: true });
  assert.deepEqual(view(again, filtered, matches).visibleDocuments, filtered);
  assert.equal(
    view(reduceScope(reveal, sourceFilter), filtered, matches).hideUnselected,
    true,
  );
  assert.equal(
    view(reduceScope(reveal, { type: "refresh" }), filtered, matches)
      .hideUnselected,
    false,
  );
});

test("clearing the last document or group deliberately restores all saved documents", () => {
  const group = { ...checkFirst, items: matches };
  const both = reduceScope(initialScope, group);
  const one = reduceScope(both, { ...checkFirst, checked: false });
  assert.equal(one.selection.scope, "SELECTED");
  assert.deepEqual(view(one, matches).documentIds, [RUN_ID]);
  for (const cleared of [
    reduceScope(one, { ...checkFirst, items: [matches[1]], checked: false }),
    reduceScope(both, { ...group, checked: false }),
    reduceScope(both, { type: "clear-selection" }),
  ]) {
    assert.equal(cleared.selection.scope, "ALL");
    const result = view(cleared, matches);
    assert.deepEqual(result.documentIds, []);
    assert.equal(result.selectedIds.size, 0);
    assert.deepEqual(result.deletionDocuments, []);
  }
  const waiting = reduceScope(initialScope, {
    type: "scope",
    scope: "SELECTED",
  });
  assert.equal(view(waiting, matches).documentIds, undefined);
});

test("the last manual deselection clears every source filter and preserves dates", () => {
  const dates = { published_from: "2026-01-01" };
  const dated = reduceScope(initialScope, { type: "dates", dates });
  const hidden = reduceScope(dated, { type: "visibility", hide: true });
  const companies = reduceScope(hidden, companyFilter);
  const filtered = reduceScope(companies, {
    type: "attributions",
    attributions: [
      { kind: "author", value: "Sam" },
      { kind: "handle", value: "@Pat" },
    ],
  });
  const partial = reduceScope(filtered, { ...checkFirst, checked: false });
  assert.equal(partial.companies.length, 1);
  assert.equal(partial.attributions.length, 2);
  assert.deepEqual(view(partial, matches).documentIds, [RUN_ID]);
  for (const cleared of [
    reduceScope(partial, {
      ...checkFirst,
      items: [matches[1]],
      checked: false,
    }),
    reduceScope(filtered, { ...checkFirst, items: matches, checked: false }),
    reduceScope(filtered, { type: "clear-selection" }),
    reduceScope(partial, { type: "clear-selection" }),
  ]) {
    assert.equal(cleared.selection.scope, "ALL");
    assert.deepEqual(cleared.companies, []);
    assert.deepEqual(cleared.attributions, []);
    assert.deepEqual(cleared.publicationDates, dates);
    const result = view(cleared, matches);
    assert.deepEqual(result.documentIds, []);
    assert.equal(result.hideUnselected, false);
    assert.equal(result.selectedIds.size, 0);
    assert.deepEqual(result.deletionDocuments, []);
  }
});

test("unchecking one of two company groups updates picker, query and shared rows together", () => {
  const first = companyFilter.companies[0];
  const second = { company_id: RUN_ID, name: "Cloud" };
  const both = reduceScope(initialScope, {
    type: "companies",
    companies: [first, second],
  });
  const shared = entry({ companies: [first, second] });
  const remaining = reduceScope(both, {
    type: "remove-company",
    companyId: first.company_id,
  });
  assert.deepEqual(remaining.companies, [second]);
  const filters = selectionFilters(
    remaining.companies.map((item) => item.company_id),
    remaining.attributions,
  );
  assert.equal(filters.company_id, RUN_ID);
  assert.equal(filters.company_ids, undefined);
  const result = view(remaining, [shared]);
  assert.equal(result.hideUnselected, true);
  assert.deepEqual(result.documentIds, []);
  assert.deepEqual(result.deletionDocuments, []);
  assert.deepEqual(
    groupCatalogDocuments(result.visibleDocuments, remaining.companies).map(
      (group) => group.key,
    ),
    ["company:" + RUN_ID],
  );
  assert.equal(result.selectedIds.has(DOCUMENT_ID), true);
  const cleared = reduceScope(remaining, {
    type: "remove-company",
    companyId: RUN_ID,
  });
  assert.deepEqual(cleared.companies, []);
  assert.equal(view(cleared, [shared]).hideUnselected, false);
  const withAuthor = reduceScope(remaining, sourceFilter);
  const authorOnly = reduceScope(withAuthor, {
    type: "remove-company",
    companyId: RUN_ID,
  });
  assert.deepEqual(authorOnly.attributions, sourceFilter.attributions);
  assert.equal(view(authorOnly, matches).filterSelection, true);
});

test("removing a company preserves earlier individual exclusions after catalog reload", () => {
  const first = companyFilter.companies[0];
  const second = { company_id: RUN_ID, name: "Cloud" };
  const both = reduceScope(initialScope, {
    type: "companies",
    companies: [first, second],
  });
  const a = entry({ companies: [first] });
  const b = entry({ document_id: RUN_ID, companies: [second] });
  const c = entry({ document_id: VERSION_ID, companies: [second] });
  const refined = reduceScope(both, {
    type: "check",
    catalog: [a, b, c],
    items: [c],
    checked: false,
  });
  assert.deepEqual(refined.companies, both.companies);
  for (const action of [
    { type: "remove-company", companyId: first.company_id },
    { type: "check", catalog: [a, b, c], items: [a], checked: false },
  ]) {
    const narrowed = reduceScope(refined, action);
    assert.deepEqual(narrowed.companies, [second]);
    const refreshing = reduceScope(narrowed, { type: "refresh" });
    const loaded = reduceScope(refreshing, {
      type: "loaded",
      saved: narrowed.pending,
      catalog: [b, c],
    });
    assert.deepEqual(view(loaded, [b, c]).documentIds, [RUN_ID]);
    assert.deepEqual(loaded.companies, [second]);
    const changed = reduceScope(refreshing, {
      type: "loaded",
      saved: narrowed.pending,
      catalog: [{ ...b, document_version_id: DOCUMENT_ID }, c],
    });
    assert.equal(changed.scopeWarning, true);
    assert.equal(view(changed, [c]).documentIds, undefined);
  }
});

test("catalog validates version profiles, update states and review reasons", async () => {
  const target = {
    parser_version: "parser-1",
    parser_config_version: "pdf-v1",
    chunker_version: "blocks-1",
    chunking_config_version: "layout-v2",
    embedding_config_version: "embedding-v1",
    embedding_model: "synthetic",
    embedding_dimensions: 1536,
    lexical_config_version: "lexical-v1",
    dense_index_config_version: "dense-v1",
    ocr_version: null,
    table_version: null,
  };
  const comparison = {
    target,
    active: target,
    active_run_id: RUN_ID,
    active_state: "SEARCHABLE",
    status: "CURRENT",
    changed_stages: [],
    review_reason: null,
  };
  const read = (changes) =>
    clientWithPage({
      items: [entry({ processing_versions: { ...comparison, ...changes } })],
      next_cursor: null,
    }).listDocuments();
  for (const valid of [
    {},
    {
      active: { ...target, chunking_config_version: "layout-v1" },
      status: "OUTDATED",
      changed_stages: ["chunking"],
    },
    {
      active: null,
      active_run_id: null,
      active_state: null,
      status: "NO_ACTIVE",
    },
    { status: "REVIEW_REQUIRED", review_reason: "inconsistent_layout" },
  ]) {
    const page = await read(valid);
    assert.deepEqual(page.items[0].processing_versions, {
      ...comparison,
      ...valid,
    });
  }
  for (const invalid of [
    { target: null },
    { active: null },
    { active_run_id: "invalid" },
    { active_state: "FAILED" },
    { target: { ...target, embedding_dimensions: null } },
    { target: { ...target, parser_version: " " } },
    { status: "REVIEW_REQUIRED" },
    { status: "OUTDATED" },
    { status: "NO_ACTIVE" },
    { status: "OUTDATED", changed_stages: ["other"] },
    { changed_stages: ["parser"] },
    { status: "OUTDATED", changed_stages: ["parser", "parser"] },
  ])
    await assert.rejects(read(invalid), ApiProtocolError);
});
