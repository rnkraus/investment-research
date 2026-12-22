import test from "node:test";
import assert from "node:assert/strict";
import { readPage, joinPages } from "../src/lib/api/sec-reading.ts";
import {
  readingUnits,
  isStandardSection,
  findText,
} from "../src/features/archive/reading-text.ts";
import { ApiProtocolError } from "../src/lib/api/transport.ts";

const version = "40000000-0000-4000-8000-000000000001";
const run = "40000000-0000-4000-8000-000000000002";
const reference = "40000000-0000-4000-8000-000000000003";
const block = {
  ordinal: 0,
  kind: "PARAGRAPH",
  text: "📊 $5.00",
  cell: null,
  continues_paragraph: false,
};
const first = {
  document_version_id: version,
  processing_run_id: run,
  parser: "sec-text-v3.10",
  page: 0,
  pages: 2,
  published_blocks: 3,
  withheld_blocks: 1,
  omitted_images: 0,
  previous_ordinal: -1,
  blocks: [block],
};
const last = {
  ...first,
  page: 1,
  previous_ordinal: 0,
  blocks: [
    { ...block, ordinal: 1, text: "million", continues_paragraph: true },
    { ...block, ordinal: 3 },
  ],
};
const signal = new AbortController().signal;
const send = (data) => async () => Response.json(data);

test("Reading search joins only explicit continuations and preserves Unicode offsets", () => {
  const units = readingUnits(joinPages([last], first), 1);
  assert.equal(units[0].citationOffset, block.text.length + 1);
  assert.equal(units[1].gap, 1);
  assert.equal(findText(units, "$5.00 MILLION", 0).count, 1);
  assert.equal(findText(units, "million 📊", 0).count, 0);
  assert.equal(findText(units, ".*", 0).count, 0);
  assert.deepEqual(findText(units, "$5.00", 1), {
    count: 2,
    selected: { ordinal: 3, start: 3, end: 8 },
  });
});

test("Reading rejects mixed snapshots, incorrect pages, missing text and crossed cells", async () => {
  const source = { version, run };
  assert.deepEqual(await readPage(send(first), source, signal), first);
  for (const bad of [
    { ...first, pages: 1 },
    { ...first, blocks: [{ ...block, standard_section: "true" }] },
    { ...first, processing_run_id: reference },
    { ...first, document_version_id: reference },
    last,
  ]) {
    await assert.rejects(readPage(send(bad), source, signal), ApiProtocolError);
  }
  for (const bad of [
    { ...last, parser: "another" },
    { ...last, previous_ordinal: 1 },
    { ...last, processing_run_id: reference },
    {
      ...last,
      blocks: [
        { ...last.blocks[0], kind: "TABLE", cell: [1, 1, 1] },
        last.blocks[1],
      ],
    },
  ]) {
    assert.throws(() => joinPages([first], bad), ApiProtocolError);
  }
});
test("A citation opens its own page and requires the exact anchored block", async () => {
  for (const answer of [null, run]) {
    const source = { version, answer, reference, ordinal: 3, text: block.text };
    const path =
      "/api/v1/" +
      (answer ? "answers/" + answer : "incognito") +
      "/evidence-spans/" +
      reference +
      "/reading";
    const calls = [];
    await readPage(
      async (url) => {
        calls.push(url);
        return Response.json(last);
      },
      source,
      signal,
    );
    assert.deepEqual(calls, [path]);
    await assert.rejects(
      readPage(send(first), source, signal),
      ApiProtocolError,
    );
    await assert.rejects(
      readPage(send(last), { ...source, text: "other" }, signal),
      ApiProtocolError,
    );
  }
});

test("collapsed sections keep historical citations at either end of a continuation", () => {
  const pages = [first, last].map((page) => ({
    ...page,
    blocks: page.blocks.map((part) => ({
      ...part,
      standard_section: part.ordinal < 2,
    })),
  }));
  const visible = (citation) =>
    readingUnits(pages, citation).filter((unit) => !isStandardSection(unit));
  assert.equal(findText(visible(), "million", 0).count, 0);
  assert.equal(findText(visible(0), "million", 0).count, 1);
  assert.equal(visible(0)[0].citationOffset, 0);
  assert.equal(visible(1)[0].citationOffset, block.text.length + 1);
  assert.equal(visible()[0].gap, 1);
});
