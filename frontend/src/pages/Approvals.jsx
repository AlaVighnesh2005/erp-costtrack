import { useCallback, useEffect, useState } from "react";
import { LoadingPanel } from "@/components/LoadingState";
import { usePageData } from "@/hooks/usePageData";
import { Flag } from "lucide-react";
import { toast } from "sonner";
import { usePendingAction } from "@/hooks/usePendingAction";
import { ActivityTime } from "@/components/ActivityHistory";
import { APPROVAL_STEPS } from "@/components/EntryActivity";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import { Empty, Loading, PageHeader, StatusBadge } from "@/components/common";
import TxDetail from "@/components/TxDetail";
import { errMsg, num, usd, useApi } from "@/lib/api";

const TYPES = ["all", "labor", "equipment", "material"];

function DecisionHistory({ type, onOpen, opening }) {
  const api = useApi();
  const [offset, setOffset] = useState(0);
  const [history, setHistory] = useState(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setHistory(null);
    setError("");
    api.get("/approvals/history", { params: { offset, ...(type !== "all" && { type }) } })
      .then(({ data }) => { if (active) setHistory(data); })
      .catch((error) => { if (active) setError(errMsg(error)); });
    return () => { active = false; };
  }, [api, type, offset, attempt]);

  if (error) return <div className="flex flex-wrap items-center gap-2 text-sm text-destructive" role="alert">
    <span>{error}</span><Button variant="outline" size="sm" onClick={() => setAttempt((value) => value + 1)}>Reload history</Button>
  </div>;
  if (!history) return <Loading />;
  return <div className="space-y-3">
    <p className="text-sm text-muted-foreground">{history.scope === "mine" ? "Your approval and rejection decisions" : "Approval and rejection decisions across CostBridge"}</p>
    {history.rows.length ? <div className="cb-card overflow-x-auto">
      <table className="w-full" data-testid="approval-history-table">
        <thead><tr><th className="cb-th">Decided at</th><th className="cb-th">Entry</th><th className="cb-th">Project / Task</th>
          <th className="cb-th">Decision</th><th className="cb-th">By</th><th className="cb-th" /></tr></thead>
        <tbody>{history.rows.map((event) => <tr key={event.id} className="cb-row">
          <td className="cb-td text-xs"><ActivityTime value={event.at} /></td>
          <td className="cb-td"><span className="num text-xs">{event.ref}</span><span className="block text-xs capitalize text-muted-foreground">{event.type} · {event.date}</span></td>
          <td className="cb-td">{event.project_number} / {event.task_number}</td>
          <td className="cb-td"><StatusBadge status={event.decision} /><p className="mt-1 text-xs text-muted-foreground">{APPROVAL_STEPS[event.step] || event.step}</p></td>
          <td className="cb-td">{event.by}</td>
          <td className="cb-td text-right"><Button size="sm" variant="ghost" disabled={!!opening} onClick={() => onOpen(event.transaction_id)}>
            {opening === event.transaction_id ? "Opening…" : "View entry"}</Button></td>
        </tr>)}</tbody>
      </table>
    </div> : <Empty>No decisions in this view.</Empty>}
    {(history.previous_offset != null || history.next_offset != null) && <div className="flex justify-end gap-2">
      <Button variant="outline" size="sm" disabled={history.previous_offset == null} onClick={() => setOffset(history.previous_offset)}>Previous</Button>
      <Button variant="outline" size="sm" disabled={history.next_offset == null} onClick={() => setOffset(history.next_offset)}>Next</Button>
    </div>}
  </div>;
}

function approvalGroups(items) {
  const groups = new Map();
  for (const entry of items) {
    const key = entry.weekly_entry_id ? `${entry.weekly_entry_id}/${entry.status}` : entry.id;
    const days = groups.get(key) ?? [];
    days.push(entry);
    groups.set(key, days);
  }
  return [...groups.values()].map((days) => {
    days.sort((first, second) => first.date.localeCompare(second.date));
    const [{ totals, ...first }] = days;
    const sharedUnit = days.every((day) => day.totals.uom === totals.uom);
    const latestSubmission = days.reduce((latest, day) => (day.submitted_at || "") > (latest.submitted_at || "") ? day : latest);
    return {
      ...first, days, sharedUnit,
      submitted_at: latestSubmission.submitted_at, submitted_by: latestSubmission.submitted_by,
      totals: {
        uom: totals.uom,
        qty: days.reduce((sum, day) => sum + (day.totals.qty || 0), 0),
        cost: days.reduce((sum, day) => sum + (day.totals.cost || 0), 0),
      },
    };
  });
}

