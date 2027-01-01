import { createHash } from "node:crypto";
import { expect, test } from "@playwright/test";
const id = (n: number) =>
  "10000000-0000-4000-8000-" + String(n).padStart(12, "0");
const created_at = "2026-01-01T00:00:00Z";
const filters = {
  document_ids: [],
  focus_document_ids: [],
  temporal_mode: "CURRENT",
};
const summary = {
  id: id(1),
  title: "Corvane",
  created_at,
  last_activity_at: created_at,
};
const turn = {
  id: id(2),
  created_at,
  state: "COMPLETED",
  ordinal: 0,
  mode: "answer",
  research_request_id: id(3),
  question: "Corvane revenue in 2026?",
  search_question: null,
  outcome: "INSUFFICIENT",
  output_retained: true,
  usage: null,
  context: { filters, restorable: true, gaps: [] },
  answer: {
    validation: "INSUFFICIENT",
    coverage: "INSUFFICIENT",
    statements: [],
    insufficient_message: "No supporting evidence.",
  },
};
test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/documents"))
      return route.fulfill({ json: { items: [], next_cursor: null } });
    if (path.endsWith("/models"))
      return route.fulfill({
        json: {
          provider_enabled: true,
          generation_models: ["gpt-6-luna"],
          support_models: ["gpt-6-luna"],
        },
      });
    if (path.endsWith("/spelling-suggestion"))
      return route.fulfill({ json: { edits: [] } });
    return route.fulfill({ status: 404 });
  });
});
test("processing time expands independently on live and reopened answers", async ({
  page,
}) => {
  const usage = {
    generation_model: "gpt-6-luna",
    estimated_cost_micro_usd: 0,
    input_tokens: 1200,
    output_tokens: 50,
    conservative_cost_micro_usd: 0,
    unknown_usage_attempts: 0,
    timing: {
      total_ms: 5400,
      stages_ms: {
        QUERY_EMBEDDING: 80,
        RETRIEVAL: 60,
        RERANKING: 2350,
        ANSWER_GENERATION: 1850,
        STATEMENT_SUPPORT: 1000,
        OTHER: 60,
      },
    },
  };
  let submissions = 0;
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? {
            ...summary,
            turns: [
              turn,
              {
                ...turn,
                ordinal: 1,
                id: id(4),
                research_request_id: id(5),
                question: "Was the margin reported?",
                usage: { status: "RECORDED", models: [], summary: usage },
              },
            ],
          }
        : { items: [summary], next_cursor: null },
    }),
  );
  await page.route("**/api/v1/research-requests", (route) => {
    submissions++;
    const event = {
      event: "answer.insufficient",
      schema_version: "1.0",
      research_request_id: id(7),
      message: "No supporting evidence.",
      coverage: "INSUFFICIENT",
      provider_usage: usage,
    };
    return route.fulfill({
      contentType: "text/event-stream",
      body: `event: ${event.event}\ndata: ${JSON.stringify(event)}\n\n`,
    });
  });
  const button = page.getByRole("button", { name: /Processing time.*5\.40 s/ });
  const check = page.getByText("Evidence check", { exact: true });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: "Start incognito chat" }).click();
  await page
    .getByLabel("Research question")
    .fill("Did Corvane publish revenue?");
  await page
    .getByRole("button", { name: "Ask the archive", exact: true })
    .click();
  await expect(button).toHaveAttribute("aria-expanded", "false");
  await expect(check).toBeHidden();
  await button.press("Enter");
  await expect(check).toBeVisible();
  await expect(page.getByText("2.35 s", { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  const panel = page.locator(
    `[id="${await button.getAttribute("aria-controls")}"]`,
  );
  await expect(panel).toBeVisible();
  expect(
    await panel.evaluate(
      (node) =>
        node.scrollWidth <= node.clientWidth &&
        node.getBoundingClientRect().right <= innerWidth,
    ),
  ).toBe(true);
  await button.click();
  await expect(check).toBeHidden();
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.reload();
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: "Corvane", exact: true }).click();
  await expect(button).toHaveCount(1);
  await expect(button).toHaveAttribute("aria-expanded", "false");
  await button.click();
  await expect(check).toBeVisible();
  await expect(page.getByText("80 ms", { exact: true })).toBeVisible();
  expect(submissions).toBe(1);
});

