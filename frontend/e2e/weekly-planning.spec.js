const { test, expect } = require("@playwright/test");
const { oracleWriteHeaders } = require("./oracle-session.cjs");
const { chooseProject } = require("./project-picker.cjs");

async function login(page, username) {
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-period-select")).toBeVisible();
}

test("weekly labor opens the calendar and submits two separately dated days from one review", async ({ page }) => {
  test.setTimeout(360000);
  await login(page, "qa.foreman");
  await expect(page.getByTestId("labor-entry-period-select")).toBeDisabled();
  await chooseProject(page, "labor-entry-project-select", "QA-PROJECT");
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("__manual__");
  await page.getByTestId("labor-entry-date-input").fill("2026-11-25");
  await page.getByTestId("labor-entry-period-select").selectOption("week");
  await expect(page.getByTestId("week-calendar-trigger")).toContainText(/23.*29/);
  await page.getByTestId("week-calendar-trigger").click();
  await expect(page.getByRole("grid")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("labor-week-task-select")).toHaveValue("1");
  await page.getByTestId("week-include-2026-11-26").check();
  await page.getByTestId("week-add-row").click();
  await page.getByTestId("week-resource-0").click();
  await page.getByTestId("week-resource-0-search").fill("99000001");
  await page.getByRole("option", { name: /99000001.*QA Worker/ }).click();
  await page.getByTestId("week-hours-REG-0").fill("8");
  await page.getByTestId("week-copy-rows").click();
  await page.getByTestId("week-open-2026-11-26").click();
  await expect(page.getByTestId("week-hours-REG-0")).toHaveValue("8");
  await page.getByTestId("week-hours-REG-0").fill("6");
  await expect(page.getByText("Submit this date", { exact: true })).toHaveCount(0);
  await page.getByTestId("week-review-button").click();
  await expect(page.getByTestId("week-review")).toContainText("14 hours");
  const submitted = page.waitForResponse(response =>
    new URL(response.url()).pathname === "/api/transactions/week" && response.request().method() === "POST");
  await page.getByTestId("week-submit").click();
  const response = await submitted;
  expect(response.ok()).toBe(true);
  const week = await response.json();
  expect(week.days.map(day => [day.date, day.lines[0].hours, day.status])).toEqual([
    ["2026-11-25", 8, "pending_step1"], ["2026-11-26", 6, "pending_step1"],
  ]);
});

test("a published shift is chosen explicitly when two plans cover the same date", async ({ page }) => {
  await login(page, "qa.admin");
  const headers = await oracleWriteHeaders(page);
  const project = "QA-PROJECT", date = "2026-10-06";
  const crew = await page.request.post("/api/crews", { headers, data: { project_number: project, name: "QA Shift Crew" } });
  expect(crew.ok()).toBe(true);
  const crew_id = (await crew.json()).id;
  for (const [shift, hours] of [["Day Shift (06:00-14:00)", 8], ["Night Shift (22:00-06:00)", 4]]) {
    const created = await page.request.post("/api/plans", { headers, data: { kind: "crew", project_number: project,
      task_number: "1", crew_id, start_date: date, end_date: date, shift,
      lines: [{ resource_type: "labor", resource_number: "99000001", hours: { REG: hours } }] } });
    expect(created.ok()).toBe(true);
    const published = await page.request.post(`/api/plans/${(await created.json()).id}/publish`, { headers });
    expect(published.ok()).toBe(true);
  }
  await page.goto(`/labor?project_number=${project}&task_number=1&crew_id=${crew_id}&date=${date}`);
  const shift = page.getByLabel("Published shift plan");
  const load = page.getByTestId("labor-load-plan-btn");
  await expect(shift).toBeVisible();
  await expect(load).toBeDisabled();
  await shift.selectOption({ label: `Day Shift (06:00-14:00) · ${date} to ${date}` });
  await load.click();
  await expect(page.getByTestId("labor-row-0-hours-REG")).toHaveValue("8");

  await page.getByTestId("labor-entry-period-select").selectOption("week");
  const weeklyShift = page.getByLabel("Published shift plan").filter({ visible: true });
  await weeklyShift.selectOption({ label: `Night Shift (22:00-06:00) · ${date} to ${date}` });
  await page.getByTestId("week-load-plan").click();
  await expect(page.getByTestId("week-hours-REG-0")).toHaveValue("4");
});

