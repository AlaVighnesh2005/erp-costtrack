"""Totals stay complete beyond former caps; material checks have constant queries."""
from uuid import uuid4
import pytest
from sqlalchemy import Float, Text, cast, event, func, insert, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from backend.core import db, tables
from backend import engine


@pytest.fixture(scope="module")
def history(local_client):
    project = "QA-AGG-" + uuid4().hex

    async def seed():
        async with db.transaction():
            await db.execute(insert(tables.projects).values(id=project, number=project, name="QA aggregation"))
            await db.execute(insert(tables.tasks).values(id=project, project_number=project, number="1", name="QA"))
            items = [{"id": project + str(i), "number": project + str(i), "description": "QA Item", "uom": "EA", "unit_cost": 9.5}
                     for i in range(20)]
            await db.insert_many(tables.items, items)
            await db.insert_many(tables.budgets, [{"id": item["id"], "project_number": project, "task_number": "1",
                "resource_type": "material", "item_number": item["number"], "qty": 100, "uom": "EA"} for item in items])
            await db.execute(insert(tables.budgets).values(id=project, project_number=project, task_number="1",
                                                          resource_type="labor", qty=20000, uom="hrs"))
            series = func.generate_series(1, 20005).table_valued("value").render_derived()
            identity = literal(project) + cast(series.c.value, Text)
            await db.execute(insert(tables.transactions).from_select(
                ["id", "ref", "type", "project_number", "task_number", "date", "lines", "totals", "validation", "approvals", "status"],
                select(identity, identity, literal("labor"), literal(project), literal("1"), literal("2026-11-01"),
                       literal([], JSONB), literal({"qty": 1, "cost": 2}, JSONB), literal({}, JSONB), literal([], JSONB), literal("approved"))))
            await db.insert_many(tables.transactions, [{"id": project + state, "ref": project + state,
                "type": "material", "project_number": project, "task_number": "1", "date": "2026-11-01",
                "lines": [{"item_number": item["number"], "qty_consumed": 116, "cost": 1102} for item in items],
                "totals": {"qty": 2320, "cost": 22040}, "validation": {"special": {"required": True}},
                "approvals": [], "status": state} for state in ("pending_special", "draft", "rejected")])
        return project, items
    return local_client.portal.call(seed)


def test_dashboard_includes_all_history_and_excludes_drafts_and_rejections(c, history):
    project, items = history
    response = c["admin"].get("/dashboard", params={"project_number": project})
    assert response.status_code == 200, response.text
    data = response.json()
    labor = next(row for row in data["rows"] if row["resource_type"] == "labor")
    assert (labor["actual"], labor["actual_cost"], labor["status"]) == (20005, 40010, "stopped")
    assert all(row["actual"] == 116 for row in data["rows"] if row["resource_type"] == "material")
    assert data["kpis"]["pending_count"] == data["kpis"]["flagged_count"] == 1
    assert data["kpis"]["approved_cost"] == 40010
    assert data["kpis"]["pending_cost"] == 22040


def test_material_budget_queries_are_constant_and_edit_excludes_its_own_history(local_client, history):
    project, items = history
    statements = []
    def capture(conn, cursor, statement, *unused):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    async def check():
        tx = {"type": "material", "project_number": project, "task_number": "1", "date": "2026-11-01",
              "lines": [{"item_number": item["number"], "qty_consumed": 2} for item in items]}
        async with db.transaction():
            event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
            try:
                result = await engine._budget_check(tx, engine.DEFAULT_SETTINGS)
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
            assert len(statements) == 2, "Budget + grouped usage, regardless of item count"
            assert len(result["checks"]) == 20
            assert all(row["prior"] == 116 and row["after"] == 118 for row in result["checks"])
            tx["id"] = project + "pending_special"
            edited = await engine._budget_check(tx, engine.DEFAULT_SETTINGS)
            assert all(row["prior"] == 0 and row["after"] == 2 for row in edited["checks"])
    local_client.portal.call(check)
