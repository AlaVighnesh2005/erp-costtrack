const { defineConfig } = require("@playwright/test");

module.exports = defineConfig({
  testDir: "./e2e", timeout: 180000, expect: { timeout: 60000 }, workers: 1,
  globalSetup: "./e2e/global-setup.cjs",
  reporter: [["list"], ["json", { outputFile: "../.local/qa/browser-results.json" }]],
  outputDir: "../.local/qa/browser-artifacts",
  use: { baseURL: "http://127.0.0.1:8101", browserName: "chromium",
    headless: true, viewport: { width: 1440, height: 1000 }, screenshot: "only-on-failure", trace: "off" },
});
