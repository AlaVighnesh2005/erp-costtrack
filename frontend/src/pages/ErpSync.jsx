import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { DownloadCloud, PlugZap, RefreshCw, UploadCloud } from "lucide-react";
import { toast } from "sonner";
import { useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";
import ActivityHistory, { ActivityTime } from "@/components/ActivityHistory";
import { formatScheduledTime, ProjectAutoSend } from "@/components/AutoSendSettings";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import OracleReference, { CopyReference, oracleReference } from "@/components/OracleReference";
import { LatestOracleSync, OracleSyncResultDialog, PULL_ENTITIES, PULL_LABELS } from "@/components/OracleSyncResults";
import NonlaborSetup, { useNonlaborSettings } from "@/components/NonlaborSetup";
import CostStatusBadge from "@/components/CostStatusBadge";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { Empty, Field, Loading, PageHeader, SearchField, Sel, StatusBadge } from "@/components/common";
import { LoadingPanel, PageLoading } from "@/components/LoadingState";
import { errMsg, today, usd, useApi } from "@/lib/api";

const COST_COMPARISON_FIELDS = [["PersonNumber", "Worker number"], ["NonlaborResource", "Equipment"],
  ["InventoryItemNumber", "Material"], ["Quantity", "Quantity"], ["ExpenditureItemDate", "Expenditure date"]];

function CostTimes({ cost, expanded = false }) {
  const recorded = [cost.kind === "project_cost" ? "Cost line created" : "Recorded in CostBridge", cost.created_at];
  const requested = [cost.scheduled_for ? "Automatic push started" : "Last manual push requested",
    cost.push_requested_at, cost.push_requested_by];
  const accepted = ["Oracle confirmation saved", cost.sent_at];
  const checked = ["Last completed status check", cost.oracle_last_checked_at];
  const dates = expanded ? [recorded, requested, accepted, checked] : [
    cost.push_requested_at ? requested : recorded,
    cost.oracle_last_checked_at ? checked : accepted,
  ];
  return <dl className={expanded ? "grid gap-3 rounded-md border border-border p-3 text-xs sm:grid-cols-2" : "space-y-2 text-xs"}>
    {cost.work_date && <div><dt className="text-muted-foreground">Work date</dt><dd>{cost.work_date}</dd></div>}
    {expanded && cost.scheduled_for && <div><dt className="text-muted-foreground">Scheduled cutoff</dt>
      <dd>{formatScheduledTime(cost.scheduled_for, cost.schedule_time_zone) || <ActivityTime value={cost.scheduled_for} />}</dd></div>}
    {dates.filter(([, date]) => date).map(([label, date, by]) => <div key={label}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd><ActivityTime value={date} />{by && <span className="block text-muted-foreground">{by}</span>}</dd>
    </div>)}
  </dl>;
}

export default function ErpSync() {
  const scheduledProject = new URLSearchParams(useLocation().search).get("schedule_project") || "";
  const api = useApi();
  const { me, reloadMaster, master } = useApp();
  const admin = me.role === "admin";
  const [st, setSt] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [loadRetry, setLoadRetry] = useState(0);
  const [costs, setCosts] = useState([]);
  const [loadedFilter, setLoadedFilter] = useState(null);
  const [batches, setBatches] = useState([]);
  const [batchesLoaded, setBatchesLoaded] = useState(false);
  const batchesRef = useRef([]);
  const [selectedPull, setSelectedPull] = useState(null);
  const [olderHistory, setOlderHistory] = useState(null);
  const { pending: olderPending, run: runOlder } = usePendingAction();
  const lastAutoCheck = useRef(0);
  const [filter, setFilter] = useState(() => new URLSearchParams(window.location.search).get("status") === "error" ? "error" : "");
  const currentFilter = useRef(filter);
  currentFilter.current = filter;
  const loadVersion = useRef(0), setupVersion = useRef(0);
  const setupLoaded = useRef(false);
  const [referenceSearch, setReferenceSearch] = useState("");
  const [searchResult, setSearchResult] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [pushScope, setPushScope] = useState({ project_number: "", through_date: "" });
  const [pushPreview, setPushPreview] = useState(null);
  const [previewRetry, setPreviewRetry] = useState(0);
  const [holdEvidence, setHoldEvidence] = useState("");
  const [selectedBatchId, setSelectedBatchId] = useState(null);
  const [batchCosts, setBatchCosts] = useState(null);
  const [batchError, setBatchError] = useState(null);
  const [batchReload, setBatchReload] = useState(0);
  const { pending: busy, run: runSetup } = usePendingAction();
  const { pending: sendPending, run: runSend } = usePendingAction();
  const { pending: checkPending, run: runCheck } = usePendingAction();
  const [payload, setPayload] = useState(null);
  const [historyTarget, setHistoryTarget] = useState(null);
  const [awards, setAwards] = useState([]);
  const [buConfigs, setBuConfigs] = useState([]);
  const [awardForm, setAwardForm] = useState({ project_number: "", task_number: "", award_number: "", funding_source: "" });
  const [buForm, setBuForm] = useState({ business_unit_name: "", transaction_source: "External Time Entry System", labor_document: "Timecard", labor_document_entry: "Straight Time", currency: "USD", default_expenditure_org: "" });

  const showBatches = useCallback((rows) => {
    batchesRef.current = rows;
    setBatches(rows);
    setBatchesLoaded(true);
  }, []);

  const load = useCallback(async (knownBatches = null, includeSetup = true) => {
    if (currentFilter.current !== filter) return false;
    const version = ++loadVersion.current;
    if (includeSetup) setupVersion.current = version;
    const isCurrent = () => loadVersion.current === version && currentFilter.current === filter;
    const commit = (response, apply) => response.then(({ data }) => { if (isCurrent()) apply(data); });
    const results = await Promise.allSettled([
      commit(api.get("/erp/status"), setSt),
      knownBatches ? null : commit(api.get("/erp/batches"), showBatches),
      commit(api.get("/erp/cost-transactions", { params: filter ? { status: filter } : {} }), (rows) => {
        setCosts(rows);
        setLoadedFilter(filter);
      }),
      includeSetup ? Promise.all([api.get("/erp/project-awards"), api.get("/erp/business-units")]).then(([awards, units]) => {
        if (setupVersion.current !== version) return;
        setAwards(awards.data);
        setBuConfigs(units.data);
        setupLoaded.current = true;
      }) : null,
    ]);
    if (!isCurrent()) return false;
    const failure = results.find((result) => result.status === "rejected");
    if (failure) throw failure.reason;
    if (knownBatches) showBatches(knownBatches);
    return true;
  }, [api, filter, showBatches]);
  useEffect(() => {
    let active = true;
    setLoadError(null);
    load(null, !setupLoaded.current).catch((e) => { if (active) setLoadError(errMsg(e)); });
    return () => { active = false; };
  }, [load, loadRetry]);
  const retryLoad = () => setLoadRetry((attempt) => attempt + 1);
  const currentBatchIds = new Set(batches.map((batch) => batch.id));
  const batchHistory = [...batches, ...(olderHistory?.rows || []).filter((batch) => !currentBatchIds.has(batch.id))];
  const hasOlderBatches = olderHistory ? olderHistory.hasMore : batches.length >= 200;
  const loadOlderBatches = () => runOlder("history", async () => {
    try {
      const { data } = await api.get("/erp/batches", { params: { before: batchHistory.at(-1).id } });
      setOlderHistory({ rows: [...batchHistory, ...data], hasMore: data.length === 200 });
    } catch (error) { toast.error(errMsg(error)); }
  });

  const query = referenceSearch.trim().toLowerCase();
  const searchKey = JSON.stringify([filter, query]);
  useEffect(() => {
    if (!query) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { data } = await api.get("/erp/cost-transactions", { params: { status: filter || undefined, search: query }, signal: controller.signal });
        if (!controller.signal.aborted) setSearchResult({ key: searchKey, rows: data });
      } catch (error) {
        if (!controller.signal.aborted) setSearchResult({ key: searchKey, error: errMsg(error) });
      }
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, filter, query, searchKey, costs]);
  const visibleCosts = useMemo(() => {
    const matchingCosts = loadedFilter === filter ? costs : [];
    if (!query) return matchingCosts;
    const matches = searchResult?.key === searchKey ? searchResult.rows || matchingCosts : matchingCosts;
    return matches.filter((cost) => [cost.ref, oracleReference(cost), cost.oracle_final_reference, cost.payload?.OriginalTransactionReference,
      cost.payload?.ProjectNumber, cost.payload?.TaskNumber, cost.payload?.PersonNumber]
      .some((value) => String(value ?? "").toLowerCase().includes(query)));
  }, [costs, filter, loadedFilter, query, searchKey, searchResult]);
  const historyCost = historyTarget && ([...costs, ...visibleCosts].find((cost) => cost.id === historyTarget.id) || historyTarget);
  const previewKey = JSON.stringify(pushScope);
  useEffect(() => {
    if (!previewOpen) return undefined;
    const controller = new AbortController();
    const params = Object.fromEntries(Object.entries(pushScope).filter(([, value]) => value));
    api.get("/erp/push-preview", { params, signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setPushPreview({ key: previewKey, rows: data });
    }).catch((error) => {
      if (!controller.signal.aborted) setPushPreview({ key: previewKey, error: errMsg(error) });
    });
    return () => controller.abort();
  }, [api, previewOpen, previewKey, previewRetry, pushScope]);
  const activePreview = pushPreview?.key === previewKey ? pushPreview : null;
  const selectedBatch = batchHistory.find((batch) => batch.id === selectedBatchId);
  const batchProgress = selectedBatch ? JSON.stringify([selectedBatch.status, selectedBatch.ok,
    selectedBatch.failed, selectedBatch.count, selectedBatch.finished_at]) : "";
  useEffect(() => {
    if (!selectedBatchId) return undefined;
    let active = true;
    api.get("/erp/cost-transactions", { params: { batch_id: selectedBatchId } })
      .then(({ data }) => {
        if (active) {
          setBatchCosts(data.filter((cost) => cost.batch_id === selectedBatchId));
          setBatchError(null);
        }
      })
      .catch((error) => { if (active) setBatchError(errMsg(error)); });
    return () => { active = false; };
  }, [api, selectedBatchId, batchProgress, batchReload]);
  const openBatch = (batch) => {
    setBatchCosts(null); setBatchError(null); setSelectedBatchId(batch.id);
  };

  const request = async (fn, okMsg, includeSetup = false) => {
    try { const r = await fn(); toast.success(okMsg(r.data)); await load(null, includeSetup); } catch (e) { toast.error(errMsg(e)); }
  };
  const run = (fn, okMsg) => runSetup("setup", () => request(fn, okMsg, true));
  const test = () => run(() => api.post("/erp/test"), (d) => (d.ok ? "Connection OK" : `Connection failed (${d.status}) ${d.message}`));
  const sync = (entities) => runSetup("sync", async () => {
    try {
      const { data } = await api.post("/erp/sync", { entities });
      const started = new Set(data.map((batch) => batch.id));
      showBatches([...data, ...batchesRef.current.filter((batch) => !started.has(batch.id))]);
      toast.success("Sync started. See Latest Oracle sync results below.");
    } catch (error) { toast.error(errMsg(error)); }
  });
  const running = batches.some((b) => b.status === "running");
  const pushing = batches.some((b) => b.direction === "push" && b.status === "running" && !b.auto_send_run_id);
  const checkBatches = batches.filter((b) => b.direction === "check" && b.status === "running");
  const checking = checkBatches.length > 0;
  const checkedLines = checkBatches.reduce((total, b) => total + (b.ok || 0) + (b.failed || 0), 0);
  const checkTotal = checkBatches.reduce((total, b) => total + b.count, 0);
  const receivedCount = st?.counts?.sent || 0;
  const retryableErrors = st?.counts?.retryable_error ?? st?.counts?.error ?? 0;
  useEffect(() => {
    if (!running) return undefined;
    let cancelled = false;
    let timer;
    let failures = 0;
    const poll = async () => {
      try {
        const version = loadVersion.current;
        const { data } = await api.get("/erp/batches");
        if (cancelled || loadVersion.current !== version) return;
        const previousRunning = batchesRef.current.filter((b) => b.status === "running");
        const finished = previousRunning
          .map((b) => data.find((next) => next.id === b.id))
          .filter((b) => b && b.status !== "running");
        const costProgress = previousRunning.some((b) => b.direction !== "pull") ||
          data.some((b) => b.status === "running" && b.direction !== "pull");
        if (costProgress) {
          if (!await load(data, false) || cancelled) return;
        } else showBatches(data);
        failures = 0;
        if (finished.some((b) => b.direction === "pull" && b.status === "success")) reloadMaster();
        finished.filter((b) => b.direction !== "pull").forEach((b) => {
          const message = b.direction === "push"
            ? `Oracle push finished: ${b.ok || 0}/${b.count} accepted${b.failed ? `, ${b.failed} failed — see cost transactions` : ""}`
            : `Oracle status checked: ${b.ok || 0}/${b.count} results verified${b.failed ? `, ${b.failed} unavailable` : ""}. No costs were resent.`;
          if (b.status === "success") toast.success(message);
          else toast.error(b.error || message);
        });
      } catch (e) {
        failures += 1;
        if (!cancelled && failures === 1) toast.error(errMsg(e));
      } finally {
        // Schedule after completion: slow requests never overlap. Reuse the
        // batch response and leave setup mappings out of progress polling.
        if (!cancelled) timer = setTimeout(poll, Math.min(30000, 4000 * (2 ** failures)));
      }
    };
    timer = setTimeout(poll, 4000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [running, api, load, reloadMaster, showBatches]);
  const push = (ids) => runSend("push", () => request(() => ids ? api.post("/erp/push", { cost_ids: ids }) : api.post("/erp/push"), (d) => d.count
    ? `Oracle push started for ${d.count} cost lines — progress shows below` : "No queued cost lines to push"));
  const retryErrors = (ids) => runSend("retry", () => request(() => api.post("/erp/push", { retry_errors: true, ...(ids ? { cost_ids: ids } : {}) }),
    (d) => d.count ? `Retry started for ${d.count} failed lines` : "No failed lines are available to retry."));
  const checkResults = (ids) => runCheck("manual", () => request(() => api.post("/erp/reconcile", { force: true, ...(ids ? { cost_ids: ids } : {}) }),
    (d) => d.count ? `Checking ${d.count} Oracle results. This does not resend costs.` : "No sent or failed lines are waiting for a check."));
  const releaseHold = () => runSend("release", async () => {
    try {
      await api.post(`/erp/cost-transactions/${encodeURIComponent(historyCost.id)}/release-hold`, { evidence: holdEvidence.trim() });
      setHoldEvidence("");
      setHistoryTarget(null);
      toast.success("Hold cleared. The cost line is available for a separate manual retry.");
      await load(null, false);
    } catch (error) { toast.error(errMsg(error)); }
  });
  useEffect(() => {
    if (!receivedCount || running || busy) return undefined;
    let cancelled = false;
    let timer;
    const check = async () => {
      if (document.visibilityState === "hidden" || cancelled) return;
      try {
        await runCheck("automatic", async () => {
          lastAutoCheck.current = Date.now();
          await api.post("/erp/reconcile", { force: false, received_only: true });
          if (!cancelled) await load(null, false);
        });
      } catch { /* Manual checks remain available; do not repeat a toast every polling cycle. */ }
      finally { if (!cancelled) schedule(); }
    };
    const schedule = () => {
      clearTimeout(timer);
      if (document.visibilityState !== "hidden" && !cancelled) {
        timer = setTimeout(check, Math.max(15000, 60000 - (Date.now() - lastAutoCheck.current)));
      }
    };
    schedule();
    window.addEventListener("focus", schedule);
    document.addEventListener("visibilitychange", schedule);
    return () => {
      cancelled = true; clearTimeout(timer);
      window.removeEventListener("focus", schedule);
      document.removeEventListener("visibilitychange", schedule);
    };
  }, [api, receivedCount, running, busy, load, runCheck]);
  const sponsoredProjects = (master?.projects || []).filter((p) => (p.source === "oracle" || p.erp_id) && p.sponsored_flag);
  const businessUnits = [...new Set((master?.projects || []).filter((p) => (p.source === "oracle" || p.erp_id) && p.client).map((p) => p.client))].sort();
  const awardTasks = (master?.tasks || []).filter((t) => t.project_number === awardForm.project_number);
  const saveAward = () => run(() => api.put("/erp/project-awards", { ...awardForm, task_number: awardForm.task_number || null }), () => "Award and funding source mapping saved");
  const saveBu = () => run(() => api.put("/erp/business-units", { ...buForm, default_expenditure_org: buForm.default_expenditure_org || null }), () => "Business Unit configuration saved");
  const selectBu = (name) => {
    const saved = buConfigs.find((x) => x.business_unit_name === name);
    setBuForm(saved ? { business_unit_name: name, transaction_source: saved.transaction_source || "External Time Entry System", labor_document: saved.labor_document || "Timecard", labor_document_entry: saved.labor_document_entry || "Straight Time", currency: saved.currency || "USD", default_expenditure_org: saved.default_expenditure_org || "" }
      : { business_unit_name: name, transaction_source: "External Time Entry System", labor_document: "Timecard", labor_document_entry: "Straight Time", currency: "USD", default_expenditure_org: "" });
  };

  const nonlabor = useNonlaborSettings();
  if (!st) return <PageLoading title="Oracle Fusion PPM" message="Loading ERP Integration…" error={loadError} onRetry={retryLoad} />;
  return (
    <div>
      <PageHeader eyebrow="Integration" title="Oracle Fusion PPM" desc="Batch, bi-directional: pull master data and budgets, push approved costed transactions to Unprocessed Project Costs. Adapter-based so SAP can be added later." />
      {loadError && <div className="mb-4"><LoadingPanel error={loadError} onRetry={retryLoad} /></div>}
      <div className="mb-6 grid gap-4 lg:grid-cols-3">
        <div className="cb-card p-5" data-testid="erp-connection-card">
          <div className="cb-eyebrow mb-3">Connection</div>
          <div className="flex items-center gap-2 text-lg font-semibold">
            <span className={`h-2.5 w-2.5 rounded-full ${st.connected ? "bg-emerald-500" : "bg-slate-500"}`} />
            {st.connected ? "Configured" : "Not configured"}
          </div>
          <p className="mt-2 break-all text-xs text-muted-foreground" data-testid="erp-base-url">{st.connected ? st.base_url : "Add the Oracle Fusion URL and integration user to connect. Until then, CostBridge runs on sample master data and approved costs wait in the queue."}</p>
          <Button className="mt-4" size="sm" variant="secondary" disabled={!st.connected || busy} onClick={test} data-testid="erp-test-connection-btn"><PlugZap className="mr-1.5 h-4 w-4" />Test connection</Button>
        </div>
        <div className="cb-card p-5">
          <div className="cb-eyebrow mb-3">Pull master data</div>
          <div className="mb-3 text-xs text-muted-foreground">Sync Projects, Workers and Project Teams together. Team membership is resolved by Oracle PersonId to the HCM PersonNumber.</div>
          <div className="flex flex-wrap gap-2">
            {PULL_ENTITIES.map(([k, l]) => <Button key={k} size="sm" variant="outline" disabled={!st.connected || !admin || busy || running} onClick={() => sync([k])} data-testid={`erp-sync-${k}-btn`}>{l}</Button>)}
          </div>
          <Button className="mt-3" size="sm" disabled={!st.connected || !admin || busy || running} onClick={() => sync(PULL_ENTITIES.map(([k]) => k))} data-testid="erp-sync-master-data-btn">
            <DownloadCloud className="mr-1.5 h-4 w-4" />Sync all
          </Button>
        </div>
        <div className="cb-card p-5">
          <div className="cb-eyebrow mb-3">Push costs</div>
          <div className="grid grid-cols-5 gap-2 text-center">
            {[["queued", "Ready"], ["processing", "Sending"], ["sent", "Received"], ["imported", "In Oracle"], ["error", "Review"]].map(([k, l]) => (
              <div key={k}><div className="num text-2xl font-semibold" data-testid={`erp-count-${k}`}>{st.counts[k] || 0}</div><div className="text-xs text-muted-foreground">{l}</div></div>
            ))}
          </div>
          <Button className="mt-4 w-full" disabled={!st.connected || !!busy || !!sendPending || pushing || !st.counts.queued}
            onClick={() => { setPushPreview(null); setPreviewOpen(true); }} data-testid="erp-push-batches-btn">
            <UploadCloud className="mr-1.5 h-4 w-4" />{pushing || sendPending === "push" ? "Pushing to Oracle…" : "Push queued to Oracle"}
          </Button>
          {retryableErrors > 0 && <Button className="mt-2 w-full" variant="outline" disabled={!st.connected || !!busy || !!sendPending || pushing}
            onClick={() => retryErrors()} data-testid="erp-retry-errors-btn">{sendPending === "retry" ? "Starting retry…" : `Retry ${retryableErrors} failed ${retryableErrors === 1 ? "line" : "lines"}`}</Button>}
          <Button className="mt-2 w-full" variant="outline" disabled={!st.connected || !!busy || !!checkPending || checking || !(st.counts.sent || st.counts.error)}
            aria-busy={checking || !!checkPending} onClick={() => checkResults()} data-testid="erp-check-results-btn">
            <RefreshCw className="mr-1.5 h-4 w-4" />{checking ? `Checking Oracle status (${checkedLines}/${checkTotal})` : checkPending ? "Starting status check…" : "Check Oracle status"}
          </Button>
          <p className="mt-3 text-xs text-muted-foreground">Push sends up to 100 ready lines to Oracle Unprocessed Costs. Your Oracle cost team runs Import Costs for the business unit and transaction source shown in the cost details. Once CostBridge verifies the final cost, its status changes to Available in Oracle.</p>
          <p className="mt-2 text-xs text-muted-foreground">Status checks are read-only. The sending worker can check recent receipts in the background. Use Check Oracle status for an immediate update.</p>
        </div>
      </div>

      <LatestOracleSync batches={batches} loading={!batchesLoaded} error={loadError} onRetry={retryLoad} onOpen={setSelectedPull} />

      <div className="mb-6 grid gap-4 xl:grid-cols-2">
        <section className="cb-card p-5" data-testid="erp-award-mapping-panel">
          <div className="cb-eyebrow mb-2">Sponsored project setup</div>
          <h3 className="mb-1 text-base font-semibold">Award &amp; Funding Source</h3>
          <p className="mb-4 text-xs text-muted-foreground">Cost Controllers maintain the Oracle Grant/Award values. CostBridge never invents these values or asks field foremen to choose them.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Sponsored project">
              <Sel value={awardForm.project_number} placeholder="Select sponsored project" onChange={(e) => setAwardForm((f) => ({ ...f, project_number: e.target.value, task_number: "" }))}
                options={sponsoredProjects.map((p) => ({ value: p.number, label: `${p.number} - ${p.name}` }))} />
            </Field>
            <Field label="Task scope">
              <Sel value={awardForm.task_number} placeholder="All tasks (project default)" onChange={(e) => setAwardForm((f) => ({ ...f, task_number: e.target.value }))}
                options={awardTasks.map((t) => ({ value: t.number, label: `${t.number} - ${t.name}` }))} />
            </Field>
            <Field label="Award / Contract number"><input className="cb-input" value={awardForm.award_number} onChange={(e) => setAwardForm((f) => ({ ...f, award_number: e.target.value }))} placeholder="Oracle Award Number" /></Field>
            <Field label="Funding Source"><input className="cb-input" value={awardForm.funding_source} onChange={(e) => setAwardForm((f) => ({ ...f, funding_source: e.target.value }))} placeholder="Oracle Funding Source" /></Field>
          </div>
          <Button className="mt-3" size="sm" disabled={busy || !awardForm.project_number || !awardForm.award_number.trim() || !awardForm.funding_source.trim()} onClick={saveAward}>Save award mapping</Button>
          {awards.length > 0 && <div className="mt-4 overflow-x-auto"><table className="w-full"><thead><tr><th className="cb-th">Project / Task</th><th className="cb-th">Award</th><th className="cb-th">Funding Source</th></tr></thead><tbody>{awards.map((x) => <tr key={x.id} className="cb-row"><td className="cb-td text-xs">{x.project_number} / {x.task_number || "All tasks"}</td><td className="cb-td text-xs">{x.award_number}</td><td className="cb-td text-xs">{x.funding_source}</td></tr>)}</tbody></table></div>}
        </section>
        <section className="cb-card p-5" data-testid="erp-business-unit-panel">
          <div className="cb-eyebrow mb-2">Oracle routing</div>
          <h3 className="mb-1 text-base font-semibold">Business Unit configuration</h3>
          <p className="mb-4 text-xs text-muted-foreground">Configure the exact transaction source, labor document and currency enabled in each Oracle Business Unit. Leave expenditure organization blank unless Finance requires an explicit override.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Oracle Business Unit">
              <Sel value={buForm.business_unit_name} placeholder="Select synced Business Unit" onChange={(e) => selectBu(e.target.value)} options={businessUnits.map((n) => ({ value: n, label: n }))} />
            </Field>
            <Field label="Transaction source"><input className="cb-input" value={buForm.transaction_source} onChange={(e) => setBuForm((f) => ({ ...f, transaction_source: e.target.value }))} /></Field>
            <Field label="Labor document"><input className="cb-input" value={buForm.labor_document} onChange={(e) => setBuForm((f) => ({ ...f, labor_document: e.target.value }))} /></Field>
            <Field label="Labor document entry"><input className="cb-input" value={buForm.labor_document_entry} onChange={(e) => setBuForm((f) => ({ ...f, labor_document_entry: e.target.value }))} /></Field>
            <Field label="Transaction currency"><input className="cb-input" maxLength={3} value={buForm.currency} onChange={(e) => setBuForm((f) => ({ ...f, currency: e.target.value.toUpperCase() }))} /></Field>
            <Field label="Expenditure organization override (optional)"><input className="cb-input" value={buForm.default_expenditure_org} onChange={(e) => setBuForm((f) => ({ ...f, default_expenditure_org: e.target.value }))} placeholder="Leave blank for Oracle HR default" /></Field>
          </div>
          <Button className="mt-3" size="sm" disabled={busy || !buForm.business_unit_name || !buForm.transaction_source.trim() || !buForm.labor_document.trim() || !buForm.labor_document_entry.trim() || buForm.currency.length !== 3} onClick={saveBu}>Save Business Unit config</Button>
          {buConfigs.length > 0 && <p className="mt-3 text-xs text-muted-foreground">Configured Business Units: {buConfigs.map((x) => x.business_unit_name).join(" · ")}</p>}
        </section>
      </div>

      <ProjectAutoSend key={scheduledProject} projects={(master.projects || []).filter((project) => project.source === "oracle" || project.erp_id)}
        initialProject={scheduledProject} />
      <NonlaborSetup settings={nonlabor} />
      <div id="cost-transactions" className="mb-3 flex scroll-mt-24 flex-wrap items-center justify-between gap-3">
        <h3 className="text-base font-semibold md:text-lg">Cost transactions</h3>
        <div className="flex w-full flex-wrap items-center gap-3 sm:w-auto">
          <SearchField className="w-full sm:w-80" value={referenceSearch}
            aria-label="Search cost lines by Oracle or CostBridge reference"
            maxLength={128} onChange={(event) => setReferenceSearch(event.target.value)} placeholder="Search Oracle or CostBridge reference"
            data-testid="erp-reference-search" />
          <Sel className="w-48" aria-label="Filter cost lines by status" data-testid="erp-cost-filter" value={filter} placeholder="All" onChange={(e) => setFilter(e.target.value)}
            options={[["queued", "Ready to send"], ["processing", "Sending"], ["sent", "Received by Oracle"], ["imported", "Available in Oracle"], ["error", "Needs review"], ["recorded", "Recorded locally"], ["sample", "Sample"]].map(([value, label]) => ({ value, label }))} />
        </div>
      </div>
      <p className="mb-3 text-xs text-muted-foreground">Match the Oracle reference below to <strong>Unprocessed Transaction Reference</strong> in Oracle's Manage Unprocessed Costs.</p>
      {query && searchResult?.key !== searchKey && <p className="mb-3 text-xs text-muted-foreground" role="status">Searching cost history…</p>}
      {query && searchResult?.key === searchKey && searchResult.error && <p className="mb-3 text-sm text-warning" role="alert">{searchResult.error}</p>}
      {loadedFilter !== filter && !loadError ? <LoadingPanel message="Loading cost transactions…" /> :
        visibleCosts.length === 0 ? <Empty>{query ? searchResult?.key === searchKey && !searchResult.error ? "No cost lines match this reference in the selected status." : "Results appear when the search finishes." : "No cost lines in this state."}</Empty> : (
        <div className="cb-card mb-8 overflow-x-auto">
          <table className="w-full" data-testid="erp-cost-table">
            <thead><tr><th className="cb-th">CostBridge reference</th><th className="cb-th"><span className="block">Unprocessed Transaction</span><span className="block">Reference (Oracle)</span></th><th className="cb-th">Kind</th><th className="cb-th">Project / Task</th><th className="cb-th text-right">CostBridge amount</th>
              <th className="cb-th">Status</th><th className="cb-th">Activity</th><th className="cb-th">Oracle response</th><th className="cb-th" /></tr></thead>
            <tbody>{visibleCosts.map((c) => (
              <tr key={c.id} className="cb-row" data-testid={`erp-cost-row-${c.ref}`}>
                <td className="cb-td num text-xs">{c.ref}</td>
                <td className="cb-td"><OracleReference cost={c} testid={`erp-oracle-reference-${c.ref}`} />
                  {c.oracle_final_reference && <div className="mt-2"><span className="mb-1 block text-xs text-muted-foreground">Final project cost</span><CopyReference value={c.oracle_final_reference} label="Oracle project cost reference" testid={`erp-final-reference-${c.ref}`} /></div>}
                </td>
                <td className="cb-td text-xs">{c.kind.replace(/_/g, " ")}</td>
                <td className="cb-td text-sm">{c.payload.ProjectNumber} / {c.payload.TaskNumber}</td>
                <td className="cb-td num text-right">{usd(c.amount)}
                  {c.kind === "project_cost" && c.payload.RawCostInTransactionCurrency == null && <span className="block text-xs text-muted-foreground">Estimate · Oracle prices on import</span>}
                </td><td className="cb-td"><CostStatusBadge status={c.oracle_status || c.status} oracleDetails={c.response} /></td>
                <td className="cb-td">
                  <CostTimes cost={c} />
                  <button type="button" className="mt-2 text-xs text-warning hover:underline" onClick={() => { setHoldEvidence(""); setHistoryTarget(c); }}
                    aria-label={`Activity history for ${c.ref}`} data-testid={`erp-history-${c.ref}`}>History</button>
                </td>
                <td className="cb-td text-xs">
                  {c.payload.CostBridgeSourceExpenditureItemDate && <div className="mb-1 text-warning">Demo date: {c.payload.CostBridgeSourceExpenditureItemDate} → {c.payload.ExpenditureItemDate} in Oracle</div>}
                  {c.oracle_check_error && <p className="mb-2 text-warning" role="status">{c.oracle_check_error}</p>}
                  {c.resend_held ? (
                    <div className="text-warning"><strong>Waiting for Oracle confirmation</strong><p className="mt-1 text-[11px] text-muted-foreground">Check the original reference to see whether Oracle received this cost. Resending is on hold.</p></div>
                  ) : c.response?.parsed_issue ? (
                    <div className="flex flex-col gap-0.5">
                      <span className="font-semibold text-destructive">{c.response.parsed_issue.title}</span>
                      <span className="text-[11px] text-muted-foreground">{c.response.parsed_issue.message} · <span className="rounded bg-amber-500/10 px-1 py-0.5 font-medium text-warning">{c.response.parsed_issue.owner}</span></span>
                    </div>
                  ) : c.response ? (
                    <span className="text-muted-foreground">{c.response.imported ? "Already imported in Oracle" : c.response.ok ? "Accepted in Oracle Unprocessed Costs" : typeof c.response.body === "string" ? c.response.body : c.response.body?.message || `Oracle returned HTTP ${c.response.status}`}</span>
                  ) : c.kind === "return_to_store" ? (
                    Number(c.payload.ReturnedQuantity) > 0 ? "Returned material recorded in CostBridge" : "Material wastage recorded in CostBridge"
                  ) : "-"}
                </td>
                <td className="cb-td"><button className="text-xs text-warning hover:underline" onClick={() => setPayload(c)} data-testid={`erp-payload-btn-${c.ref}`}>Payload</button>
                  {["sent", "error"].includes(c.status) && c.kind === "project_cost" && (c.status === "sent" || c.attempts > 0 || c.resend_held ||
                    c.oracle_unprocessed_reference || c.oracle_final_reference) && <button type="button" disabled={!!busy || !!checkPending || checking || !!c.check_batch_id} className="mt-2 block text-xs text-warning hover:underline disabled:opacity-50" data-testid={`erp-check-${c.ref}`} onClick={() => checkResults([c.id])}>{c.check_batch_id ? "Checking…" : "Check Oracle status"}</button>}
                  {c.oracle_status === "needs_correction" && <p className="mt-2 max-w-48 text-xs text-muted-foreground">Oracle already has this reference. Your project cost team must correct its existing entry in Manage Unprocessed Costs. Then check its status here; do not create a replacement copy.</p>}
                  {c.status === "queued" && c.kind === "project_cost" && <button type="button" disabled={!st.connected || !!busy || !!sendPending || pushing}
                    className="mt-2 block text-xs text-primary hover:underline disabled:opacity-50" data-testid={`erp-send-now-${c.ref}`}
                    onClick={() => push([c.id])}>Send now</button>}
                  {c.status === "error" && !c.resend_held && c.oracle_status !== "needs_correction" && c.kind === "project_cost" && <button type="button" disabled={!!busy || !!sendPending || pushing || !!c.check_batch_id} className="mt-2 block text-xs text-warning hover:underline disabled:opacity-50" data-testid={`erp-retry-line-${c.ref}`}
                    onClick={() => retryErrors([c.id])}>Retry line</button>}
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}

      <h3 id="erp-batch-history" className="mb-3 scroll-mt-20 text-base font-semibold md:text-lg">Batch log</h3>
      {!batchesLoaded && !loadError ? <LoadingPanel message="Loading batch history…" /> :
        batchHistory.length === 0 ? <Empty>No batches run yet.</Empty> : (
        <div className="cb-card overflow-x-auto">
          <table className="w-full" data-testid="erp-batch-table">
            <thead><tr><th className="cb-th">Started</th><th className="cb-th">Finished</th><th className="cb-th">Direction</th><th className="cb-th">Entity</th><th className="cb-th text-right">Records</th><th className="cb-th">Status</th><th className="cb-th">By</th><th className="cb-th">Error</th><th className="cb-th">Details</th></tr></thead>
            <tbody>{batchHistory.map((b) => (
              <tr key={b.id} className="cb-row"><td className="cb-td text-xs"><ActivityTime value={b.started_at} /></td>
                <td className="cb-td text-xs"><ActivityTime value={b.finished_at} fallback={b.status === "running" ? "In progress" : "—"} /></td><td className="cb-td">{b.direction}</td>
                <td className="cb-td">{b.direction === "pull" ? PULL_LABELS[b.entity] || b.entity : b.entity}</td><td className="cb-td num text-right">{b.count}</td><td className="cb-td"><StatusBadge status={b.status} /></td>
                <td className="cb-td">{b.by}</td><td className="cb-td max-w-xs truncate text-xs text-destructive">{b.error}</td>
                <td className="cb-td">{b.direction === "push" && b.count > 0
                  ? <button type="button" className="text-xs text-warning underline-offset-4 hover:underline" onClick={() => openBatch(b)} data-testid={`erp-batch-references-${b.id}`}>View cost lines</button>
                  : b.direction === "pull" && b.status === "success" && PULL_LABELS[b.entity]
                    ? <button type="button" className="text-xs text-info underline-offset-4 hover:underline" onClick={() => setSelectedPull(b)}>View synced records</button>
                    : <span className="text-muted-foreground">—</span>}</td></tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {hasOlderBatches && <Button variant="outline" size="sm" className="mt-3" disabled={!!olderPending} onClick={loadOlderBatches}>
        {olderPending ? "Loading older batches…" : "Show older batches"}
      </Button>}
      <OracleSyncResultDialog api={api} batch={selectedPull} onClose={() => setSelectedPull(null)} />
      <Dialog open={previewOpen} onOpenChange={setPreviewOpen}>
        <DialogContent className="flex max-h-[90vh] flex-col sm:max-w-2xl">
          <DialogHeader><DialogTitle>Review costs to send</DialogTitle>
            <DialogDescription>Send up to 100 approved cost lines to Oracle's Unprocessed Costs.</DialogDescription></DialogHeader>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Project"><Sel aria-label="Project for this push" value={pushScope.project_number} placeholder="All projects"
              onChange={(event) => setPushScope((scope) => ({ ...scope, project_number: event.target.value }))}
              options={(master.projects || []).map((project) => ({ value: project.number, label: `${project.number} · ${project.name}` }))} /></Field>
            <Field label="Through work date"><input type="date" className="cb-input" value={pushScope.through_date}
              onChange={(event) => setPushScope((scope) => ({ ...scope, through_date: event.target.value }))} /></Field>
          </div>
          {!activePreview?.rows ? <LoadingPanel message="Loading queued costs…" error={activePreview?.error}
            onRetry={() => { setPushPreview(null); setPreviewRetry((count) => count + 1); }} /> : <>
            <p className="text-sm" role="status">{activePreview.rows.length} approved cost lines ready to send.</p>
            {activePreview.rows.some((row) => row.work_date > today()) && <p className="text-sm text-warning">This selection includes future work dates. Review the dates or set a cutoff before sending.</p>}
            <ul className="max-h-56 overflow-y-auto divide-y rounded-md border" aria-label="Cost lines in this push">
              {activePreview.rows.map((row) => <li key={row.id} className="p-2 text-sm">
                <span className="font-medium">{row.ref}</span> · {row.project_number} · {row.work_date}
              </li>)}
            </ul>
          </>}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setPreviewOpen(false)}>Cancel</Button>
            <Button type="button" disabled={!activePreview?.rows?.length || !!sendPending || pushing} data-testid="erp-confirm-push"
              onClick={() => { setPreviewOpen(false); push(activePreview.rows.map((row) => row.id)); }}>Send selected costs</Button>
          </div>
        </DialogContent>
      </Dialog>
      <Dialog open={!!historyCost} onOpenChange={(open) => !open && !sendPending && setHistoryTarget(null)}>
        <DialogContent className="max-h-[90vh] max-w-lg overflow-y-auto border-border bg-card" data-testid="erp-cost-history-dialog">
          <DialogHeader><DialogTitle>Cost activity · {historyCost?.ref}</DialogTitle>
            <DialogDescription>{historyCost?.payload.ProjectNumber} / {historyCost?.payload.TaskNumber}</DialogDescription>
          </DialogHeader>
          {historyCost && <>
            <CostTimes cost={historyCost} expanded />
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Oracle receipt"><OracleReference cost={historyCost} /></Field>
              {historyCost.oracle_final_reference && <Field label="Final Oracle cost"><CopyReference value={historyCost.oracle_final_reference} label="Oracle project cost reference" /></Field>}
            </div>
            {admin && historyCost.hold_review_available && <section className="space-y-2 rounded-md border p-3 text-sm">
              <h3 className="font-semibold">Review this send hold</h3>
              <p className="text-muted-foreground">Obtain confirmation from the Oracle project owner or Oracle Support that the original request never created a cost.</p>
              <Field label="Confirmation and CostBridge reference"><textarea className="cb-input" maxLength={500}
                value={holdEvidence} disabled={!!sendPending} onChange={(event) => setHoldEvidence(event.target.value)} /></Field>
              <Button type="button" variant="outline" disabled={!!sendPending || holdEvidence.trim().length < 20 || !holdEvidence.includes(historyCost.ref)}
                onClick={releaseHold}>{sendPending === "release" ? "Checking Oracle…" : "Check and clear hold"}</Button>
            </section>}
            <ActivityHistory key={historyCost.id} path={`/erp/cost-transactions/${encodeURIComponent(historyCost.id)}/history`}
              refreshKey={`${historyCost.push_requested_at}/${historyCost.oracle_status}/${historyCost.oracle_check_error}`}
              empty="No detailed events recorded for this cost line." />
          </>}
        </DialogContent>
      </Dialog>
      <Dialog open={!!payload} onOpenChange={(o) => !o && setPayload(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto border-border bg-card">
          <DialogHeader><DialogTitle>{payload?.ref}</DialogTitle>
            <DialogDescription>CostBridge source details and Oracle's saved response.</DialogDescription>
          </DialogHeader>
          {payload && <div className="grid gap-4 rounded-md border border-border p-3 sm:grid-cols-2">
            <Field label="Oracle Unprocessed Transaction Reference"><OracleReference cost={payload} testid="erp-detail-oracle-reference" /></Field>
            <Field label="Original Transaction Reference"><CopyReference value={payload.payload?.OriginalTransactionReference || payload.ref} label="Original transaction reference" /></Field>
            {payload.payload?.BusinessUnit && <Field label="Oracle Business Unit"><span>{payload.payload.BusinessUnit}</span></Field>}
            {payload.payload?.TransactionSource && <Field label="Transaction source"><span>{payload.payload.TransactionSource}</span></Field>}
            {payload.oracle_final_reference && <Field label="Final Oracle Project Cost"><CopyReference value={payload.oracle_final_reference} label="Oracle project cost reference" /></Field>}
            {(payload.payload?.CostBridgeOracleBatch || payload.response?.body?.ExpenditureBatch) && <Field label="Oracle expenditure batch">
              <CopyReference value={payload.payload?.CostBridgeOracleBatch || payload.response.body.ExpenditureBatch} label="Oracle expenditure batch" />
            </Field>}
          </div>}
          {payload?.kind === "project_cost" && <table className="w-full text-sm" aria-label="Cost details sent and returned">
            <thead><tr><th className="cb-th">Field</th><th className="cb-th">CostBridge request</th><th className="cb-th">Oracle response</th></tr></thead>
            <tbody>{COST_COMPARISON_FIELDS.filter(([key]) => payload.payload?.[key] != null || payload.response?.body?.[key] != null)
              .map(([key, label]) => <tr key={key} className="cb-row">
                <th scope="row" className="cb-td text-left font-medium">{label}</th>
                <td className="cb-td">{String(payload.payload?.[key] ?? "—")}</td>
                <td className="cb-td">{String(payload.response?.body?.[key] ?? "—")}</td>
              </tr>)}</tbody>
          </table>}
          <pre className="num max-h-[60vh] overflow-auto rounded-md border border-border bg-muted p-3 text-xs" data-testid="erp-payload-json">{JSON.stringify(payload?.payload, null, 2)}</pre>
          {payload?.response && <pre className="num max-h-40 overflow-auto rounded-md border border-border bg-muted p-3 text-xs text-muted-foreground">{JSON.stringify(payload.response, null, 2)}</pre>}
        </DialogContent>
      </Dialog>
      <Dialog open={!!selectedBatchId} onOpenChange={(open) => !open && setSelectedBatchId(null)}>
        <DialogContent className="w-[calc(100vw-2rem)] max-w-6xl border-border bg-card" data-testid="erp-batch-costs-dialog">
          <DialogHeader><DialogTitle>Oracle references for this push</DialogTitle>
            <DialogDescription>Use Unprocessed Transaction Reference to find the matching cost in Oracle's Manage Unprocessed Costs.</DialogDescription>
          </DialogHeader>
          {selectedBatch && <p className="text-xs text-muted-foreground">Started <ActivityTime value={selectedBatch.started_at} /> · {selectedBatch.count} cost lines · {selectedBatch.ok || 0} accepted</p>}
          {batchError ? <div role="alert" className="space-y-3 text-sm text-destructive">
            <p>{batchError}</p><Button variant="outline" size="sm" onClick={() => { setBatchError(null); setBatchReload((n) => n + 1); }}>Retry loading references</Button>
          </div> : batchCosts === null ? <Loading /> : batchCosts.length === 0 ? <Empty>No cost lines remain linked to this batch. Retried lines may appear under a later batch.</Empty> : <>
            {selectedBatch && batchCosts.length < selectedBatch.count && <p className="text-xs text-muted-foreground">Showing {batchCosts.length} of {selectedBatch.count} lines. Retried lines are linked to their most recent batch.</p>}
            <div className="max-h-[55vh] overflow-auto rounded-md border border-border">
              <table className="w-full" data-testid="erp-batch-cost-table">
                <thead><tr><th className="cb-th">CostBridge reference</th><th className="cb-th"><span className="block">Unprocessed Transaction</span><span className="block">Reference (Oracle)</span></th><th className="cb-th">Project / Task</th><th className="cb-th">Worker / Resource</th><th className="cb-th text-right">Quantity</th><th className="cb-th">Oracle date</th><th className="cb-th">Status</th></tr></thead>
                <tbody>{batchCosts.map((cost) => <tr key={cost.id} className="cb-row">
                  <td className="cb-td"><CopyReference value={cost.ref} label="CostBridge reference" /></td>
                  <td className="cb-td"><OracleReference cost={cost} /></td>
                  <td className="cb-td text-xs">{cost.payload.ProjectNumber} / {cost.payload.TaskNumber}</td>
                  <td className="cb-td num text-xs">{cost.payload.PersonNumber || cost.payload.NonlaborResource || cost.payload.InventoryItemNumber || "—"}</td>
                  <td className="cb-td num text-right">{cost.payload.Quantity ?? "—"} {cost.payload.UnitOfMeasure}</td>
                  <td className="cb-td num text-xs">{cost.payload.ExpenditureItemDate || "—"}</td>
                  <td className="cb-td"><CostStatusBadge status={cost.oracle_status || cost.status} oracleDetails={cost.response} /></td>
                </tr>)}</tbody>
              </table>
            </div>
          </>}
        </DialogContent>
      </Dialog>
    </div>
  );
}
