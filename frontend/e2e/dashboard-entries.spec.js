const { test, expect } = require("@playwright/test");
const { readFile } = require("node:fs/promises");
const { chooseProject } = require("./project-picker.cjs");

async function signIn(page, username) {
  await page.goto("/sign-in");
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
}

test("a foreman opens their pending work from the Dashboard without dollar amounts", async ({ page, browser }, info) => {
  await signIn(page, "qa.foreman");
  await page.goto("/labor?project_number=QA-PROJECT&task_number=1&crew_id=__manual__");
  await page.getByTestId("labor-entry-date-input").fill("2026-10-19");
  await page.getByTestId("labor-add-line-btn").click();
  await page.getByTestId("labor-row-0-resource-select").fill("99000001");
  await page.getByTestId("labor-row-0-hours-REG").fill("1");
  const submitted = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/transactions"
    && response.request().method() === "POST");
  await page.getByTestId("labor-submit-btn").click();
  const response = await submitted;
  expect(response.ok()).toBe(true);
  const entry = await response.json();

  await page.getByTestId("sidebar-nav-dashboard").click();
  await chooseProject(page, "dashboard-project-select", "QA-PROJECT");
  await expect(page.getByTestId("kpi-pending-cost")).toHaveText("1");
  await expect(page.getByRole("heading", { name: "Your entries by resource type" })).toBeVisible();
  await page.getByRole("link", { name: /Your pending approval/ }).press("Enter");

  const report = page.getByTestId("dashboard-entries");
  await expect(report.getByTestId("dashboard-entry-total")).toHaveText("1 entry");
  await expect(report.getByRole("columnheader", { name: "CostBridge cost" })).toHaveCount(0);
  await expect(report.getByRole("button", { name: "Needs my approval" })).toHaveCount(0);
  await report.getByRole("button", { name: `View ${entry.ref}` }).click();
  const detail = page.getByRole("dialog", { name: "Transaction detail" });
  await expect(detail.getByText(entry.ref, { exact: true })).toBeVisible();
  await expect(detail.getByRole("columnheader", { name: "Cost", exact: true })).toHaveCount(0);
  await detail.press("Escape");
  await report.getByRole("link", { name: "Back to Dashboard" }).click();
  await expect(page.getByTestId("dashboard-project-select")).toContainText("QA-PROJECT");

  const manager = await browser.newPage({ baseURL: info.project.use.baseURL });
  try {
    await signIn(manager, "qa.manager");
    await manager.goto("/?project_number=QA-PROJECT");
    await manager.getByRole("link", { name: /^Pending approval/ }).click();
    await manager.getByRole("button", { name: "Needs my approval" }).click();
    await expect(manager.getByRole("button", { name: `View ${entry.ref}` })).toBeVisible();
    await expect(manager.getByRole("link", { name: "Open Approvals" })).toBeVisible();
  } finally {
    await manager.close();
  }
});

test("budget drill-down restores the selected project and exports the selected material item", async ({ page }) => {
  await signIn(page, "qa.admin");
  await page.getByTestId("sidebar-nav-dashboard").click();
  await chooseProject(page, "dashboard-project-select", "PRJ-1042");
  const budgets = page.getByTestId("budget-vs-actual-table");
  await page.getByRole("button", { name: /Over budget lines/ }).click();
  await expect(budgets.getByRole("row").filter({ hasText: "MEP-WBS-7" })).toHaveCount(1);
  await expect(budgets.getByText("Civil-WBS-3", { exact: true })).toHaveCount(0);
  await budgets.getByRole("link", { name: "View entries for PRJ-1042, task MEP-WBS-7, labor" }).click();
  let report = page.getByTestId("dashboard-entries");
  await expect(report.getByRole("row").filter({ hasText: "410 hrs" })).toHaveCount(1);
  await report.getByRole("link", { name: "Back to Dashboard" }).click();

  await expect(page.getByTestId("dashboard-project-select")).toContainText("PRJ-1042");
  await expect(page.getByRole("button", { name: /Over budget lines/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Show all budget lines" }).click();
  await budgets.getByRole("link", { name: "View entries for PRJ-1042, task Civil-WBS-3, CEM-OPC53" }).click();
  report = page.getByTestId("dashboard-entries");
  await expect(report.getByRole("columnheader", { name: "Item cost" })).toBeVisible();
  const cement = report.getByRole("row").filter({ hasText: "3,220 BAG" });
  await expect(cement).toHaveCount(1);
  const download = page.waitForEvent("download");
  await report.getByRole("button", { name: "Export this page" }).click();
  const csv = await readFile(await (await download).path(), "utf8");
  expect(csv).toContain('"CEM-OPC53","3220","BAG"');
  expect(csv).not.toContain("REBAR-GR60-25MM");
  await cement.getByRole("button", { name: /^View / }).click();
  const detail = page.getByRole("dialog", { name: "Transaction detail" });
  const lines = detail.getByRole("table");
  await expect(lines.getByText("REBAR-GR60-25MM", { exact: true })).toBeVisible();
  await expect(lines.getByRole("row").filter({ hasText: "CEM-OPC53" })).toContainText("Budget item");
});
