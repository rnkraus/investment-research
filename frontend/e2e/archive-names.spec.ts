import { expect, test } from "@playwright/test";
import { expandDocumentGroup } from "./document-groups";

const id = (n: number) =>
  `10000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const time = "2026-11-02T12:00:00Z";
const original = "CORVANE_2Q26_final_v3.pdf";

test("a company group and a single document are edited from their own menus", async ({
  page,
}) => {
  let company: Record<string, unknown> = {
    company_id: id(1),
    name: "Corvane Systems, Inc.",
    ticker: "CRVN",
    created_at: time,
  };
  let title = original;
  let conflict = true;
  const edits: unknown[] = [];
  const names: unknown[] = [];
  const document = (n: number, shown: string, companies: unknown[]) => ({
    document_id: id(n),
    document_version_id: id(n + 100),
    title: shown,
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: time,
    captured_at: time,
    processing: null,
    original_url: `/api/v1/documents/${id(n)}/versions/${id(n + 100)}/original`,
    companies,
  });
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/v1/documents?*", (route) =>
    route.fulfill({
      json: {
        items: [document(2, title, [company]), document(3, "Loose note", [])],
        next_cursor: null,
      },
    }),
  );
  await page.route(`**/api/v1/companies/${id(1)}`, (route) => {
    expect(route.request().method()).toBe("PATCH");
    edits.push(route.request().postDataJSON());
    if (conflict)
      return route.fulfill({
        status: 409,
        json: { error: { code: "CONFLICT", message: "Taken" } },
      });
    company = { ...company, ...route.request().postDataJSON() };
    return route.fulfill({ json: company });
  });
  await page.route(`**/api/v1/documents/${id(2)}/title`, (route) => {
    expect(route.request().method()).toBe("PUT");
    const body = route.request().postDataJSON();
    names.push(body);
    title = body.title ?? original;
    return route.fulfill({ json: { document_id: id(2), title } });
  });

  await page.route("**/api/v1/companies/unused", (route) =>
    route.fulfill({
      json: {
        items: [4, 5].map((n) => ({
          company_id: id(n),
          name: `Leftover ${n}`,
          ticker: null,
          created_at: time,
        })),
        has_more: false,
      },
    }),
  );
  const deleted: string[] = [];
  await page.route(/\/api\/v1\/companies\/[^/]+-00000000000[45]$/, (route) => {
    expect(route.request().method()).toBe("DELETE");
    deleted.push(route.request().url().slice(-1));
    return deleted.length === 1
      ? route.fulfill({ status: 204 })
      : route.fulfill({
          status: 409,
          json: { error: { code: "CONFLICT", message: "Used" } },
        });
  });

  await page.goto("/");
  const group = "Corvane Systems (CRVN)";
  // Documents without a company have nothing to edit at the group.
  await expect(page.getByLabel(/^Actions for group/)).toHaveCount(1);
  await page.getByLabel(`Actions for group ${group}`).click();
  await page.getByRole("button", { name: "Edit company details" }).click();
  const details = page.getByRole("dialog", { name: "Edit company details" });
  await expect(details.getByLabel("Company name")).toHaveValue(
    "Corvane Systems, Inc.",
  );
  const further = details.getByLabel("Also known as");
  await further.fill("CRVS\n\n  Quill   Map ");
  const save = details.getByRole("button", { name: "Save company details" });
  await save.click();
  await expect(details.getByRole("alert")).toContainText("another company");
  conflict = false;
  await save.click();
  await expect(details).toBeHidden();
  const change = { also_known_as: ["CRVS", "Quill Map"] };
  expect(edits).toEqual([change, change]);
  await page.getByLabel(`Actions for group ${group}`).click();
  await page.getByRole("button", { name: "Edit company details" }).click();
  await expect(further).toHaveValue("CRVS\nQuill Map");
  await page.keyboard.press("Escape");
  await expect(details).toBeHidden();

  await page.getByRole("button", { name: "Unused companies" }).click();
  const unused = page.getByRole("dialog", { name: "Unused companies" });
  await unused.getByRole("button", { name: "Delete Leftover 4" }).click();
  expect(deleted).toEqual([]);
  await unused
    .getByRole("button", { name: "Confirm deletion of Leftover 4" })
    .click();
  await expect(unused.getByText("Leftover 4")).toHaveCount(0);
  await unused.getByRole("button", { name: "Delete Leftover 5" }).click();
  await unused
    .getByRole("button", { name: "Confirm deletion of Leftover 5" })
    .click();
  await expect(unused.getByRole("alert")).toContainText("has documents now");
  expect(deleted).toEqual(["4", "5"]);
  await unused.getByRole("button", { name: "Close" }).click();
  await expect(unused).toBeHidden();

  await expandDocumentGroup(page, group);
  await page.getByLabel(`Actions for ${original}`).click();
  await page.getByRole("button", { name: "Rename document" }).click();
  const rename = page.getByRole("dialog", { name: "Rename document" });
  await rename.getByLabel("Document name").fill("  Corvane Q2 call ");
  await rename.getByRole("button", { name: "Save name" }).click();
  await expect(rename).toBeHidden();
  await expect(
    page.getByRole("button", { name: "Corvane Q2 call", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Document updated: Corvane Q2 call"),
  ).toBeVisible();
  await page.getByLabel("Actions for Corvane Q2 call").click();
  await page.getByRole("button", { name: "Rename document" }).click();
  await rename.getByRole("button", { name: "Use original title" }).click();
  await expect(
    page.getByRole("button", { name: original, exact: true }),
  ).toBeVisible();
  expect(names).toEqual([{ title: "Corvane Q2 call" }, { title: null }]);
});

test("a long company name is shortened while its ticker and count stay visible", async ({
  page,
}) => {
  const companies = [
    ["Corvane Interplanetary Infrastructure and Logistics Holdings", "CRVN"],
    ["Quill", "QLL"],
    ["RIVX", "RIVX"],
    ["STLX Limited", "STLX"],
    ["West Wide World Limited", "WWWWW"],
  ].map(([name, ticker], i) => ({
    company_id: id(i + 1),
    name,
    ticker,
    created_at: time,
  }));
  // Even the widest symbol and a two-digit count must fit together.
  const issuers = companies.flatMap((company) =>
    company.ticker === "WWWWW"
      ? Array.from({ length: 12 }, () => company)
      : [company],
  );
  const items = issuers.map((company, i) => ({
    document_id: id(i + 10),
    document_version_id: id(i + 110),
    title: `Report ${i}`,
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: time,
    captured_at: time,
    processing: null,
    original_url: `/api/v1/documents/${id(i + 10)}/versions/${id(i + 110)}/original`,
    companies: [company],
  }));
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items, next_cursor: null } }),
  );
  await page.goto("/");
  const rows = page
    .getByTestId("documents-scroll")
    .locator("fieldset details")
    .filter({ has: page.locator("ul") })
    .locator(":scope > summary");
  await expect(rows).toHaveCount(companies.length);
  const tickerStarts = [];
  const countEnds = [];
  // Measure the glyph positions, not just the reserved column widths.
  const textBounds = (el: Element) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const { left, right } = range.getBoundingClientRect();
    return { left, right };
  };
  for (const [i, { ticker }] of companies.entries()) {
    const row = rows.nth(i);
    const symbol = row.getByText(ticker, { exact: true }).last();
    await expect(symbol).toBeInViewport({ ratio: 1 });
    const count = row.getByText(ticker === "WWWWW" ? "12" : "1", {
      exact: true,
    });
    await expect(count).toBeVisible();
    const box = (await symbol.boundingBox())!;
    const outer = (await row.boundingBox())!;
    expect(box.x + box.width).toBeLessThan(outer.x + outer.width);
    const letters = await symbol.evaluate(textBounds);
    const digits = await count.evaluate(textBounds);
    expect(letters.right).toBeLessThanOrEqual(box.x + box.width + 0.5);
    expect(digits.left - letters.right).toBeGreaterThanOrEqual(3);
    if (ticker === "WWWWW")
      expect(digits.left - letters.right).toBeLessThan(12);
    tickerStarts.push(letters.left);
    countEnds.push(digits.right);
  }
  for (const x of tickerStarts) expect(x).toBeCloseTo(tickerStarts[0], 0);
  for (const x of countEnds) expect(x).toBeCloseTo(countEnds[0], 0);
  await expect(rows.nth(2).getByText("RIVX", { exact: true })).toHaveCount(2);
  await expect(
    rows.nth(3).getByText("STLX Limited", { exact: true }),
  ).toBeVisible();
  const name = rows.first().getByTitle(companies[0].name + " (CRVN)");
  expect(await name.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(
    true,
  );
});
