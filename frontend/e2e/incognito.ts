import { expect, type Page } from "@playwright/test";

export async function startIncognito(page: Page) {
  await page.getByRole("tab", { name: "Chats" }).click();
  await page
    .getByRole("tabpanel", { name: "Chats" })
    .getByRole("button", { name: "Start incognito chat" })
    .click();
  await page.getByRole("tab", { name: "Documents" }).click();
  await expect(
    page.getByRole("button", { name: "Leave incognito chat" }),
  ).toBeVisible();
}
