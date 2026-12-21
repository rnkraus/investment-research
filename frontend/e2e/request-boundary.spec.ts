import { expect, test } from "@playwright/test";

test("browser writes require a marker before API validation", async ({
  page,
}) => {
  // Only the blank page is routed. Both POSTs traverse Next.js and FastAPI.
  await page.route("/boundary-fixture", (route) =>
    route.fulfill({ contentType: "text/html", body: "<title>Fixture</title>" }),
  );
  await page.goto("/boundary-fixture");
  for (const marked of [false, true]) {
    const result = await page.evaluate(async (withMarker) => {
      const headers = new Headers({ "content-type": "application/json" });
      if (withMarker) headers.set("x-research-request", "1");
      const response = await fetch("/api/v1/documents/text", {
        method: "POST",
        headers,
        // Intentionally invalid so even a failed guard cannot import anything.
        body: "{}",
      });
      return {
        status: response.status,
        code: (await response.json()).error.code,
      };
    }, marked);
    expect(result).toEqual({
      status: marked ? 422 : 403,
      code: "INVALID_REQUEST",
    });
  }
});

test("a form from another origin stops at the web boundary", async ({
  page,
  baseURL,
}) => {
  const target = new URL("/api/v1/documents", baseURL);
  const source = new URL("/form-fixture", target);
  source.port = target.port === "53103" ? "53104" : "53103";
  await page.route(source.href, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: '<form method="post" enctype="multipart/form-data"><button>Submit</button></form>',
    }),
  );
  await page.goto(source.href);
  await page.locator("form").evaluate((form, url) => {
    (form as HTMLFormElement).action = url;
  }, target.href);
  const pending = page.waitForResponse(
    (response) =>
      response.url() === target.href && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Submit" }).click();
  const response = await pending;
  expect(await response.request().headerValue("origin")).toBe(source.origin);
  expect(response.status()).toBe(403);
  expect(await response.text()).toBe("Forbidden");
});
