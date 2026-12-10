import { useCallback, useEffect, useState } from "react";
import { Ellipsis, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useApp } from "@/context/AppContext";
import { usePendingAction } from "@/hooks/usePendingAction";
import { Field, PageHeader, Sel } from "@/components/common";
import { errMsg, today, usd, useApi } from "@/lib/api";
import { bonusTypeNames } from "@/lib/bonusRates";

const RESOURCE_TYPES = [{ value: "labor", label: "Labor" }, { value: "equipment", label: "Equipment" }];
const rateTitle = (type) => type === "labor" ? "Grade or employee override" : "Class or equipment override";
const nextDay = (day) => {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + 1);
  return date.toISOString().slice(0, 10);
};

function RateFields({ value, setValue, hourTypes, disabled, fixedScope = false, prefix }) {
  const field = (key) => ({
    disabled, value: value[key] ?? "", onChange: (event) => setValue({ ...value, [key]: event.target.value }),
  });
  return <>
    <Field label={rateTitle(value.resource_type)}>
      <input {...field("key")} disabled={disabled || fixedScope} className="cb-input" data-testid={prefix + "-key"}
        placeholder={value.resource_type === "labor" ? "Grade or RES:Employee #" : "Class or RES:Asset ID"} required />
    </Field>
    <Field label="Hour type">
      <Sel {...field("hour_type")} disabled={disabled || fixedScope} placeholder="Select hour type" required
        options={hourTypes.filter((h) => h.active !== false || h.code === value.hour_type).map((h) => ({ value: h.code, label: h.name }))} />
    </Field>
    {[["base_rate", "Base $/hr"], ["multiplier", "Multiplier"], ["premium", "Premium $/hr"]].map(([key, label]) =>
      <Field label={label} key={key}>
        <input {...field(key)} className="cb-input num" type="number" min="0" step="any" required
          data-testid={key === "base_rate" ? prefix + "-base" : undefined} />
      </Field>)}
    <Field label="Effective from"><input {...field("effective_from")} className="cb-input" type="date" required /></Field>
    <Field label="Effective through"><input {...field("effective_to")} className="cb-input" type="date" min={value.effective_from} /></Field>
  </>;
}

function AddRate({ type, hourTypes, onAdd, pending }) {
  const defaults = () => ({ resource_type: type, key: "", hour_type: hourTypes.find((h) => h.active !== false)?.code || "", base_rate: 0,
    multiplier: 1, premium: 0, effective_from: today(), effective_to: "" });
  const [value, setValue] = useState(defaults);
  const prefix = "add-rate-" + type;
  return <form className="cb-card mt-4 grid items-end gap-3 p-4 sm:grid-cols-2 xl:grid-cols-4" onSubmit={async (event) => {
    event.preventDefault();
    if (await onAdd(value)) setValue(defaults());
  }}>
    <RateFields value={value} setValue={setValue} hourTypes={hourTypes} disabled={!!pending} prefix={prefix} />
    <Button type="submit" disabled={!value.key.trim() || !value.hour_type || !!pending} data-testid={prefix + "-btn"}>
      <Plus className="mr-1 h-4 w-4" />{pending === prefix ? "Adding rate…" : "Add rate"}
    </Button>
  </form>;
}

function ManageRate({ action, hourTypes, pending, onClose, onSave }) {
  const { rate, mode } = action;
  const [value, setValue] = useState(() => ({
    ...rate,
    effective_from: mode === "replace" ? [today(), nextDay(rate.effective_from)].sort().at(-1) : rate.effective_from,
    effective_to: mode === "retire" ? (rate.effective_to || [today(), rate.effective_from].sort().at(-1)) : rate.effective_to,
  }));
  const title = { edit: "Edit rate", replace: "New effective rate", retire: "End rate", delete: "Delete unused rate" }[mode];
  const description = {
    edit: "Edit the details of a rate that has never been used. Entries keep their saved prices.",
    replace: "Choose when the new price begins. CostBridge ends the previous rate the day before.",
    retire: "The rate stays available for work dated through the end date. Its history is preserved.",
    delete: "CostBridge can remove this rate if it has never been used by an entry.",
  }[mode];
  return <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
    <DialogContent className="max-h-[90vh] overflow-y-auto">
      <DialogHeader><DialogTitle>{title}</DialogTitle><DialogDescription>{description}</DialogDescription></DialogHeader>
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={async (event) => {
        event.preventDefault();
        if (await onSave(value, mode, rate.id)) onClose();
      }}>
        {mode === "retire" && <Field label="Effective through">
          <input className="cb-input" type="date" min={rate.effective_from} value={value.effective_to}
            disabled={!!pending} onChange={(event) => setValue({ ...value, effective_to: event.target.value })} required />
        </Field>}
        {["edit", "replace"].includes(mode) && <RateFields value={value} setValue={setValue}
          hourTypes={hourTypes} disabled={!!pending} fixedScope={mode === "replace"} prefix="edit-rate" />}
        <div className="flex flex-wrap justify-end gap-2 sm:col-span-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={!!pending}>Cancel</Button>
          <Button type="submit" variant={mode === "delete" ? "destructive" : "default"} disabled={!!pending} aria-busy={!!pending}>
            {pending ? "Saving…" : mode === "delete" ? title : "Save rate"}
          </Button>
        </div>
      </form>
    </DialogContent>
  </Dialog>;
}

