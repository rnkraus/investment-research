import { expandDocumentGroup } from "./document-groups";
import { readFile } from "node:fs/promises";

import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { startIncognito } from "./incognito";

const REQUEST_ID = "10000000-0000-4000-8000-000000000001";
const DOCUMENT_ID = "10000000-0000-4000-8000-000000000002";
const VERSION_ID = "10000000-0000-4000-8000-000000000003";
const QUESTION = "What was the synthetic FY2025 revenue?";
const UNTRUSTED_TITLE =
  '<img src=x onerror="window.injected=1"> ## Fake heading';
const PASSAGE = "Synthetic FY2025 revenue was $10.0 million.";
const CHAT_PROMPT = `# Research question\n\n\`\`\`text\n${QUESTION}\n\`\`\`\n\n## Sources\n\n${PASSAGE}\n`;
const EXACT_REQUEST = {
  provider: "openai",
  api: "responses",
  body: { model: "synthetic-model", input: PASSAGE, store: false },
};

const hit = {
  rank: 1,
  retrieval_candidate_id: "20000000-0000-4000-8000-000000000001",
  chunk_id: "30000000-0000-4000-8000-000000000001",
  document_id: DOCUMENT_ID,
  document_version_id: VERSION_ID,
  structure_block_id: "40000000-0000-4000-8000-000000000001",
  source_locator_kind: "PDF_PAGE",
  page_number: 3,
  text: PASSAGE,
  document_title: UNTRUSTED_TITLE,
  published_at: "2026-02-20T12:00:00Z",
  origin: "DENSE",
};

const context = {
  research_request_id: REQUEST_ID,
  sources: [hit],
  trimmed_source_count: 0,
  fallback_reasons: ["LUNA_RERANKING_UNAVAILABLE"],
  context_chunk_limit: 8,
  context_character_limit: 24000,
};

function frame(event: Record<string, unknown>): string {
  return `event: ${String(event.event)}\ndata: ${JSON.stringify(event)}\n\n`;
}

const progress = frame({
  event: "research.progress",
  schema_version: "1.0",
  research_request_id: REQUEST_ID,
  stage: "SEARCHING_SOURCES",
});
const skipped = ["ANSWER_GENERATION", "EVIDENCE_VALIDATION"];

async function routeResearch(
  browserContext: BrowserContext,
  terminal: string,
): Promise<string[]> {
  const modes: string[] = [];
  await browserContext.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await browserContext.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-6.2-sol"],
        support_models: ["gpt-6.2-sol"],
      },
    }),
  );
  await browserContext.route(
    "**/api/v1/research-requests/spelling-suggestion",
    (route) => route.fulfill({ json: { edits: [] } }),
  );
  await browserContext.route("**/api/v1/research-requests", (route) => {
    expect(route.request().postDataJSON().incognito).toBe(true);
    modes.push(route.request().postDataJSON().mode);
    return route.fulfill({
      contentType: "text/event-stream",
      body: progress + terminal,
    });
  });
  return modes;
}

async function submit(page: Page, mode: string, button: string) {
  await page.goto("/");
  await startIncognito(page);
  await page
    .getByLabel("Result", { exact: true })
    .selectOption({ label: mode });
  await page.getByLabel("Research question").fill(QUESTION);
  await page.getByRole("button", { name: button, exact: true }).click();
}

