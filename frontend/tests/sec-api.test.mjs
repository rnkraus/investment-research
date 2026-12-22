import test from "node:test";
import assert from "node:assert/strict";
import {
  createApiClient,
  ApiProtocolError,
  ApiRequestError,
} from "../src/lib/api/client.ts";

const id = "10000000-0000-4000-8000-000000000001";
const other = "10000000-0000-4000-8000-000000000002";
const cik = "0000000042";
const ref = {
  cik,
  accession_number: "0000000042-26-000001",
  filing_date: "2026-03-01",
};
const primary = {
  ...ref,
  sequence: 1,
  filename: "report.htm",
  document_type: "6-K",
};
const exhibit = {
  ...ref,
  sequence: 2,
  filename: "release.pdf",
  document_type: "EX-99.2",
};
const filing = {
  ...ref,
  form: "6-K",
  primary_document: primary.filename,
  is_selectable_for_discovery: true,
};
const query = { cik, forms: ["6-K"], limit: 25 };
const limits = {
  max_items: 100,
  max_manifest_bytes: 131072,
  availability: "ready",
  enabled_formats: ["pdf"],
};
const company = {
  saved_group: null,
  suggestions: [],
  cik,
  name: "Example",
  listings: [{ ticker: "EX", exchange: null }],
};
const counts = {
  captured: 1,
  already_present: 0,
  running: 0,
  retry_wait: 0,
  pending: 0,
  failed: 1,
};
const base = {
  position: 1,
  attempts: 1,
  manual_recoveries: 0,
  retry_at: null,
  can_retry: false,
  processing_state: null,
  label: null,
};
const captured = {
  ...base,
  status: "CAPTURED",
  document_id: id,
  document_version_id: other,
  processing_state: "PARSING",
};
const failed = {
  ...base,
  position: 4,
  status: "FAILED",
  attempts: 3,
  error: "ATTEMPTS_EXHAUSTED",
  can_retry: true,
  label: { ...ref, sequence: "9223372036854775807", document_type: "6-K" },
};
const snapshot = {
  import_id: id,
  status: "PARTIAL",
  counts,
  items: [captured, failed],
};

function mock(...responses) {
  const calls = [];
  const { sec } = createApiClient(async (path, options) => {
    const { method, cache, mode, body, headers } = options;
    calls.push({ path, method, body: body && JSON.parse(body) });
    assert.equal(cache, "no-store");
    assert.equal(mode, "same-origin");
    if (method === "POST") {
      assert.equal(headers["x-research-request"], "1");
      assert.equal(headers["content-type"], "application/json");
    }
    const result = responses.shift();
    assert.notEqual(result, undefined);
    return result instanceof Response ? result : Response.json(result);
  });
  return { calls, sec };
}

test("only a missing limits route means disabled, and formats must match delivery", async () => {
  const { sec, calls } = mock(
    new Response(null, { status: 404 }),
    new Response(null, { status: 503 }),
    limits,
    { ...limits, enabled_formats: ["pdf", "html"], html_max_bytes: 4194304 },
    { ...limits, availability: "browse_only" },
    { ...limits, html_max_bytes: 1 },
    new Response(null, { status: 404 }),
  );
  assert.equal(await sec.limits(), null);
  await assert.rejects(sec.limits(), { status: 503 });
  assert.deepEqual(await sec.limits(), limits);
  assert.equal((await sec.limits()).html_max_bytes, 4194304);
  await assert.rejects(sec.limits(), ApiProtocolError);
  await assert.rejects(sec.limits(), ApiProtocolError);
  await assert.rejects(sec.recentImports(), ApiRequestError);
  assert.equal(calls[0].path, "/api/v1/sec/limits");
});

test("issuer search and resolution preserve ambiguous and unknown results", async () => {
  const input = { term: "EX", limit: 1 };
  const page = { items: [company], total: 2 };
  const { sec, calls } = mock(
    page,
    { status: "AMBIGUOUS", candidates: page },
    { status: "NOT_FOUND" },
    { status: "RESOLVED", company },
    { items: [company, company], total: 2 },
  );
  assert.deepEqual(await sec.searchCompanies(input), page);
  assert.deepEqual((await sec.resolveCompany(input)).candidates, page);
  assert.equal((await sec.resolveCompany(input)).status, "NOT_FOUND");
  assert.deepEqual((await sec.resolveCompany(input)).company, company);
  await assert.rejects(sec.searchCompanies(input), ApiProtocolError);
  assert.equal(calls[0].path, "/api/v1/sec/companies/search");
  assert.equal(calls[1].path, "/api/v1/sec/companies/resolve");
  assert.deepEqual(calls[1].body, input);
});

