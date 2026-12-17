import React, { act } from "react";
import { createRoot } from "react-dom/client";
import ErpSync from "./ErpSync";
import { toast } from "sonner";

const mockApi = { get: jest.fn(), post: jest.fn() };
const mockReloadMaster = jest.fn();
jest.mock("@/lib/api", () => ({
  useApi: () => mockApi, errMsg: (e) => e.message, usd: (n) => `$${n}`, today: () => "2026-12-04",
}));
jest.mock("@/context/AppContext", () => ({
  useApp: () => ({ me: { role: "admin" }, master: {}, reloadMaster: mockReloadMaster }),
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("react-router-dom", () => ({
  useLocation: () => ({ search: "" }),
  Link: ({ to, children, ...props }) => <a href={to} {...props}>{children}</a>,
}));

let host, root, batch, complete;
const previewLines = Array.from({ length: 5 }, (_, index) => ({ id: `line-${index}`, ref: `CB-${index}`, work_date: "2026-11-13" }));
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  jest.useFakeTimers();
  jest.clearAllMocks();
  batch = null;
  complete = false;
  mockApi.get.mockImplementation(async (url) => {
    if (url === "/erp/status") return { data: {
      connected: true, base_url: "https://oracle.example", counts: {
        queued: batch ? 0 : 5, processing: batch && !complete ? 5 : 0,
        sent: complete ? 5 : 0, error: 0,
      },
    } };
    if (url === "/erp/batches") return { data: batch ? [{
      ...batch, status: complete ? "success" : "running", ok: complete ? 5 : 0,
    }] : [] };
    if (url === "/erp/push-preview") return { data: previewLines };
    return { data: [] };
  });
  mockApi.post.mockImplementation(async () => {
    batch = { id: "push-1", direction: "push", entity: "unprocessedProjectCosts",
      status: "running", count: 5, ok: 0, failed: 0, started_at: "2026-11-13T09:00:00Z" };
    return { status: 202, data: batch };
  });
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: jest.fn().mockResolvedValue(undefined) } });
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

const confirmPush = async () => {
  await act(async () => document.querySelector('[data-testid="erp-confirm-push"]').click());
};
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  jest.useRealTimers();
});

test("a 202 push shows progress, polls counts, and reports completion without a master-sync toast", async () => {
  await act(async () => root.render(<ErpSync />));
  const push = host.querySelector('[data-testid="erp-push-batches-btn"]');
  expect(push.disabled).toBe(false);
  await act(async () => push.dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(mockApi.post).not.toHaveBeenCalled();
  await confirmPush();
  expect(mockApi.post).toHaveBeenCalledWith("/erp/push", { cost_ids: previewLines.map((line) => line.id) });
  expect(push.disabled).toBe(true);
  expect(push.textContent).toContain("Pushing to Oracle");
  expect(host.querySelector('[data-testid="erp-count-processing"]').textContent).toBe("5");
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("push started for 5"));
  complete = true;
  await act(async () => { jest.advanceTimersByTime(4000); });
  expect(host.querySelector('[data-testid="erp-count-sent"]').textContent).toBe("5");
  expect(toast.success).toHaveBeenCalledWith("Oracle push finished: 5/5 accepted");
  expect(mockReloadMaster).not.toHaveBeenCalled();
});

