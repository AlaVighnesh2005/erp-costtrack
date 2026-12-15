"""Read batching preserves all dashboard values, filters and live policy updates."""
from uuid import uuid4

from sqlalchemy import event, func, insert, select, update

from backend.core import db, tables


def test_dashboard_snapshot_preserves_values_and_live_thresholds(c, local_client):
    project = "LATENCY-" + uuid4().hex
    async def prepare():
        async with db.transaction():
            settings = await db.one(select(tables.settings).where(tables.settings.c.id == "global"))
            queued = await db.scalar(select(func.count()).select_from(tables.cost_transactions).where(
                tables.cost_transactions.c.status.in_(["queued", "error"])))
            await db.execute(insert(tables.projects).values(id=project, number=project, name="Latency regression"))
            await db.execute(insert(tables.tasks).values(id=project, project_number=project, number="1"))
            await db.execute(insert(tables.items).values(id=project, number=project, description="Fixture item", uom="EA", unit_cost=2.5))
            await db.insert_many(tables.budgets, [
                {"id": project + "-labor", "project_number": project, "task_number": "1", "resource_type": "labor", "qty": 10, "uom": "hrs"},
                {"id": project + "-equipment", "project_number": project, "task_number": "1", "resource_type": "equipment", "qty": 0, "uom": "hrs"},
                {"id": project + "-material", "project_number": project, "task_number": "1", "resource_type": "material", "item_number": project, "qty": 6, "uom": "EA"},
            ])
            documents = []
            for suffix, kind, state, qty, cost in (
                ("approved", "labor", "approved", 2, 40), ("pending", "labor", "pending_special", 3, 60),
                ("draft", "labor", "draft", 50, 1000), ("rejected", "labor", "rejected", 50, 1000),
                ("equipment", "equipment", "posted", 1, 3.5), ("material", "material", "approved", 4, 10),
            ):
                identity = project + "-" + suffix
                documents.append({"id": identity, "ref": identity, "type": kind,
                    "project_number": project, "task_number": "1", "date": "2026-11-18",
                    "status": state, "lines": [{"item_number": project, "qty_consumed": qty, "cost": cost}] if kind == "material" else [],
                    "totals": {"qty": qty, "cost": cost}, "validation": {"special": {"required": state == "pending_special"}}, "approvals": []})
            await db.insert_many(tables.transactions, documents)
            await db.execute(update(tables.settings).where(tables.settings.c.id == "global").values(budget_warning_pct=40))
        return settings["budget_warning_pct"], queued
    original_warning, queued = local_client.portal.call(prepare)
    statements = []
    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)
    try:
        event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
        try:
            response = c["admin"].get("/dashboard", params={"project_number": project})
        finally:
            event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
        assert response.status_code == 200, response.text
        assert len(statements) == 2, "Live user lookup plus one dashboard snapshot, without parallel use of a shared connection"
        result = response.json()
        assert set(result) == {"rows", "cost_by_type", "entries_by_type", "scope", "kpis"}
        assert result["scope"] == "all"
        assert result["cost_by_type"] == {"labor": 100, "equipment": 3.5, "material": 10}
        assert result["entries_by_type"] == {"labor": 2, "equipment": 1, "material": 1}
        assert result["kpis"] == {"actual_cost": 113.5, "approved_cost": 53.5, "pending_cost": 60,
            "entry_count": 4, "approved_count": 3, "pending_count": 1, "flagged_count": 1,
            "erp_queue": queued, "over_budget": 0}
        rows = {row["resource_type"]: row for row in result["rows"]}
        assert (rows["labor"]["actual"], rows["labor"]["actual_cost"], rows["labor"]["pct"], rows["labor"]["status"]) == (5, 100, 50, "warning")
        assert (rows["equipment"]["actual"], rows["equipment"]["actual_cost"], rows["equipment"]["pct"], rows["equipment"]["status"]) == (1, 3.5, 0, "ok")
        assert (rows["material"]["actual"], rows["material"]["actual_cost"], rows["material"]["pct"], rows["material"]["status"]) == (4, 10, 66.7, "warning")
        # Simulate an update made by a different application worker: no process
        # cache may keep using the old financial policy on the next request.
        local_client.portal.call(db.execute, update(tables.settings).where(
            tables.settings.c.id == "global").values(budget_warning_pct=90))
        fresh = c["admin"].get("/dashboard", params={"project_number": project}).json()
        assert {row["status"] for row in fresh["rows"]} == {"ok"}
        missing = c["admin"].get("/dashboard", params={"project_number": project + "-absent"}).json()
        assert missing["rows"] == [] and missing["kpis"]["actual_cost"] == 0
        assert missing["kpis"]["erp_queue"] == queued  # Existing queue count remains global.
    finally:
        local_client.portal.call(db.execute, update(tables.settings).where(
            tables.settings.c.id == "global").values(budget_warning_pct=original_warning))
