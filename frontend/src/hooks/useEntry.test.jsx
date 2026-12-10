import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { useEntry } from "./useEntry";

const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  useApi: () => mockApi, today: () => "2026-11-13", errMsg: (e) => e.message,
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

let root, host, entry, originalCrypto;
function Harness() {
  entry = useEntry("labor");
  return null;
}
const line = (number) => [{ resource_number: number, hour_type: "REG", hours: 8, present: true }];
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  originalCrypto = Object.getOwnPropertyDescriptor(window, "crypto");
  if (!window.crypto?.getRandomValues) Object.defineProperty(window, "crypto", { configurable: true, value: require("crypto").webcrypto });
  jest.useFakeTimers();
  jest.clearAllMocks();
  mockApi.get.mockResolvedValue({ data: [] });
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => root.render(<Harness />));
  await act(async () => {
    entry.setHeader({ project_number: "SFI20001", task_number: "217", crew_id: "", date: "2026-11-13" });
  });
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  jest.useRealTimers();
  if (originalCrypto) Object.defineProperty(window, "crypto", originalCrypto);
  else delete window.crypto;
});

test("a slow error for employee 5 cannot replace a successful preview for Fiona 5189", async () => {
  const old = deferred(), current = deferred();
  mockApi.post.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
  await act(async () => entry.setLines(line("5")));
  await act(async () => { jest.advanceTimersByTime(350); });
  await act(async () => entry.setLines(line("5189")));
  await act(async () => { jest.advanceTimersByTime(350); });
  await act(async () => current.resolve({ data: { lines: line("5189") } }));
  await act(async () => old.reject(new Error("Employee 5 is not in the Oracle project team for SFI20001")));
  expect(entry.previewError).toBeNull();
  expect(entry.preview.lines[0].resource_number).toBe("5189");
  expect(mockApi.post.mock.calls[0][2].signal.aborted).toBe(true);
});

test("a slow successful preview cannot overwrite the current employee selection", async () => {
  const old = deferred(), current = deferred();
  mockApi.post.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
  await act(async () => entry.setLines(line("5")));
  await act(async () => { jest.advanceTimersByTime(350); });
  await act(async () => entry.setLines(line("5189")));
  await act(async () => { jest.advanceTimersByTime(350); });
  await act(async () => current.resolve({ data: { lines: line("5189") } }));
  await act(async () => old.resolve({ data: { lines: line("5") } }));
  expect(entry.preview.lines[0].resource_number).toBe("5189");
});

test("changing or clearing a selection removes its old validation message immediately", async () => {
  mockApi.post.mockRejectedValueOnce(new Error("Employee 5 is not in the team"));
  await act(async () => entry.setLines(line("5")));
  await act(async () => { jest.advanceTimersByTime(350); });
  expect(entry.previewError).toBe("Employee 5 is not in the team");
  await act(async () => entry.setLines(line("5189")));
  expect(entry.previewError).toBeNull();
  await act(async () => entry.setLines([]));
  expect(entry.preview).toBeNull();
  expect(entry.previewError).toBeNull();
});

test("a Day retry uses the same request ID even after the Oracle context refreshes", async () => {
  mockApi.post.mockRejectedValueOnce(new Error("Response interrupted"))
    .mockResolvedValueOnce({ data: { ref: "LAB-1", status: "pending_step1" } })
    .mockResolvedValueOnce({ data: { ref: "LAB-2", status: "pending_step1" } });
  await act(async () => entry.setLines(line("5189")));
  await act(async () => { expect(await entry.save("submit")).toBe(false); });
  await act(async () => entry.setContextToken("refreshed"));
  await act(async () => { expect(await entry.save("submit")).toBe(true); });

  const [first, retry] = mockApi.post.mock.calls;
  expect(retry[1]).toEqual({ ...first[1], entry_context_token: "refreshed" });
  expect(first[1].request_id).toMatch(/^[0-9a-f-]{36}$/);

  await act(async () => entry.setLines(line("5189")));
  await act(async () => { expect(await entry.save("submit")).toBe(true); });
  expect(mockApi.post.mock.calls[2][1].request_id).not.toBe(first[1].request_id);
});
