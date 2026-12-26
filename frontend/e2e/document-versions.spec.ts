import { expect, test } from "@playwright/test";
import { expandDocumentGroup } from "./document-groups";

const id = "10000000-0000-4000-8000-000000000001";
const version = "10000000-0000-4000-8000-000000000002";
const target = {
  parser_version: "parser-1",
  parser_config_version: "pdf-v1",
  chunker_version: "blocks-1",
  chunking_config_version: "layout-v2",
  embedding_model: "synthetic",
  embedding_dimensions: 1536,
  embedding_config_version: "embedding-v1",
  lexical_config_version: "lexical-v1",
  dense_index_config_version: "dense-v1",
};
const doc = {
  document_id: id,
  document_version_id: version,
  title: "Synthetic report",
  language: "en",
  document_type: "earnings_brief",
  media_type: "application/pdf",
  byte_size: 1234,
  created_at: "2026-11-05T12:00:00Z",
  captured_at: "2026-11-05T12:00:00Z",
  processing: {
    document_version_id: version,
    processing_run_id: "10000000-0000-4000-8000-000000000003",
    state: "SEARCHABLE",
  },
  original_url: `/api/v1/documents/${id}/versions/${version}/original`,
  processing_versions: {
    active: { ...target, chunking_config_version: "layout-v1" },
    target,
    active_run_id: "10000000-0000-4000-8000-000000000003",
    active_state: "SEARCHABLE",
    changed_stages: ["chunking"],
    status: "OUTDATED",
    review_reason: null,
  },
};

