import assert from "node:assert/strict";
import test from "node:test";
import {
  confirmationIssue,
  directEditGroup,
  documentSelection,
} from "../src/features/archive/sec-selection.ts";
import {
  importRequest,
  rejection,
  snapshot,
} from "../src/features/archive/sec-confirmation.ts";
import { ApiRequestError } from "../src/lib/api/client.ts";

const limits = {
  availability: "ready",
  enabled_formats: ["pdf", "html"],
  html_max_bytes: 1024,
  max_items: 100,
  max_manifest_bytes: 131072,
};
const filing = {
  cik: "0000000042",
  accession_number: "0000000042-26-000003",
  filing_date: "2026-03-01",
  form: "6-K",
  primary_document: "cover.htm",
  is_selectable_for_discovery: true,
};
const exhibit = {
  cik: filing.cik,
  accession_number: filing.accession_number,
  filename: "results.htm",
  document_type: "EX-99.2",
  sequence: 3,
  primary: false,
  importable: true,
  size_bytes: 1024,
  archive_cik: "0000000077",
  description: "Results",
};
const primary = {
  ...exhibit,
  sequence: 1,
  primary: true,
  filename: filing.primary_document,
  document_type: filing.form,
};

test("SEC edits select clear groups and defer ambiguous choices", () => {
  const company = {
    cik: filing.cik,
    name: "Example",
    listings: [{ ticker: "EX" }],
    suggestions: [],
    saved_group: null,
  };
  const group = {
    cik: filing.cik,
    name: "Example",
    ticker: "EX",
    company_id: null,
  };
  assert.deepEqual(directEditGroup(company), group);
  const known = { ...group, company_id: "one" };
  assert.equal(directEditGroup({ ...company, suggestions: [known] }), known);
  assert.equal(
    directEditGroup({
      ...company,
      suggestions: [known, { ...known, company_id: "two" }],
    }),
    null,
  );
  const multiple = {
    ...company,
    listings: [...company.listings, { ticker: "EXB" }],
  };
  assert.equal(directEditGroup(multiple), null);
  assert.equal(directEditGroup({ ...multiple, saved_group: known }), known);
});

function draft(config = limits) {
  let items = [];
  const current = () =>
    documentSelection(items, config, (next) => {
      items = next;
    });
  return {
    items: () => items,
    count: (parent) => current().count(parent),
    choice: (doc, parent = filing) =>
      current().choice(parent, doc, {
        name: "Example",
        cik: parent.cik,
        listings: [{ ticker: "EX" }],
        suggestions: [],
        saved_group: null,
      }),
  };
}

test("recheck the whole draft with the currently advertised limits", () => {
  const d = draft();
  d.choice(exhibit).toggle();
  d.choice(primary).toggle();
  assert.equal(confirmationIssue(d.items(), limits), undefined);
  for (const [change, reason] of [
    [{ availability: "browse_only" }, "readOnly"],
    [{ availability: "worker_unavailable" }, "readOnly"],
    [{ html_max_bytes: null }, "formatDisabled"],
    [{ html_max_bytes: 1023 }, "tooLarge"],
    [{ max_items: 1 }, "itemLimit"],
    [{ max_manifest_bytes: 30 }, "manifestLimit"],
  ]) {
    assert.equal(
      confirmationIssue(d.items(), { ...limits, ...change }),
      reason,
    );
  }
  assert.ok(confirmationIssue([], limits));
  assert.ok(confirmationIssue(d.items(), null));
});

test("confirmation snapshots preserve the original order, key and source fields across edits", () => {
  const d = draft();
  d.choice(exhibit).toggle();
  d.choice(primary).toggle();
  assert.throws(() => snapshot([]));
  const pending = snapshot(d.items());
  const first = structuredClone(importRequest(pending));
  assert.deepEqual(
    first.selections.map((s) => s.sequence),
    [3, 1],
  );
  assert.deepEqual(Object.keys(first.selections[0]).sort(), [
    "accession_number",
    "cik",
    "document_type",
    "filename",
    "filing_date",
    "sequence",
  ]);
  assert.deepEqual(first.company_groups, [
    { cik: filing.cik, company_id: null, name: "Example", ticker: "EX" },
  ]);
  d.items()[0].group.name = "Changed";
  d.items()[0].source.filename = "changed.htm";
  d.items().reverse();
  assert.deepEqual(importRequest(pending), first);
  assert.notEqual(snapshot(d.items()).requestId, first.request_id);
});

