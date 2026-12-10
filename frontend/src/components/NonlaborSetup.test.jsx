import React, { act } from "react";
import { createRoot } from "react-dom/client";
import NonlaborSetupForm, { useNonlaborSettings } from "./NonlaborSetup";
const mockApi = { get: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ useApi: () => mockApi, errMsg: (e) => e.message }));
jest.mock("@/context/AppContext", () => ({ useApp: () => ({ master: {
  projects: [{ number: "P1", source: "oracle", client: "Test BU" }],
  equipment: [{ number: "DMP-031", name: "Dump Truck" }], items: [{ number: "LOCAL-CEMENT", description: "Cement" }],
} }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
function NonlaborSetup() { return <NonlaborSetupForm settings={useNonlaborSettings()} />; }
let root, host;
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks();
  mockApi.get.mockResolvedValue({ data: { routes: [], resources: [] } });
  mockApi.put.mockImplementation(async (url, data) => ({ data }));
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); window.history.replaceState({},"","/"); });
function control(section, label) { return [...section.querySelectorAll("label")].find((e) => e.firstChild.textContent === label).querySelector("input,select"); }
async function set(element, value) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(element.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype, "value").set.call(element, value);
    element.dispatchEvent(new Event(element.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
  });
}
test("nonlabor routing requires explicit Oracle values instead of labor defaults", async () => {
  await act(async () => root.render(<NonlaborSetup />));
  const section = host.querySelector("section");
  expect(control(section, "Transaction source").value).toBe("");
  expect(section.querySelector("button").disabled).toBe(true);
  await set(control(section, "Business Unit"), "Test BU");
  await set(control(section, "Cost type"), "material");
  for (const [label, value] of [["Transaction source", "Verified External Costs"], ["Document", "Inventory"], ["Document entry", "Inventory"], ["Expenditure type", "Cement"], ["Expenditure organization", "Inventory Org"]]) await set(control(section, label), value);
  await act(async () => section.querySelector("button").click());
  expect(mockApi.put).toHaveBeenCalledWith("/erp/nonlabor/routes", expect.objectContaining({ type: "material", document_entry: "Inventory", business_unit_name: "Test BU" }));
  expect(section.textContent).toContain("1 nonlabor routes configured");
});
test("equipment mapping keeps the local asset number and requires an Oracle organization", async () => {
  await act(async () => root.render(<NonlaborSetup />));
  const section = host.querySelectorAll("section")[1];
  await set(control(section, "Business Unit"), "Test BU");
  await set(control(section, "CostBridge resource"), "DMP-031");
  await set(control(section, "Oracle Nonlabor Resource"), "Oracle Dump Truck");
  expect(section.querySelector("button").disabled).toBe(true);
  await set(control(section, "Oracle Nonlabor Resource Organization"), "Fleet Org");
  await act(async () => section.querySelector("button").click());
  expect(mockApi.put).toHaveBeenCalledWith("/erp/nonlabor/resources", expect.objectContaining({ local_number: "DMP-031", oracle_resource: "Oracle Dump Truck", organization: "Fleet Org" }));
});

test("entry setup links preselect the project's Business Unit and load its saved route without inventing values", async()=>{
  window.history.replaceState({},"","/erp?project_number=P1&business_unit_name=Untrusted+BU&cost_type=equipment#nonlabor-setup");
  mockApi.get.mockResolvedValueOnce({data:{routes:[{business_unit_name:"Test BU",type:"equipment",transaction_source:"Verified source",document:"Verified usage",document_entry:"Usage",expenditure_type:"Verified cost",expenditure_org:"Verified org"}],resources:[]}});
  await act(async()=>root.render(<NonlaborSetup/>));
  expect(control(host.querySelector("section"),"Business Unit").value).toBe("Test BU");
  expect(control(host.querySelectorAll("section")[1],"Business Unit").value).toBe("Test BU");
  expect(control(host.querySelector("section"),"Transaction source").value).toBe("Verified source");
  expect(host.textContent).toContain("setup for P1");
});
