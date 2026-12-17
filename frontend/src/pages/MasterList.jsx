import { useCallback, useEffect, useState } from "react";
import { useParams, useSearchParams, Link } from "react-router-dom";
import { Download, Lock, Plus, Upload } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import ActivityHistory, { ActivityTime } from "@/components/ActivityHistory";
import { useApp } from "@/context/AppContext";
import { Field, PageHeader, SearchField, Sel, StatusBadge } from "@/components/common";
import { LoadingPanel } from "@/components/LoadingState";
import { usePageData } from "@/hooks/usePageData";
import BulkUpload from "@/components/BulkUpload";
import OracleStaffingDialog from "@/components/OracleStaffingDialog";
import { usePendingAction } from "@/hooks/usePendingAction";
import { ENTITIES } from "@/lib/mdConfig";
import { errMsg, useApi } from "@/lib/api";

export const toCsv = (fields, rows) => [fields.map((f) => f[0]).join(","),
  ...rows.map((r) => fields.map((f) => `"${String(r[f[0]] ?? "").replace(/"/g, '""')}"`).join(","))].join("\n");

const download = (name, text) => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" })); a.download = name; a.click();
};

const Input = ({ f, value, onChange, locked, lookups, master, units }) => {
  const [key, , type, , opt] = f;
  const p = { disabled: locked, "data-testid": `md-field-${key}`, value: value ?? (key === "status" ? "Active" : ""), onChange: (e) => onChange(e.target.value) };
  const withCur = (opts) => (value && !opts.some((o) => o.value === value) ? [{ value, label: value }, ...opts] : opts);
  if (type === "select") return <Sel {...p} placeholder="" options={withCur(opt.filter(Boolean).map((o) => ({ value: o, label: o })))} />;
  if (type === "lookup") return <Sel {...p} placeholder="" options={withCur(lookups.filter((l) => l.type === opt).map((l) => ({ value: l.meaning, label: l.meaning })))} />;
  if (type === "project") return <Sel {...p} placeholder="" options={master.projects.map((x) => ({ value: x.number, label: `${x.number} - ${x.name}` }))} />;
  if (type === "business_unit") return <Sel {...p} aria-label="Business Unit" placeholder="Select Business Unit" options={withCur(units)} />;
  if (type === "store") return <Sel {...p} placeholder="" options={master.stores.map((x) => ({ value: x.code, label: `${x.code} - ${x.name}` }))} />;
  if (type === "employee") return <input list="md-emp-list" className="cb-input" {...p} placeholder="Employee #" />;
  return <input className="cb-input" type={type === "date" ? "date" : type === "number" ? "number" : "text"} step="any" {...p} />;
};

