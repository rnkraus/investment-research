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
  assert.ok(text.slice(0, parts[0].end).endsWith("unchanged.  "));
  assert.ok(text.slice(parts[1].start).startsWith("Revenue"));
  for (const part of parts.slice(1))
    assert.doesNotMatch(text.slice(part.start), /^\s/);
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

function segments(text) {
  const parts = textSegments(text);
  const slices = parts.map((p) => text.slice(p.start, p.end));
  assert.equal(slices.join(""), text);
  return slices.map((slice, i) => [parts[i].style, slice]);
}

test("A dateline in the last bullet takes precedence over an earlier sentence", () => {
  const bullet = "• A project opened. Construction continued  ";
  const date = "NEW YORK, November 5, 2026";
  const prose = " The company reported results.".repeat(35);
  const parts = segments("• First • Second " + bullet + date + prose);
  assert.deepEqual(parts.slice(0, 3), [
    ["bullet", "• First "],
    ["bullet", "• Second "],
    ["bullet", bullet],
  ]);
  assert.ok(parts[3][1].startsWith(date));
  assert.ok(parts.length > 4);
  for (const [style, text] of parts.slice(3)) {
    assert.equal(style, "plain");
    assert.doesNotMatch(text, /^\s/);
  }
});

test("Every long part can split, including prose before a list and a nested item without a delimiter", () => {
  const intro = "Sales increased. ".repeat(50);
  const nested =
    "o $8 million for expansion12 Q2 FY27 Results Webcast & Conference Call Example Inc. will host J. Wood at $11.34 per share.  ";
  const prose = "Additional information follows. ".repeat(24);
  const text = intro + "• Projects " + nested + prose + "• More details";
  const parts = segments(text);
  const i = parts.findIndex(([style]) => style === "nested");
  assert.ok(i >= 3);
  assert.deepEqual(parts[i], ["nested", nested]);
  assert.ok(parts.length > i + 3);
  for (const [style, slice] of parts.slice(i + 1, -1)) {
    assert.equal(style, "plain");
    assert.doesNotMatch(slice, /^\s/);
  }
  assert.deepEqual(parts.at(-1), ["bullet", "• More details"]);
});

test("700 is the inclusive per-part threshold and a short item stays intact", () => {
  const prefix = "• First. ";
  const short = prefix + "a".repeat(699 - prefix.length);
  const long = short + "b";
  assert.deepEqual(segments(short + long), [
    ["bullet", short],
    ["bullet", prefix],
    ["plain", long.slice(prefix.length)],
  ]);
  const list = "• Brief. NEW YORK, May 2, 2026 o More. Another sentence.";
  assert.deepEqual(segments(list), [
    ["bullet", "• Brief. NEW YORK, May 2, 2026 "],
    ["nested", "o More. Another sentence."],
  ]);
  const incomplete = "• " + "A ".repeat(50000) + "No. 5";
  assert.deepEqual(segments(incomplete), [["bullet", incomplete]]);
  const dense = "• " + "A sentence of useful text. ".repeat(10000);
  assert.ok(segments(dense).length <= 256);
  assert.equal(segments("•".repeat(256)).length, 256);
  assert.equal(segments("•".repeat(257)).length, 1);
});

test("Only a title immediately after a visible Exhibit 99.x label can use the longer heading rule", () => {
  const title =
    "Example Digital Announces Pricing of $500 Million of 1.75% Convertible Senior Notes Due in 2032";
  const body = "The company reported quarterly results. ".repeat(8);
  for (const suffix of ["Inc.", "Ltd.", "LLC", "PLC", "Corp."]) {
    const headline =
      "Example " + suffix + " Announces Pricing of $5 Billion of Senior Notes";
    assert.equal(layout("Exhibit 99.1", headline, body)[1].style, "heading");
    assert.notEqual(
      layout("Example " + suffix + " Reports Results", body)[0].style,
      "heading",
    );
  }
  assert.notEqual(
    layout("Exhibit 99.1", "Example Inc. Investor Relations", body)[1].style,
    "heading",
  );
  assert.equal(layout("Exhibit 99.1", title, body)[1].style, "heading");
  assert.equal(
    layout("EXHIBIT 99.2", title, revenue, costs)[1].style,
    "heading",
  );
  for (const label of ["Exhibit 10.1", "See Exhibit 99.1", "Exhibit 99x1"]) {
    assert.notEqual(layout(label, title, body)[1].style, "heading");
  }
  assert.notEqual(
    layout("Exhibit 99.1", "Other", title, body)[2].style,
    "heading",
  );
  assert.notEqual(
    layout("Exhibit 99.1", title + ".", body)[1].style,
    "heading",
  );
  const units = layout("Exhibit 99.1", title, body).map((item) => item.unit);
  units[1].gap = 1;
  assert.notEqual(readingLayout(units, false)[1].style, "heading");
  units[1].gap = 0;
  units[0].block.standard_section = true;
  assert.notEqual(readingLayout(units, false)[0].style, "heading");
});
