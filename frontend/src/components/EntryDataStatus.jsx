import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { Field, Sel } from "@/components/common";
import { selectionLink } from "@/lib/workSelection";

export function ShiftPlanField({ context, value, disabled, onChange, material = false }) {
  const choices = context.plan_choices || [];
  if (choices.length < 2 && !(choices.length && value && !context.plan)) return null;
  const label = material ? "Published material plan" : "Published shift plan";
  return <div className="mb-4 max-w-md">
    <Field label={label}>
      <Sel aria-label={label} value={value || ""} disabled={disabled}
        onChange={(event) => onChange(event.target.value)} placeholder={material ? "Choose a material plan" : "Choose a shift plan"}
        options={choices.map((plan) => ({ value: plan.id, label: [
          material ? plan.items?.join(", ") : plan.shift || "Unspecified shift", `${plan.start_date} to ${plan.end_date}`,
          material && `Plan ${plan.id.slice(0, 8)}`,
        ].filter(Boolean).join(" · ") }))} />
    </Field>
  </div>;
}

function LaborPlanStatus({ context, onSelectCrew }) {
  if (context.loading || context.error || !context.selection?.task_available) return null;
  const { crew_id: crew } = context.scope;
  if (!crew) {
    const [match] = context.crews;
    if (!match) return null;
    return <div className="mt-3 flex flex-wrap items-center justify-between gap-2" data-testid="labor-choose-plan">
      <p>{context.crews.length === 1 ? "Published plan available for " + match.name + "." : "Choose a crew to view its published plan for this work date."}</p>
      {onSelectCrew && context.crews.length === 1 && <Button size="sm" variant="outline"
        onClick={() => onSelectCrew(match.id)}>Use {match.name}</Button>}
    </div>;
  }

  if (!context.plan && context.plan_choices?.length > 1) return null;
  if (!context.plan) return null;
  const workers = context.labor_plan || [];
  const available = workers.filter((worker) => !worker.reason).length;
  const hourNames = new Map((context.hour_types || []).map((hour) => [hour.code, hour.name]));
  return <section className="mt-3 rounded-md border border-border p-3" data-testid="labor-plan-status">
    {workers.length > 0 ? <>
      <h3 className="font-medium">Published crew plan</h3>
      <p className="mt-1 text-muted-foreground">{available} of {workers.length} planned workers available for time entry on this date.</p>
      <ul className="mt-2 space-y-2">
        {workers.map((worker) => <li key={worker.number} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-t border-border pt-2">
          <div>
            <span className="font-medium">{worker.number}{worker.name && " – " + worker.name}</span>
            {Object.entries(worker.hours).length > 0 && <p className="text-xs text-muted-foreground">
              {Object.entries(worker.hours).map(([code, hours]) => hours + " " + (hourNames.get(code) || code)).join(", ")} planned hours
            </p>}
          </div>
          <span className={worker.reason ? "text-xs text-warning" : "text-xs text-success"}>
            {worker.reason || "Available to load"}
          </span>
        </li>)}
      </ul>
    </> : <p>No published labor plan for this crew on this work date.</p>}
    {available < workers.length && <p className="mt-3 text-xs text-muted-foreground">
      Ask the planner to update the crew plan, or use manual entry to record hours for an eligible worker who actually worked.
    </p>}
    {onSelectCrew && (!workers.length || available < workers.length) && <Button size="sm" variant="outline" className="mt-3"
      onClick={() => onSelectCrew(null)}>Use manual entry</Button>}
  </section>;
}

