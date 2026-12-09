import { expect, test } from "@playwright/test";

test.beforeEach(async ({ context }) => {
  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-5.6-terra", "gpt-6-luna", "gpt-6.2-sol"],
        support_models: ["gpt-5.6-terra", "gpt-6-luna", "gpt-6.2-sol"],
      },
    }),
  );
});

test("Automatic search and the keyword strategy are independent request choices", async ({
  page,
  context,
}) => {
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-5.6-terra"],
        support_models: ["gpt-5.6-terra"],
        query_decomposition_enabled: true,
        automatic_query_decomposition_enabled: true,
      },
    }),
  );
  const insufficient = {
    event: "answer.insufficient",
    schema_version: "1.0",
    research_request_id: "10000000-0000-4000-8000-000000000001",
    coverage: "INSUFFICIENT",
    message: "No supporting evidence found.",
  };
  await context.route("**/api/v1/research-requests", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: `event: ${insufficient.event}\ndata: ${JSON.stringify(insufficient)}\n\n`,
    }),
  );

  await page.goto("/");
  const research = page.getByRole("region", { name: "Ask the archive" });
  const mode = research.getByLabel("Search mode", { exact: true });
  await expect(mode).toHaveValue("standard");
  await mode.selectOption({ label: "Automatic" });
  const strategy = research.getByLabel("Keyword strategy", { exact: true });
  await expect(strategy).toHaveValue("weighted_or");
  await expect(strategy.getByRole("option", { name: "Websearch" })).toHaveCount(
    1,
  );
  await strategy.selectOption({ label: "Simple OR" });
  const question = "What was revenue, and why did it grow?";
  await page.getByLabel("Research question").fill(question);
  const request = page.waitForRequest(
    (request) =>
      new URL(request.url()).pathname === "/api/v1/research-requests",
  );
  await page
    .getByRole("button", { name: "Ask the archive", exact: true })
    .click();
  expect((await request).postDataJSON()).toMatchObject({
    question,
    query_decomposition_mode: "auto",
    decompose_query: false,
    lexical_strategy: "plain_or",
  });
  await expect(page.getByText("No supporting evidence found.")).toBeVisible();
});

test("adjacent validated citations share a card and retain both source links", async ({
  page,
  context,
}) => {
  const identifier = (n: number) =>
    `10000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const stream = { schema_version: "1.0", research_request_id: identifier(1) };
  const statement = "Revenue increased and margins improved.";
  const excerpts = ["Revenue increased.", "Margins improved."];
  const events = [
    {
      ...stream,
      event: "answer.statement",
      statement_id: identifier(2),
      order: 0,
      text: statement,
    },
    ...excerpts.map((_, index) => ({
      ...stream,
      event: "answer.citation",
      statement_id: identifier(2),
      evidence_span_id: identifier(10 + index),
      display_order: index,
      relationship: "SUPPORTS",
    })),
    { ...stream, event: "answer.completed", coverage: "COMPLETE" },
  ];
  await context.route("**/api/v1/research-requests", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (event) =>
            `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
        )
        .join(""),
    }),
  );
  for (const [index, excerpt] of excerpts.entries()) {
    const spanId = identifier(10 + index);
    await context.route(`**/api/v1/evidence-spans/${spanId}`, (route) =>
      route.fulfill({
        json: {
          evidence_span_id: spanId,
          document_id: identifier(3),
          document_version_id: identifier(4),
          document_title: "Quarterly release",
          start_character: 0,
          end_character: excerpt.length,
          exact_text: excerpt,
          text_sha256: "a".repeat(64),
          locator: { kind: "PDF_PAGE", page: 2 },
          viewer_url: `/sources/${spanId}`,
          adjacency: {
            processing_run_id: identifier(5),
            block_ordinal: index,
            starts_block: true,
            ends_block: true,
            following_whitespace: "",
          },
        },
      }),
    );
  }

  await page.goto("/");
  await page
    .getByLabel("Research question")
    .fill("What did the release report?");
  await page
    .getByRole("button", { name: "Ask the archive", exact: true })
    .click();
  await expect(page.locator("blockquote")).toHaveText(excerpts.join(" "));
  await page.getByText("Individual citations (2)").click();
  for (const index of excerpts.keys()) {
    await expect(
      page.getByRole("link", { name: `Open cited excerpt ${index + 1}` }),
    ).toHaveAttribute("href", `/sources/${identifier(10 + index)}`);
  }
});