test("filing pages distinguish budget interruptions, ordinary cursors and completion", async () => {
  const after = {
    ...ref,
    version: "sec-filings-v1",
    filter_fingerprint: "a".repeat(64),
  };
  const continuation_cursor = "0" + "b".repeat(64);
  const partial = {
    status: "incomplete",
    items: [],
    continuation_cursor,
    incomplete_reason: "time_budget",
  };
  const more = {
    items: [filing],
    status: "more_available",
    next_cursor: after,
  };
  const { sec, calls } = mock(
    partial,
    more,
    { items: [], status: "complete" },
    { ...more, continuation_cursor },
    more,
    { ...partial, incomplete_reason: null },
    { ...more, items: [{ ...filing, cik: "0000000001" }] },
  );
  assert.deepEqual(await sec.searchFilings(query), partial);
  assert.deepEqual(
    await sec.searchFilings({ ...query, continuation_cursor }),
    more,
  );
  assert.equal(
    (await sec.searchFilings({ ...query, after })).status,
    "complete",
  );
  for (const filters of [
    query,
    { ...query, after },
    query,
    query,
    { ...query, after, continuation_cursor },
  ])
    await assert.rejects(sec.searchFilings(filters), ApiProtocolError);
  assert.equal(calls.length, 7);
  assert.equal(calls[0].path, "/api/v1/sec/filings/search");
  assert.deepEqual(calls[1].body, { ...query, continuation_cursor });
  assert.deepEqual(calls[2].body, { ...query, after });
});

test("filing documents bind to their issuer even when the archive CIK differs", async () => {
  const doc = {
    ...exhibit,
    archive_cik: "0000000011",
    primary: false,
    importable: true,
    archive_status: "ARCHIVED",
    size_bytes: 8,
  };
  const { sec, calls } = mock(
    [doc],
    [{ ...doc, cik: doc.archive_cik }],
    [doc, doc],
    [{ ...doc, sequence: 2 ** 53 }],
    [{ ...doc, archive_status: "UNKNOWN" }],
    [{ ...doc, archive_status: undefined }],
  );
  assert.deepEqual(await sec.filingDocuments(filing), [doc]);
  assert.deepEqual(calls[0], {
    path: "/api/v1/sec/filings/documents",
    method: "POST",
    body: ref,
  });
  for (let i = 0; i < 5; i++)
    await assert.rejects(sec.filingDocuments(ref), ApiProtocolError);
});

test("confirmation preserves order and replay ID and cannot forward client hints or retry automatically", async () => {
  const input = {
    request_id: other,
    selections: [
      { ...exhibit, url: "https://invalid.example", importable: true },
      primary,
    ],
  };
  const { sec, calls } = mock(new Response(null, { status: 503 }), {
    import_id: id,
  });
  await assert.rejects(sec.confirmImport(input), { status: 503 });
  assert.equal(calls.length, 1);
  assert.equal((await sec.confirmImport(input)).import_id, id);
  await assert.rejects(
    sec.confirmImport({ ...input, selections: [primary, primary] }),
    ApiProtocolError,
  );
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0], {
    method: "POST",
    path: "/api/v1/sec/imports",
    body: { request_id: other, selections: [exhibit, primary] },
  });
  assert.deepEqual(calls[1], calls[0]);
});

test("recent and individual imports validate sparse positions, counts, identity and retry eligibility", async () => {
  const summary = {
    import_id: id,
    status: "PARTIAL",
    counts,
    label: null,
    created_at: "2026-03-01T10:00:00Z",
  };
  const { sec, calls } = mock(
    [summary],
    snapshot,
    { ...snapshot, import_id: other },
    { ...snapshot, items: [failed, captured] },
    {
      ...snapshot,
      items: [captured, { ...failed, error: "SOURCE_UNAVAILABLE" }],
    },
    { ...snapshot, counts: { ...counts, failed: 2 } },
  );
  assert.deepEqual(await sec.recentImports(), [summary]);
  assert.deepEqual(await sec.importStatus(id), snapshot);
  for (let i = 0; i < 4; i++)
    await assert.rejects(sec.importStatus(id), ApiProtocolError);
  assert.equal(calls[1].path, "/api/v1/sec/imports/" + id);
});