test("a polling failure is reported and polling continues", async () => {
  await act(async () => root.render(<ErpSync />));
  await act(async () => host.querySelector('[data-testid="erp-push-batches-btn"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  await confirmPush();
  mockApi.get.mockRejectedValueOnce(new Error("Connection interrupted"));
  await act(async () => { jest.advanceTimersByTime(4000); });
  expect(toast.error).toHaveBeenCalledWith("Connection interrupted");
  complete = true;
  await act(async () => { jest.advanceTimersByTime(8000); });
  expect(host.querySelector('[data-testid="erp-count-sent"]').textContent).toBe("5");
});

test("slow polling never overlaps or reloads setup mappings", async () => {
  await act(async () => root.render(<ErpSync />));
  await act(async () => host.querySelector('[data-testid="erp-push-batches-btn"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  await confirmPush();
  const original = mockApi.get.getMockImplementation();
  let finish;
  mockApi.get.mockImplementation((url, options) => url === "/erp/batches"
    ? new Promise((resolve) => { finish = () => resolve({ data: [{ ...batch, status: "running" }] }); })
    : original(url, options));
  mockApi.get.mockClear();
  await act(async () => { jest.advanceTimersByTime(4000); });
  await act(async () => { jest.advanceTimersByTime(20000); });
  expect(mockApi.get.mock.calls.filter(([url]) => url === "/erp/batches")).toHaveLength(1);
  await act(async () => finish());
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual([
    "/erp/batches", "/erp/status", "/erp/cost-transactions",
  ]);
});

test("a pull shows progress without loading costs and opens the records for the selected batch", async () => {
  const originalGet = mockApi.get.getMockImplementation();
  mockApi.get.mockImplementation(async (url, config) => {
    if (url === "/erp/batches" && batch) return { data: [{ ...batch, status: complete ? "success" : "running", count: complete ? 101 : 0 }] };
    if (url === "/erp/batches/pull-1/synced-records") return { data: {
      columns: [["number", "Project #"], ["name", "Project"]], total: 101, page_size: 100,
      records: [{ number: config.params.page === 1 ? "PRJ-001" : "PRJ-101", name: "Synced project" }],
    } };
    return originalGet(url, config);
  });
  mockApi.post.mockImplementation(async () => {
    batch = { id: "pull-1", direction: "pull", entity: "projects", status: "running", count: 0 };
    return { data: [batch] };
  });
  await act(async () => root.render(<ErpSync />));
  mockApi.get.mockClear();
  await act(async () => host.querySelector('[data-testid="erp-sync-projects-btn"]').click());
  expect(mockApi.post).toHaveBeenCalledWith("/erp/sync", { entities: ["projects"] });
  expect(host.querySelector('[aria-label="View synced records for Projects"]')).toBeNull();
  expect(mockApi.get).not.toHaveBeenCalled();

  complete = true;
  await act(async () => { jest.advanceTimersByTime(4000); });
  expect(mockApi.get.mock.calls.map(([url]) => url)).toEqual(["/erp/batches"]);
  expect(mockReloadMaster).toHaveBeenCalledTimes(1);
  expect(host.textContent).toContain("101 records saved");

  await act(async () => host.querySelector('[aria-label="View synced records for Projects"]').click());
  expect(document.querySelector('[data-testid="erp-pull-records-table"]').textContent).toContain("PRJ-001");
  expect(document.querySelector('[href="/master/projects?source=erp"]')).not.toBeNull();
  await act(async () => Array.from(document.querySelectorAll('[role="dialog"] button'))
    .find((button) => button.textContent === "Next").click());
  expect(document.querySelector('[data-testid="erp-pull-records-table"]').textContent).toContain("PRJ-101");
});

test("failed lines are retried explicitly without changing the normal push request", async () => {
  const originalGet = mockApi.get.getMockImplementation();
  mockApi.get.mockImplementation(async (url) => {
    const result = await originalGet(url);
    if (url === "/erp/status") result.data.counts.error = 8;
    return result;
  });
  await act(async () => root.render(<ErpSync />));
  const retry = host.querySelector('[data-testid="erp-retry-errors-btn"]');
  expect(retry.textContent).toBe("Retry 8 failed lines");
  await act(async () => retry.dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(mockApi.post).toHaveBeenCalledWith("/erp/push", { retry_errors: true });
});

test("an uncertain Oracle result allows checking the reference and withholds retry", async () => {
  withCosts([costLine({ ref: "CB-EQP-00005-1", status: "error", oracle_status: "unconfirmed", attempts: 1, resend_held: true,
    response: { status: 0, body: "ReadTimeout('')", outcome_unknown: true } })]);
  await act(async () => root.render(<ErpSync />));
  expect(host.textContent).toContain("Waiting for Oracle confirmation");
  expect(host.querySelector('[data-testid="erp-retry-line-CB-EQP-00005-1"]')).toBeNull();
  await act(async () => host.querySelector('[data-testid="erp-check-CB-EQP-00005-1"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(mockApi.post).toHaveBeenCalledWith("/erp/reconcile", { force: true, cost_ids: ["cost-1"] });
  expect(mockApi.post.mock.calls.some(([path]) => path === "/erp/push")).toBe(false);
});

test("checking a historical received line uses a read-only result check rather than the push endpoint", async () => {
  withCosts([costLine({ attempts: 0, oracle_status: "received" })]);
  mockApi.post.mockResolvedValue({ status: 202, data: { id: "check-1", direction: "check", count: 1, status: "running" } });
  await act(async () => root.render(<ErpSync />));
  await act(async () => host.querySelector('[data-testid="erp-check-CB-LAB-00016-1"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(mockApi.post.mock.calls).toEqual([["/erp/reconcile", { force: true, cost_ids: ["cost-1"] }]]);
  expect(toast.success).toHaveBeenCalledWith("Checking 1 Oracle results. This does not resend costs.");
});

test("automatic result checks resume on visibility and recover from a transient failure without resending costs", async () => {
  complete = true;
  withCosts([costLine({ oracle_status: "received" })]);
  const visibility = jest.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  mockApi.post.mockRejectedValueOnce(new Error("Temporary lookup failure"))
    .mockResolvedValue({ status: 202, data: { id: null, direction: "check", status: "success", count: 0 } });
  try {
    await act(async () => root.render(<ErpSync />));
    await act(async () => { jest.advanceTimersByTime(60000); });
    expect(mockApi.post).not.toHaveBeenCalled();
    visibility.mockReturnValue("visible");
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    await act(async () => { jest.advanceTimersByTime(15000); });
    expect(mockApi.post.mock.calls).toEqual([["/erp/reconcile", { force: false, received_only: true }]]);
    await act(async () => { jest.advanceTimersByTime(60000); });
    expect(mockApi.post.mock.calls).toEqual([
      ["/erp/reconcile", { force: false, received_only: true }], ["/erp/reconcile", { force: false, received_only: true }],
    ]);
    expect(toast.error).not.toHaveBeenCalled();
  } finally { visibility.mockRestore(); }
});

test("a running Oracle status check shows progress and allows one retry of available failed lines", async () => {
  const originalGet = mockApi.get.getMockImplementation();
  mockApi.get.mockImplementation(async (url) => {
    if (url === "/erp/batches") return { data: [{ id: "check-1", direction: "check", status: "running", count: 25, ok: 4, failed: 1 }] };
    const result = await originalGet(url);
    if (url === "/erp/status") Object.assign(result.data.counts, { sent: 25, error: 10, retryable_error: 10 });
    return result;
  });
  let finishRetry;
  mockApi.post.mockImplementation(() => new Promise((resolve) => { finishRetry = resolve; }));
  await act(async () => root.render(<ErpSync />));

  const check = host.querySelector('[data-testid="erp-check-results-btn"]');
  const retry = host.querySelector('[data-testid="erp-retry-errors-btn"]');
  expect(check.textContent).toContain("5/25");
  expect(check.disabled).toBe(true);
  expect(retry.disabled).toBe(false);
  await act(async () => {
    for (let count = 0; count < 10; count += 1) retry.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
  expect(mockApi.post.mock.calls).toEqual([["/erp/push", { retry_errors: true }]]);
  expect(retry.disabled).toBe(true);
  expect(retry.textContent).toContain("Starting retry");
  await act(async () => finishRetry({ data: { count: 10 } }));
});

test("an Oracle rejection explains the correction and offers status checking without a misleading resend", async () => {
  withCosts([costLine({ attempts: 1, status: "error", oracle_status: "needs_correction",
    response: { ok: false, parsed_issue: { code: "ORACLE_EXISTING_COST_REJECTED", title: "Oracle Cost Needs Correction",
      message: "Correct the existing transaction in Oracle." } } })]);
  await act(async () => root.render(<ErpSync />));
  expect(host.textContent).toContain("Oracle already has this reference");
  expect(host.querySelector('[data-testid="erp-check-CB-LAB-00016-1"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="erp-retry-line-CB-LAB-00016-1"]')).toBeNull();
  expect(mockApi.post).not.toHaveBeenCalled();
});

test("final Oracle references stay exact beside the original receipt and remain searchable", async () => {
  withCosts([costLine({ status: "imported", oracle_status: "imported", oracle_final_reference: "9007199254740993123" })]);
  await act(async () => root.render(<ErpSync />));
  expect(host.querySelector('[data-testid="erp-final-reference-CB-LAB-00016-1"]').textContent).toBe("9007199254740993123");
  expect(host.querySelector('[data-testid="erp-oracle-reference-CB-LAB-00016-1"]').textContent).toBe("300000353259335");
  expect(host.textContent).toContain("Available in Oracle Project Costs");
  await act(async () => setControl(host.querySelector('[data-testid="erp-reference-search"]'), "9007199254740993123"));
  expect(host.querySelector('[data-testid="erp-cost-row-CB-LAB-00016-1"]')).not.toBeNull();
});

test("demo date adjustments show the real source date beside the Oracle date", async () => {
  const originalGet = mockApi.get.getMockImplementation();
  mockApi.get.mockImplementation(async (url) => url === "/erp/cost-transactions" ? { data: [{
    id: "line-1", ref: "CB-LAB-1", kind: "project_cost", status: "sent", amount: 480,
    payload: { ProjectNumber: "SFI20001", TaskNumber: "217", ExpenditureItemDate: "2019-03-30",
      CostBridgeSourceExpenditureItemDate: "2026-11-13" }, response: { ok: true, status: 201 },
  }] } : originalGet(url));
  await act(async () => root.render(<ErpSync />));
  expect(host.textContent).toContain("Demo date: 2026-11-13 → 2019-03-30 in Oracle");
});

const costLine = (overrides = {}) => ({
  id: "cost-1", ref: "CB-LAB-00016-1", kind: "project_cost", status: "sent", amount: 480,
  payload: { ProjectNumber: "SFI20001", TaskNumber: "217", PersonNumber: "5189", Quantity: 8,
    UnitOfMeasure: "Hours", OriginalTransactionReference: "CB-LAB-00016-1", ExpenditureItemDate: "2019-03-30" },
  response: { ok: true, status: 201, body: { UnprocessedTransactionReferenceId: 300000353259335, ExpenditureBatch: "CB_BATCH_CB-LAB-00016-1" } },
  ...overrides,
});
function withCosts(costs) {
  const original = mockApi.get.getMockImplementation();
  mockApi.get.mockImplementation(async (url, config) => url === "/erp/cost-transactions" ? { data: costs } : original(url, config));
}
function setControl(element, value) {
  const prototype = element.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(prototype, "value").set.call(element, value);
  element.dispatchEvent(new Event(element.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
}

test("Oracle references are displayed exactly and copied without rounding", async () => {
  withCosts([costLine({ oracle_unprocessed_reference: "9007199254740993123" })]);
  await act(async () => root.render(<ErpSync />));
  const cell = host.querySelector('[data-testid="erp-oracle-reference-CB-LAB-00016-1"]');
  expect(cell.textContent).toBe("9007199254740993123");
  const row = host.querySelector('[data-testid="erp-cost-row-CB-LAB-00016-1"]');
  await act(async () => row.querySelector('button[title="Copy Oracle reference"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(navigator.clipboard.writeText).toHaveBeenCalledWith("9007199254740993123");
  expect(toast.success).toHaveBeenCalledWith("Oracle reference copied");
});

test("search matches Oracle IDs and CostBridge references without hiding the batch log", async () => {
  withCosts([costLine(), costLine({ id: "cost-2", ref: "CB-LAB-OTHER-1", status: "queued", response: null })]);
  await act(async () => root.render(<ErpSync />));
  const search = host.querySelector('[data-testid="erp-reference-search"]');
  await act(async () => setControl(search, "300000353259335"));
  expect(host.querySelector('[data-testid="erp-cost-row-CB-LAB-00016-1"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="erp-cost-row-CB-LAB-OTHER-1"]')).toBeNull();
  await act(async () => setControl(search, "cb-lab-other"));
  expect(host.querySelector('[data-testid="erp-cost-row-CB-LAB-OTHER-1"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="erp-cost-row-CB-LAB-00016-1"]')).toBeNull();
  await act(async () => setControl(search, "not-a-reference"));
  await act(async () => { jest.advanceTimersByTime(250); });
  expect(host.textContent).toContain("No cost lines match this reference");
  expect(host.textContent).toContain("Batch log");
});

test("pending or missing IDs never substitute a CostBridge or imported-cost identifier", async () => {
  withCosts([costLine({ response: null, status: "queued" }), costLine({
    id: "imported-1", ref: "CB-LAB-IMPORTED-1", response: { ok: true, imported: true, body: { ExpenditureItemId: 123 } },
  })]);
  await act(async () => root.render(<ErpSync />));
  expect(host.querySelector('[data-testid="erp-oracle-reference-CB-LAB-00016-1"]').textContent).toBe("Awaiting Oracle");
  expect(host.querySelector('[data-testid="erp-oracle-reference-CB-LAB-IMPORTED-1"]').textContent).toBe("Not returned");
});

test("payload detail displays the Oracle reference and actual expenditure batch", async () => {
  withCosts([costLine()]);
  await act(async () => root.render(<ErpSync />));
  await act(async () => host.querySelector('[data-testid="erp-payload-btn-CB-LAB-00016-1"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(document.querySelector('[data-testid="erp-detail-oracle-reference"]').textContent).toBe("300000353259335");
  expect(document.querySelector('[role="dialog"]').textContent).toContain("CB_BATCH_CB-LAB-00016-1");
});

test("batch drill-down fetches its own lines independently of the status filter", async () => {
  const original = mockApi.get.getMockImplementation();
  const pushBatch = { id: "reference-batch", direction: "push", entity: "unprocessedProjectCosts", count: 1,
    ok: 1, status: "success", started_at: "2026-11-13T10:18:06Z" };
  mockApi.get.mockImplementation(async (url, config) => {
    if (url === "/erp/batches") return { data: [pushBatch] };
    if (url === "/erp/cost-transactions") return { data: config?.params?.batch_id ? [
      costLine({ batch_id: pushBatch.id }), costLine({ id: "wrong-batch-line", ref: "CB-OTHER-BATCH", batch_id: "another-batch" }),
    ] : [] };
    return original(url, config);
  });
  await act(async () => root.render(<ErpSync />));
  await act(async () => setControl(host.querySelector('[data-testid="erp-cost-filter"]'), "error"));
  await act(async () => host.querySelector('[data-testid="erp-batch-references-reference-batch"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(mockApi.get).toHaveBeenCalledWith("/erp/cost-transactions", { params: { batch_id: "reference-batch" } });
  const table = document.querySelector('[data-testid="erp-batch-cost-table"]');
  expect(table.textContent).toContain("300000353259335");
  expect(table.textContent).toContain("CB-LAB-00016-1");
  expect(table.textContent).toContain("5189");
  expect(table.textContent).not.toContain("CB-OTHER-BATCH");
});

test("copy failures leave the reference available for manual copying", async () => {
  withCosts([costLine()]);
  navigator.clipboard.writeText.mockRejectedValue(new Error("Clipboard unavailable"));
  await act(async () => root.render(<ErpSync />));
  await act(async () => host.querySelector('button[title="Copy Oracle reference"]')
    .dispatchEvent(new MouseEvent("click", { bubbles: true })));
  expect(toast.error).toHaveBeenCalledWith("Couldn't copy automatically. Select and copy the reference.");
  expect(host.querySelector('[data-testid="erp-oracle-reference-CB-LAB-00016-1"]').textContent).toBe("300000353259335");
});
