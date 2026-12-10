import { useState } from "react";
import { ActivityTime } from "@/components/ActivityHistory";
import EntryActivity from "@/components/EntryActivity";
import { Empty } from "@/components/common";
import CostStatusBadge from "@/components/CostStatusBadge";
import { CopyReference } from "@/components/OracleReference";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useApp } from "@/context/AppContext";
import { usd } from "@/lib/api";

export default function RecentEntries({ items, onEdit, title = "My recent entries", disabled }) {
  const { me } = useApp();
  const showCost = me?.role !== "foreman";
  const [historyId, setHistoryId] = useState(null);
  const history = items.find((entry) => entry.id === historyId);
  return (
    <div className="mt-10">
      <h3 className="mb-3 text-lg font-semibold">{title}</h3>
      {items.length === 0 ? <Empty>No entries yet.</Empty> : (
        <div className="cb-card overflow-x-auto">
          <table className="w-full" data-testid="recent-entries-table">
            <thead><tr><th className="cb-th">Ref</th><th className="cb-th">Project / Task</th><th className="cb-th">Work date</th>
              {showCost && <th className="cb-th text-right">Cost</th>}<th className="cb-th">Status</th><th className="cb-th" /></tr></thead>
            <tbody>
              {items.map((t) => (
                <tr key={t.id} className="cb-row">
                  <td className="cb-td num text-xs">{t.ref}</td>
                  <td className="cb-td">{t.project_number} / {t.task_number}</td>
                  <td className="cb-td num text-xs">{t.date}</td>
                  {showCost && <td className="cb-td num text-right">{usd(t.totals?.cost)}</td>}
                  <td className="cb-td">
                    <div className="flex flex-col items-start gap-1.5">
                      <CostStatusBadge status={t.status === "posted" ? "approved" : t.status} rejectionReason={t.rejection_reason} />
                      {["approved", "posted"].includes(t.status) && (t.oracle_status || t.status === "posted") && t.oracle_status !== "none" && <>
                        <CostStatusBadge status={t.oracle_status || "imported"} oracleDetails={t.oracle_error || t.erp_response} />
                        {t.oracle_progress?.total > 1 && <span className="text-xs text-muted-foreground">
                          {t.oracle_progress.imported} of {t.oracle_progress.total} cost lines available in Oracle
                        </span>}
                        {t.oracle_final_reference && <CopyReference value={t.oracle_final_reference} label="Oracle project cost reference" />}
                        {t.oracle_last_checked_at && <span className="text-xs text-muted-foreground">
                          Oracle status checked <ActivityTime value={t.oracle_last_checked_at} />
                        </span>}
                      </>}
                    </div>
                  </td>
                  <td className="cb-td text-right">
                    <button type="button" className="mr-3 text-xs text-warning hover:underline" onClick={() => setHistoryId(t.id)}
                      aria-label={`Approval history for ${t.ref}`} data-testid={`recent-history-${t.ref}`}>History</button>
                    {(t.weekly_entry_id || ["draft", "rejected"].includes(t.status)) && (
                      <button className="text-xs text-warning hover:underline disabled:opacity-50" disabled={disabled} onClick={() => onEdit(t)} data-testid={`recent-edit-btn-${t.ref}`}>
                        {t.weekly_entry_id ? "Open entry" : t.status === "rejected" ? "Fix & resubmit" : "Edit"}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Sheet open={!!history} onOpenChange={(open) => !open && setHistoryId(null)}>
        <SheetContent className="overflow-y-auto border-border bg-card sm:max-w-lg">
          <SheetHeader><SheetTitle>{history?.ref}</SheetTitle>
            <SheetDescription>{history?.project_number} / {history?.task_number} · Work date {history?.date}</SheetDescription>
          </SheetHeader>
          {history && <div className="mt-4"><EntryActivity entry={history} /></div>}
        </SheetContent>
      </Sheet>
    </div>
  );
}
