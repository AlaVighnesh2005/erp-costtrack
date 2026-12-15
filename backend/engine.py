"""Costing + validation + approval routing engine shared by labor, equipment and material."""
from collections import defaultdict
from datetime import date
from sqlalchemy import select, or_, func
from backend.cost_queries import active_conditions, material_plan_units, material_plan_usage, material_plans_for_date, material_usage, number
try:
    from backend.core import db, tables
except ModuleNotFoundError:
    from core import db, tables

DEFAULT_SETTINGS = {
    "id": "global",
    "rate_source": {"labor": "app", "equipment": "app"},
    "budget_behavior": "warning",
    "budget_warning_pct": 90,
    "tolerance_pct": {"labor": 15, "equipment": 15, "material": 10},
    "tolerance_behavior": "warning",
    "auto_approval": "step1",
    "special_hour_types": ["DOWN", "MAINT"],
    "special_on_wastage": True,
    "special_approver_role": "cost_controller",
    "currency": "USD",
    "oracle": {
        "transaction_source": "External Time Entry System",
        "document": {"labor": "Timecard", "equipment": "Equipment Usage", "material": "Material Issues"},
        "document_entry": {"labor": "Straight Time", "equipment": "Equipment", "material": "Material"},
        "labor_uom": "Hours", "equipment_uom": "Hours",
    },
}

# ---------------------------------------------------------------------------
# Oracle Fusion PPM mapping rules (single source of truth).
# Used by build_cost_transactions() below AND by server._prepare_cost_payload_for_oracle(),
# so lines that were already queued with old payloads are healed at push time.
# ---------------------------------------------------------------------------
ORACLE_TIME_ENTRY_SOURCE = "External Time Entry System"
ORACLE_TIME_ENTRY_DOCUMENT = "Timecard"            # the only Document this source accepts
ORACLE_LABOR_DOCUMENT_ENTRY = "Straight Time"      # verified live (labor, HTTP 201)
# Legacy queue labels. A name's presence in Oracle does not verify its class/UOM
# compatibility. Explicit nonlabor routing replaces these labels before POST.
ORACLE_EXPENDITURE_TYPES = {
    "labor": "Professional",
    "equipment": "11 00 00 Equipment",
    "material": "NEB-Material",
}
# Types accepted unchanged for non-labor kinds; anything else (e.g. "Equipment - Active", "Material") is replaced.
ORACLE_VALID_NONLABOR_EXPENDITURE_TYPES = {
    "equipment": frozenset({"11 00 00 Equipment"}),
    "material": frozenset({"NEB-Material"}),
}


def oracle_payload_kind(payload: dict) -> str | None:
    """Classify a stored cost payload: labor / equipment / material (None if unrecognisable)."""
    if str(payload.get("PersonNumber") or "").strip():
        return "labor"
    if str(payload.get("NonlaborResource") or "").strip():
        return "equipment"
    if str(payload.get("InventoryItemNumber") or "").strip():
        return "material"
    return None


def resolve_expenditure_type(kind: str, raw) -> str:
    """Return an Oracle-valid Expenditure Type for the cost kind."""
    value = raw.strip() if isinstance(raw, str) else ""
    default = ORACLE_EXPENDITURE_TYPES[kind]
    if kind == "labor":
        # Unchanged behaviour: CostBridge labels and raw hour codes collapse to the verified labor type.
        if not value or value.startswith("Labor - ") or value.upper() in ("REG", "OT"):
            return default
        return value
    return value if value in ORACLE_VALID_NONLABOR_EXPENDITURE_TYPES[kind] else default


def resolve_document(kind: str, transaction_source: str | None, document, document_entry) -> tuple[str, str]:
    """Document / Document Entry pair that Oracle Unprocessed Costs accepts."""
    if kind == "labor":
        if not document or document in ("Time Cards", "Labor"):
            document = ORACLE_TIME_ENTRY_DOCUMENT
        if not document_entry or document_entry in ("Labor", "Timecard"):
            document_entry = ORACLE_LABOR_DOCUMENT_ENTRY
        return document, document_entry
    # Labor routing cannot be reused for nonlabor. Push-time mapping selects the
    # source/document/entry explicitly enabled for each kind and Business Unit.
    return document, document_entry


