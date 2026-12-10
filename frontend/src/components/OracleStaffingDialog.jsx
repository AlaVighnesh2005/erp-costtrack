import { useEffect, useRef, useState } from "react";
import { Search, UserPlus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Field, Sel } from "@/components/common";
import { errMsg, today, useApi } from "@/lib/api";

function displayResult(result) {
  switch (result.status) {
    case "assigned": return "Assignment confirmed in Oracle.";
    case "confirmed": return "Assignment verified in Oracle.";
    case "already_assigned": return "This worker is already assigned for those dates.";
    case "previous_assignment": return "The earlier assignment was verified in Oracle. Review its dates before making another assignment.";
    case "already_saved": return "This worker is already in Master Data. The Oracle record was refreshed.";
    default: return "Oracle worker saved to Master Data.";
  }
}

export default function OracleStaffingDialog({ projectNumber, startDate, endDate, disabled = false, canResolve = false, onSaved, onAddToPlan }) {
  const api = useApi();
  const assigning = Boolean(projectNumber);
  const title = assigning ? "Assign employee" : "Add existing Oracle employee";
  const triggerLabel = assigning ? "Assign worker in Oracle" : title;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [worker, setWorker] = useState(null);
  const [page, setPage] = useState(null);
  const [dates, setDates] = useState({ start_date: "", end_date: "" });
  const [role, setRole] = useState("");
  const [roleResult, setRoleResult] = useState(null);
  const [roleRetry, setRoleRetry] = useState(0);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [needsCheck, setNeedsCheck] = useState(false);
  const [pendingAttempts, setPendingAttempts] = useState([]);
  const [pendingError, setPendingError] = useState("");
  const [pendingRetry, setPendingRetry] = useState(0);
  const [recovery, setRecovery] = useState(null);
  const [evidence, setEvidence] = useState("");
  const [result, setResult] = useState(null);
  const operating = useRef(false);
  const attempted = useRef(null);
  const { start_date, end_date } = dates;
  const rangeValid = Boolean(start_date && end_date && start_date <= end_date);
  const rangeKey = `${projectNumber}/${start_date}/${end_date}`;
  const currentRoles = roleResult?.key === rangeKey ? roleResult : null;
  const roles = currentRoles?.roles || [];
  const chosenRole = roles.includes(role) ? role : roles.find((name) => name === "Project Participant") || roles[0] || "";

  useEffect(() => {
    if (!open || !assigning || needsCheck || result) return;
    const controller = new AbortController();
    api.get("/staffing/assignments/pending", { params: { project_number: projectNumber }, signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) { setPendingAttempts(Array.isArray(data) ? data : []); setPendingError(""); } })
      .catch(() => { if (!controller.signal.aborted) setPendingError("Couldn’t load your pending assignments."); });
    return () => controller.abort();
  }, [api, assigning, needsCheck, open, pendingRetry, projectNumber, result]);

  useEffect(() => {
    if (!open || !assigning || !rangeValid || result || needsCheck) return;
    const controller = new AbortController();
    api.get("/staffing/project-roles", { params: { project_number: projectNumber, start_date, end_date }, signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setRoleResult({ key: rangeKey, roles: data.roles }); })
      .catch((failure) => { if (!controller.signal.aborted) setRoleResult({ key: rangeKey, error: errMsg(failure) }); });
    return () => controller.abort();
  }, [api, assigning, end_date, needsCheck, open, projectNumber, rangeKey, rangeValid, result, roleRetry, start_date]);

  const toggle = (next) => {
    if (operating.current) return;
    if (next && !needsCheck) {
      setQuery(""); setWorker(null); setPage(null); setError(""); setResult(null); setRole(""); setRoleResult(null); setNeedsCheck(false);
      setNotice(""); setRecovery(null); setEvidence("");
      setPendingAttempts([]); setPendingError(""); attempted.current = null;
      setDates({ start_date: startDate || today(), end_date: endDate || startDate || today() });
    }
    setOpen(next);
  };

  const run = async (action, operation) => {
    if (operating.current) return;
    operating.current = true;
    setBusy(action);
    setError("");
    setNotice("");
    try { await operation(); }
    catch (failure) { setError(errMsg(failure)); }
    finally { operating.current = false; setBusy(""); }
  };

  const search = (offset = 0) => run("search", async () => {
    if (!offset) {
      setWorker(null);
      setPage(null);
    }
    const { data } = await api.get("/staffing/workers", { params: { q: query.trim(), exact: !assigning, offset,
      ...(assigning && start_date ? { effective_date: start_date } : {}) } });
    const matches = offset ? [...(page?.workers || []), ...data.workers] : data.workers;
    setPage({ ...data, workers: [...new Map(matches.map((row) => [row.person_id, row])).values()] });
    if (!assigning && data.workers.length === 1) setWorker(data.workers[0]);
  });

  const save = (action = "save") => run(action, async () => {
    const current = { employee_number: worker.number, person_id: worker.person_id,
      ...(assigning ? { project_number: projectNumber, project_role: chosenRole, ...dates } : {}) };
    const body = { ...(action === "save" ? current : attempted.current || current) };
    if (assigning && action === "save") attempted.current = current;
    if (action === "resolve") Object.assign(body, { attempt_id: recovery.attempt_id, evidence });
    const path = assigning ? `/staffing/assignments${action === "save" ? "" : `/${action}`}` : "/staffing/workers";
    let data;
    try { ({ data } = await api.post(path, body)); }
    catch (failure) {
      const detail = failure.response?.data?.detail;
      const code = detail?.code;
      if (code === "assignment_retry_available") {
        setNeedsCheck(false); setRecovery(null); setEvidence(""); setNotice(detail.message);
        return;
      }
      if (assigning && (code === "assignment_unconfirmed" || (!failure.response && action === "save") || failure.response?.status >= 500)) {
        setNeedsCheck(true);
        if (detail?.start_date && detail?.end_date && detail?.project_role) {
          const requestDates = { start_date: detail.start_date, end_date: detail.end_date };
          attempted.current = { ...body, ...requestDates, project_role: detail.project_role };
          setDates(requestDates);
        }
        setRecovery(detail?.can_resolve ? detail : null);
        if (!failure.response) throw new Error("CostBridge lost the connection during the assignment. Use Check Oracle to confirm the result.");
      } else if (code === "assignment_not_found") {
        setNeedsCheck(false);
      }
      throw failure;
    }
    setRecovery(null); setEvidence("");
    if (data.status === "retry_available") {
      setNeedsCheck(false); setNotice(data.message);
      return;
    }
    setResult(data);
    setNeedsCheck(false);
    onSaved(data);
  });

  const resumeAttempt = ({ employee_number, person_id, name, project_role, start_date, end_date }) => {
    const originalDates = { start_date, end_date };
    attempted.current = { project_number: projectNumber, employee_number, person_id, project_role, ...originalDates };
    setWorker({ number: employee_number, person_id, name });
    setQuery(employee_number); setPage(null); setDates(originalDates);
    setError(""); setNotice("Use Check Oracle to verify the saved assignment request."); setNeedsCheck(true);
  };

  const changeQuery = (value) => {
    setQuery(value);
    setWorker(null);
    setPage(null);
  };

  return (
    <Dialog open={open} onOpenChange={toggle}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" disabled={disabled} data-testid="oracle-staffing-open"
          title={disabled ? "Sign in with your Oracle account to use this action" : undefined}>
          <UserPlus aria-hidden="true" className="mr-1.5 h-4 w-4" />{triggerLabel}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90vh] overflow-y-auto border-border bg-card sm:max-w-xl" data-testid="oracle-staffing-dialog">
        <DialogHeader>
          <DialogTitle>{assigning ? `Assign employee to ${projectNumber}` : title}</DialogTitle>
          <DialogDescription>{assigning ? "Choose an Oracle worker, assignment dates and a project role." : "Use their official employee number to find and save their Oracle record."}</DialogDescription>
        </DialogHeader>
        {result ? (
          <div role="status" className="space-y-2 rounded-md border border-emerald-400/30 bg-emerald-500/5 p-3">
            <p className="font-medium">{displayResult(result)}</p>
            <p>{result.worker.number} · {result.worker.name}</p>
            {result.assignment && <div className="space-y-1 text-sm text-muted-foreground">
              <p>{result.assignment.project_role || "Project team member"} · {result.assignment.start_date || "Open start"} to {result.assignment.end_date || "Open end"}</p>
              <p>Oracle team reference <span className="num">{result.assignment.team_member_id}</span></p>
            </div>}
          </div>
        ) : <>
          {assigning && !needsCheck && pendingError && <div className="flex flex-wrap items-center gap-2 text-sm text-warning">
            <span>{pendingError}</span><Button type="button" size="sm" variant="outline" disabled={!!busy}
              onClick={() => setPendingRetry((count) => count + 1)}>Retry pending assignments</Button>
          </div>}
          {assigning && !needsCheck && pendingAttempts.length > 0 && <section className="space-y-2 rounded-md border p-3" aria-label="Pending Oracle assignments">
            <h3 className="text-sm font-semibold">Resume a pending assignment</h3>
            {pendingAttempts.map((row) => <Button key={row.id} type="button" size="sm" variant="outline" disabled={!!busy}
              className="h-auto w-full justify-start whitespace-normal text-left" onClick={() => resumeAttempt(row)}>
              {row.employee_number}{row.name ? ` · ${row.name}` : ""} · {row.start_date} to {row.end_date}
            </Button>)}
          </section>}
          {assigning && <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Assignment start"><input className="cb-input" type="date" disabled={!!busy || needsCheck}
              value={start_date} onChange={(event) => setDates({ ...dates, start_date: event.target.value })} /></Field>
            <Field label="Assignment end"><input className="cb-input" type="date" min={start_date} disabled={!!busy || needsCheck}
              value={end_date} onChange={(event) => setDates({ ...dates, end_date: event.target.value })} /></Field>
            {!rangeValid && <p className="text-sm text-warning sm:col-span-2">Choose an end date on or after the start date.</p>}
          </div>}
          <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); if (query.trim() && !needsCheck) search(); }}>
            <Field label={assigning ? "Employee name or number" : "Oracle employee number"} className="min-w-[12rem] flex-1">
              <input className="cb-input" value={query} disabled={!!busy || needsCheck} maxLength={80}
                onChange={(event) => changeQuery(event.target.value)} data-testid="oracle-staffing-search-input" />
            </Field>
            <Button type="submit" variant="outline" disabled={!query.trim() || !!busy || needsCheck}>
              <Search aria-hidden="true" className="mr-1.5 h-4 w-4" />{busy === "search" ? "Searching…" : "Search"}
            </Button>
          </form>
          {page && <div className="space-y-2">
            {page.workers.length ? <ul aria-label="Oracle workers" className="max-h-48 space-y-1 overflow-y-auto">
              {page.workers.map((row) => <li key={row.person_id}>
                <Button type="button" variant={worker?.person_id === row.person_id ? "secondary" : "ghost"}
                  className="h-auto w-full justify-start whitespace-normal text-left" aria-pressed={worker?.person_id === row.person_id}
                  disabled={!!busy || needsCheck} onClick={() => setWorker(row)}>{row.number} · {row.name}</Button>
              </li>)}
            </ul> : <p role="status" className="text-sm text-muted-foreground">No Oracle workers matched this search for your account.</p>}
            {page.next_offset != null && !needsCheck && <Button type="button" size="sm" variant="outline" disabled={!!busy}
              onClick={() => search(page.next_offset)}>Show more workers</Button>}
          </div>}
          {assigning && rangeValid && <div className="space-y-2">
            <Field label="Project role"><Sel value={needsCheck ? attempted.current?.project_role || "" : chosenRole}
              placeholder="Select a project role" disabled={!roles.length || !!busy || needsCheck}
              onChange={(event) => setRole(event.target.value)} options={(needsCheck ? [attempted.current?.project_role].filter(Boolean) : roles)
                .map((value) => ({ value, label: value }))} /></Field>
            {!currentRoles && !needsCheck && <p role="status" className="text-sm text-muted-foreground">Checking project roles in Oracle…</p>}
            {currentRoles?.error && <div className="flex flex-wrap items-center gap-2 text-sm text-warning">
              <p role="alert">{currentRoles.error}</p><Button type="button" size="sm" variant="outline" disabled={!!busy || needsCheck}
                onClick={() => { setRoleResult(null); setRoleRetry((value) => value + 1); }}>Reload roles</Button>
            </div>}
            {currentRoles && !currentRoles.error && !roles.length && <p role="status" className="text-sm text-warning">Oracle showed no team member role for this date range.</p>}
          </div>}
          {error && <p role="alert" className="rounded-md border border-rose-500/30 bg-rose-500/5 p-3 text-sm text-destructive">{error}</p>}
          {notice && <p role="status" className="text-sm text-warning">{notice}</p>}
          {needsCheck && canResolve && recovery && <section className="space-y-3 rounded-md border border-border p-3">
            <h3 className="text-sm font-semibold">Review the earlier assignment request</h3>
            <p className="text-xs text-muted-foreground">{recovery.project_role} · {recovery.start_date} to {recovery.end_date}</p>
            <p className="text-sm text-muted-foreground">Close the attempt after the Oracle project owner or Oracle support confirms it is safe to retry.</p>
            <Field label="Oracle confirmation reference or evidence">
              <textarea className="cb-input" value={evidence} maxLength={500} disabled={!!busy} onChange={(event) => setEvidence(event.target.value)} />
            </Field>
            <Button variant="outline" type="button" disabled={!!busy || !evidence.trim()} onClick={() => save("resolve")}>
              {busy === "resolve" ? "Checking prior request…" : "Close pending attempt"}
            </Button>
          </section>}
        </>}
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => toggle(false)} disabled={!!busy}>{result ? "Done" : "Cancel"}</Button>
          {result && assigning && result.status !== "previous_assignment" && onAddToPlan &&
            <Button type="button" onClick={() => { onAddToPlan(result.worker); toggle(false); }}>Add to crew plan</Button>}
          {!result && needsCheck && <Button type="button" disabled={!!busy} onClick={() => save("check")}>{busy === "check" ? "Checking…" : "Check Oracle"}</Button>}
          {!result && !needsCheck && <Button type="button" disabled={!worker || !!busy || (assigning && (!rangeValid || !chosenRole))}
            onClick={() => save()}>{busy === "save" ? "Saving…" : assigning ? "Assign employee" : "Save Oracle employee"}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
