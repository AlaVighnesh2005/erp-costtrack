const { test, expect } = require("@playwright/test");
const { chooseProject } = require("./project-picker.cjs");
const { oracleWriteHeaders: headers } = require("./oracle-session.cjs");
const { readFile } = require("node:fs/promises");

const WORK_DATE = "2026-11-18";
const FINAL_COST_REFERENCE = "9007199254740993123";

async function login(page, username) {
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.locator('button[type="submit"]').click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
}

async function chooseScope(page, kind, project = "QA-PROJECT") {
  await page.goto("/" + kind);
  await chooseProject(page, `${kind}-entry-project-select`, project);
  await expect(page.getByTestId(`${kind}-entry-task-select`)).toBeEnabled();
  await page.getByTestId(`${kind}-entry-task-select`).selectOption("1");
  await page.getByTestId(`${kind}-entry-crew-select`).selectOption("__manual__");
  await page.getByTestId(`${kind}-entry-date-input`).fill(WORK_DATE);
  await expect(page.getByTestId(`${kind}-add-line-btn`)).toBeEnabled();
}

function transactionResponse(page, method, id = null) {
  const path = id ? `/api/transactions/${id}` : "/api/transactions";
  return page.waitForResponse(response => new URL(response.url()).pathname === path
    && response.request().method() === method);
}

function recentRow(page, reference) {
  return page.getByTestId("recent-entries-table").locator("tbody tr")
    .filter({ has: page.getByText(reference, { exact: true }) });
}

async function adminSession(browser) {
  const context = await browser.newContext({ baseURL: test.info().project.use.baseURL });
  const page = await context.newPage();
  await login(page, "qa.admin");
  return { context, page, auth: await headers(page) };
}

async function approve(page, auth, id) {
  for (let step = 0; step < 2; step += 1) {
    const response = await page.request.post(`/api/transactions/${id}/approve`, {
      headers: auth, data: { comment: "Functional regression: verify approval and Oracle delivery separately" },
    });
    expect(response.status()).toBe(200);
  }
}

async function fixtureCounts(page, auth) {
  const response = await page.request.get("/api/qa/oracle-fixture", { headers: auth });
  expect(response.status()).toBe(200);
  return response.json();
}

test("a Foreman can find catalog materials without seeing their unit cost", async ({ page }) => {
  await login(page, "qa.foreman");
  const auth = await headers(page);
  const catalog = await page.request.get("/api/md/items", { headers: auth });
  expect(catalog.ok()).toBe(true);
  const cement = (await catalog.json()).rows.find((row) => row.number === "CEM-OPC53");
  expect(cement).toBeDefined();
  expect(cement).not.toHaveProperty("unit_cost");
  await page.goto("/master/items");
  await expect(page.getByTestId("md-row-CEM-OPC53")).toBeVisible();
  await expect(page.getByRole("columnheader", { name: /unit cost/i })).toHaveCount(0);
  await page.getByTestId("md-row-CEM-OPC53").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("dialog").getByText("Unit cost", { exact: false })).toHaveCount(0);
});

test("Reports exports its current filter even when a previous request finishes last", async ({ page }) => {
  await login(page, "qa.admin");
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route(/\/api\/transactions\?/, async (route) => {
    const type = new URL(route.request().url()).searchParams.get("type");
    if (type === "labor") await held;
    const ref = type === "material" ? "MAT-VISIBLE" : "LAB-STALE";
    await route.fulfill({ json: [{ id: ref, ref, type, status: "approved", project_number: "QA-PROJECT", task_number: "1",
      date: WORK_DATE, lines: [{ item_number: "CEM-OPC53", qty_consumed: 1 }], totals: { qty: 1, cost: 9.50 } }] });
  });
  try {
    await page.goto("/reports");
    const filter = page.getByTestId("reports-type-filter");
    const requested = page.waitForRequest((request) => new URL(request.url()).searchParams.get("type") === "labor");
    await filter.selectOption("labor");
    await requested;
    await expect(page.getByTestId("reports-export-csv-btn")).toBeDisabled();
    await filter.selectOption("material");
    await expect(page.getByTestId("report-row-MAT-VISIBLE")).toBeVisible();
    release();
    const waiting = page.waitForEvent("download");
    await page.getByTestId("reports-export-csv-btn").click();
    const download = await waiting;
    const csv = await readFile(await download.path(), "utf8");
    expect(csv).toContain("MAT-VISIBLE");
    expect(csv).not.toContain("LAB-STALE");
    await expect(page.getByTestId("report-row-LAB-STALE")).toHaveCount(0);
  } finally { release(); }
});

