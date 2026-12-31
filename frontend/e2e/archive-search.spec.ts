import { readFile } from "node:fs/promises";

import { expect, test } from "@playwright/test";

const DOCUMENT = "10000000-0000-4000-8000-000000000001";
const VERSION = "10000000-0000-4000-8000-000000000002";
const CHUNK = "10000000-0000-4000-8000-000000000003";
const COMPANY = "10000000-0000-4000-8000-000000000004";
const ORIGINAL = `/documents/${DOCUMENT}/versions/${VERSION}`;
const PDF_FIXTURE = new URL(
  "../../fixtures/m0_0/documents/northstar-grid-analytics-fy2025-earnings-brief.pdf",
  import.meta.url,
);

test("archive result groups open originals and apply company filters without asking a question", async ({
  page,
  context,
}) => {
  let researchRequests = 0;
  const catalogCompanyIds: (string | null)[] = [];
  await context.route("**/api/v1/documents?*", (route) => {
    catalogCompanyIds.push(
      new URL(route.request().url()).searchParams.get("company_id"),
    );
    return route.fulfill({ json: { items: [], next_cursor: null } });
  });
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: false,
        generation_models: [],
        support_models: [],
      },
    }),
  );
  await context.route("**/api/v1/research-requests", (route) => {
    researchRequests += 1;
    return route.abort();
  });
  const searchBodies: unknown[] = [];
  await context.route("**/api/v1/archive-search", (route) => {
    expect(route.request().method()).toBe("POST");
    searchBodies.push(route.request().postDataJSON());
    return route.fulfill({
      json: {
        companies: [
          {
            company_id: COMPANY,
            name: "Northstar Grid",
            ticker: "NGRID",
            created_at: "2026-10-11T12:00:00Z",
          },
        ],
        documents: [
          {
            document_id: DOCUMENT,
            document_version_id: VERSION,
            title: "Northstar earnings brief",
            published_at: "2026-10-11T12:00:00Z",
          },
        ],
        items: [
          {
            chunk_id: CHUNK,
            document_id: DOCUMENT,
            document_version_id: VERSION,
            title: "Northstar earnings brief",
            published_at: "2026-10-11T12:00:00Z",
            source_locator_kind: "PDF_PAGE",
            page_number: 2,
            passage: "FY2025 revenue was $184.2 million.",
          },
        ],
        has_more: false,
      },
    });
  });
  await context.route(`**/api/v1${ORIGINAL}/original`, async (route) =>
    route.fulfill({
      body: await readFile(PDF_FIXTURE),
      contentType: "application/pdf",
    }),
  );

  await page.goto("/");
  await page
    .getByRole("button", { name: "Search archive", exact: true })
    .click();
  const input = page.getByLabel("Ticker, title, or keywords");
  const search = page.getByRole("button", { name: "Find matches" });
  const settings = page.getByRole("button", {
    name: "Search settings",
    exact: true,
  });
  await settings.click();
  const strategy = page
    .locator("form")
    .filter({ has: search })
    .getByLabel("Keyword strategy", { exact: true });
  await expect(strategy).toHaveValue("weighted_or");
  await page.keyboard.press("Escape");
  const centered = (await input.boundingBox())!.y;
  await input.fill('"FY2025 revenue"');
  await search.click();
  const results = page.getByRole("region", { name: "Archive search results" });
  await expect(
    results.getByRole("heading", { name: "Companies", exact: true }),
  ).toBeVisible();
  await expect(
    results.getByRole("heading", { name: "Documents", exact: true }),
  ).toBeVisible();
  await expect(
    results.getByRole("heading", { name: "Text passages", exact: true }),
  ).toBeVisible();
  await expect(results.getByRole("button", { name: /^Images/ })).toHaveCount(0);
  expect((await input.boundingBox())!.y).toBeLessThan(centered);
  await results.getByRole("button", { name: /^Documents/ }).click();
  await expect(
    results.getByRole("heading", { name: "Text passages" }),
  ).toHaveCount(0);
  const title = results.getByRole("link", { name: "Northstar earnings brief" });
  await expect(title).toHaveAttribute("href", ORIGINAL);
  await title.click();
  const preview = results.getByRole("region", { name: "Original preview" });
  await expect(
    preview.getByRole("link", { name: /Open original/ }),
  ).toHaveAttribute("href", ORIGINAL);
  await preview.getByRole("button", { name: /Back to results/ }).click();
  await expect(title).toBeFocused();
  await results.getByRole("button", { name: /^All/ }).click();
  await results
    .getByRole("button", { name: "Use as company filter for Northstar Grid" })
    .click();
  await expect(
    page.getByRole("button", { name: "Clear company filter" }),
  ).toBeVisible();
  await expect.poll(() => catalogCompanyIds.at(-1)).toBe(COMPANY);
  await expect(input).toHaveValue('"FY2025 revenue"');
  await settings.click();
  await strategy.selectOption({ label: "Simple OR" });
  await page.keyboard.press("Escape");
  await input.fill('"FY2025 revenue"');
  await search.click();
  await results.getByRole("button", { name: /^Passages/ }).click();
  await expect(results.locator("mark")).toHaveText("FY2025 revenue");
  await expect(
    results.getByRole("heading", { name: "Northstar earnings brief" }),
  ).toBeVisible();
  await expect(
    results.getByText("Page 2 · Published 2026-10-11"),
  ).toBeVisible();
  await expect(
    results.getByText("FY2025 revenue was $184.2 million."),
  ).toBeVisible();
  expect(searchBodies).toEqual([
    {
      query: '"FY2025 revenue"',
      mode: "keyword",
      lexical_strategy: "weighted_or",
    },
    {
      company_id: COMPANY,
      query: '"FY2025 revenue"',
      mode: "keyword",
      lexical_strategy: "plain_or",
    },
  ]);
  await title.click();
  await expect(
    preview.getByRole("link", { name: /Open original/ }),
  ).toHaveAttribute("href", ORIGINAL + "?page=2");
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator("iframe")).toHaveAttribute(
    "src",
    /^blob:.*#page=2$/,
  );
  expect(researchRequests).toBe(0);
});

