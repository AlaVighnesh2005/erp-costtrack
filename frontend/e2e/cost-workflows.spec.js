const { test, expect } = require("@playwright/test");
const { chooseProject } = require("./project-picker.cjs");
const { oracleWriteHeaders: headers } = require("./oracle-session.cjs");

async function login(page, user) {
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill(user);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.locator('button[type="submit"]').click();
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();
}

for (const kind of ["labor", "equipment", "material"]) {
  test(`${kind}: repeated Load from plan clicks fetch once and preserve the loaded rows`, async ({ page }) => {
    await login(page, "qa.foreman");
    if (kind !== "labor") await page.goto(`/${kind}`);
    await chooseProject(page, `${kind}-entry-project-select`, "QA-PROJECT");
    await page.getByTestId(`${kind}-entry-task-select`).selectOption("1");
    await page.getByTestId(`${kind}-entry-crew-select`).selectOption(kind === "material" ? "__manual__" : "qa-crew");
    await page.getByTestId(`${kind}-entry-date-input`).fill("2026-11-25");

    const button = page.getByTestId(`${kind}-load-plan-btn`);
    await expect(button).toBeEnabled();
    const endpoint = kind === "material" ? "/api/plans/material-autofill" : "/api/plans/autofill";
    let requests = 0;
    await page.route(url => url.pathname === endpoint, async route => {
      requests += 1;
      await new Promise(resolve => setTimeout(resolve, 750));
      await route.continue();
    });
    const clickMany = () => button.evaluate(element => {
      for (let clicks = 0; clicks < 10; ++clicks) element.click();
    });
    await clickMany();
    await expect(button).toHaveText("Loading plan…");
    await expect(button).toBeDisabled();
    await expect(button).toHaveText("Plan loaded");
    await expect(button).toBeDisabled();
    await clickMany();
    expect(requests).toBe(1);

    const hoursOrQuantity = page.getByTestId(kind === "material" ? "material-line-0-qty-issued-input" : `${kind}-row-0-hours-REG`);
    await hoursOrQuantity.fill("3");
    await page.getByTestId("entry-refresh-btn").click();
    await expect(button).toBeEnabled();
    await expect(hoursOrQuantity).toHaveValue("3");
    await button.click();
    const dialog = page.getByRole("alertdialog");
    await dialog.getByRole("button", { name: "Keep my entries" }).click();
    await expect(hoursOrQuantity).toHaveValue("3");
    expect(requests).toBe(1);
    await clickMany();
    await expect(dialog).toHaveCount(1);
    await dialog.getByRole("button", { name: "Replace rows" }).click();
    await expect(button).toHaveText("Plan loaded");
    await expect(hoursOrQuantity).not.toHaveValue("3");
    expect(requests).toBe(2);
  });
}

