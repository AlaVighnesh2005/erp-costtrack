import { useEffect, useMemo, useRef, useState } from "react";
import { Copy, Plus, Trash2, Wand2, Wand } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useApp } from "@/context/AppContext";
import { useEntry } from "@/hooks/useEntry";
import { entryScopeKey, planLoadKey, useEntryContext } from "@/hooks/useEntryContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import EntryDataStatus, { ShiftPlanField } from "@/components/EntryDataStatus";
import EntryCrewField from "@/components/EntryCrewField";
import { useRememberWork } from "@/lib/recentProject";
import { workScopeReady } from "@/lib/workSelection";
import AutoSendSettings from "@/components/AutoSendSettings";
import ReplacePlanRowsDialog from "@/components/ReplacePlanRowsDialog";
import { errMsg, num, usd } from "@/lib/api";
import { bonusRatesForDate } from "@/lib/bonusRates";
import { DataList, Field, PageHeader, Pick, ProjectTaskFields, Sel, StatusBadge } from "@/components/common";
import ValidationPanel from "@/components/ValidationPanel";
import RecentEntries from "@/components/RecentEntries";
import { EntryWithPeriods } from "./WeeklyEntry";

const TEXT = {
  labor: { title: "Labor Timesheet", eyebrow: "Capture / Labor", res: "Employee",
    desc: "One row per person, every hour type in its own column. Load the crew plan, apply default hours to everyone, or copy your previous entry - then fix only the exceptions. Bonuses go in the last columns." },
  equipment: { title: "Equipment Usage", eyebrow: "Capture / Equipment", res: "Equipment",
    desc: "One row per asset with Active, Idle, Maintenance and Downtime hours side by side, each costed at its own rate type. Maintenance / Downtime need a reason code and route to special approval." },
};
const WORST = ["matches", "within", "unplanned", "absent", "breach"];
const planRowsSignature = (rows) => JSON.stringify(rows.map((row) => [
  row.resource_number, row.present, Object.entries(row.hours).filter(([, value]) => Number(value)).sort(),
  row.reason_code || "", row.bonus_type || "", Number(row.bonus_amount || 0),
]));

const toRows = (lines, bonuses = []) => {
  const m = new Map();
  lines.forEach((l) => {
    const r = m.get(l.resource_number) || { resource_number: l.resource_number, present: l.present !== false, hours: {}, planned: {}, plan_line: false, reason_code: l.reason_code || "" };
    r.hours[l.hour_type] = l.present === false ? null : l.hours;
    if (l.plan_line || l.planned_hours != null) { r.planned[l.hour_type] = l.planned_hours; r.plan_line = true; }
    if (l.reason_code) r.reason_code = l.reason_code;
    m.set(l.resource_number, r);
  });
  bonuses.forEach((b) => { const r = m.get(b.resource_number); if (r) Object.assign(r, { bonus_type: b.bonus_type, bonus_amount: b.amount }); });
  return [...m.values()];
};

const toLines = (rows, codes, reasonCodes) => rows.filter((r) => r.resource_number).flatMap((r) => codes.filter((c) => (r.hours[c] ?? 0) > 0 || r.planned[c] != null).map((c) => ({
  resource_number: r.resource_number, hour_type: c, hours: r.present ? Number(r.hours[c] || 0) : 0, present: r.present,
  plan_line: r.planned[c] != null, planned_hours: r.planned[c] ?? undefined, reason_code: reasonCodes.includes(c) && r.reason_code ? r.reason_code : undefined,
})));

export default function UsageEntry({ type }) {
  return <EntryWithPeriods type={type} Daily={UsageDay} />;
}

