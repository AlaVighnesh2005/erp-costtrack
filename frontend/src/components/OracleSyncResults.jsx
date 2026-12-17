import { useCallback, useState } from "react";
import { Link } from "react-router-dom";
import { ActivityTime } from "@/components/ActivityHistory";
import { Empty, StatusBadge } from "@/components/common";
import { LoadingPanel } from "@/components/LoadingState";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { usePageData } from "@/hooks/usePageData";

export const PULL_ENTITIES = [["projects", "Projects"], ["tasks", "Tasks / WBS"], ["employees", "Workers (HCM)"],
  ["project_team_members", "Project Teams (PPM)"], ["items", "Item costs"], ["budgets", "Budget versions"]];
export const PULL_LABELS = Object.fromEntries(PULL_ENTITIES);
const masterLists = { projects: "projects", tasks: "tasks", employees: "employees", items: "items" };

export function LatestOracleSync({ batches, loading, error, onRetry, onOpen }) {
  return <section className="cb-card mb-6 p-5" aria-labelledby="oracle-sync-results">
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <h2 id="oracle-sync-results" className="font-semibold">Latest Oracle sync results</h2>
      <a href="#erp-batch-history" className="text-sm text-info underline">View batch history</a>
    </div>
    {loading ? <LoadingPanel message="Loading sync results…" error={error} onRetry={onRetry} /> :
      <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {PULL_ENTITIES.map(([entity, label]) => {
          const batch = batches.find((row) => row.direction === "pull" && row.entity === entity);
          const finished = batch?.status === "success";
          return <li key={entity} className="flex flex-col items-start gap-1 rounded-md border border-border p-3">
            <div className="flex w-full flex-wrap items-center justify-between gap-1">
              <h3 className="text-sm font-semibold">{label}</h3>
              {batch && <StatusBadge status={batch.status} />}
            </div>
            <p className="text-sm text-muted-foreground">
              {batch ? <>{finished ? `${(batch.count ?? 0).toLocaleString()} records saved · ` : ""}
                <ActivityTime value={batch.finished_at || batch.started_at} /></> : "No recent sync"}
            </p>
            {batch?.error && <p className={`text-sm ${finished ? "text-warning" : "text-destructive"}`}>{batch.error}</p>}
            {finished && <Button type="button" size="sm" variant="outline" className="mt-1"
              aria-label={`View synced records for ${label}`} onClick={() => onOpen(batch)}>View synced records</Button>}
          </li>;
        })}
      </ul>}
  </section>;
}

function SyncedRecords({ api, batch }) {
  const [page, setPage] = useState(1);
  const read = useCallback(async (signal) => {
    const { data } = await api.get(`/erp/batches/${encodeURIComponent(batch.id)}/synced-records`, { params: { page }, signal });
    return data;
  }, [api, batch.id, page]);
  const { data, error, reload } = usePageData(read);
  const list = masterLists[batch.entity];
  return <>
    <p className="text-sm text-muted-foreground">Finished <ActivityTime value={batch.finished_at} />{batch.by && ` · ${batch.by}`}</p>
    {batch.error && <p className="text-sm text-warning">{batch.error}</p>}
    {!data ? <LoadingPanel message="Loading synced records…" error={error} onRetry={reload} /> :
      data.records === null ? <Empty>Record details were not captured for this older pull.</Empty> :
      !data.records.length ? <Empty>This pull saved no records.</Empty> : <>
        <div className="max-h-[50vh] overflow-auto rounded-md border border-border">
          <table className="w-full" data-testid="erp-pull-records-table">
            <thead><tr>{data.columns.map(([key, label]) => <th key={key} scope="col" className="cb-th">{label}</th>)}</tr></thead>
            <tbody>{data.records.map((record, index) => <tr key={index} className="cb-row">
              {data.columns.map(([key]) => <td key={key} className="cb-td text-sm">
                {typeof record[key] === "boolean" ? (record[key] ? "Yes" : "No") : (record[key] ?? "—")}
              </td>)}
            </tr>)}</tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <span>{((page - 1) * data.page_size + 1).toLocaleString()}–{Math.min(page * data.page_size, data.total).toLocaleString()} of {data.total.toLocaleString()} records</span>
          {data.total > data.page_size && <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</Button>
            <Button size="sm" variant="outline" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>Next</Button>
          </div>}
        </div>
      </>}
    {list && <Link to={`/master/${list}?source=erp`} className="justify-self-start text-sm text-info underline">Open current records in Master Data</Link>}
  </>;
}

export function OracleSyncResultDialog({ api, batch, onClose }) {
  return <Dialog open={!!batch} onOpenChange={(open) => { if (!open) onClose(); }}>
    <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] overflow-y-auto sm:max-w-4xl">
      <DialogHeader>
        <DialogTitle>{PULL_LABELS[batch?.entity]} · Sync results</DialogTitle>
        <DialogDescription>Records saved by this pull, including updates to existing Oracle records.</DialogDescription>
      </DialogHeader>
      {batch && <SyncedRecords key={batch.id} api={api} batch={batch} />}
    </DialogContent>
  </Dialog>;
}
