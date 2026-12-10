import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { EntryWithPeriods } from "./WeeklyEntry";
import { daysInWeek, mondayFor } from "@/lib/entryWeek";

const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  useApi: () => mockApi, today: () => "2026-11-25", errMsg: (err) => err.message, num: (n) => n, usd: (n) => "$" + n,
}));
jest.mock("@/context/AppContext", () => ({
  useApp: () => ({
    me: { role: "foreman" },
    master: { hour_types: [{ resource_type: "labor", code: "REG", name: "Regular" }], reason_codes: [] },
    entryProjects: { projects: [{ number: "P", name: "Project" }] },
  }),
}));
jest.mock("@/hooks/useEntryContext", () => ({
  useEntryContext: () => ({
    tasks: [{ number: "T", name: "Task" }], resources: [{ number: "R", name: "Resource" }], crews: [], available: true,
  }),
}));
jest.mock("@/components/EntryDataStatus", () => ({ __esModule: true, default: () => null, ShiftPlanField: () => null }));
jest.mock("@/components/RecentEntries", () => () => null);
jest.mock("@/components/SearchablePicker", () => ({
  __esModule: true,
  default: ({ testid, options, onChange }) => <button data-testid={testid} onClick={() => onChange(options[0].value)}>Choose resource</button>,
}));
jest.mock("@/components/common", () => ({
  Field: ({ label, children }) => <label>{label}{children}</label>,
  PageHeader: ({ title }) => <h1>{title}</h1>,
  ProjectTaskFields: ({ onChange }) => <button data-testid="select-project-task" onClick={() => onChange({ project_number: "P", task_number: "T" })}>Choose project and task</button>,
  Sel: ({ options, placeholder, ...props }) => <select {...props}>
    {placeholder && <option value="">{placeholder}</option>}{options.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
  </select>,
  StatusBadge: ({ status }) => <span>{status}</span>,
}));

function Daily({ periodField }) {
  return periodField?.({ project_number: "P", task_number: "T", crew_id: null, date: "2026-11-25" });
}

let host, root, originalCrypto;
const find = (testid) => host.querySelector('[data-testid="' + testid + '"]');
const click = async (testid) => act(async () => { find(testid).click(); });
const setValue = async (element, value) => act(async () => {
  Object.getOwnPropertyDescriptor(element.constructor.prototype, "value").set.call(element, value);
  element.dispatchEvent(new Event(element.nodeName === "SELECT" ? "change" : "input", { bubbles: true }));
});
const open = async (type) => {
  await act(async () => root.render(<EntryWithPeriods type={type} Daily={Daily} />));
  expect(find(type + "-entry-period-select").value).toBe("day");
  await setValue(find(type + "-entry-period-select"), "week");
  expect(find("week-calendar-trigger").textContent).toMatch(/23.*29/);
  expect(host.querySelector('[aria-label="Crew / Team"]').value).toBe("__manual__");
};

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  originalCrypto = Object.getOwnPropertyDescriptor(window, "crypto");
  if (!window.crypto?.getRandomValues) Object.defineProperty(window, "crypto", { configurable: true, value: require("crypto").webcrypto });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  mockApi.get.mockReset();
  mockApi.get.mockResolvedValue({ data: [] });
  mockApi.post.mockReset();
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  if (originalCrypto) Object.defineProperty(window, "crypto", originalCrypto);
  else delete window.crypto;
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

test("weekly labor copies rows once, keeps date-specific edits, and reviews before sending one submission", async () => {
  mockApi.post.mockImplementation(async (path, body) => ({
    data: path.endsWith("/preview") ? { valid: true, conflicts: [], days: body.days.map((day) => ({
      date: day.date, entry: { totals: { qty: day.lines[0].hours, cost: 9001, uom: "hrs" }, validation: { errors: [] } }, error: null,
    })) } : { id: body.id, revision: 1, week_start: body.week_start, status: "submitted", editable_dates: [],
      days: body.days.map((day) => ({ ...day, status: "pending_step1" })) },
  }));
  await open("labor");
  await click("week-include-2026-11-26");
  await click("week-add-row");
  await click("week-resource-0");
  await setValue(find("week-hours-REG-0"), "8");
  await click("week-copy-rows");
  await click("week-open-2026-11-26");
  expect(find("week-hours-REG-0").value).toBe("8");
  await setValue(find("week-hours-REG-0"), "6");
  expect(host.querySelector('[data-testid^="week-select-submit"]')).toBeNull();
  await click("week-review-button");
  expect(mockApi.post.mock.calls.map(([path]) => path)).toEqual(["/transactions/week/preview"]);
  expect(find("week-review").textContent).toContain("14 hours");
  expect(find("week-review").textContent).not.toContain("9001");
  await click("week-submit");
  const [, payload] = mockApi.post.mock.calls[1];
  expect(mockApi.post.mock.calls[1][0]).toBe("/transactions/week");
  expect(payload.request_id).toEqual(mockApi.post.mock.calls[0][1].request_id);
  expect(payload.week_start).toBe("2026-11-23");
  expect(payload.days.map((day) => [day.date, day.lines[0].resource_number, day.lines[0].hours])).toEqual([
    ["2026-11-25", "R", 8], ["2026-11-26", "R", 6],
  ]);
});

test("weekly material plans suggest items without entering quantities", async () => {
  mockApi.get.mockImplementation(async (path) => path === "/plans/material-autofill" ?
    { data: { plan: { id: "plan" }, lines: [{ item_number: "R", planned_qty: 50, used_qty: 10, qty_issued: 40 }] } } : { data: [] });
  await open("material");
  await click("week-load-plan");
  expect(find("week-qty_issued-0").value).toBe("");
  expect(host.textContent).toContain("50 / 10");
  expect(find("week-review-button").disabled).toBe(true);
  expect(mockApi.post).not.toHaveBeenCalled();
});

test.each([false, true])("partial submit preserves the other day and replays an uncertain request (saved first: %s)", async (savedFirst) => {
  let revision = 0;
  let fail = true;
  const stored = new Map();
  mockApi.post.mockImplementation(async (path, body) => {
    if (path.endsWith("/preview")) return { data: { valid: true, conflicts: [], days: body.days.map((day) => ({ date: day.date })) } };
    if (body.action === "submit" && fail) { fail = false; throw new Error("Response interrupted"); }
    expect(body.revision).toBe(revision);
    revision += 1;
    for (const day of body.days) stored.set(day.date, { ...day, status: body.action === "draft" ? "draft" : "pending_step1" });
    return { data: { id: body.id, revision, week_start: body.week_start, status: "draft",
      days: Array.from(stored.values()), editable_dates: Array.from(stored.values()).filter((day) => day.status === "draft").map((day) => day.date) } };
  });
  await open("labor");
  await click("week-include-2026-11-26");
  await click("week-add-row");
  await click("week-resource-0");
  await setValue(find("week-hours-REG-0"), "2");
  await click("week-copy-rows");
  if (savedFirst) await click("week-save");
  await click("week-open-2026-11-26");
  await setValue(find("week-hours-REG-0"), "7");
  await click("week-include-2026-11-26");
  await click("week-review-button");
  await click("week-submit");
  const [draft, submit] = mockApi.post.mock.calls.slice(-2).map(([, body]) => body);
  expect(draft.action).toBe("draft");
  expect(submit.revision).toBe(draft.revision + 1);
  expect(submit.days.map((day) => day.date)).toEqual(["2026-11-25"]);
  expect(stored.get("2026-11-26").lines[0].hours).toBe(7);
  const retry = Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "Check or retry submission");
  await act(async () => retry.click());
  expect(mockApi.post.mock.calls.at(-1)[1]).toEqual(submit);
  expect(stored.get("2026-11-26")).toMatchObject({ status: "draft", lines: [{ hours: 7 }] });
});

test("week arithmetic preserves Monday and actual dates across month boundaries", () => {
  expect(mondayFor("2026-11-01")).toBe("2026-10-26");
  expect(daysInWeek("2026-10-26")).toEqual([
    "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31", "2026-11-01",
  ]);
});

test.each(["labor", "equipment", "material"])("including another date keeps the %s custom calendar on its current page", async (type) => {
  await act(async () => root.render(<EntryWithPeriods type={type} Daily={Daily} />));
  await setValue(find(type + "-entry-period-select"), "custom");
  await setValue(host.querySelector('[aria-label="To date"]'), "2026-12-06");
  await act(async () => Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "Next dates").click());
  await click("week-include-2026-12-06");
  expect(find("week-include-2026-12-06").checked).toBe(true);
  expect(find("week-open-2026-12-02").getAttribute("aria-pressed")).toBe("true");
});
