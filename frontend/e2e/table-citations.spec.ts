import { expect, type Page, test } from "@playwright/test";
import { startIncognito } from "./incognito";
import { drawPage } from "./page-image";

const id = (n: number) =>
  `10000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const [request, statement, doc, version, run] = [1, 2, 3, 4, 5].map(id);
const answer =
  "Net revenue was $120 million in the three months ended March 31, 2031.";

/** The table starts at the end of page 2. Its rows follow on page 3. */
const row = {
  span: id(10),
  page: 3,
  text: "Net revenue 120 115",
  ordinal: 6,
  draw: `<p><span id="passage">Net revenue 120 115</span></p>
    <p>Operating expenses 80 79</p>`,
};
const heading = {
  span: id(11),
  page: 2,
  text: "(in millions) Three months ended March 31, 2031 2030",
  ordinal: 5,
  draw: `${"<p>Neutral filler text without any figures.</p>".repeat(14)}
    <p><span id="passage">(in millions) Three months ended March 31, 2031 2030</span></p>`,
};
const sources = [row, heading];
const title = "Synthetic quarterly report";

type PageImage = Awaited<ReturnType<typeof drawPage>>;

/** Answer with a table value that cites its row and the heading one page earlier. */
async function mockAnswer(page: Page, images: readonly PageImage[] = []) {
  const stream = { schema_version: "1.0", research_request_id: request };
  const events = [
    {
      ...stream,
      event: "answer.statement",
      statement_id: statement,
      order: 0,
      text: answer,
    },
    ...sources.map(({ span }, index) => ({
      ...stream,
      event: "answer.citation",
      statement_id: statement,
      evidence_span_id: span,
      display_order: index,
      relationship: "SUPPORTS",
      retrieval_rank: 2 - index,
    })),
    { ...stream, event: "answer.completed", coverage: "COMPLETE" },
  ];
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/v1/documents?*", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await page.route("**/api/v1/research-requests/models", (route) =>
    route.fulfill({
      json: {
        provider_enabled: true,
        generation_models: ["gpt-6-luna"],
        support_models: ["gpt-6-luna"],
      },
    }),
  );
  await page.route("**/api/v1/research-requests", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: events
        .map(
          (each) => `event: ${each.event}\ndata: ${JSON.stringify(each)}\n\n`,
        )
        .join(""),
    }),
  );
  for (const [index, source] of sources.entries()) {
    const path = `**/api/v1/evidence-spans/${source.span}`;
    await page.route(path, (route) =>
      route.fulfill({
        json: {
          evidence_span_id: source.span,
          document_id: doc,
          document_version_id: version,
          document_title: title,
          exact_text: source.text,
          start_character: 0,
          end_character: source.text.length,
          text_sha256: "a".repeat(64),
          viewer_url: `/sources/${source.span}`,
          locator: { kind: "PDF_PAGE", page: source.page },
          // Both blocks touch each other. Only the page separates them.
          adjacency: {
            processing_run_id: run,
            block_ordinal: source.ordinal,
            starts_block: true,
            ends_block: true,
            following_whitespace: "",
          },
        },
      }),
    );
    await page.route(`${path}/page-view`, (route) =>
      route.fulfill({
        json: {
          evidence_span_id: source.span,
          state: images[index] ? "READY" : "UNAVAILABLE",
          image: images[index] ?? null,
        },
      }),
    );
  }
  await page.route(
    `**/api/v1/documents/${doc}/versions/${version}/original`,
    (route) =>
      route.fulfill({ contentType: "application/pdf", body: "%PDF-1.7" }),
  );
}

async function ask(page: Page) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await startIncognito(page);
  await page.getByLabel("Research question").fill("What was the net revenue?");
  await page
    .getByRole("button", { name: "Ask the archive", exact: true })
    .click();
  await expect(page.getByText(answer, { exact: true })).toBeVisible();
}

const link = (page: Page, number: number) =>
  page.getByRole("link", {
    name: `Open original source: ${title} · Page ${number}`,
  });

for (const marked of [false, true]) {
  test(`a table value opens its row and the heading on the earlier page ${marked ? "with marks" : "in the original PDF"}`, async ({
    page,
  }) => {
    const images: PageImage[] = [];
    if (marked)
      for (const source of sources)
        images.push(await drawPage(page, source.page, source.draw));
    await mockAnswer(page, images);
    await ask(page);
    await expect(page.getByText("2 source passages")).toBeVisible();

    const preview = page.getByRole("complementary", { name: "Source preview" });
    for (const [index, source] of sources.entries()) {
      await page
        .getByRole("button", { name: `Show citation ${index + 1}` })
        .click();
      await expect(
        page
          .locator(`[id="citation-${statement}-${source.span}"]`)
          .locator("blockquote"),
      ).toHaveText(source.text);

      await link(page, source.page).click();
      const pdf = preview.locator("iframe");
      await expect(pdf).toHaveAttribute(
        "src",
        new RegExp(`^blob:.*#page=${source.page}&view=FitH&navpanes=0$`),
      );
      const picture = preview.getByRole("img", {
        name: `Physical PDF page ${source.page} with the cited passage marked`,
      });
      const mark = preview.getByTestId("page-mark");
      if (marked) {
        await expect(mark).toHaveCount(1);
        await expect(mark).toBeInViewport({ ratio: 1 });
        await expect(pdf).toBeHidden();
        const [outer, inner] = [
          (await picture.boundingBox())!,
          (await mark.boundingBox())!,
        ];
        const [region] = images[index].regions;
        expect((inner.x - outer.x) / outer.width).toBeCloseTo(region.left, 2);
        expect((inner.y - outer.y) / outer.height).toBeCloseTo(region.top, 2);
      } else {
        await expect(pdf).toBeVisible();
        await expect(mark).toHaveCount(0);
      }
      await page.keyboard.press("Escape");
      await expect(preview).toBeHidden();
    }

    for (const source of sources) {
      await page.goto(`/sources/${source.span}`);
      await expect(page.locator("blockquote")).toHaveText(source.text);
      await expect(page.locator("[data-pdf-page]")).toHaveText(
        `Physical PDF page ${source.page}`,
      );
    }
  });
}

test("a missing heading is named while the row stays open", async ({
  page,
}) => {
  await mockAnswer(page);
  // Deleted, outdated and foreign sources all get this response.
  await page.route(`**/api/v1/evidence-spans/${heading.span}`, (route) =>
    route.fulfill({ status: 404 }),
  );
  await ask(page);
  await expect(
    page.getByText("This source could not be loaded.", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Show citation 2" }),
  ).toBeDisabled();
  await expect(link(page, heading.page)).toHaveCount(0);
  await expect(link(page, row.page)).toBeVisible();

  await page.goto(`/sources/${heading.span}`);
  await expect(
    page.getByText(/This source could not be verified/),
  ).toBeVisible();
  await expect(page.locator("iframe")).toHaveCount(0);
});
