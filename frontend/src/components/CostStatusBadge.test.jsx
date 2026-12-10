import React, { act } from "react";
import { createRoot } from "react-dom/client";
import CostStatusBadge, { normalizeCostStatus } from "./CostStatusBadge";

let host, root;
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("approval and rejection are never displayed as drafts", async () => {
  await act(async () => root.render(<CostStatusBadge status="approved" />));
  expect(host.textContent).toBe("Approved in CostBridge");
  await act(async () => root.render(<CostStatusBadge status="rejected" rejectionReason="Choose the actual work date." />));
  expect(host.textContent).toContain("Changes requested");
  expect(host.textContent).toContain("Choose the actual work date.");
  expect(host.textContent).not.toContain("Draft");
  expect(host.textContent).not.toContain("Oracle needs a correction");
});

test("a connection or status-check error is not described as an Oracle rejection", async () => {
  await act(async () => root.render(<CostStatusBadge status="check_unavailable" defaultExpanded />));
  expect(host.textContent).toContain("Oracle status needs checking");
  expect(host.textContent).toContain("could not be confirmed");
  expect(host.textContent).not.toContain("Oracle needs a correction");
  expect(host.textContent).not.toContain("failed Oracle Fusion Import Costs validation");
});

test("a lost Oracle receipt keeps the uncertainty and duplicate warning visible", async () => {
  await act(async () => root.render(<CostStatusBadge status="error" oracleDetails={{ outcome_unknown: true }} defaultExpanded />));
  expect(host.textContent).toContain("Oracle receipt unconfirmed");
  expect(host.textContent).toContain("may already have received this cost");
  expect(host.textContent).toContain("Check its original reference in Oracle.");
});

test("confirmed final import is not downgraded by an older uncertain response", async () => {
  await act(async () => root.render(<CostStatusBadge status="imported" oracleDetails={{ outcome_unknown: true }} />));
  expect(host.textContent).toContain("Available in Oracle Project Costs");
  expect(host.textContent).not.toContain("unconfirmed");
});

test("an explicit Oracle correction is not hidden by an older uncertain response", async () => {
  await act(async () => root.render(<CostStatusBadge status="needs_correction" oracleDetails={{ outcome_unknown: true }} />));
  expect(host.textContent).toContain("Oracle needs a correction");
  expect(host.textContent).not.toContain("receipt unconfirmed");
});

test("receipt and final project cost are distinct milestones", async () => {
  await act(async () => root.render(<CostStatusBadge status="received" />));
  expect(host.textContent).toContain("Received by Oracle · awaiting processing");
  expect(host.textContent).not.toContain("Available in Oracle");
  expect(normalizeCostStatus("a-new-unrecognised-state")).toBe("UNKNOWN");
});
