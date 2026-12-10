import { ActivityTime } from "@/components/ActivityHistory";
import { ROLE_LABEL } from "@/lib/api";

export const APPROVAL_STEPS = {
  submit: "Submitted", resubmit: "Resubmitted", pending_step1: "Step 1 · Project Manager",
  pending_special: "Special approval", pending_step2: "Step 2 · Cost Controller",
};

export default function EntryActivity({ entry }) {
  const dates = [
    ["Created", entry.created_at, entry.created_by],
    ["Last submitted", entry.submitted_at, entry.submitted_by],
    ["Final approval", entry.approved_at],
    ["Posting recorded in CostBridge", entry.posted_at],
  ];
  return <section className="space-y-3" data-testid="entry-activity">
    <div className="cb-eyebrow">Approval history</div>
    {dates.some(([, date]) => date) && <dl className="grid gap-2 rounded-md border border-border p-3 text-xs sm:grid-cols-2">
      {dates.filter(([, date]) => date).map(([label, date, by]) => <div key={label}>
        <dt className="text-muted-foreground">{label}</dt>
        <dd className="mt-1"><ActivityTime value={date} />{by && ` · ${by}`}</dd>
      </div>)}
    </dl>}
    {entry.approvals?.length ? <ol className="space-y-2 border-l border-border pl-4">
      {entry.approvals.map((event, index) => <li key={index} className="text-sm">
        <span className={event.decision === "rejected" ? "text-destructive" : ["approved", "auto-approved"].includes(event.decision) ? "text-success" : ""}>
          {APPROVAL_STEPS[event.step] || event.step}{event.decision !== "submitted" && ` · ${event.decision}`}
        </span>
        <div className="text-xs text-muted-foreground">
          <ActivityTime value={event.at} />{event.by && ` · ${event.by}`}{event.role && ` (${ROLE_LABEL[event.role] || event.role})`}
        </div>
        {event.comment && <p className="text-xs text-muted-foreground">{event.comment}</p>}
      </li>)}
    </ol> : <p className="text-sm text-muted-foreground">No decisions yet.</p>}
  </section>;
}