test("the final saved citation fits above the composer in a long desktop chat", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  const turns = Array.from({ length: 24 }, (_, ordinal) => ({
    ...turn,
    ordinal,
    id: id(100 + ordinal),
    research_request_id: id(200 + ordinal),
    question: `What was Corvane's revenue in ${2001 + ordinal}?`,
    outcome: "ANSWERED",
    answer: {
      validation: "VALIDATED",
      coverage: "COMPLETE",
      statements: [
        {
          statement_id: id(300 + ordinal),
          text: `Corvane reported revenue of $${10 + ordinal} million in ${2001 + ordinal}.`,
          citations: [
            { evidence_span_id: id(400 + ordinal), relationship: "SUPPORTS" },
          ],
        },
      ],
    },
  }));
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? { ...summary, turns }
        : { items: [summary], next_cursor: null },
    }),
  );
  await page.route("**/api/v1/evidence-spans/*", (route) => {
    const span = route.request().url().split("/").at(-1);
    const statement = turns.find(
      (item) =>
        item.answer.statements[0].citations[0].evidence_span_id === span,
    )?.answer.statements[0];
    if (!statement) return route.fulfill({ status: 404 });
    return route.fulfill({
      json: {
        evidence_span_id: span,
        document_id: id(8),
        document_version_id: id(9),
        document_title: "Corvane annual report",
        start_character: 0,
        end_character: statement.text.length,
        exact_text: statement.text,
        text_sha256: "b".repeat(64),
        locator: { kind: "PDF_PAGE", page: 3 },
        viewer_url: `/sources/${span}`,
      },
    });
  });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: summary.title, exact: true }).click();
  const thread = page.getByTestId("research-scroll");
  const articles = thread.getByRole("article");
  await expect(articles).toHaveCount(turns.length);
  const composer = page.getByLabel("Research question");
  const views = page.getByRole("group", { name: "Archive workspace" });
  await expect(composer).toBeInViewport({ ratio: 1 });
  await expect(views).toBeInViewport({ ratio: 1 });
  const initial = [await composer.boundingBox(), await views.boundingBox()];
  await thread.evaluate((el) => {
    el.scrollTop = 0;
  });
  await expect(articles.first()).toBeInViewport();
  await expect(articles.last()).not.toBeInViewport();
  await thread.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await articles
    .last()
    .getByRole("button", { name: "Show citation 1" })
    .click();
  const quote = articles.last().locator("blockquote");
  await expect(quote).toHaveText(
    turns[turns.length - 1].answer.statements[0].text,
  );
  await expect(quote).toBeInViewport({ ratio: 1 });
  const bottom = await quote.evaluate(
    (el) => el.getBoundingClientRect().bottom,
  );
  expect(bottom).toBeLessThanOrEqual(
    await composer.evaluate((el) => el.getBoundingClientRect().top),
  );
  expect([await composer.boundingBox(), await views.boundingBox()]).toEqual(
    initial,
  );
});

