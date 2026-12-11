import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { toast } from "sonner";
import AutoSendSettings, { ProjectAutoSend } from "./AutoSendSettings";

const mockApi = { get: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ useApi: () => mockApi, errMsg: (error) => error.message }));
jest.mock("@/context/AppContext", () => ({ useApp: () => ({ can: () => true }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/ui/dialog", () => ({
  Dialog: ({ open, children }) => open ? <section role="dialog">{children}</section> : null,
  DialogContent: ({ children }) => <div>{children}</div>,
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <h2>{children}</h2>,
  DialogDescription: ({ children }) => <p>{children}</p>,
}));

const project = { number: "QA-LINKED", name: "Linked project", source: "oracle" };
const preferences = {
  project_enabled: true, project_send_time: "18:00", project_time_zone: "UTC",
  enabled: true, send_time: "17:15", time_zone: "Europe/London",
  date_times: { "2026-12-06": "16:30" }, worker_state: "offline", next_run_at: null,
};
const policy = { enabled: true, send_time: "18:00", time_zone: "UTC", worker_state: "ready" };
let host, root;

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  jest.resetAllMocks();
  HTMLElement.prototype.scrollIntoView = jest.fn();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  delete HTMLElement.prototype.scrollIntoView;
});

const render = (element) => act(async () => root.render(element));
const click = (element) => act(async () => element.click());
const button = (label) => [...host.querySelectorAll("button")].find((el) => el.textContent.trim() === label);
const changeTime = (input, value) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

test("the project link looks up its project even when the master picker list has yet to include it", async () => {
  let resolveSchedule;
  mockApi.get.mockImplementation(() => new Promise((resolve) => { resolveSchedule = resolve; }));
  await render(<ProjectAutoSend projects={[]} initialProject={project.number} />);
  const picker = host.querySelector('[aria-label="Oracle project for automatic sending"]');
  expect(picker.textContent).toContain(project.number);
  expect(host.textContent).toContain("Checking the project schedule");
  expect(mockApi.get).toHaveBeenCalledWith(`/erp/auto-send/projects/${project.number}`, expect.any(Object));

  await act(async () => resolveSchedule({ data: policy }));
  expect(host.textContent).toContain("Worker ready");
  await render(<ProjectAutoSend projects={[project]} initialProject={project.number} />);
  expect(picker.textContent).toContain(project.name);
  expect(mockApi.get).toHaveBeenCalledTimes(1);
});

test("a project link reports a failed lookup with the requested project number", async () => {
  mockApi.get.mockRejectedValue(new Error("Choose an active Oracle project."));
  await render(<ProjectAutoSend projects={[]} initialProject="QA-MISSING" />);
  expect(host.querySelector('[role="alert"]').textContent).toContain("QA-MISSING");
  expect(host.querySelector('[role="alert"]').textContent).toContain("Choose an active Oracle project.");
  expect(button("Retry")).toBeDefined();
  expect(button("Save project schedule")).toBeUndefined();
});

test("failed refreshes replace stale worker status and a successful retry preserves the unsaved form", async () => {
  let rejectRefresh;
  mockApi.get
    .mockResolvedValueOnce({ data: { ...policy, worker_state: "offline" } })
    .mockImplementationOnce(() => new Promise((resolve, reject) => { rejectRefresh = reject; }))
    .mockResolvedValueOnce({ data: policy });
  await render(<ProjectAutoSend projects={[project]} initialProject={project.number} />);
  expect(host.textContent).toContain("Automatic sending is offline");
  await changeTime(host.querySelector('input[aria-label="Send time"]'), "19:30");
  await click(button("Refresh worker status"));
  expect(host.textContent).toContain("Checking the project schedule");
  expect(host.textContent).not.toContain("worker is offline");
  await act(async () => rejectRefresh(new Error("Connection interrupted")));
  expect(host.querySelector('[role="alert"]').textContent).toContain("Connection interrupted");
  expect(button("Save project schedule")).toBeUndefined();

  await click(button("Retry"));
  expect(host.querySelector('[role="alert"]')).toBeNull();
  expect(host.textContent).toContain("Worker ready");
  expect(host.querySelector('input[aria-label="Send time"]').value).toBe("19:30");
});

