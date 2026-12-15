"""Material autofill includes all scoped history and uses one grouped query."""
from uuid import uuid4

import pytest
from sqlalchemy import Text, cast, event, func, insert, literal, select
from sqlalchemy.dialects.postgresql import JSONB

from backend.core import db, tables
from backend.cost_queries import material_plan_usage


@pytest.fixture(scope="module")
def material_history(local_client):
    project = "QA-MATERIAL-" + uuid4().hex
    item = project + "-ITEM"
    empty_item = project + "-UNUSED"
    other_item = project + "-OTHER"
    plan = {"id": project + "-PLAN", "kind": "material", "status": "published", "project_number": project,
            "task_number": "1", "start_date": "2026-11-01", "end_date": "2026-11-30",
            "lines": [{"item_number": item, "planned_qty": 20000, "uom": "EA"},
                      {"item_number": empty_item, "planned_qty": 7, "uom": "EA"}]}

    async def seed():
        async with db.transaction():
            await db.insert_many(tables.projects, [{"id": number, "number": number, "name": "Material history"}
                                                   for number in (project, project + "-OTHER")])
            await db.insert_many(tables.tasks, [{"id": number + task, "project_number": number,
                                                "number": task, "name": "Material task"}
                                               for number, task in ((project, "1"), (project, "2"), (project + "-OTHER", "1"))])
            await db.insert_many(tables.items, [{"id": number, "number": number, "description": "QA Material",
                                                "uom": "EA", "unit_cost": 10} for number in (item, empty_item, other_item)])
            await db.execute(insert(tables.plans).values(plan))
            series = func.generate_series(1, 10001).table_valued("value").render_derived()
            identity = literal(project) + "-HISTORY-" + cast(series.c.value, Text)
            await db.execute(insert(tables.transactions).from_select(
                ["id", "ref", "type", "project_number", "task_number", "date", "lines", "totals", "validation", "approvals", "status"],
                select(identity, identity, literal("material"), literal(project), literal("1"), literal("2026-11-10"),
                       literal([{"item_number": item, "qty_consumed": 1, "cost": 10}], JSONB),
                       literal({"qty": 1, "cost": 10}, JSONB), literal({}, JSONB), literal([], JSONB), literal("approved"))))

            rows = []
            cases = [
                ("start", "material", project, "1", "2026-11-01", "approved", item, 2),
                ("end", "material", project, "1", "2026-11-30", "pending_step1", item, 3),
                ("draft", "material", project, "1", "2026-11-10", "draft", item, 1000),
                ("rejected", "material", project, "1", "2026-11-10", "rejected", item, 1000),
                ("before", "material", project, "1", "2026-10-31", "approved", item, 1000),
                ("after", "material", project, "1", "2026-12-01", "approved", item, 1000),
                ("task", "material", project, "2", "2026-11-10", "approved", item, 1000),
                ("project", "material", project + "-OTHER", "1", "2026-11-10", "approved", item, 1000),
                ("labor", "labor", project, "1", "2026-11-10", "approved", item, 1000),
                ("other-item", "material", project, "1", "2026-11-10", "approved", other_item, 1000),
            ]
            for suffix, kind, number, task, day, state, resource, qty in cases:
                rows.append({"id": project + suffix, "ref": project + suffix, "type": kind,
                             "project_number": number, "task_number": task, "date": day, "status": state,
                             "lines": [{"item_number": resource, "qty_consumed": qty, "cost": qty * 10}],
                             "totals": {"qty": qty, "cost": qty * 10}, "validation": {}, "approvals": []})
            await db.insert_many(tables.transactions, rows)
        return plan

    return local_client.portal.call(seed)


def test_material_plan_usage_is_complete_scoped_and_aggregated(local_client, material_history):
    statements = []

    def capture(connection, cursor, statement, *unused):
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append(statement)

    async def check():
        async with db.transaction():
            event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
            try:
                usage = await material_plan_usage(material_history, database=db)
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
        assert usage == {material_history["lines"][0]["item_number"]: 10006}
        assert len(statements) == 1 and "GROUP BY" in statements[0].upper()

    local_client.portal.call(check)


def test_material_autofill_uses_every_matching_entry_beyond_old_limit(c, material_history):
    response = c["store_manager"].get("/plans/material-autofill", params={
        "project_number": material_history["project_number"], "task_number": "1", "date": "2026-11-18"})
    assert response.status_code == 200, response.text
    lines = {line["item_number"]: line for line in response.json()["lines"]}
    used = lines[material_history["lines"][0]["item_number"]]
    assert used["used_qty"] == 10006 and used["qty_issued"] == 9994
    unused = lines[material_history["lines"][1]["item_number"]]
    assert unused["used_qty"] == 0 and unused["qty_issued"] == 7