test("update status filters the catalog and explains active and target versions", async ({
  page,
  context,
}) => {
  let quotes = 0;
  let submissions = 0;
  let statusChecks = 0;
  const candidate = "10000000-0000-4000-8000-000000000004";
  await context.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    if (
      url.pathname ===
      `/api/v1/processing-runs/by-version/${version}/pdf-layout-preview`
    ) {
      expect(route.request().method()).toBe("GET");
      expect(url.searchParams.get("expected_run")).toBe(
        doc.processing.processing_run_id,
      );
      quotes++;
      return route.fulfill({
        json: {
          document_version_id: version,
          active_run_id: quotes === 2 ? id : doc.processing.processing_run_id,
          can_submit: quotes === 4,
          pending_run_id: quotes > 4 ? candidate : null,
          preview_chunker: "shared-blocks-preview-v2",
          preview_config: "shared-report-2000-64-preview-v2",
          embedding_config_version: target.embedding_config_version,
          current_chunks: 49,
          projected_chunks: 21,
          batches: 2,
          embedding_bytes: 50000,
          single_pass_micro_usd: 1000,
          with_retries_micro_usd: 2000,
          remaining_micro_usd: quotes === 1 ? 1200 : 5000,
          preview_cost_micro_usd: 0,
        },
      });
    }
    if (
      url.pathname ===
      `/api/v1/processing-runs/by-version/${version}/pdf-layout-upgrade`
    ) {
      expect(route.request().method()).toBe("POST");
      submissions++;
      const body = route.request().postDataJSON();
      expect(body).toEqual({
        request_id: expect.any(String),
        expected_run: doc.processing.processing_run_id,
        preview_config: "shared-report-2000-64-preview-v2",
        embedding_config_version: "embedding-v1",
        with_retries_micro_usd: 2000,
        confirmed: true,
      });
      return route.fulfill({
        status: 202,
        json: {
          request_id: body.request_id,
          processing_run_id: candidate,
          document_version_id: version,
        },
      });
    }
    if (url.pathname === `/api/v1/processing-runs/${candidate}`) {
      statusChecks++;
      return route.fulfill({
        json: {
          processing_run_id: candidate,
          document_version_id: version,
          state: statusChecks === 1 ? "INDEXING" : "SEARCHABLE",
        },
      });
    }
    if (url.pathname === "/api/v1/documents") {
      expect(url.searchParams.get("include_processing_versions")).toBe("true");
      const filter = url.searchParams.get("version_status");
      return route.fulfill({
        json: {
          items: !filter || filter === "OUTDATED" ? [doc] : [],
          next_cursor: null,
        },
      });
    }
    if (url.pathname === "/api/v1/research-requests/models")
      return route.fulfill({
        json: {
          provider_enabled: false,
          generation_models: [],
          support_models: [],
        },
      });
    return route.fulfill({ json: { items: [], next_cursor: null } });
  });
  await page.goto("/");
  const filter = page.getByLabel("Update status");
  await expandDocumentGroup(page);
  await filter.selectOption("CURRENT");
  await expect(
    page.getByTestId("documents-scroll").getByText("Synthetic report"),
  ).toHaveCount(0);
  const loaded = page.waitForResponse(
    (response) =>
      new URL(response.url()).searchParams.get("version_status") === "OUTDATED",
  );
  await filter.selectOption("OUTDATED");
  await loaded;
  await expandDocumentGroup(page);
  await page.getByLabel("Actions for Synthetic report").click();
  await page
    .getByRole("button", { name: "Edit document info", exact: true })
    .click();
  const info = page.getByTestId("document-info");
  await info
    .locator("summary")
    .filter({ hasText: "Processing versions" })
    .click();
  const row = info.locator("dt").filter({ hasText: "Chunking" }).locator("..");
  await expect(row.getByText("Changed")).toBeVisible();
  await expect(row.locator("dd").first()).toContainText("layout-v1");
  await expect(row.locator("dd").last()).toContainText("layout-v2");
  await expect(info.getByText("synthetic · 1536 dimensions")).toHaveCount(2);
  expect(quotes).toBe(0);
  await info
    .getByRole("button", { name: "Preview PDF embedding cost" })
    .click();
  const panel = info.getByRole("region", { name: "PDF embedding cost" });
  await expect(panel.getByText("49 → 21")).toBeVisible();
  await expect(panel.getByText("$0.0020")).toBeVisible();
  await expect(panel.getByText(/exceeds the remaining budget/)).toBeVisible();
  await panel.getByRole("button", { name: "Refresh cost preview" }).click();
  await expect(panel.getByText(/Preview unavailable/)).toBeVisible();
  await expect(panel.getByText("49 → 21")).toHaveCount(0);
  expect(quotes).toBe(2);
  const refresh = panel.getByRole("button", { name: "Refresh cost preview" });
  const confirm = panel.getByRole("button", { name: "Confirm PDF update" });
  await refresh.click();
  await expect(
    panel.getByText("Embedding version · embedding-v1"),
  ).toBeVisible();
  await expect(panel.getByText(/PDF updates are not enabled/)).toBeVisible();
  await expect(confirm).toHaveCount(0);
  await refresh.click();
  await expect(confirm).toBeDisabled();
  await panel.getByRole("checkbox", { name: /Update only this PDF/ }).check();
  expect(submissions).toBe(0);
  await confirm.click();
  const status = panel.getByRole("button", { name: "Check update status" });
  await status.click();
  await expect(panel.getByText(/Update in progress/)).toBeVisible();
  await refresh.click();
  await expect(confirm).toHaveCount(0);
  await status.click();
  await expect(panel.getByText(/Update complete/)).toBeVisible();
  expect(submissions).toBe(1);
});

