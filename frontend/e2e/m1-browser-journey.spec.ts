import { expandDocumentGroup } from "./document-groups";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test, type Page } from "@playwright/test";
import { startIncognito } from "./incognito";

import type { DocumentAccepted } from "../src/lib/api/client";

const REPOSITORY_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../..",
);
const PDF_FIXTURE = path.join(
  REPOSITORY_ROOT,
  "fixtures/m0_0/documents/northstar-grid-analytics-fy2025-earnings-brief.pdf",
);
const TEXT_FIXTURE = path.join(
  REPOSITORY_ROOT,
  "fixtures/m1/documents/northstar-grid-analytics-fy2026-capacity-update.txt",
);
const PDF_QUESTION =
  "What was Northstar Grid Analytics' FY2025 revenue, and how did it change from FY2024?";
const PDF_STATEMENT =
  "Northstar Grid Analytics reported FY2025 revenue of $184.2 million, up 22.0% from $151.0 million in FY2024.";
const PDF_EVIDENCE =
  "FY2025 revenue was $184.2 million, up 22.0% from $151.0 million in FY2024.";
const TEXT_QUESTION =
  "What is mainly holding back Northstar's rollout to new clients?";
const TEXT_STATEMENT =
  "Northstar identified a shortage of high-voltage transformers as the primary constraint on new customer deployments.";
const TEXT_EVIDENCE =
  "The primary constraint on new customer deployments is a shortage of high-voltage transformers.";
const PDF_TITLE = "M1 browser PDF source";
const TEXT_TITLE = "M1 browser pasted-text source";

/** These journeys import documents and ask questions. Never run them with paid models. */
async function requireDeterministicRuntime(page: Page) {
  const response = await page.request.get("/api/v1/research-requests/models");
  expect(response.ok()).toBe(true);
  expect(
    (await response.json()).provider_enabled,
    "Run this journey only through scripts.verify_m1_runtime.",
  ).toBe(false);
}

async function waitUntilSearchable(page: Page) {
  await expect(page.getByText("SEARCHABLE", { exact: true })).toBeVisible({
    timeout: 90_000,
  });
  await page.getByRole("button", { name: "Close import", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Ask the archive" }),
  ).toBeVisible();
}

async function askQuestion(page: Page, question: string, statement: string) {
  await page.getByLabel("Research question").fill(question);
  await page.getByRole("button", { name: "Ask the archive" }).click();
  await expect(
    page
      .getByRole("article")
      .filter({ hasText: "Evidence coverage:" })
      .getByText(statement, { exact: true }),
  ).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByText("Evidence coverage: COMPLETE")).toBeVisible();
}