export default function EntryDataStatus({ context, projectError, refreshProjects, type = context.integration?.type || "labor", labor = false, onSelectCrew, onRefresh, disabled }) {
  const { me, can } = useApp();
  const { pending, run } = usePendingAction();
  const project = context.project, selection = context.selection, integration = context.integration;
  const setupMessages = integration?.messages || [];
  const query = new URLSearchParams({ project_number: project?.number || "", business_unit_name: project?.client || "", cost_type: integration?.type || "equipment" });
  const configure = ["admin", "cost_controller"].includes(me?.role);
  const register = ["admin", "master_data_admin"].includes(me?.role);
  const material = type === "material";
  const unitName = integration?.business_unit_name;
  const unitQuery = new URLSearchParams({ business_unit_name: unitName || "" });
  const setupPending = integration?.required && !integration.ready;
  const noPlan = selection?.task_available && !context.plan && !context.plan_choices?.length && !context.loading
    && (material || context.scope?.crew_id || !context.crews?.length);
  const canPlan = can?.("planning") && (me?.role !== "store_manager" || material);
  const planningPath = selectionLink("/planning", { project_number: project?.number, task_number: context.scope?.task_number,
    crew_id: context.scope?.crew_id || null }, { kind: material ? "material" : "crew" });
  const resource = material ? "material items" : "equipment";
  return <div className="mb-4 rounded-lg border border-border bg-muted/60 p-3 text-sm" data-testid="entry-data-status">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span>{context.loading ? "Loading tasks and resources for this work date…" : context.checked_at
        ? `${context.source === "oracle" ? "Oracle project data" : "Local project data"} checked at ${new Date(context.checked_at).toLocaleTimeString()}`
        : "Choose a project, task and crew. Select Manual entry if you’re recording work without a crew plan."}</span>
      <Button size="sm" variant="outline" disabled={disabled || !!pending || context.loading || context.refreshing}
        aria-busy={!!pending} onClick={() => run("refresh", () => {
          onRefresh?.();
          return Promise.all([refreshProjects?.(), context.refresh()]);
        })} data-testid="entry-refresh-btn">{pending ? "Refreshing data…" : "Refresh data"}</Button>
    </div>
    {context.scope?.task_number && context.scope.crew_id === "" && <p className="mt-2 text-muted-foreground">
      Choose a crew or Manual entry to set the work dates.
    </p>}
    {project && selection && !context.loading && <div className="mt-3 rounded-md border border-emerald-500/20 bg-emerald-500/5 p-3" data-testid="entry-project-availability">
      <p className="font-medium">{project.number} — {project.name} · {project.status}</p>
      <p className="mt-1 text-xs text-muted-foreground">Business Unit: {project.client || "Not supplied"}{project.start_date && ` · Project dates: ${project.start_date} to ${project.end_date || "open-ended"}`}</p>
      <p className="mt-1 text-xs">{selection.project_available ? "Project available" : "Project unavailable for new entries"}{selection.task_available
        ? ` · Task ${selection.task.number} — ${selection.task.name} is valid for the selected work date.` : " · Select a task valid for the work date."}</p>
    </div>}
    {selection?.oracle_expenditure_date && selection.oracle_expenditure_date !== context.scope?.date &&
      <p className="mt-2 text-xs text-warning">Oracle demo expenditure date {selection.oracle_expenditure_date}. The CostBridge work date is {context.scope?.date}.</p>}
    {labor && <LaborPlanStatus context={context} onSelectCrew={onSelectCrew} />}
    {noPlan && <div className="mt-3 space-y-2 rounded-md border border-border bg-card p-3" data-testid="entry-plan-guidance">
      <p className="font-medium">No published {material ? "material" : "crew"} plan for this selection</p>
      <p className="text-muted-foreground">A plan can fill the rows for this task and date. {labor
        ? "For work done outside a plan, choose Manual entry and add eligible workers."
        : "You can add available Business Unit resources manually."}</p>
      {canPlan ? <Button asChild variant="outline" size="sm"><Link to={planningPath}>Open Planning for this task</Link></Button>
        : <p className="text-muted-foreground">Ask the project planner to publish a plan for your work dates.</p>}
      {context.scope?.crew_id && onSelectCrew && <Button className="ml-2" size="sm" variant="outline"
        onClick={() => onSelectCrew(null)}>Use manual entry</Button>}
    </div>}
    {(context.error || projectError) && <p className="mt-2 text-warning" role="status">{context.error || projectError}</p>}
    {context.messages?.filter((message) => !setupMessages.includes(message)).map((message) => <p key={message} className="mt-2 text-warning" role="status">{message}</p>)}
    {setupPending && selection?.task_available && !context.loading && <div className="mt-3 rounded-md border border-amber-500/30 bg-amber-500/5 p-3" data-testid="entry-oracle-readiness">
      <p className="font-medium">Oracle setup needed for {resource} in {unitName || "this Business Unit"}</p>
      {!context.resources?.length && <p className="mt-2 text-muted-foreground">{register
        ? `Choose ${unitName || "the Business Unit"} on a real resource in Master Data to make it available for entries.`
        : `Ask your master-data administrator to register the ${resource} for this Business Unit.`}</p>}
      {context.available && <p className="mt-2 text-muted-foreground">You can record these rows and save a draft now.</p>}
      {!integration.route_ready && <p className="mt-2 text-warning">A Cost Controller needs to set where Oracle should receive costs for this Business Unit.</p>}
      {integration.mapping_count === 0 ? <p className="mt-2 text-warning">A Cost Controller needs to link each {material ? "material item" : "equipment record"} to its Oracle record before you submit. Projects in this Business Unit share those links.</p>
        : integration.route_ready && <p className="mt-2 text-warning">Choose {resource} with a verified Oracle link. Ask a Cost Controller to review any missing links.</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        {configure && <Button asChild size="sm" variant="outline"><Link to={`/erp?${query}#nonlabor-setup`} data-testid="entry-oracle-setup-link">
          {integration.route_ready ? `Link ${resource} to Oracle` : "Open Oracle cost setup"}</Link></Button>}
        {register && <Button asChild size="sm" variant="outline"><Link to={`/master/${material ? "items" : "equipment"}?${unitQuery}`}
          data-testid={material ? "entry-material-master-link" : "entry-equipment-master-link"}>Open {material ? "Material Items" : "Equipment"} in Master Data</Link></Button>}
      </div>
    </div>}
  </div>;
}
