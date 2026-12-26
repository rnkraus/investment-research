import { defineConfig, devices } from "@playwright/test";
import { join } from "node:path";

// Playwright clears outputDir on startup. A second CLI run must never remove
// a live trace from the first one. Workers share their runner's directory.
const runnerId =
  process.env.TEST_WORKER_INDEX === undefined ? process.pid : process.ppid;
const run = `run-${runnerId}`;

// Keep --last-failed usable across invocations with different output paths.
process.env.PLAYWRIGHT_LAST_RUN_OUTPUT_FILE ??= join(
  import.meta.dirname,
  "test-results",
  ".last-run.json",
);

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 120_000,
  expect: {
    timeout: 15_000,
  },
  outputDir: `test-results/${run}`,
  reporter: process.env.CI
    ? [
        ["line"],
        ["html", { open: "never", outputFolder: `playwright-report/${run}` }],
      ]
    : "line",
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3000",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    video: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
