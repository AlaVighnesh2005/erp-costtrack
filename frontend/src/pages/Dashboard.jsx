import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ChevronRight } from "lucide-react";
import { Bar as RBar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApp } from "@/context/AppContext";
import { Bar, Field, Loading, PageHeader, StatusBadge } from "@/components/common";
import SearchablePicker from "@/components/SearchablePicker";
import { Button } from "@/components/ui/button";
import { errMsg, num, usd, useApi } from "@/lib/api";

function Kpi({ label, value, sub, testid, tone = "", to, onClick, pressed }) {
  const contents = <>
    <span className="flex items-start justify-between gap-2 text-sm font-semibold text-muted-foreground">
      {label}{(to || onClick) && <ChevronRight aria-hidden="true" className="h-4 w-4 shrink-0 text-link" />}
    </span>
    <span className={`num mt-1 block break-words text-2xl font-bold tracking-tight sm:text-3xl ${tone}`} data-testid={testid}>{value}</span>
    <span className="mt-1 block text-sm text-muted-foreground">{sub}</span>
  </>;
  const surface = "cb-card block h-full p-4 text-left sm:p-5";
  const interactive = surface + " transition-colors hover:border-primary/50 hover:bg-accent/30 focus-visible:ring-2 focus-visible:ring-ring";
  if (to) return <Link className={interactive} to={to}>{contents}</Link>;
  if (onClick) return <button type="button" className={interactive} aria-pressed={pressed}
    aria-controls="dashboard-budget" onClick={onClick}>{contents}</button>;
  return <div className={surface}>{contents}</div>;
}

const TYPE_LABEL = { labor: "Labor (hrs)", equipment: "Equipment (hrs)", material: "Material" };
const COLORS = { labor: "hsl(var(--primary))", equipment: "#2c697d", material: "#5f7451" };
const ALL_PROJECTS = "__all_projects__";

