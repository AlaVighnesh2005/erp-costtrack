import React, { act } from "react";
import { createRoot } from "react-dom/client";
import Approvals from "./Approvals";

const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({
  useApi: () => mockApi, errMsg: (error) => error.message, num: String, usd: String,
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/TxDetail", () => ({ __esModule: true, default: ({ tx }) => <div>{tx.ref} details</div> }));
jest.mock("@/components/ui/sheet", () => ({
  Sheet: ({ open, children }) => open ? <section>{children}</section> : null,
  SheetContent: ({ children }) => <div>{children}</div>,
  SheetHeader: ({ children }) => <div>{children}</div>,
  SheetTitle: ({ children }) => <h2>{children}</h2>,
}));
jest.mock("@/components/ui/dialog", () => ({
  Dialog: ({ open, children }) => open ? <section>{children}</section> : null,
  DialogContent: ({ children }) => <div>{children}</div>,
  DialogFooter: ({ children }) => <div>{children}</div>,
  DialogHeader: ({ children }) => <div>{children}</div>,
  DialogTitle: ({ children }) => <h2>{children}</h2>,
}));

const weekDay = (ref, date, status, required = false) => ({
  id: ref, ref, date, status, weekly_entry_id: "week-1", type: "equipment",
  project_number: "P1", task_number: "1", submitted_by: "Field user",
  totals: { qty: 6, uom: "HR", cost: 300 },
  validation: { special: { required }, tolerance: {}, budget: {} },
});

test("weekly approval shows each dated record and acts only on the selected approval step", async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockApi.get.mockResolvedValue({ data: [
    weekDay("EQP-2", "2026-11-24", "pending_step1"),
    weekDay("EQP-1", "2026-11-23", "pending_step1", true),
    weekDay("EQP-3", "2026-11-25", "pending_special", true),
  ] });
  mockApi.post.mockResolvedValue({ data: {} });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<Approvals />));
    expect(host.querySelectorAll('[data-testid^="approval-row-"]')).toHaveLength(2);
    await act(async () => host.querySelector('[data-testid="approvals-filter-flagged"]').click());
    await act(async () => host.querySelector('[data-testid="approval-row-EQP-1"]').click());
    expect([...host.querySelectorAll("summary")].map((summary) => summary.textContent.slice(0, 10)))
      .toEqual(["2026-11-23", "2026-11-24"]);
    await act(async () => host.querySelector('[data-testid="approval-approve-btn"]').click());
    expect(mockApi.post).toHaveBeenCalledWith("/transactions/week/week-1/approve", {
      step: "pending_step1", transaction_ids: ["EQP-1", "EQP-2"], comment: "",
    });
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