test("ambiguous confirmation outcomes must preserve the original request", () => {
  const error = (status) => new ApiRequestError("ignored", { status });
  for (const value of [
    error(408),
    error(500),
    error(503),
    new TypeError(),
    new SyntaxError(),
  ])
    assert.equal(rejection(value), undefined);
  assert.equal(rejection(error(409)), "conflict");
  assert.equal(rejection(error(429)), "capacity");
  assert.equal(rejection(error(422)), "rejected");
});

test("preserves order and uses the selected issuer, never the archive path or display metadata", () => {
  const d = draft();
  d.choice(exhibit).toggle();
  d.choice(primary).toggle();
  const joint = { ...filing, cik: exhibit.archive_cik };
  d.choice({ ...exhibit, cik: joint.cik }, joint).toggle();
  assert.equal(d.count(filing), 2);
  assert.equal(d.count(joint), 1);
  assert.deepEqual(d.items()[0].source, {
    cik: filing.cik,
    accession_number: filing.accession_number,
    filing_date: filing.filing_date,
    document_type: "EX-99.2",
    sequence: 3,
    filename: "results.htm",
  });
  assert.equal(d.choice({ ...exhibit }).checked, true);
  d.choice(exhibit).toggle();
  assert.deepEqual(
    d.items().map(({ source }) => source.sequence),
    [1, 3],
  );
  assert.equal(d.choice(exhibit).checked, false);
});

test("rejects conflicting filing references and document identities without discarding earlier choices", () => {
  const d = draft();
  d.choice(exhibit).toggle();
  for (const [doc, parent] of [
    [{ ...exhibit, sequence: 4 }],
    [{ ...exhibit, filename: "other.htm" }],
    [{ ...exhibit, document_type: "EX-99.1" }],
    [{ ...primary, filename: "wrong.htm" }],
    [primary, { ...filing, filing_date: "2026-02-28" }],
    [{ ...primary, cik: "0000000043" }],
  ]) {
    const option = d.choice(doc, parent);
    assert.equal(option.reason, "indexChanged");
    option.toggle();
    assert.equal(d.items().length, 1);
  }
});

test("readiness, server hints, format and HTML size all restrict selection", () => {
  for (const availability of ["browse_only", "worker_unavailable"])
    assert.equal(
      draft({ ...limits, availability }).choice(primary).reason,
      "readOnly",
    );
  for (const changes of [
    { importable: false },
    { size_bytes: 0 },
    { size_bytes: null },
    { size_bytes: 1025 },
    { filename: "data.xml" },
  ]) {
    const d = draft();
    const option = d.choice({ ...exhibit, ...changes });
    assert.ok(option.reason);
    option.toggle();
    assert.equal(d.items().length, 0);
  }
  const pdfOnly = draft({
    ...limits,
    enabled_formats: ["pdf"],
    html_max_bytes: null,
  });
  assert.equal(pdfOnly.choice(primary).reason, "formatDisabled");
  assert.equal(
    pdfOnly.choice({ ...exhibit, filename: "data.PDF", size_bytes: null })
      .reason,
    undefined,
  );
});

test("count and serialized request limits allow exact fits and never block removal", () => {
  const all = draft();
  all.choice(primary).toggle();
  all.choice(exhibit).toggle();
  const bytes = Buffer.byteLength(
    JSON.stringify({
      request_id: "10000000-0000-4000-8000-000000000001",
      selections: all.items().map((item) => item.source),
      company_groups: [
        { cik: filing.cik, name: "Example", ticker: "EX", company_id: null },
      ],
    }),
  );
  for (const [config, reason] of [
    [{ max_items: 1 }, "itemLimit"],
    [{ max_manifest_bytes: bytes - 1 }, "manifestLimit"],
    [{ max_manifest_bytes: bytes }, undefined],
  ]) {
    const d = draft({ ...limits, ...config });
    d.choice(primary).toggle();
    assert.equal(d.choice(exhibit).reason, reason);
    d.choice(exhibit).toggle();
    assert.equal(d.items().length, reason ? 1 : 2);
    d.choice(primary).toggle();
    assert.equal(d.choice(primary).checked, false);
  }
});