for (const [type, resource, field] of [["labor", /99000001.*QA Worker/, "hours-REG-0"],
  ["equipment", /DMP-031/, "hours-REG-0"], ["material", /CEM-OPC53/, "qty_issued-0"]]) {
  for (const period of ["week", "custom"]) {
    test(`${type} ${period} preserves an edited date when only the first date is submitted`, async ({ page }) => {
      await login(page, "qa.foreman");
      const first = period === "week" ? "2026-10-12" : "2026-10-14";
      const second = period === "week" ? "2026-10-13" : "2026-10-15";
      await page.goto(`/${type}?project_number=QA-PROJECT&task_number=1&crew_id=__manual__&date=${first}`);
      await page.getByTestId(`${type}-entry-period-select`).selectOption(period);
      if (period === "custom") await page.getByLabel("To date").fill(second);
      await page.getByTestId(`week-include-${second}`).check();
      await page.getByTestId("week-add-row").click();
      await page.getByTestId("week-resource-0").click();
      await page.getByRole("option", { name: resource }).click();
      await page.getByTestId(`week-${field}`).fill("2");
      await page.getByTestId("week-copy-rows").click();
      await page.getByTestId(`week-open-${second}`).click();
      await page.getByTestId(`week-${field}`).fill("7");
      await page.getByTestId(`week-include-${second}`).uncheck();
      await page.getByTestId("week-review-button").click();
      const submission = page.waitForResponse(response => new URL(response.url()).pathname === "/api/transactions/week"
        && response.request().method() === "POST" && response.request().postDataJSON()?.action === "submit");
      await page.getByTestId("week-submit").click();
      const response = await submission;
      expect(response.ok()).toBe(true);
      const saved = await response.json();
      expect(saved.days.map((day) => [day.date, day.status])).toEqual([[first, "pending_step1"], [second, "draft"]]);
      await page.goto(`/${type}?resume_week=${saved.id}`);
      await page.getByTestId(`week-open-${second}`).click();
      await expect(page.getByTestId(`week-${field}`)).toHaveValue("7");
    });
  }
}

test("material planning finds an item created in saved Master Data", async ({ page }) => {
  test.setTimeout(360000);
  await login(page, "qa.admin");
  const auth = await oracleWriteHeaders(page);
  const created = await page.request.post("/api/md/items", {
    headers: auth,
    data: { number: "QA-WEEK-LOCAL-ITEM", description: "Weekly test sealant", uom: "EA", unit_cost: 17.25 },
  });
  expect(created.ok()).toBe(true);
  await page.goto("/planning", { waitUntil: "domcontentloaded" });
  await page.getByTestId("planning-tab-material").click();
  const oracleReads = [];
  page.on("request", request => {
    if (/\/api\/(oracle\/projects|entry\/projects)/.test(request.url())) oracleReads.push(request.url());
  });
  await chooseProject(page, "material-plan-project-select", "QA-PROJECT");
  await page.getByTestId("material-plan-task-select").selectOption("1");
  await page.getByTestId("material-plan-add-line-btn").click();
  await page.getByTestId("mplan-line-0-item-select").click();
  await page.getByTestId("mplan-line-0-item-select-search").fill("seal");
  await page.getByRole("option", { name: /QA-WEEK-LOCAL-ITEM.*Local/ }).click();
  await page.getByTestId("mplan-line-0-qty-input").fill("2");
  await expect(page.getByTestId("material-plan-total")).toHaveText("$34.50");
  expect(oracleReads).toEqual([]);
});


test("custom dates span multiple weeks, prevent repeated employees and reopen the saved range", async ({ page }) => {
  test.setTimeout(360000);
  await login(page, "qa.foreman");
  await chooseProject(page, "labor-entry-project-select", "QA-PROJECT");
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("__manual__");
  await page.getByTestId("labor-entry-date-input").fill("2026-11-27");
  await page.getByTestId("labor-entry-period-select").selectOption("custom");
  await page.getByLabel("To date").fill("2026-12-07");
  await page.getByTestId("week-add-row").click();
  await page.getByTestId("week-resource-0").click();
  await page.getByRole("option", { name: /99000001.*QA Worker/ }).click();
  await expect(page.getByTestId("week-add-row")).toBeDisabled();
  await page.getByTestId("week-hours-REG-0").fill("8");
  await page.getByRole("button", { name: "Next dates" }).click();
  await page.getByTestId("week-include-2026-12-07").check();
  await page.getByTestId("week-open-2026-12-07").click();
  await page.getByTestId("week-add-row").click();
  await page.getByTestId("week-resource-0").click();
  await page.getByRole("option", { name: /99000001.*QA Worker/ }).click();
  await page.getByTestId("week-hours-REG-0").fill("6");
  const saved = page.waitForResponse(response =>
    new URL(response.url()).pathname === "/api/transactions/week" && response.request().method() === "POST");
  await page.getByTestId("week-save").click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  const entry = await response.json();
  expect([entry.week_start, entry.range_end]).toEqual(["2026-11-27", "2026-12-07"]);
  expect(entry.days.map(day => [day.date, day.lines[0].hours])).toEqual([["2026-11-27", 8], ["2026-12-07", 6]]);
  await page.getByTestId(`recent-edit-btn-${entry.days.at(-1).ref}`).filter({ visible: true }).click();
  await expect(page.getByLabel("From date")).toHaveValue("2026-11-27");
  await expect(page.getByLabel("To date")).toHaveValue("2026-12-07");
});