async function verifySavedChat(page: Page) {
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const chats = page.getByRole("tab", { name: "Chats" });
  const field = page.getByLabel("Research question");
  const thread = page.getByTestId("research-scroll");
  const submissions: string[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname === "/api/v1/research-requests"
    )
      submissions.push(request.postDataJSON().question);
  });

  await chats.click();
  await button("New chat").click();
  await expect(
    page.getByText(/This local runtime uses deterministic research/),
  ).toBeVisible();
  await askQuestion(page, TEXT_QUESTION, TEXT_STATEMENT);
  await expect(button("Refresh chat")).toBeEnabled();
  await button("Show citation 1").click();
  await expect(thread.getByText(TEXT_EVIDENCE, { exact: true })).toBeVisible();
  const href = await thread
    .getByRole("link", { name: /^Open original source:/ })
    .getAttribute("href");
  expect(href).toMatch(/^\/sources\//);

  // The fixture only supports the original question, never the projected year.
  await button("Follow-ups").click();
  await page.getByRole("radio", { name: "Standard" }).check();
  await page.keyboard.press("Escape");
  await field.fill("And in 2027?");
  await button("Ask the archive").click();
  const interpretation = (year: number) =>
    TEXT_QUESTION.replace("?", ` in ${year}?`);
  await expect(
    page.getByText(interpretation(2027), { exact: true }),
  ).toBeVisible();
  expect(submissions).toEqual([TEXT_QUESTION]);
  await button("Use interpretation").click();
  await expect(
    thread.getByText("Insufficient evidence", { exact: true }),
  ).toBeVisible();
  await expect(button("Refresh chat")).toBeEnabled();
  await expect(thread.getByText(TEXT_STATEMENT, { exact: true })).toHaveCount(
    1,
  );

  await page.reload();
  await chats.click();
  await button(TEXT_QUESTION).click();
  const stored = thread.getByRole("article");
  await expect(stored).toHaveCount(2);
  await expect(stored.first()).toContainText(TEXT_STATEMENT);
  await stored
    .first()
    .getByRole("button", { name: "Show citation 1", exact: true })
    .click();
  await expect(
    stored.first().getByText(TEXT_EVIDENCE, { exact: true }),
  ).toBeVisible();
  await expect(stored.first().getByRole("link")).toHaveAttribute("href", href!);
  await expect(stored.last()).toContainText("And in 2027?");
  await expect(stored.last().getByRole("link")).toHaveCount(0);
  const info = stored
    .last()
    .getByRole("button", { name: "Search interpretation" });
  const interpreted = stored
    .last()
    .getByText(interpretation(2027), { exact: true });
  await expect(interpreted).toBeHidden();
  await info.hover();
  await expect(interpreted).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(interpreted).toBeHidden();

  await button("Follow-ups").click();
  await page.getByRole("radio", { name: "Standard" }).check();
  await page.keyboard.press("Escape");
  await field.fill("And in 2028?");
  await button("Ask the archive").click();
  await expect(
    page.getByText(interpretation(2028), { exact: true }),
  ).toBeVisible();
  await page
    .getByRole("status")
    .filter({ hasText: interpretation(2028) })
    .getByRole("button", { name: "Reset context" })
    .click();
  await expect(field).toHaveValue("And in 2028?");
  await expect(button("Use interpretation")).toHaveCount(0);
  expect(submissions).toEqual([TEXT_QUESTION, "And in 2027?"]);
}

async function openCitation(page: Page): Promise<Page> {
  await page.getByRole("link", { name: /^Open original source:/ }).click();
  const preview = page.getByRole("complementary", { name: "Source preview" });
  await expect(preview).toBeVisible();
  const popupPromise = page.waitForEvent("popup");
  await preview.getByRole("link", { name: "Open full source view" }).click();
  const sourcePage = await popupPromise;
  await sourcePage.waitForLoadState("domcontentloaded");
  return sourcePage;
}

