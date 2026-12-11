import { useEffect, useMemo, useRef, useState } from "react";
import { Clock3, ExternalLink, Plus, X } from "lucide-react";
import { toast } from "sonner";
import { Field } from "@/components/common";
import SearchablePicker from "@/components/SearchablePicker";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { usePendingAction } from "@/hooks/usePendingAction";
import { useApp } from "@/context/AppContext";
import { errMsg, useApi } from "@/lib/api";
import { selectionLink } from "@/lib/workSelection";

const workerMessages = {
  offline: "Automatic sending is offline. Ask your administrator to start the CostBridge sending worker.",
  starting: "The automatic sending worker is starting.",
  missing_oracle_url: "Automatic sending needs the Oracle Fusion URL on the CostBridge server.",
  missing_integration_account: "Automatic sending needs an Oracle integration account configured on the CostBridge server.",
  invalid_oauth_setup: "The sending worker needs the Oracle Fusion OAuth configuration.",
  sender_mode_mismatch: "The CostBridge API and worker need the same Oracle authentication mode.",
  sender_tenant_mismatch: "The CostBridge API and worker need the same Oracle Fusion URL.",
  missing_time_zones: "The worker needs time zone data.",
  error: "The worker needs attention. Check its server log.",
  oauth_unavailable: "The worker cannot reach Oracle’s identity service.",
  oracle_unavailable: "The worker cannot connect to Oracle.",
};

function localTime(value) {
  if (!value) return "Choose a time";
  const [hour, minute] = value.split(":").map(Number);
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}

