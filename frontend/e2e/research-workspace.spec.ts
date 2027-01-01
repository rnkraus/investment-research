import { expandDocumentGroup } from "./document-groups";
import { expect, test } from "@playwright/test";
import { startIncognito } from "./incognito";

test.beforeEach(async ({ context }) => {
  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
        support_models: ["gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol"],
      },
    }),
  );
});

for (const choice of [
  "Accept correction",
  "Use original",
  "Edit question",
  "Dismiss spelling suggestion",
  "Unavailable",
] as const) {
  test(`spelling preview above the composer: ${choice}`, async ({
    page,
    context,
  }) => {
    const original = "Which costumers does IREN have?";
    const corrected = "Which customers does IREN have?";
    const checked: string[] = [];
    const submitted: string[] = [];
    await context.route(
      "**/api/v1/research-requests/spelling-suggestion",
      (route) => {
        const { question } = route.request().postDataJSON();
        checked.push(question);
        if (choice === "Unavailable") return route.fulfill({ status: 503 });
        return route.fulfill({
          json: {
            edits:
              question === original
                ? [{ start: 6, end: 15, replacement: "customers" }]
                : [],
          },
        });
      },
    );
    await context.route("**/api/v1/research-requests", (route) => {
      submitted.push(route.request().postDataJSON().question);
      return route.fulfill({
        contentType: "text/event-stream",
        body: `event: answer.insufficient\ndata: ${JSON.stringify({
          event: "answer.insufficient",
          schema_version: "1.0",
          research_request_id: "10000000-0000-4000-8000-000000000001",
          coverage: "INSUFFICIENT",
          message: "No supporting evidence found.",
        })}\n\n`,
      });
    });
    await page.goto("/");
    const question = page.getByLabel("Research question");
    const ask = page.getByRole("button", {
      name: "Ask the archive",
      exact: true,
    });
    const preview = page.getByRole("complementary", { name: "Did you mean?" });
    if (choice === "Dismiss spelling suggestion") {
      await context.route("**/api/v1/conversations**", (route) =>
        route.fulfill({ json: { items: [], next_cursor: null } }),
      );
      await page.getByRole("tab", { name: "Chats" }).click();
      await page.getByRole("button", { name: "New chat", exact: true }).click();
    }
    await startIncognito(page);
    await question.fill(original);
    await expect(ask).toBeEnabled();
    const initialY = (await question.boundingBox())!.y;
    await ask.click();

    if (choice !== "Unavailable") {
      await expect(preview.locator("mark")).toHaveText("customers");
      await expect(preview).toBeInViewport({ ratio: 1 });
      await expect(question).toHaveValue(original);
      const box = (await preview.boundingBox())!;
      const questionBox = (await question.boundingBox())!;
      expect(box.y + box.height).toBeLessThanOrEqual(questionBox.y);
      expect(questionBox.y).toBeCloseTo(initialY, 0);
      expect(submitted).toEqual([]);
      await expect(ask).toBeDisabled();
      if (choice === "Dismiss spelling suggestion") {
        await preview.getByRole("button", { name: choice }).click();
        await expect(preview).toHaveCount(0);
        await expect(question).toBeFocused();
        await expect(question).toHaveValue(original);
        await expect(ask).toBeEnabled();
        expect(checked).toEqual([original]);
        expect(submitted).toEqual([]);
        return;
      }
      if (choice === "Edit question") {
        await question.fill(corrected);
        await expect(preview).toHaveCount(0);
        await ask.click();
      } else {
        await preview
          .getByRole("button", { name: choice, exact: true })
          .click();
      }
    }

    await expect(page.getByText("No supporting evidence found.")).toBeVisible();
    const selected =
      choice === "Accept correction" || choice === "Edit question"
        ? corrected
        : original;
    await expect(question).toHaveValue("");
    await expect(
      page.getByTestId("research-scroll").getByText(selected, { exact: true }),
    ).toBeVisible();
    await expect(preview).toHaveCount(0);
    expect(checked).toEqual(
      choice === "Edit question" ? [original, corrected] : [original],
    );
    expect(submitted).toEqual([selected]);
  });
}