def apply_oracle_line_rules(prepared: dict, transaction_source: str | None, bu_config: dict | None, oracle_settings: dict | None) -> dict:
    """Pure (no I/O) normalisation of Document, DocumentEntry, ExpenditureType and
    NonlaborResourceOrganization for one outbound cost line. Returns the same dict."""
    bu_config, oracle_settings = bu_config or {}, oracle_settings or {}
    kind = oracle_payload_kind(prepared)
    if kind is None:
        return prepared  # the Oracle adapter rejects it with a clear error
    if kind == "labor":
        document = bu_config.get("labor_document") or prepared.get("Document") or (oracle_settings.get("document") or {}).get("labor")
        entry = bu_config.get("labor_document_entry") or prepared.get("DocumentEntry") or (oracle_settings.get("document_entry") or {}).get("labor")
    else:
        document = prepared.get("Document") or (oracle_settings.get("document") or {}).get(kind)
        entry = prepared.get("DocumentEntry") or (oracle_settings.get("document_entry") or {}).get(kind)
    prepared["Document"], prepared["DocumentEntry"] = resolve_document(kind, transaction_source, document, entry)
    prepared["ExpenditureType"] = prepared.get("CostBridgeHourExpenditureType") or resolve_expenditure_type(kind, prepared.get("ExpenditureType"))
    return prepared


PENDING = ["pending_step1", "pending_special", "pending_step2"]


async def plan_rows(plan: dict, rtype: str) -> list[dict]:
    """Expected timesheet rows (one per resource x hour type) from a published crew plan."""
    hours = tables.hour_types
    order = [h["code"] for h in await db.all(select(hours).where(hours.c.resource_type == rtype,
        hours.c.active.is_(True)).order_by(hours.c["order"], hours.c.code))]
    rows = []
    for ln in plan["lines"]:
        if ln.get("resource_type") != rtype:
            continue
        for code in order:
            h = ln["hours"].get(code)
            if h:
                rows.append({"resource_number": ln["resource_number"], "hour_type": code, "planned_hours": h, "hours": h,
                             "present": True, "plan_line": True})
    return rows


async def _apply_plan(tx: dict) -> bool:
    """Server-side plan comparison: planned hours come from the published plan, never the client. Returns unmodified flag."""
    for ln in tx["lines"]:
        ln["plan_line"], ln["planned_hours"] = False, None
    if tx["type"] == "material" or tx.get("mode") != "plan" or not tx.get("plan_id"):
        return False
    plan = await db.one(select(tables.plans).where(tables.plans.c['id'] == tx['plan_id'], tables.plans.c['kind'] == 'crew', tables.plans.c['status'] == 'published', tables.plans.c['project_number'] == tx['project_number'], tables.plans.c['task_number'] == tx['task_number'], tables.plans.c['crew_id'] == tx.get('crew_id'), tables.plans.c['start_date'] <= tx['date'], tables.plans.c['end_date'] >= tx['date']))
    if not plan:
        return False
    expected = {(r["resource_number"], r["hour_type"]): r["planned_hours"] for r in await plan_rows(plan, tx["type"])}
    seen = set()
    for ln in tx["lines"]:
        k = (ln["resource_number"], ln["hour_type"])
        if k in expected and k not in seen:
            ln["plan_line"], ln["planned_hours"] = True, expected[k]
            seen.add(k)
    return (seen == set(expected) and len(tx["lines"]) == len(expected)
            and all(ln["present"] and ln["hours"] == ln["planned_hours"] for ln in tx["lines"]))


async def get_settings(*, lock=False) -> dict:
    query = select(tables.settings).where(tables.settings.c.id == "global")
    s = await db.one(query.with_for_update(read=True) if lock else query)
    return s or DEFAULT_SETTINGS


def step_roles(status: str, s: dict) -> list[str]:
    return {
        "pending_step1": ["project_manager", "admin"],
        "pending_special": [s.get("special_approver_role", "cost_controller"), "admin"],
        "pending_step2": ["cost_controller", "admin"],
    }.get(status, [])


def effective_hour_rate(card):
    return round(card["base_rate"] * card.get("multiplier", 1) + card.get("premium", 0), 2)


