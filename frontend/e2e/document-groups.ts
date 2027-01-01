import { expect, type Page } from "@playwright/test";

export async function expandDocumentGroup(page: Page, name = "Other sources") {
  const list = page.getByTestId("documents-scroll");
  const group = list
    .locator("details")
    .filter({ has: page.locator("summary").getByTitle(name, { exact: true }) });
  const summary = group.locator("summary");
  await expect(summary).toBeVisible();
  if (!(await group.evaluate((element) => element.hasAttribute("open")))) {
    await summary.click();
  }
  await expect(group).toHaveAttribute("open", "");
}