export default function Approvals() {
  const api = useApi();
  const [view, setView] = useState("queue");
  const [type, setType] = useState("all");
  const [flagged, setFlagged] = useState(false);
  const [sel, setSel] = useState(null);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const { pending, run } = usePendingAction();
  const busy = !!pending;

  const read = useCallback(async (signal) => (await api.get("/approvals", { signal })).data, [api]);
  const { data: items, error, reload } = usePageData(read);

  const shown = approvalGroups(items || []).filter((group) =>
    (type === "all" || group.type === type) && (!flagged || group.days.some((day) => day.validation.special.required)));
  const weekly = !!sel?.weekly_entry_id && !sel.history;
  const selectedDays = sel?.days.length ?? 0;
  const openHistoryEntry = (id) => run(id, async () => {
    try {
      const { data } = await api.get(`/transactions/${encodeURIComponent(id)}`);
      setSel({ ...data, days: [data], history: true });
    } catch (e) { toast.error(errMsg(e)); }
  });

  const act = (kind) => run(kind, async () => {
    try {
      const payload = kind === "approve" ? { comment: "" } : { reason };
      const path = weekly ? `/transactions/week/${sel.weekly_entry_id}` : `/transactions/${sel.id}`;
      if (weekly) {
        payload.step = sel.status;
        payload.transaction_ids = sel.days.map((day) => day.id);
      }
      const { data } = await api.post(`${path}/${kind}`, payload);
      toast.success(weekly
        ? `${selectedDays} work ${selectedDays === 1 ? "date" : "dates"} ${kind === "approve" ? "approved" : "rejected"}`
        : kind === "approve" ? `${data.ref} approved - now ${data.status.replace("_", " ")}` : `${data.ref} rejected`);
      setSel(null); setRejecting(false); setReason("");
      await reload();
    } catch (e) { toast.error(errMsg(e)); }
  });

  return (
    <div>
      <PageHeader eyebrow="Workflow" title="Approvals" desc="One queue across labor, equipment and material for your approval step. Flagged entries (downtime, wastage) need special approval." />
      <div className="mb-4 inline-flex rounded-lg bg-muted p-1" role="group" aria-label="Approval views">
        <Button size="sm" variant={view === "queue" ? "secondary" : "ghost"} aria-pressed={view === "queue"} onClick={() => setView("queue")}>Awaiting approval</Button>
        <Button size="sm" variant={view === "history" ? "secondary" : "ghost"} aria-pressed={view === "history"} onClick={() => setView("history")} data-testid="approvals-history">History</Button>
      </div>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        {TYPES.map((t) => (
          <button key={t} onClick={() => setType(t)} data-testid={`approvals-filter-${t}`}
            className={`rounded-md border px-3 py-1.5 text-sm capitalize transition-colors ${type === t ? "border-amber-500 bg-amber-500/10 text-warning" : "border-border text-muted-foreground hover:text-foreground"}`}>
            {t === "all" ? "All types" : t}
          </button>
        ))}
        {view === "queue" && <button onClick={() => setFlagged(!flagged)} data-testid="approvals-filter-flagged"
          className={`flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm ${flagged ? "border-rose-500 bg-rose-500/10 text-destructive" : "border-border text-muted-foreground"}`}>
          <Flag className="h-3.5 w-3.5" />Flagged only
        </button>}
      </div>
      {view === "history" ? <DecisionHistory key={type} type={type} onOpen={openHistoryEntry} opening={pending} />
        : !items ? <LoadingPanel message="Loading approvals…" error={error} onRetry={reload} /> : shown.length === 0 ? <Empty>Nothing waiting for your approval.</Empty> : (
        <div className="cb-card overflow-x-auto">
          <table className="w-full" data-testid="approvals-table">
            <thead><tr><th className="cb-th">Ref / Work date</th><th className="cb-th">Type</th><th className="cb-th">Project / Task</th><th className="cb-th">Last submitted</th>
              <th className="cb-th text-right">Qty</th><th className="cb-th text-right">Cost</th><th className="cb-th">Flag</th><th className="cb-th">Step</th><th className="cb-th" /></tr></thead>
            <tbody>
              {shown.map((t) => (
                <tr key={t.id} className="cb-row cursor-pointer" onClick={() => setSel(t)} data-testid={`approval-row-${t.ref}`}>
                  <td className="cb-td num text-xs">
                    {t.weekly_entry_id ? "Work dates" : t.ref}
                    <span className="block text-muted-foreground">{t.days[0].date}{t.days.length > 1 && (" to " + t.days.at(-1).date)}</span>
                  </td>
                  <td className="cb-td capitalize">{t.type}</td>
                  <td className="cb-td">{t.project_number} / {t.task_number}</td>
                  <td className="cb-td text-xs"><ActivityTime value={t.submitted_at} /><span className="block text-muted-foreground">{t.submitted_by}</span></td>
                  <td className="cb-td num text-right">{t.sharedUnit ? `${num(t.totals.qty, 2)} ${t.totals.uom || ""}` : "-"}</td>
                  <td className="cb-td num text-right">{usd(t.totals.cost)}</td>
                  <td className="cb-td">
                    {t.days.some((day) => day.validation.special.required) && <StatusBadge status="breach" label={t.type === "material" ? "Wastage" : "Downtime"} />}
                    {t.days.some((day) => day.validation.tolerance.breach) && <span className="ml-1"><StatusBadge status="warning" label="Tolerance" /></span>}
                    {t.days.some((day) => day.validation.budget.status === "exceeded") && <span className="ml-1"><StatusBadge status="exceeded" label="Over budget" /></span>}
                  </td>
                  <td className="cb-td"><StatusBadge status={t.status} /></td>
                  <td className="cb-td text-right text-xs text-warning">Review</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Sheet open={!!sel} onOpenChange={(o) => !busy && !o && setSel(null)}>
        <SheetContent side="right" className="w-full overflow-y-auto border-border bg-background sm:max-w-3xl">
          <SheetHeader><SheetTitle className="font-display">{sel?.history ? "View" : "Review"} {sel?.type} {weekly ? "work dates" : "entry"}</SheetTitle></SheetHeader>
          {sel && (
            <div className="mt-4">
              {weekly ? (
                <div className="space-y-3">
                  <p className="text-sm text-muted-foreground">
                    {selectedDays} work {selectedDays === 1 ? "date" : "dates"} at this approval step
                  </p>
                  {sel.days.map((day) => (
                    <details key={day.id} className="cb-card p-3">
                      <summary className="cursor-pointer text-sm">
                        {day.date} <span className="ml-2 text-muted-foreground">{day.ref}</span>
                        {day.validation.special.required && <span className="ml-2 text-warning">Flagged</span>}
                      </summary>
                      <div className="mt-3"><TxDetail tx={day} /></div>
                    </details>
                  ))}
                </div>
              ) : <TxDetail tx={sel} />}
              {!sel.history && <div className="mt-6 flex gap-3">
                <Button variant="outline" onClick={() => setRejecting(true)} disabled={busy} data-testid="approval-reject-btn">Reject</Button>
                <Button onClick={() => act("approve")} disabled={busy} data-testid="approval-approve-btn">
                  {sel.status === "pending_step2" ? "Final approve - queue for ERP" : weekly ? "Approve these dates" : "Approve"}
                </Button>
              </div>}
            </div>
          )}
        </SheetContent>
      </Sheet>
      <Dialog open={rejecting} onOpenChange={(open) => { if (!busy) setRejecting(open); }}>
        <DialogContent className="border-border bg-card">
          <DialogHeader><DialogTitle>Reject {weekly ? "these work dates" : sel?.ref}</DialogTitle></DialogHeader>
          <Textarea placeholder="Reason (required) - returned to the submitter" value={reason} onChange={(e) => setReason(e.target.value)} data-testid="reject-reason-input" />
          <DialogFooter>
            <Button variant="outline" disabled={busy} onClick={() => setRejecting(false)}>Cancel</Button>
            <Button variant="destructive" disabled={reason.trim().length < 3 || busy} onClick={() => act("reject")} data-testid="reject-confirm-btn">{weekly ? "Reject these dates" : "Reject entry"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