async def price(tx: dict, item_costs=None) -> dict:
    t = tx["type"]
    tc = cost = 0.0
    if t in ("labor", "equipment"):
        rmap = {}
        rates = tables.rate_cards
        query = select(rates).where(rates.c.resource_type == t, rates.c.effective_from <= tx["date"],
            or_(rates.c.effective_to.is_(None), rates.c.effective_to >= tx["date"]),
            rates.c.hour_type.in_({line["hour_type"] for line in tx["lines"]})).limit(5000)
        for r in await db.all(query.with_for_update(read=True)):
            k = (r["key"], r["hour_type"])
            if k not in rmap or r["effective_from"] > rmap[k]["effective_from"]:
                rmap[k] = r
        coll = tables.employees if t == "labor" else tables.equipment
        res = {r["number"]: r for r in await db.all(select(coll).where(coll.c.number.in_({line["resource_number"] for line in tx["lines"]})).limit(20000))}
        for ln in tx["lines"]:
            r = res.get(ln["resource_number"], {})
            ln["resource_name"] = r.get("name", ln.get("resource_name", ln["resource_number"]))
            key = r.get("grade") if t == "labor" else r.get("cls")
            # rate lookup order: named resource override -> grade/class
            rc = rmap.get((f"RES:{ln['resource_number']}", ln["hour_type"])) or rmap.get((key, ln["hour_type"]))
            rate = effective_hour_rate(rc) if rc else 0.0
            ln["present"] = ln.get("present", True)
            hrs = float(ln.get("hours") or 0) if ln["present"] else 0.0
            ln.update(hours=hrs, rate=rate, rate_key=key, rate_card_id=rc.get("id") if rc else None,
                      rate_missing=rc is None, cost=round(hrs * rate, 2))
            tc += hrs
            cost += ln["cost"]
        bonus = round(sum(float(b.get("amount") or 0) for b in tx.get("bonuses", [])), 2)
        tx["totals"] = {"qty": round(tc, 2), "uom": "hrs", "cost": round(cost + bonus, 2), "bonus": bonus}
    else:
        items = {i["number"]: i for i in await db.all(select(tables.items).where(tables.items.c.number.in_({line["item_number"] for line in tx["lines"]})).limit(10000))}
        if item_costs is not None:
            items = {number: {**items.get(number, {}), **item} for number, item in item_costs.items()}
        uoms = set()
        for ln in tx["lines"]:
            it = items.get(ln["item_number"], {})
            issued, wasted, returned = (float(ln.get(k) or 0) for k in ("qty_issued", "qty_wasted", "qty_returned"))
            consumed = max(issued - returned, 0)
            unit = float(it["unit_cost"]) if it.get("unit_cost") is not None else None
            ln.update(item_name=it.get("description", ln["item_number"]), uom=it.get("uom", ""), unit_cost=unit,
                      unit_cost_missing=unit is None,
                      qty_issued=issued, qty_wasted=wasted, qty_returned=returned, qty_consumed=consumed,
                      cost=round(consumed * (unit or 0), 2), wastage_cost=round(wasted * (unit or 0), 2))
            uoms.add(ln["uom"])
            tc += consumed
            cost += ln["cost"]
        tx["totals"] = {"qty": round(tc, 2), "uom": uoms.pop() if len(uoms) == 1 else "mixed", "cost": round(cost, 2)}
    return tx


def _budget_status(pct: float, warn: float) -> str:
    return "exceeded" if pct > 100 else "warning" if pct >= warn else "ok"


def _merge_material_usage(usage, preceding_entries, *, start=None, end=None):
    for entry in preceding_entries:
        if (start and entry["date"] < start) or (end and entry["date"] > end):
            continue
        for line in entry["lines"]:
            item = line["item_number"]
            usage[item] = usage.get(item, 0) + line["qty_consumed"]
    return usage


