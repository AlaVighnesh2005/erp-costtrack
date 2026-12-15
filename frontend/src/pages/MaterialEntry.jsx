import { useEffect, useMemo, useRef, useState } from "react";
import { Plus, Trash2, Wand2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useApp } from "@/context/AppContext";
import { useEntry } from "@/hooks/useEntry";
import { entryScopeKey, planLoadKey, useEntryContext } from "@/hooks/useEntryContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import EntryDataStatus, { ShiftPlanField } from "@/components/EntryDataStatus";
import EntryCrewField from "@/components/EntryCrewField";
import { useRememberWork } from "@/lib/recentProject";
import { workScopeReady } from "@/lib/workSelection";
import AutoSendSettings from "@/components/AutoSendSettings";
import ReplacePlanRowsDialog from "@/components/ReplacePlanRowsDialog";
import { errMsg, num, usd } from "@/lib/api";
import { DataList, Field, PageHeader, Pick, ProjectTaskFields, StatusBadge, Sel } from "@/components/common";
import ValidationPanel from "@/components/ValidationPanel";
import RecentEntries from "@/components/RecentEntries";
import { EntryWithPeriods } from "./WeeklyEntry";

const QtyInput = ({ value, onChange, testid, disabled }) => (
  <input type="number" disabled={disabled} min="0" step="any" className="cb-input num w-24 text-right" data-testid={testid} value={value ?? ""}
    onChange={(ev) => onChange(ev.target.value === "" ? null : Number(ev.target.value))} />
);
const planRowsSignature = (rows) => JSON.stringify(rows.map((row) => [
  row.item_number, Number(row.qty_issued || 0), Number(row.qty_returned || 0), Number(row.qty_wasted || 0), row.reason_code || "",
]));

export default function MaterialEntry() {
  return <EntryWithPeriods type="material" Daily={MaterialDay} />;
}

