import { expandDocumentGroup } from "./document-groups";
import { expect, test } from "@playwright/test";
import { startIncognito } from "./incognito";

const DOCUMENT = "10000000-0000-4000-8000-000000000001";
const VERSION = "10000000-0000-4000-8000-000000000002";
const FIRST = "10000000-0000-4000-8000-000000000003";
const SECOND = "10000000-0000-4000-8000-000000000004";
const CREATED_AT = "2026-11-05T12:00:00Z";
const initialCompany = {
  company_id: FIRST,
  name: "Northstar Grid",
  ticker: null as string | null,
  created_at: CREATED_AT,
};
const created = {
  company_id: SECOND,
  name: "Blue Ridge",
  ticker: "BLRG",
  created_at: CREATED_AT,
};

test("a document can save company selections and recover from a conflicting edit", async ({
  page,
  context,
}) => {
  let revision = 0;
  let known = initialCompany;
  let companies: (typeof initialCompany)[] = [];
  const writes: unknown[] = [];
  const path = `/api/v1/documents/${DOCUMENT}/companies`;
  const snapshot = () => ({
    document_id: DOCUMENT,
    document_version_id: VERSION,
    revision,
    companies,
  });

  await context.route("**/api/v1/documents?*", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            document_id: DOCUMENT,
            document_version_id: VERSION,
            title: "Synthetic source",
            language: "en",
            document_type: "earnings_brief",
            media_type: "text/plain",
            byte_size: 42,
            created_at: CREATED_AT,
            captured_at: CREATED_AT,
            processing: null,
            original_url: `/api/v1/documents/${DOCUMENT}/versions/${VERSION}/original`,
          },
        ],
        next_cursor: null,
      },
    }),
  );
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: false,
        generation_models: [],
        support_models: [],
      },
    }),
  );
  await context.route("**/api/v1/companies?*", (route) => {
    expect(new URL(route.request().url()).searchParams.get("q")).toBe(
      "Northstar",
    );
    return route.fulfill({ json: { items: [known], next_cursor: null } });
  });
  await context.route("**/api/v1/companies", (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().postDataJSON()).toEqual({
      name: "Blue Ridge",
      ticker: "BLRG",
    });
    return route.fulfill({ status: 201, json: created });
  });
  await context.route(`**/api/v1/companies/${FIRST}`, (route) => {
    expect(route.request().method()).toBe("PATCH");
    expect(route.request().postDataJSON()).toEqual({
      name: "Northstar Energy",
      ticker: "NGRID",
    });
    known = { ...known, name: "Northstar Energy", ticker: "NGRID" };
    return route.fulfill({ json: known });
  });
  await context.route(`**${path}`, (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: snapshot() });
    expect(route.request().method()).toBe("PUT");
    const command = route.request().postDataJSON();
    writes.push(command);
    if (command.expected_revision !== revision) {
      return route.fulfill({
        status: 409,
        json: { error: { code: "CONFLICT", message: "Changed" } },
      });
    }
    companies = [known, created].filter((company) =>
      command.company_ids.includes(company.company_id),
    );
    revision += 1;
    return route.fulfill({ json: snapshot() });
  });

  await page.goto("/");
  await expandDocumentGroup(page);
  await page.getByLabel("Actions for Synthetic source").click();
  await page
    .getByRole("button", { name: "Edit document info", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Edit companies for Synthetic source" })
    .click();
  const editor = page.getByRole("region", {
    name: "Companies for Synthetic source",
  });
  const manual = editor.getByText("Find or create a local company");
  await expect(editor.getByLabel("SEC company name or ticker")).toBeVisible();
  await expect(editor.getByLabel("Search companies")).toBeHidden();
  await expect(editor.getByLabel("New company name")).toBeHidden();
  await manual.click();
  await editor.getByLabel("Search companies").fill("Northstar");
  await editor.getByRole("button", { name: "Search", exact: true }).click();
  await editor
    .getByRole("button", { name: "Edit company details for Northstar Grid" })
    .click();
  await editor
    .getByLabel("Company name", { exact: true })
    .fill("Northstar Energy");
  await editor.getByLabel("Company ticker").fill("NGRID");
  await editor.getByRole("button", { name: "Save company details" }).click();
  await expect(editor.getByText("Northstar Energy (NGRID)")).toBeVisible();
  await editor.getByRole("button", { name: "Select Northstar Energy" }).click();
  await editor.getByLabel("New company name").fill("Blue Ridge");
  await editor.getByLabel("Ticker (optional)").fill("BLRG");
  await editor.getByRole("button", { name: "Create and select" }).click();
  await manual.click();
  await expect(editor.getByLabel("New company name")).toBeHidden();
  await expect(
    editor.getByRole("button", { name: "Remove Blue Ridge" }),
  ).toBeVisible();
  await expect(
    editor.getByText("Blue Ridge (BLRG)", { exact: true }),
  ).toBeVisible();
  expect(writes).toHaveLength(0);
  const save = editor.getByRole("button", { name: "Save companies" });
  await save.click();
  await expect(
    page.getByText("Document updated: Synthetic source"),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Close document", exact: true })
    .click();
  await expect(
    page.getByTitle("Blue Ridge (BLRG)", { exact: true }),
  ).toBeVisible();
  const northstar = page.locator("details").filter({
    has: page
      .locator("summary")
      .getByTitle("Northstar Energy (NGRID)", { exact: true }),
  });
  await expandDocumentGroup(page, "Northstar Energy (NGRID)");
  await northstar.getByLabel("Actions for Synthetic source").click();
  await page
    .getByRole("button", { name: "Edit document info", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Edit companies for Synthetic source" })
    .click();
  await expect(
    editor.getByRole("button", { name: "Remove Blue Ridge" }),
  ).toBeVisible();
  expect(writes[0]).toEqual({
    expected_document_version_id: VERSION,
    expected_revision: 0,
    company_ids: [FIRST, SECOND],
  });

  revision = 2;
  await editor.getByRole("button", { name: "Remove Blue Ridge" }).click();
  await save.click();
  await expect(editor.getByRole("alert")).toContainText(
    "Reload before saving again",
  );
  await expect(save).toBeDisabled();
  await editor.getByRole("button", { name: "Reload assignments" }).click();
  await expect(
    editor.getByRole("button", { name: "Remove Blue Ridge" }),
  ).toBeVisible();
  await expect(editor.getByRole("alert")).toHaveCount(0);
});

test("company and publication filters scope the catalog and research even when documents are hidden", async ({
  page,
  context,
}) => {
  const filteredSource = {
    document_id: DOCUMENT,
    document_version_id: VERSION,
    title: "Blue Ridge earnings brief",
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: CREATED_AT,
    captured_at: CREATED_AT,
    processing: null,
    original_url: `/api/v1/documents/${DOCUMENT}/versions/${VERSION}/original`,
  };
  const otherSource = {
    ...filteredSource,
    document_id: FIRST,
    title: "Unassigned earnings brief",
    original_url: `/api/v1/documents/${FIRST}/versions/${VERSION}/original`,
  };
  let submittedContext: unknown;
  await context.route("**/api/v1/documents?*", (route) => {
    const params = new URL(route.request().url()).searchParams;
    const matchesFilter =
      params.get("company_id") === SECOND ||
      params.get("published_to") === "2026-11-30";
    return route.fulfill({
      json: {
        items: matchesFilter ? [filteredSource] : [filteredSource, otherSource],
        next_cursor: null,
      },
    });
  });
  await context.route("**/api/v1/companies?*", (route) => {
    return route.fulfill({ json: { items: [created], next_cursor: null } });
  });
  await context.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: false,
        generation_models: [],
        support_models: [],
      },
    }),
  );
  await context.route("**/api/v1/research-requests", (route) => {
    submittedContext = route.request().postDataJSON().context;
    return route.fulfill({
      contentType: "text/event-stream",
      body: `event: answer.insufficient\ndata: ${JSON.stringify({
        event: "answer.insufficient",
        schema_version: "1.0",
        research_request_id: VERSION,
        coverage: "INSUFFICIENT",
        message: "No supported answer in these test sources.",
      })}\n\n`,
    });
  });

  await page.goto("/");
  await startIncognito(page);
  await expandDocumentGroup(page);
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(otherSource.title, { exact: true }),
  ).toBeVisible();
  const companyFilter = page.getByLabel("Find a company by name or ticker");
  await companyFilter.click();
  const blueRidge = page.getByRole("option", { name: "Blue Ridge (BLRG)" });
  await expect(blueRidge).toBeVisible();
  await companyFilter.fill("Ridge");
  await expect(page.getByText("No matching companies.")).toBeVisible();
  await companyFilter.fill("blr");
  await expect(blueRidge).toBeVisible();
  await companyFilter.press("ArrowDown");
  await companyFilter.press("Enter");
  await expect(companyFilter).toHaveValue("");
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(otherSource.title, { exact: true }),
  ).toHaveCount(0);
  await expandDocumentGroup(page);
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(filteredSource.title, { exact: true }),
  ).toBeVisible();
  await page.getByLabel("Published from").fill("2026-12-01");
  await page.getByLabel("Published through").fill("2026-11-30");
  const applyDates = page.getByRole("button", { name: "Apply dates" });
  await expect(applyDates).toHaveAttribute("title", "Apply dates");
  await expect(applyDates.locator("svg")).toHaveCount(1);
  const [authorBox, fromBox, throughBox, applyBox] = await Promise.all([
    page.getByRole("combobox", { name: "Author or username" }).boundingBox(),
    page.getByLabel("Published from").boundingBox(),
    page.getByLabel("Published through").boundingBox(),
    applyDates.boundingBox(),
  ]);
  if (!authorBox || !fromBox || !throughBox || !applyBox)
    throw new Error("Missing filter controls");
  expect(fromBox.y).toBeGreaterThan(authorBox.y + authorBox.height);
  expect(applyBox.x).toBeGreaterThan(
    Math.max(fromBox.x + fromBox.width, throughBox.x + throughBox.width),
  );
  await expect(applyDates).toBeDisabled();
  await page.getByLabel("Published from").fill("2026-11-01");
  const filteredPage = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.pathname === "/api/v1/documents" &&
      url.searchParams.get("company_id") === SECOND &&
      url.searchParams.get("published_from") === "2026-11-01" &&
      url.searchParams.get("published_to") === "2026-11-30"
    );
  });
  await applyDates.click();
  await filteredPage;
  await page.getByLabel("Source format").selectOption("text/plain");
  const listFiltered = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.pathname === "/api/v1/documents" &&
      url.searchParams.get("company_id") === SECOND &&
      url.searchParams.get("published_to") === "2026-11-30" &&
      url.searchParams.get("media_type") === "text/plain" &&
      url.searchParams.get("processing_state") === "NO_STATUS"
    );
  });
  await page.getByLabel("Processing status").selectOption("NO_STATUS");
  await listFiltered;
  await page.getByRole("button", { name: "Hide documents" }).click();
  await expect(companyFilter).toHaveValue("");
  await expect(
    page.getByRole("button", { name: "Clear company filter" }),
  ).toBeVisible();
  await page
    .getByLabel("Research question")
    .fill("What did Blue Ridge report?");
  await page.getByRole("button", { name: "Ask the archive" }).click();
  await expect(
    page.getByRole("heading", { name: "Insufficient evidence" }),
  ).toBeVisible();
  expect(submittedContext).toEqual({
    document_ids: [],
    company_id: SECOND,
    published_from: "2026-11-01",
    published_to: "2026-11-30",
    temporal_mode: "CURRENT",
  });
  await page.getByRole("button", { name: "Clear company filter" }).click();
  await page.getByRole("button", { name: "Show documents" }).click();
  await expandDocumentGroup(page);
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(filteredSource.title, { exact: true }),
  ).toBeVisible();
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(otherSource.title, { exact: true }),
  ).toHaveCount(0);
  await page.getByLabel("Source format").selectOption("");
  await page.getByLabel("Processing status").selectOption("");
  await page.getByRole("button", { name: "Clear dates" }).click();
  await expandDocumentGroup(page);
  await expect(
    page
      .getByTestId("documents-scroll")
      .getByText(otherSource.title, { exact: true }),
  ).toBeVisible();
});