test("selected PDF updates bind the total to the selection and resume progress without resubmitting", async ({
  page,
  context,
}) => {
  const second = structuredClone(doc);
  second.document_id = "10000000-0000-4000-8000-000000000005";
  second.document_version_id = second.processing.document_version_id =
    "10000000-0000-4000-8000-000000000006";
  second.processing.processing_run_id =
    second.processing_versions.active_run_id =
      "10000000-0000-4000-8000-000000000007";
  second.title = "Second report";
  second.original_url =
    "/api/v1/documents/" +
    second.document_id +
    "/versions/" +
    second.document_version_id +
    "/original";
  const docs = [doc, second];
  const targets = docs.map((d) => ({
    document_version_id: d.document_version_id,
    expected_run: d.processing.processing_run_id,
  }));
  const path = "/api/v1/processing-runs/pdf-batches";
  let requestId = "";
  let confirmations = 0,
    previews = 0;
  const rows = targets.map((t, i) => ({
    document_version_id: t.document_version_id,
    processing_run_id: "10000000-0000-4000-8000-00000000000" + (8 + i),
    state: "CAPTURED",
  }));
  await context.route("**/api/**", (route) => {
    const req = route.request();
    const url = new URL(req.url()).pathname;
    if (url === path + "/preview") {
      expect(req.postDataJSON()).toEqual({ items: targets });
      const enabled = ++previews > 1;
      const items = targets.map((t, i) => ({
        document_version_id: t.document_version_id,
        active_run_id: t.expected_run,
        action: i ? "embedding" : "layout",
        preview_chunker: "shared-blocks-preview-v2",
        preview_config: "layout-v2",
        embedding_config_version: "embedding-v1",
        dense_index_config_version: "dense-v1",
        current_chunks: 10,
        projected_chunks: i ? 10 : 5,
        batches: 1,
        embedding_bytes: 1000,
        preview_cost_micro_usd: 0,
        single_pass_micro_usd: 1000,
        with_retries_micro_usd: 2000,
        remaining_micro_usd: 5000,
        pending_run_id: null,
        can_submit: enabled,
      }));
      return route.fulfill({
        json: {
          items,
          can_submit: enabled,
          single_pass_micro_usd: 2000,
          with_retries_micro_usd: 4000,
          remaining_micro_usd: 5000,
          quote_digest: "a".repeat(64),
        },
      });
    }
    if (url === path) {
      confirmations++;
      const body = req.postDataJSON();
      expect(body).toEqual({
        items: targets,
        request_id: expect.any(String),
        confirmed: true,
        quote_digest: "a".repeat(64),
        with_retries_micro_usd: 4000,
      });
      requestId = body.request_id;
      return route.fulfill({
        status: 202,
        json: { request_id: requestId, items: rows },
      });
    }
    if (url === path + "/" + requestId) {
      expect(req.method()).toBe("GET");
      return route.fulfill({
        json: {
          request_id: requestId,
          items: rows.map((r, i) => ({
            ...r,
            state: i ? "FAILED" : "SEARCHABLE",
          })),
        },
      });
    }
    if (url === "/api/v1/research-requests/models")
      return route.fulfill({
        json: {
          provider_enabled: false,
          generation_models: [],
          support_models: [],
        },
      });
    return route.fulfill({
      json: {
        items: url === "/api/v1/documents" ? docs : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/");
  await expandDocumentGroup(page);
  for (const d of docs)
    await page
      .getByRole("checkbox", { name: "Select document: " + d.title })
      .check();
  await page.getByRole("button", { name: "Update selected PDFs" }).click();
  const panel = page.getByRole("dialog", { name: "PDF updates" });
  const button = (name: string) =>
    panel.getByRole("button", { name, exact: true });
  await button("Preview costs").click();
  await expect(panel.getByText("$0.0040", { exact: true })).toBeVisible();
  await expect(panel.getByText(/PDF updates are not enabled/)).toBeVisible();
  await expect(button("Confirm updates")).toHaveCount(0);
  await button("Refresh preview").click();
  await expect(panel.getByText(/Reuse chunks/)).toBeVisible();
  await expect(button("Confirm updates")).toBeDisabled();
  const consent = panel.getByRole("checkbox", {
    name: /Update 2 selected PDFs/,
  });
  await consent.check();
  const toggle = panel.getByRole("checkbox", { name: second.title });
  await toggle.uncheck();
  await expect(consent).toHaveCount(0);
  await toggle.check();
  await button("Preview costs").click();
  await expect(consent).not.toBeChecked();
  await consent.check();
  expect(confirmations).toBe(0);
  await button("Confirm updates").click();
  await expect(panel.getByText(/0 \/ 2 finished/)).toBeVisible();
  await button("Close").click();
  await page.getByRole("button", { name: "Resume PDF updates" }).click();
  await button("Check progress").click();
  await expect(
    panel.getByText(/2 \/ 2 finished · 1 updated · 1 failed/),
  ).toBeVisible();
  await expect(panel.getByText(/previous version retained/)).toBeVisible();
  await button("Close").click();
  await expect(panel).not.toBeVisible();
  expect(confirmations).toBe(1);
});