function HourTypes({ admin }) {
  const api = useApi();
  const { master, reloadMaster } = useApp();
  const { pending, run } = usePendingAction();
  const [form, setForm] = useState(null);
  const add = () => setForm({ resource_type: "labor", code: "", name: "", expenditure_type: "", requires_reason: false, special_approval: false });
  const submit = (event) => {
    event.preventDefault();
    run("hour-type", async () => {
      const { id, ...body } = form;
      try {
        await (id ? api.put("/hour-types/" + id, body) : api.post("/hour-types", body));
        setForm(null);
        await reloadMaster();
        toast.success(id ? "Hour type updated" : "Hour type added");
      } catch (error) { toast.error(errMsg(error)); }
    });
  };
  const remove = (hour) => {
    if (!window.confirm(`Delete the unused hour type "${hour.name}"?`)) return;
    return run("delete-hour-type", async () => {
      try {
        await api.delete("/hour-types/" + hour.id);
        await reloadMaster();
        toast.success("Hour type deleted");
      } catch (error) { toast.error(errMsg(error)); }
    });
  };
  const patch = (values) => setForm({ ...form, ...values });
  return <>
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <p className="text-sm text-muted-foreground">Hour types appear in Planning, entries, and rate cards for the chosen resource.</p>
      {admin && <Button onClick={add} data-testid="add-hour-type"><Plus className="mr-1 h-4 w-4" />Add hour type</Button>}
    </div>
    <div className="cb-card overflow-x-auto">
      <table className="w-full" data-testid="hour-types-table">
        <thead><tr>{["Resource", "Code", "Name", "Oracle expenditure type", "Reason", "Special approval", "Status", ""].map((label) =>
          <th key={label} className="cb-th">{label}</th>)}</tr></thead>
        <tbody>{master.hour_types.map((h) => <tr key={h.id} className="cb-row">
          <td className="cb-td capitalize">{h.resource_type}</td><td className="cb-td num">{h.code}</td>
          <td className="cb-td">{h.name}</td><td className="cb-td">{h.expenditure_type || "Default"}</td>
          <td className="cb-td">{h.requires_reason ? "Required" : "Optional"}</td>
          <td className="cb-td">{h.special_approval ? "Required" : "Standard"}</td>
          <td className="cb-td">{h.active === false ? "Inactive" : "Active"}</td>
          <td className="cb-td">{admin && <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={!!pending} onClick={() => setForm({ ...h })}
              aria-label={`Edit ${h.name} (${h.resource_type})`}>Edit</Button>
            {h.custom && <Button size="sm" variant="ghost" disabled={!!pending} onClick={() => remove(h)}
              aria-label={`Delete ${h.name} (${h.resource_type})`}>Delete</Button>}
          </div>}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {form && <Dialog open onOpenChange={(open) => { if (!open && !pending) setForm(null); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader><DialogTitle>{form.id ? "Edit hour type" : "Add hour type"}</DialogTitle>
          <DialogDescription>Choose a short code and enter the Oracle expenditure type used to classify these hours.</DialogDescription></DialogHeader>
        <form className="grid gap-3 sm:grid-cols-2" onSubmit={submit}>
          <Field label="Resource"><Sel disabled={!!form.id || !!pending} value={form.resource_type} options={RESOURCE_TYPES}
            onChange={(event) => patch({ resource_type: event.target.value, requires_reason: false })} /></Field>
          <Field label="Code"><input className="cb-input uppercase" disabled={!!form.id || !!pending} value={form.code} maxLength={24}
            pattern="[A-Z][A-Z0-9_]{1,23}" required onChange={(event) => patch({ code: event.target.value.toUpperCase() })} /></Field>
          <Field label="Display name"><input className="cb-input" disabled={!!pending} value={form.name} maxLength={100}
            onChange={(event) => patch({ name: event.target.value })} required /></Field>
          <Field label="Oracle expenditure type"><input className="cb-input" disabled={!!pending} value={form.expenditure_type || ""} maxLength={240}
            onChange={(event) => patch({ expenditure_type: event.target.value })} required={!form.id || form.custom} /></Field>
          {form.resource_type === "equipment" && <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="accent-primary" disabled={!!pending} checked={!!form.requires_reason}
              onChange={(event) => patch({ requires_reason: event.target.checked })} />Require a reason
          </label>}
          {form.custom !== false && <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="accent-primary" disabled={!!pending} checked={!!form.special_approval}
              onChange={(event) => patch({ special_approval: event.target.checked })} />Require special approval
          </label>}
          {form.id && form.code !== "REG" && <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="accent-primary" disabled={!!pending} checked={form.active !== false}
              onChange={(event) => patch({ active: event.target.checked })} />Available for new entries
          </label>}
          <div className="flex justify-end gap-2 sm:col-span-2">
            <Button type="button" variant="outline" disabled={!!pending} onClick={() => setForm(null)}>Cancel</Button>
            <Button type="submit" disabled={!!pending}>{pending ? "Saving…" : "Save hour type"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>}
  </>;
}

const BONUS_BASIS = [{ value: "per_day", label: "Fixed per day" }, { value: "per_occurrence", label: "Fixed per occurrence" }, { value: "per_hour", label: "Per hour" }];
const NEW_BONUS_TYPE = "__new_bonus_type__";
const blankBonus = () => ({ bonus_type: "", basis: "per_day", amount: "", effective_from: today(), effective_to: "" });

const BonusRates = ({ admin }) => {
  const api = useApi();
  const { master, reloadMaster } = useApp();
  const { pending, run } = usePendingAction();
  const [form, setForm] = useState(blankBonus);
  const [name, setName] = useState("");
  const [error, setError] = useState(null);
  const rows = master.bonus_rates || [];
  const types = bonusTypeNames(master.lookups, rows);
  const createType = form.bonus_type === NEW_BONUS_TYPE;
  const label = (createType ? name : form.bonus_type).trim().replace(/\s+/g, " ");
  const edit = (row) => {
    setError(null);
    setForm({ ...row, effective_to: row.effective_to || "" });
  };
  const patch = (values) => { setError(null); setForm((previous) => ({ ...previous, ...values })); };
  const overlap = rows.find((row) => row.id !== form.id && row.bonus_type.toLowerCase() === label.toLowerCase()
    && (!row.effective_to || row.effective_to >= form.effective_from)
    && (!form.effective_to || row.effective_from <= form.effective_to));
  const conflicting = overlap || rows.find((row) => row.id === error?.rate_id);
  const save = (event) => {
    event.preventDefault();
    if (conflicting) return;
    return run("save", async () => {
      const { id, basis, amount, effective_from, effective_to } = form;
      const body = { bonus_type: label, basis, amount: Number(amount), effective_from, effective_to: effective_to || null };
      try {
        await (id ? api.put(`/bonus-rates/${id}`, body) : api.post("/bonus-rates", { ...body, create_type: createType }));
        await reloadMaster();
        setForm(blankBonus()); setName(""); setError(null);
        toast.success("Bonus rate saved");
      } catch (e) { setError({ message: errMsg(e), rate_id: e.response?.data?.detail?.rate_id }); }
    });
  };
  const remove = (row) => {
    if (!window.confirm(`Delete the unused "${row.bonus_type}" rate starting ${row.effective_from}?`)) return;
    return run("delete", async () => {
      try {
        await api.delete(`/bonus-rates/${row.id}`);
        if (form.id === row.id) {
          setForm(blankBonus());
          setError(null);
        }
        await reloadMaster();
        toast.success("Bonus rate deleted");
      } catch (error) { toast.error(errMsg(error)); }
    });
  };
  return (
    <div className="cb-card space-y-4 p-4">
      <div className="overflow-x-auto"><table className="w-full" data-testid="bonus-rates-table">
        <thead><tr><th className="cb-th">Bonus type</th><th className="cb-th">Basis</th><th className="cb-th">Amount</th>
          <th className="cb-th">From</th><th className="cb-th">To</th>{admin && <th className="cb-th">Action</th>}</tr></thead>
        <tbody>{rows.map((b) => (
          <tr key={b.id} className="cb-row"><td className="cb-td">{b.bonus_type}</td>
            <td className="cb-td">{BONUS_BASIS.find((basis) => basis.value === b.basis)?.label || b.basis}</td>
            <td className="cb-td num">{usd(b.amount)}</td><td className="cb-td whitespace-nowrap">{b.effective_from}</td>
            <td className="cb-td whitespace-nowrap">{b.effective_to || "Open-ended"}</td>
            {admin && <td className="cb-td"><div className="flex gap-2">
              <Button variant="outline" size="sm" type="button" disabled={!!pending}
                onClick={() => edit(b)} aria-label={`Edit ${b.bonus_type} bonus from ${b.effective_from}`}>Edit</Button>
              <Button variant="ghost" size="sm" type="button" disabled={!!pending}
                onClick={() => remove(b)} aria-label={`Delete ${b.bonus_type} bonus from ${b.effective_from}`}>Delete</Button>
            </div></td>}</tr>
        ))}</tbody>
      </table></div>
      {admin && <form className="space-y-3 border-t pt-4" onSubmit={save} aria-label="Bonus rate">
        <h3 className="font-semibold">{form.id ? `Edit ${form.bonus_type} bonus rate` : "Add a bonus rate"}</h3>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          {form.id ? <Field label="Bonus type"><input className="cb-input" aria-label="Bonus type" required maxLength={100}
            value={form.bonus_type} disabled={!!pending} onChange={(event) => patch({ bonus_type: event.target.value })} /></Field>
            : <Field label="Bonus type"><Sel aria-label="Bonus type" value={form.bonus_type} placeholder="Select" disabled={!!pending}
              onChange={(e) => patch({ bonus_type: e.target.value })}
              options={[...types.map((type) => ({ value: type, label: type })), { value: NEW_BONUS_TYPE, label: "Add a new bonus type" }]} /></Field>}
          {createType && <Field label="New bonus name"><input className="cb-input" aria-label="New bonus name" required maxLength={100}
            disabled={!!pending} value={name} onChange={(event) => { setName(event.target.value); setError(null); }} /></Field>}
          <Field label="Basis"><Sel aria-label="Basis" value={form.basis} options={BONUS_BASIS} disabled={!!pending}
            onChange={(e) => patch({ basis: e.target.value })} /></Field>
          <Field label="Amount"><input type="number" className="cb-input" aria-label="Bonus amount" required min="0" step="0.01"
            value={form.amount} disabled={!!pending} onChange={(e) => patch({ amount: e.target.value })} /></Field>
          <Field label="Effective from"><input type="date" className="cb-input" aria-label="Effective from" required
            value={form.effective_from} disabled={!!pending} onChange={(e) => patch({ effective_from: e.target.value })} /></Field>
          <Field label="Effective to (optional)"><input type="date" className="cb-input" aria-label="Effective to" min={form.effective_from}
            value={form.effective_to} disabled={!!pending} onChange={(e) => patch({ effective_to: e.target.value })} /></Field>
        </div>
        {form.id && <p className="text-sm text-muted-foreground">Renaming updates all rates for this type. Types already used in entries keep their name.</p>}
        {conflicting && <div role="alert" className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm">
          <p>{conflicting.bonus_type} already has a rate from {conflicting.effective_from} to {conflicting.effective_to || "open-ended"}.
            Edit that rate or choose dates outside its period.</p>
          <Button type="button" variant="outline" size="sm" disabled={!!pending} onClick={() => edit(conflicting)}>Edit existing rate</Button>
        </div>}
        {error && !conflicting && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={!!pending || !label || !!conflicting || form.amount === "" || !form.effective_from}
            data-testid="add-bonus-rate-btn">{!form.id && <Plus className="mr-1 h-4 w-4" />}
            {pending ? "Saving…" : form.id ? "Save changes" : "Add bonus rate"}</Button>
          {form.id && <Button type="button" variant="outline" disabled={!!pending} onClick={() => { setForm(blankBonus()); setError(null); }}>Cancel edit</Button>}
        </div>
      </form>}
      <p className="text-sm text-muted-foreground">The work date determines which bonus rates appear in Labor Entry. Both dates are included. Leave the end date blank for an ongoing rate.</p>
    </div>
  );
};


export default function RateCards() {
  const api = useApi();
  const { me, master, reloadMaster } = useApp();
  const admin = me.role === "admin";
  const editor = admin || me.role === "master_data_admin";
  const [rates, setRates] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [action, setAction] = useState(null);
  const [showEnded, setShowEnded] = useState(false);
  const { pending, run } = usePendingAction();
  const load = useCallback(async () => {
    try { setRates((await api.get("/rate-cards")).data); setLoadError(null); }
    catch (error) { setLoadError(errMsg(error)); }
  }, [api]);
  useEffect(() => { load(); }, [load]);
  const setSource = (type, source) => run("source-" + type, async () => {
    try {
      await api.patch("/settings/rate-source/" + type, { source });
      await reloadMaster();
      toast.success("Rate source updated");
    } catch (error) { toast.error(errMsg(error)); }
  });
  const save = (value, mode, id) => run(mode === "add" ? "add-rate-" + value.resource_type : id, async () => {
    const { resource_type, key, hour_type, effective_from, effective_to, base_rate, multiplier, premium } = value;
    const body = { resource_type, key, hour_type, effective_from, effective_to: effective_to || null,
      base_rate: Number(base_rate), multiplier: Number(multiplier), premium: Number(premium) };
    try {
      if (mode === "delete") await api.delete("/rate-cards/" + id);
      else if (mode === "add" || mode === "replace") await api.post("/rate-cards", body, mode === "replace" ? { params: { replaces: id } } : undefined);
      else await api.put("/rate-cards/" + id, body);
      await load();
      toast.success(mode === "delete" ? "Rate deleted" : "Rate saved");
      return true;
    } catch (error) { toast.error(errMsg(error)); return false; }
  });
  const table = (type) => {
    const hts = master.hour_types.filter((h) => h.resource_type === type);
    const rows = rates.filter((r) => r.resource_type === type && (showEnded || !r.effective_to || r.effective_to >= today()))
      .sort((a, b) => a.key.localeCompare(b.key) || a.hour_type.localeCompare(b.hour_type) || b.effective_from.localeCompare(a.effective_from));
    const source = master.settings.rate_source?.[type] || "app";
    return <>
      <section className="cb-card mb-4 space-y-2 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="mr-2 text-sm font-medium">Rate source</span>
          {[["app", "App-maintained"], ["erp", "Oracle-priced"]].map(([key, label]) => <Button key={key} size="sm"
            disabled={!admin || !!pending || source === key} variant={source === key ? "secondary" : "outline"}
            aria-pressed={source === key} aria-busy={pending === "source-" + type} onClick={() => setSource(type, key)}
            className={source === key ? "border border-primary/40 text-primary disabled:opacity-100" : ""}
            data-testid={"rate-source-" + type + "-" + key}>{label}</Button>)}
        </div>
        <p className="text-sm text-muted-foreground">{source === "erp"
          ? "Oracle calculates usage costs during import. Rates here are for CostBridge estimates."
          : "CostBridge calculates usage costs from the rates below for the work date and sends Oracle the approved amount."}</p>
        <p className="text-xs text-muted-foreground">Approved pricing is preserved. If the rate source changes during approval, return the entry for resubmission.</p>
      </section>
      <label className="mb-3 flex items-center gap-2 text-sm"><input type="checkbox" className="accent-primary"
        checked={showEnded} onChange={(event) => setShowEnded(event.target.checked)} />Show ended rates</label>
      {loadError && <p className="mb-3 text-sm text-destructive" role="alert">{loadError} <button type="button" className="underline" onClick={load}>Retry</button></p>}
      <div className="cb-card overflow-x-auto">
        <table className="w-full" data-testid={"rate-table-" + type}>
          <thead><tr>{[type === "labor" ? "Grade / employee" : "Class / asset", "Hour type", "Base $/hr", "Multiplier", "Premium $/hr", "Effective rate", "From", "Through", ""]
            .map((label) => <th key={label} className="cb-th">{label}</th>)}</tr></thead>
          <tbody>{rows.map((rate) => {
            const hourName = hts.find((h) => h.code === rate.hour_type)?.name || rate.hour_type;
            return <tr className="cb-row" key={rate.id}>
              <td className="cb-td">{rate.key}</td><td className="cb-td">{hourName}</td>
              <td className="cb-td num">{usd(rate.base_rate)}</td><td className="cb-td num">{rate.multiplier}</td><td className="cb-td num">{usd(rate.premium)}</td>
              <td className="cb-td num font-medium">{usd(rate.base_rate * rate.multiplier + rate.premium)}/hr</td>
              <td className="cb-td num text-xs">{rate.effective_from}</td><td className="cb-td num text-xs">{rate.effective_to || "Open"}</td>
              <td className="cb-td">{editor && <DropdownMenu>
                <DropdownMenuTrigger asChild><Button size="sm" variant="ghost" disabled={!!pending}
                  aria-label={"Manage " + rate.key + " " + hourName + " rate"}><Ellipsis className="h-4 w-4" /></Button></DropdownMenuTrigger>
                <DropdownMenuContent align="end">{[["edit", "Edit rate"], ["replace", "New effective rate"], ["retire", "End rate"],
                  ["delete", "Delete unused rate"]].map(([mode, label]) =>
                  <DropdownMenuItem key={mode} onSelect={() => setAction({ rate, mode })}>{label}</DropdownMenuItem>)}</DropdownMenuContent>
              </DropdownMenu>}</td>
            </tr>;
          })}</tbody>
        </table>
        {!rows.length && !loadError && <p className="p-4 text-sm text-muted-foreground">No rates in this view.</p>}
      </div>
      {editor && <AddRate type={type} hourTypes={hts} onAdd={(value) => save(value, "add")} pending={pending} />}
    </>;
  };

  return <div>
    <PageHeader eyebrow="Setup / Master data" title="Rate Cards" desc="Set how hours and bonuses are priced. The hourly rate is the base rate multiplied by the multiplier, plus any premium." />
    <Tabs defaultValue="labor">
      <TabsList className="mb-6 h-auto flex-wrap justify-start">
        <TabsTrigger value="labor" data-testid="rates-tab-labor">Labor</TabsTrigger>
        <TabsTrigger value="equipment" data-testid="rates-tab-equipment">Equipment</TabsTrigger>
        <TabsTrigger value="hours" data-testid="rates-tab-hours">Hour types</TabsTrigger>
        <TabsTrigger value="bonus" data-testid="rates-tab-bonus">Bonuses</TabsTrigger>
        <TabsTrigger value="materials" data-testid="rates-tab-materials">Material cost</TabsTrigger>
      </TabsList>
      <TabsContent value="labor">{table("labor")}</TabsContent>
      <TabsContent value="equipment">{table("equipment")}</TabsContent>
      <TabsContent value="hours"><HourTypes admin={admin} /></TabsContent>
      <TabsContent value="bonus"><BonusRates admin={editor} /></TabsContent>
      <TabsContent value="materials">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-muted-foreground">Material cost comes from the item record in Master Data.</p>
          {editor && master.settings.source_modes?.items !== "erp" && <Button asChild>
            <Link to="/master/items?add_item=1"><Plus className="mr-1 h-4 w-4" />Add material item</Link>
          </Button>}
        </div>
        <div className="cb-card overflow-x-auto">
          <table className="w-full" data-testid="item-cost-table">
            <thead><tr><th className="cb-th">Item</th><th className="cb-th">Description</th><th className="cb-th">UOM</th><th className="cb-th text-right">Unit cost</th><th className="cb-th">Source</th>{editor && <th className="cb-th">Action</th>}</tr></thead>
            <tbody>{master.items.map((i) => <tr key={i.id} className="cb-row">
              <td className="cb-td num text-xs">{i.number}</td><td className="cb-td">{i.description}</td><td className="cb-td">{i.uom}</td>
              <td className="cb-td num text-right">{i.unit_cost == null ? "Price pending" : usd(i.unit_cost)}</td><td className="cb-td text-xs capitalize text-muted-foreground">{i.source}</td>
              {editor && <td className="cb-td"><Button variant="outline" size="sm" asChild>
                <Link to={"/master/items?" + new URLSearchParams({ manage_item: i.id })}>
                  {i.source === "oracle" ? "View item" : "Manage item"}
                </Link>
              </Button></td>}
            </tr>)}</tbody>
          </table>
        </div>
      </TabsContent>
    </Tabs>
    {action && <ManageRate key={action.mode + "-" + action.rate.id} action={action} pending={pending}
      hourTypes={master.hour_types.filter((h) => h.resource_type === action.rate.resource_type)} onClose={() => setAction(null)} onSave={save} />}
  </div>;
}
