import { useCallback, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, Download } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Empty, PageHeader, StatusBadge } from "@/components/common";
import CostStatusBadge from "@/components/CostStatusBadge";
import { APPROVAL_STEPS } from "@/components/EntryActivity";
import { LoadingPanel } from "@/components/LoadingState";
import TransactionDetailSheet from "@/components/TransactionDetailSheet";
import { useApp } from "@/context/AppContext";
import { usePageData } from "@/hooks/usePageData";
import { usePendingAction } from "@/hooks/usePendingAction";
import { errMsg, num, usd, useApi } from "@/lib/api";

const PAGE_SIZE = 50;
const TITLES = { active: "Recorded entries", approved: "Approved entries", pending: "Pending approval" };
const QUANTITY_TYPES = { labor: "Labor hours", equipment: "Equipment hours", material: "Material" };

function entryQuantity(row) {
  return String(row.uom || "").toLowerCase() === "mixed"
    ? "Multiple units"
    : [num(row.qty, 2), row.uom].filter(Boolean).join(" ");
}

function exportPage(rows, showCosts, itemNumber) {
  const columns = ["Reference", "Type", "Project number", "Project name", "Task number", "Task name",
    "Work date", "Submitted by", "Status", ...(itemNumber ? ["Item"] : []), "Quantity", "Unit",
    ...(showCosts ? ["CostBridge cost (USD)"] : [])];
  const values = rows.map((row) => [
    row.ref, row.type, row.project_number, row.project_name, row.task_number, row.task_name, row.date,
    row.submitted_by, row.status, ...(itemNumber ? [itemNumber] : []),
    String(row.uom || "").toLowerCase() === "mixed" ? "" : row.qty, row.uom, ...(showCosts ? [row.cost] : []),
  ]);
  const csv = [columns, ...values].map((row) => row.map((value) => {
    const cell = typeof value === "string" && /^[\s]*[=+\-@]/.test(value) ? "'" + value : String(value ?? "");
    return '"' + cell.replace(/"/g, '""') + '"';
  }).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "costbridge-dashboard-entries.csv";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function DashboardEntries({ search }) {
  const api = useApi();
  const { can, master, me } = useApp();
  const showCosts = me.role !== "foreman";
  const ownEntries = me.role === "foreman" || me.role === "store_manager";
  const statusGroup = search.get("status_group");
  const project = search.get("project_number");
  const task = search.get("task_number");
  const type = search.get("type");
  const item = search.get("item_number");
  const pendingApproval = statusGroup === "pending";
  const showDelivery = statusGroup === "approved";
  const [approvalFilter, setApprovalFilter] = useState("all");
  const [offset, setOffset] = useState(0);
  const [entry, setEntry] = useState(null);
  const { pending: opening, run } = usePendingAction();

  const load = useCallback(async (signal) => {
    const params = { status_group: statusGroup, offset, limit: PAGE_SIZE };
    if (project) params.project_number = project;
    if (task) params.task_number = task;
    if (type) params.type = type;
    if (item) params.item_number = item;
    if (approvalFilter === "mine") params.actionable_only = true;
    if (approvalFilter === "flagged") params.flagged_only = true;
    return (await api.get("/dashboard/entries", { params, signal })).data;
  }, [api, statusGroup, project, task, type, item, approvalFilter, offset]);
  const { data, error, reload } = usePageData(load);

  const back = new URLSearchParams({ project_number: search.get("dashboard_project") || "" });
  if (search.get("budget_status") === "over") back.set("budget_status", "over");
  const selectedProjectName = master.projects.find((row) => row.number === project)?.name || data?.rows[0]?.project_name;
  const scope = [
    project ? [project, selectedProjectName].filter(Boolean).join(" · ") : "All projects",
    task && `Task ${task}`, type && QUANTITY_TYPES[type], item && `Item ${item}`,
  ].filter(Boolean);
  const total = data?.summary.total ?? 0;
  const end = offset + (data?.rows.length ?? 0);

  const openEntry = (row) => run(row.id, async () => {
    try {
      setEntry((await api.get(`/transactions/${encodeURIComponent(row.id)}`)).data);
    } catch (readError) {
      toast.error(errMsg(readError));
    }
  });

  return (
    <div data-testid="dashboard-entries">
      <PageHeader eyebrow="Dashboard" title={task ? "Budget entries" : TITLES[statusGroup]} desc={scope.join(" / ")}
        actions={<div className="flex flex-wrap gap-2">
          <Button asChild variant="outline">
            <Link to={`/?${back}`}><ArrowLeft className="mr-1.5 h-4 w-4" />Back to Dashboard</Link>
          </Button>
          <Button variant="outline" disabled={!data?.rows.length} onClick={() => exportPage(data.rows, showCosts, item)}>
            <Download className="mr-1.5 h-4 w-4" />Export this page
          </Button>
        </div>} />

      {ownEntries && <p className="mb-3 text-sm text-muted-foreground">
        {task ? "These are your entries. The Dashboard budget includes all entries for this task." : "Showing your entries."}
      </p>}
      {item && <p className="mb-3 text-sm text-muted-foreground">Quantities show net use after returns for this item.</p>}
      {pendingApproval && <div className="mb-4 flex flex-wrap gap-2" role="group" aria-label="Pending entries">
        {[["all", "All pending"], ...(can("approvals") ? [["mine", "Needs my approval"]] : []), ["flagged", "Special approval flagged"]]
          .map(([value, label]) => <Button key={value} size="sm" variant={value === approvalFilter ? "secondary" : "outline"}
            aria-pressed={value === approvalFilter} disabled={!!opening} onClick={() => { setApprovalFilter(value); setOffset(0); }}>
              {label}
            </Button>)}
        {can("approvals") && <Button asChild size="sm" variant="ghost"><Link to="/approvals">Open Approvals</Link></Button>}
      </div>}

      {!data ? <LoadingPanel message="Loading entries…" error={error} onRetry={reload} /> : (
        <div className="space-y-3">
          <p className="text-sm font-semibold" aria-live="polite" data-testid="dashboard-entry-total">
            {num(total, 0)} {total === 1 ? "entry" : "entries"}
            {item && data.summary.total_qty != null && ` · ${num(data.summary.total_qty, 2)} ${data.summary.uom} net`}
            {showCosts && data.summary.total_cost != null && ` · ${usd(data.summary.total_cost)} CostBridge cost`}
          </p>
          {!data.rows.length ? <Empty>No entries match this view.</Empty> : (
            <div className="cb-card overflow-x-auto">
              <table className="w-full min-w-[690px]" aria-label="Dashboard entries">
                <thead><tr>
                  <th className="cb-th">Reference / Type</th><th className="cb-th">Project / Task</th>
                  <th className="cb-th">Work date</th><th className="cb-th">Submitted by</th>
                  <th className="cb-th text-right">{item ? "Net quantity" : "Quantity"}</th>
                  {showCosts && <th className="cb-th text-right">{item ? "Item cost" : "CostBridge cost"}</th>}
                  <th className="cb-th">Approval</th>
                  {showDelivery && <th className="cb-th">Oracle delivery</th>}
                </tr></thead>
                <tbody>{data.rows.map((row) => <tr key={row.id} className="cb-row">
                  <td className="cb-td">
                    <button type="button" onClick={() => openEntry(row)} disabled={!!opening} aria-label={`View ${row.ref}`}
                      className="num text-sm font-semibold text-link underline-offset-4 hover:underline">
                      {opening === row.id ? "Opening…" : row.ref}
                    </button>
                    <div className="text-xs capitalize text-muted-foreground">{row.type}</div>
                  </td>
                  <td className="cb-td">
                    <div>{[row.project_number, row.project_name].filter(Boolean).join(" · ")}</div>
                    <div className="text-xs text-muted-foreground">{[row.task_number, row.task_name].filter(Boolean).join(" · ")}</div>
                  </td>
                  <td className="cb-td whitespace-nowrap text-sm">{row.date}</td>
                  <td className="cb-td text-sm">{row.submitted_by || "—"}</td>
                  <td className="cb-td num whitespace-nowrap text-right">{entryQuantity(row)}</td>
                  {showCosts && <td className="cb-td num text-right">{row.cost == null ? "—" : usd(row.cost)}</td>}
                  <td className="cb-td">
                    <StatusBadge status={row.status}
                      label={APPROVAL_STEPS[row.status] || (showDelivery ? "Approved in CostBridge" : undefined)} />
                    {pendingApproval && row.flagged && row.status !== "pending_special" &&
                      <div className="mt-1 text-xs text-warning">Special approval flag</div>}
                  </td>
                  {showDelivery && <td className="cb-td">
                    {row.oracle_status && row.oracle_status !== "none" ? <CostStatusBadge status={row.oracle_status} />
                      : <span className="text-sm text-muted-foreground">No Oracle cost lines</span>}
                  </td>}
                </tr>)}</tbody>
              </table>
            </div>
          )}
          {(offset > 0 || end < total) && <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm text-muted-foreground">
              {data.rows.length ? `Showing ${num(offset + 1, 0)}–${num(end, 0)} of ${num(total, 0)}` : "No entries on this page"}
            </span>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" disabled={!offset || !!opening} onClick={() => setOffset(offset - PAGE_SIZE)}>Previous</Button>
              <Button size="sm" variant="outline" disabled={end >= total || !!opening} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
            </div>
          </div>}
        </div>
      )}
      <TransactionDetailSheet entry={entry} onClose={() => setEntry(null)} showCosts={showCosts} itemNumber={item} />
    </div>
  );
}