test("Automatic search and the keyword strategy are independent request choices", async ({
  page,
  context,
}) => {
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-6.1-terra", "gpt-6.2-sol"],
        support_models: ["gpt-6.1-terra", "gpt-6.2-sol"],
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
    provider_usage: {
      generation_model: null,
      input_tokens: null,
      output_tokens: null,
      estimated_cost_micro_usd: null,
      conservative_cost_micro_usd: 100,
      unknown_usage_attempts: 1,
    },
  };
  let submissions = 0;
  await context.route("**/api/v1/research-requests", (route) => {
    submissions += 1;
    return route.fulfill({
      contentType: "text/event-stream",
      body: `event: ${insufficient.event}\ndata: ${JSON.stringify(insufficient)}\n\n`,
    });
  });

  await page.goto("/");
  await startIncognito(page);
  const research = page.getByRole("region", { name: "Ask the archive" });
  const settings = research.getByRole("button", { name: "Search settings" });
  const followUps = research.getByRole("button", { name: "Follow-ups" });
  await expect(research.getByLabel("Research question")).toHaveValue("");
  await expect(
    research.getByTestId("research-scroll").getByRole("button"),
  ).toHaveCount(0);
  expect(submissions).toBe(0);
  await followUps.click();
  await expect(
    research.getByRole("radio", { name: "Off", exact: true }),
  ).not.toBeChecked();
  await expect(
    research.getByRole("radio", { name: "AI-assisted" }),
  ).toBeChecked();
  await settings.click();
  const filters = research.getByRole("group", { name: "Search settings" });
  const mode = filters.getByLabel("Search mode", { exact: true });
  await expect(mode).toHaveValue("standard");
  await mode.selectOption({ label: "Automatic" });
  const strategy = filters.getByLabel("Keyword strategy", { exact: true });
  await expect(strategy).toHaveValue("weighted_or");
  await expect(strategy.getByRole("option", { name: "Websearch" })).toHaveCount(
    1,
  );
  await strategy.selectOption({ label: "Simple OR" });
  const question = "What was revenue, and why did it grow?";
  const questionField = research.getByLabel("Research question");
  const modeBox = (await mode.boundingBox())!;
  const strategyBox = (await strategy.boundingBox())!;
  expect(strategyBox.y).toBeGreaterThanOrEqual(modeBox.y + modeBox.height);
  await settings.click();
  await expect(mode).toBeHidden();
  await settings.click();
  await expect(mode).toHaveValue("automatic");
  await settings.click();
  await questionField.fill(question);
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
  const result = page.getByText("No supporting evidence found.");
  const usage = page.getByText("Some usage unavailable", { exact: false });
  await expect(result).toBeVisible();
  await expect(usage).toContainText("$0.0001 counted conservatively");
  await expect(usage).not.toContainText("Est.");
  for (const [control, alternate] of [
    [mode, "standard"],
    [strategy, "weighted_or"],
    [page.getByLabel("Answer model", { exact: true }), "gpt-6.2-sol"],
    [page.getByLabel("Evidence-check model", { exact: true }), "gpt-6.2-sol"],
  ] as const) {
    if (control === mode) await settings.click();

    const original = await control.inputValue();
    expect(alternate).not.toBe(original);
    await control.selectOption(alternate);
    await expect(result).toHaveCount(0);
    await expect(usage).toHaveCount(0);
    await control.selectOption(original);
    if (control === strategy) await settings.click();
    await expect(result).toBeVisible();
    await expect(usage).toBeVisible();
  }
  expect(submissions).toBe(1);
});

