import { createHash } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";

const id = (n: number) =>
  "30000000-0000-4000-8000-" + String(n).padStart(12, "0");
const path = "/answers/" + id(1) + "/sources/" + id(2);
const endpoint = "/api/v1/answers/" + id(1) + "/evidence-spans/" + id(2);
type Block = {
  text: string;
  ordinal: number;
  cell: number[] | null;
  kind: string;
  continues_paragraph: boolean;
};
function blocks(...lines: (string | string[])[]) {
  const result: Block[] = [];
  let row = 0;
  for (const line of lines) {
    const table = Array.isArray(line);
    if (table) row++;
    for (const [index, text] of (table ? line : [line]).entries()) {
      result.push({
        ordinal: result.length,
        text,
        cell: table ? [1, row, index + 1] : null,
        kind: table ? "TABLE" : "PARAGRAPH",
        continues_paragraph: false,
      });
    }
  }
  return result;
}

async function open(
  page: Page,
  rows: Block[],
  target: Block,
  exact: string,
  split = 0,
  refusal?: number,
  cell: Record<string, unknown> | null = null,
  period: string | null = null,
) {
  const start = target.text.lastIndexOf(exact);
  const first = Array.from(target.text.slice(0, start)).length;
  const gaps = rows.at(-1)!.ordinal + 1 - rows.length;
  const index = rows.indexOf(target);
  const before = rows[index - 1],
    after = rows[index + 1];
  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "GET") return route.abort();
    if (url.pathname === endpoint)
      return route.fulfill({
        json: {
          citation: {
            evidence_span_id: id(2),
            document_id: id(3),
            document_version_id: id(4),
            document_title: "First quarter results",
            exact_text: exact,
            start_character: first,
            end_character: first + Array.from(exact).length,
            text_sha256: createHash("sha256").update(exact).digest("hex"),
            locator: { kind: "HTML_BLOCK", structure_block_id: id(5) },
            viewer_url: path,
          },
          answer_id: id(1),
          version_number: 1,
          is_current_version: false,
          accession_number: "0000000042-26-000001",
          document_type: "10-Q",
          block: target,
          before: before ?? null,
          after: after ?? null,
          table_cell: cell,
          period_line: period,
          gap_before: false,
          gap_after: false,
          withheld_blocks: gaps,
          omitted_images: 0,
        },
      });
    if (url.pathname !== endpoint + "/reading") return route.abort();

    if (refusal) return route.fulfill({ status: refusal });
    const n = Number(url.searchParams.get("page") ?? 0);
    return route.fulfill({
      json: {
        document_version_id: id(4),
        processing_run_id: id(6),
        parser: "sec-text-v3.11",
        published_blocks: rows.length,
        withheld_blocks: gaps,
        omitted_images: 0,
        page: n,
        pages: split ? 2 : 1,
        previous_ordinal: n ? rows[split - 1].ordinal : -1,
        blocks: split ? (n ? rows.slice(split) : rows.slice(0, split)) : rows,
      },
    });
  });
  await page.goto(path);
  const button = page.getByRole("button", { name: "Open reading view" });
  await expect(button).toBeVisible();
  await button.click();
  const reader = page.getByRole("dialog", { name: "SEC reading view" });
  await expect(reader).toContainText("Historical version 1");
  return { reader };
}

