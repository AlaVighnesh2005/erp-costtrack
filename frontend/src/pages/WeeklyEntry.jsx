import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { CalendarDays, Copy, Plus, Trash2, Wand2 } from "lucide-react";
import { toast } from "sonner";
import EntryDataStatus, { ShiftPlanField } from "@/components/EntryDataStatus";
import AutoSendSettings from "@/components/AutoSendSettings";
import EntryCrewField from "@/components/EntryCrewField";
import CostStatusBadge from "@/components/CostStatusBadge";
import RecentEntries from "@/components/RecentEntries";
import SearchablePicker from "@/components/SearchablePicker";
import { Field, PageHeader, ProjectTaskFields, Sel } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useApp } from "@/context/AppContext";
import { useEntryContext } from "@/hooks/useEntryContext";
import { useEntryWeek } from "@/hooks/useEntryWeek";
import { usePendingAction } from "@/hooks/usePendingAction";
import { calendarDate, dateKey, materialPlanRows, mondayFor, usageRows } from "@/lib/entryWeek";
import { errMsg, num, usd, useApi } from "@/lib/api";
import { bonusRatesForDate } from "@/lib/bonusRates";
import { useRememberWork } from "@/lib/recentProject";
import { ENTRY_PERIODS, linkedSelection, workScopeReady } from "@/lib/workSelection";

const WeekPicker = lazy(() => import("@/components/ui/calendar").then(({ Calendar }) => ({ default: Calendar })));

const TITLES = { labor: "Labor Timesheet", equipment: "Equipment Usage", material: "Material Issue Entry" };
const dateLabel = (day, options = { weekday: "short", day: "numeric", month: "short" }) =>
  calendarDate(day).toLocaleDateString(undefined, options);
const rangeLabel = (start, end) =>
  dateLabel(start, { day: "numeric", month: "short" }) + " – " + dateLabel(end, { day: "numeric", month: "short", year: "numeric" });