test("personal opt-out works after clearing the time and retains the saved schedule", async () => {
  const workDates = Array.from({ length: 9 }, (_, i) => `2026-12-0${9 - i}`);
  mockApi.get.mockResolvedValue({ data: preferences });
  mockApi.put.mockResolvedValue({ data: { ...preferences, enabled: false } });
  await render(<AutoSendSettings project={project.number} projects={[project]} workDates={workDates} />);
  expect(host.textContent).toContain("Saved schedule 5:15 PM · Europe/London · Next cutoff unavailable");
  await click(button("Edit schedule"));
  const dialog = host.querySelector('[role="dialog"]');
  expect(dialog.textContent).toContain("2026-12-01 at 5:15 PM");
  expect(dialog.textContent).toContain("+2 more");
  await changeTime(dialog.querySelector('input[aria-label="Send time"]'), "");
  expect(button("Save schedule").disabled).toBe(true);
  await click(dialog.querySelector('input[type="checkbox"]'));
  expect(button("Save schedule").disabled).toBe(false);
  await click(button("Save schedule"));

  expect(mockApi.put).toHaveBeenCalledWith(`/erp/auto-send/preferences/${project.number}`, {
    enabled: false, send_time: preferences.send_time, time_zone: preferences.time_zone,
    date_times: preferences.date_times, include_existing: false,
  });
  expect(host.textContent).toContain("Automatic sending off");
  expect(toast.success).toHaveBeenCalledWith(`Automatic sending turned off for ${project.number}`);
});

test("a project can only be enabled when its worker is ready", async () => {
  mockApi.get
    .mockResolvedValueOnce({ data: { ...policy, enabled: false, worker_state: "offline" } })
    .mockResolvedValueOnce({ data: { ...policy, enabled: false } });
  mockApi.put.mockResolvedValue({ data: policy });
  await render(<ProjectAutoSend projects={[project]} initialProject={project.number} />);
  await click(host.querySelector('input[type="checkbox"]'));
  expect(button("Save project schedule").disabled).toBe(true);
  expect(host.textContent).toContain("Refresh the status when the connection is ready");
  await click(button("Save project schedule"));
  expect(mockApi.put).not.toHaveBeenCalled();

  await click(button("Refresh worker status"));
  expect(button("Save project schedule").disabled).toBe(false);
  await click(button("Save project schedule"));
  expect(mockApi.put).toHaveBeenCalledWith(`/erp/auto-send/projects/${project.number}`, {
    enabled: true, send_time: "18:00", time_zone: "UTC",
  });
});

test("first-time ERP opt-in sends the backlog selection and explains OAuth readiness", async () => {
  const personal = { enabled: false, queued_before_enablement: 2, queued_for_review: 1 };
  const worker = { ...policy, enabled: false, auth_mode: "user_assertion", personal };
  mockApi.get.mockResolvedValue({ data: worker });
  mockApi.put.mockResolvedValue({ data: { ...worker, enabled: true, personal: { enabled: true } } });
  await render(<ProjectAutoSend projects={[project]} initialProject={project.number} />);
  expect(host.textContent).toContain("Oracle endpoints reachable. Your Oracle access is checked when sending.");
  expect(host.textContent).toContain("1 queued cost line needs a Cost Controller");
  const backlog = host.querySelector('input[type="checkbox"]');
  expect(backlog.checked).toBe(false);
  await click(backlog);
  await click(button("Turn on automatic sending"));
  expect(mockApi.put).toHaveBeenCalledWith(`/erp/auto-send/projects/${project.number}`, {
    send_time: "18:00", time_zone: "UTC", enabled: true, start_my_schedule: true, include_existing: true,
  });
});

test("an active schedule explains why queued costs with an unverified Oracle destination cannot send", async () => {
  mockApi.get.mockResolvedValue({ data: { ...policy, auth_mode: "personal",
    personal: { ...preferences, worker_state: "ready" },
    work: { queued: 0, in_review: 0, needs_destination_review: 2 },
  } });
  await render(<ProjectAutoSend projects={[project]} initialProject={project.number} />);

  expect(host.textContent).toContain("2 of your approved cost lines need Oracle destination verification");
  expect(host.textContent).not.toContain("no approved costs ready");
  expect(host.textContent).not.toContain("Open Planning");
  expect(button("Update my schedule").disabled).toBe(false);
});

test("reconnecting an enabled personal schedule can include eligible queued costs", async () => {
  const reconnect = { ...preferences, identity_changed: true, queued_before_enablement: 1, queued_for_review: 2 };
  mockApi.get.mockResolvedValue({ data: reconnect });
  mockApi.put.mockResolvedValue({ data: preferences });
  await render(<AutoSendSettings project={project.number} projects={[project]} workDates={[]} />);
  await click(button("Edit schedule"));
  const dialog = host.querySelector('[role="dialog"]');
  const backlog = [...dialog.querySelectorAll('input[type="checkbox"]')].find((input) =>
    input.parentElement.textContent.includes("already-approved"));
  expect(backlog.checked).toBe(false);
  expect(dialog.textContent).toContain("2 queued cost lines need a Cost Controller");
  await click(backlog);
  await click(button("Save schedule"));
  expect(mockApi.put).toHaveBeenCalledWith(`/erp/auto-send/preferences/${project.number}`, {
    enabled: true, send_time: preferences.send_time, time_zone: preferences.time_zone,
    date_times: preferences.date_times, include_existing: true,
  });
});