test("confirm a follow-up and reopen its cited answer without re-running history", async ({
  page,
}) => {
  const requests: string[] = [];
  const statement = {
    statement_id: id(6),
    text: "Corvane reported revenue of $28 million in 2027.",
    citations: [{ evidence_span_id: id(7), relationship: "SUPPORTS" }],
  };
  const followUp = {
    ...turn,
    ordinal: 1,
    id: id(4),
    research_request_id: id(5),
    question: "And 2027?",
    search_question: "Corvane revenue in 2027?",
    outcome: "ANSWERED",
    answer: {
      validation: "VALIDATED",
      coverage: "COMPLETE",
      statements: [statement],
    },
  };
  const previewToken = "a".repeat(64);
  let saved = false,
    title = summary.title;
  await page.route("**/api/v1/conversations**", (route) => {
    const req = route.request();
    if (req.url().endsWith("/resolve"))
      return route.fulfill({
        json: {
          expected_ordinal: 1,
          preview_token: previewToken,
          resolution: {
            decision: "RESOLVED",
            original_question: req.postDataJSON().question,
            search_question: followUp.search_question,
            scope: filters,
          },
        },
      });
    if (req.method() === "DELETE") {
      saved = false;
      return route.fulfill({ status: 204 });
    }
    if (req.method() === "PATCH") {
      title = req.postDataJSON().title;
      return route.fulfill({ json: { ...summary, title } });
    }
    return route.fulfill({
      json: req.url().endsWith(summary.id)
        ? {
            ...summary,
            title,
            turns: requests.length > 1 ? [turn, followUp] : [turn],
          }
        : { items: saved ? [{ ...summary, title }] : [], next_cursor: null },
    });
  });
  await page.route(`**/api/v1/evidence-spans/${id(7)}`, (route) =>
    route.fulfill({
      json: {
        evidence_span_id: id(7),
        document_id: id(8),
        document_version_id: id(9),
        document_title: "Corvane annual report",
        start_character: 0,
        end_character: statement.text.length,
        exact_text: statement.text,
        text_sha256: "b".repeat(64),
        locator: { kind: "PDF_PAGE", page: 3 },
        viewer_url: `/sources/${id(7)}`,
      },
    }),
  );
  await page.route("**/api/v1/research-requests", (route) => {
    const input = route.request().postDataJSON();
    const current = requests.length === 0 ? turn : followUp;
    expect(input.question).toBe(current.question);
    expect(input.conversation.ai_assisted).toBe(false);
    expect(input.conversation.expected_ordinal).toBe(current.ordinal);
    if (current.ordinal === 1)
      expect(input.conversation).toMatchObject({
        conversation_id: summary.id,
        preview_token: previewToken,
        reset_context: false,
      });
    requests.push(input.question);
    saved = true;
    const events = [
      {
        event: "research.turn",
        conversation_id: summary.id,
        turn_id: current.id,
        ordinal: current.ordinal,
        state: "PENDING",
        replayed: false,
      },
      ...(current.ordinal === 0
        ? [
            {
              event: "answer.insufficient",
              coverage: "INSUFFICIENT",
              message: "No supporting evidence.",
            },
          ]
        : [
            {
              event: "answer.statement",
              statement_id: statement.statement_id,
              order: 0,
              text: statement.text,
            },
            {
              event: "answer.citation",
              statement_id: statement.statement_id,
              ...statement.citations[0],
              display_order: 0,
              retrieval_rank: 1,
            },
            { event: "answer.completed", coverage: "COMPLETE" },
          ]),
    ];
    return route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (e) =>
            "event: " +
            e.event +
            "\ndata: " +
            JSON.stringify({
              ...e,
              schema_version: "1.0",
              research_request_id: current.research_request_id,
            }) +
            "\n\n",
        )
        .join(""),
    });
  });
  const chats = page.getByRole("tab", { name: "Chats" });
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const field = page.getByLabel("Research question");
  await page.goto("/");
  await expect(page.getByText("Selection help", { exact: true })).toHaveCount(
    0,
  );
  await chats.click();
  await expect(button("Refresh list")).toHaveCount(0);
  await button("New chat").click();
  await button("Follow-ups").click();
  await expect(page.getByRole("radio", { name: "AI-assisted" })).toBeChecked();
  await page.getByRole("radio", { name: "Standard" }).check();
  await page.keyboard.press("Escape");
  await field.fill(turn.question);
  await button("Ask the archive").click();
  await expect(button("Refresh chat")).toBeEnabled();
  await expect(
    page.getByText("Using previous turn", { exact: true }),
  ).toHaveCount(0);
  await expect(button("Start fresh")).toHaveCount(0);
  await field.fill("And 2027?");
  await button("Ask the archive").click();
  await expect(button("Use interpretation")).toBeVisible();
  await button("Edit question").click();
  await expect(field).toHaveValue("Corvane revenue in 2027?");
  expect(requests).toEqual([turn.question]);
  await field.fill(followUp.question);
  await button("Ask the archive").click();
  await button("Use interpretation").click();
  await button("Show citation 1").click();
  await expect(
    page.getByRole("link", { name: /Open original source: Corvane/ }),
  ).toHaveAttribute("href", `/sources/${id(7)}`);
  await expect(button("Refresh chat")).toBeEnabled();
  await page.reload();
  await chats.click();
  await button("Corvane").click();
  await expect(page.getByText(turn.question, { exact: true })).toBeVisible();
  await expect(
    page.locator("p").getByText(statement.text, { exact: true }),
  ).toBeVisible();
  const info = button("Search interpretation");
  const interpreted = page
    .getByTestId("research-scroll")
    .getByText(followUp.search_question, { exact: true });
  await expect(interpreted).toBeHidden();
  await info.focus();
  await expect(interpreted).toBeVisible();
  await button("Edit question").click();
  await expect(field).toHaveValue(followUp.search_question);
  await expect(interpreted).toBeHidden();
  await page.setViewportSize({ width: 1440, height: 900 });
  await button("Show citation 1").click();
  await expect(page.locator("blockquote")).toHaveText(statement.text);
  const original = page.getByRole("link", {
    name: /Open original source: Corvane/,
  });
  await expect(original).toHaveAttribute("href", `/sources/${id(7)}`);
  await original.click();
  const preview = page.getByRole("complementary", { name: "Source preview" });
  await expect(preview).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(preview).toBeHidden();
  await expect(original).toBeFocused();
  expect(requests).toEqual([turn.question, followUp.question]);
  await page.getByLabel("Actions for Corvane").click();
  await button("Rename").click();
  await page.getByLabel("Chat title").fill("Revenues");
  await button("Save").click();
  await page.getByLabel("Actions for Revenues").click();
  await button("Delete").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete" })
    .click();
  await expect(button("Revenues")).toHaveCount(0);
  expect(requests).toEqual([turn.question, followUp.question]);
});
test("retry after lost admission restores one turn with the same submission key", async ({
  page,
}) => {
  const keys: string[] = [];
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? { ...summary, turns: [turn] }
        : { items: keys.length ? [summary] : [], next_cursor: null },
    }),
  );
  await page.route("**/api/v1/research-requests", (route) => {
    const input = route.request().postDataJSON();
    expect(input.question).toBe(turn.question);
    expect(input.conversation.expected_ordinal).toBe(0);
    keys.push(input.conversation.submission_key);
    if (keys.length === 1) return route.abort("connectionreset");
    const replay = {
      event: "research.turn",
      schema_version: "1.0",
      conversation_id: summary.id,
      turn_id: turn.id,
      research_request_id: turn.research_request_id,
      state: "COMPLETED",
      ordinal: 0,
      replayed: true,
    };
    return route.fulfill({
      contentType: "text/event-stream",
      body: `event: research.turn\ndata: ${JSON.stringify(replay)}\n\n`,
    });
  });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  const field = page.getByLabel("Research question");
  const ask = page.getByRole("button", {
    name: "Ask the archive",
    exact: true,
  });
  await field.fill(turn.question);
  await ask.click();
  await expect(
    page.getByTestId("research-scroll").getByRole("alert"),
  ).toContainText("before a response arrived");
  await expect(field).toHaveValue(turn.question);
  expect(keys).toHaveLength(1);
  await ask.click();
  const thread = page.getByTestId("research-scroll");
  await expect(thread.getByRole("article")).toHaveCount(1);
  await expect(thread.getByText(turn.question, { exact: true })).toHaveCount(1);
  await expect(field).toHaveValue("");
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
});

