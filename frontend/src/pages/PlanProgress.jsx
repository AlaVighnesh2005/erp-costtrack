import { useCallback, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Empty, Field, PageHeader, StatusBadge } from "@/components/common";
import { LoadingPanel } from "@/components/LoadingState";
import SearchablePicker from "@/components/SearchablePicker";
import TransactionDetailSheet from "@/components/TransactionDetailSheet";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useApp } from "@/context/AppContext";
import { usePageData } from "@/hooks/usePageData";
import { usePendingAction } from "@/hooks/usePendingAction";
import { errMsg, num, today, usd, useApi } from "@/lib/api";

const crewLabels = { labor: "Labor", equipment: "Equipment" };

function difference(value, format, openPeriod) {
  if (value == null) return "—";
  if (!value) return "On plan";
  return <span className={value > 0 ? "font-semibold text-warning" : "text-muted-foreground"}>
    {format(Math.abs(value))} {value > 0 ? "over" : openPeriod ? "remaining" : "under"}
  </span>;
}

const cost = (amount) => amount == null ? "Unavailable" : usd(amount);
const totalCost = (rows, field) => rows.some((row) => row[field] == null) ? null
  : rows.reduce((total, row) => total + Math.round(row[field] * 100), 0) / 100;
const quantity = (value, unit) => `${num(value, 2)}${unit ? ` ${unit}` : ""}`;