test("a full material return survives rejection, correction and approval without creating an Oracle cost", async ({ page, browser }) => {
  test.setTimeout(420000);
  await login(page, "qa.foreman");
  await chooseScope(page, "material");
  await page.getByTestId("material-add-line-btn").click();
  await page.getByTestId("material-line-0-item-select").fill("CEM-OPC53");
  await page.getByTestId("material-line-0-qty-issued-input").fill("6");
  await page.getByTestId("material-line-0-qty-returned-input").fill("6");
  await page.getByTestId("material-line-0-qty-wasted-input").fill("0");
  await expect(page.getByTestId("material-submit-btn")).toBeEnabled();
  const submitted = transactionResponse(page, "POST");
  await page.getByTestId("material-submit-btn").click();
  const submission = await submitted;
  expect(submission.status()).toBe(200);
  const entry = await submission.json();
  expect(entry.status).toBe("pending_step1");
  expect(entry.lines[0].qty_consumed).toBe(0);

  const admin = await adminSession(browser);
  try {
    const before = await fixtureCounts(admin.page, admin.auth);
    const rejected = await admin.page.request.post(`/api/transactions/${entry.id}/reject`, {
      headers: admin.auth, data: { reason: "Confirm all six bags were returned unused." },
    });
    expect(rejected.status()).toBe(200);
    await chooseScope(page, "material");
    const rejectedRow = recentRow(page, entry.ref);
    await expect(rejectedRow).toContainText("Changes requested");
    await expect(rejectedRow).toContainText("Confirm all six bags were returned unused.");
    await expect(rejectedRow).not.toContainText("Draft");
    await page.getByTestId(`recent-edit-btn-${entry.ref}`).click();
    await expect(page.getByTestId("material-line-0-qty-issued-input")).toHaveValue("6");
    await expect(page.getByTestId("material-line-0-qty-returned-input")).toHaveValue("6");
    await expect(page.getByTestId("material-submit-btn")).toBeEnabled();
    const resubmitted = transactionResponse(page, "PUT", entry.id);
    await page.getByTestId("material-submit-btn").click();
    expect((await resubmitted).status()).toBe(200);
    await approve(admin.page, admin.auth, entry.id);

    const response = await admin.page.request.get(`/api/transactions/${entry.id}`, { headers: admin.auth });
    expect(response.status()).toBe(200);
    const detail = await response.json();
    expect(detail.status).toBe("approved");
    expect(detail.lines[0].qty_issued).toBe(6);
    expect(detail.lines[0].qty_returned).toBe(6);
    expect(detail.totals.cost).toBe(0);
    expect(detail.cost_transactions).toHaveLength(1);
    expect(detail.cost_transactions[0]).toMatchObject({ kind: "return_to_store", status: "recorded" });
    expect(detail.cost_transactions[0].payload.ReturnedQuantity).toBe(6);
    expect(detail.cost_transactions.some(cost => cost.kind === "project_cost")).toBe(false);
    const after = await fixtureCounts(admin.page, admin.auth);
    expect(after.push_count).toBe(before.push_count);

    await chooseScope(page, "material");
    const approvedRow = recentRow(page, entry.ref);
    await expect(approvedRow).toContainText("Approved in CostBridge");
    await expect(approvedRow).toContainText("Recorded in CostBridge");
    await expect(approvedRow).not.toContainText("Draft");
    await expect(page.getByTestId(`recent-edit-btn-${entry.ref}`)).toHaveCount(0);
    await expect(approvedRow).not.toContainText("$");
  } finally { await admin.context.close(); }
});

