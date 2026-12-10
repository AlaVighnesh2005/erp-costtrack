const { test, expect } = require("@playwright/test");

test("the live project request overlaps startup, is consumed once, and manual refresh fetches again", async ({ page }) => {
  test.setTimeout(300000);
  let signalProjects;
  const projectsStarted = new Promise(resolve => { signalProjects = resolve; });
  let projectReads = 0, bootstrapWaiting = false, overlapped = false;
  await page.route("**/api/bootstrap?*", async route => {
    bootstrapWaiting = true;
    // A sequential startup cannot finish this gate: projects must start before
    // bootstrap is allowed to finish. No shortened production timeout is used.
    await projectsStarted;
    await route.continue();
    bootstrapWaiting = false;
  });
  await page.route("**/api/entry/projects", async route => {
    projectReads += 1;
    if (projectReads === 1) {
      overlapped = bootstrapWaiting;
      signalProjects();
    }
    await route.continue();
  });
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill("qa.foreman");
  await page.locator('input[type="password"]').fill("qa-only");
  await page.locator('button[type="submit"]').click();
  await page.getByTestId("sidebar-nav-labor").click();
  const project = page.getByTestId("labor-entry-project-select");
  await expect(project).toBeEnabled();
  await project.click();
  await expect(page.getByRole("dialog", { name: "Select project" }).getByRole("option").filter({ hasText: "QA-PROJECT" })).toBeVisible();
  await page.keyboard.press("Escape");
  expect(overlapped).toBe(true);
  expect(projectReads).toBe(1);
  await page.getByTestId("entry-refresh-btn").click();
  await expect.poll(() => projectReads).toBe(2);
  await expect(project).toBeEnabled();
  await project.click();
  await page.getByTestId("labor-entry-project-select-search").fill("99001");
  await page.getByRole("dialog", { name: "Select project" }).getByRole("option").filter({ hasText: "QA-PROJECT" }).click();
  await page.getByTestId("labor-entry-task-select").selectOption("1");
  await expect(page.getByTestId("entry-project-availability")).toContainText("Task 1");
});

