const { test, expect } = require("@playwright/test");

test("the website root keeps Oracle sign-in usable while email sign-in is checked", async ({ page }) => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route("**/api/clerk/config", async route => {
    await held;
    await route.fulfill({ json: { enabled: false } });
  });
  const emailConfig = page.waitForResponse("**/api/clerk/config");
  const username = page.getByLabel("Oracle username");
  try {
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await expect(username).toBeVisible();
    await expect(page.getByText("Opening email sign-in…")).toHaveCount(0);
    await username.fill("qa.foreman");
  } finally {
    release();
  }
  await emailConfig;
  await expect(username).toHaveValue("qa.foreman");
  await page.getByLabel("Oracle password").fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
});

test("direct Oracle sign-in works while the backend is still on the previous version", async ({ page }) => {
  await page.route("**/api/auth/oracle-sso/config", route => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.goto("/sign-in");
  await page.getByLabel("Oracle username").fill("qa.foreman");
  await page.getByLabel("Oracle password").fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
});

test("entry startup avoids the global catalog and other pages wait for the full data they require", async ({ page }) => {
  test.setTimeout(300000);
  const calls = [];
  page.on("request", request => {
    const url = new URL(request.url());
    if (["/api/bootstrap", "/api/me", "/api/master"].includes(url.pathname)) calls.push(url);
  });
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill("qa.foreman");
  await page.locator('input[type="password"]').fill("qa-only");
  await page.locator('button[type="submit"]').click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  await expect(page.getByTestId("work-default-project")).toBeVisible();
  const startup = calls.filter(url => url.pathname === "/api/bootstrap");
  expect(startup).toHaveLength(1);
  expect(startup[0].searchParams.get("workspace")).toBe("true");
  expect(calls.filter(url => url.pathname === "/api/master")).toHaveLength(0);
  expect(calls.filter(url => url.pathname === "/api/me")).toHaveLength(0);

  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route("**/api/master", async route => { await held; await route.continue(); });
  const fullRequested = page.waitForRequest(request => new URL(request.url()).pathname === "/api/master");
  const name = page.getByTestId("topbar-user-name");
  await name.evaluate(element => { element.dataset.navigationProbe = "mounted"; });
  try {
    await page.getByTestId("sidebar-nav-master").click();
    await fullRequested;
    await expect(page.getByTestId("md-tile-employees")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Master Data" })).toBeVisible();
    await expect(page.getByTestId("page-data-placeholder").getByRole("status")).toContainText("Loading reference data");
    await expect(name).toHaveAttribute("data-navigation-probe", "mounted");

    await page.getByTestId("sidebar-nav-planning").click();
    await expect(page.getByRole("heading", { name: "Planning", exact: true })).toBeVisible();
    await page.getByTestId("sidebar-nav-labor").click();
    await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();
    await expect(name).toHaveAttribute("data-navigation-probe", "mounted");
    await page.getByTestId("sidebar-nav-master").click();
  } finally { release(); }
  await expect(page.getByTestId("md-tile-employees")).toBeVisible();
  expect(calls.filter(url => url.pathname === "/api/master")).toHaveLength(1);
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();
  expect(calls.filter(url => url.pathname === "/api/master")).toHaveLength(1);
});

test("a failed catalog request stays inside the workspace and can be retried", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Oracle username").fill("qa.foreman");
  await page.getByLabel("Oracle password").fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();

  await page.route("**/api/master", route => route.fulfill({ status: 503, json: { detail: "Catalog unavailable" } }), { times: 1 });
  await page.getByTestId("sidebar-nav-master").click();
  await expect(page.getByRole("alert")).toContainText("couldn’t load the latest reference data");
  await expect(page.getByTestId("topbar-user-name")).toBeVisible();
  await page.getByTestId("sidebar-nav-labor").click();
  await expect(page.getByTestId("labor-entry-project-select")).toBeVisible();

  await page.getByTestId("sidebar-nav-master").click();
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByTestId("md-tile-employees")).toBeVisible();
});

test("deployment sign-in opens My work without a document reload", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let submissions = 0;
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/auth/oracle-login") submissions++;
  });
  await page.goto("/sign-in");
  await expect(page.getByRole("heading", { name: "Sign in to CostBridge" })).toBeVisible();
  const demo = page.getByRole("group", { name: "Demo accounts" });
  const username = page.getByLabel("Oracle username");
  const password = page.getByLabel("Oracle password");
  await expect(demo).toHaveCount(0);
  expect(submissions).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);

  await username.fill("qa.foreman");
  await password.fill("qa-only");
  await expect(password).toHaveAttribute("type", "password");
  await password.press("Tab");
  const showPassword = page.getByRole("button", { name: "Show password", exact: true });
  await expect(showPassword).toBeFocused();
  await showPassword.press("Enter");
  await expect(password).toHaveAttribute("type", "text");
  await expect(password).toHaveValue("qa-only");
  const hidePassword = page.getByRole("button", { name: "Hide password", exact: true });
  await expect(hidePassword).toHaveAttribute("aria-pressed", "true");
  await hidePassword.press("Enter");
  await expect(password).toHaveAttribute("type", "password");
  expect(submissions).toBe(0);
  await page.evaluate(() => { window.__qaNavigationProbe = true; });
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route("**/api/bootstrap?*", async route => { await held; await route.continue(); });
  try {
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByTestId("workspace-opening")).toBeVisible();
    await expect(page.getByTestId("workspace-opening").getByRole("status")).toContainText("Opening your workspace");
    expect(await page.evaluate(() => window.__qaNavigationProbe)).toBe(true);
  } finally { release(); }
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  expect(submissions).toBe(1);
});

test("an Oracle user awaiting a role can see their status and sign out", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Oracle username").fill("qa.pending");
  await page.getByLabel("Oracle password").fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Awaiting access" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in to CostBridge" })).toBeVisible();
});

test("Oracle sign-in uses an HttpOnly cookie across reloads and removes legacy browser tokens", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Oracle username").fill("qa.foreman");
  await page.getByLabel("Oracle password").fill("qa-only");
  const signIn = page.waitForResponse("**/api/auth/oracle-login");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const response = await signIn;
  expect(response.ok()).toBe(true);
  expect(await response.json()).not.toHaveProperty("token");
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  const cookies = await page.context().cookies();
  expect(cookies.find((cookie) => cookie.name === "cb_session")?.httpOnly).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem("cb_oracle_session"))).toBeNull();

  await page.evaluate(() => {
    localStorage.removeItem("cb_oracle_login");
    localStorage.setItem("cb_oracle_session", JSON.stringify({ token: "old-test-token" }));
  });
  await page.reload();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("cb_oracle_session"))).toBeNull();

  const signingOut = page.waitForResponse("**/api/auth/logout");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  const logout = await signingOut;
  expect(logout.ok()).toBe(true);
  expect(await logout.request().headerValue("authorization")).toBeNull();
  expect(await logout.request().headerValue("x-csrf-token")).toBeTruthy();
  await expect(page.getByRole("heading", { name: "Sign in to CostBridge" })).toBeVisible();
  expect((await page.request.get("/api/me")).status()).toBe(401);
});
