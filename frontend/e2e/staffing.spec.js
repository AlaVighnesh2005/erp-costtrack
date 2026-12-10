const { test, expect } = require("@playwright/test");
const { chooseProject } = require("./project-picker.cjs");

const worker = { number: "99000001", name: "QA Worker", person_id: "99000001", status: "Active", source: "oracle" };

async function signIn(page, username) {
  await page.goto("/sign-in", { waitUntil: "domcontentloaded" });
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill("qa-only");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "My work", exact: true })).toBeVisible();
}

async function selectWorkerForAssignment(page) {
  await page.goto("/planning", { waitUntil: "domcontentloaded" });
  await chooseProject(page, "crew-plan-project-select", "QA-PROJECT");
  await page.getByTestId("crew-plan-task-select").selectOption("1");
  await page.getByTestId("crew-plan-crew-select").selectOption("qa-crew");
  await page.getByTestId("crew-plan-start-input").fill("2027-08-04");
  await page.getByTestId("crew-plan-end-input").fill("2027-08-05");
  await page.getByTestId("oracle-staffing-open").click();
  const dialog = page.getByTestId("oracle-staffing-dialog");
  await expect(dialog.getByLabel("Assignment start")).toHaveValue("2027-08-04");
  await expect(dialog.getByLabel("Assignment end")).toHaveValue("2027-08-05");
  await dialog.getByTestId("oracle-staffing-search-input").fill("QA Worker");
  await dialog.getByRole("button", { name: "Search", exact: true }).click();
  await dialog.getByRole("button", { name: /99000001.*QA Worker/ }).click();
  return dialog;
}