test("an unavailable startup project list remains blocked and recovers through a fresh request", async ({ page }) => {
  test.setTimeout(300000);
  let projectReads = 0;
  await page.route("**/api/entry/projects", async route => {
    projectReads += 1;
    if (projectReads === 1) return route.fulfill({ status: 502, contentType: "application/json",
      body: JSON.stringify({ detail: "Oracle project read unavailable; retry the refresh." }) });
    return route.continue();
  });
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill("qa.foreman");
  await page.locator('input[type="password"]').fill("qa-only");
  await page.locator('button[type="submit"]').click();
  await page.getByTestId("sidebar-nav-labor").click();
  const project = page.getByTestId("labor-entry-project-select");
  await expect(page.getByTestId("entry-data-status")).toContainText("Oracle project read unavailable");
  await project.click();
  await expect(page.getByRole("dialog", { name: "Select project" }).getByRole("option")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("labor-add-line-btn")).toBeDisabled();
  await page.getByTestId("entry-refresh-btn").click();
  await project.click();
  await expect(page.getByRole("dialog", { name: "Select project" }).getByRole("option").filter({ hasText: "QA-PROJECT" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("entry-data-status")).not.toContainText("Oracle project read unavailable");
  expect(projectReads).toBe(2);
});

test("My work remembers a dated selection and shares one project list with all entry pages", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-10-08T12:00:00+05:30"));
  let projectReads = 0;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/entry/projects") projectReads++;
  });
  await page.goto("/sign-in");
  await page.getByLabel("Oracle username").fill("qa.foreman");
  await page.getByLabel("Oracle password").fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Standalone Costing" })).toHaveCount(0);
  const defaults = page.getByRole("region", { name: "Work defaults" });
  await defaults.getByRole("button", { name: "Project", exact: true }).click();
  await page.getByTestId("work-default-project-search").fill("QA-PROJECT");
  await page.getByRole("option", { name: /QA-PROJECT/ }).click();
  await defaults.getByRole("button", { name: "Task", exact: true }).click();
  await page.getByTestId("work-default-task-search").fill("1");
  await page.getByRole("option", { name: /^1 ·/ }).click();
  await defaults.getByRole("button", { name: "Crew / Team", exact: true }).click();
  await page.getByRole("option", { name: "Manual entry", exact: true }).click();
  await defaults.getByLabel("Entry period").selectOption("custom");
  await defaults.getByLabel("Work start date").fill("2026-10-08");
  await defaults.getByLabel("Work end date").fill("2026-10-09");
  await defaults.getByRole("button", { name: "Save work defaults" }).click();
  await expect(defaults).toContainText("2026-10-08 to 2026-10-09");
  for (const type of ["labor", "equipment", "material"]) {
    await page.getByTestId("sidebar-nav-" + type).click();
    await expect(page.getByTestId(type + "-week-project-select")).toContainText("QA-PROJECT");
    await expect(page.getByTestId(type + "-week-task-select")).toHaveValue("1");
    await expect(page.getByLabel("Crew / Team", { exact: true }).filter({ visible: true })).toHaveValue("__manual__");
    await expect(page.getByLabel("To date", { exact: true })).toHaveValue("2026-10-09");
  }
  await page.getByRole("button", { name: "My work", exact: true }).click();
  await defaults.getByRole("link", { name: "Open Planning" }).click();
  await expect(page.getByTestId("crew-plan-project-select")).toContainText("QA-PROJECT");
  await expect(page.getByTestId("crew-plan-task-select")).toHaveValue("1");
  expect(projectReads).toBe(1);
  await page.clock.setFixedTime(new Date("2026-10-09T12:00:00+05:30"));
  await page.goto("/my-work");
  await expect(defaults.getByRole("button", { name: "Project", exact: true })).toContainText("QA-PROJECT");
  await expect(defaults.getByLabel("Work end date")).toHaveValue("2026-10-09");
});

test("My work can open Planning before the full Oracle list responds", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-10-08T12:00:00+05:30"));
  let release;
  const slowList = new Promise(resolve => { release = resolve; });
  await page.route("**/api/entry/projects", async route => { await slowList; await route.continue(); });
  try {
    await page.goto("/sign-in");
    await page.getByLabel("Oracle username").fill("qa.foreman");
    await page.getByLabel("Oracle password").fill("qa-only");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    const defaults = page.getByRole("region", { name: "Work defaults" });
    const project = defaults.getByTestId("work-default-project");
    const task = defaults.getByTestId("work-default-task");
    const crew = defaults.getByTestId("work-default-crew");
    await project.click();
    await page.getByRole("option", { name: /^QA-PROJECT/ }).click();
    await task.click();
    await page.getByRole("option", { name: /^1 ·/ }).click();
    await crew.click();
    await page.getByRole("option", { name: "QA Crew · Published plan" }).click();
    await expect(defaults.getByTestId("work-plan-guidance")).toContainText("Published plan available for Labor");
    await project.click();
    await page.getByTestId("work-default-project-search").fill("QA-SECOND");
    await page.getByRole("option", { name: /^QA-SECOND/ }).click();
    await task.click();
    await page.getByRole("option", { name: /^1 ·/ }).click();
    await crew.click();
    await page.getByRole("option", { name: "QA Unplanned Crew" }).click();
    await expect(defaults.getByTestId("work-plan-guidance")).toContainText("No published plan covers this task, crew and work dates.");
    await defaults.getByRole("link", { name: "Open Planning" }).click();
    await expect(page.getByTestId("crew-plan-project-select")).toContainText("QA-SECOND");
    await expect(page.getByTestId("crew-plan-task-select")).toHaveValue("1");
    await expect(page.getByTestId("crew-plan-crew-select")).toHaveValue("qa-unplanned-crew");
    await expect(page.getByTestId("crew-plan-start-input")).toHaveValue("2026-10-08");
  } finally {
    release();
  }
});
