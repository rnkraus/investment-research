import { expandDocumentGroup } from "./document-groups";
import { expect, test, type Page, type Request } from "@playwright/test";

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
  const info = panel.getByRole("button", { name: "Import information" });
  await expect(panel.getByText("Import service ready")).toHaveCount(0);
  await expect(panel.getByRole("tooltip")).toBeHidden();
  await info.focus();
  await expect(panel.getByText("PDF", { exact: true })).toBeVisible();
  await expect(panel.getByText("100", { exact: true })).toBeVisible();
  await expect(panel.getByText("HTML size limit")).toBeHidden();
  response.json = {
    ...ready,
    enabled_formats: ["pdf", "html"],
    html_max_bytes: 4194304,
  };
  await refresh.click();
  await info.hover();
  await expect(panel.getByRole("tooltip")).toBeVisible();
  await expect(panel.getByText("PDF · HTML")).toBeVisible();
  await expect(panel.getByText("4,194,304 bytes")).toBeVisible();
  await expect(panel.getByText(/may incur indexing costs/)).toBeVisible();
  await refresh.hover();
  await expect(panel.getByRole("tooltip")).toBeHidden();
});

test("closing the panel cancels the pending check and reopening reads fresh limits", async ({
  page,
}) => {
  let unblock!: () => void;
  const wait = new Promise<void>((resolve) => {
    unblock = resolve;
  });
  let pending = true;
  const held: Request[] = [];
  await page.route("**" + limits, async (route) => {
    if (pending) {
      held.push(route.request());
      await wait;
      return route.fulfill({ status: 404 });
    }
    await route.fulfill({ json: ready });
  });
  await page.goto("/");
  const open = page.getByRole("button", { name: "New document" });
  await open.click();
  await page.getByText("SEC EDGAR", { exact: true }).click();
  await expect(page.getByText(/Checking SEC EDGAR/)).toBeVisible();
  // Development mode may abort an initial effect before its request reaches
  // the route. Observe the actual in-flight check that closing must cancel.
  await expect.poll(() => held.some((r) => !r.failure())).toBe(true);
  const request = held.filter((r) => !r.failure()).at(-1);
  expect(request).toBeDefined();
  const cancelled = page.waitForEvent("requestfailed", (r) => r === request);
  await page.getByRole("button", { name: "Close import" }).click();
  pending = false;
  await open.click();
  await expect(
    page.getByRole("button", { name: "Import information" }),
  ).toBeVisible();
  unblock();
  await cancelled;
  await expect(
    page.getByRole("button", { name: "Import information" }),
  ).toBeVisible();
});