function Comparison({ report, plan }) {
  const { rows, cost_baseline: baseline, baseline_saved_at: savedAt, personal_scope: personal } = report;
  const [drillDown, setDrillDown] = useState(null);
  const showCosts = !!baseline;
  const material = plan.kind === "material";
  const openPeriod = plan.end_date >= today();
  const plannedRows = rows.filter((row) => row.planned_qty != null);
  const plannedTotal = totalCost(plannedRows, "planned_cost");
  const actualTotal = totalCost(rows, "actual_cost");
  const bonusTotal = totalCost(rows, "bonus_cost");
  const totalDifference = rows.some((row) => row.review_entries) ? null : totalCost(plannedRows, "cost_difference");
  if (!rows.length) return <Empty>This plan has no resources to compare.</Empty>;
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">
        {personal ? "Your actuals show your submitted and approved entries. The plan covers the whole team. " : "Actuals include submitted and approved entries. "}
        {material ? "Material usage subtracts returns. Quantities are compared only when the recorded and planned units match."
          : "Planned hours repeat on every calendar day in the plan period. Select an entry count to see which work was included."}
      </p>
      {showCosts && <p className="text-sm text-muted-foreground">
        {baseline === "published"
          ? (savedAt ? `Estimate saved ${new Date(savedAt).toLocaleString()}. ` : "Estimate saved at publication. ")
          : "This older plan uses current rates for its estimate. "}
        Actual cost is what CostBridge recorded. {material ? "" : "Bonuses are shown separately and excluded from the variance. "}
        Oracle may calculate a different amount on import.
      </p>}
      {rows.some((row) => row.review_entries) && <p role="status" className="rounded-md border border-warning/30 bg-warning/5 p-3 text-sm text-warning">
        Some entries lack a clear plan match. Select Review entries to see the work excluded from this comparison.
      </p>}
      <div className="cb-card overflow-x-auto">
        <table className="w-full min-w-[38rem]" aria-label="Published plan compared with actuals">
          <thead><tr>
            <th scope="col" className="cb-th">{material ? "Item" : "Resource type"}</th>
            <th scope="col" className="cb-th text-right">Planned quantity</th>
            <th scope="col" className="cb-th text-right">{personal ? "Your actual quantity" : "Actual quantity"}</th>
            {!personal && <th scope="col" className="cb-th text-right">Quantity vs plan</th>}
            {showCosts && <>
              <th scope="col" className="cb-th text-right">Planned cost</th>
              <th scope="col" className="cb-th text-right">{personal ? "Your actual cost" : "Actual cost"}</th>
              {!personal && <th scope="col" className="cb-th text-right">Cost vs plan</th>}
            </>}
            <th scope="col" className="cb-th">Entries</th>
          </tr></thead>
          <tbody>{rows.map((row) => {
            const label = material ? row.key : crewLabels[row.key];
            const approved = row.approved_entries;
            return <tr className="cb-row" key={row.key}>
              <th scope="row" className="cb-td text-left font-semibold">
                {label}
                {row.description && <span className="block text-xs font-normal text-muted-foreground">{row.description}</span>}
              </th>
              <td className="cb-td num text-right">{row.planned_qty == null ? "—" : quantity(row.planned_qty, row.unit)}
                {material && row.planned_qty != null && !row.unit && <small className="block text-muted-foreground">Plan unit unavailable</small>}
              </td>
              <td className="cb-td num text-right">{material && row.actual_quantities.length
                ? row.actual_quantities.map(({ unit, quantity: qty }) => <div key={unit || ""}>{quantity(qty, unit || "(unit unavailable)")}</div>)
                : quantity(row.actual_qty, material ? null : row.unit)}</td>
              {!personal && <td className="cb-td num text-right">{row.review_entries ? "Needs review"
                : !row.entry_count ? "No entries yet"
                : row.qty_difference == null && material ? "Units unavailable or different"
                : difference(row.qty_difference, (value) => quantity(value, row.unit), openPeriod)}</td>}
              {showCosts && <>
                <td className="cb-td num text-right">{row.planned_qty == null ? "—" : cost(row.planned_cost)}</td>
                <td className="cb-td num text-right">{cost(row.actual_cost)}
                  {!!row.bonus_cost && <small className="block text-muted-foreground">Includes {cost(row.bonus_cost)} bonus</small>}
                </td>
                {!personal && <td className="cb-td num text-right">{row.entry_count ? difference(row.cost_difference, usd, openPeriod) : "—"}</td>}
              </>}
              <td className="cb-td">
                {!!row.entry_count && <>
                  <Button variant="link" className="h-auto p-0" onClick={() => setDrillDown({ key: row.key, label, review: false })}
                    aria-label={`View ${label} entries`}>{row.entry_count} {row.entry_count === 1 ? "entry" : "entries"}</Button>
                  <small className="block text-muted-foreground">{approved} approved · {row.entry_count - approved} pending</small>
                </>}
                {!!row.review_entries && <Button variant="link" className="block h-auto p-0 text-warning"
                  onClick={() => setDrillDown({ key: row.key, label, review: true })}
                  aria-label={`Review ${label} entries`}>Review {row.review_entries} {row.review_entries === 1 ? "entry" : "entries"}</Button>}
                {!row.entry_count && !row.review_entries && "—"}
              </td>
            </tr>;
          })}</tbody>
          {showCosts && rows.length > 1 && <tfoot className="border-t font-semibold"><tr>
            <th scope="row" colSpan={personal ? 3 : 4} className="cb-td text-left">Total cost</th>
            <td className="cb-td num text-right">{cost(plannedTotal)}</td>
            <td className="cb-td num text-right">{cost(actualTotal)}
              {!!bonusTotal && <small className="block text-muted-foreground">Includes {cost(bonusTotal)} bonus</small>}
            </td>
            {!personal && <td className="cb-td num text-right">{rows.some((row) => row.entry_count)
              ? difference(totalDifference, usd, openPeriod) : "—"}</td>}
            <td />
          </tr></tfoot>}
        </table>
      </div>
      {showCosts && (plannedTotal == null || actualTotal == null) && <p className="text-sm text-warning">
        Some costs are unavailable. A published estimate keeps the rates that were available when it was saved.
      </p>}
      {drillDown && <PlanEntries key={JSON.stringify(drillDown)} planId={plan.id} selection={drillDown}
        material={material} showCosts={showCosts} onClose={() => setDrillDown(null)} />}
    </div>
  );
}

