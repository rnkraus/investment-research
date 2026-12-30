import type { Page } from "@playwright/test";

/** Draw a synthetic page and return its image with the measured text of `#passage`. */
export async function drawPage(page: Page, number: number, content: string) {
  await page.setViewportSize({ width: 800, height: 1100 });
  await page.setContent(
    `<body style="margin:0;padding:60px;background:#fff;color:#111;font:18px/1.8 serif">${content}</body>`,
  );
  const box = (await page.locator("#passage").boundingBox())!;
  const image = await page.screenshot();
  return {
    page: number,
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