export function formatScheduledTime(value, timeZone) {
  if (!value || !timeZone) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const options = { timeZone, weekday: "short", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit", timeZoneName: "short" };
  try { return new Intl.DateTimeFormat(undefined, options).format(date); }
  catch { return new Intl.DateTimeFormat(undefined, { ...options, timeZone: "UTC" }).format(date); }
}

const zoneLabel = (zone) => (zone || "").replaceAll("_", " ");
const ENTRY_LINKS = [["labor", "Labor Entry"], ["equipment", "Equipment Entry"], ["material", "Material Entry"]];

function SendingConnection({ mode, schedule }) {
  if (mode !== "personal") return null;
  const expiry = formatScheduledTime(schedule?.connection_expires_at, schedule?.time_zone);
  return <p className="text-xs text-muted-foreground">
    {expiry ? `Your sending connection is valid until ${expiry}. Signing in to Oracle again renews it.`
      : "Turning this on uses the Oracle account you signed in with. CostBridge keeps an encrypted copy of that sign-in for up to 7 days so it can send after you sign out."}
  </p>;
}

function ProjectWorkStatus({ project, work }) {
  const { can } = useApp();
  if (!work) return null;
  const draft = work.draft;
  const destinationReview = work.needs_destination_review || 0;
  const destination = { project_number: project };
  const draftArea = ENTRY_LINKS.find(([key]) => key === draft?.type);
  return <div className="space-y-2 rounded-md border px-3 py-2 text-sm">
    {work.queued > 0 ? <p className="font-medium">{work.queued} of your approved cost {work.queued === 1 ? "line is" : "lines are"} queued for Oracle.</p>
      : !destinationReview && <p className="font-medium">There are no approved costs ready for your schedule on this project.</p>}
    {destinationReview > 0 && <p className="text-warning">
      {destinationReview} of your approved cost lines {destinationReview === 1 ? "needs" : "need"} Oracle destination verification before automatic sending.
      {" "}Review {destinationReview === 1 ? "it" : "them"} under Cost transactions.
    </p>}
    {work.in_review > 0 && <p className="text-muted-foreground">{work.in_review} {work.in_review === 1 ? "entry is" : "entries are"} awaiting final approval.
      {can?.("approvals") && <> <a className="text-link underline" href="/approvals">Open Approvals</a></>}</p>}
    {work.needs_attention > 0 && <p className="text-muted-foreground">{work.needs_attention} Oracle cost {work.needs_attention === 1 ? "line needs" : "lines need"} attention.
      {" "}<a className="text-link underline" href="/erp?status=error#cost-transactions">Review cost transactions</a></p>}
    {work.received > 0 && <p className="text-muted-foreground">{work.received} cost {work.received === 1 ? "line has" : "lines have"} already reached Oracle.</p>}
    {work.queued === 0 && work.in_review === 0 && !destinationReview && <div className="flex flex-wrap gap-x-4 gap-y-1">
      {draftArea && can?.(draft.type) ? <a className="text-link underline" href={selectionLink("/" + draft.type, destination,
        draft.weekly_entry_id ? { resume_week: draft.weekly_entry_id } : { resume_entry: draft.id })}>Continue in {draftArea[1]}</a>
        : ENTRY_LINKS.filter(([key]) => can?.(key)).map(([key, label]) =>
          <a key={key} className="text-link underline" href={selectionLink("/" + key, destination)}>Open {label}</a>)}
      {can?.("planning") && <a className="text-link underline" href={selectionLink("/planning", destination)}>Open Planning</a>}
    </div>}
  </div>;
}

function TimeZone({ value, onChange, preferred, disabled }) {
  const options = useMemo(() => {
    const browser = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const zones = Intl.supportedValuesOf?.("timeZone") || [];
    return [...new Set([preferred, browser, "UTC", "Asia/Kolkata", value, ...zones].filter(Boolean))]
      .map((zone) => ({ value: zone, label: zoneLabel(zone) }));
  }, [preferred, value]);
  return <Field label="Time zone">
    <SearchablePicker options={options} value={value} onChange={onChange} placeholder="Choose time zone"
      searchPlaceholder="Search by city or region" disabled={disabled} ariaLabel="Time zone" />
  </Field>;
}

function ScheduleFields({ form, setForm, preferred, disabled, timeLabel = "Send time" }) {
  return <div className="grid gap-3 sm:grid-cols-2">
    <Field label={timeLabel}>
      <input type="time" aria-label={timeLabel} className="cb-input" value={form.send_time} disabled={disabled}
        onChange={(event) => setForm({ ...form, send_time: event.target.value })} />
    </Field>
    <TimeZone value={form.time_zone} preferred={preferred} disabled={disabled}
      onChange={(time_zone) => setForm({ ...form, time_zone })} />
  </div>;
}

function BacklogChoice({ saved, checked, onChange, disabled, destinationReviewShown }) {
  if (!saved || (saved.enabled && !saved.identity_changed)) return null;
  return <div className="space-y-2">
    {saved.queued_before_enablement > 0 && <label className="flex items-center gap-2 text-sm">
      <input type="checkbox" checked={!!checked} disabled={disabled}
        onChange={(event) => onChange(event.target.checked)} />
      Include my {saved.queued_before_enablement} already-approved cost lines for this Oracle connection
    </label>}
    {!destinationReviewShown && saved.queued_for_review > 0 && <p className="text-sm text-muted-foreground">
      {saved.queued_for_review} queued cost {saved.queued_for_review === 1 ? "line needs" : "lines need"} a Cost Controller to verify the Oracle destination before sending.
    </p>}
  </div>;
}

function ResumeProjectChoice({ saved, checked, onChange, disabled }) {
  if (!saved?.project_number || saved.enabled) return null;
  return <label className="flex items-center gap-2 text-sm">
    <input type="checkbox" checked={!!checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
    Resume automatic sending for all submitters on this project
  </label>;
}

function initialCutoff(saved, browserZone) {
  return {
    send_time: saved.personal?.send_time || saved.send_time || "18:00",
    time_zone: saved.personal?.time_zone || saved.time_zone || browserZone,
    include_existing: false, resume_project: false,
  };
}

function scheduleRequest(form) {
  return { send_time: form.send_time, time_zone: form.time_zone, include_existing: !!form.include_existing,
    enabled: true, start_my_schedule: true, ...(form.resume_project ? { resume_project: true } : {}) };
}

function canSchedule(saved, form) {
  return saved?.worker_state === "ready" && !!form?.send_time && !!form?.time_zone
    && (!saved.project_number || saved.enabled || form.resume_project);
}

function BatchProjectSchedules({ options, initialProject, browserZone, onClose, onSaved }) {
  const api = useApi();
  const { pending, run } = usePendingAction();
  const [selected, setSelected] = useState([]);
  const [rows, setRows] = useState({});
  const requests = useRef(new Map());
  const path = (project) => `/erp/auto-send/projects/${encodeURIComponent(project)}`;
  const patchRow = (project, values) => setRows((current) => ({ ...current, [project]: { ...current[project], ...values } }));
  const loadProject = (project) => {
    requests.current.get(project)?.abort();
    const control = new AbortController();
    requests.current.set(project, control);
    patchRow(project, { saved: null, error: null, done: false });
    api.get(path(project), { signal: control.signal }).then(({ data }) => {
      if (!control.signal.aborted) patchRow(project, { saved: data, form: initialCutoff(data, browserZone) });
    }).catch((error) => {
      if (!control.signal.aborted) patchRow(project, { error: errMsg(error) });
    });
  };
  useEffect(() => {
    const inFlight = requests.current;
    return () => inFlight.forEach((request) => request.abort());
  }, []);
  const choose = (next) => {
    for (const project of selected) {
      if (!next.includes(project)) {
        requests.current.get(project)?.abort();
        requests.current.delete(project);
      }
    }
    setRows((current) => Object.fromEntries(Object.entries(current).filter(([project]) => next.includes(project))));
    for (const project of next) {
      if (!selected.includes(project)) loadProject(project);
    }
    setSelected(next);
  };
  const unsaved = selected.filter((project) => !rows[project]?.done);
  const save = () => run("batch", async () => {
    let failures = 0;
    for (let offset = 0; offset < unsaved.length; offset += 3) {
      await Promise.all(unsaved.slice(offset, offset + 3).map(async (project) => {
        try {
          const { data } = await api.put(path(project), scheduleRequest(rows[project].form));
          patchRow(project, { saved: data, form: initialCutoff(data, browserZone), done: true, saveError: null });
        } catch (error) {
          failures += 1;
          patchRow(project, { saveError: errMsg(error) });
        }
      }));
    }
    const saved = unsaved.length - failures;
    if (saved) {
      toast.success(`Saved automatic sending for ${saved} ${saved === 1 ? "project" : "projects"}`);
      onSaved();
    }
  });
  return <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
    <DialogContent allowPopoverScroll className="max-h-[90dvh] overflow-y-auto sm:max-w-3xl">
      <DialogHeader>
        <DialogTitle>Schedule several projects</DialogTitle>
        <DialogDescription>Choose up to 12 projects and set the cutoff for each one. Only your approved costs can be sent.</DialogDescription>
      </DialogHeader>
      <Field label="Oracle projects">
        <SearchablePicker options={options.map((option) => ({ ...option,
          disabled: selected.length === 12 && !selected.includes(option.value) }))}
          multiple selectedCountLabel={(count) => `${count} projects selected`}
          value={selected} onChange={choose} ariaLabel="Oracle projects for automatic sending"
          placeholder="Select projects" disabled={!!pending} />
      </Field>
      {initialProject && !selected.includes(initialProject) && !selected.length && <Button size="sm" variant="outline"
        onClick={() => choose([initialProject])}>Include {initialProject}</Button>}
      {selected.map((project) => {
        const row = rows[project];
        const label = options.find((option) => option.value === project)?.label || project;
        const { saved, form } = row || {};
        const change = (values) => patchRow(project, { form: values, done: false, saveError: null });
        return <fieldset className="space-y-3 rounded-md border p-3" key={project}>
          <legend className="px-1 text-sm font-semibold">{label}</legend>
          {row?.error ? <p role="alert" className="text-sm text-destructive">{row.error} <button type="button"
            className="underline" onClick={() => loadProject(project)}>Retry</button></p>
            : !saved ? <p role="status" className="text-sm text-muted-foreground">Loading schedule…</p> : <>
              <ProjectWorkStatus project={project} work={saved.work} />
              <ScheduleFields form={form} setForm={change} disabled={!!pending} />
              <ResumeProjectChoice saved={saved} checked={form.resume_project} disabled={!!pending}
                onChange={(resume_project) => change({ ...form, resume_project })} />
              <BacklogChoice saved={saved.personal} checked={form.include_existing} disabled={!!pending}
                destinationReviewShown={saved.work?.needs_destination_review === saved.personal?.queued_for_review}
                onChange={(include_existing) => change({ ...form, include_existing })} />
              {saved.worker_state !== "ready" && <p className="text-sm text-warning">{workerMessages[saved.worker_state]}
                {" "}<button type="button" className="underline" onClick={() => loadProject(project)}>Refresh</button></p>}
              {row.done && <p role="status" className="text-sm text-success">Schedule saved</p>}
              {row.saveError && <p role="alert" className="text-sm text-destructive">{row.saveError}</p>}
            </>}
        </fieldset>;
      })}
      {selected.some((project) => rows[project]?.saved?.auth_mode === "personal") && <SendingConnection mode="personal" />}
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" disabled={!!pending} onClick={onClose}>Done</Button>
        <Button disabled={!!pending || !unsaved.length || unsaved.some((project) => !canSchedule(rows[project]?.saved, rows[project]?.form))}
          onClick={save}>{pending ? "Saving schedules…" : "Schedule selected projects"}</Button>
      </div>
    </DialogContent>
  </Dialog>;
}

function useSchedule(path) {
  const api = useApi();
  const [result, setResult] = useState(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (!path) return undefined;
    const control = new AbortController();
    api.get(path, { signal: control.signal }).then(({ data }) => {
      if (!control.signal.aborted) setResult({ path, version, data });
    }).catch((problem) => {
      if (!control.signal.aborted) setResult({ path, version, error: errMsg(problem) });
    });
    return () => control.abort();
  }, [api, path, version]);
  const current = result?.path === path && result?.version === version ? result : null;
  return {
    api, saved: current?.data, error: current?.error,
    accept: (data) => setResult({ path, version, data }), refresh: () => setVersion((count) => count + 1),
  };
}

export default function AutoSendSettings({ project, projects, verifiedProject, workDates, activeDate }) {
  const selected = verifiedProject?.number === project ? verifiedProject : projects?.find((row) => row.number === project);
  if (!project || !(selected?.source === "oracle" || selected?.erp_id)) return null;
  return <PersonalAutoSend key={project} project={project} workDates={workDates} activeDate={activeDate} />;
}

function PersonalAutoSend({ project, workDates, activeDate }) {
  const { can } = useApp();
  const path = `/erp/auto-send/preferences/${encodeURIComponent(project)}`;
  const { api, saved, error, accept, refresh } = useSchedule(path);
  const { pending, run } = usePendingAction();
  const [form, setForm] = useState(null);
  const [extraDate, setExtraDate] = useState("");
  const [extraTime, setExtraTime] = useState("");
  const [showExceptions, setShowExceptions] = useState(false);
  const editing = form?.project === project;
  const orderedDates = [...workDates].sort();
  const previewDates = orderedDates.slice(0, 7);
  const remainingDates = orderedDates.length - previewDates.length;

  const save = (values) => run("save", async () => {
    // Pausing uses the saved cutoff so a half-edited time cannot block the opt-out.
    const cutoff = values.enabled ? values : saved;
    try {
      const { data } = await api.put(path, {
        enabled: values.enabled, send_time: cutoff.send_time, time_zone: cutoff.time_zone,
        date_times: cutoff.date_times, include_existing: values.enabled && !!values.include_existing,
      });
      accept(data);
      setForm(null);
      toast.success(data.enabled ? `Automatic sending schedule saved for ${project}` : `Automatic sending turned off for ${project}`);
    } catch (problem) { toast.error(`Could not save automatic sending for ${project}. ${errMsg(problem)}`); }
  });
  const edit = (enable = saved.enabled) => {
    setExtraDate((orderedDates.includes(activeDate) ? activeDate : orderedDates[0]) || "");
    setExtraTime(saved.send_time);
    setShowExceptions(Object.keys(saved.date_times || {}).length > 0);
    setForm({ ...saved, project, include_existing: false, enabled: enable });
  };
  const projectEnabled = saved?.project_enabled === true;
  const next = formatScheduledTime(saved?.next_run_at, saved?.time_zone);
  const time = saved?.enabled ? saved.send_time : saved?.project_send_time;
  const zone = zoneLabel(saved?.enabled ? saved.time_zone : saved?.project_time_zone);
  const cutoff = [time && localTime(time), zone].filter(Boolean).join(" · ");
  let scheduleSummary = cutoff ? `Project default ${cutoff}` : "Project default unavailable";
  if (saved?.enabled) {
    scheduleSummary = next ? `Next cutoff ${next}`
      : [cutoff && `Saved schedule ${cutoff}`, "Next cutoff unavailable"].filter(Boolean).join(" · ");
  }
  return <>
    <section aria-label="Automatic Oracle sending" data-testid="personal-auto-send" className="cb-card mb-4 flex flex-wrap items-center justify-between gap-3 px-4 py-3">
      <div className="flex min-w-0 items-start gap-2">
        <Clock3 className="mt-0.5 h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
        <div>
          <h2 className="text-sm font-semibold">Automatic Oracle sending</h2>
          {error ? <p role="status" className="text-sm text-warning">Schedule unavailable. You can continue entering work.</p>
            : !saved ? <p role="status" className="text-sm text-muted-foreground">Checking the project schedule…</p>
              : !projectEnabled ? <p className="text-sm text-muted-foreground">
                Off for this project. An admin or Cost Controller can enable it in ERP Integration.
              </p> : <>
                <p className="text-sm text-muted-foreground">{saved.connection_needed ? "Your Oracle connection needs renewal. Sign in again with Oracle or edit and save your schedule."
                  : saved.identity_changed ? "Save your schedule again to connect your Oracle account"
                  : `Automatic sending ${saved.enabled ? "on" : "off"} · ${scheduleSummary}`}</p>
                <p className="text-xs text-muted-foreground">At your scheduled time and time zone, CostBridge sends your approved work dates up to that day, even after you close this page.</p>
                {!saved.enabled && <p className="text-xs text-muted-foreground">With automatic sending off, your approved costs stay in the queue for a manual push.</p>}
              </>}
          {projectEnabled && workerMessages[saved?.worker_state] && <p className="mt-1 text-xs text-warning">{workerMessages[saved.worker_state]}</p>}
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {error && <Button size="sm" variant="outline" onClick={refresh}>Retry</Button>}
        {!error && saved && !projectEnabled && <>
          <Button size="sm" variant="ghost" onClick={refresh}>Refresh schedule</Button>
          {can?.("erp") && <Button size="sm" variant="outline" asChild>
            <a href={`/erp?schedule_project=${encodeURIComponent(project)}#automatic-oracle-sending`} target="_blank" rel="noopener">
              Open project schedule<ExternalLink aria-hidden="true" /><span className="sr-only"> (opens in a new tab)</span>
            </a>
          </Button>}
        </>}
        {!error && projectEnabled && <>
          {!saved.enabled && <Button size="sm" variant="secondary" disabled={!!pending}
            onClick={() => saved.queued_before_enablement || saved.queued_for_review || !saved.send_time || !saved.time_zone
              ? edit(true) : save({ ...saved, enabled: true })}>Turn on</Button>}
          <Button size="sm" variant="outline" disabled={!!pending} onClick={() => edit()}>Edit schedule</Button>
        </>}
      </div>
    </section>
    <Dialog open={projectEnabled && editing} onOpenChange={(open) => { if (!open && !pending) setForm(null); }}>
      <DialogContent allowPopoverScroll className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Edit automatic sending</DialogTitle>
          <DialogDescription>Set a cutoff for your approved costs on {project}. A running server worker can send them while your browser is closed.</DialogDescription>
        </DialogHeader>
        {editing && <div className="space-y-4">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={form.enabled} disabled={!!pending}
              onChange={(event) => setForm({ ...form, enabled: event.target.checked })} /> Automatically send my approved entries
          </label>
          {form.enabled && <>
            <ScheduleFields form={form} setForm={setForm} preferred={saved.project_time_zone} disabled={!!pending} />
            <details className="rounded-md border p-3" open={showExceptions}
              onToggle={(event) => setShowExceptions(event.currentTarget.open)}>
              <summary className="cursor-pointer text-sm font-medium">Date exceptions</summary>
              <div className="mt-3 flex flex-wrap items-end gap-2">
                <Field label="Date"><input aria-label="Exception date" className="cb-input" type="date" value={extraDate}
                  onChange={(event) => setExtraDate(event.target.value)} /></Field>
                <Field label="Send time"><input aria-label="Exception time" className="cb-input" type="time" value={extraTime}
                  onChange={(event) => setExtraTime(event.target.value)} /></Field>
                <Button size="sm" variant="secondary" disabled={!!pending || !extraDate || !extraTime}
                  onClick={() => setForm({ ...form, date_times: { ...form.date_times, [extraDate]: extraTime } })}><Plus className="h-4 w-4" />Add</Button>
              </div>
              {Object.entries(form.date_times || {}).sort().map(([date, time]) => <div key={date} className="mt-2 flex items-center justify-between gap-2 text-sm">
                <span>{date} · {localTime(time)}</span><Button size="icon" variant="ghost" disabled={!!pending}
                  aria-label={`Remove exception for ${date}`} onClick={() => {
                    const dates = { ...form.date_times };
                    delete dates[date];
                    setForm({ ...form, date_times: dates });
                  }}><X className="h-4 w-4" /></Button>
              </div>)}
            </details>
            {previewDates.length > 0 && <p className="text-xs text-muted-foreground">
              {previewDates.map((date) => `${date} at ${localTime(form.date_times?.[date] || form.send_time)}`).join(" · ")}
              {remainingDates > 0 && ` · +${remainingDates} more`}
            </p>}
            <BacklogChoice saved={saved} checked={form.include_existing} disabled={!!pending}
              onChange={(include_existing) => setForm({ ...form, include_existing })} />
            <SendingConnection mode={saved.auth_mode} schedule={saved} />
          </>}
          <p className="text-xs text-muted-foreground">Costs approved after a cutoff wait for the next run.</p>
          <div className="flex justify-end gap-2">
            <Button variant="outline" disabled={!!pending} onClick={() => setForm(null)}>Cancel</Button>
            <Button disabled={!!pending || (form.enabled && (!form.send_time || !form.time_zone))} onClick={() => save(form)}>
              {pending ? "Saving…" : "Save schedule"}
            </Button>
          </div>
        </div>}
      </DialogContent>
    </Dialog>
  </>;
}

export function ProjectAutoSend({ projects, initialProject = "" }) {
  const [project, setProject] = useState(initialProject);
  const [draft, setDraft] = useState(null);
  const [myDraft, setMyDraft] = useState(null);
  const [batch, setBatch] = useState(false);
  const section = useRef(null);
  useEffect(() => {
    if (!initialProject) return;
    section.current?.scrollIntoView({ block: "start" });
    section.current?.focus({ preventScroll: true });
  }, [initialProject]);
  const path = project ? `/erp/auto-send/projects/${encodeURIComponent(project)}` : null;
  const { api, saved, error, accept, refresh } = useSchedule(path);
  const { pending, run } = usePendingAction();
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const form = saved && (draft || { ...saved, time_zone: saved.time_zone || browserZone });
  const personal = saved?.personal;
  const myForm = saved && (myDraft || initialCutoff(saved, browserZone));
  const next = formatScheduledTime(personal?.next_run_at, personal?.time_zone);
  const here = formatScheduledTime(personal?.next_run_at, browserZone);
  const projectPaused = !!saved?.project_number && !saved.enabled;
  const active = personal?.enabled && !personal?.identity_changed && !personal?.connection_needed;
  const waitingForWorker = form?.enabled && saved.worker_state !== "ready";
  const options = projects.map((row) => ({ value: row.number, label: `${row.number} - ${row.name}` }));
  if (project && !options.some((option) => option.value === project)) {
    options.unshift({ value: project, label: project });
  }
  const save = () => run("policy", async () => {
    try {
      const { data } = await api.put(path, { enabled: form.enabled, time_zone: form.time_zone, send_time: form.send_time });
      accept(data);
      setDraft(null);
      toast.success(data.enabled ? "Project schedule enabled" : "Project schedule paused");
    } catch (failure) { toast.error(errMsg(failure)); }
  });
  const saveMine = (enabled) => run("personal", async () => {
    try {
      if (enabled) {
        const { data } = await api.put(path, scheduleRequest({ ...myForm, include_existing: !active && myForm.include_existing }));
        accept(data);
        toast.success(`Automatic sending scheduled for ${project}`);
      } else {
        const { data } = await api.put(`/erp/auto-send/preferences/${encodeURIComponent(project)}`, {
          enabled: false, send_time: personal.send_time, time_zone: personal.time_zone,
          date_times: personal.date_times || {},
        });
        accept({ ...saved, personal: data });
        toast.success(`Your automatic sending is paused for ${project}`);
      }
      setMyDraft(null);
    } catch (failure) { toast.error(errMsg(failure)); }
  });
  return <section id="automatic-oracle-sending" ref={section} tabIndex={-1} aria-labelledby="project-auto-send-title"
    className="cb-card mb-6 max-w-3xl space-y-3 p-5" data-testid="project-auto-send">
    <h2 id="project-auto-send-title" className="text-base font-semibold">Automatic Oracle sending</h2>
    <p className="text-sm text-muted-foreground">Choose a daily cutoff for your approved costs. Each project has its own schedule. The CostBridge worker can send the costs while you are signed out.</p>
    <Field label="Oracle project">
      <SearchablePicker options={options} value={project} onChange={(value) => { setProject(value); setDraft(null); setMyDraft(null); }}
        ariaLabel="Oracle project for automatic sending" disabled={!!pending} placeholder="Select Oracle project" />
    </Field>
    <Button size="sm" variant="outline" disabled={!!pending || !options.length} onClick={() => setBatch(true)}>
      Schedule several projects
    </Button>
    {batch && <BatchProjectSchedules options={options} initialProject={project} browserZone={browserZone}
      onClose={() => setBatch(false)} onSaved={refresh} />}
    {project && !saved && !error && <p role="status" className="text-sm text-muted-foreground">Checking the project schedule…</p>}
    {error && <div className="flex flex-wrap items-center gap-2">
      <p role="alert" className="text-sm text-destructive">Could not load the schedule for {project}. {error}</p>
      <Button size="sm" variant="outline" onClick={refresh}>Retry</Button>
    </div>}
    {form && <div className="space-y-3">
      <ProjectWorkStatus project={project} work={saved.work} />
      <ScheduleFields form={myForm} setForm={setMyDraft} disabled={!!pending} />
      {next && <p className="text-sm">Next cutoff {next}{here && here !== next ? ` · ${here} in your time zone` : ""}</p>}
      {projectPaused && <p className="text-sm text-muted-foreground">Automatic sending is paused project-wide.</p>}
      <ResumeProjectChoice saved={saved} checked={myForm.resume_project} disabled={!!pending}
        onChange={(resume_project) => setMyDraft({ ...myForm, resume_project })} />
      {personal?.connection_needed && <p className="text-sm text-warning">Your Oracle sending connection needs renewal.</p>}
      {personal?.identity_changed && <p className="text-sm text-muted-foreground">The Oracle connection changed. Save your schedule again using your Oracle sign-in.</p>}
      {(!projectPaused || myForm.resume_project) && <BacklogChoice saved={personal} checked={myForm.include_existing} disabled={!!pending}
        destinationReviewShown={saved.work?.needs_destination_review === personal?.queued_for_review}
        onChange={(include_existing) => setMyDraft({ ...myForm, include_existing })} />}
      <SendingConnection mode={saved.auth_mode} schedule={personal} />
      <p role="status" className="text-xs text-muted-foreground">{saved.worker_state === "ready"
        ? saved.auth_mode === "user_assertion" ? "Worker online · Oracle endpoints reachable. Your Oracle access is checked when sending." : "Worker ready"
        : workerMessages[saved.worker_state] || "Worker status unavailable"}</p>
      {saved.worker_state !== "ready" && <div className="rounded-md border p-3 text-sm text-muted-foreground">
        <p>Ask your integration administrator to get the sending worker ready.</p>
        {saved.worker_state === "missing_integration_account" && <p className="mt-2">Set <code>ORACLE_SERVICE_USER</code> and <code>ORACLE_SERVICE_PASSWORD</code> in the server environment, then restart CostBridge.</p>}
        {saved.worker_state === "missing_oracle_url" && <p className="mt-2">Set <code>ORACLE_FUSION_BASE</code> in the server environment, then restart CostBridge.</p>}
        <p className="mt-2">Refresh the status when the connection is ready.</p>
      </div>}
      <div className="flex flex-wrap gap-2">
        <Button disabled={!!pending || !canSchedule(saved, myForm)}
          onClick={() => saveMine(true)}>{pending === "personal" ? "Saving…" : active ? "Update my schedule" : "Turn on automatic sending"}</Button>
        {personal?.enabled && <Button variant="outline" disabled={!!pending} onClick={() => saveMine(false)}>Pause my schedule</Button>}
        <Button variant="outline" disabled={!!pending} onClick={refresh}>Refresh worker status</Button>
      </div>
      <details className="rounded-md border p-3 text-sm">
        <summary className="cursor-pointer font-medium">Project settings</summary>
        <div className="mt-3 space-y-3">
          <p className="text-muted-foreground">The project cutoff is the suggested time for submitters. When a project resumes, active schedules pick up eligible approvals from the pause.</p>
          <label className="flex items-center gap-2"><input type="checkbox" checked={form.enabled} disabled={!!pending}
            onChange={(event) => setDraft({ ...form, enabled: event.target.checked })} /> Allow automatic sending on this project</label>
          <ScheduleFields form={form} timeLabel="Project default send time" setForm={setDraft} disabled={!!pending} />
          <Button variant="outline" disabled={!!pending || !draft || !form.send_time || !form.time_zone || waitingForWorker}
            onClick={save}>{pending === "policy" ? "Saving…" : "Save project schedule"}</Button>
        </div>
      </details>
    </div>}
  </section>;
}
