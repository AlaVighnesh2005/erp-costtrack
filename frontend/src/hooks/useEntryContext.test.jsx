import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { useEntryContext, useEntryProjects } from "./useEntryContext";

const mockApi = { get: jest.fn() };
jest.mock("@/lib/api", () => ({ useApi: () => mockApi, errMsg: error => error.message }));
let root, host, result;
function Harness({ header, reuseDate, type = "labor" }) { result = useEntryContext(type, header, true, reuseDate); return null; }
function ProjectsHarness({ takeStartup }) { result = useEntryProjects(takeStartup); return null; }
const header = project => ({ project_number: project, task_number: "A", crew_id: "", date: "2026-11-15" });
const data = number => ({ resources: [{ number }], tasks: [], crews: [], messages: [], ready: true, source: "oracle" });
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true; jest.useFakeTimers(); jest.clearAllMocks();
  window.history.replaceState({}, "", "/labor");
  host = document.createElement("div"); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); jest.useRealTimers(); window.history.replaceState({}, "", "/"); });

test("late project response cannot put another project's employees in the picker", async () => {
  const first = deferred(), second = deferred();
  mockApi.get.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  await act(async () => root.render(<Harness header={header("OLD")} />));
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  expect(result.resources).toEqual([]); expect(result.available).toBe(false);
  await act(async () => second.resolve({ data: data("9911") }));
  await act(async () => first.resolve({ data: data("292") }));
  expect(result.resources.map(row => row.number)).toEqual(["9911"]);
  expect(result.available).toBe(true);
  expect(mockApi.get.mock.calls[0][1].signal.aborted).toBe(true);
});

test("changing entry type hides the previous type's resources for the same work date", async () => {
  const equipment = deferred();
  mockApi.get.mockResolvedValueOnce({ data: data("WORKER") }).mockReturnValueOnce(equipment.promise);
  const selection = header("P1");
  await act(async () => root.render(<Harness header={selection} reuseDate />));
  expect(result.resources).toEqual([{ number: "WORKER" }]);

  await act(async () => root.render(<Harness header={selection} reuseDate type="equipment" />));
  expect(result.resources).toEqual([]);
  expect(result.available).toBe(false);
  expect(mockApi.get.mock.calls[1][1].params.type).toBe("equipment");

  await act(async () => equipment.resolve({ data: data("ASSET") }));
  expect(result.resources).toEqual([{ number: "ASSET" }]);
});

test("background refresh removes revoked workers and never overlaps a slow read", async () => {
  const pending = deferred();
  mockApi.get.mockResolvedValueOnce({ data: data("9911") }).mockReturnValueOnce(pending.promise);
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => jest.advanceTimersByTime(60000));
  await act(async () => jest.advanceTimersByTime(180000));
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  expect(result.available).toBe(true);
  expect(result.loading).toBe(false);
  await act(async () => pending.resolve({ data: { ...data("unused"), resources: [], ready: false } }));
  expect(result.resources).toEqual([]); expect(result.available).toBe(false);
});

test("Oracle failure blocks stale options instead of pretending to be refreshed", async () => {
  mockApi.get.mockResolvedValueOnce({ data: data("9911") }).mockRejectedValueOnce(new Error("Oracle unavailable"));
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => result.refresh());
  expect(result.resources).toEqual([]); expect(result.available).toBe(false);
  expect(result.error).toBe("Oracle unavailable");
});

test("a failed refresh remains immediately retryable on focus, even inside the success cooldown", async () => {
  mockApi.get.mockResolvedValueOnce({ data: data("9911") })
    .mockRejectedValueOnce(new Error("Oracle unavailable"))
    .mockResolvedValueOnce({ data: data("9912") });
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => result.refresh());
  expect(result.available).toBe(false);
  await act(async () => window.dispatchEvent(new Event("focus")));
  expect(mockApi.get).toHaveBeenCalledTimes(3);
  expect(result.error).toBeNull();
  expect(result.resources.map(row => row.number)).toEqual(["9912"]);
});

