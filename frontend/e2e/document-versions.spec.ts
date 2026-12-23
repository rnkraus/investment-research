import { expect, test } from "@playwright/test";
import { expandDocumentGroup } from "./document-groups";

test("update status filters the catalog and explains active and target versions", async ({
  page,
  context,
}) => {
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
  await context.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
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
});
