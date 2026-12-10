const { expect } = require("@playwright/test");

async function oracleWriteHeaders(page) {
  const response = await page.request.get("/api/me");
  expect(response.ok()).toBe(true);
  const { csrf_token: csrf } = await response.json();
  expect(csrf).toBeTruthy();
  return { "X-CSRF-Token": csrf };
}

module.exports = { oracleWriteHeaders };