test("pages found in images are labeled apart from passages and open the original page", async ({
  page,
  context,
}) => {
  await context.route("**/api/**", (route) => route.abort());
  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await context.route("**/api/v1/archive-search", (route) =>
    route.fulfill({
      json: {
        companies: [],
        documents: [],
        items: [],
        has_more: false,
        image_pages: [
          {
            document_id: DOCUMENT,
            document_version_id: VERSION,
            title: "Northstar earnings slides",
            published_at: null,
            page_number: 2,
            excerpt: "Gross margin | 41.2% | [?]",
          },
        ],
      },
    }),
  );
  await context.route(`**/api/v1${ORIGINAL}/original`, async (route) =>
    route.fulfill({
      body: await readFile(PDF_FIXTURE),
      contentType: "application/pdf",
    }),
  );

  await page.goto("/");
  await page
    .getByRole("button", { name: "Search archive", exact: true })
    .click();
  await page.getByLabel("Ticker, title, or keywords").fill("gross margin");
  await page.getByRole("button", { name: "Find matches" }).click();
  const results = page.getByRole("region", { name: "Archive search results" });
  await expect(
    results.getByRole("heading", { name: "Found in image", exact: true }),
  ).toBeVisible();
  await expect(
    results.getByText(/read from images and can be wrong/),
  ).toBeVisible();
  await expect(results.getByText("Page 2", { exact: true })).toBeVisible();
  await expect(
    results.getByRole("button", { name: /^Passages/ }),
  ).toBeDisabled();
  await results.getByRole("button", { name: /^Images/ }).click();
  const title = results.getByRole("link", {
    name: "Northstar earnings slides",
  });
  await expect(title).toHaveAttribute("href", ORIGINAL + "?page=2");
  await title.click();
  await expect(page.locator("iframe")).toHaveAttribute(
    "src",
    /^blob:.*#page=2$/,
  );
});

