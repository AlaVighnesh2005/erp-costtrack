from uuid import uuid4

from sqlalchemy import insert

from backend.database import t


def create_project(sql):
    project = "DASHBOARD-" + uuid4().hex
    sql(insert(t.projects).values(id=project, number=project, name="Warehouse extension"))
    sql(insert(t.tasks).values(id=project + "-task", project_number=project, number="1", name="Foundation"))
    return project


def add_entry(sql, project, suffix, role, status, cost, *, kind="labor", lines=(), qty=1, flagged=False):
    ref = f"{project}-{suffix}"
    sql(insert(t.transactions).values(id=ref, ref=ref, project_number=project, task_number="1",
        type=kind, date="2026-12-14", status=status, lines=list(lines), approvals=[],
        totals={"qty": qty, "uom": "hrs" if kind == "labor" else "mixed", "cost": cost},
        validation={"special": {"required": flagged}}, created_by_id=f"test-{role}", submitted_by_id=f"test-{role}"))
    return ref


def test_dashboard_tiles_and_pages_respect_owner_visibility_and_approval_scope(c, sql):
    project = create_project(sql)
    awaiting_manager = add_entry(sql, project, "foreman", "foreman", "pending_step1", 30)
    add_entry(sql, project, "manager", "project_manager", "pending_step1", 60)
    flagged = add_entry(sql, project, "controller", "foreman", "pending_step2", 90, flagged=True)
    store_entry = add_entry(sql, project, "store", "store_manager", "approved", 200, kind="material")
    add_entry(sql, project, "draft", "foreman", "draft", 600)
    add_entry(sql, project, "rejected", "foreman", "rejected", 800)
    sql(insert(t.budgets).values(id=project + "-budget", project_number=project, task_number="1",
                                 resource_type="labor", qty=2, uom="hrs"))
    query = {"project_number": project}

    manager = c["project_manager"]
    dashboard = manager.get("/dashboard", params=query).json()
    assert dashboard["kpis"]["pending_cost"] == 180 and dashboard["kpis"]["pending_count"] == 3
    pending = manager.get("/dashboard/entries", params={**query, "status_group": "pending", "limit": 1}).json()
    second = manager.get("/dashboard/entries", params={**query, "status_group": "pending", "offset": 1, "limit": 1}).json()
    assert pending["summary"] == second["summary"] == {"total": 3, "total_cost": 180}
    assert len(pending["rows"]) == len(second["rows"]) == 1
    assert pending["rows"][0]["id"] != second["rows"][0]["id"]
    personal_queue = manager.get("/dashboard/entries", params={**query, "status_group": "pending", "actionable_only": True}).json()
    assert [row["ref"] for row in personal_queue["rows"]] == [awaiting_manager]
    assert personal_queue["summary"] == {"total": 1, "total_cost": 30}
    assert [row["ref"] for row in manager.get("/approvals").json() if row["project_number"] == project] == [awaiting_manager]
    flagged_page = manager.get("/dashboard/entries", params={**query, "status_group": "pending", "flagged_only": True}).json()
    assert [row["ref"] for row in flagged_page["rows"]] == [flagged]
    approved = manager.get("/dashboard/entries", params={**query, "status_group": "approved"}).json()
    assert approved["summary"] == {"total": 1, "total_cost": 200}
    assert approved["rows"][0]["oracle_status"] == "none"

    foreman = c["foreman"]
    dashboard = foreman.get("/dashboard", params=query).json()
    assert dashboard["scope"] == "mine" and dashboard["kpis"]["entry_count"] == 2
    assert dashboard["cost_by_type"] == {}
    assert all(dashboard["kpis"][key] is None for key in ("actual_cost", "approved_cost", "pending_cost", "erp_queue"))
    assert dashboard["rows"][0]["actual_cost"] is None and dashboard["rows"][0]["actual"] == 3
    visible = foreman.get("/dashboard/entries", params={**query, "status_group": "active"}).json()
    assert visible["summary"] == {"total": 2, "total_cost": None}
    assert {row["ref"] for row in visible["rows"]} == {awaiting_manager, flagged}
    assert all(row["cost"] is None for row in visible["rows"])
    assert foreman.get("/transactions/" + store_entry).status_code == 404
    assert foreman.get("/dashboard/entries", params={**query, "status_group": "pending", "actionable_only": True}).status_code == 403

    store = c["store_manager"]
    assert store.get("/dashboard", params=query).json()["kpis"]["actual_cost"] == 200
    rows = store.get("/dashboard/entries", params={**query, "status_group": "active"}).json()["rows"]
    assert [row["ref"] for row in rows] == [store_entry]
    assert c["master_data_admin"].get("/dashboard/entries", params={**query, "status_group": "active"}).status_code == 403


def test_budget_breakdown_matches_material_item_net_consumption(c, sql):
    project = create_project(sql)
    cement, steel = project + "-cement", project + "-steel"
    sql(insert(t.items).values(id=cement, number=cement, description="Cement", uom="BAG", unit_cost=10))
    sql(insert(t.items).values(id=steel, number=steel, description="Steel", uom="TON", unit_cost=200))
    sql(insert(t.budgets).values(id=project + "-budget", project_number=project, task_number="1",
                                resource_type="material", item_number=cement, qty=75, uom="BAG"))
    steel_line = {"item_number": steel, "qty_consumed": 20, "uom": "TON", "cost": 4000}
    ref = add_entry(sql, project, "both", "foreman", "approved", 4900, kind="material", qty=110, lines=(
        {"item_number": cement, "qty_issued": 100, "qty_returned": 10, "qty_consumed": 90, "uom": "BAG", "cost": 900},
        steel_line,
    ))
    add_entry(sql, project, "steel", "admin", "approved", 4000, kind="material", qty=20, lines=(steel_line,))

    admin = c["admin"]
    budget = admin.get("/dashboard", params={"project_number": project}).json()["rows"][0]
    assert (budget["actual"], budget["pct"], budget["status"]) == (90, 120, "stopped")
    query = {"project_number": project, "task_number": "1", "type": "material",
             "status_group": "active", "item_number": cement}
    result = admin.get("/dashboard/entries", params=query).json()
    assert result["summary"] == {"total": 1, "total_cost": budget["actual_cost"], "total_qty": 90, "uom": "BAG"}
    [item] = result["rows"]
    assert (item["ref"], item["qty"], item["uom"], item["cost"]) == (ref, 90, "BAG", 900)
    entry = admin.get("/transactions/" + ref).json()
    assert entry["totals"]["cost"] == 4900 and len(entry["lines"]) == 2
    foreman = c["foreman"].get("/dashboard/entries", params=query).json()
    assert foreman["rows"][0]["cost"] is None and foreman["rows"][0]["qty"] == 90
