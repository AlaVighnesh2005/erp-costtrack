import { useEffect, useMemo, useState } from "react";
import { Search } from "lucide-react";
import { useApp } from "@/context/AppContext";
import { useApi } from "@/lib/api";
import SearchablePicker from "@/components/SearchablePicker";
import { rememberProject } from "@/lib/recentProject";

// Type-to-search picker backed by one shared <datalist> per page (thousands of ERP records).
export const DataList = ({ id, options }) => (
  <datalist id={id}>{options.map((o) => <option key={o.value} value={o.label} />)}</datalist>
);

export const Pick = ({ listId, options, value, onChange, testid, placeholder = "Type to search", disabled = false }) => {
  const labelOf = (v) => options.find((o) => o.value === v)?.label || v || "";
  const [text, setText] = useState(labelOf(value));
  const currentLabel = labelOf(value);
  useEffect(() => {
    if (value) setText(currentLabel);
  }, [value, currentLabel]);
  return (
    <input list={listId} disabled={disabled} className="cb-input" data-testid={testid} placeholder={placeholder} value={text}
      onChange={(e) => {
        const t = e.target.value;
        const m = options.find((o) => o.label === t || o.value === t);
        if (onChange(m ? m.value : "") !== false) setText(t);
        else setText(currentLabel);
      }} />
  );
};

const BADGE = {
  draft: ["Draft", "neutral"],
  pending_step1: ["Step 1 of 2", "warning"],
  pending_special: ["Special approval", "warning"],
  pending_step2: ["Step 2 of 2", "info"],
  approved: ["Approved in CostBridge", "approved"],
  posted: ["Available in Oracle", "success"],
  imported: ["Available in Oracle", "success"],
  rejected: ["Rejected", "error"],
  published: ["Published", "success"],
  ok: ["OK", "success"],
  warning: ["Warning", "warning"],
  exceeded: ["Exceeded", "error"],
  stopped: ["Stopped", "error"],
  no_budget: ["No budget", "neutral"],
  matches: ["Matches plan", "success"],
  within: ["Within tolerance", "info"],
  breach: ["Tolerance breach", "error"],
  absent: ["Absent / off", "neutral"],
  unplanned: ["Unplanned", "neutral"],
  plan_review: ["Plan comparison needs review", "warning"],
  queued: ["Queued", "neutral"],
  processing: ["Processing", "info"],
  sent: ["Staged in Oracle", "received"],
  error: ["Error", "error"],
  recorded: ["Recorded", "neutral"],
  sample: ["Sample - not sent", "neutral"],
  success: ["Success", "success"],
  running: ["Running...", "info"],
  partial: ["Partial", "warning"],
};

export const StatusBadge = ({ status, label, testid }) => {
  const [defaultLabel, tone] = BADGE[status] || [status, "neutral"];
  return (
    <span data-testid={testid} data-status-tone={tone} className="cb-badge whitespace-nowrap">
      {label || defaultLabel}
    </span>
  );
};

export const PageHeader = ({ eyebrow, title, desc, actions }) => (
  <div className="cb-page-header">
    <div className="min-w-0">
      {eyebrow && eyebrow !== title && <div className="cb-page-eyebrow mb-1.5">{eyebrow}</div>}
      <h1 data-testid="page-title" className="cb-page-title">{title}</h1>
      {desc && <p className="cb-page-description">{desc}</p>}
    </div>
    {actions && <div className="cb-page-actions">{actions}</div>}
  </div>
);

export const SearchField = ({ className = "", ...props }) => (
  <div className={`relative min-w-0 ${className}`}>
    <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
    <input type="search" className="cb-input pl-9" {...props} />
  </div>
);

export const Field = ({ label, children, className = "" }) => (
  <label className={`flex min-w-0 flex-col gap-1.5 ${className}`}>
    <span className="text-xs font-semibold tracking-wide text-muted-foreground">{label}</span>
    {children}
  </label>
);

export const Sel = ({ options, placeholder, className = "", ...p }) => (
  <select className={`cb-input ${className}`} {...p}>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {!!p.value && !options.some((option) => String(option.value) === String(p.value)) && <option value={p.value} disabled>{p.value} — unavailable for this selection</option>}
    {options.map((o) => (
      <option key={o.value} value={o.value} disabled={o.disabled}>{o.label}</option>
    ))}
  </select>
);

const isOracleTrue = (value) => value === true || ["y", "yes", "true", "1"].includes(String(value ?? "").trim().toLowerCase());

