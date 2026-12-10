import { useEffect, useState } from "react";
import { ArrowRight, ClipboardList } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { useApp } from "@/context/AppContext";
import { Button } from "@/components/ui/button";
import CostStatusBadge from "@/components/CostStatusBadge";
import WorkDefaults from "@/components/WorkDefaults";
import { PageHeader } from "@/components/common";
import { errMsg, useApi } from "@/lib/api";
import { recentProject } from "@/lib/recentProject";
import { selectionLink } from "@/lib/workSelection";

const AREA = { labor: "Labor Entry", equipment: "Equipment Entry", material: "Material Entry", planning: "Planning" };

export function MyWorkButton() {
  const navigate = useNavigate();
  return <Button variant="ghost" size="sm" className="cb-header-action" aria-label="My work"
    onClick={() => navigate("/my-work")}>
    <ClipboardList className="h-4 w-4 sm:mr-2" aria-hidden="true" /><span className="hidden sm:inline">My work</span>
  </Button>;
}

function WorkDetails({ entry }) {
  const activity = entry.last_activity_at ? new Date(entry.last_activity_at) : null;
  return <div className="mt-1 space-y-0.5 text-sm text-muted-foreground">
    <p>{entry.project_number}{entry.project_name ? ` · ${entry.project_name}` : ""}</p>
    {entry.task_number && <p>{entry.task_number}{entry.task_name ? ` · ${entry.task_name}` : ""}
      {entry.crew_name ? ` · ${entry.crew_name}` : ""}</p>}
    {entry.date && <p>Work date {entry.date}</p>}
    {activity && Number.isFinite(activity.getTime()) && <p>Last activity <time dateTime={entry.last_activity_at}>
      {activity.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
    </time></p>}
  </div>;
}

export default function MyWork() {
  const api = useApi();
  const { me, master, can } = useApp();
  const [state, setState] = useState(null);
  const [retry, setRetry] = useState(0);
  const recent = recentProject(me?.user_id);
  useEffect(() => {
    const controller = new AbortController();
    api.get("/my-work", { signal: controller.signal })
      .then(({ data }) => { if (!controller.signal.aborted) setState({ data }); })
      .catch((error) => { if (!controller.signal.aborted) setState({ error: errMsg(error) }); });
    return () => controller.abort();
  }, [api, retry]);
  const data = state?.data;
  const drafts = (data?.drafts || []).filter((entry) => can(entry.type));
  const projectName = recent?.project_name || master?.projects?.find((p) => p.number === recent?.number)?.name;
  const previous = recent && { ...recent, project_number: recent.number, project_name: projectName };
  return <>
    <PageHeader title="My work" desc="Set up your work dates, resume an entry, or check what needs attention." />
    <WorkDefaults plannedProjects={data?.planned_projects} />
      <div className="mt-5 space-y-5">
        {recent && can(recent.area) && <section aria-label="Continue a project">
          <Link className="cb-card flex items-center justify-between gap-3 p-4 hover:bg-muted"
            to={selectionLink("/" + recent.area, previous, recent.kind ? { kind: recent.kind } : {})}>
            <div><strong className="block text-sm">Continue in {AREA[recent.area]}</strong>
              <WorkDetails entry={previous} /></div>
            <ArrowRight className="h-4 w-4 text-primary" />
          </Link>
        </section>}
        {!state && <p role="status" className="text-sm text-muted-foreground">Loading your work…</p>}
        {state?.error && <p role="alert" className="text-sm text-destructive">{state.error} <button type="button" className="underline"
          onClick={() => { setState(null); setRetry((n) => n + 1); }}>Retry</button></p>}
        {data && <>
          <section className="space-y-2"><h3 className="text-sm font-semibold">Continue an entry</h3>
            {!drafts.length && <p className="text-sm text-muted-foreground">You have no drafts or returned entries.</p>}
            {drafts.map((entry) => <Link key={entry.id} className="cb-card block p-3 text-sm hover:bg-muted"
              to={"/" + entry.type + "?" + (entry.weekly_entry_id
                ? "resume_week=" + encodeURIComponent(entry.weekly_entry_id)
                : "resume_entry=" + encodeURIComponent(entry.id))}>
              <span className="flex items-center justify-between gap-2"><strong>{entry.ref}</strong>
                <span className="text-xs text-muted-foreground">{entry.status === "rejected" ? "Returned" : "Draft"}</span></span>
              <span className="text-xs text-muted-foreground">{AREA[entry.type]}</span>
              <WorkDetails entry={entry} />
            </Link>)}
          </section>
          {data.recent.length > 0 && <section className="space-y-2"><h3 className="text-sm font-semibold">Recently submitted</h3>
            {data.recent.map((entry) => <div key={entry.id} className="cb-card space-y-2 p-3">
              <p className="text-sm font-semibold">{entry.ref}</p>
              <WorkDetails entry={entry} />
              <CostStatusBadge status={entry.oracle_status !== "none" ? entry.oracle_status : entry.status} compact />
            </div>)}
          </section>}
          {((data.approvals !== null && can("approvals")) || (data.oracle_attention !== null && can("erp"))) &&
            <section className="space-y-2"><h3 className="text-sm font-semibold">Needs attention</h3>
              {data.approvals !== null && can("approvals") && <Link className="block text-sm text-primary hover:underline" to="/approvals">
                Approvals waiting · {data.approvals}</Link>}
              {data.oracle_attention !== null && can("erp") && <Link className="block text-sm text-primary hover:underline" to="/erp?status=error">
                Oracle costs to check · {data.oracle_attention}</Link>}
            </section>}
        </>}
      </div>
  </>;
}