export function EntryWithPeriods({ type, Daily }) {
  const { entryProjects: catalog, workDefault } = useApp();
  const [resume] = useState(() => {
    const query = new URLSearchParams(window.location.search);
    const week = query.get("resume_week"), entry = query.get("resume_entry");
    return week ? { id: week, week: true } : entry ? { id: entry, week: false } : null;
  });
  const [resuming, setResuming] = useState(!!resume);
  const [initialEntry, setInitialEntry] = useState(null);
  const [initialSelection] = useState(() => {
    const link = linkedSelection(window.location.search);
    if (link?.date && (!/^\d{4}-\d{2}-\d{2}$/.test(link.date) || dateKey(calendarDate(link.date)) !== link.date)) {
      link.date = undefined;
    }
    return resume ? {} : link || workDefault || {};
  });
  const api = useApi();
  const [period, setPeriod] = useState(initialSelection.period || "day");
  const [seeds, setSeeds] = useState(() => ({ day: initialSelection,
    ...(period !== "day" ? { [period]: initialSelection } : {}) }));
  const [revisions, setRevisions] = useState({});
  const previousScopes = useRef({});
  const [opened, setOpened] = useState({});
  const displayWeek = (data) => {
    const mode = data.range_end ? "custom" : "week";
    setSeeds((old) => ({ ...old, [mode]: old[mode] || {} }));
    setOpened((old) => ({ ...old, [mode]: data }));
    setPeriod(mode);
  };
  useEffect(() => {
    if (!resume) return undefined;
    const controller = new AbortController();
    const path = (resume.week ? "/transactions/week/" : "/transactions/") + encodeURIComponent(resume.id);
    api.get(path, { params: { mine: true }, signal: controller.signal }).then(({ data }) => {
      if (controller.signal.aborted) return;
      if (resume.week && data.days?.[0]?.type === type) displayWeek(data);
      else if (!resume.week && data.type === type && ["draft", "rejected"].includes(data.status)) setInitialEntry(data);
      else toast.info("This entry is no longer available to edit.");
    }).catch((error) => { if (!controller.signal.aborted) toast.error(errMsg(error)); })
      .finally(() => { if (!controller.signal.aborted) setResuming(false); });
    return () => controller.abort();
  }, [api, resume, type]);
  const { pending: openingWeek, run: runOpenWeek } = usePendingAction();
  const openWeek = (entry) => runOpenWeek("open", async () => {
    try {
      const { data } = await api.get(`/transactions/week/${entry.weekly_entry_id}`);
      displayWeek(data);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (error) { toast.error(errMsg(error)); }
  });
  const periodField = (seed, disabled) => (
    <Field label="Entry period">
      <Sel aria-label="Entry period" data-testid={type + "-entry-period-select"} value={period}
        disabled={!!openingWeek || disabled || !workScopeReady(seed)} options={ENTRY_PERIODS}
        onChange={(event) => {
          const mode = event.target.value;
          if (mode === period) return;
          const target = previousScopes.current[mode] || seeds[mode];
          const sameScope = target && ["project_number", "task_number", "crew_id"].every((field) => target[field] === seed[field]);
          if (!sameScope && previousScopes.current[mode]?.task_number
            && !window.confirm("Use this project, task and crew for the other period? Save any unsaved rows in that period first.")) return;
          previousScopes.current[period] = seed;
          if (!sameScope) {
            setSeeds((old) => ({ ...old, [mode]: { ...seed, period: mode } }));
            setRevisions((old) => ({ ...old, [mode]: (old[mode] || 0) + 1 }));
            setOpened((old) => ({ ...old, [mode]: undefined }));
            if (mode === "day") setInitialEntry(null);
            delete previousScopes.current[mode];
          }
          setPeriod(mode);
        }} />
    </Field>
  );
  if (resuming) return <p role="status" className="text-sm text-muted-foreground">Opening your entry…</p>;
  return <>
    <div hidden={period !== "day"}>
      <Daily key={revisions.day || 0} type={type} catalog={catalog} initialSelection={seeds.day} initialEntry={initialEntry} periodField={period === "day" ? periodField : null}
        openWeek={openWeek} openingWeek={!!openingWeek} visible={period === "day"} />
    </div>
    {Object.entries(seeds).filter(([mode]) => mode !== "day").map(([mode, seed]) => <div key={mode + (revisions[mode] || 0)} hidden={period !== mode}>
      <WeeklyEntry type={type} catalog={catalog} seed={seed} opened={opened[mode]} custom={mode === "custom"}
        periodField={period === mode ? periodField : null} openWeek={openWeek} openingWeek={!!openingWeek} visible={period === mode} />
    </div>)}
  </>;
}

function WeekCalendar({ week, disabled, onSelect }) {
  const [open, setOpen] = useState(false);
  return <div className="flex flex-col gap-1.5">
    <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">Work week</span>
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" className="justify-start" disabled={disabled} data-testid="week-calendar-trigger">
          <CalendarDays className="mr-2 h-4 w-4" />{rangeLabel(week.monday, week.dates[6])}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-auto p-0">
        <Suspense fallback={<p className="p-4 text-sm text-muted-foreground" role="status">Loading calendar…</p>}>
          <WeekPicker mode="range" weekStartsOn={1} defaultMonth={calendarDate(week.activeDate)}
            selected={{ from: calendarDate(week.monday), to: calendarDate(week.dates[6]) }}
            onDayClick={(day) => { onSelect(dateKey(day)); setOpen(false); }} />
        </Suspense>
      </PopoverContent>
    </Popover>
  </div>;
}

function WeekDates({ week, disabled }) {
  const offset = Math.max(0, Math.floor(week.dates.indexOf(week.activeDate) / 7) * 7);
  const dates = week.dates.slice(offset, offset + 7);
  const includedDates = new Set(week.included);
  return <section className="cb-card mb-4 p-4" aria-label="Work dates">
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 className="font-semibold">Work dates</h2>
        {week.canEditDays && <p className="text-sm text-muted-foreground">Include the dates you worked. Review brings together included dates with rows. Each date goes through approval before sending to Oracle.</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        {week.dates.length > 7 && <>
          <Button size="sm" variant="outline" disabled={disabled || !offset} onClick={() => week.setActiveDate(week.dates[offset - 7])}>Previous dates</Button>
          <Button size="sm" variant="outline" disabled={disabled || offset + 7 >= week.dates.length} onClick={() => week.setActiveDate(week.dates[offset + 7])}>Next dates</Button>
        </>}
        {week.canEditDays && <Button size="sm" variant="outline" disabled={disabled} onClick={() =>
          week.chooseDays(week.dates.filter((date) => [1, 2, 3, 4, 5].includes(calendarDate(date).getDay())))}>
          Select weekdays
        </Button>}
      </div>
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-7">
      {dates.map((date) => {
        const included = includedDates.has(date);
        const day = week.drafts[date];
        return <div key={date} className={"flex min-w-0 flex-col rounded-md border px-2 py-2 " +
          (week.activeDate === date ? "border-primary/50 bg-primary/5" : "border-border bg-background/40")}>
          <button type="button" className="text-left text-sm font-medium hover:text-warning"
            aria-pressed={week.activeDate === date} aria-label={"Edit " + dateLabel(date)} disabled={disabled} onClick={() => week.setActiveDate(date)}
            data-testid={"week-open-" + date}>{dateLabel(date)}</button>
          {week.editable(date) && <label className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" className="accent-primary" checked={included} disabled={disabled}
              aria-label={"Include " + dateLabel(date)} data-testid={"week-include-" + date}
              onChange={(event) => week.includeDay(date, event.target.checked)} />Include
          </label>}
          {day?.status && <div className="mt-2 flex flex-wrap gap-1">
            <CostStatusBadge status={day.status === "posted" ? "approved" : day.status} compact />
            {day.oracleStatus && day.oracleStatus !== "none" && <CostStatusBadge status={day.oracleStatus} compact />}
            {day.oracleProgress?.total > 1 && day.oracleProgress.received > 0 && day.oracleProgress.received < day.oracleProgress.total && (
              <span className="text-xs text-muted-foreground">{day.oracleProgress.received} of {day.oracleProgress.total} received</span>
            )}
          </div>}
          {!!day?.rows.length && <span className="mt-1 text-xs text-muted-foreground">{day.rows.length} {day.rows.length === 1 ? "row" : "rows"}</span>}
        </div>;
      })}
    </div>
  </section>;
}

function Quantity({ label, value, onChange, disabled, testid, hours = false }) {
  return <input type="number" className="cb-input num min-w-[4.5rem] text-right" aria-label={label} min={0}
    max={hours ? 24 : undefined} step="any" value={value ?? ""} disabled={disabled} data-testid={testid}
    onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))} />;
}

