const { test, expect } = require("@playwright/test");

async function signIn(page, user) {
  await page.goto("/sign-in");
  await page.locator('input[type="text"]').fill(user);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  await page.goto("/labor");
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();
}

test("a compact desktop sidebar keeps route and keyboard access after reload", async ({ page }) => {
  await signIn(page, "qa.admin");
  const sidebar = page.getByRole("navigation", { name: "Main navigation" });
  const toggle = page.getByRole("button", { name: "Collapse sidebar" });
  await expect(sidebar.getByRole("link", { name: "Labor Entry" })).toHaveAttribute("aria-current", "page");
  await toggle.click();
  await expect(page.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false");

  const dashboard = sidebar.getByRole("link", { name: "Dashboard" });
  await dashboard.focus();
  await dashboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(dashboard).toHaveAttribute("aria-current", "page");
  await page.reload();
  await expect(page.getByRole("button", { name: "Expand sidebar" })).toBeVisible();
  await expect(dashboard).toHaveAttribute("aria-current", "page");
});

test("a phone-sized navigation drawer traps focus, closes and respects field-user access", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page, "qa.foreman");
  const toggle = page.getByRole("button", { name: "Open navigation" });
  const drawer = page.getByRole("dialog", { name: "CostBridge" });
  await toggle.click();
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole("link", { name: "Labor Entry" })).toHaveAttribute("aria-current", "page");
  await expect(drawer.getByRole("link", { name: "ERP Integration" })).toHaveCount(0);
  await drawer.getByRole("button", { name: "Close" }).focus();
  await page.keyboard.press("Tab");
  await expect(drawer.getByRole("link", { name: "Dashboard" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(drawer).toBeHidden();
  await expect(toggle).toBeFocused();

  await toggle.click();
  await drawer.getByRole("link", { name: "Dashboard" }).click();
  await expect(drawer).toBeHidden();
  await expect(page.getByTestId("budget-vs-actual-table")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});

test("Planning keeps its actions reachable and its resource column visible while editing", async ({ page }) => {
  await signIn(page, "qa.admin");
  await page.goto("/planning");
  const plan = page.getByTestId("plan-list-item-qa-crew-plan");
  await plan.click();
  await expect(plan).toHaveAttribute("aria-current", "true");
  const addResource = page.getByTestId("crew-plan-add-line-btn");
  for (let count = 0; count < 4; count++) await addResource.click();

  const actions = page.getByRole("group", { name: "Plan actions" });
  const grid = page.getByRole("region", { name: "Planned crew resources" });
  const resource = grid.getByRole("columnheader", { name: "Employee / Equipment" });
  const lastHours = grid.getByRole("row").last().getByRole("spinbutton").first();
  const picker = grid.getByRole("row").last().getByTestId(/-resource-select$/);
  await expect(actions.getByRole("button")).toHaveCount(2);

  for (const viewport of [{ width: 1366, height: 768 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await page.evaluate(() => scrollTo(0, 0));
    await expect(actions).toBeInViewport({ ratio: 0.99 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);

    await grid.evaluate((element) => { element.scrollLeft = element.scrollWidth; });
    expect(await grid.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
    expect(Math.abs((await resource.boundingBox()).x - (await grid.boundingBox()).x)).toBeLessThan(3);

    await picker.click();
    const search = page.getByPlaceholder("Search by name or ID");
    await expect(search).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(search).toBeHidden();
    await expect(picker).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(lastHours).toBeFocused();
    expect(await lastHours.evaluate((field) => {
      const bounds = field.getBoundingClientRect();
      return document.elementFromPoint(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2) === field;
    })).toBe(true);
  }
});