function UsageDay({ type, catalog, periodField, openWeek, openingWeek, visible, initialSelection, initialEntry }) {
  const { master, me } = useApp();
  const e = useEntry(type, initialSelection, initialEntry, visible);
  const { setValidationReady, setContextToken } = e;
  const [planChoices, setPlanChoices] = useState({});
  const selection = entryScopeKey(e.header);
  const chosenPlan = planChoices[selection] || e.planId || (initialSelection && entryScopeKey(initialSelection) === selection ? initialSelection.plan_id : null);
  const context = useEntryContext(type, { ...e.header, plan_id: chosenPlan }, visible);
  const scope = context.key, currentScope = useRef(scope);
  currentScope.current = visible ? scope : null;
  const tx = TEXT[type];
  const showRates = me.role !== "foreman";
  const [rows, setRows] = useState([]);
  const hourTypes = (context.hour_types || master.hour_types).filter((h) => h.resource_type === type &&
    (h.active !== false || rows.some((row) => row.hours[h.code] != null || row.planned[h.code] != null)));
  const codes = hourTypes.filter((h) => h.active !== false).map((h) => h.code);
  const reasonCodes = hourTypes.filter((h) => h.requires_reason).map((h) => h.code);
  const codesKey = codes.join("|"), reasonKey = reasonCodes.join("|");
  const resources = context.resources;
  const equipmentSetup = type === "equipment" && context.integration?.required;
  const resOptions = useMemo(() => resources.map((r) => ({ value: r.number,
    label: `${r.number} - ${r.name}${equipmentSetup && !r.oracle_mapping_ready ? " · Needs Oracle mapping" : ""}`,
  })), [equipmentSetup, resources]);
  const reasons = (context.reason_codes || master.reason_codes).filter((r) => r.resource_type === "equipment");
  const bonusRates = bonusRatesForDate(context.lookups || master.lookups, context.bonus_rates || master.bonus_rates, e.header.date);
  const bonusTypes = bonusRates.map((rate) => rate.bonus_type);
  useRememberWork(me.user_id, type, { ...e.header, period: "day" }, context, visible);
  const scoped = workScopeReady(e.header);
  const [defaults, setDefaults] = useState({ REG: type === "labor" ? 8 : 6 });
  const [loadedPlan, setLoadedPlan] = useState(null);
  const [replaceScope, setReplaceScope] = useState(null);
  const planRows = useRef(null);
  const { pending: loadingPlan, run: runPlanLoad } = usePendingAction();
  const planLoaded = !!loadedPlan && e.mode === "plan" && rows.length > 0 && loadedPlan === planLoadKey(selection, context.plan);
  const working = !!loadingPlan || e.busy || openingWeek;
  const locked = working || (!!e.editing && !["draft", "rejected"].includes(e.editing.status));
  const selectionKey = `${e.header.project_number}/${e.header.task_number}/${e.header.crew_id}`;
  useEffect(() => {
    const original = e.editing;
    if (original && original.project_number === e.header.project_number && original.task_number === e.header.task_number
        && (original.crew_id || "") === (e.header.crew_id || "")) return;
    setRows([]); e.setLines([]); e.setBonuses([]); e.setMode("manual"); e.setPlanId(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionKey]);
  const invalidRows = rows.some((row) => !row.resource_number || !resources.some((resource) => resource.number === row.resource_number));
  const retiredHours = rows.some((row) => Object.entries(row.hours).some(([code, value]) => value > 0 && !codes.includes(code)));
  const selectedResources = rows.map((row) => row.resource_number).filter(Boolean);
  const usedResources = new Set(selectedResources);
  const remainingResources = resOptions.filter((option) => !usedResources.has(option.value));
  const duplicateResources = usedResources.size !== selectedResources.length;
  const canSave = scoped && context.available && !catalog.error && !invalidRows && !retiredHours && !duplicateResources;
  const pendingOracleSetup = context.integration?.required && (!context.integration.route_ready
    || rows.some((row) => !resources.find((resource) => resource.number === row.resource_number)?.oracle_mapping_ready));
  const canSubmit = canSave && !pendingOracleSetup;
  useEffect(() => { setValidationReady(canSave); }, [setValidationReady, canSave]);
  useEffect(() => { setContextToken(context.context_token || null); }, [setContextToken, context.context_token]);


  useEffect(() => {
    e.setLines(toLines(rows, codes, reasonCodes));
    e.setBonuses(rows.filter((r) => r.present && r.resource_number && r.bonus_type && Number(r.bonus_amount) > 0).map((r) => ({ resource_number: r.resource_number, bonus_type: r.bonus_type, amount: Number(r.bonus_amount) })));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, codesKey, reasonKey]);
  useEffect(() => {
    if (e.editing) setRows(toRows(e.editing.lines, e.editing.bonuses));
    else if (!e.lines.length) setRows([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [e.editing]);

  const bonusRate = (type) => bonusRates.find((row) => row.bonus_type === type);
  const bonusDefault = (r, bt) => {
    const br = bonusRate(bt);
    if (!br || br.amount == null) return "";
    const hrs = r.present ? Object.values(r.hours).reduce((s, v) => s + Number(v || 0), 0) : 0;
    return Math.round((br.basis === "per_hour" ? br.amount * hrs : br.amount) * 100) / 100;
  };
  const perHour = (bt) => bonusRate(bt)?.basis === "per_hour";
  const withBonus = (r) => (r.bonus_type && perHour(r.bonus_type) ? { ...r, bonus_amount: bonusDefault(r, r.bonus_type) } : r);
  const setRow = (i, patch) => setRows((rs) => rs.map((r, j) => (j === i ? (("hours" in patch || "present" in patch) ? withBonus({ ...r, ...patch }) : { ...r, ...patch }) : r)));
  const applyDefaults = () => setRows((rs) => rs.map((r) => (r.present ? withBonus({ ...r, hours: { ...r.hours, ...Object.fromEntries(Object.entries(defaults).filter(([, v]) => v !== "" && v != null)) } }) : r)));
  const selectCrew = (crew_id) => {
    if (crew_id === e.header.crew_id) return;
    if (rows.some((row) => row.resource_number) && !window.confirm("Change the crew selection and clear the current timesheet rows?")) return;
    e.setHeader((header) => ({ ...header, crew_id }));
  };
  const loadPlan = () => runPlanLoad("load", async () => {
    if (planLoaded) return;
    const h = e.header;
    if (!h.project_number || !h.task_number || !h.crew_id || !h.date) return toast.error("Select project, task, crew and date first");
    try {
      const fresh = await context.refresh();
      if (currentScope.current !== scope || !fresh?.plan || (type !== "labor" && !fresh.ready)) return;
      const { data } = await e.api.get("/plans/autofill", { params: { type, ...h, plan_id: fresh.plan.id } });
      if (currentScope.current !== scope) return;
      const allowed = new Set(fresh.resources.map((resource) => resource.number));
      const valid = toRows(data.lines.filter((line) => allowed.has(line.resource_number)));
      const skipped = (data.skipped_resource_numbers?.length || 0) + toRows(data.lines).length - valid.length;
      if (!valid.length) {
        e.setMode("manual"); e.setPlanId(null);
        return toast.info(skipped ? "No resources in this plan are available for this work date." :
          "No published plan for this crew and date. Use defaults or manual rows.");
      }
      e.setMode("plan"); e.setPlanId(data.plan.id); setRows(valid);
      planRows.current = { selection, signature: planRowsSignature(valid) };
      setLoadedPlan(planLoadKey(selection, data.plan));
      const label = type === "labor" ? (valid.length === 1 ? "employee" : "employees") : (valid.length === 1 ? "asset" : "assets");
      toast.success(`Loaded ${valid.length} ${label} from plan${skipped ? ` (${skipped} unavailable)` : ""}`);
    } catch (err) { if (currentScope.current === scope) toast.error(errMsg(err)); }
  });
  const requestPlan = () => {
    if (rows.length && (planRows.current?.selection !== selection || planRows.current.signature !== planRowsSignature(rows))) {
      setReplaceScope(scope);
    } else {
      loadPlan();
    }
  };
  const copyPrev = () => {
    const prev = e.recent.find((t) => t.project_number === e.header.project_number && t.task_number === e.header.task_number
      && (t.crew_id || "") === (e.header.crew_id || ""));
    if (!prev) return toast.info("No previous entry to copy");
    e.setMode("manual"); e.setPlanId(null);
    const allowed = new Set(resources.map((resource) => resource.number));
    const valid = prev.lines.filter((line) => allowed.has(line.resource_number));
    if (!valid.length) return toast.info("No previous rows are eligible for the current project, crew and date.");
    setRows(toRows(valid.map((l) => ({ ...l, plan_line: false, planned_hours: null, present: true })),
      (prev.bonuses || []).filter((bonus) => allowed.has(bonus.resource_number) && bonusTypes.includes(bonus.bonus_type))).map((r) => ({ ...r, planned: {}, plan_line: false })));
    toast.success(`Copied rows from ${prev.ref}`);
  };
  const pv = (r) => {
    const ls = (e.preview?.lines || []).filter((l) => l.resource_number === r.resource_number);
    if (!ls.length) return null;
    return { cost: ls.reduce((s, l) => s + l.cost, 0), missing: ls.some((l) => l.rate_missing), status: ls.map((l) => l.tolerance_status).sort((a, b) => WORST.indexOf(b) - WORST.indexOf(a))[0] };
  };

  const hasSpecialHours = type === "equipment" && !!e.preview?.validation?.special?.required;
  const missingReason = type === "equipment" && rows.some(
    (r) => reasonCodes.some((code) => (r.hours?.[code] ?? 0) > 0) && !r.reason_code
  );

  return (
    <div>
      <PageHeader eyebrow={tx.eyebrow} title={tx.title} desc={tx.desc} actions={e.editing && <Button variant="outline" disabled={working} onClick={() => { e.reset(); setRows([]); }} data-testid="entry-new-btn">New entry</Button>} />
      {e.editing && <div className="mb-4 rounded-md border border-amber-500/30 bg-amber-500/5 px-4 py-2 text-sm" data-testid="editing-banner">Editing <span className="num">{e.editing.ref}</span>
        {e.editing.status === "rejected" && <> - rejected: <span className="text-destructive">{e.editing.rejection_reason}</span>. Resubmitting restarts the approval chain.</>}</div>}
      <div className="cb-card mb-4 grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 cb-rise">
        <ProjectTaskFields testid={`${type}-entry`} value={e.header} projects={catalog.projects} tasks={context.task_options || context.tasks} loading={context.loading && !context.task_options?.length} projectLoading={catalog.loading} disabled={locked || catalog.loading}
          onChange={(p) => e.setHeader((h) => ({ ...h, ...p, ...(p.project_number !== undefined ? { crew_id: "" } : {}) }))} />
        <EntryCrewField testid={`${type}-entry-crew-select`} disabled={locked} context={context} header={e.header} onChange={selectCrew} />
        {periodField?.(e.header, working)}
        <Field label="Date"><input type="date" disabled={locked || !scoped} className="cb-input" data-testid={`${type}-entry-date-input`} value={e.header.date} onChange={(ev) => {
          e.setHeader((h) => ({ ...h, date: ev.target.value }));
          e.setPlanId(null);
          e.setMode("manual");
          setRows((current) => current.map((row) => ({ ...row, planned: {}, plan_line: false })));
        }} /></Field>
        <div className="flex items-end">
          <Button onClick={requestPlan} disabled={locked || planLoaded || context.loading || !e.header.crew_id || !context.plan || (type !== "labor" && !context.available)}
            aria-busy={!!loadingPlan} variant="secondary" className="w-full" data-testid={`${type}-load-plan-btn`}>
            <Wand2 className="mr-1.5 h-4 w-4" />{loadingPlan ? "Loading plan…" : planLoaded ? "Plan loaded" : "Load from plan"}
          </Button>
        </div>
      </div>
      <ShiftPlanField context={context} value={chosenPlan} disabled={locked}
        onChange={(id) => setPlanChoices((choices) => ({ ...choices, [selection]: id }))} />
      {visible && <AutoSendSettings project={e.header.project_number} projects={catalog.projects}
        verifiedProject={context.project} workDates={[e.header.date].filter(Boolean)} />}
      <EntryDataStatus context={context} projectError={catalog.error} refreshProjects={catalog.refresh} type={type}
        labor={type === "labor"} disabled={working} onRefresh={() => setLoadedPlan(null)} onSelectCrew={locked ? undefined : selectCrew} />
      <ReplacePlanRowsDialog open={visible && replaceScope !== null && replaceScope === scope} onClose={() => setReplaceScope(null)} onReplace={loadPlan} />
      <div className="cb-card mb-4 flex flex-wrap items-end gap-3 p-3" data-testid={`${type}-defaults-bar`}>
        <span className="cb-eyebrow mr-2 self-center">Default hours</span>
        {hourTypes.map((h) => (
          <Field key={h.code} label={h.name}><input type="number" disabled={locked} min="0" max="24" step="0.5" className="cb-input num w-20 text-right" data-testid={`${type}-default-${h.code}`}
            value={defaults[h.code] ?? ""} onChange={(ev) => setDefaults({ ...defaults, [h.code]: ev.target.value === "" ? undefined : Number(ev.target.value) })} /></Field>
        ))}
        <Button size="sm" variant="secondary" onClick={applyDefaults} disabled={locked || !rows.length} data-testid={`${type}-apply-defaults-btn`}><Wand className="mr-1 h-4 w-4" />Apply to all rows</Button>
        <Button size="sm" variant="ghost" onClick={copyPrev} disabled={locked || !context.available} data-testid={`${type}-copy-prev-btn`}><Copy className="mr-1 h-4 w-4" />Copy previous entry</Button>
        <Button size="sm" variant="ghost" className="ml-auto" disabled={locked || !scoped || !context.available || !remainingResources.length} data-testid={`${type}-add-line-btn`}
          onClick={() => setRows((rs) => [...rs, { resource_number: "", present: true, hours: { ...defaults }, planned: {}, plan_line: false, reason_code: "" }])}><Plus className="mr-1 h-4 w-4" />Add row</Button>
      </div>
      {retiredHours && <div className="mb-3 rounded-lg border border-amber-500/30 p-3 text-sm text-warning">An hour type used in these rows has been retired. Review the hours before continuing.
        <Button className="ml-2" size="sm" variant="outline" disabled={locked} onClick={() => setRows((current) => current.map((row) => ({ ...row, hours: Object.fromEntries(Object.entries(row.hours).filter(([code]) => codes.includes(code))) })))}>Remove retired hour types</Button>
      </div>}
      <div className="mb-2 text-xs text-muted-foreground" data-testid="entry-mode-label">Mode: <span className="text-warning">{e.mode === "plan" ? "Auto-filled from published plan (planned hours shown under each cell)" : "Manual bulk entry"}</span></div>
      <div className="cb-card mb-6 overflow-x-auto">
        <table className="w-full" data-testid={`${type}-lines-table`}>
          <thead><tr>
            <th className="cb-th">Present</th><th className="cb-th">{tx.res}</th>
            {hourTypes.map((h) => <th key={h.code} className="cb-th text-right">{h.name}</th>)}
            {type === "equipment" && <th className="cb-th">Reason code</th>}
            {type === "labor" && <><th className="cb-th">Bonus type</th><th className="cb-th text-right">Bonus $</th></>}
            <th className="cb-th text-right">Total hrs</th><th className="cb-th">vs Plan</th>{showRates && <th className="cb-th text-right">Est. cost</th>}<th className="cb-th" />
          </tr></thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan={20} className="p-8 text-center text-sm text-muted-foreground">Load from plan, copy your previous entry, or add rows.</td></tr>}
            {rows.map((r, i) => {
              const t = `${type}-row-${i}`;
              const p = pv(r);
              const total = Object.values(r.hours).reduce((s, v) => s + Number(v || 0), 0);
              return (
                <tr key={i} className={`cb-row ${!r.present ? "opacity-50" : ""}`}>
                  <td className="cb-td"><input type="checkbox" disabled={locked} className="h-4 w-4 accent-primary" checked={r.present} data-testid={`${t}-present-checkbox`} onChange={(ev) => setRow(i, { present: ev.target.checked })} /></td>
                  <td className="cb-td min-w-[220px]">
                    <Pick listId={`${type}-res-list`} disabled={locked || context.loading} testid={`${t}-resource-select`} value={r.resource_number} options={resOptions} onChange={(v) => {
                      const duplicate = v && rows.some((row, index) => i !== index && row.resource_number === v);
                      if (duplicate) {
                        toast.error(tx.res + " already added for this date.");
                        return false;
                      }
                      setRow(i, { resource_number: v });
                      return true;
                    }} />
                    {!!r.resource_number && !resources.some((resource) => resource.number === r.resource_number) && !context.loading && <p className="mt-1 text-xs text-warning">This resource is no longer available for this selection. Choose another resource or remove this row.</p>}
                  </td>
                  {codes.map((c) => (
                    <td key={c} className="cb-td min-w-[84px]">
                      <input type="number" min="0" max="24" step="0.5" className="cb-input num text-right" disabled={locked || !r.present} data-testid={`${t}-hours-${c}`}
                        value={r.present ? r.hours[c] ?? "" : ""} onChange={(ev) => setRow(i, { hours: { ...r.hours, [c]: ev.target.value === "" ? null : Number(ev.target.value) } })} />
                      {r.planned[c] != null && <div className="num mt-0.5 text-right text-[10px] text-muted-foreground">plan {r.planned[c]}</div>}
                    </td>
                  ))}
                  {type === "equipment" && <td className="cb-td min-w-[160px]"><Sel disabled={locked} data-testid={`${t}-reason-select`} value={r.reason_code || ""} placeholder="-"
                    className={reasonCodes.some((code) => (r.hours?.[code] ?? 0) > 0) && !r.reason_code ? "border-rose-400 ring-1 ring-rose-400/50" : ""}
                    onChange={(ev) => setRow(i, { reason_code: ev.target.value })}
                    options={reasons.map((x) => ({ value: x.code, label: `${x.code} - ${x.name}` }))} /></td>}
                  {type === "labor" && <>
                    <td className="cb-td min-w-[130px]"><Sel disabled={locked} data-testid={`${t}-bonus-type`} value={r.bonus_type || ""} placeholder="-" options={bonusTypes.map((b) => ({ value: b, label: b }))}
                      onChange={(ev) => setRow(i, { bonus_type: ev.target.value, bonus_amount: ev.target.value ? bonusDefault(r, ev.target.value) : "" })} /></td>
                    <td className="cb-td w-24"><input type="number" min="0" step="0.01" className="cb-input num text-right" data-testid={`${t}-bonus-amount`} value={r.bonus_amount ?? ""}
                      disabled={locked || !r.bonus_type} onChange={(ev) => setRow(i, { bonus_amount: ev.target.value })} /></td>
                  </>}
                  <td className="cb-td num text-right">{num(total)}</td>
                  <td className="cb-td">{p?.status && <StatusBadge status={p.status} testid={`${t}-tolerance-badge`} />}</td>
                  {showRates && <td className="cb-td num text-right">{p ? (p.missing ? <span className="text-destructive">no rate</span> : usd(p.cost + (Number(r.bonus_amount) || 0))) : "-"}</td>}
                  <td className="cb-td"><button disabled={locked} onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))} className="text-muted-foreground hover:text-destructive" data-testid={`${t}-remove-btn`}><Trash2 className="h-4 w-4" /></button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <DataList id={`${type}-res-list`} options={remainingResources} />
      <ValidationPanel tx={e.preview} />
      {e.previewError && e.lines.length > 0 && <div className="mt-3 rounded-md border border-rose-500/30 bg-rose-500/5 px-4 py-2 text-sm text-destructive" data-testid="preview-error">{e.previewError}</div>}
      {hasSpecialHours && (
        <div className="mt-4 rounded-lg border border-purple-500/30 bg-purple-500/10 p-3.5 text-info" data-testid="special-approval-banner">
          <div className="flex items-center gap-2 font-semibold text-xs text-info">
            <span className="flex h-2 w-2 rounded-full bg-purple-400 animate-pulse" />
            Special Approval Route Active
          </div>
          <p className="mt-1 text-xs text-info/80">
            The configured equipment usage rules require an additional special review in the approval chain.
          </p>
        </div>
      )}
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Button variant="outline" disabled={e.busy || locked || !e.lines.length || !canSave} onClick={() => e.save("draft")} data-testid={`${type}-save-draft-btn`}>Save draft</Button>
        <Button disabled={e.busy || locked || !e.lines.length || !canSubmit || !!e.previewError || !e.preview || e.preview?.validation?.blocked || missingReason} onClick={async () => { if (await e.save("submit")) setRows([]); }} data-testid={`${type}-submit-btn`}>Submit for approval</Button>
        {rows.length > 0 && pendingOracleSetup && <span className="text-xs text-warning">You can save your work as a draft. Your project setup team must enable the selected equipment before you can submit.</span>}
        {missingReason && <span className="text-xs text-destructive">Select a reason code for all equipment downtime / maintenance rows.</span>}
        {duplicateResources && <span className="text-xs text-warning">Use one row per {tx.res.toLowerCase()} for this work date.</span>}
        {rows.length > 0 && invalidRows && !context.loading && <span className="text-xs text-warning">Choose an available {tx.res.toLowerCase()} for every row before saving.</span>}
        {e.preview?.validation?.blocked && !missingReason && <span className="text-xs text-destructive">Resolve the issues above before submitting.</span>}
        {e.preview && <span className="num ml-auto text-sm text-muted-foreground">{num(e.preview.totals.qty, 2)} hrs{showRates && ` · ${usd(e.preview.totals.cost)}`}{e.preview.totals.bonus ? ` (incl. bonus ${usd(e.preview.totals.bonus)})` : ""}</span>}
      </div>
      <RecentEntries items={e.recent} disabled={working} onEdit={(tx) => tx.weekly_entry_id ? openWeek(tx) : e.edit(tx)} />
    </div>
  );
}