export default function MasterList() {
  const { entity } = useParams();
  const [params, setParams] = useSearchParams();
  const cfg = ENTITIES[entity];
  const api = useApi();
  const { me, master, reloadMaster, mergeOracleWorker } = useApp();
  const editor = ["admin", "master_data_admin"].includes(me.role);
  const canImport = entity === "employees" && (editor || me.role === "project_manager");
  const byUnit = entity === "equipment" || entity === "items";
  const pickedUnit = params.get("business_unit_name") || master.projects.find((row) => row.number === params.get("project_number"))?.client;
  const units = [...new Set(master.projects.map((row) => row.client).filter(Boolean))].sort().map((name) => ({ value: name, label: name }));
  const unit = byUnit && units.some((row) => row.value === pickedUnit) ? pickedUnit : "";
  const newRecord = { status: "Active", ...(unit ? { business_unit_name: unit } : {}) };
  const [f, setF] = useState(() => ({ q: "", status: "", source: params.get("source") === "erp" ? "erp" : "" }));
  const [rec, setRec] = useState(null);
  const [showHistory, setShowHistory] = useState(false);
  const [bulk, setBulk] = useState(false);
  const { pending, run } = usePendingAction();
  const read = useCallback(async (signal) => ({ ...(await api.get(`/md/${entity}`, { params: f, signal })).data, entity }), [api, entity, f]);
  const { data: d, error, reload: load } = usePageData(read);
  useEffect(() => {
    if (!editor || entity !== "items" || d?.entity !== entity) return;
    const manage = params.get("manage_item");
    const add = d.mode !== "erp" && params.has("add_item");
    if (!manage && !add) return;
    setShowHistory(false);
    const next = new URLSearchParams(params);
    if (manage) {
      const item = master.items.find((row) => row.id === manage);
      if (item) setRec(item);
      else toast.error("This item is no longer available. Search the item list to see its current status.");
      next.delete("manage_item");
    } else {
      setRec({ status: "Active", ...(unit ? { business_unit_name: unit } : {}) });
      next.delete("add_item");
    }
    setParams(next, { replace: true });
  }, [d, editor, entity, master.items, params, setParams, unit]);
  if (!cfg) return <div>Unknown entity</div>;
  const showRates = entity !== "items" || me.role !== "foreman";
  const fields = cfg.fields.filter(([key]) => showRates || key !== "unit_cost");
  const columns = cfg.cols.filter((key) => showRates || key !== "unit_cost");
  const recordKey = cfg.cols.includes("number") ? "number" : "code";
  const erp = rec?.source === "oracle";
  const lockedField = (k) => !!pending || !editor || (erp && !d?.lo?.includes(k));
  const openRecord = (record, history = false) => {
    setShowHistory(history);
    setRec(record);
  };

  const save = (andNew) => run(andNew ? "save-new" : "save", async () => {
    try {
      const { id, ...body } = rec;
      const { data } = id ? await api.put(`/md/${entity}/${id}`, body) : await api.post(`/md/${entity}`, body);
      toast.success("Saved"); setRec(andNew ? newRecord : data); await Promise.all([load(), reloadMaster()]);
    } catch (e) { toast.error(errMsg(e)); }
  });
  const setStatus = (status) => run("status", async () => {
    try {
      await api.post(`/md/${entity}/${rec.id}/status`, { status });
      toast.success(`Set ${status}`);
      setRec({ ...rec, status });
      await Promise.all([load(), reloadMaster()]);
    }
    catch (e) { toast.error(errMsg(e)); }
  });
  const removeItem = () => {
    if (!window.confirm(`Delete the unused item "${rec.number}"?`)) return;
    return run("delete", async () => {
      try {
        await api.delete(`/md/items/${encodeURIComponent(rec.id)}`);
        setRec(null);
        await Promise.all([load(), reloadMaster()]);
        toast.success("Material item deleted");
      } catch (error) { toast.error(errMsg(error)); }
    });
  };

  return (
    <div>
      <PageHeader eyebrow={<Link to="/master" className="hover:underline">Master Data</Link>} title={cfg.label}
        desc={d ? `${d.total.toLocaleString()} records · ${d.mode.toUpperCase()} source mode${d.total > 500 ? " · Showing the first 500" : ""}` : ""} />
      {unit && <p className="mb-4 text-sm text-muted-foreground" data-testid="master-resource-unit-scope">Choose {unit} on a record to make it available for entries across the Business Unit. New records from this page start with this unit selected.</p>}
      <section className="cb-card" aria-label={`${cfg.label} records`}>
        <div className="grid min-w-0 grid-cols-2 gap-3 p-4 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
          <SearchField className="col-span-2 sm:col-span-1" aria-label={`Search ${cfg.keyLabel} or name`} placeholder={`Search ${cfg.keyLabel} or name`}
            value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} data-testid="md-search-input" />
          <Sel aria-label="Filter by status" value={f.status} placeholder="All statuses" onChange={(e) => setF({ ...f, status: e.target.value })}
            options={["Active", "Inactive"].map((s) => ({ value: s, label: s }))} data-testid="md-status-filter" />
          <Sel aria-label="Filter by source" value={f.source} placeholder="All sources" onChange={(e) => setF({ ...f, source: e.target.value })}
            options={[{ value: "erp", label: "ERP" }, { value: "local", label: "Local" }]} data-testid="md-source-filter" />
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t bg-background/35 px-4 py-3">
          {editor && d && d.mode !== "erp" && <Button onClick={() => openRecord(newRecord)} data-testid="md-new-btn"><Plus />New</Button>}
          {canImport && <OracleStaffingDialog disabled={me.auth !== "oracle"} onSaved={({ worker }) => {
            mergeOracleWorker(worker);
            setF({ q: worker.number, status: "", source: "erp" });
          }} />}
          {editor && <Button variant="outline" onClick={() => setBulk(true)} data-testid="md-bulk-btn"><Upload />Bulk upload</Button>}
          <Button className="sm:ml-auto" variant="outline" disabled={!d} onClick={() => download(`${entity}.csv`, toCsv(fields, d.rows))} data-testid="md-export-btn"><Download />Export</Button>
        </div>
        {!d ? <LoadingPanel message={`Loading ${cfg.label.toLowerCase()}…`} error={error} onRetry={load} /> : <div className="overflow-x-auto">
          <table className="w-full min-w-[48rem]" data-testid="md-table">
            <thead><tr>{columns.map((c) => <th key={c} className="cb-th">{fields.find((x) => x[0] === c)?.[1] || c}</th>)}<th className="cb-th">Source</th><th className="cb-th">Created / last synced</th></tr></thead>
            <tbody>
              {d.rows.length === 0 && <tr><td className="cb-td p-6 text-muted-foreground" colSpan={columns.length + 2}>No records match these filters.</td></tr>}
              {d.rows.map((r) => (
                <tr key={r.id} className="cb-row cursor-pointer" onClick={() => openRecord(r)} data-testid={`md-row-${cfg.fields[0][0] === "number" || cfg.fields[0][0] === "code" ? r[cfg.fields[0][0]] : `${r[cfg.fields[0][0]]}-${r[cfg.fields[1][0]]}`}`}>
                  {columns.map((c) => <td key={c} className="cb-td">
                    {c === recordKey ? (
                      <button type="button" className="cb-record-link" onClick={(event) => { event.stopPropagation(); openRecord(r); }}
                        aria-label={`Open ${r.name || r.description || r.meaning || r[c]} (${r[recordKey]})`}>{String(r[c] ?? "—")}</button>
                    ) : c === "status" ? <StatusBadge status={r.status === "Inactive" ? "rejected" : "ok"} label={r.status || "Active"} />
                      : String(r[c] ?? "")}
                  </td>)}
                  <td className="cb-td text-xs">{r.source === "oracle" ? <span className="flex items-center gap-1 text-info"><Lock className="h-3 w-3" />ERP</span> : r.source === "sample" ? "Sample" : "Local"}</td>
                  <td className="cb-td text-xs">
                    <ActivityTime value={r.source === "oracle" ? r.synced_at : r.created_at} />
                    {r.source === "local" && r.created_by && <span className="block text-muted-foreground">{r.created_by}</span>}
                    <button type="button" className="mt-1 block text-warning hover:underline" aria-label={`History for ${r.number || r.code}`}
                      onClick={(event) => { event.stopPropagation(); openRecord(r, true); }}>History</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>}
      </section>
      <datalist id="md-emp-list">{master.employees.slice(0, 3000).map((x) => <option key={x.number} value={x.number}>{x.name}</option>)}</datalist>
      <Sheet open={!!rec} onOpenChange={(o) => !pending && !o && setRec(null)}>
        <SheetContent side="right" className="w-full overflow-y-auto border-border bg-background sm:max-w-xl">
          <SheetHeader>
            <SheetTitle className="font-display">{rec?.id ? `${editor ? "Edit" : "View"} ${cfg.keyLabel} ${rec[cfg.fields[0][0]]}` : `New ${cfg.label}`}</SheetTitle>
            {rec?.id && <SheetDescription>{rec.name || rec.description || rec.meaning}</SheetDescription>}
          </SheetHeader>
          {rec && (
            <div className="mt-4 space-y-4" data-testid="md-form">
              {rec.id && <div className="inline-flex rounded-lg bg-muted p-1" role="group" aria-label="Record views">
                <Button size="sm" variant={showHistory ? "ghost" : "secondary"} aria-pressed={!showHistory} disabled={!!pending}
                  onClick={() => setShowHistory(false)}>Details</Button>
                <Button size="sm" variant={showHistory ? "secondary" : "ghost"} aria-pressed={showHistory} disabled={!!pending}
                  onClick={() => setShowHistory(true)}>History</Button>
              </div>}
              {erp && <div className="rounded-md border border-blue-500/30 bg-blue-500/5 px-3 py-2 text-xs text-info" data-testid="md-erp-locked-note">
                ERP record · External ID {rec.external_id || rec.erp_id || "—"}<br />Last synced <ActivityTime value={rec.synced_at} /></div>}
              {rec.id && showHistory ? <section className="space-y-3" data-testid="md-record-history">
                <h3 className="text-sm font-semibold">Recent record history</h3>
                <ActivityHistory key={`${entity}/${rec.id}`} path={`/md/${entity}/${encodeURIComponent(rec.id)}/history`}
                  empty="No local activity recorded for this record." />
              </section> : <>
              <div className="grid gap-4 sm:grid-cols-2">
                {fields.map((fl) => (
                  <Field key={fl[0]} label={`${fl[1]}${fl[3] ? " *" : ""}`}>
                    <Input f={fl} value={rec[fl[0]]} locked={lockedField(fl[0])} lookups={master.lookups} master={master} units={units} onChange={(v) => setRec({ ...rec, [fl[0]]: v })} />
                  </Field>
                ))}
              </div>
              {editor && (
                <div className="flex flex-wrap gap-2 pt-2">
                  <Button disabled={!!pending} onClick={() => save(false)} data-testid="md-save-btn">{pending === "save" ? "Saving…" : "Save"}</Button>
                  {!rec.id && <Button variant="outline" disabled={!!pending} onClick={() => save(true)} data-testid="md-save-new-btn">{pending === "save-new" ? "Saving…" : "Save & New"}</Button>}
                  {rec.id && !erp && <Button variant="ghost" disabled={!!pending} onClick={() => setStatus(rec.status === "Inactive" ? "Active" : "Inactive")} data-testid="md-toggle-status-btn">
                    {pending === "status" ? "Updating status…" : rec.status === "Inactive" ? "Reactivate" : "Deactivate"}</Button>}
                  {entity === "items" && rec.id && !erp && d?.mode !== "erp" &&
                    <Button variant="ghost" disabled={!!pending} onClick={removeItem}>Delete unused item</Button>}
                </div>
              )}
              </>}
            </div>
          )}
        </SheetContent>
      </Sheet>
      <BulkUpload open={bulk} onOpenChange={setBulk} entity={entity} cfg={cfg} onDone={() => { load(); reloadMaster(); }} template={() => download(`${entity}-template.csv`, toCsv(cfg.fields, []))} />
    </div>
  );
}
