"""Aggregate JSONB entry lines in PostgreSQL without history row limits."""
from sqlalchemy import Float, Text, cast, func, literal, select, true, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from backend.database import t as tables


def number(value):
    return func.coalesce(cast(value.astext, Float), 0.0)


def active_conditions(tx=None):
    table = tables.transactions.c
    conditions = [table.status.not_in(["draft", "rejected"])]
    if tx:
        conditions += [table.type == tx["type"], table.project_number == tx["project_number"],
                       table.task_number == tx["task_number"], table.id.is_distinct_from(tx.get("id"))]
    return conditions


def material_usage_query(conditions=(), items=None, by_task=False):
    tx = tables.transactions
    lines = func.jsonb_array_elements(tx.c.lines).table_valued("value").lateral("entry_line")
    value = type_coerce(lines.c.value, JSONB)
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


async def material_plan_usage(plan, *, database):
    """Count all consumption in this plan's scope without downloading its history."""
    items = {line["item_number"] for line in plan["lines"]}
    if not items:
        return {}
    tx = tables.transactions.c
    rows = await database.all(material_usage_query([
        *active_conditions(), tx.project_number == plan["project_number"],
        tx.task_number == plan["task_number"], tx.date >= plan["start_date"],
        tx.date <= plan["end_date"],
    ], items))
    return {row["item_number"]: row["qty"] or 0 for row in rows}


def dashboard_snapshot_query(project_number, pending_statuses):
    """The existing dashboard aggregates in one round trip and one SQL snapshot."""
    tx = tables.transactions.c
    conditions = active_conditions()
    budgets = select(tables.budgets)
    if project_number:
        conditions.append(tx.project_number == project_number)
        budgets = budgets.where(tables.budgets.c.project_number == project_number)
    total_cost = number(tx.totals["cost"])
    pending = tx.status.in_(pending_statuses)
    summaries = select(tx.project_number, tx.task_number, tx.type,
        func.sum(number(tx.totals["qty"])).label("qty"), func.sum(total_cost).label("cost"),
        func.coalesce(func.sum(total_cost).filter(tx.status.in_(["approved", "posted"])), 0).label("approved_cost"),
        func.coalesce(func.sum(total_cost).filter(pending), 0).label("pending_cost"),
        func.count().filter(pending).label("pending_count"),
        func.count().filter(pending, tx.validation["special"]["required"].astext == "true").label("flagged_count")
    ).where(*conditions).group_by(tx.project_number, tx.task_number, tx.type)

    def collection(statement, name):
        rows = statement.subquery(name)
        return select(func.coalesce(func.jsonb_agg(func.to_jsonb(rows.table_valued())),
            literal([], JSONB))).select_from(rows).scalar_subquery()

    warning = select(tables.settings.c.budget_warning_pct).where(tables.settings.c.id == "global").scalar_subquery()
    queued = select(func.count()).select_from(tables.cost_transactions).where(
        tables.cost_transactions.c.status.in_(["queued", "error"])).scalar_subquery()
    return select(func.jsonb_build_object(
        literal("warning_pct", Text), warning,
        literal("summaries", Text), collection(summaries, "dashboard_summaries"),
        literal("material", Text), collection(material_usage_query(conditions, by_task=True), "dashboard_material"),
        literal("budgets", Text), collection(budgets, "dashboard_budgets"),
        literal("queued", Text), queued,
    ).cast(JSONB))