test.describe("SEC discovery", () => {
  const cik = "0000000042";
  const company = {
    saved_group: null,
    suggestions: [],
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
    archive_status: null,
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

  const imports = "**/api/v1/sec/imports";
  const accepted = { import_id: "10000000-0000-4000-8000-000000000001" };
  const enabled = {
    ...ready,
    enabled_formats: ["pdf", "html"],
    html_max_bytes: 4194304,
  };

  async function review(page: Page) {
    await page
      .context()
      .route(statusPath, (route) => route.fulfill({ json: completed }));
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route("**" + limits, (route) =>
      route.fulfill({ json: enabled }),
    );
    await page.route(search, (route) =>
      route.fulfill({ json: { status: "complete", items: [first] } }),
    );
    await page.route(documents, (route) =>
      route.fulfill({ json: attachments }),
    );
    await panel.getByRole("button", { name: "Check again" }).click();
    await expect(
      panel.getByRole("button", { name: "Import information" }),
    ).toBeVisible();
    await panel.getByLabel("Company name, ticker or CIK").fill("EX");
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    await panel.getByRole("button", { name: /Documents.*10-K/ }).click();
    await panel.getByRole("checkbox", { name: /EX-99.2/ }).check();
    await panel.getByRole("checkbox", { name: /annual.htm/ }).check();
    await panel.getByRole("button", { name: "Review import" }).click();
    await expect(
      panel.locator("details").getByText(/slides.htm/),
    ).toBeVisible();
    return panel;
  }

  const statusPath = imports + "/" + accepted.import_id;
  const baseItem = {
    position: 0,
    attempts: 1,
    manual_recoveries: 0,
    retry_at: null,
    can_retry: false,
    processing_state: null,
    label: {
      cik,
      accession_number: first.accession_number,
      filing_date: first.filing_date,
      sequence: "3",
      document_type: "EX-99.2",
    },
  };
  const saved = {
    ...baseItem,
    status: "CAPTURED",
    document_id: "20000000-0000-4000-8000-000000000001",
    document_version_id: "30000000-0000-4000-8000-000000000001",
    processing_state: "SEARCHABLE",
  };
  const existing = {
    ...saved,
    position: 1,
    status: "ALREADY_PRESENT",
    document_id: "20000000-0000-4000-8000-000000000002",
    document_version_id: "30000000-0000-4000-8000-000000000002",
    label: { ...baseItem.label, sequence: "1", document_type: "10-K" },
  };
  const counts = {
    captured: 1,
    already_present: 1,
    running: 0,
    pending: 0,
    retry_wait: 0,
    failed: 0,
  };
  const completed = {
    ...accepted,
    status: "COMPLETED",
    counts,
    items: [saved, existing],
  };

  for (const scenario of ["10-Q", "6-K", "two exhibits", "cancel"]) {
    test("SEC desktop acceptance · " + scenario, async ({ page }) => {
      const panel = page.getByRole("region", { name: "Company filings" });
      const foreign = { ...first, form: "6-K", primary_document: "cover.htm" };
      const quarter = {
        ...second,
        primary_document: "quarter.htm",
        is_selectable_for_discovery: true,
      };
      const filings = [foreign, quarter];
      const writes: unknown[] = [];
      const picks =
        scenario === "10-Q"
          ? [[quarter, 1] as const]
          : scenario === "6-K"
            ? [[foreign, 3] as const]
            : [[foreign, 3] as const, [quarter, 2] as const];
      const expected = picks.map(([filing, sequence]) => ({
        cik,
        accession_number: filing.accession_number,
        filing_date: filing.filing_date,
        sequence,
        document_type:
          sequence === 1 ? filing.form : sequence === 2 ? "EX-99.1" : "EX-99.2",
        filename:
          sequence === 1
            ? "quarter.htm"
            : sequence === 2
              ? "results.htm"
              : "slides.htm",
      }));
      await page.route("**" + limits, (route) =>
        route.fulfill({ json: enabled }),
      );
      await page.route(search, (route) =>
        route.fulfill({ json: { status: "complete", items: filings } }),
      );
      await page.route(documents, (route) => {
        const { accession_number } = route.request().postDataJSON();
        const filing = filings.find(
          (f) => f.accession_number === accession_number,
        )!;
        return route.fulfill({
          json: attachments.map((doc) => ({
            ...doc,
            accession_number,
            ...(doc.primary
              ? {
                  filename: filing.primary_document,
                  document_type: filing.form,
                }
              : {}),
          })),
        });
      });
      await page.route(imports, (route) => {
        writes.push(route.request().postDataJSON().selections);
        return route.fulfill({ status: 202, json: accepted });
      });
      await page.route(statusPath, (route) =>
        route.fulfill({
          json: {
            ...completed,
            counts: {
              ...counts,
              captured: expected.length,
              already_present: 0,
            },
            items: expected.map(
              (
                { sequence, cik, accession_number, filing_date, document_type },
                position,
              ) => ({
                ...(position ? existing : saved),
                status: "CAPTURED",
                position,
                label: {
                  cik,
                  accession_number,
                  filing_date,
                  document_type,
                  sequence: String(sequence),
                },
              }),
            ),
          },
        }),
      );
      await panel.getByRole("button", { name: "Check again" }).click();
      await expect(
        panel.getByRole("button", { name: "Import information" }),
      ).toBeVisible();
      await panel.getByLabel("Company name, ticker or CIK").fill("EX");
      await panel.getByRole("button", { name: "Search companies" }).click();
      await panel.getByText("Example Industries").click();
      for (const [filing, sequence] of picks) {
        const toggle = panel.getByRole("button", {
          name: new RegExp("Documents.*" + filing.form),
        });
        await toggle.click();
        const file =
          sequence === 1
            ? /quarter\.htm/
            : sequence === 2
              ? /results\.htm/
              : /slides\.htm/;
        await panel.getByRole("checkbox", { name: file }).check();
        await toggle.click();
      }
      await panel.getByRole("button", { name: "Review import" }).click();
      await expect(
        panel.getByRole("button", { name: "Confirm import" }),
      ).toBeEnabled();
      expect(writes).toEqual([]);
      if (scenario === "cancel") {
        await page.getByRole("button", { name: "Close import" }).click();
        await expect(panel).toBeHidden();
        expect(writes).toEqual([]);
        return;
      }
      await panel.getByRole("button", { name: "Confirm import" }).click();
      await expect(
        panel
          .getByRole("region", { name: "Import progress" })
          .getByText(
            "Searchable · " + expected.length + " / " + expected.length,
          ),
      ).toBeVisible();
      expect(writes).toEqual([expected]);
    });
  }

  async function confirm(page: Page) {
    const panel = await review(page);
    const writes: string[] = [];
    await page.route(imports, (route) => {
      writes.push(route.request().method());
      return route.fulfill({ status: 202, json: accepted });
    });
    await panel.getByRole("button", { name: "Confirm import" }).click();
    return {
      progress: panel.getByRole("region", { name: "Import progress" }),
      writes,
    };
  }

  const recordedAt = "2026-03-01T10:00:00Z";
  const htmlEntry = {
    document_id: saved.document_id,
    document_version_id: saved.document_version_id,
    title: "Synthetic filing",
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/html",
    original_url: null,
    byte_size: 1200,
    created_at: recordedAt,
    captured_at: recordedAt,
    published_at: null,
    available_at: null,
    processing: {
      processing_run_id: "40000000-0000-4000-8000-000000000001",
      document_version_id: saved.document_version_id,
      state: "SEARCHABLE",
      error_summary: null,
    },
  };
  test("SEC reprocessing requires confirmation, recovers a lost reply and keeps search available", async ({
    page,
  }) => {
    const active = htmlEntry.processing.processing_run_id;
    const next = "40000000-0000-4000-8000-000000000099";
    let posts = 0,
      finished = false,
      budget = 0;
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [{ ...htmlEntry, html_chat_enabled: true }],
          html_filter_enabled: true,
          next_cursor: null,
        },
      }),
    );
    await page.route(
      "/api/v1/processing-runs/by-version/" +
        htmlEntry.document_version_id +
        "/reprocess",
      (route) => {
        if (route.request().method() === "POST") {
          expect(route.request().postDataJSON()).toEqual({
            expected_run: active,
            expected_parser: "v3.10",
            request_id: expect.stringMatching(/^[0-9a-f-]{36}$/),
          });
          posts++;
          return route.abort("failed");
        }
        return route.fulfill({
          json: {
            document_version_id: htmlEntry.document_version_id,
            active_run_id: finished ? next : active,
            pending_run_id: posts && !finished ? next : null,
            current_parser: finished ? "v3.10" : "v3.9",
            target_parser: "v3.10",
            upgrade_available: !finished,
            original_bytes: 1200,
            published_blocks: 42,
            withheld_blocks: 2,
            monthly_limit_micro_usd: 2000000,
            remaining_micro_usd: budget,
            preview_cost_micro_usd: 0,
            can_submit: budget > 0 && !posts,
          },
        });
      },
    );
    await page.reload();
    await expandDocumentGroup(page);
    await page
      .getByRole("button", { name: "Synthetic filing", exact: true })
      .click();
    const info = page.getByTestId("document-info");
    const open = info.getByRole("button", { name: "Preview reprocessing" });
    const confirm = info.getByRole("button", { name: "Confirm reprocessing" });
    await open.click();
    await expect(info).toContainText("No monthly budget remaining");
    await expect(confirm).toHaveCount(0);
    await info.getByRole("button", { name: "Close", exact: true }).click();
    budget = 1000000;
    await open.click();
    await expect(info).toContainText("42 published");
    await expect(info).toContainText("Embedding charges may apply");
    await info.getByRole("button", { name: "Cancel", exact: true }).click();
    await open.click();
    await expect(confirm).toBeEnabled();
    expect(posts).toBe(0);
    await confirm.click();
    await expect(info).toContainText("Reprocessing in progress");
    await expect(info).toContainText("Searchable");
    await expect(confirm).toHaveCount(0);
    finished = true;
    await expect(info).toContainText("Reprocessing complete");
    await expect(info).toContainText("already uses the latest parser");
    expect(posts).toBe(1);
  });

  test("SEC reading view searches across pages and shows withheld ranges", async ({
    page,
  }) => {
    const duplicateKeys: string[] = [];
    page.on("console", (message) => {
      if (message.text().includes("two children with the same key"))
        duplicateKeys.push(message.text());
    });
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [htmlEntry],
          html_filter_enabled: true,
          next_cursor: null,
        },
      }),
    );
    const url =
      "/api/v1/document-versions/" +
      htmlEntry.document_version_id +
      "/reading/" +
      htmlEntry.processing.processing_run_id;
    await page.route("**" + url + "*", (route) => {
      const n = Number(
        new URL(route.request().url()).searchParams.get("page") ?? 0,
      );
      return route.fulfill({
        json: {
          document_version_id: htmlEntry.document_version_id,
          processing_run_id: htmlEntry.processing.processing_run_id,
          parser: "sec-text-v3.11",
          page: n,
          pages: 2,
          published_blocks: 3,
          withheld_blocks: 4,
          omitted_images: 1,
          previous_ordinal: n ? 1 : -1,
          blocks: [
            n
              ? {
                  ordinal: 3,
                  kind: "TABLE",
                  cell: [1, 2, 3],
                  text: "Revenue $500",
                  continues_paragraph: false,
                }
              : {
                  ordinal: 1,
                  kind: "PARAGRAPH",
                  cell: null,
                  text: "Revenue " + "detail ".repeat(500),
                  continues_paragraph: false,
                },
            ...(n
              ? [
                  {
                    ordinal: 5,
                    kind: "PARAGRAPH",
                    cell: null,
                    text: "Revenue disclaimer",
                    continues_paragraph: false,
                    standard_section: true,
                  },
                ]
              : []),
          ],
        },
      });
    });
    await page.reload();
    await expandDocumentGroup(page);
    await page
      .getByRole("button", { name: "Synthetic filing", exact: true })
      .click();
    await page.getByRole("button", { name: "Open reading view" }).click();
    const dialog = page.getByRole("dialog", { name: "SEC reading view" });
    await dialog.getByRole("searchbox").fill("revenue");
    await expect(dialog.getByRole("status")).toHaveText("1 of 2");
    await dialog.getByRole("button", { name: "Next match" }).click();
    await expect(dialog.getByRole("status")).toHaveText("2 of 2");
    await expect(dialog.locator("mark")).toBeInViewport();
    await expect(dialog.getByRole("table")).toHaveCount(0);
    const cell = dialog.getByTitle("Table 1 · Row 2 · Cell 3");
    await expect(cell).toHaveText("Revenue $500");
    await expect(cell.locator("mark")).toHaveText("Revenue");
    expect(duplicateKeys).toEqual([]);
    // Include a gap immediately before the collapsed disclaimer and one after it.
    const gaps = dialog.getByText("1 text block omitted here");
    await expect(gaps).toHaveCount(4);
    const toggle = dialog.getByRole("checkbox", {
      name: "Show standard sections",
    });
    await expect(dialog).not.toContainText("disclaimer");
    await toggle.check();
    await expect(dialog.getByRole("status")).toHaveText("1 of 3");
    await expect(dialog).toContainText("disclaimer");
    await expect(gaps).toHaveCount(4);
    await toggle.uncheck();
    await expect(dialog.getByRole("status")).toHaveText("1 of 2");
    await expect(dialog).not.toContainText("disclaimer");
    await expect(gaps).toHaveCount(4);
    await dialog.getByRole("searchbox").fill("detail Revenue");
    await expect(dialog.getByRole("status")).toHaveText("No matches");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  });

  const note = {
    ...htmlEntry,
    document_id: existing.document_id,
    document_version_id: existing.document_version_id,
    title: "Prior note",
    media_type: "text/plain",
    original_url: `/api/v1/documents/${existing.document_id}/versions/${existing.document_version_id}/original`,
    processing: {
      ...htmlEntry.processing,
      document_version_id: existing.document_version_id,
    },
  };

  test("sidebar combines a ticker alias with its issuer and preserves upload titles", async ({
    page,
  }) => {
    const issuer = {
      company_id: "20000000-0000-4000-8000-000000000001",
      name: "ADVANCED MICRO DEVICES, INC.",
      ticker: "AMD",
      created_at: recordedAt,
    };
    const alias = {
      ...issuer,
      company_id: "20000000-0000-4000-8000-000000000002",
      name: "AMD",
    };
    const title = "8-K · EX-99.1 · 2026-03-01";
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [
            { ...htmlEntry, companies: [issuer], sec_sidebar_title: title },
            { ...note, companies: [alias] },
          ],
          next_cursor: null,
          html_filter_enabled: true,
        },
      }),
    );
    await page.reload();
    await page
      .getByTitle("Advanced Micro Devices (AMD)", { exact: true })
      .click();
    const group = page.getByRole("checkbox", {
      name: "Select group: Advanced Micro Devices (AMD)",
    });
    await group.check();
    for (const label of [title, note.title]) {
      const row = page.getByRole("listitem").filter({
        has: page.getByRole("button", { name: label, exact: true }),
      });
      await expect(row.getByText("AMD", { exact: true })).toBeVisible();
      await expect(row.getByRole("checkbox")).toBeChecked();
    }
    await group.uncheck();
    await expect(
      page.getByRole("checkbox", { name: "Select document: Prior note" }),
    ).not.toBeChecked();
  });

  test("a company group leaves out the company and the open document names it", async ({
    page,
  }) => {
    const issuer = {
      company_id: "20000000-0000-4000-8000-000000000001",
      name: "Cedar Grove",
      ticker: "CDRG",
      created_at: recordedAt,
    };
    const filing = "8-K · EX-99.1 · 2026-03-01";
    const named = {
      ...htmlEntry,
      title: "CDRG · 2026-03-01 · Material Agreement · 8-K · EX-99.1",
      sec_title: "Material Agreement",
      sec_sidebar_title: filing,
    };
    let companies = [issuer];
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [{ ...named, companies }],
          next_cursor: null,
          html_filter_enabled: true,
        },
      }),
    );
    await page.reload();
    await page.getByTitle("Cedar Grove (CDRG)", { exact: true }).click();
    const row = page.getByRole("button", {
      name: `${named.sec_title} · ${filing}`,
      exact: true,
    });
    await expect(row).toHaveText(`${named.sec_title}${filing}`);
    await expect(row).toHaveAttribute("title", named.title);
    await row.click();
    await expect(
      page.getByRole("heading", { name: named.title, exact: true }),
    ).toBeVisible();

    // Without a company above it the short title would not say whose agreement it is.
    companies = [];
    await page.reload();
    await expandDocumentGroup(page);
    await expect(
      page.getByRole("button", { name: filing, exact: true }),
    ).toBeVisible();
    await expect(page.getByText(named.sec_title, { exact: true })).toHaveCount(
      0,
    );
  });

  test("a captured SEC filing refreshes the archive across pages without changing the question, selected version or focus", async ({
    page,
  }) => {
    let captured = false;
    const pages: string[] = [];
    await page.route("**/api/v1/documents?*", (route) => {
      const after = new URL(route.request().url()).searchParams.get(
        "after_document_id",
      );
      if (captured) pages.push(after ?? "first");
      const firstPage = captured && !after;
      return route.fulfill({
        json: {
          items: firstPage ? [htmlEntry] : [note],
          next_cursor: firstPage
            ? { created_at: recordedAt, document_id: htmlEntry.document_id }
            : null,
          html_filter_enabled: true,
        },
      });
    });
    await page.route(statusPath, (route) => {
      captured = true;
      return route.fulfill({ json: completed });
    });
    await page.reload();
    await expandDocumentGroup(page);
    const selected = page.getByRole("checkbox", {
      name: "Select document: Prior note",
    });
    const focus = page.getByRole("button", { name: "Focus: Prior note" });
    await selected.check();
    await focus.click();
    await page.getByLabel("Research question").fill("What did management say?");
    await page.getByRole("button", { name: "New document" }).click();
    await page.getByText("SEC EDGAR", { exact: true }).click();
    const { progress } = await confirm(page);
    await expect(progress.getByText("Searchable · 2 / 2")).toBeVisible();
    await expect.poll(() => pages).toEqual(["first", htmlEntry.document_id]);
    await expandDocumentGroup(page);
    await expect(selected).toBeChecked();
    await expect(focus).toHaveAttribute("aria-pressed", "true");
    await expect(
      page.getByRole("checkbox", { name: "Select document: Synthetic filing" }),
    ).not.toBeChecked();
    await progress.getByRole("button", { name: "Refresh status" }).click();
    await expect(
      progress.getByRole("button", { name: "Refresh status" }),
    ).toBeEnabled();
    await page.getByRole("button", { name: "Close import" }).click();
    await expect(page.getByLabel("Research question")).toHaveValue(
      "What did management say?",
    );
    expect(pages).toEqual(["first", htmlEntry.document_id]);
  });

  test("a searchable HTML filing with chat enabled can be selected and focused", async ({
    page,
  }) => {
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              ...htmlEntry,
              html_chat_enabled: true,
              sec_dates: {
                filing_date: "2026-02-05",
                acceptance_datetime: "2026-02-05T21:32:00Z",
              },
            },
          ],
          html_filter_enabled: true,
          next_cursor: null,
        },
      }),
    );
    await page.reload();
    await expandDocumentGroup(page);
    await page
      .getByRole("checkbox", { name: "Select document: Synthetic filing" })
      .check();
    const focus = page.getByRole("button", { name: "Focus: Synthetic filing" });
    await focus.click();
    await expect(focus).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText(/Deselect HTML documents/)).toHaveCount(0);
    await page
      .getByLabel("Research question")
      .fill("What did the filing report?");
    await expect(
      page.getByRole("button", { name: "Ask the archive", exact: true }),
    ).toBeEnabled();
    await page
      .getByRole("button", { name: "Synthetic filing", exact: true })
      .click();
    const info = page.getByTestId("document-info");
    await expect(info).toContainText("can be used in chat");
    const dates = info.locator("dl").first();
    await expect(dates.locator("dt")).toHaveText([
      "Filed with SEC",
      "Accepted by SEC",
      "Captured",
    ]);
    await expect(dates.locator("dd")).toHaveText([
      "2026-02-05",
      "2026-02-05 16:32 ET",
      recordedAt.slice(0, 10),
    ]);
    await expect(
      page.getByRole("button", { name: "Open original" }),
    ).toHaveCount(0);
    const read = info.getByRole("button", { name: "Open reading view" });
    const preview = info.getByRole("button", { name: "Preview reprocessing" });
    await expect(read).toBeVisible();
    await expect(preview).toBeVisible();
    await expect(preview).toBeInViewport();
    expect((await read.boundingBox())!.y).toBe(
      (await preview.boundingBox())!.y,
    );

    await page.setViewportSize({ width: 375, height: 812 });
    await expect(preview).toBeInViewport();
    await expect(dates.getByText("2026-02-05 16:32 ET")).toBeInViewport();
    const primary = (await read.boundingBox())!;
    const secondary = (await preview.boundingBox())!;
    expect(secondary.y).toBeGreaterThanOrEqual(primary.y + primary.height);
    expect(secondary.width).toBe(primary.width);
    const category = info.getByRole("combobox", { name: "Document category" });
    await expect(category).toBeVisible();
    await info.getByText("Document details", { exact: true }).click();
    await expect(category).toBeHidden();
    await info.getByText("Edit source attribution", { exact: true }).click();
    await expect(
      info.getByRole("button", { name: "Save source attribution" }),
    ).toBeVisible();
    expect(await info.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
      true,
    );
  });

  test("HTML has a gated server filter and inert archive details and matches without original links", async ({
    page,
  }) => {
    const originals: string[] = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/original")) originals.push(request.url());
    });
    const formats: (string | null)[] = [];
    await page.route("**/api/v1/documents?*", (route) => {
      const format = new URL(route.request().url()).searchParams.get(
        "media_type",
      );
      formats.push(format);
      return route.fulfill({
        json: {
          items: format ? [htmlEntry] : [htmlEntry, note],
          html_filter_enabled: true,
          next_cursor: null,
        },
      });
    });
    await page.route("**/api/v1/archive-search", (route) =>
      route.fulfill({
        json: {
          companies: [],
          has_more: false,
          documents: [
            {
              ...htmlEntry,
              document_id: note.document_id,
              title: "Unloaded HTML title",
              original_available: false,
            },
          ],
          items: [
            {
              ...htmlEntry,
              chunk_id: htmlEntry.processing.processing_run_id,
              source_locator_kind: "HTML_BLOCK",
              page_number: null,
              passage: "Quarterly <b>revenue</b> grew.",
            },
          ],
        },
      }),
    );
    await page.reload();
    await page.getByLabel("Source format").selectOption("text/html");
    await expect.poll(() => formats.at(-1)).toBe("text/html");
    await expandDocumentGroup(page);
    const list = page.getByTestId("documents-scroll");
    await expect(list.getByText("Prior note")).toHaveCount(0);
    await expect(
      list.getByRole("button", { name: "Focus: Synthetic filing" }),
    ).toBeDisabled();
    const select = list.getByRole("checkbox", {
      name: "Select document: Synthetic filing",
    });
    await select.check();
    await expect(page.getByText(/Deselect HTML documents/)).toBeVisible();
    await select.uncheck();
    await list
      .getByRole("button", { name: "Actions for Synthetic filing" })
      .click();
    await expect(list.getByText("Open original")).toHaveCount(0);
    await expect(list.getByRole("link")).toHaveCount(0);
    await list
      .getByRole("button", { name: "Synthetic filing", exact: true })
      .click();
    const info = page.getByTestId("document-info");
    await expect(info).toContainText("SEC HTML");
    await expect(info).toContainText("The original HTML stays in the archive");
    await expect(
      page.getByRole("button", { name: "Open original" }),
    ).toHaveCount(0);
    await page.getByRole("button", { name: "Close document" }).click();
    await page
      .getByRole("button", { name: "Search archive", exact: true })
      .click();
    await page.getByLabel("Ticker, title, or keywords").fill("revenue");
    await page.getByRole("button", { name: "Find matches" }).click();
    const results = page.getByRole("region", {
      name: "Archive search results",
    });
    await expect(results).toContainText("Unloaded HTML title");
    await expect(results).toContainText("Quarterly <b>revenue</b> grew.");
    await expect(results.getByRole("link")).toHaveCount(0);
    expect(originals).toEqual([]);
  });

  const exhausted = {
    ...baseItem,
    position: 4,
    attempts: 3,
    status: "FAILED",
    error: "ATTEMPTS_EXHAUSTED",
    can_retry: true,
  };
  const recoverable = {
    ...accepted,
    status: "PARTIAL",
    counts: { ...counts, already_present: 0, failed: 1 },
    items: [saved, { ...exhausted, label: existing.label }],
  };
  const summary = {
    ...accepted,
    status: recoverable.status,
    counts: recoverable.counts,
    label: saved.label,
    created_at: "2026-03-01T10:00:00Z",
  };
  const retryPath = statusPath + "/retry";

  async function history(page: Page) {
    await page
      .getByRole("button", { name: "Recent imports", exact: true })
      .click();
    return page.getByRole("region", { name: "Recent imports" });
  }

  test("rediscover the accepted import after reload, retry one original position and refresh history", async ({
    page,
  }) => {
    let retried = false;
    const writes: unknown[] = [];
    await page.route(statusPath, (route) =>
      route.fulfill({ json: retried ? completed : recoverable }),
    );
    await page.route(retryPath, async (route) => {
      writes.push([route.request().method(), route.request().postDataJSON()]);
      retried = true;
      await route.fulfill({ status: 202, json: accepted });
    });
    const admission = await confirm(page);
    await expect(
      admission.progress.getByText(/Automatic attempts exhausted/),
    ).toBeVisible();
    await page.route(imports, (route) => {
      expect(route.request().method()).toBe("GET");
      return route.fulfill({
        json: [
          retried ? { ...summary, status: completed.status, counts } : summary,
        ],
      });
    });
    await page.reload();
    await page.getByRole("button", { name: "New document" }).click();
    await page.getByText("SEC EDGAR", { exact: true }).click();
    const recent = await history(page);
    await recent.getByRole("button", { name: /Some documents failed/ }).click();
    await expect(recent.getByRole("checkbox")).toHaveCount(1);
    const retry = recent.getByRole("button", { name: /Retry selected/ });
    await expect(retry).toBeDisabled();
    await recent.getByRole("checkbox", { name: /Document 5/ }).check();
    await retry.dblclick();
    await expect(recent.getByText("Searchable · 2 / 2")).toBeVisible();
    await expect(recent.getByRole("checkbox")).toHaveCount(0);
    await recent
      .getByRole("button", { name: "Back to recent imports" })
      .click();
    await expect(
      recent.getByRole("button", { name: /Import complete/ }),
    ).toBeVisible();
    expect(admission.writes).toEqual(["POST"]);
    expect(writes).toEqual([["POST", { positions: [4] }]]);
  });

  test("browse-only history handles unavailable jobs, list errors and an empty workspace without writes", async ({
    page,
  }) => {
    const calls: string[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/api/v1/sec/imports"))
        calls.push(request.method());
    });
    let mode = "error";
    await page.route(imports, (route) => {
      if (mode === "error") return route.fulfill({ status: 503, json: {} });
      return route.fulfill({
        json: mode === "empty" ? [] : [{ ...summary, label: null }],
      });
    });
    await page.route(statusPath, (route) =>
      route.fulfill(
        mode === "removed" ? { status: 404, json: {} } : { json: recoverable },
      ),
    );
    const recent = await history(page);
    await expect(recent.getByRole("alert")).toContainText("Couldn’t load");
    mode = "loaded";
    await recent.getByRole("button", { name: "Refresh list" }).click();
    await recent.getByRole("button", { name: /SEC import/ }).click();
    await expect(
      recent.getByText(/Automatic attempts exhausted/),
    ).toBeVisible();
    await expect(recent.getByRole("checkbox")).toHaveCount(0);
    await expect(
      recent.getByRole("button", { name: /Retry selected/ }),
    ).toHaveCount(0);
    mode = "removed";
    await recent.getByRole("button", { name: "Refresh status" }).click();
    await expect(recent.getByRole("alert")).toContainText(
      "no longer available",
    );
    mode = "empty";
    await recent
      .getByRole("button", { name: "Back to recent imports" })
      .click();
    await expect(recent.getByText(/No recent SEC imports/)).toBeVisible();
    expect(new Set(calls)).toEqual(new Set(["GET"]));
  });

  test("history preserves a reviewed draft and blocks retry if eligibility changes before submission", async ({
    page,
  }) => {
    const panel = await review(page);
    let stale = false;
    let writes = 0;
    await page.route(imports, (route) => route.fulfill({ json: [summary] }));
    await page.route(statusPath, (route) =>
      route.fulfill({ json: stale ? completed : recoverable }),
    );
    await page.route(retryPath, (route) => {
      writes++;
      return route.fulfill({ status: 409, json: {} });
    });
    const recent = await history(page);
    await recent.getByRole("button", { name: /Some documents failed/ }).click();
    await recent.getByRole("checkbox").check();
    stale = true;
    await recent.getByRole("button", { name: /Retry selected/ }).click();
    await expect(recent.getByText(/no longer eligible/)).toBeVisible();
    await expect(recent.getByText("Searchable · 2 / 2")).toBeVisible();
    await panel
      .getByRole("button", { name: "Back to import", exact: true })
      .click();
    await expect(
      panel.getByRole("button", { name: "Confirm import" }),
    ).toBeEnabled();
    await expect(
      panel.locator("details").getByText(/slides.htm/),
    ).toBeVisible();
    expect(writes).toBe(0);
  });

  test("a lost manual retry response resumes status reads and preserves the single manual allowance", async ({
    page,
  }) => {
    let writes = 0;
    await page.route(statusPath, (route) =>
      route.fulfill({
        json: writes
          ? {
              ...recoverable,
              items: [
                saved,
                {
                  ...exhausted,
                  can_retry: false,
                  attempts: 4,
                  manual_recoveries: 1,
                },
              ],
            }
          : recoverable,
      }),
    );
    await page.route(retryPath, (route) => {
      writes++;
      return route.abort("failed");
    });
    const { progress } = await confirm(page);
    await progress.getByRole("checkbox").check();
    await progress.getByRole("button", { name: /Retry selected/ }).click();
    await expect(progress.getByText(/retry may have started/)).toBeVisible();
    await expect(progress.getByText(/Attempts · 4/)).toBeVisible();
    await expect(progress.getByRole("checkbox")).toHaveCount(0);
    expect(writes).toBe(1);
  });

  const retryUrl =
    "/api/v1/processing-runs/by-version/" +
    saved.document_version_id +
    "/retry";
  const failedProcessing = {
    ...htmlEntry.processing,
    state: "FAILED",
    error_summary:
      "Embedding authentication failed. Check the document API key.",
    retry: {
      processing_run_id: htmlEntry.processing.processing_run_id,
      attempt: 1,
    },
  };
  const indexing = {
    ...failedProcessing,
    state: "INDEXING",
    error_summary: null,
    retry: null,
  };

  test("HTML recovery explains sparse text and follows a new run after a lost response", async ({
    page,
  }) => {
    const nextRun = "40000000-0000-4000-8000-000000000002";
    const command = { ...failedProcessing.retry, action: "reparse_html" };
    let sparse = true;
    let writes = 0;
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              ...htmlEntry,
              processing: {
                ...htmlEntry.processing,
                state: "FAILED",
                error_summary: "SEC HTML requires review",
              },
            },
          ],
          html_filter_enabled: true,
          next_cursor: null,
        },
      }),
    );
    await page.route(retryUrl, (route) => {
      if (route.request().method() === "POST") {
        expect(route.request().postDataJSON()).toEqual(command);
        writes++;
        return route.abort("failed");
      }
      if (writes)
        return route.fulfill({
          json: { ...indexing, state: "CAPTURED", processing_run_id: nextRun },
        });
      return route.fulfill({
        json: {
          ...failedProcessing,
          error_summary: sparse
            ? "Too little searchable text. Text in images is not supported yet."
            : "HTML formatting requires review before indexing.",
          retry: sparse ? null : command,
        },
      });
    });
    await page.route("/api/v1/processing-runs/" + nextRun, (route) =>
      route.fulfill({
        json: { ...htmlEntry.processing, processing_run_id: nextRun },
      }),
    );
    const info = page.getByTestId("document-info");
    const retry = info.getByRole("button", { name: "Retry processing" });
    async function openFailed() {
      await page.reload();
      await expandDocumentGroup(page);
      await page
        .getByRole("button", { name: "Synthetic filing", exact: true })
        .click();
    }
    await openFailed();
    await expect(info).toContainText("Text in images");
    await expect(retry).toHaveCount(0);
    sparse = false;
    await openFailed();
    await expect(info).toContainText("HTML formatting");
    await expect(info).toContainText("without another SEC download");
    await expect(info).toContainText("Embedding charges may apply");
    expect(writes).toBe(0);
    await retry.click();
    await expect(info).toContainText("Searchable");
    await expect(retry).toHaveCount(0);
    expect(writes).toBe(1);
  });

  test("document details recover a lost retry response without another write", async ({
    page,
  }) => {
    await page.route("**/api/v1/documents?*", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              ...htmlEntry,
              processing: {
                ...htmlEntry.processing,
                state: "FAILED",
                error_summary: "Dense indexing failed safely",
              },
            },
          ],
          html_filter_enabled: true,
          next_cursor: null,
        },
      }),
    );
    let writes = 0;
    await page.route(retryUrl, (route) => {
      if (route.request().method() === "POST") {
        writes++;
        return route.abort("failed");
      }
      return route.fulfill({ json: writes ? indexing : failedProcessing });
    });
    await page.route(
      "/api/v1/processing-runs/" + htmlEntry.processing.processing_run_id,
      (route) => route.fulfill({ json: htmlEntry.processing }),
    );
    await page.reload();
    await expandDocumentGroup(page);
    await page
      .getByRole("button", { name: "Synthetic filing", exact: true })
      .click();
    const info = page.getByTestId("document-info");
    await expect(info).toContainText("Check the document API key");
    const retry = info.getByRole("button", { name: "Retry processing" });
    await retry.click();
    await expect(info).toContainText("Searchable");
    await expect(retry).toHaveCount(0);
    expect(writes).toBe(1);
  });

  test("a retry keeps the open filing visible until closed under the failed filter", async ({
    page,
  }) => {
    let submitted = false;
    let filteredReads = 0;
    await page.route("**/api/v1/documents?*", (route) => {
      const filtered =
        new URL(route.request().url()).searchParams.get("processing_state") ===
        "FAILED";
      if (filtered) filteredReads++;
      const filing = {
        ...htmlEntry,
        processing: submitted ? htmlEntry.processing : failedProcessing,
      };
      return route.fulfill({
        json: {
          items: filtered ? (submitted ? [] : [filing]) : [filing, note],
          html_filter_enabled: true,
          next_cursor: null,
        },
      });
    });
    await page.route(retryUrl, (route) => {
      if (route.request().method() === "GET")
        return route.fulfill({ json: failedProcessing });
      expect(submitted).toBe(false);
      submitted = true;
      return route.fulfill({ status: 202, json: indexing });
    });
    await page.route(
      "/api/v1/processing-runs/" + htmlEntry.processing.processing_run_id,
      (route) => route.fulfill({ json: htmlEntry.processing }),
    );
    await page.reload();
    const question = page.getByLabel("Research question");
    await question.fill("Keep my draft");
    const filter = page.getByLabel("Processing status");
    await filter.selectOption("FAILED");
    await expect.poll(() => filteredReads).toBeGreaterThan(0);
    await expandDocumentGroup(page);
    const list = page.getByTestId("documents-scroll");
    const title = list.getByRole("button", {
      name: "Synthetic filing",
      exact: true,
    });
    await title.click();
    const info = page.getByTestId("document-info");
    await info.getByRole("button", { name: "Retry processing" }).click();
    await expect(info.getByText("Indexing", { exact: true })).toBeVisible();
    await expect(title).toHaveAttribute("aria-current", "page");
    await expect(info.getByText("Searchable", { exact: true })).toBeVisible();
    await expect(title).toBeVisible();
    await expect(
      list.getByRole("checkbox", { name: "Select group: Other sources" }),
    ).toBeDisabled();
    await expect(filter).toHaveValue("FAILED");
    await expect(question).toBeHidden();
    await page.getByRole("button", { name: "Close document" }).click();
    await expect(
      list.getByText("No saved documents match the current filters."),
    ).toBeVisible();
    await expect(title).toHaveCount(0);
    await expect(question).toHaveValue("Keep my draft");
    await expect(filter).toHaveValue("FAILED");
    await filter.selectOption("");
    await expandDocumentGroup(page);
    await expect(title).toBeVisible();
  });

  test("import progress keeps tracking processing after capture and distinguishes duplicates and indexing failures", async ({
    page,
  }) => {
    const retries: string[] = [];
    await page.route(retryUrl, (route) => {
      if (route.request().method() === "GET")
        return route.fulfill({ json: failedProcessing });
      retries.push(route.request().method());
      expect(route.request().postDataJSON()).toEqual(failedProcessing.retry);
      return route.fulfill({ status: 202, json: indexing });
    });
    const responses = [
      {
        ...accepted,
        status: "RUNNING",
        counts: { ...counts, captured: 0, running: 1 },
        items: [{ ...baseItem, status: "RUNNING" }, existing],
      },
      {
        ...completed,
        items: [{ ...saved, processing_state: "INDEXING" }, existing],
      },
      {
        ...completed,
        items: [{ ...saved, processing_state: "FAILED" }, existing],
      },
      completed,
    ];
    const reads: string[] = [];
    await page.route(statusPath, (route) => {
      reads.push(route.request().method());
      return route.fulfill({ json: responses.shift() });
    });
    const { progress, writes } = await confirm(page);
    const outcomes = progress.getByRole("progressbar", {
      name: "Import outcomes",
    });
    await expect(progress.getByText("Importing documents")).toBeVisible();
    await expect(outcomes).toHaveAttribute("value", "1");
    await expect(progress.getByRole("listitem").last()).toContainText(
      "Already in archive",
    );
    await expect(progress.getByText("Indexing")).toBeVisible();
    await expect(outcomes).toHaveAttribute("value", "2");
    await expect(progress.getByText("Searchable · 1 / 2")).toBeVisible();
    await expect(progress.getByText("Processing failed · 1")).toBeVisible();
    await expect(
      progress.getByRole("heading", { name: "Import complete" }),
    ).toBeVisible();
    await expect(progress.getByText("Import failed")).toHaveCount(0);
    expect(reads).toEqual(["GET", "GET", "GET"]);
    await expect(progress).toContainText("Embedding charges may apply");
    await progress.getByRole("button", { name: "Retry processing" }).click();
    await expect(progress.getByText("Searchable · 2 / 2")).toBeVisible();
    expect(retries).toEqual(["POST"]);
    expect(writes).toEqual(["POST"]);
  });

  test("refresh observes scheduled retries, clears stale labels on errors and only reads the accepted job", async ({
    page,
  }) => {
    const retry = {
      ...accepted,
      status: "RETRY_WAIT",
      counts: { ...counts, captured: 0, retry_wait: 1 },
      items: [
        {
          ...baseItem,
          status: "RETRY_WAIT",
          error: "RATE_LIMITED",
          retry_at: "2099-03-01T10:00:00Z",
        },
        existing,
      ],
    };
    const partial = {
      ...accepted,
      status: "PARTIAL",
      counts: { ...counts, already_present: 0, failed: 1 },
      items: [
        saved,
        {
          ...baseItem,
          position: 1,
          status: "FAILED",
          error: "SOURCE_UNAVAILABLE",
          label: null,
        },
      ],
    };
    const responses = [
      { json: retry },
      { status: 503, json: {} },
      { json: partial },
      { status: 404, json: {} },
    ];
    const reads: string[] = [];
    await page.route(statusPath, (route) => {
      reads.push(route.request().method());
      return route.fulfill(responses.shift()!);
    });
    const { progress, writes } = await confirm(page);
    const refresh = progress.getByRole("button", { name: "Refresh status" });
    await expect(
      progress.getByText("Waiting for automatic retry"),
    ).toBeVisible();
    await expect(progress.getByText(/SEC request limit reached/)).toBeVisible();
    await expect(progress.locator("time")).toHaveAttribute(
      "datetime",
      "2099-03-01T10:00:00Z",
    );
    await refresh.click();
    await expect(progress.getByRole("alert")).toContainText("Couldn’t read");
    await expect(progress.getByRole("listitem")).toHaveCount(0);
    await refresh.click();
    await expect(
      progress.getByText("Some documents failed to import"),
    ).toBeVisible();
    await expect(progress.getByRole("listitem").last()).toContainText(
      "Document 2",
    );
    await expect(progress.getByText(/10-K/)).toHaveCount(0);
    await expect(progress.getByText("Searchable · 1 / 1")).toBeVisible();
    await refresh.click();
    await expect(progress.getByRole("alert")).toContainText(
      "no longer available",
    );
    await expect(progress.getByRole("listitem")).toHaveCount(0);
    await expect(refresh).toHaveCount(0);
    expect(reads).toEqual(["GET", "GET", "GET", "GET"]);
    expect(writes).toEqual(["POST"]);
  });

  test("reopening an accepted job reads fresh progress without submitting it again", async ({
    page,
  }) => {
    let reads = 0;
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(statusPath, async (route) => {
      if (++reads === 1) {
        await wait;
        await route.fulfill({ status: 404, json: {} });
      } else {
        await route.fulfill({ json: completed });
      }
    });
    const { progress, writes } = await confirm(page);
    await expect.poll(() => reads).toBe(1);
    await page.getByRole("button", { name: "Close import" }).click();
    await page.getByRole("button", { name: "New document" }).click();
    await expect(progress.getByText("Searchable · 2 / 2")).toBeVisible();
    release();
    await expect(progress.getByRole("listitem")).toHaveCount(2);
    expect(reads).toBe(2);
    expect(writes).toEqual(["POST"]);
  });

  test("new group name and ticker are confirmed once for both files", async ({
    page,
  }) => {
    await page.route(imports, (route) =>
      route.fulfill({ status: 202, json: accepted }),
    );
    const panel = await review(page);
    const input = panel.getByLabel("New group name for Example Industries");
    await expect(input).toHaveValue(company.name);
    await input.fill("  ");
    const submit = panel.getByRole("button", { name: "Confirm import" });
    await expect(submit).toBeDisabled();
    await input.fill("Example");
    await panel
      .getByLabel("Ticker for Example Industries")
      .selectOption("EX-B");
    const sent = page.waitForRequest(imports);
    await submit.click();
    expect((await sent).postDataJSON().company_groups).toEqual([
      { cik, company_id: null, name: "Example", ticker: "EX-B" },
    ]);
  });

  test("ambiguous company groups require a choice", async ({ page }) => {
    const suggestions = [
      { cik, name: "Existing", ticker: "EX", company_id: accepted.import_id },
      {
        cik,
        name: "Existing B",
        ticker: "EX-B",
        company_id: "20000000-0000-4000-8000-000000000002",
      },
    ];
    await page.route(lookup, (route) =>
      route.fulfill({
        json: { total: 1, items: [{ ...company, suggestions }] },
      }),
    );
    const panel = await review(page);
    const submit = panel.getByRole("button", { name: "Confirm import" });
    await expect(submit).toBeDisabled();
    await panel
      .getByLabel("Company group for Example Industries")
      .selectOption(accepted.import_id);
    await expect(submit).toBeEnabled();
  });

  test("remembered group takes priority over public issuer details", async ({
    page,
  }) => {
    const saved_group = {
      cik,
      name: "Existing",
      ticker: "OLD",
      company_id: accepted.import_id,
    };
    await page.route(lookup, (route) =>
      route.fulfill({
        json: { total: 1, items: [{ ...company, saved_group }] },
      }),
    );
    const panel = await review(page);
    await expect(panel.getByText(/Existing \(OLD\)/)).toBeVisible();
    await expect(panel.getByLabel(/New group name/)).toHaveCount(0);
    await expect(
      panel.getByRole("button", { name: "Confirm import" }),
    ).toBeEnabled();
  });

  test("review and edit are read-only and a double click submits one ordered request", async ({
    page,
  }) => {
    const bodies: string[] = [];
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(imports, async (route) => {
      bodies.push(route.request().postData()!);
      await wait;
      await route.fulfill({ status: 202, json: accepted });
    });
    const panel = await review(page);
    await panel.getByRole("button", { name: "Edit selection" }).click();
    await expect(
      panel.getByRole("checkbox", { name: /annual.htm/ }),
    ).toBeChecked();
    await panel.getByRole("button", { name: "Review import" }).click();
    expect(bodies).toHaveLength(0);
    const sent = page.waitForRequest(imports);
    await panel.getByRole("button", { name: "Confirm import" }).dblclick();
    await sent;
    await expect(
      panel.getByRole("button", { name: /Confirming import/ }),
    ).toBeDisabled();
    release();
    await expect(panel.getByText("Import accepted · 2")).toBeVisible();
    await expect(panel.getByText(accepted.import_id)).toBeVisible();
    expect(bodies).toHaveLength(1);
    expect(JSON.parse(bodies[0])).toEqual({
      request_id: expect.stringMatching(
        /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
      ),
      company_groups: [
        { cik, company_id: null, name: company.name, ticker: "EX" },
      ],
      selections: [exhibit, report].map(
        ({ sequence, document_type, filename }) => ({
          cik,
          accession_number: first.accession_number,
          filing_date: first.filing_date,
          sequence,
          document_type,
          filename,
        }),
      ),
    });
    await page.getByRole("button", { name: "Close import" }).click();
    await page.getByRole("button", { name: "New document" }).click();
    await expect(panel.getByText(accepted.import_id)).toBeVisible();
    await panel.getByRole("button", { name: "Choose more documents" }).click();
    await expect(panel.getByText(/Selected documents/)).toHaveCount(0);
    expect(bodies).toHaveLength(1);
  });

  test("lost admission survives closing and replays only the identical request after an explicit retry", async ({
    page,
  }) => {
    const bodies: string[] = [];
    await page.route(imports, async (route) => {
      bodies.push(route.request().postData()!);
      if (bodies.length === 1) return route.abort("connectionreset");
      if (bodies.length === 2)
        return route.fulfill({ status: 202, json: { import_id: "invalid" } });
      await route.fulfill({ status: 202, json: accepted });
    });
    const panel = await review(page);
    await panel.getByRole("button", { name: "Confirm import" }).click();
    await expect(panel.getByText(/may already have started/)).toBeVisible();
    await page.getByRole("button", { name: "Close import" }).click();
    await page.getByRole("button", { name: "New document" }).click();
    const retry = panel.getByRole("button", { name: "Retry confirmation" });
    await expect(retry).toBeEnabled();
    await expect(
      panel.getByRole("button", { name: "Edit selection" }),
    ).toHaveCount(0);
    expect(bodies).toHaveLength(1);
    await retry.click();
    await expect.poll(() => bodies.length).toBe(2);
    await expect(panel.getByText(/may already have started/)).toBeVisible();
    await retry.click();
    await expect(panel.getByText(accepted.import_id)).toBeVisible();
    expect(bodies).toEqual([bodies[0], bodies[0], bodies[0]]);
  });

  test("closing after dispatch keeps the pending key without submitting on reopen", async ({
    page,
  }) => {
    const bodies: string[] = [];
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(imports, async (route) => {
      bodies.push(route.request().postData()!);
      if (bodies.length === 1) await wait;
      return route.fulfill({ status: 202, json: accepted });
    });
    const panel = await review(page);
    await panel.getByRole("button", { name: "Confirm import" }).click();
    await expect.poll(() => bodies.length).toBe(1);
    await page.getByRole("button", { name: "Close import" }).click();
    await page.getByRole("button", { name: "New document" }).click();
    const retry = panel.getByRole("button", { name: "Retry confirmation" });
    await expect(retry).toBeEnabled();
    release();
    expect(bodies).toHaveLength(1);
    await retry.click();
    await expect(panel.getByText(accepted.import_id)).toBeVisible();
    expect(bodies).toEqual([bodies[0], bodies[0]]);
  });

  test("changed delivery limits and a failed recheck prevent admission and keep the draft editable", async ({
    page,
  }) => {
    let calls = 0;
    await page.route(imports, (route) => {
      calls++;
      return route.abort();
    });
    const panel = await review(page);
    await page.route("**" + limits, (route) => route.fulfill({ json: ready }), {
      times: 1,
    });
    const confirm = panel.getByRole("button", { name: "Confirm import" });
    await confirm.click();
    await expect(panel.getByText(/no longer allow/)).toBeVisible();
    await expect(confirm).toBeDisabled();
    await panel.getByRole("button", { name: "Check again" }).click();
    await expect(confirm).toBeEnabled();
    await page.route("**" + limits, (route) => route.fulfill({ status: 503 }), {
      times: 1,
    });
    await confirm.click();
    await expect(panel.getByText(/No new request was sent/)).toBeVisible();
    await panel.getByRole("button", { name: "Edit selection" }).click();
    await expect(panel.getByText("Selected documents · 2")).toBeVisible();
    expect(calls).toBe(0);
  });

  test("capacity rejection allows editing while a 503 refreshes readiness and retains the replay key", async ({
    page,
  }) => {
    const bodies: string[] = [];
    const panel = await review(page);
    await page.route(imports, async (route) => {
      bodies.push(route.request().postData()!);
      if (bodies.length === 1) return route.fulfill({ status: 429 });
      if (bodies.length === 2) {
        await page.route(
          "**" + limits,
          (r) =>
            r.fulfill({
              json: {
                ...ready,
                enabled_formats: [],
                availability: "worker_unavailable",
              },
            }),
          { times: 1 },
        );
        return route.fulfill({ status: 503 });
      }
      await route.fulfill({ status: 202, json: accepted });
    });
    const submit = panel.getByRole("button", { name: "Confirm import" });
    await submit.click();
    await expect(panel.getByText(/Too many imports/)).toBeVisible();
    await panel.getByRole("button", { name: "Edit selection" }).click();
    await panel.getByRole("checkbox", { name: /annual.htm/ }).uncheck();
    await panel.getByRole("button", { name: "Review import" }).click();
    await submit.click();
    const retry = panel.getByRole("button", { name: "Retry confirmation" });
    await expect(panel.getByText(/temporarily unavailable/)).toBeVisible();
    await expect(retry).toBeDisabled();
    await panel.getByRole("button", { name: "Check again" }).click();
    await retry.click();
    await expect(panel.getByText(accepted.import_id)).toBeVisible();
    expect(bodies).toHaveLength(3);
    expect(JSON.parse(bodies[0]).request_id).not.toEqual(
      JSON.parse(bodies[1]).request_id,
    );
    expect(JSON.parse(bodies[1]).selections).toHaveLength(1);
    expect(bodies[1]).toEqual(bodies[2]);
  });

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
    await expect(
      panel.getByRole("button", { name: "Import information" }),
    ).toBeVisible();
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

  test("archive badges distinguish failed processing and hide imported files without losing selections", async ({
    page,
  }) => {
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route("**" + limits, (route) =>
      route.fulfill({ json: enabled }),
    );
    await panel.getByRole("button", { name: "Check again" }).click();
    await expect(
      panel.getByRole("button", { name: "Import information" }),
    ).toBeVisible();
    const older = {
      ...second,
      primary_document: "older.htm",
      is_selectable_for_discovery: true,
    };
    await page.route(search, (route) =>
      route.fulfill({ json: { status: "complete", items: [first, older] } }),
    );
    let calls = 0;
    await page.route(documents, (route) => {
      calls++;
      return route.fulfill({
        json:
          route.request().postDataJSON().accession_number ===
          first.accession_number
            ? [
                { ...report, archive_status: "ARCHIVED" },
                attachments[1],
                { ...exhibit, archive_status: "PROCESSING_FAILED" },
              ]
            : [
                {
                  ...report,
                  document_type: older.form,
                  filename: "older.htm",
                  accession_number: older.accession_number,
                  archive_status: "ARCHIVED",
                },
              ],
      });
    });
    await panel.getByLabel("Company name, ticker or CIK").fill("EX");
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const hide = panel.getByRole("checkbox", {
      name: "Hide imported documents",
    });
    await expect(hide).not.toBeChecked();
    const applyBox = await panel
      .getByRole("button", { name: "Apply filters" })
      .boundingBox();
    const hideBox = await hide.locator("..").boundingBox();
    expect(hideBox!.y).toBeGreaterThanOrEqual(applyBox!.y + applyBox!.height);
    expect(hideBox!.x + hideBox!.width).toBeCloseTo(
      applyBox!.x + applyBox!.width,
      0,
    );
    const annual = panel.getByRole("button", { name: /Documents.*10-K/ });
    await annual.click();
    await expect(annual).toContainText("2 of 3 imported");
    await expect(
      panel.getByRole("img", { name: "Already in archive" }),
    ).toHaveCount(2);
    await expect(panel.getByTitle("Already in archive").first()).toBeVisible();
    await expect(
      panel.getByText("Processing failed", { exact: true }),
    ).toBeVisible();
    const results = panel.getByRole("checkbox", { name: /results.htm/ });
    await results.check();
    await hide.check();
    await expect(
      panel.getByText(/Filing indexes checked.*2 \/ 2/),
    ).toBeVisible();
    await expect(results).toBeChecked();
    await expect(panel.getByText(older.accession_number)).toHaveCount(0);
    await expect(
      panel.getByRole("checkbox", { name: /slides.htm|annual.htm/ }),
    ).toHaveCount(0);
    const slides = panel.getByRole("button", { name: "EX-99.2", exact: true });
    await slides.click();
    await expect(panel.getByText(/No unimported documents/)).toBeVisible();
    await hide.uncheck();
    await expect(
      panel.getByText("Processing failed", { exact: true }),
    ).toBeVisible();
    await slides.click();
    await expect(
      panel.getByRole("button", { name: /Documents.*10-Q/ }),
    ).toContainText("All imported");
    await annual.click();
    await expect(results).toBeChecked();
    expect(calls).toBe(2);
  });

  test("choosing more documents after import reads fresh archive status", async ({
    page,
  }) => {
    await confirm(page);
    const panel = page.getByRole("region", { name: "Company filings" });
    await expect(
      panel.getByRole("heading", { name: "Import complete" }),
    ).toBeVisible();
    await page.route(documents, (route) =>
      route.fulfill({
        json: attachments.map((doc) =>
          doc.sequence === 2 ? doc : { ...doc, archive_status: "ARCHIVED" },
        ),
      }),
    );
    await panel.getByRole("button", { name: "Choose more documents" }).click();
    await panel.getByLabel("Company name, ticker or CIK").fill("EX");
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const button = panel.getByRole("button", { name: /Documents.*10-K/ });
    await button.click();
    await expect(button).toContainText("2 of 3 imported");
  });

  test("exhibit filters show exact matches across pages and preserve the draft", async ({
    page,
  }) => {
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route("**" + limits, (route) =>
      route.fulfill({ json: enabled }),
    );
    await panel.getByRole("button", { name: "Check again" }).click();
    await expect(
      panel.getByRole("button", { name: "Import information" }),
    ).toBeVisible();
    const older = {
      ...second,
      primary_document: "quarter.htm",
      is_selectable_for_discovery: true,
    };
    await page.route(search, (route) =>
      route.fulfill({
        json: route.request().postDataJSON().after
          ? { status: "complete", items: [older] }
          : { status: "more_available", items: [first], next_cursor: next },
      }),
    );
    const calls: string[] = [];
    await page.route(documents, (route) => {
      const accession = route.request().postDataJSON().accession_number;
      calls.push(accession);
      return route.fulfill({
        json:
          accession === first.accession_number
            ? [
                ...attachments,
                {
                  ...exhibit,
                  sequence: 4,
                  document_type: "EX-99.10",
                  filename: "other.htm",
                },
              ]
            : [
                {
                  ...exhibit,
                  accession_number: accession,
                  filename: "older.htm",
                },
              ],
      });
    });
    await panel.getByLabel("Company name, ticker or CIK").fill("EX");
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    const one = panel.getByRole("button", { name: "EX-99.1", exact: true });
    const two = panel.getByRole("button", { name: "EX-99.2", exact: true });
    await expect(
      panel.getByRole("button", { name: "All documents", exact: true }),
    ).toHaveCount(0);
    const formBox = await panel
      .getByRole("group", { name: "Form type" })
      .getByText("10-K", { exact: true })
      .boundingBox();
    const firstBox = await one.boundingBox();
    const secondBox = await two.boundingBox();
    expect(firstBox!.x).toBeCloseTo(formBox!.x, 0);
    expect(firstBox!.y).toBeGreaterThan(formBox!.y);
    expect(secondBox!.y).toBeCloseTo(firstBox!.y, 0);
    await one.click();
    const results = panel.getByRole("checkbox", { name: /results.htm/ });
    await results.check();
    await expect(
      panel.getByRole("checkbox", { name: /annual.htm|other.htm|slides.htm/ }),
    ).toHaveCount(0);
    await panel.getByRole("button", { name: "Load more filings" }).click();
    await expect(
      panel.getByText(/Filing indexes checked.*2 \/ 2/),
    ).toBeVisible();
    await expect(panel.getByText(older.accession_number)).toHaveCount(0);
    await two.click();
    await expect(results).toBeChecked();
    await expect(
      panel.getByRole("checkbox", { name: /older.htm|slides.htm/ }),
    ).toHaveCount(2);
    await one.click();
    await expect(results).toHaveCount(0);
    await two.click();
    await expect(two).toHaveAttribute("aria-pressed", "false");
    await panel.getByRole("button", { name: /Documents.*10-K/ }).click();
    await expect(results).toBeChecked();
    await expect(
      panel.getByRole("checkbox", { name: /annual.htm/ }),
    ).toBeVisible();
    expect(calls).toEqual([first.accession_number, older.accession_number]);
  });

  test("exhibit checks pause on throttling and distinguish missing indexes from no matches", async ({
    page,
  }) => {
    const panel = page.getByRole("region", { name: "Company filings" });
    await page.route(search, (route) =>
      route.fulfill({ json: { status: "complete", items: [first, second] } }),
    );
    let calls = 0;
    await page.route(documents, (route) =>
      route.fulfill(++calls === 1 ? { status: 429 } : { json: [report] }),
    );
    await panel.getByRole("button", { name: "Search companies" }).click();
    await panel.getByText("Example Industries").click();
    await panel.getByRole("button", { name: "EX-99.2", exact: true }).click();
    await expect(panel.getByText(/too many requests/)).toBeVisible();
    await expect(panel.getByText(/No matching exhibits/)).toHaveCount(0);
    await expect(panel.getByText(/without a primary document/)).toBeVisible();
    expect(calls).toBe(1);
    await panel.getByRole("button", { name: "Try again" }).click();
    await expect(panel.getByText(/No matching exhibits/)).toBeVisible();
    expect(calls).toBe(2);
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
    const allForms = panel.getByRole("button", { name: "All forms" });
    await expect(allForms).toBeEnabled();
    await expect(allForms).toHaveAttribute("aria-pressed", "true");
    await allForms.click();
    await expect(panel.getByText("2025-12-31")).toBeVisible();
    await panel.getByText("8-K", { exact: true }).first().click();
    await expect(allForms).toHaveAttribute("aria-pressed", "false");
    await allForms.click();
    await expect(allForms).toHaveAttribute("aria-pressed", "true");
    await expect(
      panel.getByRole("checkbox", { name: "8-K", exact: true }),
    ).not.toBeChecked();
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