test("retry restores an admitted follow-up even when a fresh preview would be stale", async ({
  page,
}) => {
  const next = {
    ...turn,
    id: id(4),
    research_request_id: id(5),
    ordinal: 1,
    question: "And 2027?",
    search_question: "Corvane revenue in 2027?",
  };
  const submissions: string[] = [];
  let previews = 0;
  await page.route("**/api/v1/conversations**", (route) => {
    const url = route.request().url();
    if (url.endsWith("/resolve")) {
      previews++;
      if (submissions.length) return route.fulfill({ status: 409 });
      return route.fulfill({
        json: {
          expected_ordinal: 1,
          preview_token: "a".repeat(64),
          resolution: {
            decision: "RESOLVED",
            original_question: next.question,
            search_question: next.search_question,
            scope: filters,
          },
        },
      });
    }
    return route.fulfill({
      json: url.endsWith(summary.id)
        ? { ...summary, turns: submissions.length ? [turn, next] : [turn] }
        : { items: [summary], next_cursor: null },
    });
  });
  await page.route("**/api/v1/research-requests", (route) => {
    const request = route.request();
    expect(request.postDataJSON().conversation.expected_ordinal).toBe(1);
    submissions.push(request.postData()!);
    if (submissions.length === 1) return route.abort("connectionreset");
    const replay = {
      event: "research.turn",
      schema_version: "1.0",
      conversation_id: summary.id,
      turn_id: next.id,
      research_request_id: next.research_request_id,
      state: "COMPLETED",
      ordinal: next.ordinal,
      replayed: true,
    };
    return route.fulfill({
      contentType: "text/event-stream",
      body: "event: research.turn\ndata: " + JSON.stringify(replay) + "\n\n",
    });
  });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: summary.title, exact: true }).click();
  const thread = page.getByTestId("research-scroll");
  await expect(thread.getByRole("article")).toHaveCount(1);
  const field = page.getByLabel("Research question");
  const ask = page.getByRole("button", {
    name: "Ask the archive",
    exact: true,
  });
  await field.fill(next.question);
  await ask.click();
  await expect(thread.getByRole("alert")).toContainText(
    "before a response arrived",
  );
  await ask.click();
  await expect(thread.getByRole("article")).toHaveCount(2);
  await expect(thread.getByRole("article").last()).toContainText(next.question);
  await expect(field).toHaveValue("");
  expect(previews).toBe(1);
  expect(submissions).toEqual([submissions[0], submissions[0]]);
});