async def _budget_check(tx: dict, s: dict, preceding_entries=()) -> dict:
    t, warn = tx["type"], s.get("budget_warning_pct", 90)
    checks = []
    budgets = await db.all(select(tables.budgets).where(tables.budgets.c.project_number == tx['project_number'],
        tables.budgets.c.task_number == tx['task_number'], tables.budgets.c.resource_type == t))
    if t in ("labor", "equipment"):
        b = next(iter(budgets), None)
        if b:
            prior = await db.scalar(select(func.coalesce(func.sum(number(tables.transactions.c.totals["qty"])), 0.0))
                                    .where(*active_conditions(tx)))
            prior += sum(entry["totals"]["qty"] for entry in preceding_entries)
            after = prior + tx["totals"]["qty"]
            pct = after / b["qty"] * 100 if b["qty"] else 0
            checks.append({"label": f"{t.title()} hours", "budget": b["qty"], "prior": round(prior, 2), "this": tx["totals"]["qty"],
                           "after": round(after, 2), "pct": round(pct, 1), "uom": "hrs", "status": _budget_status(pct, warn)})
    else:
        by_item = {b["item_number"]: b for b in budgets}
        prior_usage = await material_usage(tx, database=db) if budgets else {}
        _merge_material_usage(prior_usage, preceding_entries)
        for item in {ln["item_number"] for ln in tx["lines"]}:
            b = by_item.get(item)
            if not b:
                continue
            prior = prior_usage.get(item, 0)
            this = sum(ln["qty_consumed"] for ln in tx["lines"] if ln["item_number"] == item)
            after = prior + this
            pct = after / b["qty"] * 100 if b["qty"] else 0
            checks.append({"label": item, "budget": b["qty"], "prior": round(prior, 2), "this": round(this, 2), "after": round(after, 2),
                           "pct": round(pct, 1), "uom": b.get("uom", ""), "status": _budget_status(pct, warn)})
    order = ["ok", "warning", "exceeded"]
    status = max((c["status"] for c in checks), key=order.index) if checks else "no_budget"
    return {"checks": checks, "status": status, "behavior": s["budget_behavior"],
            "blocked": status == "exceeded" and s["budget_behavior"] == "stop"}


async def _tolerance_check(tx: dict, s: dict, preceding_entries=()) -> dict:
    t = tx["type"]
    tol = s["tolerance_pct"].get(t, 10)
    breach = False
    if t in ("labor", "equipment"):
        for ln in tx["lines"]:
            p = ln.get("planned_hours")
            if p is None:
                ln["tolerance_status"], ln["vs_plan_pct"] = "unplanned", None
            elif not ln["present"]:
                ln["tolerance_status"], ln["vs_plan_pct"] = "absent", None
            else:
                dev = (ln["hours"] - p) / p * 100 if p else (100.0 if ln["hours"] > 0 else 0.0)
                ln["vs_plan_pct"] = round(dev, 1)
                ln["tolerance_status"] = "matches" if ln["hours"] == p else "within" if abs(dev) <= tol else "breach"
                breach = breach or ln["tolerance_status"] == "breach"
    else:
        breach = await _material_tolerance(tx, tol, preceding_entries)
    has_plan = any(ln.get("tolerance_status") not in (None, "unplanned", "plan_review") for ln in tx["lines"])
    return {"pct": tol, "breach": breach, "has_plan": has_plan, "behavior": s["tolerance_behavior"],
            "needs_review": any(ln.get("tolerance_status") == "plan_review" for ln in tx["lines"]),
            "blocked": breach and s["tolerance_behavior"] == "stop"}


async def _material_tolerance(tx, tolerance, preceding_entries):
    plans = await material_plans_for_date(tx["project_number"], tx["task_number"], tx["date"], database=db)
    candidates = defaultdict(list)
    quantities = {}
    for plan in plans:
        planned = defaultdict(float)
        for line in plan["lines"]:
            if line.get("planned_qty"):
                planned[line["item_number"]] += line["planned_qty"]
        quantities[plan["id"]] = planned
        for item in planned:
            candidates[item].append(plan)
    checks = defaultdict(list)
    for line in tx["lines"]:
        matches = candidates[line["item_number"]]
        if len(matches) == 1:
            checks[matches[0]["id"]].append(line)
        else:
            line.update(planned_qty=None, vs_plan_pct=None, tolerance_status="plan_review" if matches else "unplanned")
    breach = False
    for plan in plans:
        lines = checks.get(plan["id"])
        if not lines:
            continue
        units = material_plan_units(plan)
        items = {line["item_number"] for line in lines}
        recorded = await material_plan_usage(plan, items=items, exclude_entry=tx.get("id"),
                                             with_context=True, database=db)
        earlier = defaultdict(float)
        for entry in preceding_entries:
            for line in entry["lines"]:
                if line.get("material_plan_id") == plan["id"]:
                    earlier[line["item_number"], line.get("uom")] += line["qty_consumed"]
        used_on_entry = defaultdict(float)
        for line in lines:
            item, unit = line["item_number"], line.get("uom")
            p = quantities[plan["id"]][item]
            history = recorded.get(item, {})
            known_units = {value for value in (history.get("units") or []) if value}
            known_units.update(prior_unit for (number_, prior_unit), qty in earlier.items()
                               if number_ == item and prior_unit and qty)
            if ((units.get(item) and units[item] != unit) or known_units - {unit} or history.get("needs_review")):
                line.update(planned_qty=None, vs_plan_pct=None, tolerance_status="plan_review")
                continue
            used_on_entry[item] += line["qty_consumed"]
            used = (history.get("qty") or 0) + earlier[item, unit] + used_on_entry[item]
            dev = (used - p) / p * 100
            line.update(material_plan_id=plan["id"], planned_qty=p, period_used=round(used, 2), vs_plan_pct=round(dev, 1),
                        tolerance_status="breach" if dev > tolerance else "within")
            breach |= line["tolerance_status"] == "breach"
    return breach


