import React, { act } from "react";
import { createRoot } from "react-dom/client";
import EntryDataStatus from "./EntryDataStatus";

let mockRole="admin";
jest.mock("@/context/AppContext",()=>({useApp:()=>({me:{role:mockRole}})}));
jest.mock("react-router-dom", () => ({ Link: ({ to, ...props }) => <a href={to} {...props} /> }));
const context={project:{number:"PI30010",name:"Mobile App for E-learning",status:"Active",client:"US1 Business Unit",start_date:"2021-01-01",end_date:"2027-06-30"},
  selection:{project_available:true,task_available:true,task:{number:"3.2",name:"System Certification"}},
  source:"oracle",checked_at:"2026-11-15T17:00:00Z",available:false,refresh:jest.fn(),
  integration:{required:true,type:"equipment",business_unit_name:"US1 Business Unit",route_ready:false,mapping_count:0,messages:["Equipment route needed in CostBridge."]},
  messages:["Equipment route needed in CostBridge.","No actual equipment is assigned."]};

test("valid Oracle project and task stay distinct from missing equipment setup, with scoped correction links",async()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement("div"),root=createRoot(host);
  try {
    await act(async()=>root.render(<EntryDataStatus context={context}/>));
    expect(host.querySelector('[data-testid="entry-project-availability"]').textContent).toContain("PI30010");
    expect(host.textContent).toContain("Task 3.2 — System Certification is valid");
    expect(host.textContent).toContain("US1 Business Unit");
    expect(host.textContent).toContain("set where Oracle should receive costs for this Business Unit");
    const url=new URL(host.querySelector('[data-testid="entry-oracle-setup-link"]').href);
    expect(url.searchParams.get("project_number")).toBe("PI30010");
    expect(url.searchParams.get("business_unit_name")).toBe("US1 Business Unit");
    expect(url.searchParams.get("cost_type")).toBe("equipment");
    expect(url.hash).toBe("#nonlabor-setup");
    mockRole="foreman";
    await act(async()=>root.render(<EntryDataStatus context={context}/>));
    expect(host.querySelector('[data-testid="entry-oracle-setup-link"]')).toBeNull();
    expect(host.querySelector('[data-testid="entry-equipment-master-link"]')).toBeNull();
    expect(host.textContent).toContain("A Cost Controller needs to link each equipment record");
    expect(host.textContent).not.toContain("Equipment route needed in CostBridge.");
    expect(host.textContent).not.toContain("resource mappings saved");
  } finally {mockRole="admin";await act(async()=>root.unmount());}
});

test("field users can preserve actual equipment work while setup is pending",async()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;
  mockRole="foreman";
  const host=document.createElement("div"),root=createRoot(host);
  try {
    await act(async()=>root.render(<EntryDataStatus context={{...context,available:true,resources:[{number:"E-1"}]}}/>));
    expect(host.textContent).toContain("You can record these rows and save a draft now.");
    expect(host.textContent).toContain("Projects in this Business Unit share those links.");
    expect(host.querySelector('[data-testid="entry-oracle-setup-link"]')).toBeNull();
  } finally {mockRole="admin";await act(async()=>root.unmount());}
});
