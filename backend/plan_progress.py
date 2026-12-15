"""Published plan quantities, estimated costs, and recorded CostBridge actuals."""
from collections import defaultdict
from datetime import date
from hashlib import sha256
import json

from sqlalchemy import delete, func, literal, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import insert

from backend.cost_queries import (
    APPROVED_STATES, active_conditions, entry_plan_assignment, material_candidates, material_lines, number,
)
from backend.database import t
from backend.engine import effective_hour_rate


PROGRESS_ROLES = ("admin", "project_manager", "cost_controller", "foreman", "store_manager")
PROGRESS_COST_ROLES = ("admin", "project_manager", "cost_controller", "store_manager")
PERSONAL_ROLES = ("foreman", "store_manager")


def published_plans(member):
    query = select(t.plans).where(t.plans.c.status == "published")
    if member["role"] == "store_manager":
        query = query.where(t.plans.c.kind == "material")
    return query


def _days(plan):
    return date.fromisoformat(plan["start_date"]).toordinal(), date.fromisoformat(plan["end_date"]).toordinal() + 1


def _hourly_line_cost(hours, cards, start, stop):
    """Price one repeated daily slot at the resource or grade/class rate for each interval."""
    if not hours:
        return 0.0
    boundaries = sorted({start, stop, *(day for _, a, b in cards for day in (a, b) if start < day < stop)})
    cost = 0.0
    for first, after_last in zip(boundaries, boundaries[1:]):
        rate = next((rate for rate, a, b in cards if a <= first < b), None)
        if rate is None:
            return None
        cost += round(hours * rate, 2) * (after_last - first)
    return round(cost, 2)


def _total(parts):
    return None if any(value is None for value in parts) else round(sum(parts), 2)


async def _planned_costs(plan, database):
    by_group = defaultdict(list)
    if plan["kind"] == "material":
        items = t.items.c
        codes = {line["item_number"] for line in plan["lines"]}
        unit_costs = {row["number"]: row["unit_cost"] for row in await database.all(
            select(items.number, items.unit_cost).where(items.number.in_(codes)))}
        for line in plan["lines"]:
            item = line["item_number"]
            rate = unit_costs.get(item)
            by_group[item].append(round(line["planned_qty"] * rate, 2) if rate is not None else None)
        return {key: _total(parts) for key, parts in by_group.items()}

    start, stop = _days(plan)
    for kind, resources, grade in (("labor", t.employees.c, t.employees.c.grade),
                                    ("equipment", t.equipment.c, t.equipment.c.cls)):
        lines = [line for line in plan["lines"] if line.get("resource_type") == kind]
        if not lines:
            continue
        codes = {line["resource_number"] for line in lines}
        classes = {row["number"]: row["rate_class"] for row in await database.all(
            select(resources.number, grade.label("rate_class")).where(resources.number.in_(codes)))}
        rates = t.rate_cards.c
        keys = {f"RES:{code}" for code in codes} | {key for key in classes.values() if key}
        cards = await database.all(select(t.rate_cards).where(
            rates.resource_type == kind, rates.key.in_(keys), rates.effective_from <= plan["end_date"],
            or_(rates.effective_to.is_(None), rates.effective_to >= plan["start_date"]),
        ).order_by(rates.effective_from.desc()))
        schedule = defaultdict(list)
        for card in cards:
            first = date.fromisoformat(card["effective_from"]).toordinal()
            last = card["effective_to"]
            end = date.fromisoformat(last).toordinal() + 1 if last else stop
            schedule[card["key"], card["hour_type"]].append((effective_hour_rate(card), first, end))
        for line in lines:
            code = line["resource_number"]
            parts = by_group[kind]
            for hour_type, hours in line.get("hours", {}).items():
                matching = schedule[f"RES:{code}", hour_type] + schedule[classes.get(code), hour_type]
                parts.append(_hourly_line_cost(hours, matching, start, stop))
    return {key: _total(parts) for key, parts in by_group.items()}


def plan_fingerprint(plan):
    fields = ("kind", "project_number", "task_number", "crew_id", "shift", "period_type", "start_date", "end_date")
    line_fields = ("item_number", "planned_qty") if plan["kind"] == "material" else ("resource_type", "resource_number", "hours")
    lines = [json.dumps([line.get(key) for key in line_fields], sort_keys=True) for line in plan["lines"]]
    return sha256(json.dumps([*(plan.get(key) for key in fields), sorted(lines)]).encode()).hexdigest()


async def save_planned_costs(plan, published_at, *, database):
    # This separate table keeps costs out of entry-context and Planning responses for foremen.
    baseline = t.plan_cost_baselines
    saved = await database.one(select(baseline).where(baseline.c.plan_id == plan["id"]))
    fingerprint = plan_fingerprint(plan)
    if saved and (saved.get("details") or {}).get("fingerprint") == fingerprint:
        return
    units = {}
    if plan["kind"] == "material":
        items = t.items.c
        rows = await database.all(select(items.number, items.uom).where(
            items.number.in_({line["item_number"] for line in plan["lines"]})))
        units = {row["number"]: row["uom"] for row in rows}
    values = insert(baseline).values(plan_id=plan["id"], costs=await _planned_costs(plan, database),
        details={"fingerprint": fingerprint, "saved_at": published_at, "units": units})
    await database.execute(values.on_conflict_do_update(index_elements=[baseline.c.plan_id],
        set_={"costs": values.excluded.costs, "details": values.excluded.details}))


