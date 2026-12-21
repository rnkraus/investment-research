import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:53101";

export default defineConfig({
  testDir: "./e2e-dev",
  outputDir: "../tmp/playwright-dev-boundary",
  workers: 1,
  timeout: 60_000,
  use: { baseURL },
  webServer: {
    command: "pnpm dev --port 53101",
    url: baseURL,
    reuseExistingServer: false,
    timeout: 120_000,
    env: {
      INVESTMENT_RESEARCH_RUNTIME_LOCATION: "host",
      INVESTMENT_RESEARCH_WEB_PORT: "53101",
      INVESTMENT_RESEARCH_API_ORIGIN: "http://127.0.0.1:53102",
      NEXT_TELEMETRY_DISABLED: "1",
    },
  },
});
