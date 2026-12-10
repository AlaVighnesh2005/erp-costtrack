import React, { act } from "react";
import { createRoot } from "react-dom/client";
import RecentEntries from "./RecentEntries";

let mockRole = "admin", host, root;
jest.mock("@/context/AppContext", () => ({ useApp: () => ({ me: { role: mockRole } }) }));
jest.mock("@/lib/api", () => ({ usd: (value) => `$${value}` }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const entry = { id: "one", ref: "LAB-001", project_number: "P1", task_number: "1", date: "2026-11-18", totals: { cost: 640 }, status: "approved" };
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  mockRole = "admin";
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("an approved entry stays approved without assuming Oracle has received it", async () => {
  await act(async () => root.render(<RecentEntries items={[entry]} onEdit={jest.fn()} />));
  expect(host.textContent).toContain("Approved in CostBridge");
  expect(host.textContent).not.toContain("Draft");
  expect(host.textContent).not.toContain("Received by Oracle");
  expect(host.querySelector('[data-testid="recent-edit-btn-LAB-001"]')).toBeNull();
});

test("a rejected entry shows its reason and retains the correction action", async () => {
  const edit = jest.fn(), rejected = { ...entry, status: "rejected", rejection_reason: "Correct the hours." };
  await act(async () => root.render(<RecentEntries items={[rejected]} onEdit={edit} />));
  expect(host.textContent).toContain("Changes requested");
  expect(host.textContent).toContain("Correct the hours.");
  await act(async () => host.querySelector('[data-testid="recent-edit-btn-LAB-001"]').click());
  expect(edit).toHaveBeenCalledWith(rejected);
});

test("a foreman can see confirmed Oracle delivery without seeing cost amounts", async () => {
  mockRole = "foreman";
  await act(async () => root.render(<RecentEntries items={[{ ...entry, status: "posted", oracle_status: "imported", oracle_final_reference: "9007199254740993123", oracle_last_checked_at: "2026-11-18T10:00:00Z" }]} onEdit={jest.fn()} />));
  expect(host.textContent).toContain("Approved in CostBridge");
  expect(host.textContent).toContain("Available in Oracle Project Costs");
  expect(host.textContent).toContain("9007199254740993123");
  expect(host.textContent).toContain("Oracle status checked");
  expect(host.textContent).not.toContain("$640");
});

test("legacy posted entries retain their final Oracle milestone", async () => {
  await act(async () => root.render(<RecentEntries items={[{ ...entry, status: "posted" }]} onEdit={jest.fn()} />));
  expect(host.textContent).toContain("Approved in CostBridge");
  expect(host.textContent).toContain("Available in Oracle Project Costs");
});

test("a partially imported entry explains how much remains without pretending the whole entry is complete", async () => {
  await act(async () => root.render(<RecentEntries items={[{ ...entry, oracle_status: "received",
    oracle_progress: { total: 3, imported: 2 } }]} onEdit={jest.fn()} />));
  expect(host.textContent).toContain("2 of 3 cost lines available in Oracle");
  expect(host.textContent).toContain("awaiting processing");
  expect(host.textContent).not.toContain("Available in Oracle Project Costs");
});
