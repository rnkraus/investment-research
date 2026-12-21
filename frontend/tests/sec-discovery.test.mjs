import assert from "node:assert/strict";
import test from "node:test";

import {
  appendPage,
  filingQuery,
  searchError,
} from "../src/features/archive/sec-discovery.ts";
import { ApiRequestError } from "../src/lib/api/client.ts";

const cik = "0000000042";
const filters = {
  forms: ["10-K", "10-Q"],
  filed_from: "2024-01-01",
  filed_to: "2026-03-01",
};
const base = { cik, ...filters, limit: 25 };
const row = {
  cik,
  accession_number: "0000000042-26-000003",
  filing_date: "2026-03-01",
};
const older = { ...row, accession_number: "0000000042-26-000002" };
const cursor = {
  ...row,
  filter_fingerprint: "a".repeat(64),
  version: "sec-filings-v1",
};
const more = { status: "more_available", items: [row], next_cursor: cursor };
const token = "0" + "b".repeat(64);
const partial = {
  status: "incomplete",
  items: [],
  continuation_cursor: token,
  incomplete_reason: "request_budget",
};

test("history continuation preserves the filters and drops the regular page cursor", () => {
  assert.deepEqual(filingQuery(cik, filters), base);
  assert.deepEqual(filingQuery(cik, filters, more), { ...base, after: cursor });
  const interrupted = appendPage(more, partial);
  assert.deepEqual(interrupted, { ...partial, items: [row] });
  assert.deepEqual(filingQuery(cik, filters, interrupted), {
    ...base,
    continuation_cursor: token,
  });
  const final = appendPage(interrupted, { status: "complete", items: [older] });
  assert.deepEqual(final, { status: "complete", items: [row, older] });
  assert.throws(() => filingQuery(cik, filters, final));
});

test("repeated checkpoints, wrong issuers, duplicate accessions and reversed history cannot append", () => {
  assert.equal(appendPage(partial, partial), null);
  for (const item of [
    row,
    { ...row, filing_date: "2025-01-01" },
    { ...older, cik: "0000000066" },
    { ...older, filing_date: "2026-04-01" },
    { ...older, accession_number: "0000000042-26-000004" },
  ])
    assert.equal(appendPage(more, { status: "complete", items: [item] }), null);
  assert.deepEqual(more.items, [row]);
});

test("search failures map to safe messages, only stale searches require restart", () => {
  for (const [status, expected] of [
    [409, "expired"],
    [422, "invalid"],
    [429, "throttled"],
    [503, "failed"],
  ])
    assert.equal(
      searchError(new ApiRequestError("untrusted", { status })),
      expected,
    );
  assert.equal(searchError(new Error("untrusted")), "failed");
});
