const { test, expect } = require("@playwright/test");
const { chooseProject } = require("./project-picker.cjs");

async function login(page, user) {
  await page.goto("/sign-in");
  await page.locator('input[type="text"]').fill(user);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();
}

test("bonus rates can be renamed and deleted and reach Foreman Labor Entry", async ({ page, browser }) => {
  await login(page, "qa.admin");
  await page.getByTestId("sidebar-nav-rates").click();
  await page.getByTestId("rates-tab-bonus").click();
  await page.getByLabel("Bonus type", { exact: true }).selectOption({ label: "Add a new bonus type" });
  const name = `Site setup ${Date.now()}`;
  await page.getByLabel("New bonus name").fill(name);
  await page.getByLabel("Bonus amount").fill("25");
  await page.getByLabel("Effective from", { exact: true }).fill("2026-12-12");
  await page.getByLabel("Effective to", { exact: true }).fill("2026-12-15");
  await page.getByTestId("add-bonus-rate-btn").click();
  await expect(page.getByTestId("bonus-rates-table").getByRole("row", { name: new RegExp(name) })).toContainText("2026-12-15");
  await page.getByLabel("Bonus type", { exact: true }).selectOption(name);
  await page.getByLabel("Effective from", { exact: true }).fill("2026-12-15");
  await expect(page.getByRole("alert")).toContainText("already has a rate");
  await page.getByRole("button", { name: "Edit existing rate" }).click();
  await expect(page.getByRole("heading", { name: `Edit ${name} bonus rate` })).toBeVisible();
  await expect(page.getByLabel("Effective from", { exact: true })).toHaveValue("2026-12-12");
  const renamed = `${name} revised`;
  await page.getByLabel("Bonus type", { exact: true }).fill(renamed);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByTestId("bonus-rates-table").getByRole("row", { name: new RegExp(renamed) })).toContainText("2026-12-15");

  const foreman = await browser.newPage({ baseURL: "http://127.0.0.1:8101" });
  try {
    await login(foreman, "qa.foreman");
    const laborUrl = "/labor?project_number=QA-PROJECT&task_number=1&crew_id=__manual__&period=custom&start_date=2026-12-12&end_date=2026-12-16";
    await foreman.goto(laborUrl);
    await foreman.getByTestId("week-open-2026-12-12").click();
    await foreman.getByTestId("week-add-row").click();
    await expect(foreman.getByLabel("Bonus row 1").locator("option").filter({ hasText: renamed })).toHaveCount(1);
    await foreman.getByTestId("week-open-2026-12-16").click();
    await foreman.getByTestId("week-add-row").click();
    await expect(foreman.getByLabel("Bonus row 1").locator("option").filter({ hasText: renamed })).toHaveCount(0);

    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: `Delete ${renamed} bonus from 2026-12-12` }).click();
    await expect(page.getByTestId("bonus-rates-table").getByRole("row", { name: new RegExp(renamed) })).toHaveCount(0);
    await foreman.reload();
    await foreman.getByTestId("week-open-2026-12-12").click();
    await foreman.getByTestId("week-add-row").click();
    await expect(foreman.getByLabel("Bonus row 1")).toBeVisible();
    await expect(foreman.getByLabel("Bonus row 1").locator("option").filter({ hasText: renamed })).toHaveCount(0);
  } finally {
    await foreman.close();
  }
});