async function verifyArchiveDiscovery(page: Page, capture: DocumentAccepted) {
  const companyName = "Northstar Archive Discovery";
  const ticker = "M3NSTAR.Q4";
  const company = await page.request.post("/api/v1/companies", {
    data: { name: companyName, ticker },
  });
  await expect(company).toBeOK();
  const { company_id } = await company.json();
  const assigned = await page.request.put(
    `/api/v1/documents/${capture.document_id}/companies`,
    {
      data: {
        expected_document_version_id: capture.document_version_id,
        expected_revision: 0,
        company_ids: [company_id],
      },
    },
  );
  await expect(assigned).toBeOK();

  await page
    .getByRole("button", { name: "Search archive", exact: true })
    .click();
  const input = page.getByLabel("Ticker, title, or keywords");
  const results = page.getByRole("region", { name: "Archive search results" });
  async function find(query: string, matches = true) {
    await input.fill(query);
    await page.getByRole("button", { name: "Find matches" }).click();
    await expect(results.getByRole("status")).toHaveText(
      `${matches ? "Matches" : "No matches"} for “${query}”.`,
    );
  }

  await find("M3NSTAR", false);
  await find(ticker.toLowerCase());
  await expect(results.getByText(`${companyName} (${ticker})`)).toBeVisible();
  await results
    .getByRole("button", { name: `Use as company filter for ${companyName}` })
    .click();
  await expect(
    page.getByRole("button", { name: "Clear company filter" }),
  ).toBeVisible();

  const original = `/documents/${capture.document_id}/versions/${capture.document_version_id}`;
  await find(PDF_TITLE);
  await results.getByRole("button", { name: /^Documents/ }).click();
  await expect(results.getByRole("link", { name: PDF_TITLE })).toHaveAttribute(
    "href",
    original,
  );
  await find("revenue");
  await expect(
    results.getByRole("heading", { name: "Text passages" }),
  ).toBeVisible();
  await find('"FY2025 revenue"');
  const evidencePassage = results
    .getByRole("listitem")
    .filter({ hasText: /\bPage 2 · Published/ });
  await evidencePassage.getByRole("button", { name: "Show more" }).click();
  await expect(evidencePassage).toContainText(PDF_EVIDENCE);
  const passageLink = evidencePassage.getByRole("link", { name: PDF_TITLE });
  await expect(passageLink).toHaveAttribute("href", original + "?page=2");
  await passageLink.click();
  await expect(
    results.getByRole("region", { name: "Original preview" }),
  ).toBeVisible();
  await expect(page.locator("iframe")).toHaveAttribute(
    "src",
    /^blob:.*#page=2$/,
  );
}

