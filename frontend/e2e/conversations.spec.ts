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
  await chats.click();
  await button("New chat").click();
  await field.fill(turn.question);
  await button("Ask the archive").click();
  await expect(button("Refresh chat")).toBeEnabled();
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
  await expect(page.getByText(statement.text, { exact: true })).toBeVisible();
  await page.getByText("1 citation", { exact: true }).click();
  await expect(page.locator(`a[href="/sources/${id(7)}"]`)).toBeVisible();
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
  await expect(page.getByRole("alert")).toContainText(
    "before a response arrived",
  );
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

test("switch chats without leaking drafts or unavailable evidence", async ({
  page,
}) => {
  const other = { ...summary, id: id(7), title: "Halden" };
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
  await page.getByText("1 citation", { exact: true }).click();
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
