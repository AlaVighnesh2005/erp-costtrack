import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { usePendingAction } from "@/hooks/usePendingAction";
import { errMsg, today, useApi } from "@/lib/api";
import { entryId } from "@/lib/entryWeek";

// Shared state for labor / equipment / material capture: header, lines, live preview, save/submit, recent list.
export function useEntry(type, initialSelection, initialEntry, visible = true) {
  const api = useApi();
  const [header, setHeader] = useState(() => initialEntry ? {
    project_number: initialEntry.project_number, task_number: initialEntry.task_number, crew_id: initialEntry.crew_id || null,
    date: initialEntry.date, notes: initialEntry.notes || "",
  } : { project_number: initialSelection?.project_number || "", task_number: initialSelection?.task_number || "",
    crew_id: initialSelection?.crew_id === null ? null : initialSelection?.crew_id || "",
    date: initialSelection?.date || today(), notes: "" });
  const [mode, setMode] = useState(initialEntry?.mode || "manual");
  const [planId, setPlanId] = useState(initialEntry?.plan_id || null);
  const [lines, setLines] = useState(initialEntry?.lines || []);
  const [bonuses, setBonuses] = useState(initialEntry?.bonuses || []);
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState(null);
  const [editing, setEditing] = useState(initialEntry || null);
  const [recent, setRecent] = useState([]);
  const { pending, run } = usePendingAction();
  const [validationReady, setValidationReady] = useState(true);
  const [contextToken, setContextToken] = useState(null);
  const recentGeneration = useRef(0);
  const lastSave = useRef(null);

  const body = useCallback((action) => ({
    type, ...header,
    crew_id: header.crew_id || null,
    plan_id: planId && !String(planId).startsWith("team_") ? planId : null,
    mode, source: mode === "plan" ? "plan" : "manual", lines, bonuses, action, entry_context_token: contextToken,
  }), [type, header, planId, mode, lines, bonuses, contextToken]);

  const loadRecent = useCallback(async () => {
    const version = ++recentGeneration.current;
    setRecent([]);
    if (!visible || !header.project_number || !header.task_number) return;
    try {
      const { data } = await api.get("/transactions", { params: { type, mine: true, project_number: header.project_number,
        task_number: header.task_number, crew_id: header.crew_id || "" } });
      if (version === recentGeneration.current) setRecent(data.slice(0, 15));
    } catch { /* Historical rows are optional; never replace live entry choices. */ }
  }, [api, type, header.project_number, header.task_number, header.crew_id, visible]);

  useEffect(() => { loadRecent(); }, [loadRecent]);

  const ready = visible && validationReady && header.project_number && header.task_number && header.date && lines.length > 0;
  useEffect(() => {
    // Typing/selecting an employee can start several previews. A late response
    // for an earlier value must never replace the current entry's validation.
    let active = true;
    const controller = new AbortController();
    setPreview(null);
    setPreviewError(null);
    if (!ready) return undefined;
    const timer = setTimeout(async () => {
      try {
        const { data } = await api.post("/transactions/preview", body("draft"), { signal: controller.signal });
        if (!active) return;
        setPreview(data);
        setPreviewError(null);
      } catch (e) {
        if (!active) return;
        setPreview(null);
        setPreviewError(errMsg(e));
      }
    }, 350);
    return () => {
      active = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [api, body, ready]);

  const reset = () => {
    lastSave.current = null;
    setLines([]); setBonuses([]); setPreview(null); setEditing(null); setMode("manual"); setPlanId(null);
  };

  const save = (action) => run(action, async () => {
    try {
      const { entry_context_token, ...fields } = body(action);
      const fingerprint = JSON.stringify([editing?.id || null, fields]);
      if (lastSave.current?.fingerprint !== fingerprint) {
        lastSave.current = { fingerprint, requestId: entryId() };
      }
      const payload = { ...fields, entry_context_token, request_id: lastSave.current.requestId };
      const { data } = editing
        ? await api.put(`/transactions/${editing.id}`, payload)
        : await api.post("/transactions", payload);
      lastSave.current = null;
      toast.success(action === "submit" ? `${data.ref} submitted - ${data.status.replace("_", " ")}` : `${data.ref} saved as draft`);
      if (action === "submit") reset(); else setEditing(data);
      loadRecent();
      return true;
    } catch (e) {
      toast.error(errMsg(e));
      return false;
    }
  });

  const edit = (tx) => {
    lastSave.current = null;
    setEditing(tx);
    setHeader({ project_number: tx.project_number, task_number: tx.task_number, crew_id: tx.crew_id || null, date: tx.date, notes: tx.notes || "" });
    setMode(tx.mode); setPlanId(tx.plan_id || null);
    setLines(tx.lines.map((l) => ({ ...l })));
    setBonuses(tx.bonuses || []);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const setLine = (i, patch) => setLines((ls) => ls.map((l, j) => (j === i ? { ...l, ...patch } : l)));
  const removeLine = (i) => setLines((ls) => ls.filter((_, j) => j !== i));

  return { api, header, setHeader, mode, setMode, planId, setPlanId, lines, setLines, setLine, removeLine, bonuses, setBonuses, preview, previewError, editing, recent, busy: !!pending, save, edit, reset, setValidationReady, setContextToken };
}