test("A citation stays in its own cell when the next page completes a wide SEC table", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const rows = blocks(
    "Quarterly figures",
    ["Period", "Three Months", "Nine Months"],
    ["Year", "2025", "2024", "2023", "2022"],
    ["Revenue", "$", "150", "145", "140", "135"],
    ["Costs", "85", "80", "75", "70"],
    ["Margin", "30", "%", "25", "%", "20", "%", "15", "%"],
    ["Other", "12", "11", "10", "9"],
  );
  rows.at(-1)!.ordinal++;
  const { reader } = await open(
    page,
    rows,
    rows.find((r) => r.text === "150")!,
    "150",
    17,
    undefined,
    {
      title: "Quarterly figures\n(In millions)",
      unit: "(In millions)",
      section: null,
      row: "Revenue",
      columns: ["Three Months", "2025"],
      value: "$150",
    },
  );
  const labels = page.getByRole("region", {
    name: "Table labels",
    includeHidden: true,
  });
  await expect(labels.locator("dt")).toHaveText([
    "Table",
    "Row",
    "Column",
    "Value",
    "Unit",
  ]);
  await expect(labels.locator("dd").nth(1)).toHaveText("Revenue");
  await expect(labels.locator("dd").nth(2)).toHaveText("Three Months · 2025");
  await expect(labels.locator("dd").nth(4)).toHaveText("(In millions)");
  const table = reader.getByRole("table");
  await expect(table).toBeVisible();
  await expect(table.getByRole("columnheader")).toHaveCount(5);
  await expect(
    table.getByRole("row").first().getByRole("cell"),
  ).toHaveAttribute("colspan", "5");
  await expect(table.getByRole("row").last().getByRole("cell")).toContainText(
    "1 text block omitted here",
  );
  await expect(table.locator("mark")).toHaveText("150");
  await expect(
    table.getByRole("cell").filter({ has: page.locator("mark") }),
  ).toHaveText("$150");
  expect(await table.locator("[data-reader-unit]").allTextContents()).toEqual(
    rows.filter((row) => row.cell).map((row) => row.text),
  );
  const region = reader.getByRole("region", { name: "Table 1" });
  expect(await region.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(
    true,
  );
  expect(await reader.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
    true,
  );
  const search = reader.getByRole("searchbox");
  await search.fill("$150");
  await expect(reader.getByRole("status")).toHaveText("No matches");
  await search.fill("15%");
  await expect(reader.getByRole("status")).toHaveText("No matches");
  await search.fill("135");
  await expect(table.locator("mark")).toBeInViewport();
  await reader.getByRole("button", { name: "Beginning" }).click();
  await reader.getByRole("button", { name: "Jump to citation" }).click();
  await expect(table.locator("mark")).toHaveText("150");
  await expect(table.locator("mark")).toBeInViewport();
});

test("A cited paragraph shows the line above that names its period", async ({
  page,
}) => {
  const rows = blocks(
    "Third Quarter 2026 Highlights",
    "Net sales rose.",
    "Free cash flow was $4.4 billion.",
  );
  await open(
    page,
    rows,
    rows[2],
    "$4.4 billion",
    0,
    undefined,
    null,
    rows[0].text,
  );
  const period = page.getByRole("region", {
    name: "Period",
    includeHidden: true,
  });
  await expect(period).toContainText("Third Quarter 2026 Highlights");
  await expect(period).toContainText("nearest line above this passage");
});

test("Loading a continuation preserves the visible row when a grid appears", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1100, height: 370 });
  const lines = Array.from({ length: 42 }, (_, i) => ["Section " + i]);
  const rows = blocks(
    ["Year", "2025", "2024"],
    ...lines,
    ["Sales", "3", "4"],
    ["Profit", "1", "2"],
    ...lines,
  );
  const { reader } = await open(page, rows, rows[0], "Year", 48);
  const body = reader.getByLabel("Filing text");
  const row = reader.locator('[data-reader-unit="40"]');
  await expect(row).toBeAttached();
  await expect(reader.getByRole("table")).toHaveCount(0);
  // Loading is asynchronous. Position the row and measure it in the same frame.
  const top = await row.evaluate((el) => {
    const body = el.closest('[aria-label="Filing text"]')!;
    body.scrollTop +=
      el.getBoundingClientRect().top - body.getBoundingClientRect().top - 4;
    return el.getBoundingClientRect().top;
  });
  await expect(reader.getByRole("table")).toHaveCount(1);
  await expect(row).toBeInViewport();
  expect(Math.abs((await row.boundingBox())!.y - top)).toBeLessThan(20);
  await expect(body).toContainText("End of document");
});