function WeekRows({ type, rows, context, hourTypes, bonusTypes, bonusRates, editable, setRows }) {
  const material = type === "material";
  const labor = type === "labor";
  const resourceKey = material ? "item_number" : "resource_number";
  const resourceLabel = material ? "Item" : labor ? "Employee" : "Equipment";
  const choices = context.resources.map((row) => ({ value: row.number, label: row.number + " - " + (row.name || row.description) }));
  const selected = new Set(rows.map((row) => row[resourceKey]).filter(Boolean));
  const unused = material ? choices : choices.filter((option) => !selected.has(option.value));
  const reasons = context.reasons.filter((reason) => reason.resource_type === type).map((reason) => ({ value: reason.code, label: reason.name }));
  const setRow = (index, patch) => {
    const row = { ...rows[index], ...patch };
    const rate = bonusRates.find((rate) => rate.bonus_type === row.bonus_type);
    if ("bonus_type" in patch || rate?.basis === "per_hour" && ("hours" in patch || "present" in patch)) {
      const hours = row.present ? Object.values(row.hours).reduce((sum, value) => sum + Number(value || 0), 0) : 0;
      row.bonus_amount = rate?.amount == null ? null : Math.round(rate.amount * (rate.basis === "per_hour" ? hours : 1) * 100) / 100;
    }
    setRows(rows.map((existing, i) => i === index ? row : existing));
  };
  const amounts = [["qty_issued", "Issued"], ["qty_wasted", "Wasted"], ["qty_returned", "Returned"]];
  const hasReasons = material || hourTypes.some((h) => h.requires_reason);
  const add = () => setRows([...rows, material ? { item_number: "", qty_issued: null, qty_wasted: null, qty_returned: null }
    : { resource_number: "", present: true, hours: {}, planned: {} }]);
  return <>
    <div className="mb-2 flex items-center justify-end">
      <Button size="sm" variant="outline" disabled={!editable || !context.available || !material && (!unused.length || rows.some((row) => !row[resourceKey]))} onClick={add} data-testid="week-add-row">
        <Plus className="mr-1 h-4 w-4" />Add {resourceLabel.toLowerCase()}
      </Button>
    </div>
    <div className="cb-card overflow-x-auto">
      <table className="w-full">
        <thead><tr><th className="cb-th">{resourceLabel}</th>
          {material ? <><th className="cb-th">Planned / used</th>{amounts.map(([key, label]) => <th key={key} className="cb-th">{label}</th>)}</>
            : <><th className="cb-th">Present</th>{hourTypes.map((hour) => <th key={hour.code} className="cb-th">{hour.name}</th>)}</>}
          {hasReasons && <th className="cb-th">Reason</th>}
          {labor && bonusTypes.length > 0 && <><th className="cb-th">Bonus</th><th className="cb-th">Amount</th></>}
          <th className="cb-th" aria-label="Actions" />
        </tr></thead>
        <tbody>
          {!rows.length && <tr><td colSpan={hourTypes.length + 9} className="p-6 text-center text-sm text-muted-foreground">
            Add {resourceLabel.toLowerCase()} rows or load a published plan for this date.
          </td></tr>}
          {rows.map((row, index) => {
            const disabled = !editable || context.loading;
            const choice = choices.find((option) => option.value === row[resourceKey]);
            return <tr key={index} className="cb-row">
              <td className="cb-td min-w-[13rem]">
                <SearchablePicker options={material ? choices : choice ? [choice, ...unused] : unused} value={row[resourceKey]} disabled={disabled} ariaLabel={resourceLabel + " " + (index + 1)}
                  placeholder={"Select " + resourceLabel.toLowerCase()} testid={"week-resource-" + index}
                  onChange={(value) => setRow(index, { [resourceKey]: value })} />
                {!!row[resourceKey] && !choice && !context.loading && <span className="mt-1 block text-xs text-warning">Unavailable on this date</span>}
                {!material && row[resourceKey] && rows.some((other, i) => i !== index && other[resourceKey] === row[resourceKey]) &&
                  <span className="mt-1 block text-xs text-warning">Already on this date. Remove the duplicate row.</span>}
              </td>
              {material ? <>
                <td className="cb-td num whitespace-nowrap">{row.planned_qty != null ? num(row.planned_qty) + " / " + num(row.used_qty ?? 0) : "—"}</td>
                {amounts.map(([key, label]) => <td key={key} className="cb-td">
                  <Quantity value={row[key]} label={label + " row " + (index + 1)} disabled={disabled}
                    testid={"week-" + key + "-" + index} onChange={(value) => setRow(index, { [key]: value })} />
                </td>)}
              </> : <>
                <td className="cb-td"><input type="checkbox" className="accent-amber-400" aria-label={"Present row " + (index + 1)}
                  checked={row.present} disabled={disabled} onChange={(event) => setRow(index, { present: event.target.checked })} /></td>
                {hourTypes.map(({ code, name }) => <td key={code} className="cb-td">
                  <Quantity value={row.hours[code]} label={name + " row " + (index + 1)} disabled={disabled || !row.present}
                    hours testid={"week-hours-" + code + "-" + index} onChange={(value) => setRow(index, { hours: { ...row.hours, [code]: value } })} />
                  {row.planned[code] != null && <p className="mt-1 whitespace-nowrap text-xs text-muted-foreground">Plan {num(row.planned[code])}</p>}
                </td>)}
              </>}
              {hasReasons && <td className="cb-td min-w-[9rem]">
                <Sel options={reasons} disabled={disabled} value={row.reason_code || ""} placeholder="Select reason"
                  aria-label={"Reason row " + (index + 1)} onChange={(event) => setRow(index, { reason_code: event.target.value })} />
              </td>}
              {labor && bonusTypes.length > 0 && <>
                <td className="cb-td min-w-[8rem]"><Sel options={bonusTypes} value={row.bonus_type || ""} placeholder="Select bonus"
                  disabled={disabled || !row.present} aria-label={"Bonus row " + (index + 1)}
                  onChange={(event) => setRow(index, { bonus_type: event.target.value, bonus_amount: null })} /></td>
                <td className="cb-td"><Quantity value={row.bonus_amount} label={"Bonus amount row " + (index + 1)}
                  disabled={disabled || !row.present || !row.bonus_type} onChange={(value) => setRow(index, { bonus_amount: value })} /></td>
              </>}
              <td className="cb-td"><button type="button" className="text-muted-foreground hover:text-destructive" aria-label={"Remove row " + (index + 1)}
                disabled={!editable} onClick={() => setRows(rows.filter((_, j) => j !== index))}><Trash2 className="h-4 w-4" /></button></td>
            </tr>;
          })}
        </tbody>
      </table>
    </div>
  </>;
}