test("quick tab switches keep fresh context without a spinner; manual refresh still checks immediately", async () => {
  mockApi.get.mockResolvedValue({ data: data("9911") });
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => {
    jest.advanceTimersByTime(10000);
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(mockApi.get).toHaveBeenCalledTimes(1);
  expect(result.available).toBe(true);
  expect(result.loading).toBe(false);
  await act(async () => result.refresh());
  expect(mockApi.get).toHaveBeenCalledTimes(2);
});

test("a stale focus check coalesces focus events and resets the periodic timer after completion", async () => {
  const pending = deferred();
  mockApi.get.mockResolvedValueOnce({ data: data("9911") }).mockReturnValueOnce(pending.promise)
    .mockResolvedValue({ data: data("9912") });
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => {
    jest.advanceTimersByTime(31000);
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  await act(async () => jest.advanceTimersByTime(29000));
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  await act(async () => pending.resolve({ data: data("9912") }));
  await act(async () => jest.advanceTimersByTime(59999));
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  await act(async () => jest.advanceTimersByTime(1));
  expect(mockApi.get).toHaveBeenCalledTimes(3);
});

test("periodic refresh remains live in a hidden tab and returning reuses its recent check", async () => {
  const visibility = jest.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  mockApi.get.mockResolvedValueOnce({ data: data("9911") })
    .mockResolvedValue({ data: { ...data("unused"), resources: [], ready: false } });
  try {
    await act(async () => root.render(<Harness header={header("CURRENT")} />));
    visibility.mockReturnValue("hidden");
    for (let interval = 0; interval < 3; interval += 1) {
      await act(async () => jest.advanceTimersByTime(60000));
    }
    expect(mockApi.get).toHaveBeenCalledTimes(4);
    visibility.mockReturnValue("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("focus"));
    });
    expect(mockApi.get).toHaveBeenCalledTimes(4);
    expect(result.resources).toEqual([]);
    expect(result.available).toBe(false);
  } finally { visibility.mockRestore(); }
});

test("changing the work date bypasses the focus cooldown and hides the previous date's choices", async () => {
  const pending = deferred();
  mockApi.get.mockResolvedValueOnce({ data: data("9911") }).mockReturnValueOnce(pending.promise);
  await act(async () => root.render(<Harness header={header("CURRENT")} />));
  await act(async () => root.render(<Harness header={{ ...header("CURRENT"), date: "2026-11-16" }} />));
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  expect(mockApi.get.mock.calls[1][1].params.date).toBe("2026-11-16");
  expect(result.resources).toEqual([]);
  expect(result.available).toBe(false);
  await act(async () => pending.resolve({ data: data("9912") }));
  expect(result.resources.map(row => row.number)).toEqual(["9912"]);
});

test("project lists share the focus cooldown, retain periodic polling, and allow explicit immediate refresh", async () => {
  const visibility = jest.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const previous = window.location.pathname;
  window.history.replaceState({}, "", "/labor");
  mockApi.get.mockResolvedValue({ data: { projects: [{ number: "P1" }], source: "oracle" } });
  try {
    await act(async () => root.render(<ProjectsHarness />));
    await act(async () => window.dispatchEvent(new Event("focus")));
    expect(mockApi.get).toHaveBeenCalledTimes(1);
    await act(async () => jest.advanceTimersByTime(60000));
    expect(mockApi.get).toHaveBeenCalledTimes(2);
    visibility.mockReturnValue("hidden");
    await act(async () => jest.advanceTimersByTime(60000));
    expect(mockApi.get).toHaveBeenCalledTimes(2);
    visibility.mockReturnValue("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("focus"));
    });
    expect(mockApi.get).toHaveBeenCalledTimes(3);
    await act(async () => result.refresh());
    expect(mockApi.get).toHaveBeenCalledTimes(4);
    expect(result.projects).toEqual([{ number: "P1" }]);
    mockApi.get.mockRejectedValueOnce(new Error("Project lookup unavailable"));
    await act(async () => result.refresh());
    expect(result.error).toBe("Project lookup unavailable");
    mockApi.get.mockResolvedValueOnce({ data: { projects: [{ number: "P2" }], source: "oracle" } });
    await act(async () => window.dispatchEvent(new Event("focus")));
    expect(mockApi.get).toHaveBeenCalledTimes(6);
    expect(result.error).toBeNull();
    expect(result.projects).toEqual([{ number: "P2" }]);
    window.history.replaceState({}, "", "/erp");
    await act(async () => jest.advanceTimersByTime(60000));
    expect(mockApi.get).toHaveBeenCalledTimes(6);
  } finally {
    window.history.replaceState({}, "", previous);
    visibility.mockRestore();
  }
});

