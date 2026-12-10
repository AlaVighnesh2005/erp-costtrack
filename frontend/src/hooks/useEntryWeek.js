import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { usePendingAction } from "@/hooks/usePendingAction";
import { errMsg, today, useApi } from "@/lib/api";
import { datesInRange, dayFields, daysInWeek, entryId, mondayFor, usageRows } from "@/lib/entryWeek";

const blankDay = { rows: [], notes: "", planId: null };
const fresh = (seed, custom) => {
  const activeDate = seed?.date || today();
  const start = custom ? seed?.start_date || activeDate : mondayFor(activeDate);
  const end = custom ? seed?.end_date || activeDate : null;
  const choices = custom ? datesInRange(start, end) : daysInWeek(start);
  const included = (seed?.included || (seed?.start_date ? choices : [activeDate]))
    .filter((day) => choices.includes(day));
  return {
    id: entryId(), revision: 0, status: "new", monday: start, rangeEnd: end, activeDate,
    included, header: {
      project_number: seed?.project_number || "", task_number: seed?.task_number || "",
      crew_id: seed?.crew_id === null ? null : seed?.crew_id || "",
    }, drafts: {}, dirtyDates: [],
  };
};

function fromSaved(type, data) {
  const first = data.days[0];
  return {
    id: data.id, monday: data.week_start, rangeEnd: data.range_end || null, revision: data.revision, status: data.status,
    activeDate: data.editable_dates?.[0] || first.date, editableDates: data.editable_dates || [],
    canAddDates: data.can_add_dates ?? (data.status === "draft"),
    included: data.days.map((day) => day.date), dirtyDates: [],
    header: { project_number: first.project_number, task_number: first.task_number, crew_id: first.crew_id || null },
    drafts: Object.fromEntries(data.days.map((day) => [day.date, {
      notes: day.notes || "", planId: day.plan_id || null, status: day.status, ref: day.ref,
      rejectionReason: day.rejection_reason, oracleStatus: day.oracle_status, oracleProgress: day.oracle_progress,
      rows: type === "material" ? day.lines : usageRows(day.lines, day.bonuses),
    }])),
  };
}

