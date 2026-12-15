import { useCallback, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Download } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { Empty, Field, PageHeader, Sel, StatusBadge } from "@/components/common";
import { LoadingPanel } from "@/components/LoadingState";
import { usePageData } from "@/hooks/usePageData";
import TransactionDetailSheet from "@/components/TransactionDetailSheet";
import { errMsg, num, usd, useApi } from "@/lib/api";
import PlanProgress from "./PlanProgress";
import DashboardEntries from "./DashboardEntries";

const STATUSES = ["draft", "pending_step1", "pending_special", "pending_step2", "approved", "posted", "rejected"];

const toCsv = (rows, showRates) => {
  const head = ["Ref", "Type", "Project", "Task", "Date", "Status", "Line", "Resource/Item", "Hour type", "Qty", "UOM",
    ...(showRates ? ["Rate/Unit cost", "Cost"] : []), "Reason", "Submitted by"];
  const out = [head];
  rows.forEach((t) => t.lines.forEach((l, i) => out.push([t.ref, t.type, t.project_number, t.task_number, t.date, t.status, i + 1,
    l.resource_number || l.item_number, l.hour_type || "", l.hours ?? l.qty_consumed, l.uom || "hrs",
    ...(showRates ? [l.rate ?? l.unit_cost, l.cost] : []), l.reason_code || "", t.submitted_by])));
  return out.map((r) => r.map((c) => `"${String(c ?? "").replace(/"/g, '""')}"`).join(",")).join("\n");
};