test("switch chats without leaking drafts or unavailable evidence", async ({
  page,
}) => {
  const other = { ...summary, id: id(7), title: "Halden" };
  let reads = 0;
  await page.route(`**/api/v1/evidence-spans/${id(5)}`, (route) => {
    if (++reads === 1) return route.fulfill({ status: 503 });
    return route.fulfill({
      json: {
        evidence_span_id: id(5),
        document_id: id(6),
        document_version_id: id(7),
        document_title: "Corvane report",
        start_character: 0,
        end_character: 7,
        exact_text: "Excerpt",
        text_sha256: "b".repeat(64),
        locator: { kind: "PDF_PAGE", page: 1 },
        viewer_url: `/sources/${id(5)}`,
      },
    });
  });
  await page.route("**/api/v1/conversations**", (route) => {
    const url = route.request().url();
    if (url.endsWith(summary.id))
      return route.fulfill({
        json: {
          ...summary,
          turns: [
            {
              ...turn,
              outcome: "ANSWERED",
              answer: {
                validation: "VALIDATED",
                coverage: "COMPLETE",
                statements: [
                  {
                    statement_id: id(4),
                    text: "Verified statement",
                    citations: [
                      { evidence_span_id: id(5), relationship: "SUPPORTS" },
                    ],
                  },
                ],
              },
            },
          ],
        },
      });
    if (url.endsWith(other.id))
      return route.fulfill({
        json: {
          ...other,
          turns: [
            {
              ...turn,
              id: id(8),
              research_request_id: id(9),
              question: "Halden sites?",
              outcome: "ANSWER_UNAVAILABLE",
              answer: null,
              output_retained: false,
            },
          ],
        },
      });
    return route.fulfill({
      json: { items: [summary, other], next_cursor: null },
    });
  });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  const open = async (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await open("Corvane");
  await expect(
    page.getByText("This source could not be loaded."),
  ).toBeVisible();
  await open("Retry missing sources");
  await open("Show citation 1");
  await expect(page.locator("blockquote")).toHaveText("Excerpt");
  expect(reads).toBe(2);
  await expect(page.locator('a[href="/sources/' + id(5) + '"]')).toBeVisible();
  const field = page.getByLabel("Research question");
  await field.fill("Unsent draft");
  await open("Halden");
  await expect(
    page.getByText("This answer or one of its sources is unavailable."),
  ).toBeVisible();
  await expect(field).toHaveValue("");
  await expect(page.getByText("Verified statement")).toHaveCount(0);
  await open("Corvane");
  await expect(field).toHaveValue("Unsent draft");
});

test("AI-assisted follow-ups run automatically and preserve the key on retry", async ({
  page,
}) => {
  const keys: string[] = [];
  const question = "How did it change in 2027?";
  const token = "b".repeat(64);
  await page.route("**/api/v1/conversations**", (route) => {
    const url = route.request().url();
    if (url.endsWith("/resolve"))
      return route.fulfill({
        json: {
          expected_ordinal: 1,
          preview_token: token,
          rewrite_eligible: true,
          resolution: {
            original_question: question,
            decision: "CLARIFICATION_REQUIRED",
            clarification: "AMBIGUOUS_REFERENCE",
            search_question: null,
          },
        },
      });
    return route.fulfill({
      json: url.endsWith(summary.id)
        ? { ...summary, turns: [turn] }
        : { items: [summary], next_cursor: null },
    });
  });
  await page.route("**/api/v1/research-requests", (route) => {
    const input = route.request().postDataJSON();
    expect(input.question).toBe(question);
    expect(input.conversation).toMatchObject({
      ai_assisted: true,
      conversation_id: summary.id,
      expected_ordinal: 1,
      reset_context: false,
      preview_token: token,
    });
    keys.push(input.conversation.submission_key);
    if (keys.length === 1) return route.abort("connectionreset");
    return route.fulfill({
      status: 409,
      json: {
        error: {
          code: "CLARIFICATION_REQUIRED",
          message:
            "Luna returned no usable search question. Add more detail or reset the context.",
        },
      },
    });
  });
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const field = page.getByLabel("Research question");
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await button("Corvane").click();
  await button("Follow-ups").click();
  await page.getByRole("radio", { name: "Standard" }).check();
  await page.keyboard.press("Escape");
  await field.fill(question);
  await button("Ask the archive").click();
  await expect(page.getByText("Clarification needed")).toBeVisible();
  await expect(button("Use AI and search")).toHaveCount(0);
  await button("Follow-ups").click();
  await page.getByRole("radio", { name: "AI-assisted" }).check();
  await page.keyboard.press("Escape");
  expect(keys).toHaveLength(0);
  await button("Ask the archive").click();
  await expect(
    page.getByTestId("research-scroll").getByRole("alert"),
  ).toContainText("before a response arrived");
  await button("Ask the archive").click();
  await expect(page.getByText("Clarification needed")).toBeVisible();
  await expect(
    page.getByText(/Luna returned no usable search question/),
  ).toBeVisible();
  await expect(field).toHaveValue(question);
  await expect(button("Use AI and search")).toHaveCount(0);
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
});

test("AI metric switch exposes the saved interpretation on hover", async ({
  page,
}) => {
  const prior = {
    ...turn,
    question: "How much ARR does IREN have in 2026 Q2?",
  };
  const follow = {
    ...turn,
    id: id(4),
    ordinal: 1,
    research_request_id: id(5),
    question: "What about revenue?",
    search_question: "What was IREN's revenue in Q2 2026?",
  };
  let submissions = 0;
  await page.route("**/api/v1/conversations**", (route) => {
    const url = route.request().url();
    if (url.endsWith("/resolve"))
      return route.fulfill({
        json: {
          expected_ordinal: 1,
          preview_token: "a".repeat(64),
          rewrite_eligible: true,
          resolution: {
            original_question: follow.question,
            decision: "CLARIFICATION_REQUIRED",
            clarification: "AMBIGUOUS_REFERENCE",
            search_question: null,
          },
        },
      });
    return route.fulfill({
      json: url.endsWith(summary.id)
        ? { ...summary, turns: submissions ? [prior, follow] : [prior] }
        : { items: [summary], next_cursor: null },
    });
  });
  await page.route("**/api/v1/research-requests", (route) => {
    const input = route.request().postDataJSON();
    expect(input.question).toBe(follow.question);
    expect(input.conversation.ai_assisted).toBe(true);
    submissions++;
    const events = [
      {
        event: "research.turn",
        conversation_id: summary.id,
        turn_id: follow.id,
        ordinal: 1,
        state: "PENDING",
        replayed: false,
      },
      {
        event: "answer.insufficient",
        coverage: "INSUFFICIENT",
        message: "Insufficient evidence.",
      },
    ];
    return route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (event) =>
            "event: " +
            event.event +
            "\ndata: " +
            JSON.stringify({
              ...event,
              schema_version: "1.0",
              research_request_id: follow.research_request_id,
            }) +
            "\n\n",
        )
        .join(""),
    });
  });
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await button("Corvane").click();
  await button("Follow-ups").click();
  await expect(page.getByRole("radio", { name: "AI-assisted" })).toBeChecked();
  await page.keyboard.press("Escape");
  const field = page.getByLabel("Research question");
  await field.fill(follow.question);
  await button("Ask the archive").click();
  const info = button("Search interpretation");
  await expect(info).toBeVisible();
  const text = page.getByText(follow.search_question, { exact: true });
  await expect(text).toBeHidden();
  await info.hover();
  await expect(text).toBeVisible();
  await button("Edit question").click();
  await expect(field).toHaveValue(follow.search_question);
  expect(submissions).toBe(1);
});