export default function Dashboard() {
  const api = useApi();
  const { master, taskName, workDefault, can, me } = useApp();
  const [search, setSearch] = useSearchParams();
  const [defaultProject] = useState(() => master.projects.some((row) => row.number === workDefault?.project_number)
    ? workDefault.project_number : "");
  const project = search.get("project_number") ?? defaultProject;
  const overBudget = search.get("budget_status") === "over";
  const budgetTitle = useRef(null);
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

  const showBudget = (enabled) => {
    setSearch((current) => {
      const next = new URLSearchParams(current);
      next.set("project_number", project);
      if (enabled) next.set("budget_status", "over");
      else next.delete("budget_status");
      return next;
    });
    if (enabled) {
      budgetTitle.current?.focus();
      budgetTitle.current?.scrollIntoView({ block: "start" });
    }
  };
  const detailLink = (statusGroup, budget) => {
    const query = new URLSearchParams({
      from: "dashboard", status_group: statusGroup, dashboard_project: project,
      project_number: budget?.project_number ?? project,
    });
    if (overBudget) query.set("budget_status", "over");
    if (budget) {
      query.set("task_number", budget.task_number);
      query.set("type", budget.resource_type);
      if (budget.item_number) query.set("item_number", budget.item_number);
    }
    return `/reports?${query}`;
  };
  const hasReport = can("reports");
  const showCost = me.role !== "foreman" && d?.kpis.actual_cost != null;
  const chart = (showCost ? d?.cost_by_type : d?.entries_by_type) ?? {};
  const chartTitle = showCost ? (d.scope === "mine" ? "Your cost by resource type" : "Actual cost by resource type") : "Your entries by resource type";
  const budgetRows = (d?.rows || []).filter((row) => !overBudget || row.status === "stopped");
  const projectOptions = master.projects.map((p) => ({ value: p.number, label: `${p.number} - ${p.name}` }));
  if (project && !projectOptions.some((p) => p.value === project)) projectOptions.push({ value: project, label: project });

  return (
    <div>
      <PageHeader eyebrow="Workspace" title="Dashboard"
        desc="Track project costs and compare labor, equipment, and material usage against budget."
        actions={
          <div className="flex w-full flex-wrap items-end gap-3 sm:w-auto">
            <Field label="Project" className="w-full sm:w-72">
              <SearchablePicker testid="dashboard-project-select" ariaLabel="Project" placeholder="Select project"
                value={project || ALL_PROJECTS} onChange={(value) => setSearch((current) => {
                  const next = new URLSearchParams(current);
                  next.set("project_number", value === ALL_PROJECTS ? "" : value);
                  return next;
                })}
                options={[{ value: ALL_PROJECTS, label: "All projects" },
                  ...projectOptions]} />
            </Field>
            {can("reports") && <Button asChild variant="outline">
              <Link to={"/reports?" + new URLSearchParams({ view: "plan-progress", ...(project ? { project_number: project } : {}) })}>Plan vs actual</Link>
            </Button>}
          </div>
        } />
      {error ? <div className="cb-card p-4 text-sm" role="alert">{error} <button type="button" className="ml-2 text-primary underline" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : !d ? <Loading /> : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
            <Kpi label={showCost ? (d.scope === "mine" ? "Your recorded cost" : "Actual cost to date") : "Your recorded entries"}
              value={showCost ? usd(d.kpis.actual_cost) : num(d.kpis.entry_count, 0)} sub="Submitted and approved entries"
              testid="kpi-actual-cost" to={hasReport ? detailLink("active") : undefined} />
            <Kpi label={showCost ? (d.scope === "mine" ? "Your approved cost" : "Approved cost") : "Your approved entries"}
              value={showCost ? usd(d.kpis.approved_cost) : num(d.kpis.approved_count, 0)} sub="Final approval in CostBridge"
              testid="kpi-approved-cost" to={hasReport ? detailLink("approved") : undefined} />
            <Kpi label={d.scope === "mine" ? "Your pending approval" : "Pending approval"}
              value={showCost ? usd(d.kpis.pending_cost) : num(d.kpis.pending_count, 0)}
              sub={showCost ? `${num(d.kpis.pending_count, 0)} awaiting approval · ${num(d.kpis.flagged_count, 0)} flagged`
                : `Entries awaiting approval · ${num(d.kpis.flagged_count, 0)} flagged`}
              testid="kpi-pending-cost" tone="text-warning" to={hasReport ? detailLink("pending") : undefined} />
            <Kpi label="Over budget lines" value={num(d.kpis.over_budget, 0)}
              sub={overBudget ? "Showing over-budget lines" : "Show over-budget lines"}
              testid="kpi-over-budget" tone={d.kpis.over_budget ? "text-destructive" : ""} pressed={overBudget}
              onClick={() => showBudget(!overBudget)} />
          </div>
          <div className="grid gap-5 xl:grid-cols-3">
            <section id="dashboard-budget" className="cb-card xl:col-span-2" aria-labelledby="budget-table-title">
              <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3.5">
                <h2 id="budget-table-title" tabIndex={-1} ref={budgetTitle} className="scroll-mt-24 text-base font-semibold">Budget vs actual</h2>
                {overBudget && <Button size="sm" variant="outline" onClick={() => showBudget(false)}>Show all budget lines</Button>}
                {d.scope === "mine" && <p className="w-full text-sm text-muted-foreground">Budget usage includes all entries on the task. Entry details show your own records.</p>}
              </div>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[580px]" data-testid="budget-vs-actual-table" aria-labelledby="budget-table-title">
                  <thead><tr><th className="cb-th">Task</th><th className="cb-th">Resource type</th><th className="cb-th text-right">Budgeted</th>
                    <th className="cb-th text-right">Actual</th><th className="cb-th w-40">% consumed</th><th className="cb-th">Status</th>
                    {hasReport && <th className="cb-th"><span className="sr-only">Entries</span></th>}</tr></thead>
                  <tbody>
                    {!budgetRows.length && <tr><td colSpan={hasReport ? 7 : 6} className="cb-td p-5 text-muted-foreground">
                      {overBudget ? "No budget lines are exceeded in this selection." : "No budget lines for this project selection."}
                    </td></tr>}
                    {budgetRows.map((r) => (
                      <tr key={r.id} className="cb-row">
                        <td className="cb-td"><div>{r.task_number}</div><div className="text-xs text-muted-foreground">{r.project_number} · {taskName(r.project_number, r.task_number)}</div></td>
                        <td className="cb-td">{r.resource_type === "material" ? `Material (${r.item_number}, ${r.uom})` : TYPE_LABEL[r.resource_type]}</td>
                        <td className="cb-td num text-right">{num(r.qty)}</td>
                        <td className="cb-td num text-right">{num(r.actual)}
                          {showCost && r.actual_cost != null && <div className="text-xs text-muted-foreground">{usd(r.actual_cost)}</div>}
                        </td>
                        <td className="cb-td"><div className="num mb-1 text-xs">{r.pct}%</div><Bar pct={r.pct} /></td>
                        <td className="cb-td"><StatusBadge status={r.status} label={r.status === "stopped" ? "Over budget" : undefined} />
                          {r.status === "stopped" && <div className="mt-1 whitespace-nowrap text-xs text-destructive">
                            {num(r.actual - r.qty, 2)} {r.uom} over
                          </div>}
                        </td>
                        {hasReport && <td className="cb-td whitespace-nowrap">
                          {(r.resource_type !== "material" || r.item_number) &&
                            <Link className="text-sm font-semibold text-link hover:underline" to={detailLink("active", r)}
                              aria-label={`View entries for ${r.project_number}, task ${r.task_number}, ${r.item_number || r.resource_type}`}>
                              View entries
                            </Link>}
                        </td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="cb-card p-4 sm:p-5" aria-labelledby="cost-chart-title">
              <h2 id="cost-chart-title" className="mb-3 text-base font-semibold">{chartTitle}</h2>
              <div className="h-64" data-testid="cost-by-type-chart">
                <ResponsiveContainer>
                  <BarChart data={Object.entries(chart).map(([k, v]) => ({ k, v }))}>
                    <XAxis dataKey="k" stroke="hsl(var(--muted-foreground))" fontSize={12} tickFormatter={(k) => k[0].toUpperCase() + k.slice(1)} />
                    <YAxis stroke="hsl(var(--muted-foreground))" fontSize={12} allowDecimals={showCost}
                      tickFormatter={showCost ? (v) => `$${num(v, 0)}` : undefined} />
                    <Tooltip cursor={{ fill: "hsl(var(--accent))" }} contentStyle={{ background: "hsl(var(--card))", border: "1px solid hsl(var(--border))" }}
                      formatter={(v) => [showCost ? usd(v) : num(v, 0), showCost ? "CostBridge cost" : "Entries"]} />
                    <RBar dataKey="v" radius={[4, 4, 0, 0]} isAnimationActive={false}>
                      {Object.keys(chart).map((k) => <Cell key={k} fill={COLORS[k]} />)}
                    </RBar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              {Object.entries(chart).map(([k, v]) => (
                <div key={k} className="flex justify-between border-t border-border py-2 text-sm">
                  <span className="capitalize text-muted-foreground">{k}</span><span className="num">{showCost ? usd(v) : num(v, 0)}</span>
                </div>
              ))}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