def missing_rate_errors(tx: dict, rate_source: str | None) -> list[str]:
    if tx["type"] == "material":
        return [f"{line['item_number']}: verify the unit cost for {tx['date']} before charging this item."
                for line in tx["lines"] if (line.get("qty_consumed") or 0) > 0 and (
                    line.get("unit_cost") is None or line.get("unit_cost_missing") is True
                    or (line["unit_cost"] == 0 and line.get("unit_cost_missing") is not False))]
    if rate_source != "app" or tx["type"] not in ("labor", "equipment"):
        return []
    return [f"{line['resource_number']} {line['hour_type']}: ask your rate administrator to set a Rate Card for {tx['date']}."
            for line in tx["lines"] if line.get("present", True) and (line.get("hours") or 0) > 0 and line.get("rate_missing") is True]


def verified_zero_rate(tx: dict, reference: str) -> bool:
    prefix = f"CB-{tx['ref']}-"
    number = reference.removeprefix(prefix) if reference.startswith(prefix) else ""
    if not number.isascii() or not number.isdecimal() or len(number) > len(str(len(tx["lines"]))):
        return False
    index = int(number) - 1
    if not 0 <= index < len(tx["lines"]):
        return False
    line = tx["lines"][index]
    if tx["type"] == "material":
        unit = line.get("unit_cost")
        return line.get("cost") == 0 and unit is not None and (unit > 0 or line.get("unit_cost_missing") is False)
    return line.get("cost") == 0 and (
        line.get("rate_missing") is False or bool(line.get("rate_card_id")))


