import { useEffect, useState } from "react";
import { Bar as RBar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApp } from "@/context/AppContext";
import { Bar, Field, Loading, PageHeader, StatusBadge } from "@/components/common";
import SearchablePicker from "@/components/SearchablePicker";
import { errMsg, num, usd, useApi } from "@/lib/api";

const Kpi = ({ label, value, sub, testid, tone = "" }) => (
  <div className="cb-card p-4 sm:p-5">
    <div className="text-sm font-semibold text-muted-foreground">{label}</div>
    <div className={`num mt-1 break-words text-2xl font-bold tracking-tight sm:text-3xl ${tone}`} data-testid={testid}>{value}</div>
    {sub && <div className="mt-1 text-sm text-muted-foreground">{sub}</div>}
  </div>
);

const TYPE_LABEL = { labor: "Labor (hrs)", equipment: "Equipment (hrs)", material: "Material" };
const COLORS = { labor: "hsl(var(--primary))", equipment: "#2c697d", material: "#5f7451" };
const ALL_PROJECTS = "__all_projects__";

export default function Dashboard() {
  const api = useApi();
  const { master, taskName, workDefault } = useApp();
  const [project, setProject] = useState(() => master.projects.some((row) => row.number === workDefault?.project_number)
    ? workDefault.project_number : "");
  const [report, setReport] = useState(null);
  const [failure, setFailure] = useState(null);
  const [retry, setRetry] = useState(0);
  const d = report?.project === project ? report.data : null;
  const error = failure?.project === project && failure.retry === retry ? failure.message : null;
  useEffect(() => {
    const controller = new AbortController();
    api.get("/dashboard", { params: project ? { project_number: project } : {}, signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setReport({ project, data }); })
      .catch((requestError) => { if (!controller.signal.aborted) setFailure({ project, retry, message: errMsg(requestError) }); });
    return () => controller.abort();
  }, [api, project, retry]);

  return (
    <div>
      <PageHeader eyebrow="Workspace" title="Dashboard"
        desc="Track project costs and compare labor, equipment, and material usage against budget."
        actions={
          <Field label="Project" className="w-full sm:w-72">
            <SearchablePicker testid="dashboard-project-select" ariaLabel="Project"
              value={project || ALL_PROJECTS} onChange={(value) => setProject(value === ALL_PROJECTS ? "" : value)}
              options={[{ value: ALL_PROJECTS, label: "All projects" },
                ...master.projects.map((p) => ({ value: p.number, label: `${p.number} - ${p.name}` }))]} />
          </Field>
        } />
      {error ? <div className="cb-card p-4 text-sm" role="alert">{error} <button type="button" className="ml-2 text-primary underline" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : !d ? <Loading /> : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
            <Kpi label="Actual cost to date" value={usd(d.kpis.actual_cost)} sub="Submitted + approved" testid="kpi-actual-cost" />
            <Kpi label="Approved cost" value={usd(d.kpis.approved_cost)} sub="Ready for / posted to ERP" testid="kpi-approved-cost" />
            <Kpi label="Pending approval" value={usd(d.kpis.pending_cost)} sub={`${d.kpis.pending_count} entries · ${d.kpis.flagged_count} flagged`} testid="kpi-pending-cost" tone="text-warning" />
            <Kpi label="Over budget lines" value={d.kpis.over_budget} sub={`${d.kpis.erp_queue} cost lines in ERP queue`} testid="kpi-over-budget" tone={d.kpis.over_budget ? "text-destructive" : ""} />
          </div>
          <div className="grid gap-5 xl:grid-cols-3">
            <section className="cb-card xl:col-span-2" aria-labelledby="budget-table-title">
              <h2 id="budget-table-title" className="px-4 py-3.5 text-base font-semibold">Budget vs actual</h2>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[580px]" data-testid="budget-vs-actual-table" aria-labelledby="budget-table-title">
                  <thead><tr><th className="cb-th">Task</th><th className="cb-th">Resource type</th><th className="cb-th text-right">Budgeted</th>
                    <th className="cb-th text-right">Actual</th><th className="cb-th w-40">% consumed</th><th className="cb-th">Status</th></tr></thead>
                  <tbody>
                    {!d.rows.length && <tr><td colSpan={6} className="cb-td p-5 text-muted-foreground">No budget lines for this project selection.</td></tr>}
                    {d.rows.map((r) => (
                      <tr key={r.id} className="cb-row">
                        <td className="cb-td"><div>{r.task_number}</div><div className="text-xs text-muted-foreground">{r.project_number} · {taskName(r.project_number, r.task_number)}</div></td>
                        <td className="cb-td">{r.resource_type === "material" ? `Material (${r.item_number}, ${r.uom})` : TYPE_LABEL[r.resource_type]}</td>
                        <td className="cb-td num text-right">{num(r.qty)}</td>
                        <td className="cb-td num text-right">{num(r.actual)}<div className="text-xs text-muted-foreground">{usd(r.actual_cost)}</div></td>
                        <td className="cb-td"><div className="num mb-1 text-xs">{r.pct}%</div><Bar pct={r.pct} /></td>
                        <td className="cb-td"><StatusBadge status={r.status} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="cb-card p-4 sm:p-5" aria-labelledby="cost-chart-title">
              <h2 id="cost-chart-title" className="mb-3 text-base font-semibold">Actual cost by resource type</h2>
              <div className="h-64" data-testid="cost-by-type-chart">
                <ResponsiveContainer>
                  <BarChart data={Object.entries(d.cost_by_type).map(([k, v]) => ({ k, v }))}>
                    <XAxis dataKey="k" stroke="hsl(var(--muted-foreground))" fontSize={12} tickFormatter={(k) => k[0].toUpperCase() + k.slice(1)} />
                    <YAxis stroke="hsl(var(--muted-foreground))" fontSize={12} tickFormatter={(v) => `$${Math.round(v / 1000)}k`} />
                    <Tooltip cursor={{ fill: "hsl(var(--accent))" }} contentStyle={{ background: "hsl(var(--card))", border: "1px solid hsl(var(--border))" }} formatter={(v) => usd(v)} />
                    <RBar dataKey="v" radius={[4, 4, 0, 0]} isAnimationActive={false}>
                      {Object.keys(d.cost_by_type).map((k) => <Cell key={k} fill={COLORS[k]} />)}
                    </RBar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              {Object.entries(d.cost_by_type).map(([k, v]) => (
                <div key={k} className="flex justify-between border-t border-border py-2 text-sm">
                  <span className="capitalize text-muted-foreground">{k}</span><span className="num">{usd(v)}</span>
                </div>
              ))}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