function MaterialDay({ catalog, periodField, openWeek, openingWeek, visible, initialSelection, initialEntry }) {
  const { master, me } = useApp();
  const showRates = me.role !== "foreman";
  const e = useEntry("material", initialSelection, initialEntry, visible);
  const { setValidationReady, setContextToken } = e;
  const dateScope = entryScopeKey(e.header);
  const [planChoices, setPlanChoices] = useState({});
  const chosenPlan = planChoices[dateScope] ?? e.planId ??
    (initialSelection && entryScopeKey(initialSelection) === dateScope ? initialSelection.plan_id : null);
  const context = useEntryContext("material", { ...e.header, plan_id: chosenPlan }, visible);
  const scoped = workScopeReady(e.header);
  useRememberWork(me.user_id, "material", { ...e.header, period: "day" }, context, visible);
  const scope = JSON.stringify([dateScope, chosenPlan || context.plan?.id]), currentScope = useRef(scope);
  currentScope.current = visible ? scope : null;
  const items = context.resources;
  const reasons = (context.reason_codes || master.reason_codes).filter((r) => r.resource_type === "material");
  const [loadedPlan, setLoadedPlan] = useState(null);
  const [replaceScope, setReplaceScope] = useState(null);
  const planRows = useRef(null);
  const { pending: loadingPlan, run: runPlanLoad } = usePendingAction();
  const planLoaded = !!loadedPlan && e.mode === "plan" && e.lines.length > 0 && loadedPlan === planLoadKey(scope, context.plan);
  const working = !!loadingPlan || e.busy || openingWeek;
  const locked = working || (!!e.editing && !["draft", "rejected"].includes(e.editing.status));
  const itemOptions = useMemo(() => items.map((x) => ({ value: x.number, label: `${x.number} - ${x.description}` })), [items]);
  const selectionKey = `${e.header.project_number}/${e.header.task_number}`;
  useEffect(() => {
    if (e.editing && e.editing.project_number === e.header.project_number && e.editing.task_number === e.header.task_number) return;
    e.setLines([]); e.setMode("manual"); e.setPlanId(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionKey]);
  const canSave = scoped && context.available && !catalog.error && e.lines.every((line) => items.some((item) => item.number === line.item_number));
  useEffect(() => { setValidationReady(canSave); }, [setValidationReady, canSave]);
  useEffect(() => { setContextToken(context.context_token || null); }, [setContextToken, context.context_token]);

  const qtyOverrun = e.lines.some((ln) => {
    const issued = Number(ln.qty_issued || 0);
    const wasted = Number(ln.qty_wasted || 0);
    const returned = Number(ln.qty_returned || 0);
    return (wasted + returned) > issued;
  });

  const hasWastageVariance = !!e.preview?.validation?.special?.required
    && e.lines.some((ln) => Number(ln.qty_wasted || 0) > 0);
  const hasReturn = e.lines.some((line) => Number(line.qty_returned) > 0);
  const returnOnly = hasReturn && e.lines.every((line) => Number(line.qty_issued || 0) === Number(line.qty_returned || 0));
  const needsMapping = context.integration?.required && e.lines.some((line) =>
    Number(line.qty_issued || 0) > Number(line.qty_returned || 0) && (!context.integration.route_ready ||
      !items.find((item) => item.number === line.item_number)?.oracle_mapping_ready));

  const ledgerSplit = useMemo(() => {
    let projectCharge = 0;
    let rtsCredit = 0;
    let pricePending = false, returnPricePending = false;
    e.lines.forEach((ln) => {
      const it = items.find((x) => x.number === ln.item_number);
      const unit = Number(it?.unit_cost || 0);
      const issued = Number(ln.qty_issued || 0);
      const returned = Number(ln.qty_returned || 0);
      const netChargeQty = Math.max(issued - returned, 0);
      pricePending ||= netChargeQty > 0 && it?.unit_cost == null;
      returnPricePending ||= returned > 0 && it?.unit_cost == null;
      projectCharge += netChargeQty * unit;
      rtsCredit += returned * unit;
    });
    return { projectCharge: pricePending ? null : projectCharge, rtsCredit: returnPricePending ? null : rtsCredit };
  }, [e.lines, items]);

  const loadPlan = () => runPlanLoad("load", async () => {
    if (planLoaded) return;
    const h = e.header;
    if (!h.project_number || !h.task_number || !h.date) return toast.error("Select project, task and date first");
    try {
      const fresh = await context.refresh();
      if (currentScope.current !== scope || !fresh?.ready || !fresh.plan) return;
      const { data } = await e.api.get("/plans/material-autofill", { params: {
        project_number: h.project_number, task_number: h.task_number, date: h.date, plan_id: fresh.plan.id,
      } });
      if (currentScope.current !== scope) return;
      if (!data.plan || data.lines.length === 0) {
        e.setMode("manual"); e.setPlanId(null);
        return toast.info("No published material plan covers this task and date - add items manually");
      }
      const allowed = new Set(fresh.resources.map((item) => item.number));
      const valid = data.lines.filter((line) => allowed.has(line.item_number));
      if (!valid.length) return toast.info("The plan has no items available for this work date.");
      e.setMode("plan"); e.setPlanId(data.plan.id); e.setLines(valid);
      planRows.current = { scope, signature: planRowsSignature(valid) };
      setLoadedPlan(planLoadKey(scope, data.plan));
      toast.success(`Loaded ${valid.length} ${valid.length === 1 ? "item" : "items"} from plan.`);
      if (valid.some((line) => line.plan_review)) toast.info("Some planned quantities need review. Enter the actual amounts issued.");
    } catch (err) { if (currentScope.current === scope) toast.error(errMsg(err)); }
  });
  const requestPlan = () => {
    if (e.lines.length && (planRows.current?.scope !== scope || planRows.current.signature !== planRowsSignature(e.lines))) {
      setReplaceScope(scope);
    } else {
      loadPlan();
    }
  };

  return (
    <div>
      <PageHeader eyebrow="Capture / Material" title="Material Issue Entry"
        desc="Log material issued from the project store. Returned quantity creates a local Return-to-Store record. Wastage remains part of project consumption and follows the configured approval rules."
        actions={e.editing && <Button variant="outline" disabled={working} onClick={e.reset} data-testid="entry-new-btn">New entry</Button>} />
      {e.editing && (
        <div className="mb-4 rounded-md border border-amber-500/30 bg-amber-500/5 px-4 py-2 text-sm" data-testid="editing-banner">
          Editing <span className="num">{e.editing.ref}</span>
          {e.editing.status === "rejected" && <> - rejected: <span className="text-destructive">{e.editing.rejection_reason}</span></>}
        </div>
      )}
      <div className="cb-card mb-6 grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 cb-rise">
        <ProjectTaskFields testid="material-entry" value={e.header} projects={catalog.projects} tasks={context.task_options || context.tasks} loading={context.loading && !context.task_options?.length} projectLoading={catalog.loading} disabled={locked || catalog.loading}
          onChange={(p) => e.setHeader((h) => ({ ...h, ...p, ...(p.project_number !== undefined ? { crew_id: "" } : {}) }))} />
        <EntryCrewField testid="material-entry-crew-select" disabled={locked} context={context} header={e.header}
          onChange={(crew_id) => e.setHeader((h) => ({ ...h, crew_id }))} />
        {periodField?.(e.header, working)}
        <Field label="Issue date">
          <input type="date" disabled={locked || !scoped} className="cb-input" data-testid="material-entry-date-input" value={e.header.date} onChange={(ev) => {
            e.setHeader((h) => ({ ...h, date: ev.target.value }));
            e.setPlanId(null);
            e.setMode("manual");
            e.setLines((lines) => lines.map((line) => ({ ...line, plan_line: false, planned_qty: null,
              used_qty: null, plan_review: false })));
          }} />
        </Field>
        <Field label="Notes">
          <input disabled={locked} className="cb-input" data-testid="material-entry-notes-input" value={e.header.notes} placeholder="Store / issue slip ref"
            onChange={(ev) => e.setHeader((h) => ({ ...h, notes: ev.target.value }))} />
        </Field>
        <div className="flex items-end">
          <Button onClick={requestPlan} disabled={locked || !scoped || planLoaded || !context.available || !context.plan}
            aria-busy={!!loadingPlan} variant="secondary" className="w-full" data-testid="material-load-plan-btn">
            <Wand2 className="mr-1.5 h-4 w-4" />{loadingPlan ? "Loading plan…" : planLoaded ? "Plan loaded" : "Load from plan"}
          </Button>
        </div>
      </div>
      {visible && <AutoSendSettings project={e.header.project_number} projects={catalog.projects}
        verifiedProject={context.project} workDates={[e.header.date].filter(Boolean)} />}
      <EntryDataStatus context={context} projectError={catalog.error} refreshProjects={catalog.refresh} type="material"
        disabled={working} onRefresh={() => setLoadedPlan(null)} />
      <ShiftPlanField material context={context} value={chosenPlan} disabled={locked}
        onChange={(id) => setPlanChoices((choices) => ({ ...choices, [dateScope]: id }))} />
      <ReplacePlanRowsDialog open={visible && replaceScope !== null && replaceScope === scope} onClose={() => setReplaceScope(null)} onReplace={loadPlan} />
      <div className="mb-2 flex items-center justify-between">
        <span className="text-xs text-muted-foreground" data-testid="entry-mode-label">
          Mode: <span className="text-warning">{e.mode === "plan" ? "Auto-filled from published material plan" : "Manual entry"}</span>
        </span>
        <Button size="sm" variant="ghost" disabled={locked || !scoped || !context.available} data-testid="material-add-line-btn"
          onClick={() => e.setLines((ls) => [...ls, { item_number: "", qty_issued: null, qty_wasted: null, qty_returned: null }])}>
          <Plus className="mr-1 h-4 w-4" />Add item
        </Button>
      </div>
      <div className="cb-card mb-6 overflow-x-auto">
        <table className="w-full" data-testid="material-lines-table">
          <thead><tr>
            <th className="cb-th">Item</th><th className="cb-th">UOM</th>{showRates && <th className="cb-th text-right">Unit cost (ERP)</th>}
            <th className="cb-th text-right">Planned / used so far</th>
            <th className="cb-th text-right">Issued</th><th className="cb-th text-right">Wasted</th><th className="cb-th text-right">Returned</th>
            <th className="cb-th">Reason</th><th className="cb-th text-right">Consumed</th><th className="cb-th">vs Plan</th>{showRates && <th className="cb-th text-right">Cost</th>}<th className="cb-th" />
          </tr></thead>
          <tbody>
            {e.lines.length === 0 && <tr><td colSpan={12} className="p-8 text-center text-sm text-muted-foreground">Load from plan, or add the items issued.</td></tr>}
            {e.lines.map((ln, i) => {
              const pv = e.preview?.lines?.[i];
              const it = items.find((x) => x.number === ln.item_number);
              const t = `material-line-${i}`;
              return (
                <tr key={i} className="cb-row">
                  <td className="cb-td min-w-[220px]">
                    <Pick listId="material-item-list" disabled={locked || context.loading} testid={`${t}-item-select`} value={ln.item_number} options={itemOptions}
                      onChange={(v) => e.setLine(i, { item_number: v })} />
                    {!!ln.item_number && !it && !context.loading && <p className="mt-1 text-xs text-warning">This item is no longer available for this project. Choose another item or remove this row.</p>}
                  </td>
                  <td className="cb-td text-xs">{it?.uom || "-"}</td>
                  {showRates && <td className="cb-td num text-right text-xs">{it ? it.unit_cost == null ? "Price pending" : usd(it.unit_cost) : "-"}</td>}
                  <td className="cb-td num text-right text-xs text-muted-foreground" data-testid={`${t}-planned-qty`}>
                    {ln.plan_review ? "Review plan" : ln.planned_qty != null ? `${num(ln.planned_qty)} / ${num(ln.used_qty)}` : "-"}
                  </td>
                  <td className="cb-td"><QtyInput disabled={locked} testid={`${t}-qty-issued-input`} value={ln.qty_issued} onChange={(v) => e.setLine(i, { qty_issued: v })} /></td>
                  <td className="cb-td"><QtyInput disabled={locked} testid={`${t}-qty-wasted-input`} value={ln.qty_wasted} onChange={(v) => e.setLine(i, { qty_wasted: v })} /></td>
                  <td className="cb-td"><QtyInput disabled={locked} testid={`${t}-qty-returned-input`} value={ln.qty_returned} onChange={(v) => e.setLine(i, { qty_returned: v })} /></td>
                  <td className="cb-td min-w-[170px]">
                    <Sel disabled={locked} data-testid={`${t}-reason-select`} value={ln.reason_code || ""} placeholder="-" onChange={(ev) => e.setLine(i, { reason_code: ev.target.value || null })}
                      options={reasons.map((r) => ({ value: r.code, label: `${r.code} - ${r.name}` }))} />
                  </td>
                  <td className="cb-td num text-right">{pv ? num(pv.qty_consumed, 2) : "-"}</td>
                  <td className="cb-td">
                    {pv?.tolerance_status && <StatusBadge status={pv.tolerance_status} testid={`${t}-tolerance-badge`}
                      label={pv.planned_qty != null ? `${num(pv.period_used)} / ${num(pv.planned_qty)} (${pv.vs_plan_pct > 0 ? "+" : ""}${pv.vs_plan_pct}%)` : undefined} />}
                  </td>
                  {showRates && <td className="cb-td num text-right">{pv ? pv.unit_cost_missing && pv.qty_consumed > 0 ? "Price pending" : usd(pv.cost) : "-"}</td>}
                  <td className="cb-td"><button disabled={locked} onClick={() => e.removeLine(i)} className="text-muted-foreground hover:text-destructive" data-testid={`${t}-remove-btn`}><Trash2 className="h-4 w-4" /></button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <DataList id="material-item-list" options={itemOptions} />
      <ValidationPanel tx={e.preview} />
      {e.previewError && <div className="mt-4 text-sm text-destructive" data-testid="preview-error">{e.previewError}</div>}

      {qtyOverrun && (
        <div className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3.5 text-destructive" data-testid="qty-overrun-banner">
          <div className="flex items-center gap-2 font-semibold text-xs text-destructive">
            <span className="h-2 w-2 rounded-full bg-rose-400" />
            Quantity Overrun Error
          </div>
          <p className="mt-1 text-xs text-destructive/80">
            Wasted and returned quantities cannot exceed total issued quantity. Please adjust quantities.
          </p>
        </div>
      )}

      {hasWastageVariance && !qtyOverrun && (
        <div className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3.5 text-warning" data-testid="wastage-variance-banner">
          <div className="flex items-center gap-2 font-semibold text-xs text-warning">
            <span className="h-2 w-2 rounded-full bg-amber-400 animate-pulse" />
            Wastage requires special approval
          </div>
          <p className="mt-1 text-xs text-warning/80">
            The server's configured wastage rules route this slip to special approval.
          </p>
        </div>
      )}

      {showRates && e.lines.length > 0 && !qtyOverrun && (
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          <div className="rounded-lg border border-border bg-muted/60 p-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">Project charge</span>
            <div className="mt-1 font-mono text-lg font-bold text-muted-foreground">{ledgerSplit.projectCharge == null ? "Price pending" : usd(ledgerSplit.projectCharge)}</div>
            <p className="mt-0.5 text-[11px] text-muted-foreground">Direct project expenditure staged to Oracle PPM</p>
          </div>
          <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3.5">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-success">Return-to-Store (RTS) Credit</span>
            <div className="mt-1 font-mono text-lg font-bold text-success">
              {ledgerSplit.rtsCredit == null ? "Price pending" : ledgerSplit.rtsCredit > 0 ? `− ${usd(ledgerSplit.rtsCredit)}` : "$0.00"}
            </div>
            <p className="mt-0.5 text-[11px] text-success/80">Local return record for store reconciliation</p>
          </div>
        </div>
      )}

      {returnOnly && !qtyOverrun && <p className="mt-4 text-sm text-muted-foreground">This records a store return in CostBridge with no project cost to send to Oracle.</p>}
      <div className="mt-6 flex flex-wrap gap-3 items-center">
        <Button variant="outline" disabled={e.busy || locked || !e.lines.length || !canSave} onClick={() => e.save("draft")} data-testid="material-save-draft-btn">Save draft</Button>
        <Button disabled={e.busy || locked || !e.lines.length || !canSave || needsMapping || !!e.previewError || !e.preview || e.preview?.validation?.blocked || qtyOverrun} onClick={() => e.save("submit")} data-testid="material-submit-btn">
          {hasWastageVariance ? "Submit with Tolerance Variance" : returnOnly ? "Submit return to store" : hasReturn ? "Submit Charge & RTS Credit" : "Submit for approval"}
        </Button>
        {qtyOverrun && <span className="text-xs text-destructive">Wasted + returned quantities cannot exceed issued quantity.</span>}
        {needsMapping && <span className="text-xs text-warning">Save a draft while a Cost Controller finishes the Oracle setup for these items.</span>}
        {e.lines.length > 0 && !canSave && !context.loading && <span className="text-xs text-warning">Choose an available item for every row and review the project guidance above.</span>}
      </div>
      <RecentEntries items={e.recent} disabled={working} onEdit={(tx) => tx.weekly_entry_id ? openWeek(tx) : e.edit(tx)} />
    </div>
  );
}