test("evidence rejection diagnostics are visible without expanding research details", async ({
  page,
  context,
}) => {
  const requestId = "10000000-0000-4000-8000-000000000001";
  const candidateId = "10000000-0000-4000-8000-000000000003";
  const evidenceText = "Revenue increased by 22.0%.";
  const events = [
    {
      event: "research.context",
      schema_version: "1.0",
      research_request_id: requestId,
      sources: [
        {
          retrieval_candidate_id: candidateId,
          chunk_id: "10000000-0000-7000-8000-000000000004",
          document_id: "10000000-0000-4000-8000-000000000005",
          document_version_id: "10000000-0000-4000-8000-000000000006",
          structure_block_id: "10000000-0000-4000-8000-000000000002",
          source_locator_kind: "TEXT_PASSAGE",
          page_number: null,
          text: evidenceText,
        },
      ],
    },
    {
      event: "research.failed",
      schema_version: "1.0",
      research_request_id: requestId,
      error: {
        code: "EVIDENCE_VALIDATION_FAILED",
        message: "Answer failed evidence validation.",
        request_id: requestId,
      },
      retriable: false,
      diagnostic: {
        unvalidated: true,
        answer_model: "gpt-5.6-terra",
        support_model: "gpt-5.6-luna",
        statements: [
          {
            ordinal: 0,
            text: "An unvalidated claim.",
            evidence: [
              {
                retrieval_candidate_id: candidateId,
                start_character: 0,
                end_character: Array.from(evidenceText).length,
              },
            ],
          },
        ],
        findings: [
          {
            rule: "STATEMENT_SUPPORT",
            statement_ordinal: 0,
            reason:
              "Canonical evidence does not support the complete statement.",
          },
        ],
      },
    },
  ];
  await context.route("**/api/v1/research-requests", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (event) =>
            `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
        )
        .join(""),
    }),
  );
  await page.goto("/");
  await page.getByLabel("Research question").fill("What was the revenue?");
  const submit = page.getByRole("button", {
    name: "Ask the archive",
    exact: true,
  });
  await expect(submit).toBeEnabled();
  await submit.click();

  const failure = page.getByRole("article").filter({
    has: page.getByRole("heading", { name: "Research stopped safely" }),
  });
  await expect(
    failure.getByText("An unvalidated claim.", { exact: true }),
  ).toBeVisible();
  await expect(failure.getByText(evidenceText, { exact: true })).toBeVisible();
  await expect(
    failure.getByText(
      "Canonical evidence does not support the complete statement.",
      { exact: false },
    ),
  ).toBeVisible();
  const details = page.getByTestId("research-details");
  await expect(details).not.toHaveAttribute("open", "");
  await expect(
    details.getByText("An unvalidated claim.", { exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Validated answer", exact: true }),
  ).toHaveCount(0);
});

test("the workspace starts with research and preserves import drafts and keyboard focus", async ({
  page,
}) => {
  await page.goto("/");
  const addSource = page.getByRole("button", {
    name: "Add source",
    exact: true,
  });
  const question = page.getByLabel("Research question");
  await expect(question).toBeVisible();
  await expect(question).toHaveValue("");
  await expect(addSource).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByLabel("PDF document")).toBeHidden();
  await expect(page.getByText(/^Step [124]$/)).toHaveCount(0);
  await question.fill("What does this company do?");

  await addSource.click();
  await expect(addSource).toHaveAttribute("aria-expanded", "true");
  await expect(
    page.locator(`[id="${await addSource.getAttribute("aria-controls")}"]`),
  ).toBeFocused();
  await page.getByText("Paste text", { exact: true }).click();
  await expect(
    page.getByRole("radio", { name: "Paste text", exact: true }),
  ).toBeChecked();
  await page.getByLabel("Research text").fill("Synthetic source text.");
  await page.getByLabel("Document title").fill("Synthetic draft");
  const importCategory = page.locator("form").getByLabel("Document category");
  await importCategory.selectOption("transcript");
  await page.getByLabel("Publication date").fill("2026-10-13");
  await page.getByRole("button", { name: "Close import", exact: true }).click();
  await expect(addSource).toBeFocused();
  await expect(page.getByLabel("Research text")).toBeHidden();
  await expect(question).toHaveValue("What does this company do?");

  await addSource.click();
  await expect(page.getByLabel("Research text")).toHaveValue(
    "Synthetic source text.",
  );
  await expect(page.getByLabel("Document title")).toHaveValue(
    "Synthetic draft",
  );
  await expect(page.getByLabel("Publication date")).toHaveValue("2026-10-13");
  await expect(importCategory).toHaveValue("transcript");
});

test("document category edits can be found with the list filter", async ({
  page,
  context,
}) => {
  const documentId = "10000000-0000-4000-8000-000000000001";
  const versionId = "10000000-0000-4000-8000-000000000002";
  const title = "Synthetic earnings call";
  let documentType = "earnings_brief";
  await context.route("**/api/v1/documents?*", (route) => {
    const filter = new URL(route.request().url()).searchParams.get(
      "document_type",
    );
    const entry = {
      document_id: documentId,
      document_version_id: versionId,
      document_type: documentType,
      title,
      language: "en",
      media_type: "text/plain",
      byte_size: 42,
      created_at: "2026-12-01T10:00:00Z",
      captured_at: "2026-12-01T10:00:00Z",
      processing: null,
      original_url: `/api/v1/documents/${documentId}/versions/${versionId}/original`,
    };
    return route.fulfill({
      json: {
        items: filter === null || filter === documentType ? [entry] : [],
        next_cursor: null,
      },
    });
  });
  await context.route(`**/api/v1/documents/${documentId}/category`, (route) => {
    const request = route.request();
    expect(request.method()).toBe("PUT");
    documentType = request.postDataJSON().document_type;
    return route.fulfill({
      json: { document_id: documentId, document_type: documentType },
    });
  });

  await page.goto("/");
  const filters = page.getByRole("group", { name: "Document list filters" });
  const filter = filters.getByRole("combobox", { name: "Document category" });
  const source = page.getByRole("listitem").filter({ hasText: title });
  await expect(source).toBeVisible();
  await filter.selectOption("transcript");
  await expect(source).toHaveCount(0);
  await filter.selectOption("");
  await source.getByText("Document details", { exact: true }).click();
  await source
    .getByRole("combobox", { name: "Document category" })
    .selectOption("transcript");
  await source.getByRole("button", { name: "Save category" }).click();
  await expect(source.getByRole("status")).toHaveText("Category saved.");
  await filter.selectOption("transcript");
  await expect(source.getByText(/Transcript · Published/)).toBeVisible();
});

test("collapsed model settings preserve independent answer and evidence-check choices", async ({
  page,
}) => {
  await page.goto("/");
  const settings = page.getByTestId("model-settings");
  const summary = settings.locator(":scope > summary");
  await expect(settings).toBeVisible();
  await expect(settings).not.toHaveAttribute("open", "");
  await expect(page.getByLabel("Answer model", { exact: true })).toBeHidden();
  await summary.click();
  await page
    .getByLabel("Answer model", { exact: true })
    .selectOption("gpt-6-luna");
  await page
    .getByLabel("Evidence-check model", { exact: true })
    .selectOption("gpt-5.6-terra");
  await summary.click();
  await expect(summary).toContainText("GPT-6 Luna / GPT-5.6 Terra");
  await page
    .getByRole("button", { name: "Hide documents", exact: true })
    .click();
  await expect(
    page.getByRole("region", { name: "Documents", exact: true }),
  ).toBeHidden();
  await expect(
    page.getByRole("radio", { name: "All saved documents", exact: true }),
  ).toBeVisible();
  await summary.click();
  await expect(page.getByLabel("Answer model", { exact: true })).toHaveValue(
    "gpt-6-luna",
  );
  await expect(
    page.getByLabel("Evidence-check model", { exact: true }),
  ).toHaveValue("gpt-5.6-terra");
});

test("desktop columns become a collapsible single-column workspace on narrow screens", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  const documents = page.getByRole("region", {
    name: "Documents",
    exact: true,
  });
  const research = page.getByRole("region", {
    name: "Ask the archive",
    exact: true,
  });
  await expect(documents).toBeVisible();
  await expect(research).toBeVisible();
  const sidebar = await documents.boundingBox();
  const main = await research.boundingBox();
  expect(sidebar).not.toBeNull();
  expect(main).not.toBeNull();
  expect(main!.x).toBeGreaterThanOrEqual(sidebar!.x + sidebar!.width);

  await page.setViewportSize({ width: 390, height: 844 });
  await page
    .getByRole("button", { name: "Hide documents", exact: true })
    .click();
  await expect(documents).toBeHidden();
  await expect(page.getByLabel("Research question")).toBeInViewport();
  const dimensions = await page.evaluate(() => ({
    content: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
  }));
  expect(dimensions.content).toBeLessThanOrEqual(dimensions.viewport);
  await page
    .getByRole("button", { name: "Show documents", exact: true })
    .click();
  await expect(documents).toBeVisible();
});
