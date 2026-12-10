import React, { act } from "react";
import { createRoot } from "react-dom/client";
import MaterialEntry from "./MaterialEntry";

jest.mock("react-router-dom", () => ({ Link: ({ to, ...props }) => <a href={to} {...props} /> }));

let mockRole = "foreman", mockPreviewError = "";
jest.mock("@/context/AppContext", () => ({ useApp: () => ({ me: { role: mockRole },
  entryProjects: { projects: [], loading: false },
  master: { items: [{ number: "ITEM", description: "Item", uom: "EA" }], reason_codes: [] } }) }));
jest.mock("@/hooks/useEntry", () => ({ useEntry: () => ({
  header: { project_number: "P", task_number: "T", crew_id: null }, lines: [{ item_number: "ITEM", qty_issued: 100, qty_wasted: 1 }], recent: [],
  preview: { lines: [{ qty_consumed: 100 }], validation: { special: { required: true } } },
  previewError: mockPreviewError, setHeader: jest.fn(), save: jest.fn(),
  setLines: jest.fn(), setMode: jest.fn(), setPlanId: jest.fn(), setValidationReady: jest.fn(), setContextToken: jest.fn(),
}) }));
jest.mock("@/hooks/useEntryContext", () => ({
  entryScopeKey: header => JSON.stringify(header),
  useEntryContext: () => ({ resources: [{ number: "ITEM", description: "Item", uom: "EA" }], tasks: [], crews: [], messages: [], available: true, refresh: jest.fn() }),
}));
jest.mock("@/components/ValidationPanel", () => () => null);
jest.mock("@/components/RecentEntries", () => () => null);
jest.mock("@/components/common", () => ({
  ProjectTaskFields: () => null, PageHeader: () => null, StatusBadge: () => null, DataList: () => null,
  Pick: () => null, Sel: () => null, Field: ({ children }) => <div>{children}</div>,
}));
jest.mock("@/lib/api", () => ({ useApi: () => ({}), usd: n => `$${n || 0}`, num: n => n, errMsg: e => e.message }));

test("foreman sees quantities without false zero costs; wastage approval follows server rules", async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await act(async () => root.render(<MaterialEntry />));
    expect(host.textContent).not.toContain("Unit cost");
    expect(host.textContent).not.toContain("$0");
    expect(host.querySelector('[data-testid="wastage-variance-banner"]').textContent).toContain("special approval");
    mockPreviewError = "The selected task is not chargeable";
    await act(async () => root.render(<MaterialEntry />));
    expect(host.querySelector('[data-testid="material-submit-btn"]').disabled).toBe(true);
    expect(host.textContent).toContain(mockPreviewError);
  } finally {
    mockPreviewError = "";
    await act(async () => root.unmount());
  }
});