export function useEntryWeek(type, { seed, opened, hourTypes, custom }) {
  const api = useApi();
  const [week, setWeek] = useState(() => opened ? fromSaved(type, opened) : fresh(seed, custom));
  const { pending: busy, run } = usePendingAction();
  const [preview, setPreview] = useState(null);
  const [issues, setIssues] = useState({ message: "", days: [], conflicts: [] });
  const lastAttempt = useRef(null);
  const { id, header, drafts, dirtyDates, included, monday, rangeEnd, activeDate, revision, status } = week;
  const dates = custom ? datesInRange(monday, rangeEnd) : daysInWeek(monday);
  const canEditDays = status === "new" || week.canAddDates;
  const editable = (day) => !!week.editableDates?.includes(day) || (canEditDays && !drafts[day]?.status);
  const selectedDates = included.filter((day) => dates.includes(day) && editable(day) && drafts[day]
    && (drafts[day].notes || dayFields(type, drafts[day].rows, hourTypes).lines.length));

  const clearIssues = () => {
    setPreview(null);
    setIssues({ message: "", days: [], conflicts: [] });
  };

  const setDraft = (date, update) => {
    clearIssues();
    setWeek((old) => ({ ...old, drafts: { ...old.drafts, [date]: update(old.drafts[date] || blankDay) },
      dirtyDates: old.dirtyDates.includes(date) ? old.dirtyDates : [...old.dirtyDates, date] }));
  };
  const selectWeek = (date) => {
    if (mondayFor(date) === monday) {
      setWeek((old) => ({ ...old, activeDate: date }));
      return;
    }
    clearIssues();
    setWeek(fresh({ ...header, date }, custom));
  };
  const changeRange = (start, end) => {
    clearIssues();
    setWeek((old) => {
      const inRange = (day) => day >= start && day <= end;
      const valid = !!start && !!end && start <= end;
      const included = valid ? old.included.filter(inRange) : old.included;
      if (valid && !included.length) included.push(start);
      return { ...old, monday: start, rangeEnd: end, included,
        activeDate: valid && !inRange(old.activeDate) ? start : old.activeDate };
    });
  };
  const changeHeader = (patch) => {
    clearIssues();
    setWeek((old) => ({ ...old, header: { ...old.header, ...patch }, drafts: {}, dirtyDates: [] }));
  };
  const chooseDays = (next) => {
    clearIssues();
    setWeek((old) => ({ ...old, included: [...new Set([...included.filter((day) => !editable(day)), ...next.filter(editable)])].sort() }));
  };
  const includeDay = (day, checked) => chooseDays(checked ? [...new Set([...included, day])].sort() : included.filter((d) => d !== day));

  const restart = () => { clearIssues(); setWeek(fresh({ ...header, date: activeDate }, custom)); };

  useEffect(() => {
    if (!opened) return;
    clearIssues();
    setWeek(fromSaved(type, opened));
    lastAttempt.current = null;
  }, [opened, type]);

  const collect = (action, requestedDates = action === "submit" ? selectedDates : included) => {
    const days = [], dayIssues = [];
    const availableDates = new Set(dates);
    for (const date of requestedDates.filter((day) => availableDates.has(day) && editable(day)).sort()) {
      const draft = drafts[date] || blankDay;
      if (type !== "material") {
        const selected = draft.rows.map((row) => row.resource_number).filter(Boolean);
        if (new Set(selected).size !== selected.length) {
          dayIssues.push({ date, error: type === "labor" ? "Use one row per employee on this date." : "Use one row per asset on this date." });
          continue;
        }
      }
      const fields = dayFields(type, draft.rows, hourTypes);
      if (!fields.lines.length) {
        if (action === "submit") dayIssues.push({ date, error: type === "material" ? "Enter the quantities issued or exclude this date." : "Enter hours or exclude this date." });
        else if (draft.notes || (draft.status && dirtyDates.includes(date))) {
          dayIssues.push({ date, error: "Enter work for this date, or remove the unused draft date." });
        }
      } else {
        days.push({
          type, ...header, crew_id: header.crew_id || null, date, notes: draft.notes,
          plan_id: draft.planId, mode: draft.planId ? "plan" : "manual",
          source: draft.planId ? "plan" : "manual", action, ...fields,
        });
      }
    }
    if (dayIssues.length) {
      setIssues({ message: "Review the dates below.", days: dayIssues, conflicts: [] });
      return null;
    }
    return days;
  };

  const bodyFor = (action, days, version = revision) => ({ id, revision: version, week_start: monday,
    ...(custom ? { range_end: rangeEnd } : {}), action, days, preserve_unselected_days: true });

  const identified = (payload) => {
    const fingerprint = JSON.stringify(payload);
    if (lastAttempt.current?.fingerprint !== fingerprint) lastAttempt.current = { fingerprint, requestId: entryId() };
    return { ...payload, request_id: lastAttempt.current.requestId };
  };

  const applySaved = (data, changed) => {
    const saved = fromSaved(type, data);
    const retained = keepOtherDrafts(saved, changed);
    setWeek({ ...saved, included, activeDate, drafts: { ...saved.drafts, ...retained },
      dirtyDates: dirtyDates.filter((day) => day in retained) });
  };

  const save = (action, retryBody = null) => run(action, async () => {
    setIssues({ message: "", days: [], conflicts: [] });
    const days = retryBody?.days || collect(action);
    if (!days) return false;
    if (!days.length) {
      setIssues({ message: "Include at least one work date.", days: [], conflicts: [] });
      return false;
    }
    const changed = new Set(days.map((day) => day.date));
    let payload = retryBody;
    let savedDraft = false;
    try {
      if (!payload) {
        const otherEdits = dirtyDates.filter((day) => dates.includes(day) && editable(day) && !changed.has(day));
        let version = revision;
        if (action === "submit" && otherEdits.length) {
          const draftDays = collect("draft", otherEdits);
          if (!draftDays) return false;
          if (draftDays.length) {
            const { data } = await api.post("/transactions/week", identified(bodyFor("draft", draftDays)));
            const savedDates = draftDays.map((day) => day.date);
            applySaved(data, new Set(savedDates));
            savedDates.forEach((day) => changed.add(day));
            savedDraft = true;
            version = data.revision;
          }
        }
        payload = identified(bodyFor(action, days, version));
      }
      const { data } = await api.post("/transactions/week", payload);
      applySaved(data, changed);
      setPreview(null);
      lastAttempt.current = null;
      toast.success(action === "draft" ? "Draft saved" : "Entry submitted for approval");
      return true;
    } catch (error) {
      const detail = error.response?.data?.detail;
      setPreview(null);
      setIssues({ message: (savedDraft ? "Your draft edits were saved. " : "") + errMsg(error),
        days: detail?.days || [], conflicts: detail?.conflicts || [],
        retryBody: action === "submit" && !error.response ? payload : null });
      return false;
    }
  });

  const review = () => run("review", async () => {
    setIssues({ message: "", days: [], conflicts: [] });
    const days = collect("submit");
    if (!days?.length) return;
    try {
      const { data } = await api.post("/transactions/week/preview", identified(bodyFor("submit", days)));
      setPreview(data);
    } catch (error) {
      const detail = error.response?.data?.detail;
      setIssues({ message: errMsg(error), days: detail?.days || [], conflicts: detail?.conflicts || [] });
    }
  });

  function keepOtherDrafts(saved, changed) {
    return Object.fromEntries(Object.entries(drafts).filter(([day]) =>
      !changed.has(day) && (!saved.drafts[day] || saved.editableDates?.includes(day))));
  }

  const removeDraft = (day) => run("remove", async () => {
    try {
      const { data } = await api.delete(`/transactions/week/${id}/draft-days/${day}`, { params: { revision } });
      const saved = data.days.length ? fromSaved(type, data) : {
        ...fresh({ ...header, date: monday }, custom), rangeEnd, editableDates: [],
      };
      const retained = keepOtherDrafts(saved, new Set([day]));
      setWeek({ ...saved, included: included.filter((item) => item !== day), activeDate, drafts: { ...saved.drafts, ...retained },
        dirtyDates: dirtyDates.filter((date) => date in retained) });
      clearIssues();
      toast.success("Draft date removed");
      return true;
    } catch (error) {
      toast.error(errMsg(error));
      return false;
    }
  });

  return {
    api, ...week, dates, editable, canEditDays, setActiveDate: (date) => setWeek((old) => ({ ...old, activeDate: date })),
    selectWeek, changeRange, changeHeader, chooseDays, includeDay, setDraft, restart,
    selectedDates, removeDraft,
    current: drafts[activeDate] || blankDay, busy, preview, setPreview, issues,
    review, save, retrySubmission: () => save("submit", issues.retryBody),
  };
}