function WeekReview({ week, showRates, onSelect, onSaved, custom }) {
  const { preview, issues, busy } = week;
  const conflicts = preview?.conflicts?.length ? preview.conflicts : issues.conflicts;
  const days = preview?.days || issues.days;
  if (!preview && !issues.message && !conflicts.length) return null;
  return <section className="cb-card mt-4 space-y-3 p-4" aria-live="polite" data-testid="week-review">
    <h2 className="font-semibold">{custom ? "Review work dates" : "Review week"}</h2>
    {issues.message && <p className="text-sm text-warning" role="alert">{issues.message}</p>}
    {issues.retryBody && <Button type="button" variant="outline" disabled={!!busy}
      onClick={async () => { if (await week.retrySubmission()) onSaved(); }}>Check or retry submission</Button>}
    {conflicts.map(({ date, ref }) => <div key={date + ref} className="text-sm text-warning">
      {dateLabel(date)} overlaps entry {ref}. Review that entry or exclude this date.
    </div>)}
    {!!days.length && <ul className="divide-y divide-border">
      {days.map(({ date, entry, error }) => {
        const validation = entry?.validation;
        return <li key={date} className="flex flex-wrap justify-between gap-2 py-3">
          <div className="min-w-[11rem]">
            <button type="button" disabled={!!busy} className="font-medium hover:text-warning" onClick={() => onSelect(date)}>
              {dateLabel(date)}
            </button>
            {entry?.totals && <div className="text-xs text-muted-foreground">{num(entry.totals.qty, 2)} {entry.totals.uom}
              {showRates && entry.totals.cost !== undefined && " · " + usd(entry.totals.cost)}</div>}
          </div>
          <div className="flex-1 text-sm">
            {error && <p className="text-destructive">{typeof error === "string" ? error : error.message || "Review this date."}</p>}
            {validation?.errors?.map((message) => <p key={message} className="text-destructive">{message}</p>)}
            {validation?.blocked && !validation.errors?.length && <p className="text-destructive">Resolve the budget or plan tolerance check before submitting.</p>}
            {validation?.special?.required && <p className="text-warning">Special approval required for this date</p>}
            {validation?.tolerance?.needs_review && <p className="text-warning">Some material quantities need a plan review.</p>}
            {entry && !validation?.blocked && !error && !validation?.special?.required && <p className="text-success">Ready for approval</p>}
          </div>
        </li>;
      })}
    </ul>}
    {preview?.valid && !conflicts.length && !issues.message && <div className="flex flex-wrap items-center justify-end gap-3 border-t border-border pt-3">
      {week.header && <span className="mr-auto text-xs text-muted-foreground">
        {days.length} {days.length === 1 ? "date" : "dates"}
        {week.type !== "material" && " · " + num(days.reduce((sum, day) => sum + (day.entry?.totals?.qty || 0), 0), 2) + " hours"}
      </span>}
      <Button disabled={!!busy} data-testid="week-submit" onClick={async () => { if (await week.save("submit")) onSaved(); }}>
        {busy === "submit" ? "Submitting…" : `Submit ${days.length} ${days.length === 1 ? "date" : "dates"} for approval`}
      </Button>
    </div>}
  </section>;
}

