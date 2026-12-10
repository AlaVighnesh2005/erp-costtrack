import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { usePageData } from "@/hooks/usePageData";
import { errMsg, useApi } from "@/lib/api";
import { Field, Sel } from "@/components/common";
import { Button } from "@/components/ui/button";
import { LoadingPanel } from "@/components/LoadingState";

const kinds = [{ value: "equipment", label: "Equipment" }, { value: "material", label: "Material" }];
const blankRoute = { business_unit_name: "", type: "equipment", transaction_source: "", document: "", document_entry: "", expenditure_type: "", expenditure_org: "" };
const blankResource = { business_unit_name: "", type: "equipment", local_number: "", oracle_resource: "", organization: "" };

export function useNonlaborSettings() {
  const api = useApi();
  const load = useCallback(async (signal) => (await api.get("/erp/nonlabor", { signal })).data, [api]);
  return usePageData(load);
}

export default function NonlaborSetup({ settings }) {
  const api = useApi(), { master } = useApp();
  const [scope] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    const projectNumber = params.get("project_number") || "";
    const project = master?.projects?.find((row) => row.number === projectNumber);
    return { project: projectNumber, unit: project?.client || params.get("business_unit_name") || "",
      type: params.get("cost_type") === "material" ? "material" : "equipment" };
  });
  const [config, setConfig] = useState({ routes: [], resources: [] });
  const [route, setRoute] = useState({ ...blankRoute, business_unit_name: scope.unit, type: scope.type });
  const [resource, setResource] = useState({ ...blankResource, business_unit_name: scope.unit, type: scope.type });
  const { pending, run } = usePendingAction();
  const busy = !!pending;
  const [items, setItems] = useState(null);
  const units = [...new Set([scope.unit, ...(master?.projects || [])
    .filter((p) => p.source === "oracle" || p.erp_id).map((p) => p.client)].filter(Boolean))].sort();
  const resources = resource.type === "equipment" ? master?.equipment || [] : master?.items || [];
  useEffect(() => {
    if (!settings.data) return;
    setConfig({ routes: settings.data.routes || [], resources: settings.data.resources || [] });
    const existing = settings.data.routes?.find((row) => row.business_unit_name === scope.unit && row.type === scope.type);
    if (existing) setRoute(existing);
    if (scope.unit && window.location.hash === "#nonlabor-setup") document.getElementById("nonlabor-setup")?.scrollIntoView?.({ block: "start" });
  }, [settings.data, scope]);
  const chooseRoute = (patch) => {
    const next = { ...route, ...patch };
    setRoute(config.routes.find((r) => r.business_unit_name === next.business_unit_name && r.type === next.type)
      || { ...blankRoute, business_unit_name: next.business_unit_name, type: next.type });
  };
  const chooseResource = (patch) => {
    const next = { ...resource, ...patch };
    setItems(null);
    setResource(config.resources.find((r) => r.business_unit_name === next.business_unit_name && r.type === next.type && r.local_number === next.local_number)
      || { ...blankResource, business_unit_name: next.business_unit_name, type: next.type, local_number: next.local_number });
  };
  const save = (key, value) => run(key, async () => {
    try {
      const { data } = await api.put(`/erp/nonlabor/${key}`, value);
      setConfig((current) => ({ ...current, [key]: [...current[key].filter((r) => !(r.business_unit_name === data.business_unit_name
        && r.type === data.type && (key === "routes" || r.local_number === data.local_number))), data] }));
      toast.success(key === "routes" ? "Nonlabor routing saved" : "Oracle resource mapping saved");
    } catch (error) { toast.error(errMsg(error)); }
  });
  const checkItem = () => run("item", async () => {
    setItems(null);
    try {
      const { data } = await api.get("/erp/nonlabor/inventory-items", { params: { number: resource.oracle_resource } });
      setItems(data);
    } catch (error) { toast.error(errMsg(error)); }
  });
  if (!settings.data) return <div id="nonlabor-setup" className="mb-6 scroll-mt-4">
    <LoadingPanel message="Loading equipment and material setup…" error={settings.error} onRetry={settings.reload} />
  </div>;
  return <div id="nonlabor-setup" className="mb-6 grid gap-4 xl:grid-cols-2 scroll-mt-4" data-testid="erp-nonlabor-setup">
    {scope.unit && <p className="text-sm text-warning xl:col-span-2" data-testid="nonlabor-project-scope">{scope.project ? `Oracle ${scope.type} setup for ${scope.project} · ` : "Oracle posting setup · "}{scope.unit}. Enter the approved Oracle values for this Business Unit.</p>}
    <section className="cb-card p-5">
      <h3 className="mb-2 font-semibold">Equipment / Material routing</h3>
      <p className="mb-4 text-xs text-muted-foreground">Copy the enabled source, document and entry from Oracle's Manage Project Transaction Sources. Equipment needs a Usage entry; materials need an Inventory entry. Straight Time is for labor.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Business Unit"><Sel value={route.business_unit_name} placeholder="Select Business Unit" options={units.map((n) => ({ value: n, label: n }))} onChange={(e) => chooseRoute({ business_unit_name: e.target.value })} /></Field>
        <Field label="Cost type"><Sel value={route.type} options={kinds} onChange={(e) => chooseRoute({ type: e.target.value })} /></Field>
        {[["transaction_source", "Transaction source"], ["document", "Document"], ["document_entry", "Document entry"], ["expenditure_type", "Expenditure type"], ["expenditure_org", "Expenditure organization"]].map(([key, label]) =>
          <Field key={key} label={label}><input className="cb-input" value={route[key]} onChange={(e) => setRoute((r) => ({ ...r, [key]: e.target.value }))} /></Field>)}
      </div>
      <Button className="mt-3" size="sm" disabled={busy || Object.values(route).some((v) => !v.trim())} onClick={() => save("routes", route)}>{pending === "routes" ? "Saving routing…" : "Save nonlabor routing"}</Button>
      <p className="mt-3 text-xs text-muted-foreground">{config.routes.length} nonlabor routes configured.</p>
    </section>
    <section className="cb-card p-5">
      <h3 className="mb-2 font-semibold">Resource mappings</h3>
      <p className="mb-4 text-xs text-muted-foreground">Keep the local asset/item code and map it to its exact Oracle master record. Demo asset IDs are not automatically Oracle resources.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Business Unit"><Sel value={resource.business_unit_name} placeholder="Select Business Unit" options={units.map((n) => ({ value: n, label: n }))} onChange={(e) => chooseResource({ business_unit_name: e.target.value })} /></Field>
        <Field label="Cost type"><Sel value={resource.type} options={kinds} onChange={(e) => chooseResource({ type: e.target.value, local_number: "" })} /></Field>
        <Field label="CostBridge resource"><Sel value={resource.local_number} placeholder="Select local resource" options={resources.map((r) => ({ value: r.number, label: `${r.number} — ${r.name || r.description}` }))} onChange={(e) => chooseResource({ local_number: e.target.value })} /></Field>
        <Field label={resource.type === "equipment" ? "Oracle Nonlabor Resource" : "Oracle Inventory Item Number"}><input className="cb-input" value={resource.oracle_resource} onChange={(e) => { setItems(null); setResource((r) => ({ ...r, oracle_resource: e.target.value })); }} /></Field>
        <Field label={resource.type === "equipment" ? "Oracle Nonlabor Resource Organization" : "Inventory expenditure organization (optional override)"}><input className="cb-input" value={resource.organization} onChange={(e) => setResource((r) => ({ ...r, organization: e.target.value }))} /></Field>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" disabled={busy || !resource.business_unit_name || !resource.local_number || !resource.oracle_resource.trim() || (resource.type === "equipment" && !resource.organization.trim())} onClick={() => save("resources", resource)}>{pending === "resources" ? "Saving mapping…" : "Save resource mapping"}</Button>
        {resource.type === "material" && <Button size="sm" variant="outline" disabled={busy || !resource.oracle_resource.trim()} onClick={checkItem}>{pending === "item" ? "Checking item…" : "Check Oracle item"}</Button>}
      </div>
      {items && <div className="mt-3 text-xs" role="status">{items.length ? items.map((i) => <p key={`${i.ItemId}-${i.OrganizationCode}`}>{i.ItemNumber} · {i.OrganizationCode} · UOM {i.PrimaryUOMValue} · {i.ItemDescription}</p>) : "No matching Oracle inventory item was found."}</div>}
      <p className="mt-3 text-xs text-muted-foreground">{config.resources.length} resource mappings configured. Use the same physical unit or an Oracle-approved conversion when mapping material quantities.</p>
    </section>
  </div>;
}
