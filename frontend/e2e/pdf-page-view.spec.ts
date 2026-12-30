import { expect, type Page, test } from "@playwright/test";

const span = "10000000-0000-4000-8000-000000000001";
const doc = "10000000-0000-4000-8000-000000000002";
const version = "10000000-0000-4000-8000-000000000003";
const exact = "Revenue rose 12% to $184.2 million.";

/** Draw a synthetic page and return its image with the measured passage. */
async function drawPage(page: Page) {
  await page.setViewportSize({ width: 800, height: 1100 });
  await page.setContent(
    `<body style="margin:0;padding:60px;background:#fff;color:#111;font:18px/1.8 serif">
      <h1>Synthetic quarterly release</h1>
      ${"<p>Neutral filler text without any figures.</p>".repeat(12)}
      <p><span id="passage">${exact}</span> Margins were stable.</p>
      ${"<p>More neutral filler text.</p>".repeat(3)}</body>`,
  );
  const box = (await page.locator("#passage").boundingBox())!;
  const image = await page.screenshot();
  return {
    page: 2,
    width: 800,
    height: 1100,
    passage: "LOCATED",
    regions: [
      {
        left: box.x / 800,
        top: box.y / 1100,
        right: (box.x + box.width) / 800,
        bottom: (box.y + box.height) / 1100,
      },
    ],
    png_base64: image.toString("base64"),
  };
}

async function mockSource(page: Page, kind = "PDF_PAGE") {
  await page.route("**/api/**", (route) => route.abort());
  await page.route(`**/api/v1/evidence-spans/${span}`, (route) =>
    route.fulfill({
      json: {
        evidence_span_id: span,
        document_id: doc,
        document_version_id: version,
        document_title: "Synthetic release",
        exact_text: exact,
        start_character: 0,
        end_character: exact.length,
        text_sha256: "a".repeat(64),
        viewer_url: `/sources/${span}`,
        locator: { kind, page: 2 },
      },
    }),
  );
  await page.route(
    `**/api/v1/documents/${doc}/versions/${version}/original`,
    (route) =>
      route.fulfill({ contentType: "application/pdf", body: "%PDF-1.7" }),
  );
}

test("a marked page replaces the PDF once it is ready and can be switched back", async ({
  page,
}) => {
  const image = await drawPage(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await mockSource(page);
  let ready = false;
  await page.route(
    `**/api/v1/evidence-spans/${span}/page-view`,
    async (route) => {
      expect(route.request().method()).toBe("POST");
      await route.fulfill({
        json: {
          evidence_span_id: span,
          state: ready ? "READY" : "PENDING",
          image: ready ? image : null,
        },
      });
    },
  );
  await page.goto(`/sources/${span}`);

  const pdf = page.locator("iframe");
  await expect(pdf).toBeVisible();
  await expect(pdf).toHaveAttribute(
    "src",
    /^blob:.*#page=2&view=FitH&navpanes=0$/,
  );
  await expect(page.getByTestId("page-mark")).toHaveCount(0);
  ready = true;

  const marked = page.getByRole("region", { name: /Marked page/ });
  await expect(marked).toBeVisible();
  await expect(pdf).toBeHidden();
  const picture = marked.getByRole("img", {
    name: "Physical PDF page 2 with the cited passage marked",
  });
  const mark = page.getByTestId("page-mark");
  await expect(mark).toHaveCount(1);
  await expect(mark).toBeInViewport({ ratio: 1 });
  const [outer, inner] = [
    (await picture.boundingBox())!,
    (await mark.boundingBox())!,
  ];
  const [region] = image.regions;
  expect((inner.x - outer.x) / outer.width).toBeCloseTo(region.left, 2);
  expect((inner.y - outer.y) / outer.height).toBeCloseTo(region.top, 2);
  expect(inner.width / outer.width).toBeCloseTo(region.right - region.left, 2);
  await expect(page.locator("blockquote")).toHaveText(exact);

  await page.getByRole("button", { name: "Show original PDF" }).click();
  await expect(pdf).toBeVisible();
  await expect(marked).toBeHidden();
  await page.getByRole("button", { name: "Show marked page" }).press("Enter");
  await expect(marked).toBeVisible();
});

for (const [name, response] of [
  ["disabled", { json: { evidence_span_id: span, state: "UNAVAILABLE" } }],
  ["failed", { status: 500, json: {} }],
  [
    "another citation",
    { json: { evidence_span_id: doc, state: "UNAVAILABLE" } },
  ],
] as const) {
  test(`the original PDF stays when the page view is ${name}`, async ({
    page,
  }) => {
    await mockSource(page);
    await page.route(`**/api/v1/evidence-spans/${span}/page-view`, (route) =>
      route.fulfill(response),
    );
    const requested = page.waitForResponse("**/page-view");
    await page.goto(`/sources/${span}`);
    await requested;
    await expect(page.locator("iframe")).toBeVisible();
    await expect(page.getByRole("button", { name: /marked page/ })).toHaveCount(
      0,
    );
    await expect(
      page.getByText(/This source could not be verified/),
    ).toHaveCount(0);
  });
}

for (const state of ["READY", "UNAVAILABLE"] as const) {
  test(`a citation read from an image keeps its label when the page view is ${state}`, async ({
    page,
  }) => {
    const image = await drawPage(page);
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockSource(page, "PDF_IMAGE_REGION");
    await page.route(`**/api/v1/evidence-spans/${span}/page-view`, (route) =>
      route.fulfill({
        json: {
          evidence_span_id: span,
          state,
          image: state === "READY" ? image : null,
        },
      }),
    );
    const requested = page.waitForResponse("**/page-view");
    await page.goto(`/sources/${span}`);
    await requested;

    await expect(page.getByText("Read from image.")).toBeVisible();
    await expect(page.getByText(/so it can be wrong/)).toBeVisible();
    await expect(page.locator("blockquote")).toHaveText(exact);
    const ready = state === "READY";
    await expect(page.getByTestId("page-mark")).toHaveCount(ready ? 1 : 0);
    await expect(page.locator("iframe")).toBeVisible({ visible: !ready });
    await expect(page.locator("iframe")).toHaveAttribute(
      "src",
      /^blob:.*#page=2&view=FitH&navpanes=0$/,
    );
  });
}