async def validate(tx: dict, item_costs=None, *, preceding_entries=(), settings=None) -> dict:
    s = settings if settings is not None else await get_settings()
    await price(tx, item_costs=item_costs)
    unmodified = await _apply_plan(tx)
    t = tx["type"]
    budget = await _budget_check(tx, s, preceding_entries)
    tolerance = await _tolerance_check(tx, s, preceding_entries)
    rate_source = s["rate_source"].get(t)
    errors = missing_rate_errors(tx, rate_source)
    reasons = []
    if t in ("labor", "equipment"):
        hours = tables.hour_types
        hour_types = {row["code"]: row for row in await db.all(select(hours).where(hours.c.resource_type == t,
            hours.c.code.in_({line["hour_type"] for line in tx["lines"]})))}
        for ln in tx["lines"]:
            hour = hour_types.get(ln["hour_type"], {})
            if t == "equipment" and hour.get("requires_reason") and ln["hours"] > 0 and not ln.get("reason_code"):
                errors.append(f"{ln['resource_number']} {ln['hour_type']}: reason code is required")
            if ln["hours"] > 0 and (hour.get("special_approval") or t == "equipment" and ln["hour_type"] in s["special_hour_types"]):
                reasons.append(f"{ln['resource_number']} {ln['hour_type']} {ln['hours']}h ({ln.get('reason_code') or 'no reason'})")
    if t == "material":
        for ln in tx["lines"]:
            if ln["qty_issued"] <= 0:
                errors.append(f"{ln['item_number']}: quantity issued must be greater than 0")
            if ln["qty_wasted"] + ln["qty_returned"] > ln["qty_issued"]:
                errors.append(f"{ln['item_number']}: wasted + returned cannot exceed issued")
            if ln["qty_wasted"] > 0:
                if not ln.get("reason_code"):
                    errors.append(f"{ln['item_number']}: reason code is required for wastage")
                if s.get("special_on_wastage"):
                    reasons.append(f"{ln['item_number']} wastage {ln['qty_wasted']} {ln['uom']} ({ln.get('reason_code') or 'no reason'})")
    if t in ("labor", "equipment"):
        per = {}
        for ln in tx["lines"]:
            per[ln["resource_number"]] = per.get(ln["resource_number"], 0) + ln["hours"]
        errors += [f"{r}: {h}h in one day exceeds 24h" for r, h in per.items() if h > 24]
    if t == "labor" and tx.get("bonuses"):
        bonus = tables.bonus_rates
        wanted = {b["bonus_type"] for b in tx["bonuses"]}
        brs = {}
        for rate in await db.all(select(bonus).where(bonus.c.bonus_type.in_(wanted), bonus.c.effective_from <= tx["date"],
                or_(bonus.c.effective_to.is_(None), bonus.c.effective_to >= tx["date"])).with_for_update(read=True)):
            try:
                period = [value for key in ("effective_from", "effective_to") if (value := rate[key])]
                if any(date.fromisoformat(value).isoformat() != value for value in period):
                    continue
            except ValueError:
                continue
            brs.setdefault(rate["bonus_type"], []).append(rate)
        for b in tx.get("bonuses", []):
            rates = brs.get(b["bonus_type"], [])
            if len(rates) > 1:
                reasons.append(f"{b['resource_number']} {b['bonus_type']} has overlapping bonus rates. Confirm the applicable rate during approval.")
                continue
            br = rates[0] if rates else None
            b["bonus_rate_id"] = br["id"] if br else None
            hrs = sum(ln["hours"] for ln in tx["lines"] if ln["resource_number"] == b["resource_number"])
            cap = (br["amount"] * hrs if br["basis"] == "per_hour" else br["amount"]) if br else 0
            if b["amount"] > cap + 0.005:
                reasons.append(f"{b['resource_number']} {b['bonus_type']} bonus ${b['amount']} above rate card (${round(cap, 2)})")
    if not tx["lines"]:
        errors.append("Add at least one line")
    v = {"budget": budget, "tolerance": tolerance, "special": {"required": bool(reasons), "reasons": reasons},
         "errors": errors, "unmodified_from_plan": unmodified,
         "blocked": bool(errors) or budget["blocked"] or tolerance["blocked"]}
    if rate_source is not None:
        v["rate_source"] = rate_source
    tx["validation"] = v
    return v


def route_on_submit(tx: dict, s: dict) -> tuple[str, str]:
    v = tx["validation"]
    clean = v["unmodified_from_plan"] and not v["tolerance"]["breach"] and not v["special"]["required"] and v["budget"]["status"] in ("ok", "no_budget")
    if clean and s["auto_approval"] == "full":
        return "approved", "Auto-approved: unmodified from plan (full skip per Setup)"
    if clean and s["auto_approval"] == "step1":
        return "pending_step2", "Step 1 auto-approved: unmodified from plan"
    return "pending_step1", "Submitted for Step 1 approval"


def next_status(tx: dict) -> str:
    st = tx["status"]
    if st == "pending_step1":
        return "pending_special" if tx["validation"]["special"]["required"] else "pending_step2"
    if st == "pending_special":
        return "pending_step2"
    return "approved"