test("projects consume the startup live read without repeating it; manual refresh stays live", async () => {
  const pending = deferred(), controller = new AbortController();
  const take = jest.fn().mockReturnValueOnce({ promise: pending.promise, controller });
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  expect(result.loading).toBe(true);
  expect(mockApi.get).not.toHaveBeenCalled();
  await act(async () => pending.resolve({ data: { projects: [{ number: "P1" }], checked_at: "first" } }));
  expect(result.projects).toEqual([{ number: "P1" }]);
  expect(result.loading).toBe(false);
  mockApi.get.mockResolvedValueOnce({ data: { projects: [{ number: "P2" }], checked_at: "fresh" } });
  await act(async () => result.refresh());
  expect(mockApi.get).toHaveBeenCalledTimes(1);
  expect(result.projects).toEqual([{ number: "P2" }]);
  expect(result.checked_at).toBe("fresh");
  expect(take).toHaveBeenCalledTimes(1);
});

test("a failed startup project read displays its error and can be retried immediately", async () => {
  const take = jest.fn().mockReturnValueOnce({ promise: Promise.reject(new Error("Live projects unavailable")), controller: new AbortController() });
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  expect(result.error).toBe("Live projects unavailable");
  expect(result.projects).toEqual([]);
  mockApi.get.mockResolvedValueOnce({ data: { projects: [{ number: "RECOVERED" }] } });
  await act(async () => result.refresh());
  expect(result.error).toBeNull();
  expect(result.projects).toEqual([{ number: "RECOVERED" }]);
});

test("unmounting cancels a handed-off project read and a later mount starts a fresh read", async () => {
  const first = deferred(), controller = new AbortController();
  const take = jest.fn().mockReturnValueOnce({ promise: first.promise, controller });
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  await act(async () => root.render(null));
  expect(controller.signal.aborted).toBe(true);
  mockApi.get.mockResolvedValueOnce({ data: { projects: [{ number: "NEW" }] } });
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  await act(async () => first.resolve({ data: { projects: [{ number: "OLD" }] } }));
  expect(result.projects).toEqual([{ number: "NEW" }]);
  expect(mockApi.get).toHaveBeenCalledTimes(1);
});

test("a project handoff retains the original live-check refresh deadline", async () => {
  const checked = Date.now() - 20000;
  const take = jest.fn().mockReturnValueOnce({ promise: Promise.resolve({ data: { projects: [{ number: "P1" }] } }),
    controller: new AbortController(), completedAt: () => checked });
  mockApi.get.mockResolvedValue({ data: { projects: [{ number: "P2" }] } });
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  expect(result.projects).toEqual([{ number: "P1" }]);
  await act(async () => jest.advanceTimersByTime(39999));
  expect(mockApi.get).not.toHaveBeenCalled();
  await act(async () => jest.advanceTimersByTime(1));
  expect(mockApi.get).toHaveBeenCalledTimes(1);
  expect(result.projects).toEqual([{ number: "P2" }]);
});

test("a slow bootstrap cannot publish a project list older than its refresh interval", async () => {
  const checked = Date.now() - 60001, fresh = deferred();
  const take = jest.fn().mockReturnValueOnce({ promise: Promise.resolve({ data: { projects: [{ number: "OLD" }] } }),
    controller: new AbortController(), completedAt: () => checked });
  mockApi.get.mockReturnValueOnce(fresh.promise);
  await act(async () => root.render(<ProjectsHarness takeStartup={take} />));
  expect(result.loading).toBe(true);
  expect(result.projects).toEqual([]);
  expect(mockApi.get).toHaveBeenCalledTimes(1);
  await act(async () => fresh.resolve({ data: { projects: [{ number: "CURRENT" }] } }));
  expect(result.projects).toEqual([{ number: "CURRENT" }]);
  expect(result.loading).toBe(false);
});

test("switching back to a recently checked date reuses that date's verified choices", async () => {
  mockApi.get.mockResolvedValueOnce({ data: data("MONDAY") })
    .mockResolvedValueOnce({ data: data("TUESDAY") }).mockResolvedValueOnce({ data: data("REFRESHED") });
  const monday = header("P1");
  const tuesday = { ...monday, date: "2026-11-16" };
  await act(async () => root.render(<Harness header={monday} reuseDate />));
  await act(async () => root.render(<Harness header={tuesday} reuseDate />));
  expect(result.resources[0].number).toBe("TUESDAY");
  await act(async () => root.render(<Harness header={monday} reuseDate />));
  expect(result.resources[0].number).toBe("MONDAY");
  expect(result.loading).toBe(false);
  expect(mockApi.get).toHaveBeenCalledTimes(2);
  await act(async () => result.refresh());
  expect(mockApi.get.mock.calls[2][1].params.refresh).toBe(true);
  expect(result.resources[0].number).toBe("REFRESHED");
});