test("prompt export previews, copies, and downloads the exact exported text", async ({
  page,
  context: browserContext,
}) => {
  await browserContext.grantPermissions(["clipboard-read", "clipboard-write"]);
  const modes = await routeResearch(
    browserContext,
    frame({
      event: "research.prompt_export",
      schema_version: "1.0",
      research_request_id: REQUEST_ID,
      export: {
        context,
        exact_api_request: EXACT_REQUEST,
        exact_api_request_estimated_tokens: 1234,
        chat_prompt: CHAT_PROMPT,
        chat_prompt_version: "chat-ready-research-prompt-v1",
        chat_prompt_estimated_tokens: 42,
      },
      retrieval_usage: { status: "UNAVAILABLE", summary: null },
      skipped_steps: skipped,
    }),
  );

  await submit(page, "Export prompt", "Prepare prompt");

  const panel = page.getByTestId("prompt-export");
  await expect(panel).toBeVisible();
  expect(modes).toEqual(["prompt_export"]);
  await expect(panel).toContainText(
    "not verified against the original documents",
  );
  await expect(panel).toContainText(
    "sends archive passages outside this application",
  );
  await expect(panel).toContainText(
    "Skipped: answer generation and evidence check",
  );
  await expect(panel).toContainText("Retrieval costs unknown");
  await expect(panel).toContainText("Luna reranking was unavailable");
  await expect(panel).toContainText("≈ 42 tokens (estimate)");
  await expect(panel).toContainText("≈ 1,234 tokens (estimate)");
  await expect(panel.locator("pre").nth(1)).toHaveText(
    `${JSON.stringify(EXACT_REQUEST, null, 2)}\n`,
  );
  await expect(
    page.getByText("Validated answer", { exact: false }),
  ).toHaveCount(1);

  await panel.getByRole("button", { name: "Copy" }).first().click();
  await expect(panel.getByText("Copied.")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    CHAT_PROMPT,
  );

  const [markdown] = await Promise.all([
    page.waitForEvent("download"),
    panel.getByRole("button", { name: "Download Markdown" }).click(),
  ]);
  expect(markdown.suggestedFilename()).toBe(`research-${REQUEST_ID}-prompt.md`);
  expect(await readFile((await markdown.path())!, "utf8")).toBe(CHAT_PROMPT);

  const [json] = await Promise.all([
    page.waitForEvent("download"),
    panel.getByRole("button", { name: "Download JSON" }).click(),
  ]);
  expect(json.suggestedFilename()).toBe(
    `research-${REQUEST_ID}-api-request.json`,
  );
  expect(JSON.parse(await readFile((await json.path())!, "utf8"))).toEqual(
    EXACT_REQUEST,
  );
});

test("copying shows the failure notice when the clipboard API is unavailable", async ({
  page,
  context: browserContext,
}) => {
  await browserContext.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined });
  });
  await routeResearch(
    browserContext,
    frame({
      event: "research.prompt_export",
      schema_version: "1.0",
      research_request_id: REQUEST_ID,
      export: {
        context: {
          ...context,
          sources: [],
          fallback_reasons: ["NO_ELIGIBLE_SOURCES"],
        },
        exact_api_request: null,
        exact_api_request_estimated_tokens: null,
        chat_prompt: CHAT_PROMPT,
        chat_prompt_version: "chat-ready-research-prompt-v1",
        chat_prompt_estimated_tokens: 42,
      },
      retrieval_usage: { status: "NONE_RECORDED", summary: null },
      skipped_steps: skipped,
    }),
  );

  await submit(page, "Export prompt", "Prepare prompt");

  const panel = page.getByTestId("prompt-export");
  await expect(panel).toContainText("no eligible sources");
  await expect(
    panel.getByRole("button", { name: "Download JSON" }),
  ).toHaveCount(0);
  await panel.getByRole("button", { name: "Copy" }).click();
  await expect(
    panel.getByText("Copying failed. Select the text and copy it manually."),
  ).toBeVisible();
});

test("sources only lists labeled search hits with a page link and inert titles", async ({
  page,
  context: browserContext,
}) => {
  const modes = await routeResearch(
    browserContext,
    frame({
      event: "research.sources",
      schema_version: "1.0",
      research_request_id: REQUEST_ID,
      context,
      retrieval_usage: {
        status: "RECORDED",
        summary: {
          generation_model: null,
          input_tokens: 12,
          output_tokens: 0,
          estimated_cost_micro_usd: 3,
          conservative_cost_micro_usd: 0,
          unknown_usage_attempts: 0,
        },
      },
      skipped_steps: skipped,
    }),
  );

  await submit(page, "Sources only", "Find sources");

  const panel = page.getByTestId("sources-only");
  await expect(panel).toBeVisible();
  expect(modes).toEqual(["sources_only"]);
  await expect(panel).toContainText(
    "ranked search hits, not confirmed evidence",
  );
  await expect(panel).toContainText(`Rank 1 · ${UNTRUSTED_TITLE}`);
  await expect(panel).toContainText(
    "Page 3 · Published 2026-02-20 · Found by semantic search",
  );
  await expect(panel).toContainText(PASSAGE);
  await expect(panel).toContainText("Retrieval · 12 input tokens");
  await expect(panel.locator("img")).toHaveCount(0);
  expect(await page.evaluate(() => "injected" in window)).toBe(false);
  await expect(
    panel.getByRole("link", { name: "Open source location" }),
  ).toHaveAttribute(
    "href",
    `/documents/${DOCUMENT_ID}/versions/${VERSION_ID}?page=3`,
  );
  await expect(page.getByTestId("research-details")).toHaveCount(0);
});