function PlanEntries({ planId, selection, showCosts, material, onClose }) {
  const api = useApi();
  const [offset, setOffset] = useState(0);
  const [entry, setEntry] = useState(null);
  const { pending, run } = usePendingAction();
  const { key, label, review } = selection;
  const read = useCallback(async (signal) => (await api.get(`/reports/published-plans/${encodeURIComponent(planId)}/entries`, {
    params: { group: key, needs_review: review, offset }, signal,
  })).data, [api, key, offset, planId, review]);
  const { data, error, reload } = usePageData(read);
  const openEntry = (id) => run(id, async () => {
    try {
      setEntry((await api.get(`/transactions/${encodeURIComponent(id)}`)).data);
    } catch (err) {
      toast.error(errMsg(err));
    }
  });
  return <Sheet open onOpenChange={(open) => !open && onClose()}>
    <SheetContent side="right" className="w-full space-y-4 overflow-y-auto sm:max-w-xl">
      <SheetHeader>
        <SheetTitle>{label} · {review ? "Needs review" : "Counted entries"}</SheetTitle>
        <SheetDescription>{review ? "Check the published plans for these work dates with the project planner."
          : "Select an entry reference to view the recorded work."}</SheetDescription>
      </SheetHeader>
      {!data ? <LoadingPanel message="Loading entries…" error={error} onRetry={reload} />
        : !data.entries.length ? <Empty>No entries on this page.</Empty>
        : <ul className="divide-y divide-border">{data.entries.map((row) => <li key={row.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 text-sm">
          <Button size="sm" variant="link" className="h-auto p-0" disabled={!!pending} onClick={() => openEntry(row.id)}>{row.ref}</Button>
          <span>{row.date}</span>
          <StatusBadge status={row.status} />
        </li>)}</ul>}
      {(offset > 0 || data?.has_more) && <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset((page) => page - 25)}>Previous</Button>
        <Button size="sm" variant="outline" disabled={!data?.has_more} onClick={() => setOffset((page) => page + 25)}>Next</Button>
      </div>}
      <TransactionDetailSheet entry={entry} onClose={() => setEntry(null)} showCosts={showCosts} itemNumber={material ? key : undefined} />
    </SheetContent>
  </Sheet>;
}

export default function PlanProgress({ search, setSearch }) {
  const api = useApi();
  const { master, workDefault } = useApp();
  const project = search.get("project_number") ?? (master.projects.some((p) => p.number === workDefault?.project_number) ? workDefault.project_number : "");
  const requestedPlan = search.get("plan_id");
  const readPlans = useCallback(async (signal) => project ? (await api.get("/reports/published-plans", {
    params: { project_number: project }, signal,
  })).data : [], [api, project]);
  const { data: plans, error: plansError, reload: reloadPlans } = usePageData(readPlans);
  const plan = plans?.find((item) => item.id === requestedPlan) || (!requestedPlan && plans?.length === 1 ? plans[0] : null);
  const planId = plan?.id;
  const readProgress = useCallback(async (signal) => planId ? (await api.get(
    `/reports/published-plans/${encodeURIComponent(planId)}/progress`, { signal },
  )).data : null, [api, planId]);
  const { data: report, error: reportError, reload: reloadProgress } = usePageData(readProgress);

  const select = (projectNumber, id) => setSearch((current) => {
    const next = new URLSearchParams(current);
    next.set("project_number", projectNumber);
    if (id) next.set("plan_id", id);
    else next.delete("plan_id");
    return next;
  }, { replace: true });

  return (
    <div>
      <PageHeader eyebrow="Reports" title="Plan vs actual" desc="Compare a published plan with the hours, materials, and costs recorded against it." />
      <div className="cb-card mb-5 grid items-end gap-4 p-4 md:grid-cols-[1fr_2fr_auto]">
        <Field label="Project"><SearchablePicker ariaLabel="Project" placeholder="Select a project" value={project}
          onChange={(value) => select(value)} options={master.projects.map((p) => ({ value: p.number, label: `${p.number} · ${p.name}` }))} /></Field>
        <Field label="Published plan"><SearchablePicker ariaLabel="Published plan" placeholder="Select a published plan" value={planId || ""}
          disabled={!plans?.length} onChange={(value) => select(project, value)} options={(plans || []).map((p) => ({ value: p.id,
            label: [
              `${p.task_number} · ${p.task_name}`, p.kind === "material" ? "Material" : p.crew_name || "Crew", p.shift,
              `${p.start_date} to ${p.end_date}`,
              p.kind === "material" && `Plan ${p.id.slice(0, 8)}`,
            ].filter(Boolean).join(" · "),
          }))} /></Field>
        <Button variant="outline" disabled={!report} onClick={reloadProgress}>Refresh actuals</Button>
      </div>
      {!project ? <Empty>Select a project to find its published plans.</Empty>
        : !plans ? <LoadingPanel message="Loading published plans…" error={plansError} onRetry={reloadPlans} />
        : !plans.length ? <Empty>This project has no published plans available to you.</Empty>
        : !plan ? <Empty>{requestedPlan ? "This plan is unavailable. Choose another published plan." : "Choose a published plan to see actuals."}</Empty>
        : !report ? <LoadingPanel message="Loading actuals…" error={reportError} onRetry={reloadProgress} />
        : <Comparison key={planId} report={report} plan={plan} />}
    </div>
  );
}