test.describe("M1 visible browser journey", () => {
  test("a PDF answer opens the immutable original at its physical page", async ({
    page,
  }) => {
    await requireDeterministicRuntime(page);
    await page.goto("/");
    await page
      .getByRole("button", { name: "New document", exact: true })
      .click();
    await page.getByLabel("PDF document").setInputFiles(PDF_FIXTURE);
    await page.getByLabel("Document title").fill(PDF_TITLE);
    await page
      .getByRole("textbox", {
        name: "Author or organization (optional)",
        exact: true,
      })
      .fill("Northstar Research");
    await page
      .getByRole("textbox", { name: "Username (optional)", exact: true })
      .fill("@NorthstarIR");
    const captured = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/documents" &&
        response.request().method() === "POST" &&
        response.status() === 202,
    );
    await page.getByRole("button", { name: "Import document" }).click();
    const capture: DocumentAccepted = await (await captured).json();
    await waitUntilSearchable(page);

    await expandDocumentGroup(page, "Northstar Research (@NorthstarIR)");
    const source = page.getByRole("listitem").filter({
      has: page.getByRole("checkbox", {
        name: `Select document: ${PDF_TITLE}`,
        exact: true,
      }),
    });
    await source.getByLabel(`Actions for ${PDF_TITLE}`).click();
    await source.getByRole("button", { name: "Edit document info" }).click();
    const info = page.getByTestId("document-info");
    await info.getByText("Edit source attribution", { exact: true }).click();
    const author = info.getByLabel("Author or organization (optional)");
    const handle = info.getByLabel("Username (optional)");
    await expect(author).toHaveValue("Northstar Research");
    await expect(handle).toHaveValue("@NorthstarIR");
    await author.fill("Northstar Investor Relations");
    await handle.fill("@NorthstarOfficial");
    expect(
      await handle.evaluate(
        (input: HTMLInputElement) => input.validity.patternMismatch,
      ),
    ).toBe(true);
    await handle.fill("@NorthstarPR");
    await info.getByRole("button", { name: "Save source attribution" }).click();
    await expect(
      page.getByText(`Document updated: ${PDF_TITLE}`, { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Close document", exact: true })
      .click();
    await expandDocumentGroup(
      page,
      "Northstar Investor Relations (@NorthstarPR)",
    );

    await page
      .getByRole("checkbox", {
        name: `Select document: ${PDF_TITLE}`,
        exact: true,
      })
      .check();
    await askQuestion(page, PDF_QUESTION, PDF_STATEMENT);
    await page
      .getByRole("button", { name: "Show citation 1", exact: true })
      .click();
    await expect(page.getByText(PDF_EVIDENCE, { exact: true })).toBeVisible();
    await expect(
      page
        .getByRole("region", { name: "Ask the archive" })
        .getByText(/Northstar Investor Relations \(@NorthstarPR\)/),
    ).toBeVisible();
    await expect(
      page.getByRole("link", {
        name: `Open original source: ${PDF_TITLE} · Page 2`,
      }),
    ).toBeVisible();

    const researchDetails = page.getByTestId("research-details");
    await expect(researchDetails).not.toHaveAttribute("open", "");
    await researchDetails.locator(":scope > summary").click();
    const retrievedContext = page.getByTestId("retrieval-context");
    await expect(retrievedContext).not.toHaveAttribute("open", "");
    await retrievedContext.locator(":scope > summary").click();
    await expect(retrievedContext).toHaveAttribute("open", "");
    await expect(retrievedContext).toContainText(PDF_EVIDENCE);
    const firstPassage = retrievedContext.locator("ol > li > details").first();
    await firstPassage.locator("summary").click();
    await expect(firstPassage.locator("summary")).toContainText(PDF_TITLE);
    await expect(firstPassage.locator("p")).toBeVisible();
    await expect(
      firstPassage.getByRole("link", { name: "Open original", exact: true }),
    ).toHaveAttribute(
      "href",
      /^\/documents\/[a-f0-9-]+\/versions\/[a-f0-9-]+$/,
    );
    await retrievedContext.locator(":scope > summary").click();
    await expect(firstPassage.locator("p")).not.toBeVisible();

    const sourcePage = await openCitation(page);
    await expect(
      sourcePage.getByRole("heading", { name: "Original PDF" }),
    ).toBeVisible();
    await expect(
      sourcePage.getByText("Northstar Investor Relations (@NorthstarPR)", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(sourcePage.locator("[data-pdf-page='2']")).toBeVisible();
    await expect(
      sourcePage.getByText(PDF_EVIDENCE, { exact: true }),
    ).toBeVisible();
    await expect(sourcePage.locator("iframe")).toHaveAttribute(
      "src",
      /#page=2&view=FitH&navpanes=0$/,
    );

    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Ask the archive" }),
    ).toBeVisible();
    await expect(page.getByLabel("All saved documents")).toBeChecked();
    await expandDocumentGroup(
      page,
      "Northstar Investor Relations (@NorthstarPR)",
    );
    await expect(
      page.getByRole("checkbox", {
        name: `Select document: ${PDF_TITLE}`,
        exact: true,
      }),
    ).toBeEnabled();
    await page.getByLabel(`Actions for ${PDF_TITLE}`).click();
    const originalPopup = page.waitForEvent("popup");
    await page
      .getByRole("link", { name: `Open original: ${PDF_TITLE}`, exact: true })
      .click();
    const originalPage = await originalPopup;
    await expect(
      originalPage.getByRole("heading", { name: "Original PDF" }),
    ).toBeVisible();
    await expect(originalPage.locator("iframe")).toHaveAttribute(
      "src",
      /^blob:/,
    );
    await originalPage.close();
    await page
      .getByRole("checkbox", {
        name: `Select document: ${PDF_TITLE}`,
        exact: true,
      })
      .check();
    await askQuestion(page, PDF_QUESTION, PDF_STATEMENT);
    await page
      .getByRole("button", { name: "Show citation 1", exact: true })
      .click();
    await expect(page.getByText(PDF_EVIDENCE, { exact: true })).toBeVisible();

    const filter = page.getByRole("combobox", { name: "Author or username" });
    await filter.fill("Northstar Research");
    await expect(
      page.getByText("No matching authors or usernames."),
    ).toBeVisible();
    await filter.fill("northstar");
    await expect(
      page.getByRole("option", { name: "@NorthstarPR", exact: true }),
    ).toBeVisible();
    await filter.fill("@northstar");
    await page
      .getByRole("option", { name: "@NorthstarPR", exact: true })
      .click();
    await expect(filter).toHaveValue("");
    await expect(
      page.getByRole("button", { name: "Clear attribution filter" }),
    ).toBeVisible();
    const researchRequest = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        new URL(request.url()).pathname === "/api/v1/research-requests",
    );
    await askQuestion(page, PDF_QUESTION, PDF_STATEMENT);
    expect((await researchRequest).postDataJSON().context).toMatchObject({
      source_attribution: "@NorthstarPR",
      source_attribution_kind: "handle",
    });
    await page
      .getByRole("button", { name: "Clear attribution filter" })
      .click();
    await expect(filter).toHaveValue("");

    await verifyArchiveDiscovery(page, capture);
  });

  test("a pasted-text answer highlights its exact verified source range", async ({
    page,
  }) => {
    await requireDeterministicRuntime(page);
    const sourceText = await readFile(TEXT_FIXTURE, "utf8");

    await page.goto("/");
    await page
      .getByRole("button", { name: "New document", exact: true })
      .click();
    await page.getByText("Paste text", { exact: true }).click();
    await expect(page.getByLabel("Paste text")).toBeChecked();
    await page.getByLabel("Research text").fill(sourceText);
    await page.getByLabel("Document title").fill(TEXT_TITLE);
    await page
      .getByRole("textbox", { name: "Username (optional)", exact: true })
      .fill("NorthstarNews");
    await page.getByLabel("Publication date").fill("2026-07-22");
    await page.getByRole("button", { name: "Import document" }).click();
    await waitUntilSearchable(page);

    await expandDocumentGroup(page, "@NorthstarNews");
    await page
      .getByRole("checkbox", {
        name: `Select document: ${TEXT_TITLE}`,
        exact: true,
      })
      .check();
    const source = page.getByRole("listitem").filter({
      has: page.getByRole("checkbox", {
        name: `Select document: ${TEXT_TITLE}`,
        exact: true,
      }),
    });
    await source.getByLabel(`Actions for ${TEXT_TITLE}`).click();
    await source.getByRole("button", { name: "Edit document info" }).click();
    const info = page.getByTestId("document-info");
    await info.getByText("Edit source attribution", { exact: true }).click();
    const handle = info.getByLabel("Username (optional)");
    await expect(handle).toHaveValue("NorthstarNews");
    await handle.clear();
    await info.getByRole("button", { name: "Save source attribution" }).click();
    await expect(
      page.getByText(`Document updated: ${TEXT_TITLE}`, { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Close document", exact: true })
      .click();
    await expect(
      source.getByText("@NorthstarNews", { exact: true }),
    ).toHaveCount(0);

    // Only the two-turn journey below should create a saved chat with this title.
    await startIncognito(page);
    const citationResponse = page.waitForResponse("**/api/v1/evidence-spans/*");
    await askQuestion(page, TEXT_QUESTION, TEXT_STATEMENT);
    expect((await citationResponse).status()).toBe(200);
    await page
      .getByRole("button", { name: "Show citation 1", exact: true })
      .click();
    await expect(page.getByText(TEXT_EVIDENCE, { exact: true })).toBeVisible();

    const sourcePage = await openCitation(page);
    await expect(
      sourcePage.getByRole("heading", { name: "Original pasted text" }),
    ).toBeVisible();
    await expect(
      sourcePage.getByText("@NorthstarNews", { exact: true }),
    ).toHaveCount(0);
    const highlight = sourcePage.getByTestId("source-highlight");
    await expect(highlight).toHaveText(TEXT_EVIDENCE);
    await expect(highlight).toHaveCount(1);
    await expect(sourcePage.locator("pre")).toHaveText(sourceText);
    await sourcePage.close();
    await verifySavedChat(page);
  });

  test("saved-source selection survives hiding and automatic pagination and clears safely", async ({
    page,
    context,
  }) => {
    const versionId = "10000000-0000-4000-8000-000000000099";
    const makeEntry = (ordinal: number, state: "SEARCHABLE" | "PARSING") => {
      const id = `10000000-0000-4000-8000-${String(ordinal).padStart(12, "0")}`;
      return {
        document_id: id,
        document_version_id: versionId,
        title: `Catalog source ${ordinal}`,
        language: "en",
        document_type: "earnings_brief",
        media_type: "text/plain",
        byte_size: 32,
        created_at: `2026-10-${String(25 - ordinal).padStart(2, "0")}T12:00:00Z`,
        captured_at: "2026-10-11T12:00:00Z",
        published_at: null,
        available_at: null,
        processing: {
          processing_run_id: id,
          document_version_id: versionId,
          state,
          error_summary: null,
        },
        original_url: `/api/v1/documents/${id}/versions/${versionId}/original`,
      };
    };
    const first = makeEntry(1, "SEARCHABLE");
    const pending = makeEntry(2, "PARSING");
    const second = makeEntry(3, "SEARCHABLE");
    const filler = Array.from({ length: 18 }, (_, i) =>
      makeEntry(i + 4, "SEARCHABLE"),
    );
    const last = filler[filler.length - 1]!;
    let nextPages = 0;
    let submittedIds: readonly string[] | undefined;
    await context.route("**/api/v1/research-requests/models", (route) =>
      route.fulfill({
        json: {
          provider_enabled: false,
          generation_models: [],
          support_models: [],
        },
      }),
    );
    await context.route("**/api/v1/documents?*", (route) => {
      const nextPage = new URL(route.request().url()).searchParams.has(
        "after_document_id",
      );
      // Entering incognito reloads the catalog. Check the cursor once per load.
      if (!nextPage) nextPages = 0;
      if (nextPage) {
        nextPages++;
        expect(nextPages).toBe(1);
        expect(
          new URL(route.request().url()).searchParams.get("after_document_id"),
        ).toBe(last.document_id);
      }
      return route.fulfill({
        json: nextPage
          ? { items: [second], next_cursor: null }
          : {
              items: [first, pending, ...filler],
              next_cursor: {
                created_at: last.created_at,
                document_id: last.document_id,
              },
            },
      });
    });
    await context.route("**/api/v1/research-requests", (route) => {
      submittedIds = route.request().postDataJSON().context.document_ids;
      return route.fulfill({
        contentType: "text/event-stream",
        body: `event: answer.insufficient\ndata: ${JSON.stringify({
          event: "answer.insufficient",
          schema_version: "1.0",
          research_request_id: versionId,
          coverage: "INSUFFICIENT",
          message: "No supported answer in these test sources.",
        })}\n\n`,
      });
    });
    await context.route(`**${first.original_url}`, (route) =>
      route.fulfill({
        contentType: "text/plain; charset=utf-8",
        body: "Saved text: <script>not executable</script> 🧪\n",
      }),
    );
    await page.goto("/");
    await startIncognito(page);
    await expandDocumentGroup(page);
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).toBeEnabled();
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 2",
        exact: true,
      }),
    ).toBeDisabled();
    await page
      .getByRole("radio", { name: "Selected documents", exact: true })
      .check();
    const submit = page.getByRole("button", {
      name: "Ask the archive",
      exact: true,
    });
    await page
      .getByLabel("Research question")
      .fill("What do these saved sources say?");
    await expect(submit).toBeDisabled();
    await page
      .getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      })
      .check();
    await expect(
      page.getByRole("button", { name: "Load more documents" }),
    ).toHaveCount(0);
    const list = page.getByTestId("documents-scroll");
    await list.evaluate((element) => {
      element.scrollTop = element.scrollHeight;
    });
    await page
      .getByRole("checkbox", {
        name: "Select document: Catalog source 3",
        exact: true,
      })
      .check();
    expect(nextPages).toBe(1);
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).toBeChecked();
    await expect(
      page.getByText("Selected documents: 2.", { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "Hide documents", exact: true })
      .click();
    const showDocuments = page.getByRole("button", {
      name: "Show documents",
      exact: true,
    });
    await expect(showDocuments).toHaveAttribute("aria-expanded", "false");
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).toBeHidden();
    await expect(
      page.getByText("Selected documents: 2.", { exact: true }),
    ).toBeVisible();
    await expect(submit).toBeEnabled();
    await submit.click();
    await expect(
      page.getByRole("heading", { name: "Insufficient evidence" }),
    ).toBeVisible();
    expect(submittedIds).toEqual([first.document_id, second.document_id]);

    await showDocuments.click();
    await expect(
      page.getByRole("button", { name: "Hide documents", exact: true }),
    ).toHaveAttribute("aria-expanded", "true");
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).toBeChecked();
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 3",
        exact: true,
      }),
    ).toBeChecked();
    await page
      .getByRole("button", { name: "Clear selection", exact: true })
      .click();
    await expect(
      page.getByRole("radio", { name: "All saved documents", exact: true }),
    ).toBeChecked();
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).not.toBeChecked();
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 3",
        exact: true,
      }),
    ).not.toBeChecked();
    await page
      .getByLabel("Research question")
      .fill("What did all sources report?");
    await expect(submit).toBeEnabled();
    const clearSelection = page.getByRole("button", {
      name: "Clear selection",
      exact: true,
    });
    await expect(clearSelection).toBeVisible();
    await expect(clearSelection).toBeDisabled();
    await page
      .getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      })
      .check();
    await expect(
      page.getByRole("checkbox", {
        name: "Select document: Catalog source 1",
        exact: true,
      }),
    ).toBeChecked();

    const firstCheckbox = page.getByRole("checkbox", {
      name: "Select document: Catalog source 1",
      exact: true,
    });
    await firstCheckbox.uncheck();
    await expect(
      page.getByRole("radio", { name: "All saved documents", exact: true }),
    ).toBeChecked();
    await expect(submit).toBeEnabled();
    await firstCheckbox.check();

    const titleButton = page
      .getByTestId("documents-scroll")
      .getByRole("button", { name: "Catalog source 1", exact: true });
    await titleButton.click();
    await expect(page.locator("#workspace-content pre")).toHaveText(
      "Saved text: <script>not executable</script> 🧪\n",
    );
    await page
      .getByRole("button", { name: "Close document", exact: true })
      .click();
    await page
      .getByLabel("Actions for Catalog source 1", { exact: true })
      .click();
    const popupPromise = page.waitForEvent("popup");
    await page
      .getByRole("link", {
        name: "Open original: Catalog source 1",
        exact: true,
      })
      .click();
    const original = await popupPromise;
    await expect(original.locator("pre")).toHaveText(
      "Saved text: <script>not executable</script> 🧪\n",
    );
    await expect(original.locator("mark")).toHaveCount(0);
    await original.close();

    const refresh = page.getByRole("button", { name: "Refresh documents" });
    await expect(firstCheckbox).toBeChecked();
    await refresh.click();
    // Wait for this refresh to reset the selection before opening the new group.
    await expect(
      page.getByRole("button", {
        name: "Remove filter: 0 selected",
        exact: true,
      }),
    ).toBeVisible();
    await expect(refresh).toBeEnabled();
    await expandDocumentGroup(page);
    await expect(firstCheckbox).toBeVisible();
    await expect(firstCheckbox).not.toBeChecked();
    await expect(
      page.getByRole("radio", { name: "Selected documents", exact: true }),
    ).toBeChecked();
    await expect(submit).toBeDisabled();
    await page
      .getByRole("radio", { name: "All saved documents", exact: true })
      .check();
    await submit.click();
    await expect(
      page.getByRole("heading", { name: "Insufficient evidence" }),
    ).toBeVisible();
    expect(submittedIds).toEqual([]);
  });
});
