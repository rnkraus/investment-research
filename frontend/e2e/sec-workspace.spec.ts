import { expect, test } from "@playwright/test";

const limits = "/api/v1/sec/limits";
const ready = {
  availability: "ready",
  max_items: 100,
  max_manifest_bytes: 131072,
  enabled_formats: ["pdf"],
};

test.beforeEach(async ({ context }) => {
  await context.route("**/api/v1/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/research-requests/models") {
      return route.fulfill({
        json: {
          provider_enabled: false,
          generation_models: [],
          support_models: [],
        },
      });
    }
    return route.fulfill({ json: { items: [], next_cursor: null } });
  });
});

test("SEC opens on demand and preserves the local drafts and chat without any writes", async ({
  page,
}) => {
  const calls: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (
      path.startsWith("/api/v1/sec/") ||
      (path.startsWith("/api/v1/") && request.method() !== "GET")
    )
      calls.push(request.method() + " " + path);
  });
  await page.route("**" + limits, (route) => route.fulfill({ status: 404 }));
  await page.goto("/");
  const question = page.getByLabel("Research question");
  await question.fill("Draft question");
  const open = page.getByRole("button", { name: "New document", exact: true });
  await open.click();
  const pdf = page.getByLabel("PDF document");
  await pdf.setInputFiles({
    name: "fixture.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4"),
  });
  await page.getByText("Paste text", { exact: true }).click();
  await page.getByLabel("Research text").fill("Draft passage");
  await page.getByLabel("Document title").fill("Test title");
  await page.getByLabel("Author or organization (optional)").fill("Example");
  expect(calls).toEqual([]);

  await page.getByRole("radio", { name: "Paste text" }).press("ArrowRight");
  await expect(page.getByRole("radio", { name: "SEC EDGAR" })).toBeChecked();
  await expect(
    page.getByText("SEC EDGAR is turned off in this workspace."),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Import document" }),
  ).toBeHidden();
  await expect(page.getByLabel("Document title")).toBeHidden();
  await page.getByText("Paste text", { exact: true }).click();
  await expect(page.getByLabel("Research text")).toHaveValue("Draft passage");
  await expect(page.getByLabel("Document title")).toHaveValue("Test title");
  await expect(
    page.getByLabel("Author or organization (optional)"),
  ).toHaveValue("Example");
  await page.getByText("Upload PDF", { exact: true }).click();
  await expect(pdf).toHaveValue(/fixture\.pdf$/);
  await page.getByRole("button", { name: "Close import" }).click();
  await expect(open).toBeFocused();
  await expect(question).toHaveValue("Draft question");
  expect(calls.length).toBeGreaterThan(0);
  expect([...new Set(calls)]).toEqual(["GET " + limits]);
});

test("SEC distinguishes unavailable delivery, disabled routes, temporary errors and ready formats", async ({
  page,
}) => {
  let response = { status: 503, json: {} } as { status: number; json: object };
  await page.route("**" + limits, (route) => route.fulfill(response));
  await page.goto("/");
  await page.getByRole("button", { name: "New document" }).click();
  await page.getByText("SEC EDGAR", { exact: true }).click();
  const panel = page.getByRole("region", { name: "Company filings" });
  await expect(panel.getByText(/Couldn’t check/)).toBeVisible();
  response = {
    status: 200,
    json: { ...ready, availability: "browse_only", enabled_formats: [] },
  };
  await panel.getByRole("button", { name: "Try again" }).click();
  await expect(panel.getByText(/browsing only/)).toBeVisible();
  const refresh = panel.getByRole("button", { name: "Check again" });
  response.json = {
    ...ready,
    availability: "worker_unavailable",
    enabled_formats: [],
  };
  await refresh.click();
  await expect(panel.getByText(/temporarily unavailable/)).toBeVisible();
  response.json = ready;
  await refresh.click();
  await expect(panel.getByText("PDF", { exact: true })).toBeVisible();
  await expect(panel.getByText("100", { exact: true })).toBeVisible();
  await expect(panel.getByText("HTML size limit")).toBeHidden();
  response.json = {
    ...ready,
    enabled_formats: ["pdf", "html"],
    html_max_bytes: 4194304,
  };
  await refresh.click();
  await expect(panel.getByText("PDF · HTML")).toBeVisible();
  await expect(panel.getByText("4,194,304 bytes")).toBeVisible();
});