function WeeklyEntry({ type, catalog, seed, opened, periodField, openWeek, openingWeek, visible, custom }) {
  const { master, me } = useApp();
  const hourTypes = (master.hour_types || []).filter((hour) => hour.resource_type === type);
  const week = useEntryWeek(type, { seed, opened, hourTypes, custom });
  const { activeDate, current, included, header, api } = week;
  const [planChoices, setPlanChoices] = useState({});
  const scopeFor = (date) => JSON.stringify([header.project_number, header.task_number, header.crew_id, date]);
  const choiceFor = (date) => planChoices[scopeFor(date)] || week.drafts[date]?.planId ||
    (seed.project_number === header.project_number && seed.task_number === header.task_number && seed.crew_id === header.crew_id
      && date === seed.date ? seed.plan_id : undefined);
  const selectedPlan = choiceFor(activeDate);
  const context = useEntryContext(type, { ...header, date: activeDate, plan_id: selectedPlan }, visible && week.dates.length > 0, true);
  const bonusRates = bonusRatesForDate(context.lookups || master.lookups, context.bonus_rates || master.bonus_rates, activeDate);
  const bonusTypes = bonusRates.map((rate) => ({ value: rate.bonus_type, label: rate.bonus_type }));
  const { pending: loadingPlans, run: runPlanLoad } = usePendingAction();
  const [recent, setRecent] = useState([]);
  const [refreshHistory, setRefreshHistory] = useState(0);
  const showRates = me?.role !== "foreman";
  const material = type === "material";
  const disabled = !!week.busy || !!loadingPlans || openingWeek;
  const scoped = workScopeReady(header);
  const editableDay = scoped && !disabled && !!week.dates.length && included.includes(activeDate) && week.editable(activeDate);
  const mutableScope = week.status === "new";
  const blankDates = week.dates.length ? included.filter((date) => week.editable(date) && !week.drafts[date]?.rows.length) : [];
  const reloadHistory = () => setRefreshHistory((count) => count + 1);
  useRememberWork(me?.user_id, type, { ...header, date: activeDate, start_date: week.monday,
    end_date: custom ? week.rangeEnd : week.dates[6], period: custom ? "custom" : "week" }, context, visible);

  useEffect(() => {
    if (!visible || !header.project_number || !header.task_number) { setRecent([]); return undefined; }
    const controller = new AbortController();
    api.get("/transactions", { params: { type, mine: true, project_number: header.project_number,
      task_number: header.task_number, crew_id: header.crew_id || "" }, signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        const groups = new Map();
        for (const row of data) {
          if (!row.weekly_entry_id) continue;
          const existing = groups.get(row.weekly_entry_id);
          if (!existing || existing.status !== "rejected" && row.status === "rejected") groups.set(row.weekly_entry_id, row);
        }
        setRecent(Array.from(groups.values()).slice(0, 15));
      }).catch(() => { if (!controller.signal.aborted) setRecent([]); });
    return () => controller.abort();
  }, [api, header.project_number, header.task_number, header.crew_id, refreshHistory, type, visible]);

  const scopeChange = (patch) => {
    if (Object.keys(patch).every((field) => (header[field] || "") === (patch[field] || ""))) return;
    if (Object.values(week.drafts).some((day) => day.rows.length) && !window.confirm("Change the selection and clear the unsaved rows for these dates?")) return;
    week.changeHeader(patch);
  };
  const selectWeek = (date) => {
    if (mondayFor(date) !== week.monday && Object.values(week.drafts).some((day) => day.rows.length)
      && !window.confirm("Open a different week and clear the unsaved rows?")) return;
    week.selectWeek(date);
  };
  const changeRange = (start, end) => {
    if (start && end && start <= end && included.some((date) =>
      (date < start || date > end) && week.drafts[date]?.rows.length)
      && !window.confirm("Exclude dates outside the new range? You can recover their rows by extending the range and including those dates again.")) return;
    week.changeRange(start, end);
  };
  const copyRows = () => {
    for (const date of blankDates.filter((day) => day !== activeDate)) {
      const rows = material ? current.rows.filter((row) => row.item_number).map((row) => ({
        item_number: row.item_number, qty_issued: null, qty_wasted: null, qty_returned: null,
      })) : current.rows.filter((row) => row.resource_number).map((row) => ({
        resource_number: row.resource_number, present: row.present, hours: { ...row.hours }, planned: {}, reason_code: row.reason_code,
      }));
      week.setDraft(date, (day) => ({ ...day, rows }));
    }
  };
  const loadPlans = () => runPlanLoad("load", async () => {
    const results = [];
    for (let offset = 0; offset < blankDates.length; offset += 4) {
      const chunk = blankDates.slice(offset, offset + 4);
      results.push(...await Promise.allSettled(chunk.map((date) => api.get(material ? "/plans/material-autofill" : "/plans/autofill", {
        params: { type, ...header, date, plan_id: choiceFor(date) },
      }))));
    }
    let loaded = 0;
    const missing = [], unavailable = [], failures = [], selectPlan = [];
    results.forEach((result, index) => {
      const date = blankDates[index];
      if (result.status === "rejected") { failures.push(dateLabel(date) + " · " + errMsg(result.reason)); return; }
      const { plan, lines, plan_choices: alternatives, skipped_resource_numbers: skipped } = result.value.data;
      if (!plan && alternatives?.length) { selectPlan.push(dateLabel(date)); return; }
      if (skipped?.length) unavailable.push(dateLabel(date));
      if (!plan || !lines.length) {
        if (!skipped?.length) missing.push(dateLabel(date));
        return;
      }
      week.setDraft(date, (day) => ({ ...day, planId: plan.id, rows: material ? materialPlanRows(lines) : usageRows(lines) }));
      loaded += 1;
    });
    if (loaded) toast.success("Loaded published plans for " + loaded + (loaded === 1 ? " date" : " dates"));
    if (missing.length) toast.info("No published plan for " + missing.join(", "));
    if (unavailable.length) toast.info("Workers without a project assignment were skipped on " + unavailable.join(", "));
    if (selectPlan.length) toast.info(`Choose a ${material ? "material" : "shift"} plan on ${selectPlan.join(", ")}.`);
    if (failures.length) toast.error(failures.join("\n"));
  });

  if (!visible) return null;
  return <div>
    <PageHeader eyebrow={custom ? "Capture / Custom dates" : "Capture / Weekly"} title={TITLES[type]}
      desc={material ? "Enter quantities on the days materials moved, then review and submit the selected dates together."
        : "Choose work dates, copy rows to other dates, and adjust each day's hours before you submit."}
      actions={week.status !== "new" && <Button variant="outline" disabled={disabled} onClick={week.restart}>{custom ? "New date range" : "New week"}</Button>} />
    {week.status !== "new" && <div className="mb-4 flex items-center gap-2 text-sm text-muted-foreground">
      <span>{week.status === "changes_requested" ? "Edit the returned dates" : custom ? "Custom dates entry" : "Weekly entry"}</span>
      <span className="rounded bg-muted px-2 py-1 text-xs">{week.status === "changes_requested" ? "Changes requested" : week.status === "draft" ? "Draft saved" : "Open for remaining dates"}</span>
    </div>}
    <div className="cb-card mb-4 grid gap-4 p-4 sm:grid-cols-2 xl:grid-cols-5">
      <ProjectTaskFields testid={type + "-week"} value={header} projects={catalog.projects} tasks={context.task_options || context.tasks}
        loading={context.loading && !context.task_options?.length} projectLoading={catalog.loading} disabled={!mutableScope || disabled || catalog.loading}
        onChange={(patch) => scopeChange({ ...patch, ...(patch.project_number !== undefined ? { crew_id: "" } : {}) })} />
      <EntryCrewField context={context} header={header} disabled={!mutableScope || disabled}
        onChange={(crew_id) => scopeChange({ crew_id })} />
      {periodField?.({ ...header, date: activeDate, start_date: week.monday, end_date: week.rangeEnd }, disabled)}
      {custom ? <>
        <Field label="From date"><input className="cb-input" type="date" aria-label="From date" value={week.monday}
          disabled={!scoped || !mutableScope || disabled} onChange={(event) => changeRange(event.target.value, week.rangeEnd)} /></Field>
        <Field label="To date"><input className="cb-input" type="date" aria-label="To date" min={week.monday} value={week.rangeEnd}
          disabled={!scoped || !mutableScope || disabled} onChange={(event) => changeRange(week.monday, event.target.value)} /></Field>
      </> : <WeekCalendar week={week} disabled={!scoped || !mutableScope || disabled} onSelect={selectWeek} />}
    </div>
    <AutoSendSettings project={header.project_number} projects={catalog.projects}
      verifiedProject={context.project} workDates={week.included} activeDate={activeDate} />
    {week.dates.length > 0 ? <WeekDates week={week} disabled={disabled || !scoped} /> :
      <p className="mb-4 text-sm text-warning" role="status">Choose a From date and a To date on or after it.</p>}
    <EntryDataStatus context={context} projectError={catalog.error} refreshProjects={catalog.refresh} type={type} labor={type === "labor"} disabled={!!disabled}
      onSelectCrew={mutableScope && !disabled ? (crew_id) => scopeChange({ crew_id }) : undefined} />
    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold">{dateLabel(activeDate)}</h2>
      <div className="flex flex-wrap gap-2">
        {current.status === "draft" && week.editable(activeDate) && <Button size="sm" variant="outline" disabled={disabled}
          onClick={async () => {
            if (window.confirm(`Remove the saved draft for ${dateLabel(activeDate)}?`) && await week.removeDraft(activeDate)) reloadHistory();
          }}>Remove draft date</Button>}
        <Button size="sm" variant="outline" onClick={copyRows}
          disabled={!editableDay || !current.rows.length || !blankDates.some((date) => date !== activeDate)} data-testid="week-copy-rows">
          <Copy className="mr-1 h-4 w-4" />{material ? "Copy items to empty days" : "Copy rows to empty days"}
        </Button>
        <Button size="sm" variant="secondary" onClick={loadPlans} disabled={disabled || !scoped || !blankDates.length || (!material && !header.crew_id)}
          aria-busy={!!loadingPlans} data-testid="week-load-plan"><Wand2 className="mr-1 h-4 w-4" />{loadingPlans ? "Loading plans…" : "Load plans for selected dates"}</Button>
      </div>
    </div>
    {!!week.dates.length && included.includes(activeDate) ? <>
      <ShiftPlanField material={material} context={context} value={selectedPlan} disabled={!editableDay || !!current.rows.length}
        onChange={(id) => setPlanChoices((rows) => ({ ...rows, [scopeFor(activeDate)]: id }))} />
      {current.rejectionReason && <p className="mb-3 text-sm text-warning">{current.rejectionReason}</p>}
      <WeekRows key={activeDate} type={type} rows={current.rows} context={{ ...context, reasons: context.reason_codes || master.reason_codes || [] }}
        hourTypes={hourTypes.filter((hour) => hour.active !== false ||
          current.rows.some((row) => row.hours?.[hour.code] != null || row.planned?.[hour.code] != null))} bonusTypes={bonusTypes} bonusRates={bonusRates} editable={editableDay}
        setRows={(rows) => week.setDraft(activeDate, (day) => ({ ...day, rows }))} />
      <div className="mb-5 mt-3 max-w-md"><Field label={material ? "Store / issue slip reference" : "Notes"}>
        <input className="cb-input" aria-label={material ? "Store / issue slip reference" : "Notes"} disabled={!editableDay}
          value={current.notes} onChange={(event) => week.setDraft(activeDate, (day) => ({ ...day, notes: event.target.value }))} />
      </Field></div>
    </> : <p className="mb-4 text-sm text-muted-foreground">Select Include to enter work for this date.</p>}
    <div className="flex flex-wrap gap-3">
      {(week.canEditDays || included.some(week.editable)) && <>
        <Button variant="outline" disabled={disabled || !scoped || !week.dates.length || !included.length} data-testid="week-save"
          onClick={async () => { if (await week.save("draft")) reloadHistory(); }}>{week.busy === "draft" ? "Saving…" : custom ? "Save date range draft" : "Save weekly draft"}</Button>
        <Button disabled={disabled || !scoped || !week.selectedDates.length || !!catalog.error} data-testid="week-review-button" onClick={week.review}>
          {week.busy === "review" ? "Checking dates…" : "Review work dates"}
        </Button>
      </>}
    </div>
    <WeekReview custom={custom} week={{ ...week, type, busy: week.busy || loadingPlans || openingWeek }} showRates={showRates} onSelect={week.setActiveDate} onSaved={reloadHistory} />
    {scoped && <RecentEntries items={recent} onEdit={openWeek} disabled={disabled} title="My recent dated entries" />}
  </div>;
}
