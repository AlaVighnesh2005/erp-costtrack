import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { ProjectTaskFields } from "./common";

const mockApi = { get: jest.fn() }, mockMergeTasks = jest.fn();
let mockMaster, root, host;
jest.mock("@/lib/api", () => ({ useApi: () => mockApi }));
jest.mock("@/context/AppContext", () => ({ useApp: () => ({ master: mockMaster, mergeTasks: mockMergeTasks }) }));
const task = { project_number: "SFI20001", number: "217", name: "Project Close", chargeable: true, lowest_level: true };
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks();
  global.ResizeObserver ||= class { observe() {} unobserve() {} disconnect() {} };
  HTMLElement.prototype.scrollIntoView ||= () => {};
  mockMaster = { projects: [{ number: "SFI20001", name: "FIT3000", source: "oracle", erp_id: "123450987654321987" }], tasks: [task] };
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("synced chargeable tasks are available immediately without an Oracle request", async () => {
  await act(async () => root.render(<ProjectTaskFields value={{ project_number: "SFI20001", task_number: "217" }} onChange={jest.fn()} />));
  expect(host.textContent).toContain("217 - Project Close");
  expect(mockApi.get).not.toHaveBeenCalled();
});

test("missing tasks use one Oracle fallback and merge only those tasks", async () => {
  mockMaster.tasks = [];
  mockApi.get.mockResolvedValue({ data: [task] });
  await act(async () => root.render(<ProjectTaskFields value={{ project_number: "SFI20001", task_number: "" }} onChange={jest.fn()} />));
  expect(mockApi.get).toHaveBeenCalledWith("/oracle/projects/SFI20001/tasks");
  expect(mockApi.get).toHaveBeenCalledTimes(1);
  expect(mockMergeTasks).toHaveBeenCalledWith("SFI20001", [task]);
});

test("project loading is explicit while keeping the existing disabled state and selection behavior", async () => {
  const value = { project_number: "", task_number: "" }, changed = jest.fn();
  await act(async () => root.render(<ProjectTaskFields value={value} onChange={changed} projects={[]} tasks={[]} disabled projectLoading />));
  const picker = host.querySelector('[data-testid="pt-project-select"]');
  expect(picker.disabled).toBe(true);
  expect(picker.textContent).toBe("Loading projects...");
  await act(async () => root.render(<ProjectTaskFields value={value} onChange={changed} projects={mockMaster.projects} tasks={[]} />));
  expect(picker.disabled).toBe(false);
  expect(picker.textContent).toBe("Select project");
  await act(async () => picker.click());
  const search = document.querySelector('[data-testid="pt-project-select-search"]');
  const changeSearch = async (value) => act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(search, value);
    search.dispatchEvent(new Event("input", { bubbles: true }));
  });
  for (const query of ["f", "Fi", "123450987654321987", "sfi"]) {
    await changeSearch(query);
    expect(document.querySelector('[role="option"][data-value="SFI20001"]').textContent).toContain("FIT3000");
    expect(changed).not.toHaveBeenCalled();
  }
  await changeSearch("unavailable");
  expect(document.querySelector('[role="option"]')).toBeNull();
  await changeSearch("FIT3000");
  await act(async () => document.querySelector('[role="option"][data-value="SFI20001"]').click());
  expect(changed).toHaveBeenCalledWith({ project_number: "SFI20001", task_number: "" });
});