test("new chat shows four steps and incognito follow-ups stay out of history", async ({
  page,
}) => {
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const field = page.getByLabel("Research question");
  await page.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-6.2-sol", "gpt-6-luna"],
        luna_reranking_enabled: true,
        support_models: ["gpt-6.1-terra", "gpt-6-luna"],
      },
    }),
  );
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? { ...summary, turns: [turn] }
        : { items: [], next_cursor: null },
    }),
  );
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const placements: unknown[] = [];
  const privateQuestion = "Temporary question about revenue?";
  const search = "Temporary question about revenue in 2027?";
  await page.route("**/api/v1/conversations/incognito/resolve", (route) => {
    const body = route.request().postDataJSON();
    expect(body.previous_search).toBe(privateQuestion);
    expect(body.question).toBe("And 2027?");
    expect(body.ai_assisted).toBe(true);
    return route.fulfill({
      json: {
        decision: "RESOLVED",
        original_question: body.question,
        search_question: search,
        scope: filters,
      },
    });
  });
  await page.route("**/api/v1/research-requests", async (route) => {
    const input = route.request().postDataJSON();
    expect(input.generation_model).toBe("gpt-6-luna");
    expect(input.support_model).toBe("gpt-6-luna");
    expect(input.rerank_with_luna).toBe(true);
    expect(input.luna_strategy).toBe("pointwise");
    expect(input.pointwise_min_score).toBe(placements.length === 0 ? 1 : 0);
    expect(input.incognito).toBe(placements.length > 0);
    if (placements.length === 2) expect(input.question).toBe(search);
    placements.push(input.conversation);
    await gate;
    const events = [
      ...(input.conversation
        ? [
            {
              event: "research.turn",
              conversation_id: summary.id,
              turn_id: turn.id,
              ordinal: 0,
              state: "PENDING",
              replayed: false,
            },
          ]
        : []),
      {
        event: "answer.insufficient",
        coverage: "INSUFFICIENT",
        message: "No supporting evidence.",
      },
    ];
    await route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (e) =>
            "event: " +
            e.event +
            "\ndata: " +
            JSON.stringify({
              ...e,
              schema_version: "1.0",
              research_request_id: turn.research_request_id,
            }) +
            "\n\n",
        )
        .join(""),
    });
  });
  await page.goto("/");
  await expect(page.getByLabel("Answer model", { exact: true })).toHaveValue(
    "gpt-6-luna",
  );
  await expect(
    page.getByLabel("Evidence-check model", { exact: true }),
  ).toHaveValue("gpt-6-luna");
  for (const name of ["Search settings", "Follow-ups"]) {
    await expect(button(name)).toHaveClass(/\btext-muted\b/);
    await expect(button(name)).not.toHaveClass(/\bbg-accent-tint\b/);
  }
  await expect(button("Search settings")).toHaveAttribute(
    "title",
    "Search settings · Default",
  );
  await button("Search settings").click();
  const settings = page.getByRole("group", { name: "Search settings" });
  const mode = settings.getByLabel("Search mode", { exact: true });
  await expect(mode).toHaveValue("pointwise");
  const minimum = settings.getByLabel("Minimum score", { exact: true });
  await expect(minimum).toHaveValue("1");
  await mode.selectOption("luna");
  await expect(minimum).toHaveCount(0);
  await mode.selectOption("pointwise");
  for (const score of ["3", "2", "0", "1"]) {
    await minimum.selectOption(score);
    await expect(minimum).toHaveValue(score);
  }
  await page.keyboard.press("Escape");
  await field.fill("Independent draft");
  await page.getByRole("tab", { name: "Chats" }).click();
  const research = page.getByRole("region", { name: "Ask the archive" });
  const headerIcon = research.getByRole("button", { name: /incognito chat/i });
  await expect(headerIcon).toHaveCount(0);
  await expect(
    research.getByRole("button", { name: "Start new chat" }),
  ).toHaveCount(0);
  const startIncognito = page
    .getByRole("tabpanel", { name: "Chats" })
    .getByRole("button", { name: "Start incognito chat" });
  await button("New chat").click();
  await field.fill(turn.question);
  await button("Ask the archive").click();
  try {
    await expect.poll(() => placements.length).toBe(1);
    expect(placements[0]).toMatchObject({ expected_ordinal: 0 });
    await expect(
      page.getByTestId("research-scroll").getByRole("listitem"),
    ).toHaveCount(4);
    await expect(startIncognito).toBeDisabled();
  } finally {
    release();
  }
  await expect(headerIcon).toHaveCount(0);
  await startIncognito.click();
  await expect(headerIcon).toBeVisible();
  await expect(field).toHaveValue("");
  await button("Search settings").click();
  await minimum.selectOption("0");
  await page.keyboard.press("Escape");
  await expect(button("Search settings")).toHaveAttribute(
    "title",
    "Search settings · Custom",
  );
  await field.fill(privateQuestion);
  await button("Ask the archive").click();
  await expect(field).toHaveValue("");
  await field.fill("And 2027?");
  await button("Ask the archive").click();
  await expect(field).toHaveValue("");
  expect(placements.slice(1)).toEqual([undefined, undefined]);
  await expect(
    research.getByText(privateQuestion, { exact: true }),
  ).toBeVisible();
  await field.fill("Secret draft");
  await research.getByRole("button", { name: "Leave incognito chat" }).click();
  await expect(headerIcon).toHaveCount(0);
  await expect(field).toHaveValue("");
  await expect(page.getByText(privateQuestion, { exact: true })).toHaveCount(0);
  await expect(page.getByText("Secret draft")).toHaveCount(0);
  await button("Independent draft").click();
  await expect(field).toHaveValue("Independent draft");
  await startIncognito.click();
  await field.fill("Secret draft");
  await page.reload();
  await expect(field).toHaveValue("");
  await expect(headerIcon).toHaveCount(0);
});

