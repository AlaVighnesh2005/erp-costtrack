import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { AppProvider, isEntryPath, useApp } from "./AppContext";

const mockApi = { get: jest.fn() };
jest.mock("@/lib/api", () => ({ useApi: () => mockApi, today: () => "2026-12-08", clearOracleSession: jest.fn(), errMsg: error => error.message }));
let root, host, context;
const data = { projects: [{ number: "SFI20001", source: "oracle" }], tasks: [], employees: [] };
function Reader() { context = useApp(); return null; }
beforeEach(() => {
  window.history.replaceState({}, "", "/");
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockApi.get.mockReset();
  mockApi.get.mockImplementation(async (url) => {
    if (url === "/bootstrap") return { data: { me: { role: "admin" }, master: data, master_complete: true } };
    if (url === "/master") return { data };
    if (url === "/entry/projects") return { data: { projects: [], source: "oracle" } };
    throw new Error("Unexpected live Oracle dependency: " + url);
  });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("opening the app loads synced master data without waiting for live Oracle", async () => {
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(context.master).toEqual(data);
  expect(context.error).toBeNull();
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual(["/bootstrap"]);
  expect(context.masterComplete).toBe(true);
});

test("a task-only update merges locally without reloading all master data", async () => {
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  await act(async () => context.mergeTasks("SFI20001", [{ project_number: "SFI20001", number: "217" }]));
  expect(context.master.tasks[0].number).toBe("217");
  expect(mockApi.get).toHaveBeenCalledTimes(1);
});

test("entry startup requests just its references and does not fetch the full directory", async () => {
  window.history.replaceState({}, "", "/labor");
  const references = { hour_types: [], reason_codes: [], bonus_rates: [], lookups: [], settings: {} };
  mockApi.get.mockResolvedValueOnce({ data: { me: { role: "foreman" }, master: references, master_complete: false } });
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(mockApi.get.mock.calls[0]).toEqual(["/bootstrap", { params: { entry_only: true, workspace: false,
    entry_type: "labor", work_date: "2026-12-08" } }]);
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual(["/bootstrap", "/entry/projects"]);
  expect(context.master).toEqual(references);
  expect(context.masterComplete).toBe(false);
  expect(context.taskName("P", "1")).toBe("1");
  expect(context.can("labor")).toBe(true);
});

test("a full catalog request is shared and keeps the same data for other pages", async () => {
  mockApi.get.mockResolvedValueOnce({ data: { me: { role: "admin" }, master: { hour_types: [] }, master_complete: false } });
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  let finish;
  mockApi.get.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ data }); }));
  let first, second;
  await act(async () => { first = context.reloadMaster(); second = context.reloadMaster(); });
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual(["/bootstrap", "/master"]);
  expect(context.masterComplete).toBe(false);
  await act(async () => { finish(); await Promise.all([first, second]); });
  expect(context.masterComplete).toBe(true);
  expect(context.master).toEqual(data);
});

test("pending users do not trigger a full catalog fetch", async () => {
  mockApi.get.mockResolvedValueOnce({ data: { me: { role: "pending" }, master: null, master_complete: false } });
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(context.me.role).toBe("pending");
  expect(context.master).toBeNull();
  expect(mockApi.get).toHaveBeenCalledTimes(1);
});

test("the live project read starts before bootstrap finishes and is handed off just once", async () => {
  window.history.replaceState({}, "", "/equipment");
  let finishBootstrap;
  const startup = new Promise(resolve => { finishBootstrap = resolve; });
  const live = Promise.resolve({ data: { projects: [{ number: "CURRENT", name: "Live project" }], checked_at: "current" } });
  mockApi.get.mockReturnValueOnce(startup).mockReturnValueOnce(live);
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(context.me).toBeNull();
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual(["/bootstrap", "/entry/projects"]);
  await act(async () => finishBootstrap({ data: { me: { role: "foreman" }, master: { hour_types: [] }, master_complete: false } }));
  expect(context.entryProjects.projects[0].number).toBe("CURRENT");
  expect(mockApi.get.mock.calls.filter(([url]) => url === "/entry/projects")).toHaveLength(1);
});

test("an early project failure remains a failure for the form while the account can still load", async () => {
  window.history.replaceState({}, "", "/labor");
  const unavailable = new Error("Oracle unavailable");
  mockApi.get.mockResolvedValueOnce({ data: { me: { role: "foreman" }, master: { hour_types: [] }, master_complete: false } })
    .mockRejectedValueOnce(unavailable);
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(context.me.role).toBe("foreman");
  expect(context.error).toBeNull();
  expect(context.entryProjects.error).toBe(unavailable.message);
});

test.each(["pending", "cost_controller"])("%s accounts discard a project request for an entry page they cannot use", async role => {
  window.history.replaceState({}, "", "/labor");
  mockApi.get.mockResolvedValueOnce({ data: { me: { role }, master: role === "pending" ? null : data, master_complete: role !== "pending" } })
    .mockResolvedValueOnce({ data: { projects: [] } });
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  expect(mockApi.get.mock.calls[1][1].signal.aborted).toBe(true);
  expect(context.entryProjects.projects).toEqual([]);
  expect(context.master).toEqual(role === "pending" ? null : data);
});

test("leaving the provider cancels an unfinished project request from that login", async () => {
  window.history.replaceState({}, "", "/material");
  mockApi.get.mockResolvedValueOnce({ data: { me: { role: "foreman" }, master: { hour_types: [] }, master_complete: false } })
    .mockReturnValueOnce(new Promise(() => {}));
  await act(async () => root.render(<AppProvider><Reader /></AppProvider>));
  const request = mockApi.get.mock.calls.find(([url]) => url === "/entry/projects")[1];
  await act(async () => root.render(null));
  expect(request.signal.aborted).toBe(true);
});

test("development Strict Mode does not abort and restart the handed-off project request", async () => {
  window.history.replaceState({}, "", "/equipment");
  let finishProjects, catalog;
  const live = new Promise(resolve => { finishProjects = resolve; });
  mockApi.get.mockImplementation((url) => url === "/bootstrap"
    ? Promise.resolve({ data: { me: { role: "foreman" }, master: { hour_types: [] }, master_complete: false } }) : live);
  function Entry() { catalog = useApp().entryProjects; return null; }
  function Gate() { const app = useApp(); return app.me && app.master ? <Entry /> : null; }
  await act(async () => root.render(<React.StrictMode><AppProvider><Gate /></AppProvider></React.StrictMode>));
  const projectCalls = mockApi.get.mock.calls.filter(([url]) => url === "/entry/projects");
  // The first provider effect is deliberately cleaned up by React. Its second
  // request must survive the later entry-effect replay; no third request starts.
  expect(projectCalls).toHaveLength(2);
  expect(projectCalls[0][1].signal.aborted).toBe(true);
  expect(projectCalls[1][1].signal.aborted).toBe(false);
  await act(async () => finishProjects({ data: { projects: [{ number: "CURRENT" }] } }));
  expect(catalog.projects).toEqual([{ number: "CURRENT" }]);
  expect(catalog.loading).toBe(false);
});

test.each(["/labor", "/equipment", "/material/"])("%s uses entry startup", path => {
  expect(isEntryPath(path)).toBe(true);
});
test.each(["/", "/planning", "/master/employees", "/erp", "/labor-other"])("%s keeps full-page data requirements", path => {
  expect(isEntryPath(path)).toBe(false);
});