test("focus selection stays separate from exclusive search and survives a result", async ({
  page,
  context: browser,
}) => {
  const items = Array.from({ length: 4 }, (_, i) => {
    const id = "10000000-0000-4000-8000-" + String(i + 2).padStart(12, "0");
    const version =
      "10000000-0000-4000-8000-" + String(i + 3).padStart(12, "0");
    return {
      document_id: id,
      document_version_id: version,
      title: "Example " + i,
      language: "en",
      document_type: "earnings_brief",
      media_type: "text/plain",
      byte_size: 32,
      created_at: "2026-10-11T12:00:00Z",
      captured_at: "2026-10-11T12:00:00Z",
      processing: {
        processing_run_id: id,
        document_version_id: version,
        state: "SEARCHABLE",
        error_summary: null,
      },
      original_url: `/api/v1/documents/${id}/versions/${version}/original`,
    };
  });
  await routeResearch(
    browser,
    frame({
      event: "research.sources",
      schema_version: "1.0",
      research_request_id: REQUEST_ID,
      context: { ...context, sources: [{ ...hit, scope: "focus" }] },
      retrieval_usage: { status: "NONE_RECORDED" },
      skipped_steps: skipped,
    }),
  );
  await page.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items, next_cursor: null } }),
  );
  await page.goto("/");
  await startIncognito(page);
  await expandDocumentGroup(page);
  const focus = (i: number) =>
    page.getByRole("button", { name: "Focus: Example " + i, exact: true });
  const filters = page.getByTestId("filters-scroll");
  const focused = filters.getByRole("region", { name: "Focus documents" });
  await expect(focused).toHaveCount(0);
  await focus(0).click();
  await expect(focused.getByRole("listitem")).toHaveText(["Example 0"]);
  await expect(focused.getByRole("checkbox")).toHaveCount(0);
  await focus(1).click();
  await expect(focus(1)).toHaveAttribute("aria-pressed", "true");
  await focus(2).click();
  await expect(focused.getByRole("listitem")).toHaveText([
    "Example 0",
    "Example 1",
    "Example 2",
  ]);
  await expect(focus(3)).toBeDisabled();
  await page
    .getByRole("button", {
      name: "Remove filter: Focus · Example 2",
      exact: true,
    })
    .click();
  await expect(focused.getByRole("listitem")).toHaveText([
    "Example 0",
    "Example 1",
  ]);
  await expect(focus(2)).toHaveAttribute("aria-pressed", "false");
  await focus(2).click();
  await expect(focus(3)).toBeDisabled();
  await focus(2).click();
  await expect(focus(3)).toBeEnabled();
  await page.getByLabel("Result", { exact: true }).selectOption("sources_only");
  await page.getByLabel("Research question").fill(QUESTION);
  const request = page.waitForRequest("**/api/v1/research-requests");
  const submitButton = page.getByRole("button", {
    name: "Find sources",
    exact: true,
  });
  await submitButton.click();
  expect((await request).postDataJSON().context).toMatchObject({
    document_ids: [],
    focus_document_ids: [items[0].document_id, items[1].document_id],
  });
  await expect(page.getByTestId("sources-only")).toContainText(
    "Focus · Rank 1",
  );
  await expect(
    page.getByText("No selected passage from: Example 1"),
  ).toBeVisible();
  await page.getByRole("radio", { name: "Selected documents" }).check();
  await expect(submitButton).toBeDisabled();
  await expect(page.getByTestId("sources-only")).toHaveCount(0);
  await focus(0).click();
  await focus(1).click();
  await expect(focused).toHaveCount(0);
  await expect(focus(0)).toHaveAttribute("aria-pressed", "false");
  const select = page.getByRole("checkbox", {
    name: "Select document: Example 1",
    exact: true,
  });
  await select.check();
  const summary = filters.getByText("Selected documents: 1.", { exact: true });
  const title = filters.getByText("Example 1", { exact: true });
  await expect(title).toBeHidden();
  await summary.click();
  await expect(title).toBeVisible();
  await expect(filters.getByText("Example 0", { exact: true })).toHaveCount(0);
  await expect(filters.getByRole("checkbox", { name: /Example/ })).toHaveCount(
    0,
  );
  await summary.click();
  await expect(title).toBeHidden();
  await expect(select).toBeChecked();
  await page
    .getByRole("button", { name: "Reset context", exact: true })
    .click();
  await expect(
    page.getByRole("radio", { name: "All saved documents" }),
  ).toBeChecked();
  await expect(page.getByLabel("Research question")).toHaveValue("");
  await expect(
    page.getByTestId("research-scroll").getByText(QUESTION, { exact: true }),
  ).toBeVisible();
});
