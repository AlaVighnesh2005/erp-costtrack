import { useEffect, useState } from "react";
import { CalendarDays } from "lucide-react";
import { Link } from "react-router-dom";
import SearchablePicker from "@/components/SearchablePicker";
import { Field, Sel } from "@/components/common";
import { Button } from "@/components/ui/button";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { errMsg, today, useApi } from "@/lib/api";
import { calendarDate, datesInRange, daysInWeek, mondayFor } from "@/lib/entryWeek";
import { ENTRY_PERIODS, MANUAL_CREW, selectionLink, workScopeReady } from "@/lib/workSelection";

const entryTypes = { labor: "Labor", equipment: "Equipment", material: "Material" };
const option = (row) => ({ value: row.number, label: `${row.number} · ${row.name}` });
const MAX_DATES = 31;

export default function WorkDefaults({ plannedProjects = [] }) {
  const { entryProjects: catalog, workDefault, setWorkDefault, mergeWorkHeader, can } = useApp();
  const api = useApi();
  const [form, setForm] = useState(() => workDefault || {
    project_number: "", task_number: "", crew_id: "", period: "day", start_date: today(), end_date: today(),
  });
  const [options, setOptions] = useState(null);
  const [check, setCheck] = useState(0);
  const [saved, setSaved] = useState(workDefault);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [matches, setMatches] = useState(null);
  const [quickProject, setQuickProject] = useState(null);
  const { pending, run } = usePendingAction();

  const project = form.project_number;
  const lookup = catalog?.loading || !!catalog?.error;
  const searchTerm = search.trim();
  useEffect(() => {
    if (!lookup || searchTerm.length < 2) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api.get("/entry/projects", { params: { search: searchTerm.slice(0, 80) }, signal: controller.signal })
        .then(({ data }) => { if (!controller.signal.aborted) setMatches({ term: searchTerm, projects: data.projects }); })
        .catch(() => { if (!controller.signal.aborted) setMatches({ term: searchTerm, failed: true }); });
    }, 350);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, lookup, searchTerm]);
  useEffect(() => {
    if (!project) return undefined;
    const controller = new AbortController();
    api.get("/entry/work-options", { params: { project_number: project, refresh: check > 0 }, signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setOptions({ project, data }); })
      .catch((err) => {
        if (controller.signal.aborted) return;
        const detail = errMsg(err);
        setOptions({ project, error: detail === "Not Found"
          ? "The running CostBridge server needs an update to show tasks and crews here. Ask the administrator to restart the current backend."
          : detail });
      });
    return () => controller.abort();
  }, [api, project, check]);
  const header = options?.project === project ? options : null;
  const data = header?.data;
  const knownProjects = [];
  if (workDefault) knownProjects.push({ number: workDefault.project_number, name: workDefault.project_name });
  if (quickProject?.number === project) knownProjects.push(quickProject);
  const matchedProjects = lookup && matches?.term === searchTerm ? matches.projects || [] : [];
  if (lookup) knownProjects.push(...plannedProjects, ...matchedProjects);
  const projectChoices = [...new Map([...knownProjects, ...(catalog?.projects || [])].map((row) => [row.number, row])).values()];
  const searchStatus = lookup && (searchTerm.length < 2 ? "Enter at least two characters to find a project in Oracle."
    : matches?.term !== searchTerm ? "Searching Oracle…"
    : matches.failed ? "Oracle search is unavailable. Try again or wait for the full project list."
    : "No matching project found. Try a more specific name or code.");
  const start = form.start_date, end = form.period === "day" ? start : form.end_date;
  const maxEnd = start && calendarDate(start);
  if (maxEnd) maxEnd.setDate(maxEnd.getDate() + MAX_DATES - 1);
  const dates = start && end && calendarDate(end) <= maxEnd ? datesInRange(start, end) : [];
  const taskPlans = (data?.plans || []).filter((plan) => plan.task_number === form.task_number);
  const kinds = Object.keys(entryTypes).filter((kind) => can(kind));
  const timeline = workScopeReady(form);
  const ready = timeline && !!data?.tasks.some((task) => task.number === form.task_number)
    && (form.crew_id === null || data.crews.some((crew) => crew.id === form.crew_id));
  const coverage = ready && dates.length ? kinds.map((kind) => ({
    kind,
    count: dates.filter((day) => taskPlans.some((plan) => plan.start_date <= day && plan.end_date >= day &&
      (kind === "material" ? plan.kind === "material" : plan[kind] && plan.crew_id === form.crew_id))).length,
  })) : [];
  const covered = coverage.filter(({ count }) => count > 0);
  const needsPlan = coverage.length > 0 && !coverage.some(({ count }) => count === dates.length);
  const planKind = kinds.length === 1 && kinds[0] === "material" ? "material" : "crew";
  const change = (patch) => {
    setError("");
    setSaved(null);
    setForm((previous) => ({ ...previous, ...patch }));
  };
  const periodDate = (value, period) => {
    if (period !== "week" || !value) return { start_date: value, end_date: value };
    const dates = daysInWeek(mondayFor(value));
    return { start_date: dates[0], end_date: dates[6] };
  };
  const save = (event) => {
    event.preventDefault();
    return run("save", async () => {
      setError("");
      try {
        const { data: result } = await api.put("/my-work/default", {
          project_number: project, task_number: form.task_number, crew_id: form.crew_id,
          period: form.period, start_date: start, end_date: end,
        });
        const selected = { ...result, date: result.included.includes(today()) ? today() : result.start_date };
        mergeWorkHeader?.(data);
        setWorkDefault(selected);
        setSaved(selected);
      } catch (err) { setError(errMsg(err)); }
    });
  };
  return <section className="cb-card space-y-4 p-4 sm:p-5" aria-labelledby="work-defaults-title">
    <div className="flex items-start gap-3">
      <CalendarDays className="mt-1 size-5 shrink-0 text-primary" aria-hidden="true" />
      <div><h2 id="work-defaults-title" className="text-lg font-semibold">Work defaults</h2>
        <p className="text-sm text-muted-foreground">Choose the job and work dates. CostBridge will fill this in when you open an entry or start a plan.</p></div>
    </div>
    <form className="space-y-4" onSubmit={save}>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        <Field label="Project"><SearchablePicker ariaLabel="Project" testid="work-default-project" value={project}
          options={projectChoices.map(option)} disabled={!!pending} placeholder="Select project"
          onSearch={setSearch} searchStatus={searchStatus} searchPlaceholder="Search project name or code"
          onChange={(number) => {
            setQuickProject(projectChoices.find((row) => row.number === number));
            setOptions(null);
            setCheck(0);
            change({ project_number: number, task_number: "", crew_id: "" });
          }} /></Field>
        <Field label="Task"><SearchablePicker ariaLabel="Task" testid="work-default-task" value={form.task_number}
          options={(data?.tasks || []).map(option)} disabled={!!pending || !data}
          placeholder={project && !header ? "Loading tasks…" : "Select task"} searchPlaceholder="Search task name or number"
          onChange={(task_number) => change({ task_number })} /></Field>
        <Field label="Crew / Team"><SearchablePicker ariaLabel="Crew / Team" testid="work-default-crew"
          value={form.crew_id === null ? MANUAL_CREW : form.crew_id}
          options={[{ value: MANUAL_CREW, label: "Manual entry" }, ...(data?.crews || []).map((row) => ({ value: row.id,
            label: taskPlans.some((plan) => plan.crew_id === row.id && dates.some((day) => plan.start_date <= day && plan.end_date >= day))
              ? `${row.name} · Published plan` : row.name }))]}
          disabled={!!pending || !data || !form.task_number} placeholder="Select crew or manual entry" searchPlaceholder="Search crew or team"
          onChange={(value) => change({ crew_id: value === MANUAL_CREW ? null : value })} /></Field>
        <Field label="Entry period"><Sel aria-label="Entry period" options={ENTRY_PERIODS} value={form.period} disabled={!!pending || !timeline}
          onChange={(event) => change({ period: event.target.value, ...periodDate(start, event.target.value) })} /></Field>
        <Field label={form.period === "week" ? "Choose a date in the work week" : form.period === "custom" ? "From date" : "Work date"}>
          <input aria-label="Work start date" className="cb-input" type="date" value={start} required disabled={!!pending || !timeline}
            onChange={(event) => change(form.period === "custom" ? { start_date: event.target.value } : periodDate(event.target.value, form.period))} />
        </Field>
        {form.period === "custom" && <Field label="To date"><input aria-label="Work end date" type="date" className="cb-input"
          min={start} value={end} required disabled={!!pending || !timeline} onChange={(event) => change({ end_date: event.target.value })} /></Field>}
        {form.period === "week" && start && <p className="self-end pb-2 text-sm text-muted-foreground">Week of {start} to {end}</p>}
      </div>
      {catalog?.loading && <p role="status" className="text-sm text-muted-foreground">
        The full project list is loading. Search by name or code to find a project now.</p>}
      {catalog?.error && <p role="alert" className="text-sm text-destructive">{catalog.error}{" "}
        <button className="underline" type="button" onClick={catalog.refresh}>Retry projects</button></p>}
      {header?.error && <p role="alert" className="text-sm text-destructive">{header.error}{" "}
        <button className="underline" type="button" onClick={() => { setOptions(null); setCheck((count) => count + 1); }}>Retry tasks and crews</button></p>}
      {data && !data.tasks.length && <p className="text-sm text-muted-foreground">This project has no available tasks. Ask the project planner to check the task setup.</p>}
      {timeline && start && end && calendarDate(end) > maxEnd && <p role="alert" className="text-sm text-destructive">Choose up to {MAX_DATES} work dates.</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <Button type="submit" disabled={!!pending || !ready || !dates.length}>
        {pending ? "Saving…" : "Save work defaults"}
      </Button>
    </form>
    {coverage.length > 0 && <div className="space-y-2 rounded-md border p-3 text-sm" data-testid="work-plan-guidance">
      {covered.length > 0 ? <p>Published plan available for {covered.map(({ kind, count }) =>
        `${entryTypes[kind]}${count < dates.length ? ` on ${count} of ${dates.length} dates` : ""}`).join(", ")}.</p>
        : <p>No published plan covers this task, crew and work dates.</p>}
      {needsPlan && <p className="text-muted-foreground">{can("planning")
        ? "Open Planning to publish a plan with these details, or use Manual entry for work outside a plan."
        : "Ask your planner to publish a plan for these dates. You can also record eligible work manually."}</p>}
      {can("planning") && <Button asChild size="sm" variant="outline">
        <Link to={selectionLink("/planning", { project_number: project, task_number: form.task_number,
          crew_id: form.crew_id, start_date: start, end_date: end }, { kind: planKind })}
          onClick={() => mergeWorkHeader?.(data)}>Open Planning</Link>
      </Button>}
    </div>}
    {saved && <div className="space-y-3 rounded-md border bg-muted/40 p-3 text-sm">
      <p role="status"><strong>{saved.project_number} · {saved.project_name}</strong> is selected for {saved.start_date}
        {saved.end_date !== saved.start_date ? ` to ${saved.end_date}` : ""}.</p>
      <div className="flex flex-wrap gap-2">
        {kinds.map((kind) => <Button asChild key={kind} size="sm" variant="outline">
          <Link to={selectionLink("/" + kind, saved)}>{entryTypes[kind]} Entry</Link>
        </Button>)}
      </div>
    </div>}
  </section>;
}