test("a project manager can recover an unconfirmed assignment and add the worker to the crew plan", async ({ page }) => {
  await signIn(page, "qa.manager");
  await page.route(/\/api\/staffing\/project-roles\?/, route => route.fulfill({ json: { roles: ["Project Participant"] } }));
  await page.route(/\/api\/staffing\/workers\?/, route => {
    expect(new URL(route.request().url()).searchParams.get("q")).toBe("QA Worker");
    return route.fulfill({ json: { workers: [worker], next_offset: null } });
  });
  const submitted = [];
  await page.route(/\/api\/staffing\/assignments(?:\/check)?$/, route => {
    const body = route.request().postDataJSON();
    submitted.push(body);
    if (!route.request().url().endsWith("/check")) return route.fulfill({ status: 409, json: {
      detail: { code: "assignment_unconfirmed", message: "Oracle has not confirmed this assignment. Use Check Oracle." },
    } });
    return route.fulfill({ json: { status: "confirmed", worker, assignment: { ...body, employee_number: worker.number,
      team_member_id: "9007199254740997", source: "oracle" } } });
  });

  const dialog = await selectWorkerForAssignment(page);
  await dialog.getByRole("button", { name: "Assign employee", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("Oracle has not confirmed");
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.getByTestId("oracle-staffing-open").click();
  await expect(dialog.getByLabel("Assignment start")).toHaveValue("2027-08-04");
  await dialog.getByRole("button", { name: "Check Oracle", exact: true }).click();
  await expect(dialog.getByRole("status")).toContainText("9007199254740997");
  await dialog.getByRole("button", { name: "Add to crew plan" }).click();
  await expect(page.getByTestId("plan-line-0-resource-select")).toContainText("99000001");
  const expected = { project_number: "QA-PROJECT", employee_number: worker.number, person_id: worker.person_id,
    project_role: "Project Participant", start_date: "2027-08-04", end_date: "2027-08-05" };
  expect(submitted).toEqual([expected, expected]);
});

test("the QA backend verifies a Project Manager's assignment after one simulated Oracle write", async ({ page }) => {
  await signIn(page, "qa.manager");
  await page.goto("/planning?project_number=QA-PROJECT");
  await page.getByTestId("oracle-staffing-open").click();
  const dialog = page.getByTestId("oracle-staffing-dialog");
  await dialog.getByLabel("Assignment start").fill("2027-08-07");
  await dialog.getByLabel("Assignment end").fill("2027-08-09");
  await dialog.getByTestId("oracle-staffing-search-input").fill("99000002");
  await dialog.getByRole("button", { name: "Search", exact: true }).click();
  await dialog.getByRole("button", { name: /99000002.*QA Worker/ }).click();
  await dialog.getByRole("button", { name: "Assign employee", exact: true }).click();
  await expect(dialog.getByRole("status")).toContainText("Assignment confirmed in Oracle");
  await dialog.getByRole("button", { name: "Add to crew plan" }).click();
  await expect(page.getByTestId("plan-line-0-resource-select")).toContainText("99000002");
});

test("An admin must enter Oracle evidence to close an unconfirmed assignment and can then retry", async ({ page }) => {
  await signIn(page, "qa.admin");
  await page.route(/\/api\/staffing\/project-roles\?/, route => route.fulfill({ json: { roles: ["Project Participant"] } }));
  await page.route(/\/api\/staffing\/workers\?/, route => route.fulfill({ json: { workers: [worker], next_offset: null } }));
  const attempt = { attempt_id: "278854ea-f508-43e8-90dd-742c38102314", can_resolve: true,
    project_role: "Project Participant", start_date: "2027-08-04", end_date: "2027-08-05" };
  const evidence = "QA Oracle project owner confirmed no assignment.";
  const actions = [];
  await page.route(/\/api\/staffing\/assignments(?:\/check|\/resolve)?$/, route => {
    const action = route.request().url().split("/").pop();
    actions.push(action);
    if (action === "resolve") {
      expect(route.request().postDataJSON()).toMatchObject({ attempt_id: attempt.attempt_id, evidence });
      return route.fulfill({ json: { status: "retry_available", message: "The pending attempt is closed. You can retry the assignment." } });
    }
    return route.fulfill({ status: 409, json: { detail: {
      code: "assignment_unconfirmed", message: "Oracle has not confirmed this assignment.",
      ...(action === "check" ? attempt : {}),
    } } });
  });

  const dialog = await selectWorkerForAssignment(page);
  const assign = dialog.getByRole("button", { name: "Assign employee", exact: true });
  await assign.click();
  await dialog.getByRole("button", { name: "Check Oracle", exact: true }).click();
  const close = dialog.getByRole("button", { name: "Close pending attempt" });
  await expect(close).toBeDisabled();
  await expect(assign).toHaveCount(0);
  await dialog.getByLabel("Oracle confirmation reference or evidence").fill(evidence);
  await close.click();
  await expect(dialog.getByText("The pending attempt is closed. You can retry the assignment.")).toBeVisible();
  await expect(assign).toBeEnabled();
  expect(actions).toEqual(["assignments", "check", "resolve"]);
});

test("Master Data can verify an official number and save the matching existing Oracle employee", async ({ page }) => {
  await signIn(page, "qa.admin");
  await page.route(/\/api\/staffing\/workers(?:\?|$)/, route => {
    if (route.request().method() === "GET") {
      const params = new URL(route.request().url()).searchParams;
      expect(params.get("q")).toBe(worker.number);
      expect(params.get("exact")).toBe("true");
      return route.fulfill({ json: { workers: [worker], next_offset: null } });
    }
    expect(route.request().postDataJSON()).toEqual({ employee_number: worker.number, person_id: worker.person_id });
    return route.fulfill({ json: { status: "already_saved", worker } });
  });
  await page.goto("/master/employees", { waitUntil: "domcontentloaded" });
  await page.getByTestId("oracle-staffing-open").click();
  const dialog = page.getByTestId("oracle-staffing-dialog");
  await dialog.getByLabel("Oracle employee number").fill(worker.number);
  await dialog.getByRole("button", { name: "Search", exact: true }).click();
  await dialog.getByRole("button", { name: "Save Oracle employee" }).click();
  await expect(dialog.getByRole("status")).toContainText("already in Master Data");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByTestId("md-search-input")).toHaveValue(worker.number);
  await expect(page.getByTestId(`md-row-${worker.number}`)).toContainText(worker.name);
});