def _actual_scope(plan):
    tx = t.transactions.c
    return [tx.project_number == plan["project_number"], tx.task_number == plan["task_number"],
            tx.date.between(plan["start_date"], plan["end_date"])]


def _crew_types(plan):
    return {line["resource_type"] for line in plan["lines"] if line.get("resource_type")}


async def plan_has_recorded_work(plan, *, database):
    tx, link = t.transactions.c, t.plan_actual_links.c
    if await database.one(select(link.transaction_id).where(link.plan_id == plan["id"])):
        return True
    scope = [*_actual_scope(plan), tx.status != "draft"]
    if plan["kind"] == "material":
        lines, item = material_lines()
        items = {row["item_number"] for row in plan["lines"]}
        query = select(tx.id).select_from(t.transactions.join(lines, true())).where(
            tx.type == "material", item["item_number"].astext.in_(items))
    else:
        query = select(tx.id).where(tx.type.in_(_crew_types(plan)), tx.crew_id == plan["crew_id"])
    return bool(await database.one(query.where(*scope)))


async def _save_links(material, conditions, database):
    table = t.plan_actual_links
    tx = t.transactions.c
    source, _, key, assigned = entry_plan_assignment(material=material)
    choice = select(tx.id, key.label("resource_key"), assigned.label("plan_id")).select_from(source).where(
        *conditions, key.is_not(None), table.c.plan_id.is_(None)).distinct().subquery()
    await database.execute(insert(table).from_select(["transaction_id", "resource_key", "plan_id"],
        select(choice).where(choice.c.plan_id.is_not(None))).on_conflict_do_nothing())


async def save_entry_plan_links(entry, *, previous=None, database):
    material = entry["type"] == "material"
    tx = t.transactions.c
    if previous:
        link = t.plan_actual_links.c
        fields = ("project_number", "task_number", "date") + (() if material else ("crew_id", "plan_id"))
        if any(entry.get(field) != previous.get(field) for field in fields):
            await database.execute(delete(t.plan_actual_links).where(link.transaction_id == entry["id"]))
        elif material:
            items = {row["item_number"] for row in entry["lines"]}
            await database.execute(delete(t.plan_actual_links).where(link.transaction_id == entry["id"], link.resource_key.not_in(items)))
    if entry["status"] != "draft":
        await _save_links(material, [tx.id == entry["id"]], database)


async def preserve_existing_matches(plan, *, database):
    """Keep older entries on their current plan before another plan becomes available."""
    tx = t.transactions.c
    material = plan["kind"] == "material"
    scope = [*_actual_scope(plan), *active_conditions()]
    if material:
        scope.append(tx.type == "material")
    else:
        scope.extend((tx.crew_id == plan["crew_id"], tx.type.in_(_crew_types(plan))))
    await _save_links(material, scope, database)


def _progress_entries(plan, member, *, show_cost=False):
    tx = t.transactions.c
    material = plan["kind"] == "material"
    source, line, key, assigned = entry_plan_assignment(material=material)
    scope = [*_actual_scope(plan), *active_conditions()]
    if material:
        other = t.plans.alias("material_coverage")
        covered = select(1).select_from(other).where(*material_candidates(other.c, tx, key)).correlate_except(other).exists()
        in_plan = key.in_({row["item_number"] for row in plan["lines"]})
        scope += [tx.type == "material", key.is_not(None), or_(in_plan, assigned.is_(None) & ~covered)]
    else:
        scope += [tx.type.in_(_crew_types(plan)), tx.crew_id == plan["crew_id"]]
    if member["role"] in PERSONAL_ROLES:
        scope.append(tx.created_by_id == member["user_id"])
    columns = [tx.id, tx.ref, tx.date, tx.status, key.label("key"), assigned.label("assigned")]
    if material:
        qty = number(line["qty_consumed"])
        cost = number(line["cost"])
        missing = (qty > 0) & or_(line["unit_cost_missing"].astext == "true", line["cost"].astext.is_(None))
        bonus = literal(0.0)
        columns.append(line["uom"].astext.label("unit"))
    else:
        qty = number(tx.totals["qty"])
        cost = number(tx.totals["cost"])
        bonus = number(tx.totals["bonus"])
        lines, work = material_lines()
        missing = tx.totals["cost"].astext.is_(None) | select(1).select_from(lines).where(
            number(work["hours"]) > 0, or_(work["rate_missing"].astext == "true", work["cost"].astext.is_(None))).exists()
    columns.append(qty.label("qty"))
    if show_cost:
        columns.extend((cost.label("cost"), missing.label("missing"), bonus.label("bonus")))
    return select(*columns).select_from(source).where(*scope).cte("progress_entries")