export const ProjectTaskFields = ({ value, onChange, testid = "pt", disabled, projects, tasks, loading = false, projectLoading = false }) => {
  const { master, mergeTasks, me } = useApp();
  const api = useApi();
  const [dynamicTasks, setDynamicTasks] = useState([]);
  const [loadingTasks, setLoadingTasks] = useState(false);

  const project = master?.projects?.find((p) => p.number === value.project_number);
  const oracleProject = !!project && (project.source === "oracle" || !!project.erp_id);
  const masterTasks = (master?.tasks || []).filter((t) => t.project_number === value.project_number
    && (!oracleProject || (isOracleTrue(t.chargeable) && isOracleTrue(t.lowest_level))));

  useEffect(() => {
    setDynamicTasks([]);
    if (tasks !== undefined) { setLoadingTasks(false); return undefined; }
    if (!value.project_number || !oracleProject || masterTasks.length > 0) {
      setLoadingTasks(false);
      return;
    }
    let active = true;
    setLoadingTasks(true);
    api.get(`/oracle/projects/${value.project_number}/tasks`)
      .then((res) => {
        if (!active) return;
        const fetched = Array.isArray(res.data) ? res.data : (res.data?.tasks || []);
        if (fetched.length > 0) {
          setDynamicTasks(fetched);
          mergeTasks?.(value.project_number, fetched);
        }
      })
      .catch((err) => console.warn("Failed to fetch tasks for project:", err))
      .finally(() => { if (active) setLoadingTasks(false); });
    return () => { active = false; };
  }, [value.project_number, oracleProject, masterTasks.length, api, mergeTasks, tasks]);

  const taskList = tasks !== undefined ? tasks : dynamicTasks.length > 0 ? dynamicTasks : masterTasks;
  const sortedTasks = [...taskList].sort((a, b) =>
    String(a.number).localeCompare(String(b.number), undefined, { numeric: true })
  );

  const sourceProjects = projects ?? master?.projects;
  const projectOptions = useMemo(() => [...(sourceProjects || [])].sort((a, b) => {
    const aOracle = a.source === "oracle" || !!a.erp_id ? 0 : 1;
    const bOracle = b.source === "oracle" || !!b.erp_id ? 0 : 1;
    return aOracle - bOracle || a.number.localeCompare(b.number, undefined, { numeric: true });
  }).map((p) => ({
    value: p.number,
    label: `${p.source === "oracle" || p.erp_id ? "☁️ " : ""}${p.number} - ${p.name}`,
    searchText: `${p.name} ${p.erp_id ?? ""}`,
  })), [sourceProjects]);
  const selectProject = (number) => {
    onChange({ project_number: number, task_number: "" });
    rememberProject(me?.user_id, number);
  };
  return (
    <>
      <Field label="Project #">
        {projects !== undefined ? (
          <SearchablePicker testid={`${testid}-project-select`} disabled={disabled} value={value.project_number}
            placeholder={projectLoading ? "Loading projects..." : "Select project"} searchPlaceholder="Search project name or ID"
            emptyText="No projects available. Refresh project data to try again."
            onChange={selectProject} options={projectOptions} />
        ) : (
          <Sel data-testid={`${testid}-project-select`} disabled={disabled} value={value.project_number} placeholder="Select project"
            onChange={(e) => selectProject(e.target.value)} options={projectOptions} />
        )}
      </Field>
      <Field label="Task #">
        <Sel data-testid={`${testid}-task-select`} disabled={disabled || !value.project_number || loading} value={value.task_number} placeholder={(loading || loadingTasks) && sortedTasks.length === 0 ? "Loading tasks..." : "Select task"}
          onChange={(e) => onChange({ task_number: e.target.value })}
          options={sortedTasks.map((t) => ({ value: t.number, label: `${t.number} - ${t.name}` }))} />
        {oracleProject && value.project_number && loadingTasks && sortedTasks.length === 0 && (
          <span className="text-[11px] text-warning">Loading chargeable tasks from Oracle...</span>
        )}
      </Field>
    </>
  );
};

export const Bar = ({ pct }) => {
  const color = pct > 100 ? "bg-destructive" : pct >= 90 ? "bg-warning" : "bg-success";
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-muted/60">
      <div className={`h-full ${color} transition-[width] duration-700`} style={{ width: `${Math.min(pct, 100)}%` }} />
    </div>
  );
};

export const Empty = ({ children }) => (
  <div className="rounded-lg border border-dashed border-border p-8 text-center text-sm text-muted-foreground">{children}</div>
);

export const Loading = () => (
  <div data-testid="loading" className="flex items-center gap-2 p-8 text-sm text-muted-foreground">
    <span className="h-2 w-2 rounded-full bg-primary motion-safe:animate-pulse" /> Loading...
  </div>
);
