"""Aggregate JSONB entry lines in PostgreSQL without history row limits."""
from sqlalchemy import Float, Text, case, cast, func, literal, null, select, true, type_coerce
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from backend.database import t as tables


APPROVED_STATES = ("approved", "posted")


def number(value):
    return func.coalesce(cast(value.astext, Float), 0.0)


def active_conditions(tx=None):
    table = tables.transactions.c
    conditions = [table.status.not_in(["draft", "rejected"])]
    if tx:
        conditions += [table.type == tx["type"], table.project_number == tx["project_number"],
                       table.task_number == tx["task_number"], table.id.is_distinct_from(tx.get("id"))]
    return conditions


def material_lines():
    tx = tables.transactions
    lines = func.jsonb_array_elements(tx.c.lines).table_valued("value").lateral("entry_line")
    return lines, type_coerce(lines.c.value, JSONB)


def plan_has_resource(plan, field, value):
    return plan.lines.op("@>")(func.jsonb_build_array(func.jsonb_build_object(literal(field, Text), value)))


def plan_scope(plan, tx):
    return (plan.project_number == tx.project_number, plan.task_number == tx.task_number,
            plan.start_date <= tx.date, plan.end_date >= tx.date)


def material_candidates(plan, tx, item):
    return (plan.kind == "material", plan.status == "published", *plan_scope(plan, tx),
            plan_has_resource(plan, "item_number", item))


def entry_plan_assignment(*, material):
    """Resolve a saved reporting link or a unique match for an older entry."""
    entries = tables.transactions
    tx, link = entries.c, tables.plan_actual_links.c
    if material:
        lines, line = material_lines()
        key = line["item_number"].astext
        source = entries.join(lines, true())
    else:
        line, key, source = None, tx.type, entries
    source = source.outerjoin(tables.plan_actual_links, (link.transaction_id == tx.id) & (link.resource_key == key))
    plans = tables.plans.alias("eligible_plan")
    p = plans.c
    unique = case((func.count() == 1, func.min(p.id)))
    if material:
        candidates = material_candidates(p, tx, key)
        resolved = unique
    else:
        candidates = (p.kind == "crew", p.status == "published", *plan_scope(p, tx),
                      p.crew_id == tx.crew_id, plan_has_resource(p, "resource_type", key))
        resolved = func.coalesce(func.max(p.id).filter(p.id == tx.plan_id), unique)
    choice = select(resolved).select_from(plans).where(*candidates).correlate_except(plans).scalar_subquery()
    return source, line, key, func.coalesce(link.plan_id, choice)


async def material_plans_for_date(project, task, day, *, database):
    plan, baseline = tables.plans, tables.plan_cost_baselines
    return await database.all(select(plan, baseline.c.details.label("baseline_details"))
        .outerjoin(baseline, baseline.c.plan_id == plan.c.id).where(
            plan.c.kind == "material", plan.c.status == "published", plan.c.project_number == project,
            plan.c.task_number == task, plan.c.start_date <= day, plan.c.end_date >= day)
        .order_by(plan.c.published_at.desc().nulls_last(), plan.c.id))


def material_plan_units(plan):
    return (plan.get("baseline_details") or {}).get("units") or {
        line["item_number"]: line.get("uom") for line in plan["lines"]
    }


def material_usage_query(conditions=(), items=None, by_task=False):
    tx = tables.transactions
    lines, value = material_lines()
    item = value["item_number"].astext
    dimensions = ([tx.c.project_number, tx.c.task_number] if by_task else []) + [item.label("item_number")]
    query = select(*dimensions, func.sum(number(value["qty_consumed"])).label("qty"),
                   func.sum(number(value["cost"])).label("cost")).select_from(tx.join(lines, true())).where(
                       tx.c.type == "material", *conditions)
    if items is not None:
        query = query.where(item.in_(items))
    return query.group_by(*dimensions)


async def material_usage(tx, extra=(), *, database):
    rows = await database.all(material_usage_query([*active_conditions(tx), *extra],
                                                  {line["item_number"] for line in tx["lines"]}))
    return {row["item_number"]: row["qty"] for row in rows}


async def material_plan_usage(plan, *, database, items=None, exclude_entry=None, with_context=False):
    """Count attributed consumption and detect quantities that need review."""
    items = {line["item_number"] for line in plan["lines"]} if items is None else items
    if not items:
        return {}
    tx = tables.transactions.c
    source, line, item, assigned = entry_plan_assignment(material=True)
    history = select(item.label("item"), number(line["qty_consumed"]).label("qty"),
        line["uom"].astext.label("unit"), assigned.label("plan_id")).select_from(source).where(
            *active_conditions(), tx.type == "material", item.in_(items),
            tx.project_number == plan["project_number"], tx.task_number == plan["task_number"],
            tx.date.between(plan["start_date"], plan["end_date"]),
            tx.id.is_distinct_from(exclude_entry)).cte("material_history")
    h = history.c
    counted = h.plan_id == plan["id"]
    columns = [h.item, func.sum(h.qty).filter(counted).label("qty")]
    if with_context:
        columns.extend((func.array_agg(func.distinct(h.unit)).filter(counted & (h.qty != 0)).label("units"),
                        func.bool_or(h.plan_id.is_(None) & (h.qty != 0)).label("needs_review")))
    rows = await database.all(select(*columns).where(counted | h.plan_id.is_(None)).group_by(h.item))
    if with_context:
        return {row["item"]: row for row in rows}
    return {row["item"]: row["qty"] for row in rows if row["qty"] is not None}