test("A historical quote crosses a visual sentence break without changing the text", async ({
  page,
}) => {
  const exact = "grew.  Revenue";
  const text =
    "📈 " +
    "Quarterly sales grew steadily. ".repeat(9) +
    "Operating income " +
    exact +
    " rose. " +
    "Further details. ".repeat(30);
  const rows = blocks("Quarterly highlights", text);
  const { reader } = await open(page, rows, rows[1], exact);
  await expect(
    reader.getByRole("heading", { name: rows[0].text }),
  ).toBeVisible();
  const unit = reader.locator('[data-reader-unit="1"]');
  await expect(unit.locator("mark")).toHaveCount(2);
  expect(await unit.locator("mark").allTextContents()).toEqual([
    "grew.  ",
    "Revenue",
  ]);
  expect((await unit.locator("mark").allTextContents()).join("")).toBe(exact);
  expect(await unit.textContent()).toBe(text);
  await reader.getByRole("searchbox").fill(exact);
  await expect(reader.getByRole("status")).toHaveText("1 of 1");
  expect((await unit.locator("mark").allTextContents()).join("")).toBe(exact);
});

test("An exhibit title and the prose after a nested list align without shifting the citation", async ({
  page,
}) => {
  const title =
    "Example Inc. Announces Pricing of $500 Million of 1.75% Convertible Senior Notes Due in 2032";
  const exact = "call.  J. Wood";
  const text =
    "• Capital projects o $8 million for expansion12 Q2 FY27 Results Webcast & Conference Call Example will host a " +
    exact +
    " will participate. " +
    "J. Wood reported a price of $11.34 per share. ".repeat(18);
  const rows = blocks("Exhibit 99.1", title, text);
  const { reader } = await open(page, rows, rows[2], exact);
  await expect(
    reader.getByRole("heading", { name: title, exact: true }),
  ).toBeVisible();
  const unit = reader.locator('[data-reader-unit="2"]');
  const segments = unit.locator(":scope > span");
  await expect(segments.nth(2)).toHaveText(/^J\. Wood/);
  const left = await segments.evaluateAll((items) =>
    items.map((item) => {
      const range = document.createRange();
      range.selectNodeContents(item);
      return range.getClientRects()[0].left;
    }),
  );
  expect(left.length).toBeGreaterThan(3);
  expect(left[1]).toBeGreaterThan(left[2]);
  for (const x of left.slice(2))
    expect(x).toBeCloseTo((await unit.boundingBox())!.x, 0);
  expect(await unit.textContent()).toBe(text);
  expect(await unit.locator("mark").allTextContents()).toEqual([
    "call.  ",
    "J. Wood",
  ]);
  await reader.getByRole("searchbox").fill(exact);
  await expect(reader.getByRole("status")).toHaveText("1 of 1");
  expect((await unit.locator("mark").allTextContents()).join("")).toBe(exact);
});

test("List items keep the cited repetition and keyboard search order", async ({
  page,
}) => {
  const text = "📊 • Sales grew o North • Sales grew o $100";
  const rows = blocks(text);
  const { reader } = await open(page, rows, rows[0], "Sales");
  const unit = reader.locator('[data-reader-unit="0"]');
  expect(await unit.textContent()).toBe(text);
  await expect(unit.locator("span").nth(3).locator("mark")).toHaveText("Sales");
  const search = reader.getByRole("searchbox");
  await search.fill("Sales");
  await expect(reader.getByRole("status")).toHaveText("1 of 2");
  await search.press("Shift+Enter");
  await expect(reader.getByRole("status")).toHaveText("2 of 2");
  await expect(unit.locator("span").nth(3).locator("mark")).toHaveText("Sales");
  await search.press("Enter");
  await expect(unit.locator("span").nth(1).locator("mark")).toHaveText("Sales");
});

for (const status of [403, 404, 410]) {
  test(
    "Reading access denied after opening a citation · " + status,
    async ({ page }) => {
      const rows = blocks("Withheld passage");
      const { reader } = await open(page, rows, rows[0], "passage", 0, status);
      await expect(reader.getByRole("alert")).toBeVisible();
      await expect(reader).not.toContainText("Withheld passage");
    },
  );
}