test("closing the panel cancels the pending check and reopening reads fresh limits", async ({
  page,
}) => {
  let unblock!: () => void;
  const wait = new Promise<void>((resolve) => {
    unblock = resolve;
  });
  let pending = true;
  await page.route("**" + limits, async (route) => {
    if (pending) {
      await wait;
      return route.fulfill({ status: 404 });
    }
    await route.fulfill({ json: ready });
  });
  await page.goto("/");
  const open = page.getByRole("button", { name: "New document" });
  await open.click();
  const requested = page.waitForRequest("**" + limits);
  await page.getByText("SEC EDGAR", { exact: true }).click();
  const request = await requested;
  await expect(page.getByText(/Checking SEC EDGAR/)).toBeVisible();
  const cancelled = page.waitForEvent("requestfailed", (r) => r === request);
  await page.getByRole("button", { name: "Close import" }).click();
  pending = false;
  await open.click();
  await expect(page.getByText("Import service ready")).toBeVisible();
  unblock();
  await cancelled;
  await expect(page.getByText("Import service ready")).toBeVisible();
});

test.describe("SEC discovery", () => {
  const cik = "0000000042";
  const company = {
    cik,
    name: "Example Industries",
    listings: [
      { ticker: "EX", exchange: "NYSE" },
      { ticker: "EX-B", exchange: null },
    ],
  };
  const companies = {
    items: [
      company,
      { ...company, cik: "0000000043", name: "Example Services" },
    ],
    total: 2,
  };
  const initial = { cik, forms: [], limit: 25 };
  const first = {
    cik,
    form: "10-K",
    filing_date: "2026-03-01",
    report_date: "2025-12-31",
    accession_number: "0000000042-26-000003",
    primary_document: "annual.htm",
    is_selectable_for_discovery: true,
  };
  const second = {
    ...first,
    form: "10-Q",
    filing_date: "2026-02-01",
    accession_number: "0000000042-26-000002",
    primary_document: null,
    is_selectable_for_discovery: false,
  };
  const next = {
    cik,
    filing_date: first.filing_date,
    accession_number: first.accession_number,
    version: "sec-filings-v1",
    filter_fingerprint: "a".repeat(64),
  };
  const token = "0" + "b".repeat(64);
  const partial = {
    status: "incomplete",
    continuation_cursor: token,
    incomplete_reason: "time_budget",
    items: [],
  };
  const search = "**/api/v1/sec/filings/search";
  const lookup = "**/api/v1/sec/companies/search";

  test.beforeEach(async ({ page }) => {
    await page.route("**" + limits, (route) =>
      route.fulfill({
        json: { ...ready, availability: "browse_only", enabled_formats: [] },
      }),
    );
    await page.route(lookup, (route) => route.fulfill({ json: companies }));
    await page.goto("/");
    await page.getByRole("button", { name: "New document" }).click();
    await page.getByText("SEC EDGAR", { exact: true }).click();
    await page.getByLabel("Company name, ticker or CIK").fill("EX");
  });

  const documents = "**/api/v1/sec/filings/documents";
  const report = {
    cik,
    archive_cik: "0000000077",
    accession_number: first.accession_number,
    primary: true,
    document_type: first.form,
    sequence: 1,
    filename: first.primary_document,
    importable: true,
    size_bytes: 1500,
  };
  const exhibit = {
    ...report,
    primary: false,
    document_type: "EX-99.2",
    sequence: 3,
    filename: "slides.htm",
    description: "Quarterly presentation",
  };
  const attachments = [
    report,
    {
      ...exhibit,
      document_type: "EX-99.1",
      sequence: 2,
      filename: "results.htm",
      description: "Results",
    },
    exhibit,
  ];

  test("select independent exhibits and reports across pages, filters and issuers before any import", async ({
    page,
  }) => {
    const panel = page.getByRole("region", { name: "Company filings" });
    const writes: string[] = [];
    const requests: unknown[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (
        path.startsWith("/api/v1/") &&
        request.method() !== "GET" &&
        ![
          "/api/v1/sec/companies/search",
          "/api/v1/sec/filings/search",
          "/api/v1/sec/filings/documents",
        ].includes(path)
      )
        writes.push(path);
    });
    await page.route("**" + limits, (route) =>
      route.fulfill({
        json: {
          ...ready,
          max_items: 2,
          enabled_formats: ["pdf", "html"],
          html_max_bytes: 4194304,
        },
      }),
    );
    await panel.getByRole("button", { name: "Check again" }).click();
    await expect(panel.getByText("Import service ready")).toBeVisible();
    const older = {
      ...second,
      primary_document: "quarter.htm",
      is_selectable_for_discovery: true,
    };
    await page.route(search, (route) => {
      const query = route.request().postDataJSON();
      return route.fulfill({
        json:
          query.cik !== cik
            ? { status: "complete", items: [] }
            : query.after
              ? { status: "complete", items: [older] }
              : { status: "more_available", items: [first], next_cursor: next },
      });
    });
    await page.route(documents, (route) => {
      const ref = route.request().postDataJSON();
      requests.push(ref);
      return route.fulfill({
        json:
          ref.accession_number === first.accession_number
            ? attachments
            : [
                {
                  ...report,
                  accession_number: older.accession_number,
                  filename: older.primary_document,
                  document_type: older.form,
                },
              ],
      });
    });
    await panel.getByLabel("Company name, ticker or CIK").fill("EX");
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const annual = panel.getByRole("button", { name: /Documents.*10-K/ });
    await expect(annual).toBeVisible();
    expect(requests).toEqual([]);
    await annual.click();
    const slides = panel.getByRole("checkbox", { name: /EX-99.2/ });
    await slides.check();
    await expect(
      panel.getByRole("checkbox", { name: /EX-99.1/ }),
    ).not.toBeChecked();
    const cover = panel.getByRole("checkbox", { name: /annual.htm/ });
    await expect(cover).not.toBeChecked();
    await annual.click();
    await panel.getByRole("button", { name: "Load more filings" }).click();
    await panel.getByRole("button", { name: /Documents.*10-Q/ }).click();
    await panel.getByRole("checkbox", { name: /quarter.htm/ }).check();
    await annual.click();
    await expect(slides).toBeChecked();
    await expect(cover).toBeDisabled();
    expect(requests).toEqual(
      [first, older].map(({ cik, accession_number, filing_date }) => ({
        cik,
        accession_number,
        filing_date,
      })),
    );
    await panel.getByLabel("Filed from").fill("2026-01-01");
    await panel.getByRole("button", { name: "Apply filters" }).click();
    await annual.click();
    await expect(slides).toBeChecked();
    const summary = panel.getByText("Selected documents · 2", { exact: true });
    await summary.click();
    await panel.getByRole("button", { name: /Remove.*quarter.htm/ }).click();
    await expect(cover).toBeEnabled();
    await cover.check();
    await panel.getByRole("button", { name: "Change company" }).click();
    await panel.getByText("Example Services").click();
    await expect(panel.getByText(/No filings match/)).toBeVisible();
    await expect(summary).toBeVisible();
    await panel.getByRole("button", { name: "Clear selection" }).click();
    await expect(panel.getByText(/Selected documents/)).toHaveCount(0);
    expect(writes).toEqual([]);
  });

  test("read-only indexes recover from throttling and keep non-importable rows disabled", async ({
    page,
  }) => {
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route(search, (route) =>
      route.fulfill({ json: { status: "complete", items: [first, second] } }),
    );
    const responses = [
      { status: 429 },
      { json: attachments.map((doc) => ({ ...doc, importable: false })) },
    ];
    await page.route(documents, (route) => route.fulfill(responses.shift()!));
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const expand = panel.getByRole("button", { name: /Documents/ });
    await expect(expand).toHaveCount(1);
    await expand.click();
    await expect(panel.getByText(/too many requests/)).toBeVisible();
    await panel.getByRole("button", { name: "Try again" }).click();
    await expect(
      panel.getByRole("checkbox", { name: /EX-99.2/ }),
    ).toBeDisabled();
    await expect(panel.getByText("Browsing only", { exact: true })).toHaveCount(
      3,
    );
    await expect(panel.getByText(/Selected documents/)).toHaveCount(0);
  });

  test("collapsing an index cancels the request and a late response cannot replace a new one", async ({
    page,
  }) => {
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route(search, (route) =>
      route.fulfill({ json: { status: "complete", items: [first] } }),
    );
    let calls = 0;
    await page.route(documents, async (route) => {
      if (++calls === 1) {
        await wait;
        return route.fulfill({ json: attachments });
      }
      return route.fulfill({ json: [] });
    });
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const button = panel.getByRole("button", { name: /Documents/ });
    const pending = page.waitForRequest(documents);
    await button.click();
    const request = await pending;
    const cancelled = page.waitForEvent(
      "requestfailed",
      (value) => value === request,
    );
    await button.click();
    await button.click();
    await expect(panel.getByText(/No primary document/)).toBeVisible();
    release();
    await cancelled;
    await expect(panel.getByText(/Quarterly presentation/)).toHaveCount(0);
  });

  test("confirm the issuer before browsing, apply inclusive dates and continue across both cursor types", async ({
    page,
  }) => {
    const requests: unknown[] = [];
    const responses = [
      { status: "complete", items: [first] },
      { status: "more_available", items: [first], next_cursor: next },
      partial,
      { status: "complete", items: [second] },
    ];
    await page.route(search, (route) => {
      requests.push(route.request().postDataJSON());
      return route.fulfill({ json: responses.shift() });
    });
    const panel = page.getByRole("region", { name: "Company filings" });
    await panel.getByLabel("Company name, ticker or CIK").press("Enter");
    await expect(panel.getByText("Example Services")).toBeVisible();
    await expect(panel.getByText("EX-B")).toHaveCount(2);
    expect(requests).toEqual([]);
    await panel.getByRole("button", { name: /Example Industries/ }).click();
    await expect(panel.getByText("2025-12-31")).toBeVisible();
    for (const form of ["10-K", "10-Q", "8-K", "20-F", "6-K"])
      await expect(
        panel.getByRole("checkbox", { name: form, exact: true }),
      ).toBeAttached();
    await panel.getByText("10-K", { exact: true }).first().click();
    await panel.getByText("10-Q", { exact: true }).first().click();
    await panel.getByLabel("Filed from").fill("2026-04-01");
    await panel.getByLabel("Filed through").fill("2026-03-01");
    const apply = panel.getByRole("button", { name: "Apply filters" });
    await expect(apply).toBeDisabled();
    await panel.getByLabel("Filed from").fill("2026-02-01");
    await apply.click();
    await panel.getByRole("button", { name: "Load more filings" }).click();
    await expect(panel.getByText(/Older filings/)).toBeVisible();
    await expect(
      panel.getByText(first.accession_number, { exact: false }),
    ).toBeVisible();
    await panel.getByRole("button", { name: "Continue search" }).click();
    await expect(panel.getByText("Primary document unavailable")).toBeVisible();
    await expect(panel.getByText(/Filings shown · 2/)).toBeVisible();
    await expect(panel.getByText(/Older filings/)).toHaveCount(0);
    const filters = {
      ...initial,
      forms: ["10-K", "10-Q"],
      filed_from: "2026-02-01",
      filed_to: "2026-03-01",
    };
    expect(requests).toEqual([
      initial,
      filters,
      { ...filters, after: next },
      { ...filters, continuation_cursor: token },
    ]);
  });

  test("empty history prefixes, expired searches and throttling require explicit recovery", async ({
    page,
  }) => {
    const requests: unknown[] = [];
    const responses = [
      { json: partial },
      { status: 409 },
      { status: 429 },
      { json: { status: "complete", items: [] } },
    ];
    await page.route(search, (route) => {
      requests.push(route.request().postDataJSON());
      return route.fulfill(responses.shift()!);
    });
    const panel = page.getByRole("region", { name: "Company filings" });
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    await panel.getByRole("button", { name: "Continue search" }).click();
    await panel.getByRole("button", { name: "Restart search" }).click();
    await expect(panel.getByText(/too many requests/)).toBeVisible();
    await panel.getByRole("button", { name: "Try again" }).click();
    await expect(panel.getByText(/No filings match/)).toBeVisible();
    expect(requests).toEqual([
      initial,
      { ...initial, continuation_cursor: token },
      initial,
      initial,
    ]);
  });

  test("changing issuer cancels a stale filing request and editing the term clears old matches", async ({
    page,
  }) => {
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(search, async (route) => {
      await wait;
      await route.fulfill({ json: { status: "complete", items: [first] } });
    });
    const panel = page.getByRole("region", { name: "Company filings" });
    const submit = panel.getByRole("button", { name: "Search companies" });
    await submit.click();
    const pending = page.waitForRequest(search);
    await panel.getByText("Example Industries").click();
    const request = await pending;
    const cancelled = page.waitForEvent(
      "requestfailed",
      (value) => value === request,
    );
    await panel.getByRole("button", { name: "Change company" }).click();
    await panel.getByLabel("Company name, ticker or CIK").fill("Unknown");
    await expect(panel.getByText("Example Industries")).toHaveCount(0);
    await page.route(lookup, (route) =>
      route.fulfill({ json: { total: 0, items: [] } }),
    );
    await submit.click();
    await expect(panel.getByText(/No companies found/)).toBeVisible();
    release();
    await cancelled;
    await expect(
      panel.getByText(first.accession_number, { exact: false }),
    ).toHaveCount(0);
  });
});