test("company and attribution searches reset while selections accumulate", async ({
  page,
  context,
}) => {
  const source = (id: string, title: string) => ({
    document_id: id,
    document_version_id: VERSION,
    title,
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: CREATED_AT,
    captured_at: CREATED_AT,
    processing: null,
    original_url: `/api/v1/documents/${id}/versions/${VERSION}/original`,
  });
  await context.route("**/api/v1/documents?*", (route) => {
    const params = new URL(route.request().url()).searchParams;
    const items = [];
    const allSources = ![
      "company_id",
      "company_ids",
      "source_attribution",
      "source_handles",
      "source_authors",
    ].some((key) => params.has(key));
    if (
      allSources ||
      params.get("company_id") === FIRST ||
      params.get("company_id") === SECOND ||
      params.getAll("company_ids").includes(SECOND)
    )
      items.push({
        ...source(DOCUMENT, "Grid report"),
        companies: [created, initialCompany],
      });
    if (
      allSources ||
      params.getAll("source_handles").includes("@Pat") ||
      params.get("source_attribution") === "@Pat"
    )
      items.push({ ...source(FIRST, "Author report"), username: "Pat" });
    return route.fulfill({ json: { items, next_cursor: null } });
  });
  await context.route("**/api/v1/companies?*", (route) =>
    route.fulfill({
      json: { items: [created, initialCompany], next_cursor: null },
    }),
  );
  await context.route("**/api/v1/documents/source-attributions?*", (route) =>
    route.fulfill({
      json: {
        items: [
          { kind: "author", value: "Sam" },
          { kind: "handle", value: "@Pat" },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.goto("/");
  const company = page.getByLabel("Find a company by name or ticker");
  const author = page.getByRole("combobox", { name: "Author or username" });
  async function pick(field: typeof company, query: string, label: string) {
    await field.fill(query);
    await page.getByRole("option", { name: label, exact: true }).click();
    await expect(field).toHaveValue("");
  }
  const hide = page.getByRole("checkbox", { name: "Hide unselected" });
  await expect(hide).not.toBeChecked();
  await pick(company, "Blue", "Blue Ridge (BLRG)");
  await expect(hide).toBeChecked();
  await expect(hide).toBeEnabled();
  const blue = page.getByRole("checkbox", {
    name: "Select group: Blue Ridge (BLRG)",
  });
  await expect(blue).toBeChecked();
  const outside = page.getByRole("checkbox", { name: "Select group: @Pat" });
  await expect(outside).toHaveCount(0);
  await hide.uncheck();
  await expect(outside).toBeVisible();
  await expect(outside).not.toBeChecked();
  await expect(outside).toBeDisabled();
  await expect(blue).toBeChecked();
  await hide.check();
  await expect(outside).toHaveCount(0);
  await hide.uncheck();
  await expect(outside).toBeVisible();
  await pick(company, "North", "Northstar Grid");
  await expect(hide).toBeChecked();
  const north = page.getByRole("checkbox", {
    name: "Select group: Northstar Grid",
  });
  await expect(north).toBeChecked();
  const narrowed = page.waitForRequest((req) => {
    const url = new URL(req.url());
    return (
      url.pathname === "/api/v1/documents" &&
      url.searchParams.get("company_id") === SECOND
    );
  });
  await north.click();
  await narrowed;
  await expect(blue).toBeChecked();
  await expect(north).toHaveCount(0);
  await company.fill("North");
  const northOption = page.getByRole("option", {
    name: "Northstar Grid",
    exact: true,
  });
  await expect(northOption).toHaveAttribute("aria-selected", "false");
  await northOption.click();
  await expect(north).toBeChecked();
  await pick(author, "Sam", "Sam");
  const filtered = page.waitForRequest((req) =>
    new URL(req.url()).searchParams.has("source_handles"),
  );
  await pick(author, "@P", "@Pat");
  const query = new URL((await filtered).url()).searchParams;
  for (const name of ["Blue Ridge (BLRG)", "Northstar Grid", "Sam", "@Pat"]) {
    await expect(
      page.getByTestId("filters-scroll").getByText(name, { exact: true }),
    ).toHaveCount(0);
  }
  await expect(
    page.getByRole("group", { name: "Active research filters" }),
  ).toHaveCount(0);
  expect(query.getAll("company_ids").sort()).toEqual([FIRST, SECOND].sort());
  expect(query.getAll("source_authors")).toEqual(["Sam"]);
  expect(query.getAll("source_handles")).toEqual(["@Pat"]);
  const pat = outside;
  await expect(pat).toBeChecked();
  await expect(blue).toBeChecked();
  await expect(
    page.getByRole("button", {
      name: "Delete selected documents permanently",
      exact: true,
    }),
  ).toBeDisabled();
  await expandDocumentGroup(page, "@Pat");
  const report = page.getByRole("checkbox", {
    name: "Select document: Author report",
  });
  await expect(report).toBeChecked();
  await report.uncheck();
  await expect(blue).toBeChecked();
  await expect(hide).toBeEnabled();
  await hide.check();
  await expect(pat).toHaveCount(0);
  await expect(blue).toBeChecked();
  await hide.uncheck();
  await expect(pat).not.toBeChecked();
  await author.fill("Sam");
  const sam = page.getByRole("option", { name: "Sam", exact: true });
  await expect(sam).toHaveAttribute("aria-selected", "true");
  const removed = page.waitForRequest(
    (req) =>
      new URL(req.url()).searchParams.get("source_attribution") === "@Pat",
  );
  await sam.click();
  const remaining = new URL((await removed).url()).searchParams;
  expect(remaining.getAll("company_ids").sort()).toEqual(
    [FIRST, SECOND].sort(),
  );
  expect(remaining.has("source_authors")).toBe(false);
  await expect(author).toHaveValue("");
  await company.fill("Blue");
  await expect(
    page.getByRole("option", { name: "Blue Ridge (BLRG)" }),
  ).toHaveAttribute("aria-selected", "true");
  await company.press("Enter");
  await expect(company).toHaveValue("");
  await page.getByRole("button", { name: "Clear company filter" }).click();
  await expect(
    page.getByRole("button", { name: "Clear company filter" }),
  ).toHaveCount(0);
  await expect(hide).toBeChecked();
  await expect(hide).toBeEnabled();
  const clearAuthor = page.getByRole("button", {
    name: "Clear attribution filter",
  });
  await expect(clearAuthor).toBeVisible();
  await clearAuthor.click();
  await expect(hide).toBeEnabled();
  await expect(hide).not.toBeChecked();
});

const savedGroup = {
  company_id: SECOND,
  name: created.name,
  ticker: created.ticker,
  cik: "0000000042",
};
const issuer = {
  name: "Blue Ridge Inc.",
  cik: savedGroup.cik,
  listings: [{ ticker: "BLRG", exchange: "NYSE" }],
  suggestions: [],
  saved_group: savedGroup,
};
const otherIssuer = {
  ...issuer,
  cik: "0000000043",
  name: "Green Sky",
  listings: [{ ticker: "GREEN", exchange: "NYSE" }],
  saved_group: null,
};

for (const mode of ["text", "pdf", "offline", "editor", "move", "add"]) {
  test("manual company selection · " + mode, async ({ page, context }) => {
    const editing = ["editor", "move", "add"].includes(mode);
    const previous = mode === "move" || mode === "add" ? [initialCompany] : [];
    const root = "/api/v1/documents";
    const path = root + "/" + DOCUMENT + "/companies";
    const item = {
      document_id: DOCUMENT,
      document_version_id: VERSION,
      title: "Synthetic source",
      companies: previous,
      language: "en",
      document_type: "earnings_brief",
      media_type: "text/plain",
      byte_size: 42,
      created_at: CREATED_AT,
      captured_at: CREATED_AT,
      processing: null,
      original_url:
        root + "/" + DOCUMENT + "/versions/" + VERSION + "/original",
    };
    const writes: string[] = [];
    await context.route("**/api/v1/**", (route) => {
      const req = route.request();
      const url = new URL(req.url()).pathname;
      if (url.endsWith("/companies/search"))
        return mode === "offline"
          ? route.fulfill({ status: 503 })
          : route.fulfill({ json: { items: [issuer, otherIssuer], total: 2 } });
      if (url.endsWith("/models"))
        return route.fulfill({
          json: {
            provider_enabled: false,
            generation_models: [],
            support_models: [],
          },
        });
      const write = req.method() !== "GET";
      if (write) writes.push(req.postDataBuffer()?.toString() ?? "");
      if (url === path)
        return route.fulfill({
          json: {
            document_id: DOCUMENT,
            document_version_id: VERSION,
            revision: write ? 1 : 0,
            companies: write
              ? mode === "add"
                ? [initialCompany, created]
                : [created]
              : previous,
          },
        });
      if (write)
        return route.fulfill({
          status: 202,
          json: {
            document_id: DOCUMENT,
            document_version_id: VERSION,
            processing_run_id: FIRST,
            processing_status_url: "/api/v1/processing-runs/" + FIRST,
          },
        });
      return route.fulfill({ json: { items: [item], next_cursor: null } });
    });
    await page.goto("/");
    if (editing) {
      await expandDocumentGroup(
        page,
        previous.length ? "Northstar Grid" : "Other sources",
      );
      await page.getByLabel("Actions for Synthetic source").click();
      await page
        .getByRole("button", { name: "Edit document info", exact: true })
        .click();
      await page
        .getByRole("button", { name: "Edit companies for Synthetic source" })
        .click();
    } else {
      await page
        .getByRole("button", { name: "New document", exact: true })
        .click();
      if (mode === "pdf")
        await page.getByLabel("PDF document").setInputFiles({
          name: "fixture.pdf",
          mimeType: "application/pdf",
          buffer: Buffer.from("%PDF-1.4"),
        });
      else {
        await page.getByText("Paste text", { exact: true }).click();
        await page.getByLabel("Research text").fill("An independent note");
        await page
          .getByLabel("Author or organization (optional)")
          .fill("Example author");
      }
      await page.getByLabel("Document title").fill("Manual title");
    }
    const form = editing
      ? page.getByRole("region", { name: "Companies for Synthetic source" })
      : page.getByLabel("Document import and processing");
    const input = form.getByRole("textbox", {
      name: "SEC company name or ticker",
    });
    await expect(input).toBeVisible();
    const manualName = form.getByLabel("New company name");
    await expect(manualName).toHaveCount(1);
    await expect(manualName).toBeHidden();
    if (previous.length) {
      const remove = page.getByRole("button", {
        name: "Remove Northstar Grid",
      });
      await expect(remove).toBeVisible();
      if (mode === "move") {
        await remove.click();
        await expect(
          page.getByRole("button", { name: "Save companies" }),
        ).toBeDisabled();
      }
    }
    await input.fill("Blue");
    await input.press("Enter");
    const submit = page.getByRole("button", {
      name: editing ? "Save companies" : "Import document",
      exact: true,
    });
    if (mode === "offline")
      await expect(page.getByText(/SEC search is unavailable/)).toBeVisible();
    else {
      await page.getByRole("button", { name: /Blue Ridge Inc/ }).click();
      await expect(input).toHaveValue("");
      if (mode === "text" || editing) {
        await input.fill("Green");
        await page.getByRole("button", { name: "Search SEC" }).click();
        await page.getByRole("button", { name: /Green Sky/ }).click();
        if (editing) {
          await expect(input).toHaveValue("");
          await expect(submit).toBeEnabled();
          await page.getByRole("button", { name: "Remove Green Sky" }).click();
        } else {
          await expect(submit).toBeDisabled();
          await page.getByRole("button", { name: "Add company" }).click();
        }
      }
    }
    expect(writes).toEqual([]);
    await submit.click();
    await expect.poll(() => writes.length).toBe(1);
    if (mode === "pdf") {
      expect(writes[0]).toContain('name="company_selection"');
      expect(writes[0]).toContain(savedGroup.cik);
    } else {
      const body = JSON.parse(writes[0]);
      if (editing) {
        expect(body.company_ids).toEqual(mode === "add" ? [FIRST] : []);
        expect(body.sec_groups).toEqual([savedGroup]);
        await expect(
          page.getByText("Document updated: Synthetic source"),
        ).toBeVisible();
        if (previous.length) {
          const old = page.getByRole("checkbox", {
            name: "Select group: Northstar Grid",
          });
          await expect(old).toHaveCount(mode === "move" ? 0 : 1);
          await expect(
            page.getByRole("checkbox", {
              name: "Select group: Blue Ridge (BLRG)",
            }),
          ).toBeVisible();
        }
      } else {
        expect(body.author_name).toBe("Example author");
        if (mode === "offline") expect(body.company_selection).toBeUndefined();
        else
          expect(body.company_selection).toEqual({
            company_ids: [],
            sec_groups: [
              savedGroup,
              {
                company_id: null,
                name: "Green Sky",
                ticker: "GREEN",
                cik: otherIssuer.cik,
              },
            ],
          });
      }
    }
  });
}

test("refresh fills company groups across non-adjacent pages without scrolling", async ({
  page,
  context,
}) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  const id = (n: number) =>
    "10000000-0000-4000-8000-" + String(n).padStart(12, "0");
  const rows = Array.from({ length: 61 }, (_, index) => {
    const n = index + 10;
    const company = {
      ...initialCompany,
      company_id: id(n + 100),
      name: "Supplier " + n,
    };
    return {
      document_id: id(n),
      document_version_id: VERSION,
      title: "Report " + n,
      language: "en",
      document_type: "earnings_brief",
      media_type: "text/plain",
      byte_size: 42,
      created_at: CREATED_AT,
      captured_at: CREATED_AT,
      processing: null,
      original_url:
        "/api/v1/documents/" + id(n) + "/versions/" + VERSION + "/original",
      companies:
        index === 0
          ? [initialCompany, created]
          : index === 40 || index === 60
            ? [initialCompany]
            : [company],
    };
  });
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
    const after = new URL(route.request().url()).searchParams.get(
      "after_document_id",
    );
    const start = after
      ? rows.findIndex((row) => row.document_id === after) + 1
      : 0;
    const items = rows.slice(start, start + 20);
    const last = items[items.length - 1]!;
    return route.fulfill({
      json: {
        items,
        next_cursor:
          start + items.length < rows.length
            ? { created_at: last.created_at, document_id: last.document_id }
            : null,
      },
    });
  });
  await page.goto("/");
  const list = page.getByTestId("documents-scroll");
  const group = list.locator("details").filter({
    has: page.locator("summary").getByText("Northstar Grid", { exact: true }),
  });
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(group.locator("li")).toHaveCount(3);
    await expect(list.locator("details[open]")).toHaveCount(0);
    expect(await list.evaluate((el) => el.scrollTop)).toBe(0);
    await expandDocumentGroup(page, "Northstar Grid");
    await expect(group.getByText("Report 70", { exact: true })).toBeVisible();
    await expect(
      list
        .locator("details")
        .filter({
          has: page
            .locator("summary")
            .getByTitle("Blue Ridge (BLRG)", { exact: true }),
        })
        .locator("li"),
    ).toHaveCount(1);
  }
  const toolbar = [
    list.getByRole("checkbox", { name: "Hide unselected" }),
    list.getByRole("button", { name: "Clear selection", exact: true }),
    list.getByRole("heading", { name: "Documents", exact: true }),
    ...[
      "Refresh documents",
      "Edit companies for selected documents",
      "Delete selected documents permanently",
    ].map((name) => list.getByRole("button", { name, exact: true })),
  ];
  const positions = () =>
    Promise.all(toolbar.map((item) => item.boundingBox()));
  const initial = await positions();
  await list.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  expect(await list.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  for (const item of toolbar) await expect(item).toBeInViewport({ ratio: 1 });
  expect(await positions()).toEqual(initial);
});

test("bulk replacement preserves shared links and handles an outdated selection", async ({
  page,
  context,
}) => {
  const root = "/api/v1/documents";
  const ids = [DOCUMENT, VERSION];
  const make = (id: string, i: number) => ({
    document_id: id,
    document_version_id: i ? FIRST : SECOND,
    title: "Report " + i,
    language: "en",
    document_type: "earnings_brief",
    media_type: "text/plain",
    byte_size: 42,
    created_at: CREATED_AT,
    captured_at: CREATED_AT,
    processing: null,
    original_url:
      root + "/" + id + "/versions/" + (i ? FIRST : SECOND) + "/original",
    companies: i ? [initialCompany, created] : [initialCompany],
    company_revision: i + 1,
  });
  const rows = ids.map(make);
  let writes = 0;
  await context.route("**/api/v1/**", (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path.endsWith("/models"))
      return route.fulfill({
        json: {
          provider_enabled: false,
          generation_models: [],
          support_models: [],
        },
      });
    if (path.endsWith("/companies/search"))
      return route.fulfill({
        json: { items: [issuer, otherIssuer], total: 2 },
      });
    if (path === "/api/v1/companies")
      return route.fulfill({
        json: { items: [initialCompany], next_cursor: null },
      });
    if (path === root + "/companies") {
      expect(req.method()).toBe("PUT");
      const body = req.postDataJSON();
      expect(body.targets).toEqual(
        rows.map((d) => ({
          document_id: d.document_id,
          expected_document_version_id: d.document_version_id,
          expected_revision: d.company_revision,
        })),
      );
      writes++;
      if (writes === 1) {
        expect(body.remove_company_ids).toEqual([FIRST]);
        expect(body.sec_groups).toEqual([savedGroup]);
        for (const row of rows) {
          row.companies = [created];
          row.company_revision++;
        }
        return route.fulfill({ json: { changed: 2 } });
      }
      expect(body.remove_company_ids).toEqual([SECOND]);
      expect(body.company_ids).toEqual([FIRST]);
      expect(body.sec_groups).toBeUndefined();
      return route.fulfill({
        status: 409,
        json: { error: { code: "CONFLICT", message: "Changed" } },
      });
    }
    return route.fulfill({ json: { items: rows, next_cursor: null } });
  });
  await page.goto("/");
  const edit = page.getByRole("button", {
    name: "Edit companies for selected documents",
  });
  await expect(edit).toBeDisabled();
  await page
    .getByRole("checkbox", { name: "Select group: Northstar Grid" })
    .check();
  await edit.click();
  const dialog = page.getByRole("dialog", { name: "Edit companies" });
  await expect(dialog.getByLabel("New company name")).toBeHidden();
  await expect(dialog.getByText("1 of 2", { exact: true })).toBeVisible();
  await expect(dialog.getByText("2 of 2", { exact: true })).toBeVisible();
  const removeOld = dialog.getByRole("button", {
    name: "Remove Northstar Grid",
  });
  await removeOld.click();
  await expect(
    dialog.getByText(/1 of 2 documents would have no company/),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Save changes" }),
  ).toBeDisabled();
  await dialog.getByRole("button", { name: "Undo removals" }).click();
  await removeOld.click();
  await dialog.getByLabel("SEC company name or ticker").fill("Green");
  await dialog.getByRole("button", { name: "Search SEC" }).click();
  await dialog.getByRole("button", { name: /Green Sky/ }).click();
  await expect(
    dialog.getByRole("button", { name: "Save changes" }),
  ).toBeEnabled();
  await dialog.getByRole("button", { name: "Remove Green Sky" }).click();
  await dialog.getByLabel("SEC company name or ticker").fill("Blue");
  await dialog.getByRole("button", { name: "Search SEC" }).click();
  await dialog.getByRole("button", { name: /Blue Ridge Inc/ }).click();
  await expect(dialog.getByText("Documents in this edit · 2")).toBeVisible();
  expect(writes).toBe(0);
  await dialog.getByRole("button", { name: "Save changes" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("Documents updated: 2")).toBeVisible();
  await expect(
    page.getByRole("checkbox", { name: "Select group: Northstar Grid" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("checkbox", { name: "Select group: Blue Ridge (BLRG)" }),
  ).toBeChecked();
  await edit.click();
  await dialog.getByRole("button", { name: "Remove Blue Ridge" }).click();
  await expect(
    dialog.getByRole("button", { name: "Save changes" }),
  ).toBeDisabled();
  await dialog.getByText("Find or create a local company").click();
  await dialog.getByLabel("Search companies").fill("Northstar");
  await dialog.getByRole("button", { name: "Search", exact: true }).click();
  await dialog.getByRole("button", { name: "Select Northstar Grid" }).click();
  await dialog.getByRole("button", { name: "Save changes" }).click();
  await expect(dialog.getByRole("alert")).toContainText("No documents changed");
  await expect(
    dialog.getByRole("button", { name: "Save changes" }),
  ).toBeDisabled();
  expect(writes).toBe(2);
});
