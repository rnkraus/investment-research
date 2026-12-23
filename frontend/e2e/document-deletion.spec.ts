import { expandDocumentGroup } from "./document-groups";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { startIncognito } from "./incognito";

const FIRST = "10000000-0000-4000-8000-000000000001";
const SECOND = "10000000-0000-4000-8000-000000000002";
const VERSION = "10000000-0000-4000-8000-000000000099";

function deletionRejection(page: Page) {
  return page
    .getByRole("alert")
    .filter({ hasText: "The server rejected this batch." });
}

function document(
  id: string,
  title: string,
  state: "SEARCHABLE" | "FAILED" | "CAPTURED" | "LEXICAL_READY",
) {
  return {
    document_id: id,
    document_version_id: VERSION,
    title,
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: "2026-10-12T12:00:00Z",
    captured_at: "2026-10-12T12:00:00Z",
    published_at: null,
    available_at: null,
    processing: {
      processing_run_id: id,
      document_version_id: VERSION,
      state,
      error_summary: null,
    },
    original_url: `/api/v1/documents/${id}/versions/${VERSION}/original`,
  };
}

function receipt(id: string, complete: boolean) {
  return {
    document_id: id,
    state: complete ? "COMPLETED" : "PENDING",
    requested_at: "2026-10-12T12:00:00Z",
    completed_at: complete ? "2026-10-12T12:01:00Z" : null,
    status_url: `/api/v1/documents/${id}/deletion`,
  };
}

async function mockArchive(
  context: BrowserContext,
  excluded: () => boolean,
  documents = [
    document(FIRST, "Synthetic searchable source", "SEARCHABLE"),
    document(SECOND, "Synthetic failed source", "FAILED"),
  ],
) {
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: false,
        generation_models: [],
        support_models: [],
      },
    }),
  );
  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({
      json: {
        items: excluded() ? [] : documents,
        next_cursor: null,
      },
    }),
  );
}

async function mockResearch(context: BrowserContext) {
  await context.route("**/api/v1/research-requests", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: `event: answer.insufficient\ndata: ${JSON.stringify({
        event: "answer.insufficient",
        schema_version: "1.0",
        research_request_id: VERSION,
        coverage: "INSUFFICIENT",
        message: "No answer in this synthetic test.",
      })}\n\n`,
    }),
  );
}

test("the trash button explains permanent deletion on hover and keyboard focus", async ({
  page,
  context,
}) => {
  await mockArchive(context, () => false);
  await page.goto("/");
  const sidebar = page.getByRole("region", { name: "Documents", exact: true });
  const hint = sidebar.getByRole("button", {
    name: "Delete selected documents permanently",
    exact: true,
  });
  const warning = sidebar.getByRole("tooltip");

  const hideUnselected = sidebar.getByRole("checkbox", {
    name: "Hide unselected",
  });
  await expect(hideUnselected).not.toBeChecked();
  await hideUnselected.check();
  await expect(sidebar.getByText("No documents selected.")).toBeVisible();
  await expect(
    sidebar.getByRole("checkbox", { name: /^Select group:/ }),
  ).toHaveCount(0);
  await hideUnselected.uncheck();
  await expect(
    sidebar.getByRole("checkbox", { name: /^Select group:/ }).first(),
  ).toBeVisible();
  await expect(warning).toBeHidden();
  await expect(hint).toBeDisabled();
  await expect(hint.locator("svg")).toHaveCount(1);
  const appearance = (name: string) =>
    sidebar.getByRole("button", { name, exact: true }).evaluate((button) => {
      const style = getComputedStyle(button);
      return [style.color, style.opacity];
    });
  const clear = sidebar.getByRole("button", {
    name: "Clear selection",
    exact: true,
  });
  await expect(clear).toBeVisible();
  await expect(clear).toBeDisabled();
  const inactive = await appearance("Clear selection");
  expect(Number(inactive[1])).toBeLessThan(1);
  for (const name of [
    "Edit companies for selected documents",
    "Delete selected documents permanently",
  ]) {
    expect(await appearance(name)).toEqual(inactive);
  }
  await hint.hover();
  await expect(warning).toHaveText("Delete selected documents permanently");
  await expect(warning).toBeVisible();
  await sidebar
    .getByRole("heading", { name: "Documents", exact: true })
    .hover();
  await expect(warning).toBeHidden();

  await hint.focus();
  await expect(warning).toBeVisible();
  await hint.press("Enter");
  await expect(
    sidebar.getByRole("heading", {
      name: "Permanently delete selected documents?",
    }),
  ).toHaveCount(0);
  await hint.press("Escape");
  await expect(warning).toBeHidden();
});