async def progress_entries(plan, member, group, needs_review, offset, *, database):
    e = _progress_entries(plan, member).c
    conditions = [e.assigned.is_(None) if needs_review else e.assigned == plan["id"]]
    if group:
        conditions.append(e.key == group)
    rows = await database.all(select(e.id, e.ref, e.date, e.status,
        func.array_agg(func.distinct(e.key)).label("resources")).where(*conditions)
        .group_by(e.id, e.ref, e.date, e.status).order_by(e.date.desc(), e.ref.desc(), e.id)
        .offset(offset).limit(26))
    return {"entries": rows[:25], "has_more": len(rows) > 25}


async def _actuals(plan, member, show_cost, database):
    material = plan["kind"] == "material"
    e = _progress_entries(plan, member, show_cost=show_cost).c
    counted = e.assigned == plan["id"]
    columns = [e.key, func.sum(e.qty).filter(counted).label("qty"),
               func.count(func.distinct(e.id)).filter(counted).label("entries"),
               func.count(func.distinct(e.id)).filter(counted & e.status.in_(APPROVED_STATES)).label("approved_entries"),
               func.count(func.distinct(e.id)).filter(e.assigned.is_(None)).label("review_entries")]
    if material:
        columns.extend((e.unit, func.grouping(e.unit).label("total_row")))
        grouping = func.grouping_sets(tuple_(e.key), tuple_(e.key, e.unit))
    else:
        grouping = e.key
    if show_cost:
        columns += [func.sum(e.cost).filter(counted).label("cost"),
                    func.bool_or(e.missing).filter(counted).label("missing"),
                    func.sum(e.bonus).filter(counted).label("bonus")]
    rows = await database.all(select(*columns).where(counted | e.assigned.is_(None)).group_by(grouping))
    units = defaultdict(list)
    matched = {}
    for row in rows:
        if material and not row["total_row"]:
            if row["entries"]:
                units[row["key"]].append({"unit": row["unit"], "quantity": round(row["qty"], 2)})
        else:
            matched[row["key"]] = row
    return matched, units


async def plan_progress(plan, member, *, database):
    material = plan["kind"] == "material"
    planned = defaultdict(float)
    if material:
        for line in plan["lines"]:
            planned[line["item_number"]] += line["planned_qty"]
    else:
        start, stop = _days(plan)
        for line in plan["lines"]:
            planned[line["resource_type"]] += sum(line.get("hours", {}).values()) * (stop - start)
    show_cost = member["role"] in PROGRESS_COST_ROLES
    personal = member["role"] in PERSONAL_ROLES
    actual, units = await _actuals(plan, member, show_cost, database)
    baseline = None
    details = plan.get("baseline_details") or {}
    if show_cost:
        saved = plan.get("costs")
        baseline = "published" if saved is not None else "current_rates"
        costs = saved if saved is not None else await _planned_costs(plan, database)
    item_info = {}
    if material:
        item = t.items.c
        item_info = {row["number"]: row for row in await database.all(select(item.number, item.description, item.uom)
            .where(item.number.in_(planned.keys() | actual.keys())))}
    rows = []
    for key in dict.fromkeys([*planned, *sorted(actual)]):
        p = planned.get(key)
        a = actual.get(key, {})
        info = item_info.get(key, {})
        plan_unit = details.get("units", {}).get(key) if material else "hrs"
        if material and not plan_unit:
            plan_unit = next((line.get("uom") for line in plan["lines"] if line["item_number"] == key and line.get("uom")), None)
        quantities = sorted(units[key], key=lambda row: row["unit"] or "")
        actual_unit = quantities[0]["unit"] if len(quantities) == 1 else None
        has_comparable_units = not material or bool(plan_unit and actual_unit == plan_unit and len(quantities) == 1)
        comparable = has_comparable_units and not personal and not a.get("review_entries")
        qty = None if len(quantities) > 1 else round(a.get("qty") or 0, 2)
        row = {"key": key, "description": info.get("description"), "unit": plan_unit,
               "planned_qty": round(p, 2) if p is not None else None, "actual_qty": qty,
               "qty_difference": round(qty - p, 2) if comparable and p is not None else None,
               "entry_count": a.get("entries", 0), "approved_entries": a.get("approved_entries", 0),
               "review_entries": a.get("review_entries", 0)}
        if material:
            row["actual_quantities"] = quantities
        if show_cost:
            planned_cost = costs.get(key)
            actual_cost = None if a.get("missing") else round(a.get("cost") or 0, 2)
            bonus = round(a.get("bonus") or 0, 2)
            row.update(planned_cost=planned_cost, actual_cost=actual_cost, bonus_cost=bonus,
                       cost_difference=round(actual_cost - bonus - planned_cost, 2)
                       if actual_cost is not None and planned_cost is not None and not personal and not a.get("review_entries") else None)
        rows.append(row)
    return {"rows": rows, "cost_baseline": baseline, "baseline_saved_at": details.get("saved_at") if show_cost else None,
            "personal_scope": personal}
