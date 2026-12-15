import { useCallback, useEffect, useState } from "react";
import { LoadingPanel } from "@/components/LoadingState";
import { usePageData } from "@/hooks/usePageData";
import { Link } from "react-router-dom";
import { Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { Field, PageHeader, ProjectTaskFields, Sel, StatusBadge } from "@/components/common";
import { errMsg, today, usd, useApi } from "@/lib/api";
import SearchablePicker from "@/components/SearchablePicker";
import NewCrewDialog from "@/components/NewCrewDialog";
import OracleStaffingDialog from "@/components/OracleStaffingDialog";
import { useRememberWork } from "@/lib/recentProject";
import { linkedSelection } from "@/lib/workSelection";

const SHIFTS = ["Day Shift (06:00-14:00)", "Evening Shift (14:00-22:00)", "Night Shift (22:00-06:00)"];
const isOracleProject = (project) => !!project && (project.source === "oracle" || !!project.erp_id);
const openRecord = (row) => !["closed", "inactive", "completed", "cancelled", "rejected", "on hold", "disposed"]
  .includes(String(row.status || "Active").toLowerCase());
const sourceLabel = (row) => ({ oracle: "Oracle", sample: "Sample" }[row.source] || "Local");
const localFirst = (a, b) => Number(b.source === "local") - Number(a.source === "local");
const chargeable = (flag) => ["true", "y", "yes", "1"].includes(String(flag).toLowerCase());

function equipmentForPlan(equipment, project, mappings) {
  return equipment.filter((row) => openRecord(row) && row.availability?.toLowerCase() !== "disposed" &&
    (!project || mappings.has(row.number) || (isOracleProject(project) && row.business_unit_name
      ? row.business_unit_name === project.client : !row.current_project || row.current_project === project.number)) &&
    (!isOracleProject(project) || row.source !== "sample" || mappings.has(row.number)));
}

const blank = (kind) => ({ kind, project_number: "", task_number: "", crew_id: "", shift: SHIFTS[0], period_type: "monthly",
  start_date: today(), end_date: today(), lines: [] });

const PlanList = ({ plans, onOpen, crews, activeId }) => (
  <div className="cb-card max-h-56 divide-y divide-border overflow-y-auto xl:max-h-none" role="region"
    aria-label="Saved plans" tabIndex={plans.length ? 0 : undefined} data-testid="plan-list">
    {plans.length === 0 && <div className="p-4 text-sm text-muted-foreground">No plans yet.</div>}
    {plans.map((p) => (
      <button type="button" key={p.id} onClick={() => onOpen(p)} data-testid={`plan-list-item-${p.id}`}
        aria-current={activeId === p.id ? "true" : undefined} className="cb-plan-item">
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <span className="min-w-0 break-words text-sm font-medium">{p.project_number} / {p.task_number}</span>
          <StatusBadge status={p.status} />
        </div>
        <div className="mt-1 text-xs text-muted-foreground">
          {p.kind === "crew" ? `${crews.find((c) => c.id === p.crew_id)?.name || "-"} · ${p.shift}` : `${p.period_type}`} · {p.start_date} to {p.end_date}
        </div>
      </button>
    ))}
  </div>
);

const CrewGrid = ({ plan, setPlan, hourTypes, labor, equipment, savedTeam }) => {
  const types = hourTypes.filter((h) => h.active !== false ||
    plan.lines.some((line) => line.resource_type === h.resource_type && line.hours?.[h.code] != null));
  const COLS = [...new Map(types.map((h) => [h.code, [h.code, h.name]])).values()];
  const htFor = (rt) => types.filter((h) => h.resource_type === rt).map((h) => h.code);
  const opts = {
    labor: [...labor].sort((a, b) => Number(savedTeam.has(b.number)) - Number(savedTeam.has(a.number)) || localFirst(a, b))
      .map((row) => ({ value: row.number, label: `${row.number} - ${row.name} · ${savedTeam.has(row.number) ? "Saved Oracle project team" : sourceLabel(row)}` })),
    equipment: [...equipment].sort(localFirst).map((row) => ({ value: row.number, label: `${row.number} - ${row.name} · ${sourceLabel(row)}` })),
  };
  const setLine = (i, patch) => setPlan((p) => ({ ...p, lines: p.lines.map((l, j) => (j === i ? { ...l, ...patch } : l)) }));
  return (
    <div className="cb-card cb-plan-grid-scroll relative overflow-x-auto" role="region" aria-label="Planned crew resources" tabIndex={0}>
      <table className="cb-plan-grid w-max min-w-full" data-testid="crew-plan-grid">
        <thead><tr><th scope="col" className="cb-th">Type</th><th scope="col" className="cb-th cb-plan-resource">Employee / Equipment</th>
          {COLS.map(([c, l]) => <th scope="col" key={c} className="cb-th text-right">{l}</th>)}<th scope="col" className="cb-th" aria-label="Actions" /></tr></thead>
        <tbody>
          {plan.lines.length === 0 && <tr><td colSpan={COLS.length + 3} className="p-6 text-center text-sm text-muted-foreground">Add employees and equipment to this crew plan.</td></tr>}
          {plan.lines.map((ln, i) => {
            const allowed = htFor(ln.resource_type);
            return (
              <tr key={i} className="cb-row">
                <td className="cb-td min-w-[7.5rem]">
                  <Sel aria-label={`Resource type for row ${i + 1}`} data-testid={`plan-line-${i}-type-select`}
                    value={ln.resource_type} onChange={(e) => setLine(i, { resource_type: e.target.value, resource_number: "", hours: {} })}
                    options={[{ value: "labor", label: "Labor" }, { value: "equipment", label: "Equipment" }]} />
                </td>
                <td className="cb-td cb-plan-resource">
                  <SearchablePicker key={ln.resource_type} testid={`plan-line-${i}-resource-select`}
                    value={ln.resource_number} options={opts[ln.resource_type]}
                    placeholder={ln.resource_type === "labor" ? "Select employee" : "Select equipment"}
                    emptyText={ln.resource_type === "labor" ? "No active employees in Master Data." : "No eligible equipment in Master Data."}
                    onChange={(number) => setLine(i, { resource_number: number })} />
                </td>
                {COLS.map(([c, label]) => (
                  <td key={c} className="cb-td min-w-[4.75rem]">
                    {allowed.includes(c) ? (
                      <input type="number" min="0" max="24" step="0.5" className="cb-input num text-right" data-testid={`plan-line-${i}-hours-${c}`}
                        aria-label={`${label} hours for row ${i + 1}`}
                        value={ln.hours[c] ?? ""} onChange={(e) => setLine(i, { hours: { ...ln.hours, [c]: e.target.value === "" ? undefined : Number(e.target.value) } })} />
                    ) : <span className="block text-center text-muted-foreground">-</span>}
                  </td>
                ))}
                <td className="cb-td"><Button type="button" size="icon" variant="ghost" aria-label={`Remove resource from row ${i + 1}`}
                  onClick={() => setPlan((p) => ({ ...p, lines: p.lines.filter((_, j) => j !== i) }))} data-testid={`plan-line-${i}-remove-btn`}
                  className="text-muted-foreground hover:text-destructive"><Trash2 aria-hidden="true" /></Button></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
};

const MaterialGrid = ({ plan, setPlan, items }) => {
  const setLine = (i, patch) => setPlan((p) => ({ ...p, lines: p.lines.map((l, j) => (j === i ? { ...l, ...patch } : l)) }));
  const byNumber = new Map(items.map((item) => [item.number, item]));
  const hasPrices = plan.lines.every((line) => !line.item_number || byNumber.get(line.item_number)?.unit_cost != null);
  const total = hasPrices ? plan.lines.reduce((sum, line) =>
    sum + (line.planned_qty || 0) * (byNumber.get(line.item_number)?.unit_cost ?? 0), 0) : null;
  const itemOpts = [...items].sort(localFirst).map((x) => ({ value: x.number, label: `${x.number} - ${x.description} · ${sourceLabel(x)}` }));
  return (
    <div className="cb-card relative overflow-x-auto" role="region" aria-label="Planned materials" tabIndex={0}>
      <table className="cb-plan-grid w-full" data-testid="material-plan-grid">
        <thead><tr><th scope="col" className="cb-th">Item</th><th scope="col" className="cb-th">UOM</th><th scope="col" className="cb-th text-right">Unit cost</th>
          <th scope="col" className="cb-th text-right">Planned qty</th><th scope="col" className="cb-th text-right">Planned cost</th><th scope="col" className="cb-th" aria-label="Actions" /></tr></thead>
        <tbody>
          {plan.lines.map((ln, i) => {
            const it = byNumber.get(ln.item_number);
            return (
              <tr key={i} className="cb-row">
                <td className="cb-td min-w-[240px]"><SearchablePicker placeholder="Select item" emptyText="No items available in Master Data." testid={`mplan-line-${i}-item-select`} value={ln.item_number || ""}
                  onChange={(v) => setLine(i, { item_number: v })} options={itemOpts} /></td>
                <td className="cb-td text-xs">{it?.uom || "-"}</td>
                <td className="cb-td num text-right">{it?.unit_cost != null ? usd(it.unit_cost) : "-"}</td>
                <td className="cb-td w-32"><input type="number" min="0" className="cb-input num text-right" data-testid={`mplan-line-${i}-qty-input`} value={ln.planned_qty ?? ""}
                  aria-label={`Planned quantity for row ${i + 1}`}
                  onChange={(e) => setLine(i, { planned_qty: e.target.value === "" ? null : Number(e.target.value) })} /></td>
                <td className="cb-td num text-right">{it?.unit_cost != null ? usd((ln.planned_qty || 0) * it.unit_cost) : "-"}</td>
                <td className="cb-td"><Button type="button" size="icon" variant="ghost" aria-label={`Remove item from row ${i + 1}`}
                  onClick={() => setPlan((p) => ({ ...p, lines: p.lines.filter((_, j) => j !== i) }))}
                  className="text-muted-foreground hover:text-destructive"><Trash2 aria-hidden="true" /></Button></td>
              </tr>
            );
          })}
          <tr className="border-t border-border"><td colSpan={4} className="cb-td text-right text-muted-foreground">Total planned cost</td>
            <td className="cb-td num text-right font-semibold" data-testid="material-plan-total">{total != null ? usd(total) : "-"}</td><td /></tr>
        </tbody>
      </table>
    </div>
  );
};

const Editor = ({ kind, plan, published, setPlan, onSaved, onNew, catalog }) => {
  const api = useApi();
  const { me, master, reloadMaster, mergeOracleWorker } = useApp();
  const { pending: busy, run } = usePendingAction();
  const remove = () => run("delete", async () => {
    try { await api.delete(`/plans/${plan.id}`); toast.success("Draft plan deleted"); onNew(); onSaved(); } catch (e) { toast.error(errMsg(e)); }
  });
  const selectedProject = master.projects.find((p) => p.number === plan.project_number);
  const oracleProject = isOracleProject(selectedProject);
  const canAssign = kind === "crew" && oracleProject && ["admin", "project_manager"].includes(me.role);
  const savedTasks = master.tasks.filter((task) => task.project_number === plan.project_number && openRecord(task)
    && (!oracleProject || (chargeable(task.chargeable) && chargeable(task.lowest_level))));
  const labor = master.employees.filter(openRecord);
  const projectTeam = (oracleProject ? master.project_team_members || [] : [])
    .filter((member) => member.project_number === plan.project_number);
  const savedTeam = new Set(projectTeam.map((member) => member.employee_number));
  const covered = new Set(projectTeam.filter((member) => (!member.start_date || member.start_date <= plan.start_date)
    && (!member.end_date || member.end_date >= plan.end_date)).map((member) => member.employee_number));
  const laborByNumber = new Map(labor.map((person) => [person.number, person]));
  const assignedLabor = kind === "crew" && oracleProject ? plan.lines.filter((line) => line.resource_type === "labor" && line.resource_number) : [];
  const schedulingOnly = [], needsAssignmentCheck = [];
  for (const { resource_number: number } of assignedLabor) {
    const person = laborByNumber.get(number);
    const label = person ? `${number} · ${person.name}` : number;
    if (person && person.source !== "oracle") schedulingOnly.push(label);
    else if (!covered.has(number)) needsAssignmentCheck.push(label);
  }
  const laborLink = published?.lines.some((line) => line.resource_type === "labor") ? "/labor?" + new URLSearchParams({
    project_number: published.project_number, task_number: published.task_number, crew_id: published.crew_id,
    date: published.start_date, plan_id: published.id,
  }) : null;
  const mappings = (master.settings?.oracle?.resource_mappings || []).filter((row) =>
    row.business_unit_name === selectedProject?.client && row.oracle_resource?.trim());
  const equipment = equipmentForPlan(master.equipment, selectedProject,
    new Set(mappings.filter((row) => row.type === "equipment" && row.organization?.trim()).map((row) => row.local_number)));
  const mappedItems = new Set(mappings.filter((row) => row.type === "material").map((row) => row.local_number));
  const items = (catalog?.items || master.items).filter((row) => openRecord(row)
    && (!oracleProject || mappedItems.has(row.number) || (row.source !== "sample"
      && (!row.business_unit_name || row.business_unit_name === selectedProject.client))));
  const crews = master.crews.filter((c) => !plan.project_number
    ? true
    : oracleProject ? c.project_number === plan.project_number
      : (!c.project_number || c.project_number === plan.project_number));
  useRememberWork(me.user_id, "planning", { ...plan, date: plan.start_date },
    { project: selectedProject, tasks: savedTasks, crews }, true, kind);
  const save = (publish) => run(publish ? "publish" : "draft", async () => {
    try {
      const body = { ...plan, crew_id: plan.crew_id || null, lines: plan.lines.map((l) => (kind === "crew"
        ? { resource_type: l.resource_type, resource_number: l.resource_number, hours: Object.fromEntries(Object.entries(l.hours).filter(([, v]) => v !== undefined && v !== null)) }
        : { item_number: l.item_number, planned_qty: l.planned_qty })) };
      let { data } = plan.id ? await api.put(`/plans/${plan.id}`, body) : await api.post("/plans", body);
      setPlan(data);
      if (publish) {
        data = (await api.post(`/plans/${data.id}/publish`)).data;
        setPlan(data);
      }
      toast.success(publish ? "Plan published. It is available under Load from plan." : "Draft saved");
      onSaved();
    } catch (e) { toast.error(errMsg(e)); }
  });
  const addLine = () => setPlan((p) => ({ ...p, lines: [...p.lines, kind === "crew" ? { resource_type: "labor", resource_number: "", hours: { REG: 8 } } : { item_number: "", planned_qty: null }] }));
  const addWorkerToPlan = ({ number }) => {
    setPlan((current) => {
      if (current.project_number !== plan.project_number || current.lines.some((line) => line.resource_type === "labor" && line.resource_number === number)) return current;
      const emptyIndex = current.lines.findIndex((line) => line.resource_type === "labor" && !line.resource_number);
      const line = { resource_type: "labor", resource_number: number, hours: current.lines[emptyIndex]?.hours || { REG: 8 } };
      return { ...current, lines: emptyIndex < 0 ? [...current.lines, line] : current.lines.map((row, index) => index === emptyIndex ? line : row) };
    });
  };
  return (
    <div className="min-w-0 space-y-3">
      <div className="cb-card grid gap-3 p-3 sm:grid-cols-2 lg:grid-cols-3">
        <ProjectTaskFields testid={`${kind}-plan`} value={plan} projects={master.projects || []} tasks={savedTasks} onChange={(p) => setPlan((x) => ({ ...x, ...p,
          ...(p.project_number !== undefined ? { crew_id: "", lines: kind === "crew" ? x.lines.map((line) => ({ ...line, resource_number: "" })) : x.lines } : {}) }))} />
        <Field label={kind === "material" ? "Crew / Team (optional)" : "Crew / Team"}>
          <div className="flex gap-2">
            <Sel data-testid={`${kind}-plan-crew-select`} value={plan.crew_id || ""} placeholder="Select crew"
              onChange={(e) => setPlan((x) => ({ ...x, crew_id: e.target.value }))}
              options={crews.map((c) => ({ value: c.id, label: c.name }))} />
            {me.role !== "store_manager" && <NewCrewDialog projectNumber={plan.project_number} disabled={!!busy}
              onCreated={async (c) => { await reloadMaster(); setPlan((x) => ({ ...x, crew_id: c.id })); }} />}
          </div>
        </Field>
        {kind === "crew" ? (
            <Field label="Shift"><Sel data-testid="crew-plan-shift-select" value={plan.shift} onChange={(e) => setPlan((x) => ({ ...x, shift: e.target.value }))} options={SHIFTS.map((s) => ({ value: s, label: s }))} /></Field>
        ) : (
          <Field label="Period"><Sel data-testid="material-plan-period-select" value={plan.period_type} onChange={(e) => setPlan((x) => ({ ...x, period_type: e.target.value }))}
            options={[{ value: "weekly", label: "Weekly" }, { value: "monthly", label: "Monthly" }]} /></Field>
        )}
        <Field label="Start date"><input type="date" className="cb-input" data-testid={`${kind}-plan-start-input`} value={plan.start_date} onChange={(e) => setPlan((x) => ({ ...x, start_date: e.target.value }))} /></Field>
        <Field label="End date"><input type="date" className="cb-input" data-testid={`${kind}-plan-end-input`} value={plan.end_date} onChange={(e) => setPlan((x) => ({ ...x, end_date: e.target.value }))} /></Field>
      </div>
      {selectedProject && !savedTasks.length && (
        <p role="status" className="rounded-md border border-amber-500/30 bg-amber-500/5 px-4 py-2 text-sm text-warning">
          {oracleProject ? "No chargeable tasks are saved for this project. Ask an administrator to sync Tasks / WBS in ERP Integration."
            : "No tasks are saved for this project. Add a task in Master Data."}
        </p>
      )}
      {kind === "crew" && oracleProject && (
        <p className="text-sm text-muted-foreground">Add resource / equipment schedules people or assets from Master Data. {canAssign && "Assign worker in Oracle adds an existing employee to the project team. "}Labor Entry uses the worker's Oracle assignment dates.</p>
      )}
      {schedulingOnly.length > 0 && <p className="rounded-md border border-amber-500/30 bg-amber-500/5 p-3 text-sm text-warning" role="status">
        This plan includes local or sample workers for scheduling. To load their hours into an Oracle timesheet, select the actual assigned Oracle workers in this plan.
        <span className="mt-1 block font-medium">{schedulingOnly.join(", ")}</span>
      </p>}
      {needsAssignmentCheck.length > 0 && <p className="rounded-md border border-warning/20 bg-warning/5 p-3 text-sm text-warning" role="status">
        Check the Oracle assignments for these workers across the plan dates. Labor Entry loads workers whose assignment covers the work date.
        <span className="mt-1 block font-medium">{needsAssignmentCheck.join(", ")}</span>
      </p>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-base font-semibold md:text-lg">{kind === "crew" ? "Assigned resources - planned hours by hour type / day" : "Planned consumption for the period"}</h3>
        <div className="flex flex-wrap gap-2">
          {canAssign && <OracleStaffingDialog key={plan.project_number} projectNumber={plan.project_number} canResolve={me.role === "admin"}
            startDate={plan.start_date} endDate={plan.end_date} disabled={me.auth !== "oracle" || !!busy}
            onSaved={({ worker, assignment }) => mergeOracleWorker(worker, assignment)} onAddToPlan={addWorkerToPlan} />}
          <Button size="sm" variant="ghost" onClick={addLine} data-testid={`${kind}-plan-add-line-btn`}><Plus className="mr-1 h-4 w-4" />{kind === "crew" ? "Add resource / equipment" : "Add item"}</Button>
        </div>
      </div>
      {kind === "crew" ? <CrewGrid plan={plan} setPlan={setPlan} hourTypes={catalog?.hour_types || master.hour_types}
        labor={labor} equipment={equipment} savedTeam={savedTeam} />
        : <MaterialGrid plan={plan} setPlan={setPlan} items={items} />}
      <p className="text-xs text-muted-foreground">
        {kind === "crew" ? "Planned hours apply to each day in the range - same hour-type taxonomy as Rate Cards and Timesheets. Publishing checks that no resource is double-booked on the same shift." :
          "Unit cost comes from the saved item in Master Data. Issues during this period are checked against planned quantity using the tolerance from Setup."}
      </p>
      <div className="cb-plan-actions" role="group" aria-label="Plan actions">
        <Button variant="outline" className="px-2 sm:px-4" disabled={!!busy} onClick={() => save(false)} data-testid={`${kind}-plan-save-draft-btn`}>{busy === "draft" ? "Saving draft…" : "Save draft"}</Button>
        <Button className="px-2 sm:px-4" disabled={!!busy} onClick={() => save(true)} data-testid={`${kind}-plan-publish-btn`}>{busy === "publish" ? "Publishing plan…" : "Publish plan"}</Button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {laborLink && <Button asChild variant="outline" className="h-auto min-h-10 whitespace-normal text-left"><Link to={laborLink}>Open published plan in Labor Entry</Link></Button>}
        {published && plan.status === "published" && <Button asChild variant="outline">
          <Link to={"/reports?" + new URLSearchParams({ view: "plan-progress", project_number: published.project_number,
            plan_id: published.id })}>Track actuals</Link>
        </Button>}
        <Button variant="ghost" disabled={!!busy} onClick={onNew} data-testid={`${kind}-plan-new-btn`}>New plan</Button>
        {plan.id && plan.status === "draft" && (
          <Button variant="ghost" disabled={!!busy} className="text-destructive" onClick={remove} data-testid={`${kind}-plan-delete-btn`}><Trash2 className="mr-1 h-4 w-4" />{busy === "delete" ? "Deleting draft…" : "Delete draft"}</Button>
        )}
        {plan.status && <StatusBadge status={plan.status} testid={`${kind}-plan-status`} />}
      </div>
    </div>
  );
};

const PlanTab = ({ kind }) => {
  const api = useApi();
  const { master, workDefault } = useApp();
  const initialPlan = () => {
    const linked = linkedSelection(window.location.search);
    const scope = linked || workDefault;
    if (!scope || !master.projects.some((project) => project.number === scope.project_number)) return blank(kind);
    return { ...blank(kind), project_number: scope.project_number, task_number: scope.task_number || "",
      crew_id: scope.crew_id || "",
      ...(linked?.start_date && linked?.end_date ? { start_date: linked.start_date, end_date: linked.end_date } : {}) };
  };
  const [plan, setPlan] = useState(initialPlan);
  const [catalog, setCatalog] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    let checkedAt = 0;
    const refresh = async () => {
      if (pending || document.visibilityState === "hidden" || Date.now() - checkedAt < 30000) return;
      pending = true;
      try {
        const { data } = await api.get("/planning/catalog", { params: { kind }, signal: controller.signal });
        if (!controller.signal.aborted) setCatalog({ api, kind, data });
      } catch {
        // Keep the current choices while the next visible refresh retries.
      } finally {
        pending = false;
        checkedAt = Date.now();
      }
    };
    refresh();
    const timer = window.setInterval(refresh, 60000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [api, kind]);
  const read = useCallback(async (signal) => (await api.get("/plans", { params: { kind }, signal })).data, [api, kind]);
  const { data: plans, error, reload } = usePageData(read);
  const open = (p) => setPlan({ ...blank(kind), ...p, crew_id: p.crew_id || "", lines: p.lines.map((l) => ({ ...l, hours: { ...(l.hours || {}) } })) });
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(13rem,15rem)_minmax(0,1fr)]">
      <div className="min-w-0"><div className="cb-eyebrow mb-2">Plans</div>
        {plans ? <PlanList plans={plans} onOpen={open} crews={master.crews} activeId={plan.id} />
          : <LoadingPanel message="Loading plans…" error={error} onRetry={reload} />}
      </div>
      <Editor kind={kind} plan={plan} published={plans?.find((row) => row.id === plan.id && row.status === "published")}
        catalog={catalog?.api === api && catalog.kind === kind ? catalog.data : null}
        setPlan={setPlan} onSaved={reload} onNew={() => setPlan(initialPlan())} />
    </div>
  );
};

export default function Planning() {
  const { me } = useApp();
  const crewAllowed = me.role !== "store_manager";
  const materialRequested = new URLSearchParams(window.location.search).get("kind") === "material";
  return (
    <div>
      <PageHeader eyebrow="Planning" title="Crew & Material Planning" desc="Assign employees and equipment to a crew against Project# / Task# for a date range and shift. Published plans auto-fill the timesheets." />
      <Tabs defaultValue={crewAllowed && !materialRequested ? "crew" : "material"}>
        <TabsList className="mb-4 h-auto max-w-full flex-wrap justify-start">
          {crewAllowed && <TabsTrigger value="crew" data-testid="planning-tab-crew">Crew plan (Labor & Equipment)</TabsTrigger>}
          <TabsTrigger value="material" data-testid="planning-tab-material">Material plan</TabsTrigger>
        </TabsList>
        {crewAllowed && <TabsContent value="crew"><PlanTab kind="crew" /></TabsContent>}
        <TabsContent value="material"><PlanTab kind="material" /></TabsContent>
      </Tabs>
    </div>
  );
}