test("bulk deletion requires confirmation, clears stale answers, and waits for completed receipts", async ({
  page,
  context,
}) => {
  let admitted = false;
  let complete = false;
  let submissions = 0;
  await mockArchive(context, () => admitted);
  await mockResearch(context);
  await context.route("**/api/v1/documents/deletions", (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postDataJSON()).toEqual({
      document_ids: [FIRST, SECOND],
      confirm_permanent: true,
    });
    admitted = true;
    submissions += 1;
    return route.fulfill({
      status: 202,
      json: {
        items: [receipt(FIRST, false), receipt(SECOND, false)],
        dispatch_pending_document_ids: [],
      },
    });
  });
  await context.route("**/api/v1/documents/*/deletion", (route) => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    return route.fulfill({ json: receipt(id, complete) });
  });
  await page.goto("/");
  await startIncognito(page);
  await expandDocumentGroup(page);
  const ask = page.getByRole("button", {
    name: "Ask the archive",
    exact: true,
  });
  await expect(ask).toBeDisabled();
  const question = page.getByLabel("Research question");
  const prompt = "What do these synthetic sources say?";
  const allDocuments = page.getByRole("radio", {
    name: "All saved documents",
    exact: true,
  });
  await question.fill(prompt);
  await expect(ask).toBeEnabled();
  await ask.click();
  const oldAnswer = page.getByRole("heading", {
    name: "Insufficient evidence",
  });
  await expect(oldAnswer).toBeVisible();
  const deleteSelected = page.getByRole("button", {
    name: "Delete selected documents permanently",
    exact: true,
  });
  await expect(deleteSelected).toBeDisabled();
  const searchable = page.getByRole("checkbox", {
    name: "Select document: Synthetic searchable source",
    exact: true,
  });
  const failed = page.getByRole("checkbox", {
    name: "Select document: Synthetic failed source",
    exact: true,
  });
  await searchable.check();
  await expect(oldAnswer).toHaveCount(0);
  await failed.check();
  await expect(ask).toBeDisabled();
  await deleteSelected.click();
  await expect(
    page.getByRole("button", { name: "Hide documents", exact: true }),
  ).toBeDisabled();
  await expect(
    page.getByRole("heading", {
      name: "Permanently delete selected documents?",
    }),
  ).toBeVisible();
  expect(submissions).toBe(0);
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  expect(submissions).toBe(0);
  await expect(searchable).toBeChecked();
  await expect(failed).toBeChecked();
  await expect(oldAnswer).toHaveCount(0);

  // Cancellation preserves the answer in its original research scope.
  await allDocuments.check();
  await expect(oldAnswer).toBeVisible();
  await searchable.check();
  await failed.check();
  await deleteSelected.click();
  await page
    .getByRole("button", { name: "Permanently delete", exact: true })
    .click();
  await expect(oldAnswer).toHaveCount(0);
  await expect(
    page.getByText("Confirmed cleanup: 0 / 2", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Close deletion status", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByText(/Status updates automatically every five seconds/),
  ).toBeVisible();
  await expect(
    page.getByRole("radio", { name: "Selected documents", exact: true }),
  ).toBeChecked();
  await expect(ask).toBeDisabled();
  // Restoring the same scope and question must not revive a deleted result.
  await allDocuments.check();
  await question.fill(prompt);
  await expect(ask).toBeEnabled();
  await expect(oldAnswer).toHaveCount(0);
  complete = true;
  await expect(
    page.getByText("Confirmed cleanup: 2 / 2", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(
    page.getByRole("button", { name: "Close deletion status", exact: true }),
  ).toBeEnabled();
  expect(submissions).toBe(1);
  await expect(searchable).toHaveCount(0);
  await expect(failed).toHaveCount(0);
});

for (const state of ["CAPTURED", "LEXICAL_READY"] as const) {
  test(`${state} can be selected for confirmed deletion but not research`, async ({
    page,
    context,
  }) => {
    let admitted = false;
    let submissions = 0;
    await mockArchive(context, () => admitted, [
      document(FIRST, "Synthetic waiting source", state),
    ]);
    await context.route("**/api/v1/documents/deletions", (route) => {
      expect(route.request().postDataJSON()).toEqual({
        document_ids: [FIRST],
        confirm_permanent: true,
      });
      admitted = true;
      submissions += 1;
      return route.fulfill({
        status: 202,
        json: {
          items: [receipt(FIRST, false)],
          dispatch_pending_document_ids: [],
        },
      });
    });
    await context.route(`**/api/v1/documents/${FIRST}/deletion`, (route) =>
      route.fulfill({ json: receipt(FIRST, true) }),
    );
    await page.goto("/");
    await expandDocumentGroup(page);
    await page
      .getByRole("checkbox", {
        name: "Select document: Synthetic waiting source",
        exact: true,
      })
      .check();
    await expect(
      page.getByRole("button", { name: "Ask the archive", exact: true }),
    ).toBeDisabled();
    await page
      .getByRole("button", {
        name: "Delete selected documents permanently",
        exact: true,
      })
      .click();
    expect(submissions).toBe(0);
    await page
      .getByRole("button", { name: "Permanently delete", exact: true })
      .click();
    await expect(
      page.getByText("Confirmed cleanup: 1 / 1", { exact: true }),
    ).toBeVisible();
    expect(submissions).toBe(1);
  });
}

for (const status of [404, 409, 422, 500]) {
  test(`deletion HTTP ${status} preserves the result only on definite rejection`, async ({
    page,
    context,
  }) => {
    await mockArchive(context, () => false);
    await mockResearch(context);
    await context.route("**/api/v1/documents/deletions", (route) =>
      route.fulfill({ status }),
    );
    let checks = 0;
    await context.route("**/api/v1/documents/*/deletion", (route) => {
      checks++;
      return route.fulfill({ status: 404 });
    });
    await page.goto("/");
    await startIncognito(page);
    await expandDocumentGroup(page);
    const selected = page.getByRole("checkbox", {
      name: "Select document: Synthetic searchable source",
      exact: true,
    });
    await selected.check();
    const question = page.getByLabel("Research question");
    const prompt = "What does this source say?";
    await question.fill(prompt);
    const ask = page.getByRole("button", {
      name: "Ask the archive",
      exact: true,
    });
    await ask.click();
    const result = page.getByText("No answer in this synthetic test.");
    await expect(result).toBeVisible();
    await page
      .getByRole("button", {
        name: "Delete selected documents permanently",
        exact: true,
      })
      .click();
    await page
      .getByRole("button", { name: "Permanently delete", exact: true })
      .click();
    if (status === 500) {
      await expect(
        page.getByText(/Status updates automatically every five seconds/),
      ).toBeVisible();
      expect(checks).toBeGreaterThan(0);
      await expandDocumentGroup(page);
      await expect(selected).not.toBeChecked();
      await selected.check();
      await question.fill(prompt);
      await expect(ask).toBeEnabled();
      await expect(result).toHaveCount(0);
    } else {
      await expect(deletionRejection(page)).toBeVisible();
      await expect(selected).toBeChecked();
      await expect(question).toHaveValue("");
      await expect(
        page.getByTestId("research-scroll").getByText(prompt, { exact: true }),
      ).toBeVisible();
      await expect(result).toBeVisible();
      expect(checks).toBe(0);
    }
  });
}

test("a Text extracted source that is still being indexed is rejected without claiming deletion", async ({
  page,
  context,
}) => {
  await mockArchive(context, () => false, [
    document(FIRST, "Synthetic leased source", "LEXICAL_READY"),
  ]);
  let submissions = 0;
  await context.route("**/api/v1/documents/deletions", (route) => {
    submissions += 1;
    return route.fulfill({ status: 409 });
  });
  await context.route("**/api/v1/documents/*/deletion", () => {
    throw new Error("A rejected batch must not start status tracking");
  });
  await page.goto("/");
  await expandDocumentGroup(page);
  await page
    .getByRole("checkbox", {
      name: "Select document: Synthetic leased source",
      exact: true,
    })
    .check();
  await page
    .getByRole("button", {
      name: "Delete selected documents permanently",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Permanently delete", exact: true })
    .click();
  const rejection = deletionRejection(page);
  await expect(rejection).toHaveCount(1);
  await expect(rejection).toContainText("Processing may still be in progress");
  await expect(
    page.getByRole("region", { name: "Permanent deletion", exact: true }),
  ).toHaveCount(0);
  expect(submissions).toBe(1);
});

test("an uncertain submission checks receipts instead of repeating the destructive request automatically", async ({
  page,
  context,
}) => {
  let admitted = false;
  let submissions = 0;
  await mockArchive(context, () => admitted);
  await context.route("**/api/v1/documents/deletions", (route) => {
    admitted = true;
    submissions += 1;
    return route.fulfill({
      status: 500,
      body: "Unstructured internal response must not be displayed",
    });
  });
  await context.route(`**/api/v1/documents/${FIRST}/deletion`, (route) =>
    route.fulfill({ json: receipt(FIRST, true) }),
  );
  await page.goto("/");
  await expandDocumentGroup(page);
  await page
    .getByRole("checkbox", {
      name: "Select document: Synthetic searchable source",
      exact: true,
    })
    .check();
  await page
    .getByRole("button", {
      name: "Delete selected documents permanently",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Permanently delete", exact: true })
    .click();
  await expect(
    page.getByText("Confirmed cleanup: 1 / 1", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Unstructured internal response must not be displayed"),
  ).toHaveCount(0);
  expect(submissions).toBe(1);
});

test("expired automatic tracking is explicit and a manual check refreshes the stale count", async ({
  page,
  context,
}) => {
  await page.clock.install();
  let admitted = false;
  let complete = false;
  let submissions = 0;
  await mockArchive(context, () => admitted);
  await context.route("**/api/v1/documents/deletions", (route) => {
    admitted = true;
    submissions += 1;
    return route.fulfill({
      status: 202,
      json: {
        items: [receipt(FIRST, false)],
        dispatch_pending_document_ids: [],
      },
    });
  });
  await context.route(`**/api/v1/documents/${FIRST}/deletion`, (route) =>
    route.fulfill({ json: receipt(FIRST, complete) }),
  );
  await page.goto("/");
  await expandDocumentGroup(page);
  await page
    .getByRole("checkbox", {
      name: "Select document: Synthetic searchable source",
      exact: true,
    })
    .check();
  await page
    .getByRole("button", {
      name: "Delete selected documents permanently",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Permanently delete", exact: true })
    .click();
  await expect(
    page.getByText(/Status updates automatically every five seconds/),
  ).toBeVisible();
  await expect(
    page.getByRole("radio", { name: "Selected documents", exact: true }),
  ).toBeChecked();
  await expect(
    page.getByRole("button", { name: "Ask the archive", exact: true }),
  ).toBeDisabled();
  await page
    .getByRole("radio", { name: "All saved documents", exact: true })
    .check();
  await page
    .getByLabel("Research question")
    .fill("What did the sources report?");
  await expect(
    page.getByRole("button", { name: "Ask the archive", exact: true }),
  ).toBeEnabled();
  await page.clock.fastForward(300_001);
  await expect(
    page.getByText(/Automatic status updates have stopped/),
  ).toBeVisible();
  await expect(
    page.getByText("Confirmed cleanup: 0 / 1", { exact: true }),
  ).toBeVisible();
  complete = true;
  await page
    .getByRole("button", { name: "Check deletion status", exact: true })
    .click();
  await expect(
    page.getByText("Confirmed cleanup: 1 / 1", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(/Automatic status updates have stopped/),
  ).toHaveCount(0);
  expect(submissions).toBe(1);
});