async def build_cost_transactions(tx: dict, s: dict) -> list[dict]:
    """Build outbound cost lines using the selected project and configured BU.

    Project identity and expenditure dates are passed through unchanged. Optional
    business-unit overrides are resolved from erp_bu_config; the employee's home
    expenditure organization is intentionally omitted unless a Cost Controller has
    explicitly configured an override for that BU.
    """
    o = s["oracle"]
    resource_type = tx["type"]
    hours = tables.hour_types
    hts = {} if resource_type == "material" else {(h["resource_type"], h["code"]): h for h in await db.all(
        select(hours).where(hours.c.resource_type == resource_type, hours.c.code.in_({ln["hour_type"] for ln in tx["lines"]})))}
    mode = tx.get("validation", {}).get("rate_source", s["rate_source"].get(resource_type))
    eq = {} if resource_type != "equipment" else {row["number"]: row for row in await db.all(
        select(tables.equipment).where(tables.equipment.c.number.in_({line["resource_number"] for line in tx["lines"]})))}
    project = await db.one(select(tables.projects).where(tables.projects.c["number"] == tx["project_number"]))
    business_unit = (project or {}).get("client") or ""
    bu_config = await db.one(select(tables.erp_bu_config).where(tables.erp_bu_config.c.business_unit_name == business_unit)) if business_unit else None
    transaction_source = (bu_config or {}).get("transaction_source") or o["transaction_source"]
    document = ((bu_config or {}).get("labor_document") if resource_type == "labor" else None) or o["document"][resource_type]
    document_entry = ((bu_config or {}).get("labor_document_entry") if resource_type == "labor" else None) or o["document_entry"][resource_type]
    # Nonlabor route/resource mappings are resolved explicitly at the Oracle boundary.
    document, document_entry = resolve_document(resource_type, transaction_source, document, document_entry)
    currency = (bu_config or {}).get("currency") or s.get("currency", "USD")
    expenditure_org = (bu_config or {}).get("default_expenditure_org")

    def base_payload(reference: str) -> dict:
        exp_date = tx["date"]
        base = {
            "TransactionSource": transaction_source,
            "Document": document,
            "DocumentEntry": document_entry,
            "ProjectNumber": tx["project_number"],
            "TaskNumber": tx["task_number"],
            "ExpenditureItemDate": exp_date,
            "TransactionCurrency": currency,
            "OriginalTransactionReference": reference,
        }
        if business_unit:
            base["BusinessUnit"] = business_unit
        if expenditure_org:
            base["ExpenditureOrganization"] = expenditure_org
        return base

    out = []
    for i, line in enumerate(tx["lines"]):
        reference = f"CB-{tx['ref']}-{i + 1}"
        base = base_payload(reference)
        payload = None
        if resource_type in ("labor", "equipment"):
            if line["hours"] <= 0:
                continue
            hour_type = hts.get((resource_type, line["hour_type"]), {})
            exp_type = resolve_expenditure_type(resource_type, hour_type.get("expenditure_type") or line["hour_type"])
            payload = {
                **base,
                "ExpenditureType": exp_type,
                "Quantity": line["hours"],
                "UnitOfMeasure": o["labor_uom"] if resource_type == "labor" else o["equipment_uom"],
            }
            if hour_type.get("custom"):
                payload["CostBridgeHourExpenditureType"] = hour_type["expenditure_type"]
                payload["ExpenditureType"] = hour_type["expenditure_type"]
            if resource_type == "labor":
                payload["PersonNumber"] = line["resource_number"]
            else:
                payload["NonlaborResource"] = line["resource_number"]
                payload["CostBridgeResourceNumber"] = line["resource_number"]
                payload["NonlaborResourceOrganization"] = eq.get(line["resource_number"], {}).get("organization")
            if mode == "app":
                payload["RawCostInTransactionCurrency"] = line["cost"]
        elif line["qty_consumed"] > 0:
            payload = {
                **base,
                "ExpenditureType": resolve_expenditure_type("material", None),
                "InventoryItemNumber": line["item_number"],
                "CostBridgeResourceNumber": line["item_number"],
                "Quantity": line["qty_consumed"],
                "UnitOfMeasure": line["uom"],
                "RawCostInTransactionCurrency": line["cost"],
            }
        if payload is not None:
            out.append({"ref": reference, "kind": "project_cost", "payload": payload, "amount": line["cost"]})
        if resource_type == "material" and (line["qty_returned"] > 0 or line["qty_wasted"] > 0):
            out.append({
                "ref": f"{reference}-RTS", "kind": "return_to_store",
                "amount": round(line["qty_returned"] * (line["unit_cost"] or 0), 2),
                "payload": {
                    "ItemNumber": line["item_number"], "ReturnedQuantity": line["qty_returned"],
                    "WastedQuantity": line["qty_wasted"], "UnitOfMeasure": line["uom"],
                    "ProjectNumber": tx["project_number"], "TaskNumber": tx["task_number"],
                    "TransactionDate": tx["date"], "ReasonCode": line.get("reason_code", ""),
                },
            })

    if resource_type == "labor":
        for j, bonus in enumerate(tx.get("bonuses", [])):
            if bonus["amount"] > 0:
                reference = f"CB-{tx['ref']}-B{j + 1}"
                payload = {
                    **base_payload(reference),
                    "ExpenditureType": f"Labor - Bonus ({bonus['bonus_type']})",
                    "PersonNumber": bonus["resource_number"],
                    "Quantity": 1,
                    "UnitOfMeasure": o["labor_uom"],
                    "RawCostInTransactionCurrency": bonus["amount"],
                }
                out.append({"ref": reference, "kind": "project_cost", "amount": bonus["amount"], "payload": payload})
    return out
