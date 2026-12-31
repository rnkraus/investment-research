import { createHash } from "node:crypto";
import { expect, test } from "@playwright/test";

test("pasted citation highlights only the second Unicode occurrence and rejects stale text", async ({
  page,
}) => {
  const span = "10000000-0000-4000-8000-000000000001";
  const doc = "10000000-0000-4000-8000-000000000002";
  const version = "10000000-0000-4000-8000-000000000003";
  const exact = "📈 Revenue rose 12%.";
  const prefix = exact + "\n\n";
  const path = "/sources/" + span;
  let original = prefix + exact;
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/v1/evidence-spans/" + span, (route) =>
    route.fulfill({
      json: {
        evidence_span_id: span,
        document_id: doc,
        document_version_id: version,
        document_title: "Synthetic release",
        exact_text: exact,
        start_character: 0,
        end_character: Array.from(exact).length,
        text_sha256: createHash("sha256").update(exact).digest("hex"),
        viewer_url: path,
        locator: {
          kind: "TEXT_PASSAGE",
          start_character: Array.from(prefix).length,
          end_character: Array.from(prefix + exact).length,
        },
      },
    }),
  );
  await page.route(
    `**/api/v1/documents/${doc}/versions/${version}/original`,
    (route) =>
      route.fulfill({
        contentType: "text/plain; charset=utf-8",
        body: original,
      }),
  );
  await page.goto(path);
  const mark = page.getByTestId("source-highlight");
  await expect(mark).toHaveText(exact);
  expect(await mark.evaluate((node) => node.previousSibling?.textContent)).toBe(
    prefix,
  );
  original = prefix + exact.replace("12%", "21%");
  await page.reload();
  await expect(
    page.getByText(/This source could not be verified/),
  ).toBeVisible();
  await expect(mark).toHaveCount(0);
});