test("crew planning shows a usable name picker and publishes manually added Master Data resources", async ({ page }) => {
  test.setTimeout(360000);
  await page.setViewportSize({ width: 1100, height: 900 });
  await login(page, "qa.admin");
  const auth = await oracleWriteHeaders(page);
  const [employee, equipment] = await Promise.all([
    page.request.post("/api/md/employees", {
      headers: auth, data: { number: "QA-PLAN-LOCAL", name: "Taylor Local Planner", grade: "Skilled" },
    }),
    page.request.post("/api/md/equipment", {
      headers: auth, data: { number: "QA-PLAN-LIFT", name: "Local Workshop Lift", cls: "Lifting" },
    }),
  ]);
  expect(employee.ok()).toBe(true);
  expect(equipment.ok()).toBe(true);

  await page.goto("/planning", { waitUntil: "domcontentloaded" });
  const oracleReads = [];
  page.on("request", request => {
    if (/\/api\/(oracle|entry)\//.test(request.url())) oracleReads.push(request.url());
  });
  await chooseProject(page, "crew-plan-project-select", "QA-PROJECT");
  await page.getByTestId("crew-plan-task-select").selectOption("1");
  await page.getByTestId("crew-plan-crew-select").selectOption("qa-crew");
  await page.getByTestId("crew-plan-start-input").fill("2027-02-03");
  await page.getByTestId("crew-plan-end-input").fill("2027-02-03");

  const addRow = page.getByTestId("crew-plan-add-line-btn");
  await addRow.click();
  const picker = page.getByTestId("plan-line-0-resource-select");
  const nameBox = await picker.boundingBox();
  const hoursBox = await page.getByTestId("plan-line-0-hours-REG").boundingBox();
  expect(nameBox.width).toBeGreaterThan(240);
  expect(nameBox.x + nameBox.width).toBeLessThan(hoursBox.x);
  await picker.click();
  await page.getByTestId("plan-line-0-resource-select-search").fill("Taylor");
  await page.getByRole("option", { name: /Taylor Local Planner.*Local/ }).click();
  await expect(picker).toContainText("Taylor Local Planner");

  await addRow.click();
  await page.getByTestId("plan-line-1-resource-select").click();
  await page.getByRole("option", { name: /99000001.*QA Worker/ }).click();

  await addRow.click();
  await page.getByTestId("plan-line-2-type-select").selectOption("equipment");
  await page.getByTestId("plan-line-2-resource-select").click();
  await page.getByTestId("plan-line-2-resource-select-search").fill("Workshop");
  await page.getByRole("option", { name: /Local Workshop Lift.*Local/ }).click();
  await page.getByTestId("plan-line-2-hours-REG").fill("4");

  await page.getByTestId("crew-plan-publish-btn").click();
  await expect(page.getByTestId("crew-plan-status")).toHaveText("Published");
  expect(oracleReads).toEqual([]);

  const response = await page.request.get("/api/plans/autofill", {
    headers: auth, params: {
      type: "labor", project_number: "QA-PROJECT", task_number: "1", crew_id: "qa-crew", date: "2027-02-03",
    },
  });
  expect(response.ok()).toBe(true);
  const data = await response.json();
  expect(data.plan.lines.map(line => line.resource_number)).toEqual(["QA-PLAN-LOCAL", "99000001", "QA-PLAN-LIFT"]);
  expect(data.lines.map(line => line.resource_number)).toEqual(["99000001"]);
  expect(data.skipped_resource_numbers).toEqual(["QA-PLAN-LOCAL"]);
});


test("Labor Entry shows a published sample crew, offers manual entry and loads verified workers in Day and Week", async ({ page }) => {
  test.setTimeout(360000);
  await login(page, "qa.admin");
  const headers = await oracleWriteHeaders(page);
  const crewResponse = await page.request.post("/api/crews", { headers, data: {
    name: "QA Operations Crew", project_number: "QA-SECOND",
  } });
  expect(crewResponse.ok()).toBe(true);
  const crew = await crewResponse.json();
  const worker = resource_number => ({ resource_type: "labor", resource_number, hours: { REG: 8 } });
  const plan = { kind: "crew", project_number: "QA-SECOND", task_number: "1", crew_id: crew.id,
    shift: "Day Shift (06:00-14:00)", start_date: "2026-11-25", end_date: "2026-11-30",
    lines: [worker("E-10030"), worker("E-10024")] };
  const create = await page.request.post("/api/plans", { headers, data: plan });
  expect(create.ok()).toBe(true);
  const saved = await create.json();
  const publish = () => page.request.post(`/api/plans/${saved.id}/publish`, { headers });
  expect((await publish()).ok()).toBe(true);

  await page.goto("/planning", { waitUntil: "domcontentloaded" });
  await page.getByTestId(`plan-list-item-${saved.id}`).click();
  await expect(page.getByText("This plan includes local or sample workers", { exact: false })).toBeVisible();
  const open = page.getByRole("link", { name: "Open published plan in Labor Entry" });
  const url = await open.getAttribute("href");
  await open.click();

  const status = () => page.getByTestId("labor-plan-status").filter({ visible: true });
  await expect(status()).toContainText("0 of 2 planned workers");
  await expect(status()).toContainText("E-10030");
  await expect(status()).toContainText("E-10024");
  await expect(status().getByText(/Sample employee/)).toHaveCount(2);

  await page.getByTestId("labor-load-plan-btn").click();
  await expect(page.getByText("No resources in this plan are available for this work date.")).toBeVisible();
  await expect(page.getByTestId("labor-add-line-btn")).toBeDisabled();
  await page.getByTestId("labor-entry-period-select").selectOption("week");
  await expect(status()).toContainText("0 of 2 planned workers");
  await expect(page.getByTestId("week-load-plan")).toBeEnabled();
  await status().getByRole("button", { name: "Use manual entry" }).click();
  await page.getByTestId("week-add-row").click();
  await page.getByTestId("week-resource-0").click();
  await expect(page.getByRole("option", { name: /99000002.*QA Worker/ })).toBeVisible();
  await expect(page.getByRole("option", { name: /E-10030|E-10024/ })).toHaveCount(0);

  const update = await page.request.put(`/api/plans/${saved.id}`, { headers, data: {
    ...plan, lines: [...plan.lines, worker("99000002")],
  } });
  expect(update.ok()).toBe(true);
  expect((await publish()).ok()).toBe(true);

  await page.goto(url, { waitUntil: "domcontentloaded" });
  await expect(status()).toContainText("1 of 3 planned workers");
  await page.getByTestId("labor-load-plan-btn").click();
  await expect(page.getByTestId("labor-row-0-resource-select")).toHaveValue(/99000002/);
  await expect(page.getByTestId("labor-row-0-hours-REG")).toHaveValue("8");
  await expect(page.getByTestId("labor-row-1-resource-select")).toHaveCount(0);
  await page.getByTestId("labor-entry-period-select").selectOption("week");
  await expect(status()).toContainText("1 of 3 planned workers");
  await page.getByTestId("week-include-2026-11-26").check();
  await page.getByTestId("week-load-plan").click();
  for (const day of ["2026-11-25", "2026-11-26"]) {
    await page.getByTestId("week-open-" + day).click();
    await expect(page.getByTestId("week-resource-0")).toContainText("99000002");
    await expect(page.getByTestId("week-hours-REG-0")).toHaveValue("8");
    await expect(page.getByTestId("week-resource-1")).toHaveCount(0);
  }
  const manual = await page.request.post("/api/transactions", { headers, data: {
    project_number: plan.project_number, task_number: plan.task_number, crew_id: crew.id, date: "2026-11-27",
    type: "labor", action: "submit", lines: [{ resource_number: "E-10030", hour_type: "REG", hours: 8 }],
  } });
  expect(manual.status()).toBe(409);
});