test("entry choices follow project/task/crew/date; plan loading and quantity/reason rules remain usable", async ({ page }) => {
  test.setTimeout(300000);
  await login(page,"qa.foreman");
  await chooseProject(page, "labor-entry-project-select", "QA-PROJECT");
  await expect(page.getByTestId("labor-entry-task-select")).toBeEnabled();
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("__manual__");
  await page.getByTestId("labor-entry-date-input").fill("2026-11-15");
  await expect(page.getByTestId("labor-add-line-btn")).toBeEnabled();
  await expect(page.locator('#labor-res-list option')).toHaveCount(1);
  await expect(page.locator('#labor-res-list')).not.toContainText("99000002");
  await page.getByTestId("labor-entry-crew-select").selectOption("qa-crew");
  await expect(page.getByTestId("labor-load-plan-btn")).toBeEnabled();
  await page.getByTestId("labor-load-plan-btn").click();
  await expect(page.getByTestId("labor-row-0-resource-select")).toBeVisible();
  await expect(page.getByTestId("labor-row-0-hours-REG")).toHaveValue("8");
  await chooseProject(page, "labor-entry-project-select", "QA-SECOND");
  await expect(page.getByTestId("labor-row-0-resource-select")).toHaveCount(0);
  await expect(page.getByTestId("labor-entry-task-select")).toBeEnabled();
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("__manual__");
  await expect(page.getByTestId("labor-add-line-btn")).toBeEnabled();
  await expect(page.locator('#labor-res-list option')).toHaveCount(1);
  await expect(page.locator('#labor-res-list option')).toHaveAttribute("value", /99000002/);

  await page.goto("/equipment");
  await chooseProject(page, "equipment-entry-project-select", "QA-PROJECT");
  await expect(page.getByTestId("equipment-entry-task-select")).toBeEnabled();
  await page.getByTestId("equipment-entry-task-select").selectOption("1");
  await page.getByTestId("equipment-entry-crew-select").selectOption("__manual__");
  await expect(page.getByTestId("equipment-add-line-btn")).toBeEnabled();
  await page.getByTestId("equipment-add-line-btn").click();
  await page.getByTestId("equipment-row-0-resource-select").fill("DMP-031");
  await page.getByTestId("equipment-row-0-hours-DOWN").fill("1");
  await expect(page.getByTestId("equipment-submit-btn")).toBeDisabled();
  await page.getByTestId("equipment-row-0-reason-select").selectOption("BRK-HYD");
  await expect(page.getByTestId("special-approval-banner")).toBeVisible();
  await expect(page.getByTestId("equipment-submit-btn")).toBeEnabled();

  await page.goto("/material");
  await chooseProject(page, "material-entry-project-select", "QA-PROJECT");
  await expect(page.getByTestId("material-entry-task-select")).toBeEnabled();
  await page.getByTestId("material-entry-task-select").selectOption("1");
  await page.getByTestId("material-entry-crew-select").selectOption("__manual__");
  await expect(page.getByTestId("material-load-plan-btn")).toBeEnabled();
  await page.getByTestId("material-load-plan-btn").click();
  await expect(page.getByTestId("material-line-0-item-select")).toBeVisible();
  await page.getByTestId("material-line-0-qty-issued-input").fill("10");
  await page.getByTestId("material-line-0-qty-returned-input").fill("20");
  await expect(page.getByTestId("qty-overrun-banner")).toBeVisible();
  await expect(page.getByTestId("material-submit-btn")).toBeDisabled();
});

test("Business Unit equipment is usable for drafts, and setup links point to the correct scope", async({page})=>{
  test.setTimeout(300000);
  await login(page,"qa.admin");
  await page.goto("/equipment");
  await chooseProject(page, "equipment-entry-project-select", "QA-DRAFT");
  await page.getByTestId("equipment-entry-task-select").selectOption("1");
  await page.getByTestId("equipment-entry-crew-select").selectOption("__manual__");
  await page.getByTestId("equipment-entry-date-input").fill("2026-11-15");
  await expect(page.getByTestId("equipment-add-line-btn")).toBeEnabled();
  await expect(page.getByTestId("entry-project-availability")).toContainText("Project available");
  await expect(page.getByTestId("entry-oracle-readiness")).toContainText("QA Draft Business Unit");
  await expect(page.locator('#equipment-res-list option')).toHaveCount(1);
  await expect(page.locator('#equipment-res-list option')).toHaveAttribute("value",/QA-ASSIGNED/);
  await page.getByTestId("equipment-add-line-btn").click();
  await page.getByTestId("equipment-row-0-resource-select").fill("QA-ASSIGNED");
  await expect(page.getByTestId("equipment-submit-btn")).toBeDisabled();
  const saved=page.waitForResponse(r=>r.url().endsWith('/api/transactions')&&r.request().method()==='POST');
  await page.getByTestId("equipment-save-draft-btn").click();
  const response=await saved;
  expect(response.status()).toBe(200);
  const tx=await response.json();
  expect(tx.status).toBe("draft");
  const bypass=await page.request.put(`/api/transactions/${tx.id}`,{headers:await headers(page),data:{
    type:"equipment",project_number:"QA-DRAFT",task_number:"1",date:"2026-11-15",action:"submit",lines:[{resource_number:"QA-ASSIGNED",hour_type:"REG",hours:1}]}});
  expect(bypass.status()).toBe(409);
  await page.screenshot({path:"../.local/qa/pi30010-draft-state.png",fullPage:true});
  const masterLink=await page.getByTestId("entry-equipment-master-link").getAttribute("href");
  await page.getByTestId("entry-oracle-setup-link").click();
  await expect(page.getByTestId("nonlabor-project-scope")).toContainText("QA-DRAFT");
  const setup=page.getByTestId("erp-nonlabor-setup");
  await expect(setup.locator('section').first().getByLabel("Business Unit")).toHaveValue("QA Draft Business Unit");
  await expect(setup.locator('section').first().getByLabel("Transaction source")).toHaveValue("");
  await page.goto(masterLink);
  await expect(page.getByTestId("master-resource-unit-scope")).toContainText("QA Draft Business Unit");
  await page.getByTestId("md-new-btn").click();
  await expect(page.getByTestId("md-field-business_unit_name")).toHaveValue("QA Draft Business Unit");
});