test("checking a received labor cost finds its exact final Oracle reference without sending another cost", async ({ page, browser }) => {
  test.setTimeout(420000);
  await login(page, "qa.foreman");
  await chooseScope(page, "labor");
  await page.getByTestId("labor-add-line-btn").click();
  await page.getByTestId("labor-row-0-resource-select").fill("99000001");
  await page.getByTestId("labor-row-0-hours-REG").fill("1");
  await expect(page.getByTestId("labor-submit-btn")).toBeEnabled();
  const submitted = transactionResponse(page, "POST");
  await page.getByTestId("labor-submit-btn").click();
  const submission = await submitted;
  expect(submission.status()).toBe(200);
  const entry = await submission.json();

  const admin = await adminSession(browser);
  try {
    // Exercise the explicit check button deterministically. Automatic page checks
    // can otherwise import the line and remove its manual button before this
    // test clicks it, especially when earlier cases left other received costs.
    await admin.page.route("**/api/erp/reconcile", async route => {
      const body = route.request().postDataJSON();
      if (route.request().method() === "POST" && body?.force === false) {
        await route.fulfill({ status: 202, contentType: "application/json",
          body: JSON.stringify({ id: null, direction: "check", status: "success", count: 0 }) });
      } else await route.continue();
    });
    await approve(admin.page, admin.auth, entry.id);
    const response = await admin.page.request.get(`/api/transactions/${entry.id}`, { headers: admin.auth });
    expect(response.status()).toBe(200);
    const approved = await response.json();
    const costs = approved.cost_transactions.filter(cost => cost.kind === "project_cost");
    expect(costs).toHaveLength(1);
    const selected = costs[0];
    const push = await admin.page.request.post("/api/erp/push", {
      headers: admin.auth, data: { cost_ids: [selected.id] },
    });
    expect(push.status()).toBe(202);
    await admin.page.goto("/erp");
    await expect(admin.page.getByTestId(`erp-oracle-reference-${selected.ref}`)).toContainText("990000000000001");

    const stagedResponse = await admin.page.request.get(`/api/transactions/${entry.id}`, { headers: admin.auth });
    const staged = await stagedResponse.json();
    expect(staged.status).toBe("approved");
    expect(staged.oracle_status).toBe("received");
    const stagedCost = staged.cost_transactions.find(cost => cost.id === selected.id);
    const before = await fixtureCounts(admin.page, admin.auth);
    await chooseScope(page, "labor");
    await expect(recentRow(page, entry.ref)).toContainText("Received by Oracle · awaiting processing");
    await expect(recentRow(page, entry.ref)).not.toContainText("Available in Oracle Project Costs");

    const ready = await admin.page.request.post("/api/qa/oracle-fixture/import-ready", {
      headers: admin.auth, data: { references: [selected.payload.OriginalTransactionReference] },
    });
    expect(ready.status()).toBe(200);
    const checked = admin.page.waitForResponse(result => new URL(result.url()).pathname === "/api/erp/reconcile"
      && result.request().method() === "POST" && result.request().postDataJSON()?.force === true);
    await admin.page.getByTestId(`erp-check-${selected.ref}`).click();
    const check = await checked;
    expect(check.status()).toBe(202);
    const checkBody = check.request().postDataJSON();
    expect(checkBody.cost_ids).toEqual([selected.id]);
    await expect(admin.page.getByTestId(`erp-final-reference-${selected.ref}`)).toContainText(FINAL_COST_REFERENCE);

    const importedResponse = await admin.page.request.get(`/api/transactions/${entry.id}`, { headers: admin.auth });
    expect(importedResponse.status()).toBe(200);
    const imported = await importedResponse.json();
    expect(imported.status).toBe("posted");
    expect(imported.oracle_status).toBe("imported");
    expect(imported.oracle_final_reference).toBe(FINAL_COST_REFERENCE);
    const finalCost = imported.cost_transactions.find(cost => cost.id === selected.id);
    expect(finalCost.status).toBe("imported");
    expect(finalCost.oracle_unprocessed_reference).toBe("990000000000001");
    expect(finalCost.attempts).toBe(stagedCost.attempts);
    expect(finalCost.batch_id).toBe(stagedCost.batch_id);
    const after = await fixtureCounts(admin.page, admin.auth);
    expect(after.push_count).toBe(before.push_count);
    expect(after.check_count).toBeGreaterThan(before.check_count);
    await expect(admin.page.getByTestId(`erp-oracle-reference-${selected.ref}`)).toContainText("990000000000001");
    await admin.page.getByTestId(`erp-payload-btn-${selected.ref}`).click();
    const details = admin.page.getByRole("table", { name: "Cost details sent and returned" });
    await expect(details.getByRole("columnheader", { name: "Oracle response" })).toBeVisible();
    await expect(details.getByRole("row", { name: /Worker number/ })).toContainText("99000001");
    await expect(details.getByRole("row", { name: /Expenditure date/ })).toContainText(selected.payload.ExpenditureItemDate);

    await chooseScope(page, "labor");
    const importedRow = recentRow(page, entry.ref);
    await expect(importedRow).toContainText("Approved in CostBridge");
    await expect(importedRow).toContainText("Available in Oracle Project Costs");
    await expect(importedRow).toContainText(FINAL_COST_REFERENCE);
    await expect(importedRow).not.toContainText("$");
  } finally { await admin.context.close(); }
});

test("field equipment users get Business Unit setup guidance and can save a draft", async ({ page }) => {
  test.setTimeout(300000);
  await login(page, "qa.foreman");
  await chooseScope(page, "equipment", "QA-DRAFT");
  const guidance = page.getByTestId("entry-oracle-readiness");
  await expect(guidance).toContainText("A Cost Controller needs to link each equipment record");
  await expect(guidance).toContainText("Projects in this Business Unit share those links.");
  await expect(guidance).not.toContainText("resource mappings saved");
  await expect(page.getByTestId("entry-oracle-setup-link")).toHaveCount(0);
  await expect(page.getByTestId("entry-equipment-master-link")).toHaveCount(0);
  await page.getByTestId("equipment-add-line-btn").click();
  await page.getByTestId("equipment-row-0-resource-select").fill("QA-ASSIGNED");
  await page.getByTestId("equipment-row-0-hours-REG").fill("1");
  await expect(page.getByTestId("equipment-save-draft-btn")).toBeEnabled();
  await expect(page.getByTestId("equipment-submit-btn")).toBeDisabled();
  const saved = transactionResponse(page, "POST");
  await page.getByTestId("equipment-save-draft-btn").click();
  const response = await saved;
  expect(response.status()).toBe(200);
  const draft = await response.json();
  expect(draft.status).toBe("draft");
  expect(draft.lines[0].resource_number).toBe("QA-ASSIGNED");
  expect(draft.lines[0].hours).toBe(1);
  expect(draft.totals.cost).toBeUndefined();
  await expect(recentRow(page, draft.ref)).toContainText("Draft");
});