for (const searchMode of ["semantic", "hybrid"] as const) {
  test(`${searchMode} archive search is opt-in and reports provider and budget failures`, async ({
    page,
    context,
  }) => {
    const query = "What slowed down expansion to new customers?";
    const searchModes: string[] = [];
    let providerAttempts = 0;
    await context.route("**/api/v1/archive-search", (route) => {
      const body = route.request().postDataJSON();
      expect(body.query).toBe(query);
      searchModes.push(body.mode);
      if (body.mode === "keyword") {
        expect(body.lexical_strategy).toBe("websearch");
        return route.fulfill({
          json: { companies: [], documents: [], items: [], has_more: false },
        });
      }
      expect(body.lexical_strategy).toBe(
        searchMode === "hybrid" ? "websearch" : undefined,
      );
      providerAttempts += 1;
      if (providerAttempts <= 2) {
        return route.fulfill({
          status: providerAttempts === 1 ? 429 : 503,
          json: {
            error: {
              code: "PROVIDER_UNAVAILABLE",
              message: "Synthetic provider failure",
            },
          },
        });
      }
      return route.fulfill({
        json: {
          companies: [],
          documents: [],
          items: [
            {
              chunk_id: CHUNK,
              document_id: DOCUMENT,
              document_version_id: VERSION,
              title: "Northstar earnings brief",
              published_at: null,
              source_locator_kind: "PDF_PAGE",
              page_number: 2,
              passage: "A shortage of transformers constrained deployments.",
            },
          ],
          has_more: false,
        },
      });
    });

    await page.goto("/");
    await page
      .getByRole("button", { name: "Search archive", exact: true })
      .click();
    const form = page.locator("form").filter({
      has: page.getByRole("button", { name: "Find matches" }),
    });
    const mode = form.getByLabel("Search mode");
    const strategy = form.getByLabel("Keyword strategy");
    const submit = page.getByRole("button", { name: "Find matches" });
    await expect(mode).toHaveValue("keyword");
    const settings = form.getByRole("button", { name: "Search settings" });
    await settings.click();
    await strategy.selectOption({ label: "Websearch" });
    await page.keyboard.press("Escape");
    await page.getByLabel("Ticker, title, or keywords").fill(query);
    await mode.selectOption(searchMode);
    if (searchMode === "semantic") {
      await expect(strategy).toHaveCount(0);
    } else {
      await settings.click();
      await expect(strategy).toHaveValue("websearch");
      await page.keyboard.press("Escape");
    }
    await expect(page.getByLabel("Describe the passage")).toHaveValue(query);
    await expect(page.getByText(/uses the workspace budget/)).toBeVisible();
    expect(searchModes).toEqual([]);

    await submit.click();
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: "The workspace provider budget is exhausted." }),
    ).toBeVisible();
    await submit.click();
    await expect(
      page.getByRole("alert").filter({
        hasText:
          searchMode === "hybrid"
            ? "Hybrid search is unavailable."
            : "Semantic search is unavailable.",
      }),
    ).toBeVisible();
    await submit.click();
    const results = page.getByRole("region", {
      name: "Archive search results",
    });
    await expect(
      results.getByRole("heading", {
        name: searchMode === "hybrid" ? "Hybrid passages" : "Semantic passages",
      }),
    ).toBeVisible();
    await expect(
      results.getByText("A shortage of transformers constrained deployments."),
    ).toBeVisible();
    await expect(
      results.getByRole("heading", { level: 4 }).getByRole("link"),
    ).toHaveAttribute("href", `${ORIGINAL}?page=2`);

    await mode.selectOption("keyword");
    await expect(results).toHaveCount(0);
    await expect(page.getByLabel("Ticker, title, or keywords")).toHaveValue(
      query,
    );
    await submit.click();
    await expect(results.getByRole("status")).toHaveText(
      `No matches for “${query}”.`,
    );
    expect(searchModes).toEqual([
      searchMode,
      searchMode,
      searchMode,
      "keyword",
    ]);
  });
}