for (const kind of ["labor", "equipment", "material"]) {
  test(`${kind}: manual entry without crew, pricing/redaction, approval, queued push and reference`, async ({ browser }) => {
    const context = await browser.newContext();
    const page = await context.newPage();
    const exceptions = [];
    page.on("pageerror", error => exceptions.push(error.message));
    try {
      await login(page, "qa.foreman");
      await page.goto("/" + kind);
      await chooseProject(page, `${kind}-entry-project-select`, "QA-PROJECT");
      await page.getByTestId(`${kind}-entry-task-select`).selectOption("1");
      await page.getByTestId(`${kind}-entry-crew-select`).selectOption("__manual__");
      await page.getByTestId(`${kind}-entry-date-input`).fill("2026-11-14");
      if (kind === "material") {
        await page.getByTestId("material-add-line-btn").click();
        await page.getByTestId("material-line-0-item-select").fill("CEM-OPC53");
        await page.getByTestId("material-line-0-qty-issued-input").fill("120");
        await page.getByTestId("material-line-0-qty-returned-input").fill("4");
        await page.getByTestId("material-line-0-qty-wasted-input").fill("0");
      } else {
        await page.getByTestId(`${kind}-add-line-btn`).click();
        await page.getByTestId(`${kind}-row-0-resource-select`).fill(kind === "labor" ? "99000001" : "DMP-031");
        await page.getByTestId(`${kind}-row-0-hours-REG`).fill(kind === "labor" ? "8" : "6");
        await expect(page.getByTestId(`${kind}-entry-crew-select`)).toHaveValue("__manual__");
      }
      const saveResponse = page.waitForResponse(r => r.url().endsWith("/api/transactions") && r.request().method() === "POST");
      await page.getByTestId(`${kind}-save-draft-btn`).click();
      const saved = await saveResponse;
      expect(saved.status()).toBe(200);
      const draft = await saved.json();
      expect(draft.status).toBe("draft");
      expect(draft.totals.cost).toBeUndefined();
      expect(draft.lines[0].cost).toBeUndefined();
      const submitted = page.waitForResponse(r => r.url().endsWith(`/api/transactions/${draft.id}`) && r.request().method() === "PUT");
      await page.getByTestId(`${kind}-submit-btn`).click();
      const submission = await submitted;
      expect(submission.status()).toBe(200);
      expect((await submission.json()).status).toBe("pending_step1");
      const denied = await page.request.post(`/api/transactions/${draft.id}/approve`, { headers: await headers(page), data: {} });
      expect(denied.status()).toBe(403);

      const adminContext = await browser.newContext();
      const admin = await adminContext.newPage();
      try {
        await login(admin, "qa.admin");
        const auth = await headers(admin);
        for (let step = 0; step < 2; step += 1) {
          const response = await admin.request.post(`/api/transactions/${draft.id}/approve`, { headers: auth, data: { comment: "QA browser validation" } });
          expect(response.status()).toBe(200);
        }
        const detail = await admin.request.get(`/api/transactions/${draft.id}`, { headers: auth });
        const tx = await detail.json();
        expect(tx.status).toBe("approved");
        expect(tx.totals.cost).toBe(kind === "labor" ? 288 : kind === "equipment" ? 510 : 1102);
        const selected = tx.cost_transactions.filter(cost => cost.kind === "project_cost");
        expect(selected.length).toBeGreaterThan(0);
        const push = await admin.request.post("/api/erp/push", { headers: auth, data: { cost_ids: selected.map(cost => cost.id) } });
        expect(push.status()).toBe(202);
        await admin.goto("/erp");
        await expect(admin.getByTestId(`erp-oracle-reference-${selected[0].ref}`)).toContainText("990000000000001");
        expect(admin.url()).toContain("/erp");
        const alive = await admin.request.get("/api/me", { headers: auth });
        expect(alive.status()).toBe(200);
      } finally { await adminContext.close(); }
      expect(exceptions).toEqual([]);
    } finally { await context.close(); }
  });
}