def special_approval_flag():
    return tables.transactions.c.validation["special"]["required"].astext == "true"


def dashboard_snapshot_query(project_number, pending_statuses, *, owner_id=None, show_cost=True, show_queue=True):
    """The existing dashboard aggregates in one round trip and one SQL snapshot."""
    tx = tables.transactions.c
    conditions = active_conditions()
    budgets = select(tables.budgets)
    if project_number:
        conditions.append(tx.project_number == project_number)
        budgets = budgets.where(tables.budgets.c.project_number == project_number)
    visible = tx.created_by_id == owner_id if owner_id is not None else true()
    pending = tx.status.in_(pending_statuses)
    approved = tx.status.in_(APPROVED_STATES)
    total_cost = number(tx.totals["cost"])
    money = [
        func.coalesce(func.sum(total_cost).filter(visible, *scope), 0).label(label) if show_cost else null().label(label)
        for label, scope in (("cost", ()), ("approved_cost", (approved,)), ("pending_cost", (pending,)))
    ]
    summaries = select(tx.project_number, tx.task_number, tx.type,
        func.sum(number(tx.totals["qty"])).label("qty"), *money,
        func.count().filter(visible).label("entry_count"),
        func.count().filter(visible, approved).label("approved_count"),
        func.count().filter(visible, pending).label("pending_count"),
        func.count().filter(visible, pending, special_approval_flag()).label("flagged_count"),
    ).where(*conditions).group_by(tx.project_number, tx.task_number, tx.type)

    def collection(statement, name):
        rows = statement.subquery(name)
        return select(func.coalesce(func.jsonb_agg(func.to_jsonb(rows.table_valued())),
            literal([], JSONB))).select_from(rows).scalar_subquery()

    warning = select(tables.settings.c.budget_warning_pct).where(tables.settings.c.id == "global").scalar_subquery()
    queued = select(func.count()).select_from(tables.cost_transactions).where(
        tables.cost_transactions.c.status.in_(["queued", "error"])).scalar_subquery() if show_queue else null()
    return select(func.jsonb_build_object(
        literal("warning_pct", Text), warning,
        literal("summaries", Text), collection(summaries, "dashboard_summaries"),
        literal("material", Text), collection(material_usage_query(conditions, by_task=True), "dashboard_material"),
        literal("budgets", Text), collection(budgets, "dashboard_budgets"),
        literal("queued", Text), queued,
    ).cast(JSONB))


def dashboard_entries_query(conditions, *, item_number, show_cost, offset, limit):
    """Compute totals and the current page from the same scoped entries."""
    tx, project, task = tables.transactions, tables.projects, tables.tasks
    source = tx
    qty = number(tx.c.totals["qty"])
    uom = tx.c.totals["uom"].astext
    cost = number(tx.c.totals["cost"]) if show_cost else null()
    if item_number:
        lines, value = material_lines()
        units = func.nullif(value["uom"].astext, "")
        item_columns = [
            func.sum(number(value["qty_consumed"])).label("qty"),
            case((func.count(func.distinct(units)) > 1, "mixed"), else_=func.min(units)).label("uom"),
        ]
        if show_cost:
            item_columns.append(func.sum(number(value["cost"])).label("cost"))
        item = (select(*item_columns).select_from(lines)
                .where(value["item_number"].astext == item_number)
                .having(func.count() > 0).lateral("matched_item"))
        source = tx.join(item, true())
        qty, uom = item.c.qty, item.c.uom
        cost = item.c.cost if show_cost else null()

    scoped = select(
        tx.c.id, tx.c.ref, tx.c.type, tx.c.project_number, tx.c.task_number, tx.c.date, tx.c.submitted_by, tx.c.status,
        special_approval_flag().label("flagged"), qty.label("qty"), uom.label("uom"), cost.label("cost"),
    ).select_from(source).where(*conditions).cte("dashboard_entries")
    project_details = scoped.outerjoin(project, project.c.number == scoped.c.project_number).outerjoin(
        task, (task.c.project_number == scoped.c.project_number) & (task.c.number == scoped.c.task_number))
    group_order = (scoped.c.project_number, scoped.c.date.desc(), scoped.c.ref.desc())
    page = select(scoped, project.c.name.label("project_name"), task.c.name.label("task_name")).select_from(
        project_details).order_by(*group_order).limit(limit).offset(offset).subquery("dashboard_entries_page")
    rows = select(func.coalesce(func.jsonb_agg(aggregate_order_by(func.to_jsonb(page.table_valued()),
        page.c.project_number, page.c.date.desc(), page.c.ref.desc())), literal([], JSONB))).select_from(page)
    total_cost = func.coalesce(func.sum(scoped.c.cost), 0) if show_cost else null()
    summary_fields = ["total", func.count(), "total_cost", total_cost]
    if item_number:
        one_unit = (func.count(func.distinct(scoped.c.uom)) == 1) & (func.min(scoped.c.uom) != "mixed")
        summary_fields.extend([
            "total_qty", case((one_unit, func.sum(scoped.c.qty))),
            "uom", case((one_unit, func.min(scoped.c.uom))),
        ])
    summary = select(func.jsonb_build_object(*summary_fields)).select_from(scoped)
    return select(func.jsonb_build_object("rows", rows.scalar_subquery(), "summary", summary.scalar_subquery()).cast(JSONB))