function CostTransactions() {
  const api = useApi();
  const { master, me, workDefault } = useApp();
  const showRates = me.role !== "foreman";
  const [f, setF] = useState(() => ({ type: "", status: "",
    project_number: master.projects.some((row) => row.number === workDefault?.project_number) ? workDefault.project_number : "" }));
  const [sel, setSel] = useState(null);
  const { pending: opening, run } = usePendingAction();
  const load = useCallback(async (signal) => {
    const params = Object.fromEntries(Object.entries(f).filter(([, v]) => v));
    return (await api.get("/transactions", { params, signal })).data;
  }, [api, f]);
  const { data: rows, error, reload } = usePageData(load);

  const summary = useMemo(() => {
    const m = {};
    (rows || []).filter((t) => !["draft", "rejected"].includes(t.status)).forEach((t) => {
      const k = `${t.project_number}|${t.task_number}`;
      m[k] = m[k] || { project: t.project_number, task: t.task_number, labor: 0, equipment: 0, material: 0 };
      m[k][t.type] += t.totals?.cost ?? 0;
    });
    return Object.values(m);
  }, [rows]);

  const download = () => {
    if (!rows?.length) return;
    const blob = new Blob([toCsv(rows, showRates)], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = `costbridge-transactions-${new Date().toISOString().slice(0, 10)}.csv`; a.click();
  };
  const open = (t) => run(t.id, async () => {
    try { setSel((await api.get(`/transactions/${t.id}`)).data); } catch (error) { toast.error(errMsg(error)); }
  });

  return (
    <div>
      <PageHeader eyebrow="Reports" title="Cost Transactions" desc="Every captured entry with its validation, approval chain and ERP status - the audit trail for cost-reimbursable billing and claims."
        actions={<Button variant="outline" onClick={download} disabled={!rows?.length} data-testid="reports-export-csv-btn"><Download className="mr-1.5 h-4 w-4" />Export CSV</Button>} />
      <div className="cb-card mb-6 grid gap-4 p-4 sm:grid-cols-3">
        <Field label="Type"><Sel data-testid="reports-type-filter" value={f.type} placeholder="All" onChange={(e) => setF({ ...f, type: e.target.value })}
          options={["labor", "equipment", "material"].map((t) => ({ value: t, label: t[0].toUpperCase() + t.slice(1) }))} /></Field>
        <Field label="Status"><Sel data-testid="reports-status-filter" value={f.status} placeholder="All" onChange={(e) => setF({ ...f, status: e.target.value })}
          options={STATUSES.map((s) => ({ value: s, label: s.replace("_", " ") }))} /></Field>
        <Field label="Project"><Sel data-testid="reports-project-filter" value={f.project_number} placeholder="All" onChange={(e) => setF({ ...f, project_number: e.target.value })}
          options={master.projects.map((p) => ({ value: p.number, label: p.number }))} /></Field>
      </div>
      {!rows ? <LoadingPanel message="Loading transactions…" error={error} onRetry={reload} /> : (
        <>
          {showRates && <div className="cb-card mb-6 overflow-x-auto">
            <table className="w-full" data-testid="reports-summary-table">
              <thead><tr><th className="cb-th">Project / Task</th><th className="cb-th text-right">Labor</th><th className="cb-th text-right">Equipment</th><th className="cb-th text-right">Material</th><th className="cb-th text-right">Total</th></tr></thead>
              <tbody>{summary.map((s) => (
                <tr key={s.project + s.task} className="cb-row"><td className="cb-td">{s.project} / {s.task}</td>
                  <td className="cb-td num text-right">{usd(s.labor)}</td><td className="cb-td num text-right">{usd(s.equipment)}</td><td className="cb-td num text-right">{usd(s.material)}</td>
                  <td className="cb-td num text-right font-semibold">{usd(s.labor + s.equipment + s.material)}</td></tr>
              ))}</tbody>
            </table>
          </div>}
          {rows.length === 0 ? <Empty>No transactions match.</Empty> : (
            <div className="cb-card overflow-x-auto">
              <table className="w-full" data-testid="reports-transactions-table">
                <thead><tr><th className="cb-th">Ref</th><th className="cb-th">Type</th><th className="cb-th">Project / Task</th><th className="cb-th">Date</th>
                  <th className="cb-th">Submitted by</th><th className="cb-th text-right">Qty</th>{showRates && <th className="cb-th text-right">Cost</th>}<th className="cb-th">Status</th></tr></thead>
                <tbody>{rows.map((t) => (
                  <tr key={t.id} className={opening ? "cb-row cursor-wait" : "cb-row cursor-pointer"} aria-busy={opening === t.id}
                    onClick={() => open(t)} data-testid={`report-row-${t.ref}`}>
                    <td className="cb-td num text-xs">{t.ref}</td><td className="cb-td capitalize">{t.type}</td><td className="cb-td">{t.project_number} / {t.task_number}</td>
                    <td className="cb-td num text-xs">{t.date}</td><td className="cb-td">{t.submitted_by}</td>
                    <td className="cb-td num text-right">{num(t.totals?.qty, 2)} {t.totals?.uom}</td>
                    {showRates && <td className="cb-td num text-right">{usd(t.totals?.cost)}</td>}
                    <td className="cb-td"><StatusBadge status={t.status} />{opening === t.id && <span className="ml-2 text-xs text-muted-foreground">Opening…</span>}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </>
      )}
      <TransactionDetailSheet entry={sel} onClose={() => setSel(null)} showCosts={showRates} />
    </div>
  );
}

export default function Reports() {
  const [search, setSearch] = useSearchParams();
  const view = search.get("view") === "plan-progress" ? "plan-progress" : "transactions";
  if (view === "transactions" && search.get("from") === "dashboard" &&
      ["active", "approved", "pending"].includes(search.get("status_group"))) {
    return <DashboardEntries key={search.toString()} search={search} />;
  }
  return (
    <Tabs value={view} onValueChange={(value) => setSearch((current) => {
      const next = new URLSearchParams(current);
      if (value === "plan-progress") next.set("view", value);
      else next.delete("view");
      return next;
    }, { replace: true })}>
      <TabsList className="mb-4" aria-label="Reports">
        <TabsTrigger value="transactions">Cost transactions</TabsTrigger>
        <TabsTrigger value="plan-progress">Plan vs actual</TabsTrigger>
      </TabsList>
      <TabsContent value="transactions"><CostTransactions /></TabsContent>
      <TabsContent value="plan-progress"><PlanProgress search={search} setSearch={setSearch} /></TabsContent>
    </Tabs>
  );
}