test("adjacent citations stay compact and open the correct original on desktop and mobile", async ({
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
      retrieval_rank: index === 0 ? 8 : 2,
    })),
    {
      ...stream,
      event: "answer.completed",
      coverage: "COMPLETE",
      provider_usage: {
        generation_model: "gpt-6.2-sol",
        input_tokens: 12_480,
        output_tokens: 842,
        estimated_cost_micro_usd: 18_400,
        cost_by_operation_micro_usd: {
          FOLLOW_UP_REWRITE: 400,
          ANSWER_GENERATION: 18_000,
        },
        conservative_cost_micro_usd: 0,
        unknown_usage_attempts: 0,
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
  await context.route(
    `**/api/v1/documents/${identifier(3)}/versions/${identifier(4)}/original`,
    (route) =>
      route.fulfill({ contentType: "application/pdf", body: "%PDF-1.7" }),
  );

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await startIncognito(page);
  await page
    .getByLabel("Research question")
    .fill("What did the release report?");
  await page
    .getByRole("button", { name: "Ask the archive", exact: true })
    .click();
  const answerSources = page.getByTestId("answer-sources");
  await expect(answerSources).toBeVisible();
  await expect(answerSources).not.toHaveAttribute("open", "");
  await answerSources.locator(":scope > summary").click();
  const citation = page.getByRole("link", {
    name: "Open original source: Quarterly release · Page 2",
  });
  await expect(citation).toBeVisible();
  await expect(citation).toHaveAccessibleDescription("Retrieval ranks #2, #8");
  const pageBadge = citation.getByText("Page 2", { exact: true });
  const rankLabel = citation.getByText("Retrieval ranks #2, #8", {
    exact: true,
  });
  await expect(rankLabel).toBeVisible();
  expect((await rankLabel.boundingBox())!.y).toBeGreaterThanOrEqual(
    (await pageBadge.boundingBox())!.y +
      (await pageBadge.boundingBox())!.height,
  );
  await expect(
    page.getByText("12,480 input tokens", { exact: false }),
  ).toHaveText(
    "GPT-6.2 Sol · 12,480 input tokens · 842 output tokens · Est. $0.0184",
  );
  const price = page.getByRole("button", { name: "Est. $0.0184" });
  await expect(price).toHaveCount(2);
  await expect(page.getByText("Chat total", { exact: true })).toBeVisible();
  await price.first().hover();
  const tooltip = page.getByRole("tooltip");
  await expect(tooltip).toContainText("Follow-up rewrite$0.0004");
  await expect(tooltip).toContainText("Answer generation$0.0180");
  await expect(tooltip).toContainText("Pinecone excluded");
  await page.mouse.move(0, 0);
  await price.last().focus();
  await expect(tooltip).toContainText("Follow-up rewrite$0.0004");
  await price.last().press("Escape");
  await expect(tooltip).toBeHidden();
  await expect(page.locator("blockquote")).toBeHidden();
  await page.getByText("Show cited text", { exact: true }).click();
  await expect(page.locator("blockquote")).toHaveText(excerpts.join(" "));
  await page.getByText("Individual citations (2)").click();
  for (const index of excerpts.keys()) {
    await expect(
      page.getByRole("link", { name: `Open cited excerpt ${index + 1}` }),
    ).toHaveAttribute("href", `/sources/${identifier(10 + index)}`);
  }

  await citation.click();
  const preview = page.getByRole("complementary", { name: "Source preview" });
  await expect(preview.locator("blockquote")).toHaveCount(0);
  await expect(
    preview.getByRole("heading", { name: "Source preview" }),
  ).toBeFocused();
  await expect(preview.locator("iframe")).toHaveAttribute(
    "src",
    /^blob:.*#page=2&view=FitH&navpanes=0$/,
  );
  await expect(page.getByText(statement, { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(preview).toBeHidden();
  await expect(citation).toBeFocused();

  await page.setViewportSize({ width: 390, height: 844 });
  const popupPromise = page.waitForEvent("popup");
  await citation.click();
  const original = await popupPromise;
  await expect(
    original.getByRole("heading", { name: "Original PDF" }),
  ).toBeVisible();
  await expect(original.locator("blockquote")).toHaveText(excerpts[0]);
  await expect(original.locator("iframe")).toHaveAttribute(
    "src",
    /^blob:.*#page=2&view=FitH&navpanes=0$/,
  );
  await expect(preview).toBeHidden();
});

for (const mixed of [false, true]) {
  test(
    mixed
      ? "unsupported claim is isolated beside a validated citation"
      : "unsupported claims show warnings without a global failure",
    async ({ page, context }) => {
      const requestId = "10000000-0000-4000-8000-000000000001";
      const candidateId = "10000000-0000-4000-8000-000000000003";
      const evidenceText = "Revenue increased by 22.0%.";
      await context.route("**/api/v1/conversations**", (route) =>
        route.fulfill({ status: 503 }),
      );
      const events: Record<string, unknown>[] = [
        {
          event: "research.turn",
          schema_version: "1.0",
          research_request_id: requestId,
          conversation_id: "10000000-0000-4000-8000-000000000011",
          turn_id: "10000000-0000-4000-8000-000000000012",
          ordinal: 0,
          state: "PENDING",
          replayed: false,
        },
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
            answer_model: "gpt-6.1-terra",
            support_model: "gpt-6-luna",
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
      if (mixed) {
        const diagnostic = events.pop()!.diagnostic;
        const common = {
          schema_version: "1.0",
          research_request_id: requestId,
        };
        const statement_id = "10000000-0000-4000-8000-000000000022";
        await context.route("**/api/v1/evidence-spans/*", (route) =>
          route.fulfill({ status: 404 }),
        );
        events.push(
          {
            ...common,
            event: "answer.statement",
            statement_id,
            order: 0,
            text: "Confirmed claim.",
          },
          {
            ...common,
            event: "answer.citation",
            statement_id,
            evidence_span_id: "10000000-0000-4000-8000-000000000023",
            display_order: 0,
            relationship: "SUPPORTS",
          },
          {
            ...common,
            event: "answer.completed",
            coverage: "PARTIAL",
            diagnostic,
          },
        );
      }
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

      await expect(page.getByText("Research stopped safely")).toHaveCount(0);
      const failure = page.getByRole("group", {
        name: "Unverified statement",
      });
      if (mixed) {
        await expect(page.getByText("Partially verified answer")).toBeVisible();
        await expect(
          page.getByText("Confirmed claim.", { exact: true }),
        ).toBeVisible();
        await expect(
          page.getByRole("button", { name: "Show citation 1" }),
        ).toBeVisible();
        await expect(failure.getByText("Confirmed claim.")).toHaveCount(0);
      }
      await expect(
        failure.getByText("An unvalidated claim.", { exact: true }),
      ).toBeVisible();
      await expect(
        failure.getByText(evidenceText, { exact: true }),
      ).toBeHidden();
      await failure
        .getByRole("button", { name: "Unverified statement", expanded: false })
        .click();
      await expect(
        failure.getByText(evidenceText, { exact: true }),
      ).toBeVisible();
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
    },
  );
}

test("the workspace starts with research and preserves import drafts and keyboard focus", async ({
  page,
}) => {
  await page.goto("/");
  const addSource = page.getByRole("button", {
    name: "New document",
    exact: true,
  });
  const question = page.getByLabel("Research question");
  await expect(question).toBeVisible();
  await expect(question).toHaveValue("");
  await expect(addSource).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByLabel("PDF document")).toBeHidden();
  await expect(page.getByText(/^Step [124]$/)).toHaveCount(0);
  await question.fill("What does this company do?");

  await page
    .getByRole("button", { name: "Search archive", exact: true })
    .click();
  await expect(question).toBeHidden();
  await expect(page.getByLabel("Ticker, title, or keywords")).toBeVisible();
  await page.getByRole("button", { name: "Research", exact: true }).click();
  await expect(question).toHaveValue("What does this company do?");

  const sidebarBounds = () =>
    Promise.all([
      page.getByTestId("documents-scroll").boundingBox(),
      page.getByTestId("filters-scroll").boundingBox(),
    ]);
  const [left, right] = await sidebarBounds();
  await addSource.click();
  await expect(question).toBeHidden();
  const panel = page.getByRole("region", {
    name: "Document import and processing",
  });
  await expect(panel).toBeVisible();
  expect(await sidebarBounds()).toEqual([left, right]);
  const bounds = (await panel.boundingBox())!;
  expect(bounds.x).toBeGreaterThanOrEqual(left!.x + left!.width);
  expect(bounds.x + bounds.width).toBeLessThanOrEqual(right!.x);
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
  await expect(importCategory).toHaveValue("other");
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
  await expandDocumentGroup(page);
  await expect(source).toBeVisible();
  await expect(filter.getByRole("option")).toHaveText([
    "All categories",
    "Annual report",
    "Quarterly report",
    "Earnings release",
    "Transcript",
    "Investor presentation",
    "Press release",
    "Regulatory filing",
    "Research report",
    "News & commentary",
    "Other",
  ]);
  await filter.selectOption("press_release");
  await expect(source).toHaveCount(0);
  await filter.selectOption("");
  await expandDocumentGroup(page);
  await source.getByLabel(`Actions for ${title}`).click();
  await source.getByRole("button", { name: "Edit document info" }).click();
  const info = page.getByTestId("document-info");
  await info
    .getByRole("combobox", { name: "Document category" })
    .selectOption("press_release");
  await info.getByRole("button", { name: "Save category" }).click();
  await expect(info.getByRole("status")).toHaveText("Category saved.");
  await filter.selectOption("press_release");
  await expandDocumentGroup(page);
  await source.getByLabel(`Actions for ${title}`).click();
  await source.getByRole("button", { name: "Edit document info" }).click();
  await expect(
    info.getByRole("combobox", { name: "Document category" }),
  ).toHaveValue("press_release");
  await expect(info.getByText("Published", { exact: true })).toBeVisible();
});

test("the document sidebar groups sources and shares selections across company groups", async ({
  page,
  context,
}) => {
  const identifier = (n: number) =>
    `10000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const createdAt = "2026-12-01T10:00:00Z";
  function document(n: number, title: string) {
    const id = identifier(n);
    const version = identifier(n + 10);
    return {
      document_id: id,
      document_version_id: version,
      title,
      document_type: "earnings_brief",
      language: "en",
      media_type: "application/pdf",
      byte_size: 42,
      created_at: createdAt,
      captured_at: createdAt,
      processing: {
        processing_run_id: identifier(n + 20),
        document_version_id: version,
        state: "SEARCHABLE",
        error_summary: null,
      },
      original_url: `/api/v1/documents/${id}/versions/${version}/original`,
    };
  }
  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            ...document(1, "Shared report"),
            companies: [
              {
                company_id: identifier(31),
                name: "Northstar",
                ticker: "NSTR",
                created_at: createdAt,
              },
              {
                company_id: identifier(32),
                name: "Blue Ridge",
                created_at: createdAt,
              },
            ],
          },
          { ...document(3, "Another report"), username: "samresearch" },
          {
            ...document(2, "Author report"),
            author_name: "Sam Lee",
            username: "@SamResearch",
          },
          { ...document(4, "Unassigned report") },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.goto("/");
  const northstar = page.locator("details").filter({
    has: page
      .locator("summary")
      .getByTitle("Northstar (NSTR)", { exact: true }),
  });
  const blueRidge = page.locator("details").filter({
    has: page.locator("summary").getByText("Blue Ridge", { exact: true }),
  });
  const shared = northstar.getByText("Shared report", { exact: true });
  const groups = page
    .getByTestId("documents-scroll")
    .locator("fieldset details")
    .filter({ has: page.locator("ul") });
  await expect(groups).toHaveCount(4);
  const authorName = groups.getByTitle("Sam Lee (@SamResearch)", {
    exact: true,
  });
  const companyName = northstar.getByTitle("Northstar (NSTR)", { exact: true });
  await expect(authorName).toBeVisible();
  await expect(companyName).toBeVisible();
  expect(await authorName.evaluate((el) => el.clientWidth)).toBe(
    await companyName.evaluate((el) => el.clientWidth),
  );
  await expect(page.getByLabel(/^Actions for group /)).toHaveCount(2);
  await expect(groups.locator(":scope > summary")).toHaveCount(4);
  await expect(
    page.getByTestId("documents-scroll").locator("details[open]"),
  ).toHaveCount(0);
  await expect(shared).toBeHidden();
  const selectNorthstar = page.getByRole("checkbox", {
    name: "Select group: Northstar (NSTR)",
  });
  const selectBlueRidge = page.getByRole("checkbox", {
    name: "Select group: Blue Ridge",
  });
  await selectNorthstar.scrollIntoViewIfNeeded();
  const box = await selectNorthstar.boundingBox();
  const summary = await northstar.locator("summary").boundingBox();
  if (!box || !summary) throw new Error("Group controls are not visible");
  expect(summary.x).toBeGreaterThan(box.x + box.width);
  await page.mouse.click(box.x - 2, box.y + box.height / 2);
  await expect(shared).toBeHidden();
  await expect(selectNorthstar).not.toBeChecked();
  await selectNorthstar.check();
  await expect(shared).toBeHidden();
  await expect(selectBlueRidge).toBeChecked();
  await selectBlueRidge.uncheck();
  await expect(selectNorthstar).not.toBeChecked();
  await northstar.locator("summary").click();
  await expect(shared).toBeVisible();
  await expect(
    blueRidge.getByText("Shared report", { exact: true }),
  ).toBeHidden();
  await northstar.locator("summary").click();
  await expect(shared).toBeHidden();
  await expandDocumentGroup(page, "Northstar (NSTR)");
  await expandDocumentGroup(page, "Blue Ridge");
  await northstar
    .getByRole("checkbox", { name: "Select document: Shared report" })
    .check();
  await expect(
    blueRidge.getByRole("checkbox", { name: "Select document: Shared report" }),
  ).toBeChecked();
  await expect(
    page.getByText("Selected documents: 1.", { exact: true }),
  ).toBeVisible();
  await expect(
    northstar.getByRole("link", { name: "Open original: Shared report" }),
  ).toBeHidden();
  const actions = northstar.getByRole("button", {
    name: "Actions for Shared report",
  });
  await expect(actions).toBeInViewport({ ratio: 1 });
  await actions.click();
  await expect(actions).toHaveAttribute("aria-expanded", "true");
  await actions.press("Escape");
  await expect(actions).toHaveAttribute("aria-expanded", "false");
  await actions.click();
  await expect(
    northstar.getByText("Searchable", { exact: true }),
  ).toBeVisible();
  await expect(
    northstar.getByRole("link", { name: "Open original: Shared report" }),
  ).toBeVisible();
  await northstar.getByRole("button", { name: "Edit document info" }).click();
  const info = page.getByTestId("document-info");
  await expect(
    info.getByText("Document details", { exact: true }),
  ).toBeVisible();
  await expect(
    info.getByText("Edit source attribution", { exact: true }),
  ).toBeVisible();
  await expect(
    info.getByRole("button", { name: "Edit companies for Shared report" }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Close document", exact: true })
    .click();
  const selectAuthor = page.getByRole("checkbox", {
    name: "Select group: Sam Lee (@SamResearch)",
  });
  await selectAuthor.check();
  await expandDocumentGroup(page, "Sam Lee (@SamResearch)");
  await page
    .getByRole("checkbox", {
      name: "Select document: Author report",
      exact: true,
    })
    .uncheck();
  await expect(selectAuthor).toHaveJSProperty("indeterminate", true);
  await selectAuthor.click();
  await expect(selectAuthor).toBeChecked();
  await selectAuthor.uncheck();
  await expect(selectNorthstar).toBeChecked();
  await expandDocumentGroup(page);
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText("Author report", { exact: true }),
  ).toBeVisible();
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText("Another report", { exact: true }),
  ).toBeVisible();
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText("Unassigned report", { exact: true }),
  ).toBeVisible();
});

test("model choices sit beside submit on desktop and stay visible on mobile", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  const settings = page.getByRole("group", { name: "Model settings" });
  const answerModel = settings.getByLabel("Answer model", { exact: true });
  const supportModel = settings.getByLabel("Evidence-check model", {
    exact: true,
  });
  const question = page.getByLabel("Research question");
  const submit = page.getByRole("button", {
    name: "Ask the archive",
    exact: true,
  });
  await expect(settings).toBeVisible();
  const questionBox = (await question.boundingBox())!;
  const submitBox = (await submit.boundingBox())!;
  const settingsBox = (await settings.boundingBox())!;
  expect(settingsBox.y).toBeGreaterThanOrEqual(
    questionBox.y + questionBox.height,
  );
  expect(submitBox.x).toBeGreaterThan(settingsBox.x + settingsBox.width);
  expect(settingsBox.y + settingsBox.height).toBeCloseTo(
    submitBox.y + submitBox.height,
    0,
  );
  await answerModel.selectOption("gpt-6-luna");
  await supportModel.selectOption({ label: "GPT-6.1 Terra" });
  await page
    .getByRole("button", { name: "Hide documents", exact: true })
    .click();
  await expect(
    page.getByRole("region", { name: "Documents", exact: true }),
  ).toBeHidden();
  await expect(
    page.getByRole("radio", { name: "All saved documents", exact: true }),
  ).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(answerModel).toBeVisible();
  await expect(supportModel).toBeVisible();
  const mobileQuestion = (await question.boundingBox())!;
  const mobileSubmit = (await submit.boundingBox())!;
  const mobileSettings = (await settings.boundingBox())!;
  expect(mobileSubmit.y).toBeGreaterThan(
    mobileSettings.y + mobileSettings.height,
  );
  expect(mobileSettings.x + mobileSettings.width).toBeLessThanOrEqual(
    mobileQuestion.x + mobileQuestion.width,
  );
  await expect(answerModel).toHaveValue("gpt-6-luna");
  await expect(supportModel).toHaveValue("gpt-6.1-terra");
});

test("mobile drawers preserve the research draft and restore focus", async ({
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

  const filters = page.getByTestId("filters-scroll");
  await expect(documents.getByLabel("Source format")).toHaveCount(0);
  await expect(documents.getByLabel("Processing status")).toHaveCount(0);
  const category = await filters.getByLabel("Document category").boundingBox();
  const formatFilter = await filters.getByLabel("Source format").boundingBox();
  const company = await filters
    .getByLabel("Find a company by name or ticker")
    .boundingBox();
  const statusFilter = await filters
    .getByLabel("Processing status")
    .boundingBox();
  const filterBox = await filters.boundingBox();
  expect(category).not.toBeNull();
  expect(formatFilter).not.toBeNull();
  expect(company).not.toBeNull();
  expect(statusFilter).not.toBeNull();
  expect(filterBox).not.toBeNull();
  expect(filterBox!.x).toBeGreaterThanOrEqual(main!.x + main!.width);
  expect(category!.y).toBeLessThan(formatFilter!.y);
  expect(formatFilter!.y).toBeLessThan(company!.y);
  expect(statusFilter!.y).toBeGreaterThan(company!.y);
  expect(statusFilter!.width).toBeCloseTo(formatFilter!.width, 0);
  expect(statusFilter!.x + statusFilter!.width).toBeLessThan(
    filterBox!.x + filterBox!.width,
  );

  const question = page.getByLabel("Research question");
  await question.fill("Draft on mobile");
  const showDocuments = page.getByRole("button", {
    name: "Show documents",
    exact: true,
  });
  const showFilters = page.getByRole("button", {
    name: "Show filters",
    exact: true,
  });
  for (const width of [960, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(documents).toBeHidden();
    for (const button of [showDocuments, showFilters]) {
      await expect(button).toBeInViewport({ ratio: 1 });
      await button.click({ trial: true });
      const box = (await button.boundingBox())!;
      expect(box.y).toBeLessThan(16);
      expect(
        button === showDocuments ? box.x : width - box.x - box.width,
      ).toBeLessThan(16);
    }
  }
  await expect(question).toBeInViewport();
  await showFilters.click();
  await expect(page.getByRole("dialog", { name: "Filters" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(showFilters).toBeFocused();
  await expect(question).toHaveValue("Draft on mobile");
  const dimensions = await page.evaluate(() => ({
    content: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
  }));
  expect(dimensions.content).toBeLessThanOrEqual(dimensions.viewport);
  await page
    .getByRole("button", { name: "Show documents", exact: true })
    .click();
  await expect(documents).toBeVisible();
  await page.getByRole("button", { name: "New document" }).click();
  await expect(documents).toBeHidden();
  await expect(page.getByLabel("PDF document")).toBeVisible();
  await page.getByRole("button", { name: "Close import" }).click();
  await expect(question).toHaveValue("Draft on mobile");
});

test("desktop scroll boundaries isolate documents, research and filters", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await page.goto("/");
  await expect(
    page.getByRole("group", { name: "Model settings" }),
  ).toBeVisible();
  const regions = ["documents-scroll", "research-scroll", "filters-scroll"].map(
    (id) => page.getByTestId(id),
  );
  for (const region of regions) {
    await region.evaluate((element) => {
      const list = document.createElement("ol");
      for (let i = 1; i <= 100; i++) {
        const row = document.createElement("li");
        row.textContent = "Synthetic source " + i;
        list.append(row);
      }
      element.append(list);
      element.scrollTop = 150;
    });
  }
  const composer = page.getByLabel("Research question");
  const views = page.getByRole("group", { name: "Archive workspace" });
  const fixed = async () =>
    Promise.all([composer.boundingBox(), views.boundingBox()]);
  const initial = await fixed();
  for (const region of regions) {
    for (const direction of [1, -1]) {
      await region.evaluate((el, sign) => {
        el.scrollTop = sign > 0 ? el.scrollHeight : 0;
      }, direction);
      await region.hover();
      await page.mouse.wheel(0, direction * 600);
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      for (const other of regions) {
        if (other !== region)
          expect(await other.evaluate((el) => el.scrollTop)).toBe(150);
      }
      expect(await fixed()).toEqual(initial);
      if (direction === 1 && region === regions[1]) {
        await expect(
          region.getByText("Synthetic source 100", { exact: true }),
        ).toBeInViewport({ ratio: 1 });
      }
    }
    await region.evaluate((el) => {
      el.scrollTop = 150;
    });
  }
});

test("desktop sidebars collapse independently to their own edges", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const chats = page.getByRole("tabpanel", { name: "Chats" });
  const filters = page.getByRole("complementary", { name: "Filters" });
  const question = page.getByLabel("Research question");
  await question.fill("Draft question");
  const documentsTab = page.getByRole("tab", { name: "Documents" });
  const chatsTab = page.getByRole("tab", { name: "Chats" });
  await expect(documentsTab).toHaveAttribute("aria-selected", "true");
  const list = page.getByTestId("documents-scroll");
  expect((await list.boundingBox())!.height).toBeGreaterThan(450);
  await documentsTab.press("ArrowRight");
  await expect(chatsTab).toBeFocused();
  await expect(chats).toBeVisible();
  await expect(button("New document")).toBeHidden();
  await expect(list).toBeHidden();
  await button("Hide documents").click();
  await expect(chats).toBeHidden();
  await expect(filters).toBeVisible();
  await button("Hide filters").click();
  await expect(filters).toBeHidden();
  const left = (await button("Show documents").boundingBox())!;
  const right = (await button("Show filters").boundingBox())!;
  expect(left.x).toBeLessThan(24);
  expect(left.y).toBeLessThan(24);
  expect(right.y).toBe(left.y);
  expect(1440 - right.x - right.width).toBe(left.x);
  await button("Show documents").click();
  await expect(chats).toBeVisible();
  await expect(filters).toBeHidden();
  await documentsTab.click();
  await expect(button("New document")).toBeVisible();
  await expect(list).toBeVisible();
  await button("Show filters").click();
  await expect(filters).toBeVisible();
  await expect(question).toHaveValue("Draft question");
});

test("the document sidebar changes its width, keeps it and returns to the default", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  const handle = page.getByRole("separator", {
    name: "Resize document sidebar",
  });
  const list = page.getByTestId("documents-scroll");
  const width = async () => (await list.boundingBox())!.width;
  const edge = async () => {
    const box = (await handle.boundingBox())!;
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  };
  const drag = async (distance: number) => {
    const { x, y } = await edge();
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + distance, y, { steps: 5 });
    await page.mouse.up();
  };
  await expect(handle).toBeVisible();
  const before = await width();

  await drag(150);
  expect(await width()).toBeCloseTo(before + 150, -1);
  const wide = await width();
  await page.reload();
  await expect.poll(width).toBeCloseTo(wide, 0);

  // The research view stays usable, and the list stays readable.
  await drag(600);
  await expect(handle).toHaveAttribute("aria-valuenow", "576");
  await expect(page.getByLabel("Research question")).toBeVisible();
  await drag(-500);
  await expect(handle).toHaveAttribute("aria-valuenow", "256");
  await handle.press("ArrowRight");
  await expect(handle).toHaveAttribute("aria-valuenow", "272");

  await page.getByRole("button", { name: "Hide documents" }).click();
  await expect(handle).toHaveCount(0);
  await page.getByRole("button", { name: "Show documents" }).click();
  await expect(handle).toHaveAttribute("aria-valuenow", "272");

  await handle.dblclick();
  await expect.poll(width).toBeCloseTo(before, 0);
});