test("unavailable sources cannot carry filing labels into import progress", async () => {
  const unavailable = {
    ...failed,
    error: "SOURCE_UNAVAILABLE",
    can_retry: false,
  };
  const hidden = {
    ...snapshot,
    items: [captured, { ...unavailable, label: null }],
  };
  const { sec } = mock({ ...snapshot, items: [captured, unavailable] }, hidden);
  await assert.rejects(sec.importStatus(id), ApiProtocolError);
  assert.deepEqual(await sec.importStatus(id), hidden);
});

test("manual retry validates IDs and distinct original positions before sending", async () => {
  const { sec, calls } = mock({ import_id: id }, { import_id: other });
  await assert.rejects(sec.importStatus("../limits"), ApiProtocolError);
  for (const positions of [[], [1, 1], [-1], [100]])
    await assert.rejects(sec.retryImport(id, { positions }), ApiProtocolError);
  assert.equal(calls.length, 0);
  assert.deepEqual(await sec.retryImport(id, { positions: [4] }), {
    import_id: id,
  });
  assert.deepEqual(calls[0], {
    method: "POST",
    path: "/api/v1/sec/imports/" + id + "/retry",
    body: { positions: [4] },
  });
  await assert.rejects(
    sec.retryImport(id, { positions: [4] }),
    ApiProtocolError,
  );
});

test("cancelled calls reject stale success even if the transport ignores cancellation", async () => {
  const controller = new AbortController();
  const { sec, calls } = mock(limits);
  const result = sec.limits(controller.signal);
  controller.abort();
  await assert.rejects(result, { name: "AbortError" });
  await assert.rejects(sec.limits(controller.signal), { name: "AbortError" });
  assert.equal(calls.length, 1);
});

test("SEC upgrades bind the confirmation to the preview and reject mismatched receipts", async () => {
  const key = "30000000-0000-4000-8000-000000000003";
  const preview = {
    document_version_id: id,
    active_run_id: other,
    pending_run_id: null,
    current_parser: "old",
    target_parser: "new",
    upgrade_available: true,
    original_bytes: 100,
    published_blocks: 12,
    withheld_blocks: 2,
    monthly_limit_micro_usd: 5000000,
    remaining_micro_usd: 1000000,
    preview_cost_micro_usd: 0,
    can_submit: true,
  };
  const receipt = {
    document_version_id: id,
    processing_run_id: "40000000-0000-4000-8000-000000000004",
    request_id: key,
  };
  const { sec, calls } = mock(
    preview,
    receipt,
    { ...receipt, request_id: other },
    { ...preview, document_version_id: other },
    { ...preview, remaining_micro_usd: 0 },
    { ...preview, preview_cost_micro_usd: 1 },
  );
  const sameParser = { ...preview, current_parser: "new", layout_change: true };
  const upgrade = mock(sameParser, { ...sameParser, layout_change: false });
  assert.deepEqual(await upgrade.sec.previewUpgrade(id), sameParser);
  await assert.rejects(upgrade.sec.previewUpgrade(id), ApiProtocolError);
  const view = await sec.previewUpgrade(id);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "GET");
  assert.deepEqual(await sec.confirmUpgrade(view, key), receipt);
  assert.deepEqual(calls[1], {
    path: "/api/v1/processing-runs/by-version/" + id + "/reprocess",
    method: "POST",
    body: { expected_run: other, expected_parser: "new", request_id: key },
  });
  await assert.rejects(sec.confirmUpgrade(view, key), ApiProtocolError);
  for (let i = 0; i < 3; i++)
    await assert.rejects(sec.previewUpgrade(id), ApiProtocolError);
  await assert.rejects(
    sec.confirmUpgrade({ ...view, pending_run_id: key }, key),
    ApiProtocolError,
  );
  await assert.rejects(sec.previewUpgrade("../other"), ApiProtocolError);
  assert.equal(calls.length, 6);
});
