import { defineConfig, devices } from "@playwright/test";
import path from "node:path";
const report = process.env.PAPERPILOT_E2E_REPORT || path.resolve("test-results");
export default defineConfig({
  testDir: "./tests",
  timeout: 30000,
  workers: 1,
  fullyParallel: false,
  outputDir: path.join(report, "browser-results"),
  reporter: [["list"], ["json", { outputFile: path.join(report, "frontend-playwright.json") }], ["junit", { outputFile: path.join(report, "frontend-playwright.xml") }]],
  use: { baseURL: "http://127.0.0.1:3100", channel: "msedge", trace: "retain-on-failure", screenshot: "only-on-failure", viewport: { width: 1440, height: 1000 } },
  projects: [{ name: "desktop" }, { name: "mobile", use: { ...devices["iPhone 13"], defaultBrowserType: "chromium", channel: "msedge" } }],
});
