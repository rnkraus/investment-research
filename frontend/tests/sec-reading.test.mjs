import test from "node:test";
import assert from "node:assert/strict";
import { readPage, joinPages } from "../src/lib/api/sec-reading.ts";
import {
  readingUnits,
  readingLayout,
  intersectRange,
  textSegments,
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

function layout(...rows) {
  const blocks = rows.flatMap((row, i) =>
    typeof row === "string"
      ? [{ ...block, text: row }]
      : row.map((text, j) => ({
          ...block,
          kind: "TABLE",
          cell: [1, i + 1, j + 1],
          text,
        })),
  );
  return readingLayout(
    readingUnits([
      { ...first, blocks: blocks.map((b, ordinal) => ({ ...b, ordinal })) },
    ]),
    false,
  );
}

const revenue = ["Revenue", "$", "432", "$", "412", "894", "814"];
const costs = ["Cost", "(", "42", ")", "34", "56", "11"];
test("Display counts values, not physical cell positions, and preserves every sign and cell", () => {
  const rows = [
    ["Period", "Three Months", "Nine Months"],
    ["Year", "2025", "2024", "2025", "2024"],
    revenue,
    costs,
    ["Margin", "30", "%", "25", "%", "Up 36%", "N/A"],
    ["Missing", "1", "2", "3"],
    ["Footnote", "1", "2", "3", "4", "(a)"],
    ["Other", "—", "Down", "N/A", "Up"],
  ];
  const [{ table }] = layout(...rows);
  assert.equal(table.columns, 4);
  assert.deepEqual(
    table.rows.map((r) => r.placement),
    ["wide", "heading", "data", "data", "data", "wide", "wide", "data"],
  );
  for (const [i, row] of table.rows.entries()) {
    assert.deepEqual(
      row.cells.map((c) => c.text),
      rows[i],
    );
    if (row.placement !== "wide")
      assert.deepEqual([row.label, ...row.values.flat()], row.cells);
  }
  assert.deepEqual(
    table.rows[2].values.map((g) => g.map((c) => c.text).join("")),
    ["$432", "$412", "894", "814"],
  );
  assert.deepEqual(
    table.rows[3].values[0].map((c) => c.text),
    ["(", "42", ")"],
  );
  assert.equal(findText(table.rows[2].cells, "$432", 0).count, 0);
  assert.equal(findText(table.rows[2].cells, "432", 0).count, 1);
});

test("No grid for layout, one numeric row, years alone, or a tie", () => {
  for (const rows of [
    [
      ["•", "First"],
      ["•", "Second"],
    ],
    [
      ["By", "Name"],
      ["Date", "Title"],
    ],
    [revenue],
    [["Year", "2024", "2025"], ["Year", "2022", "2023"], revenue],
    [revenue, ["Other", "10", "20"]],
  ]) {
    assert.equal(layout(...rows)[0].table.columns, 0);
  }
});

test("A paged table reflows, keeps gaps inside rows and does not invent a missing label", () => {
  const [{ table }] = layout(
    revenue,
    costs,
    ["Change", "1", "2", "3", "4"],
    ["Profit", "11", "22", "33", "44"],
  );
  const blocks = table.rows.flatMap((r) => r.cells.map((c) => c.block));
  const split = 9;
  const a = { ...first, blocks: blocks.slice(0, split) };
  const b = {
    ...last,
    previous_ordinal: split - 1,
    blocks: blocks.slice(split),
  };
  const combined = readingUnits([a, b]);
  assert.equal(
    readingLayout(readingUnits([a]), false, false, true)[0].table.columns,
    0,
  );
  assert.deepEqual(readingLayout(combined, false)[0].table, table);
  assert.equal(
    readingLayout(combined, false, false, true)[0].table.rows.at(-1).placement,
    "wide",
  );
  combined[split].gap = 1;
  combined.at(-5).block.cell[2] = 2;
  const result = readingLayout(combined, false)[0].table;
  assert.equal(result.columns, 4);
  assert.equal(result.rows[1].placement, "wide");
  assert.equal(result.rows[1].cells[2].gap, 1);
  assert.equal(result.rows[3].label, undefined);
  assert.equal(result.rows[3].placement, "wide");
});

test("Heading, contact, compact lines, page numbers and slide rules are conservative", () => {
  const prose = "Activity in the quarter was steady. ".repeat(6);
  for (const line of [
    "Contact Information",
    "INVESTOR RELATIONS",
    "123 Market Street",
    "Example Avenue",
    "A. Smith (555) 220-1234",
    "press@example.com",
    "Boston, MA",
    "Page 8",
    "An ordinary sentence.",
    "A".repeat(91),
  ]) {
    assert.notEqual(layout(line, prose)[0].style, "heading", line);
  }
  assert.equal(layout("Results of Operations", prose)[0].style, "heading");
  assert.equal(
    layout("Financial Highlights", revenue, costs)[0].style,
    "heading",
  );
  assert.equal(layout("Quarterly Report", "Sales")[0].style, "compact");
  assert.equal(layout("18")[0].style, "page");
  assert.equal(layout(prose.repeat(5), prose.repeat(5))[0].style, "slide");
});

test("Breaks retain spaces, Unicode and literal highlights including a sentence boundary", () => {
  const crowded = "•".repeat(100_000);
  assert.deepEqual(textSegments(crowded), [
    { start: 0, end: crowded.length, style: "plain" },
  ]);
  const lead = "📈 Revenue grew. ".repeat(17);
  const text =
    lead +
    "Example Inc. U.S. No. 3.14 was unchanged.  Revenue grew. " +
    "More detail. ".repeat(30);
  const parts = textSegments(text);
  assert.ok(parts.length > 1);
  assert.ok(text.slice(0, parts[0].end).endsWith("unchanged."));
  const range = { start: parts[0].end - 6, end: parts[0].end + 9 };
  const highlighted = parts
    .map((part) => intersectRange(part, range))
    .filter(Boolean);
  assert.equal(highlighted.length, 2);
  assert.equal(
    highlighted.map((r) => text.slice(r.start, r.end)).join(""),
    text.slice(range.start, range.end),
  );
  const list = "  📊  • Sales o Europe o $9 o 5 o >4 o lower • Sales  ";
  assert.deepEqual(
    textSegments(list).map((p) => p.style),
    ["plain", "bullet", "nested", "nested", "nested", "nested", "bullet"],
  );
  assert.equal(textSegments("Data o Company").length, 1);
  for (const input of [
    list,
    text,
    "<script>" + "9.".repeat(100000) + "  ".repeat(10000),
  ]) {
    assert.equal(
      textSegments(input)
        .map((p) => input.slice(p.start, p.end))
        .join(""),
      input,
    );
  }
  const units = readingUnits([
    {
      ...first,
      blocks: [
        { ...block, text: list },
        { ...block, ordinal: 1, text },
      ],
    },
  ]);
  const before = findText(units, "Revenue grew", 2);
  readingLayout(units, false);
  assert.deepEqual(findText(units, "Revenue grew", 2), before);
  assert.equal(findText(units, "Sales", 1).count, 2);
});