test("Dashboard search, custom rates and adding materials are available through their normal pages", async ({ page }, info) => {
  await login(page, "qa.admin");
  await page.getByTestId("sidebar-nav-dashboard").click();
  await page.getByTestId("dashboard-project-select").click();
  await page.getByTestId("dashboard-project-select-search").fill("Br");
  await page.getByRole("option", { name: /^QA-SECOND/ }).click();
  await expect(page.getByTestId("budget-vs-actual-table")).toBeVisible();

  await page.getByTestId("sidebar-nav-rates").click();
  await page.getByTestId("rates-tab-hours").click();
  await page.getByTestId("add-hour-type").click();
  const form = page.getByRole("dialog", { name: "Add hour type" });
  await form.getByLabel("Code", { exact: true }).fill("QA_NIGHT");
  await form.getByLabel("Display name").fill("Night shift QA");
  await form.getByLabel("Oracle expenditure type").fill("QA Night Labor");
  await form.getByRole("button", { name: "Save hour type" }).click();
  await expect(page.getByTestId("hour-types-table")).toContainText("Night shift QA");
  await page.getByTestId("rates-tab-labor").click();
  const add = page.locator("form").filter({ has: page.getByTestId("add-rate-labor-key") });
  await add.getByTestId("add-rate-labor-key").fill("QA Night grade");
  await add.getByLabel("Hour type").selectOption("QA_NIGHT");
  await add.getByTestId("add-rate-labor-base").fill("31");
  await add.getByTestId("add-rate-labor-btn").click();
  await expect(page.getByTestId("rate-table-labor")).toContainText("QA Night grade");
  await page.getByRole("button", { name: "Manage QA Night grade Night shift QA rate" }).click();
  await page.getByRole("menuitem", { name: "Edit rate" }).click();
  const edit = page.getByRole("dialog", { name: "Edit rate" });
  await edit.getByTestId("edit-rate-key").fill("QA Edited grade");
  await edit.getByRole("button", { name: "Save rate" }).click();
  await expect(page.getByTestId("rate-table-labor")).toContainText("QA Edited grade");
  await page.getByTestId("rate-source-labor-erp").click();
  await expect(page.getByTestId("rate-source-labor-erp")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("rate-source-labor-app").click();
  await expect(page.getByTestId("rate-source-labor-app")).toHaveAttribute("aria-pressed", "true");
  await page.screenshot({ path: info.outputPath("light-rate-cards.png"), animations: "disabled" });

  await page.getByTestId("rates-tab-materials").click();
  await page.getByRole("link", { name: "Add material item" }).click();
  await expect(page.getByTestId("md-form")).toBeVisible();
});

test("My work resumes the selected project and an owned daily draft", async ({ page }) => {
  await login(page, "qa.foreman");
  await chooseProject(page, "labor-entry-project-select", "QA-PROJECT");
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("qa-crew");
  await page.getByTestId("labor-entry-date-input").fill("2026-12-09");
  await page.getByTestId("labor-load-plan-btn").click();
  const hours = page.getByTestId("labor-row-0-hours-REG");
  await hours.fill("5");
  const saved = page.waitForResponse(response => new URL(response.url()).pathname === "/api/transactions" &&
    response.request().method() === "POST");
  await page.getByRole("button", { name: "Save draft" }).click();
  const response = await saved;
  expect(response.ok()).toBeTruthy();
  const draft = await response.json();
  await page.getByTestId("sidebar-nav-dashboard").click();
  await page.getByRole("button", { name: "My work" }).click();
  await expect(page.getByRole("link", { name: /Continue in Labor Entry.*QA Browser Project/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Continue in Labor Entry/ })).toContainText("Last activity");
  await page.getByRole("link", { name: new RegExp(draft.ref) }).click();
  await expect(page.getByTestId("editing-banner")).toContainText(draft.ref);
  await expect(hours).toHaveValue("5");
});

test("the schedule is visible from every entry period and is enabled per project and submitter", async ({ page }) => {
  await login(page, "qa.admin");
  await chooseProject(page, "labor-entry-project-select", "QA-PROJECT");
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await page.getByTestId("labor-entry-crew-select").selectOption("__manual__");
  const personal = page.getByTestId("personal-auto-send");
  await expect(personal).toContainText("Off for this project");
  await expect(personal.getByRole("button", { name: "Edit schedule" })).toHaveCount(0);
  await page.getByLabel("Entry period", { exact: true }).selectOption("week");
  await expect(personal).toContainText("Off for this project");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await page.setViewportSize({ width: 1440, height: 1000 });
  const [settings] = await Promise.all([
    page.waitForEvent("popup"),
    personal.getByRole("link", { name: /Open project schedule/ }).click(),
  ]);
  const project = settings.getByTestId("project-auto-send");
  await expect(project.getByRole("button", { name: "Oracle project for automatic sending" })).toContainText("QA-PROJECT");
  await project.getByText("Project settings", { exact: true }).click();
  await project.getByRole("checkbox", { name: /Allow automatic sending/ }).check();
  await project.getByRole("button", { name: "Save project schedule" }).click();
  await expect(settings.getByText("Project schedule enabled", { exact: true })).toBeVisible();
  await settings.close();
  await personal.getByRole("button", { name: "Refresh schedule" }).click();
  await expect(personal).toContainText("Automatic sending off");

  await page.getByLabel("Entry period", { exact: true }).selectOption("day");
  await expect(personal).toContainText("Automatic sending off");
  const workDate = await page.getByTestId("labor-entry-date-input").inputValue();
  await personal.getByRole("button", { name: "Edit schedule" }).click();
  const form = page.getByRole("dialog", { name: "Edit automatic sending" });
  await expect(form.getByRole("checkbox", { name: /Automatically send my approved entries/ })).not.toBeChecked();
  await form.getByRole("checkbox", { name: /Automatically send my approved entries/ }).check();
  await form.getByLabel("Send time", { exact: true }).fill("17:15");
  await form.getByRole("button", { name: "Time zone", exact: true }).click();
  await page.getByPlaceholder("Search by city or region").fill("Europe/London");
  await page.getByRole("option", { name: "Europe/London", exact: true }).click();
  await form.getByText("Date exceptions", { exact: true }).click();
  await expect(form.getByLabel("Exception date")).toHaveValue(workDate);
  await form.getByLabel("Exception time").fill("16:30");
  await form.getByRole("button", { name: "Add", exact: true }).click();
  await form.getByRole("button", { name: "Save schedule" }).click();
  await expect(personal).toContainText("Automatic sending on");
  await expect(personal).toContainText("Next cutoff");
  for (const period of ["week", "custom"]) {
    await page.getByLabel("Entry period", { exact: true }).selectOption(period);
    await expect(personal).toContainText("Automatic sending on");
    await expect(personal).toContainText("Next cutoff");
  }
  for (const entry of ["equipment", "material"]) {
    await page.goto(`/${entry}?project_number=QA-PROJECT`);
    await expect(personal).toContainText("Automatic sending on");
  }
});

test("ERP Integration turns on a personal schedule in one step", async ({ page }) => {
  await login(page, "qa.admin");
  await page.goto("/erp?schedule_project=QA-PROJECT#automatic-oracle-sending");
  const section = page.getByTestId("project-auto-send");
  await expect(section.getByText("Worker ready", { exact: true })).toBeVisible();
  const action = section.getByRole("button", { name: /Turn on automatic sending|Update my schedule/ });
  await section.getByRole("button", { name: "Time zone", exact: true }).click();
  await page.getByPlaceholder("Search by city or region").fill("Asia/Kolkata");
  await page.getByRole("option", { name: "Asia/Kolkata", exact: true }).click();
  await section.getByLabel("Send time", { exact: true }).fill("18:00");
  await action.click();
  await expect(section.getByText(/Next cutoff/)).toBeVisible();
  await section.getByRole("button", { name: "Pause my schedule" }).click();
  await expect(section.getByRole("button", { name: "Turn on automatic sending" })).toBeVisible();
});

test("two projects keep separate cutoffs and a foreman chooses their own schedule", async ({ page, browser }) => {
  await login(page, "qa.admin");
  await page.goto("/erp?schedule_project=QA-PROJECT#automatic-oracle-sending");
  const section = page.getByTestId("project-auto-send");
  const save = section.getByRole("button", { name: /Turn on automatic sending|Update my schedule/ });
  const time = section.getByLabel("Send time", { exact: true });
  const projectPicker = section.getByRole("button", { name: "Oracle project for automatic sending" });
  const zone = async (name) => {
    await section.getByRole("button", { name: "Time zone", exact: true }).click();
    await page.getByPlaceholder("Search by city or region").fill(name);
    await page.getByRole("option", { name, exact: true }).click();
  };

  await zone("Asia/Kolkata");
  await time.fill("18:15");
  await save.click();
  await expect(page.getByText("Automatic sending scheduled for QA-PROJECT", { exact: true })).toBeVisible();
  await projectPicker.click();
  await page.getByRole("option", { name: /^QA-SECOND -/ }).click();
  await zone("Europe/London");
  await time.fill("16:45");
  await save.click();
  await expect(page.getByText("Automatic sending scheduled for QA-SECOND", { exact: true })).toBeVisible();
  await section.getByText("Project settings", { exact: true }).click();
  await section.getByRole("checkbox", { name: /Allow automatic sending/ }).uncheck();
  await section.getByRole("button", { name: "Save project schedule" }).click();
  await expect(section).toContainText("Automatic sending is paused project-wide");

  await projectPicker.click();
  await page.getByRole("option", { name: /^QA-PROJECT -/ }).click();
  await expect(time).toHaveValue("18:15");
  await expect(section.getByRole("button", { name: "Time zone", exact: true })).toContainText("Asia/Kolkata");
  await expect(section).toContainText("Next cutoff");

  const foreman = await browser.newPage();
  try {
    await login(foreman, "qa.foreman");
    await chooseProject(foreman, "labor-entry-project-select", "QA-PROJECT");
    const personal = foreman.getByTestId("personal-auto-send");
    await expect(personal).toContainText("Automatic sending off");
    await personal.getByRole("button", { name: "Edit schedule" }).click();
    const dialog = foreman.getByRole("dialog", { name: "Edit automatic sending" });
    await dialog.getByRole("checkbox", { name: /Automatically send my approved entries/ }).check();
    await dialog.getByLabel("Send time", { exact: true }).fill("19:10");
    await dialog.getByRole("button", { name: "Save schedule" }).click();
    await expect(personal).toContainText("Automatic sending on");
    await section.getByRole("button", { name: "Refresh worker status" }).click();
    await expect(time).toHaveValue("18:15");
  } finally {
    await foreman.close();
  }
});

test("the multi-project scheduler scrolls its project list with the mouse wheel", async ({ page }) => {
  await page.route("**/api/master", async (route) => {
    const response = await route.fetch();
    const master = await response.json();
    const extraProjects = Array.from({ length: 30 }, (_, index) => ({
      number: `WHEEL-${index + 1}`, name: `Scroll test project ${index + 1}`, source: "oracle",
    }));
    await route.fulfill({ response, json: { ...master, projects: [...master.projects, ...extraProjects] } });
  });
  await login(page, "qa.admin");
  await page.goto("/erp#automatic-oracle-sending");
  await page.getByRole("button", { name: "Schedule several projects" }).click();
  const dialog = page.getByRole("dialog", { name: "Schedule several projects" });
  await dialog.getByRole("button", { name: "Oracle projects for automatic sending" }).click();
  const list = page.getByRole("dialog", { name: "Select projects", exact: true }).getByRole("listbox");
  await list.hover();
  await page.mouse.wheel(0, 420);
  await expect.poll(() => list.evaluate((element) => element.scrollTop), { timeout: 3000 }).toBeGreaterThan(0);
  await page.mouse.wheel(0, -420);
  await expect.poll(() => list.evaluate((element) => element.scrollTop), { timeout: 3000 }).toBe(0);
  await page.keyboard.press("Escape");
  await expect(list).toBeHidden();
  await expect(dialog).toBeVisible();
});

test("selecting several projects offers entry guidance and saves their individual schedules together", async ({ page }) => {
  await login(page, "qa.admin");
  await page.goto("/erp#automatic-oracle-sending");
  const section = page.getByTestId("project-auto-send");
  await section.getByRole("button", { name: "Schedule several projects" }).click();
  const dialog = page.getByRole("dialog", { name: "Schedule several projects" });
  const picker = dialog.getByRole("button", { name: "Oracle projects for automatic sending" });
  await picker.click();
  await page.getByRole("option", { name: /^QA-PROJECT -/ }).click();
  await page.getByRole("option", { name: /^QA-SECOND -/ }).click();
  await expect(picker).toContainText("2 projects selected");
  await dialog.getByRole("heading", { name: "Schedule several projects" }).click();
  const first = dialog.getByRole("group", { name: /^QA-PROJECT -/ });
  const second = dialog.getByRole("group", { name: /^QA-SECOND -/ });
  await expect(second.getByText("You have no approved costs ready to send for this project.")).toBeVisible();
  await expect(second.getByRole("link", { name: "Open Planning", exact: true })).toHaveAttribute("href", "/planning?project_number=QA-SECOND");
  await expect(second.getByRole("link", { name: "Open Equipment Entry", exact: true })).toHaveAttribute("href", "/equipment?project_number=QA-SECOND");
  for (const [card, zone, cutoff] of [[first, "Asia/Kolkata", "18:20"], [second, "Europe/London", "16:20"]]) {
    await card.getByLabel("Send time", { exact: true }).fill(cutoff);
    await card.getByRole("button", { name: "Time zone", exact: true }).click();
    await page.getByPlaceholder("Search by city or region").fill(zone);
    await page.getByRole("option", { name: zone, exact: true }).click();
    const resume = card.getByRole("checkbox", { name: /Resume automatic sending/ });
    if (await resume.count()) await resume.check();
  }
  await expect(dialog.getByText(/encrypted copy of that sign-in/)).toBeVisible();
  await dialog.getByRole("button", { name: "Schedule selected projects" }).click();
  await expect(dialog.getByText("Schedule saved", { exact: true })).toHaveCount(2);
  await expect(first.getByLabel("Send time", { exact: true })).toHaveValue("18:20");
  await expect(second.getByLabel("Send time", { exact: true })).toHaveValue("16:20");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(dialog).toHaveCount(0);
});