test("only unavailable saved filters prompt a context reset", async ({
  page,
}) => {
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? {
            ...summary,
            turns: [
              {
                ...turn,
                context: {
                  filters,
                  restorable: false,
                  gaps: ["DOCUMENTS_UNAVAILABLE"],
                },
              },
            ],
          }
        : { items: [summary], next_cursor: null },
    }),
  );
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: summary.title, exact: true }).click();
  const warning = page
    .getByRole("alert")
    .filter({ hasText: "Saved filters could not be restored" });
  await expect(warning).toBeVisible();
  await warning.getByRole("button", { name: "Reset context" }).click();
  await expect(warning).toHaveCount(0);
  await expect(
    page.getByText("Independent question", { exact: true }),
  ).toHaveCount(0);
  await expect(page.getByLabel("Research question")).toBeFocused();
});

test("SEC saved and temporary citations keep markup inert and highlight the exact occurrence", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const span = id(43),
    answer = id(44);
  const exact = "Revenue & profit";
  const prefix = exact + " 📊 ";
  const markup =
    '<img src="https://example.invalid/sec-test" onerror="document.body.dataset.executed=1"><script>document.body.dataset.executed=1</script>';
  const neighbor =
    '<a href="/sec-test">Click</a><iframe src="/sec-test"></iframe>';
  const path = "/answers/" + answer + "/sources/" + span;
  const block = {
    ordinal: 2,
    kind: "PARAGRAPH",
    continues_paragraph: false,
    text: prefix + exact + " " + markup,
  };
  const source = {
    citation: {
      evidence_span_id: span,
      document_id: id(45),
      document_version_id: id(46),
      document_title: "Corvane annual report",
      exact_text: exact,
      start_character: Array.from(prefix).length,
      end_character: Array.from(prefix + exact).length,
      text_sha256: createHash("sha256").update(exact).digest("hex"),
      locator: { kind: "HTML_BLOCK", structure_block_id: id(47) },
      viewer_url: path,
    },
    answer_id: answer,
    version_number: 1,
    is_current_version: false,
    accession_number: "0000000042-26-000001",
    document_type: "10-K",
    block,
    before: null,
    after: { ...block, ordinal: 3, kind: "TABLE", text: neighbor },
    table_cell: null,
    period_line: null,
    gap_before: true,
    gap_after: false,
    withheld_blocks: 1,
    omitted_images: 2,
  };
  const saved = {
    ...turn,
    outcome: "ANSWERED",
    answer: {
      validation: "VALIDATED",
      coverage: "COMPLETE",
      statements: [
        {
          statement_id: id(48),
          text: "Corvane reported revenue.",
          citations: [
            {
              evidence_span_id: span,
              sec_source: answer,
              relationship: "SUPPORTS",
              display_order: 0,
            },
          ],
        },
      ],
    },
  };
  const unexpected: string[] = [];
  await page.route(
    /sec-test|\/original(?:\?|$)|\/research-requests$/,
    (route) => {
      unexpected.push(route.request().url());
      return route.abort();
    },
  );
  await page.route("**/api/v1/conversations**", (route) =>
    route.fulfill({
      json: route.request().url().endsWith(summary.id)
        ? { ...summary, turns: [saved] }
        : { items: [summary], next_cursor: null },
    }),
  );
  await page.route(
    "**/api/v1/answers/" + answer + "/evidence-spans/" + span,
    (route) => route.fulfill({ json: source }),
  );
  await page.goto("/");
  await page.getByRole("tab", { name: "Chats" }).click();
  await page.getByRole("button", { name: summary.title, exact: true }).click();
  await page.getByRole("button", { name: "Show citation 1" }).click();
  const link = page.getByRole("link", { name: /Open SEC source: Corvane/ });
  await expect(link).toHaveAttribute("href", path);
  await link.click();
  const excerpt = page.getByRole("article", { name: "SEC filing excerpt" });
  await page.route("**/evidence-spans/" + span + "/reading", (route) =>
    route.fulfill({
      json: {
        document_version_id: source.citation.document_version_id,
        processing_run_id: id(53),
        page: 0,
        pages: 1,
        published_blocks: 3,
        previous_ordinal: -1,
        withheld_blocks: 1,
        omitted_images: 2,
        parser: "sec-text-v3.10",
        blocks: [
          {
            ...block,
            ordinal: 0,
            cell: null,
            text: "Heading",
            kind: "HEADING",
          },
          { ...block, cell: null },
          { ...source.after, cell: [1, 1, 1] },
        ],
      },
    }),
  );
  async function checkExcerpt() {
    const mark = excerpt.getByTestId("source-highlight");
    await expect(mark).toHaveText(exact);
    expect(await mark.evaluate((el) => el.previousSibling?.textContent)).toBe(
      prefix,
    );
    await excerpt.getByRole("button", { name: "Open reading view" }).click();
    const reader = page.getByRole("dialog", { name: "SEC reading view" });
    await expect(reader.locator("mark")).toHaveText(exact);
    expect(
      await reader
        .locator("mark")
        .evaluate((el) => el.previousSibling?.textContent),
    ).toBe(prefix);
    await expect(
      reader.locator("a,img,script,iframe,style,object,embed"),
    ).toHaveCount(0);
    await reader.getByRole("searchbox").fill("Heading");
    await expect(reader.locator("mark")).toHaveText("Heading");
    await reader.getByRole("button", { name: "Jump to citation" }).click();
    await expect(reader.locator("mark")).toHaveText(exact);
    await reader.getByRole("button", { name: "Close reading view" }).click();
    await expect(excerpt).toContainText(markup);
    await expect(excerpt).toContainText(neighbor);
    await expect(excerpt).toContainText("Text omitted here");
    await expect(excerpt).toContainText("2 images · 1 text block");
    await expect(
      excerpt.locator("a,img,script,iframe,style,object,embed"),
    ).toHaveCount(0);
    expect(await page.locator("body").getAttribute("data-executed")).toBeNull();
    expect(unexpected).toEqual([]);
  }
  await checkExcerpt();
  await expect(excerpt).toContainText("Historical version 1");
  await expect(
    page
      .getByRole("complementary", { name: "Source preview" })
      .getByRole("link"),
  ).toHaveAttribute("href", path);
  await page.goto(path);
  await checkExcerpt();
  await expect(page).toHaveURL(path);

  const temporary = {
    ...source,
    answer_id: null,
    is_current_version: true,
    citation: { ...source.citation, viewer_url: "/sources/" + span },
  };
  await page.route("**/api/v1/incognito/evidence-spans/" + span, (route) =>
    route.fulfill({ json: temporary }),
  );
  await page.goto("/answers/incognito/sources/" + span);
  await checkExcerpt();
  await expect(excerpt).not.toContainText("Historical version");
  temporary.citation.text_sha256 = "0".repeat(64);
  await page.reload();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "could not be verified",
  );
  await expect(excerpt).toHaveCount(0);
  expect(unexpected).toEqual([]);
});
