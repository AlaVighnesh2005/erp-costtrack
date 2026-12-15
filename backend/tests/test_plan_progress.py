"""Published plans compare with scoped actual entries and retain their estimated cost."""
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from backend.database import t


@pytest.fixture
def scope(sql, local_client):
    project = f"plan-progress-{uuid4().hex}"
    sql(insert(t.projects).values(id=project, number=project, name="Progress test"))
    sql(insert(t.tasks).values(id=project + "-task", project_number=project, number="1", name="Site work"))
    crew = project + "-crew"
    sql(insert(t.crews).values(id=crew, project_number=project, name="Site crew"))
    return {"project_number": project, "task_number": "1", "crew_id": crew}


def _publish(c, plan):
    created = c["admin"].post("/plans", plan)
    assert created.status_code == 200, created.text
    id_ = created.json()["id"]
    published = c["admin"].post(f"/plans/{id_}/publish")
    assert published.status_code == 200, published.text
    assert "costs" not in published.json()
    return id_


def _entry(sql, scope, kind, date, lines, qty, cost, *, state="approved", role="foreman", plan_id=None):
    id_ = uuid4().hex
    sql(insert(t.transactions).values(id=id_, ref=id_, **scope, date=date, type=kind,
        status=state, created_by_id=f"test-{role}", plan_id=plan_id,
        totals={"qty": qty, "cost": cost}, lines=lines, validation={}, approvals=[]))


def _report(client, plan_id):
    response = client.get(f"/reports/published-plans/{plan_id}/progress")
    assert response.status_code == 200, response.text
    return response.json()


def test_crew_progress_uses_published_rates_excludes_ambiguous_entries_and_protects_costs(c, sql, scope):
    code = scope["project_number"] + "-worker"
    grade = code + "-grade"
    sql(insert(t.employees).values(id=code, number=code, name="Test worker", grade=grade))
    sql(insert(t.rate_cards).values([
        {"id": code + "-class", "resource_type": "labor", "key": grade, "hour_type": "REG", "base_rate": 10,
         "multiplier": 1, "premium": 0, "effective_from": "2026-01-01"},
        {"id": code + "-override", "resource_type": "labor", "key": f"RES:{code}", "hour_type": "REG", "base_rate": 20,
         "multiplier": 1, "premium": 0, "effective_from": "2026-12-06"},
    ]))
    plan = {**scope, "kind": "crew", "shift": "Day", "start_date": "2026-12-05", "end_date": "2026-12-06",
            "lines": [{"resource_type": "labor", "resource_number": code, "hours": {"REG": 8}}]}
    plan_id = _publish(c, plan)
    sibling = _publish(c, {**plan, "shift": "Night", "start_date": "2026-12-06"})
    sql(update(t.rate_cards).where(t.rate_cards.c.key == grade).values(base_rate=500))

    hours = [{"hours": 5, "cost": 50, "rate_missing": False}]
    _entry(sql, scope, "labor", "2026-12-05", hours, 5, 50, state="pending_step2")
    _entry(sql, scope, "labor", "2026-12-06", hours, 5, 160, state="posted", role="admin", plan_id=plan_id)
    _entry(sql, scope, "labor", "2026-12-06", hours, 5, 100)
    _entry(sql, scope, "labor", "2026-12-06", hours, 5, 100, plan_id=sibling)
    _entry(sql, scope, "labor", "2026-12-06", hours, 5, 100, plan_id=plan_id, state="draft")
    _entry(sql, scope, "labor", "2026-12-06", hours, 5, 100, plan_id=plan_id, state="rejected")
    _entry(sql, {**scope, "crew_id": None}, "labor", "2026-12-05", hours, 5, 100)

    options = c["project_manager"].get("/reports/published-plans", params={"project_number": scope["project_number"]})
    assert options.status_code == 200, options.text
    assert {row["id"] for row in options.json()} == {plan_id, sibling}
    assert all(row["task_name"] == "Site work" and row["crew_name"] == "Site crew" for row in options.json())
    report = _report(c["project_manager"], plan_id)
    assert report["cost_baseline"] == "published" and report["baseline_saved_at"]
    assert report["rows"] == [{"key": "labor", "description": None, "unit": "hrs", "entry_count": 2,
        "approved_entries": 1, "review_entries": 1, "planned_qty": 16, "actual_qty": 10, "qty_difference": None,
        "planned_cost": 240, "actual_cost": 210, "bonus_cost": 0, "cost_difference": None}]
    personal = _report(c["foreman"], plan_id)
    assert personal["personal_scope"] and personal["cost_baseline"] is None
    assert personal["rows"] == [{"key": "labor", "description": None, "unit": "hrs", "entry_count": 1,
        "approved_entries": 0, "review_entries": 1, "planned_qty": 16, "actual_qty": 5, "qty_difference": None}]
    assert len(c["foreman"].get(f"/reports/published-plans/{plan_id}/entries", params={"group": "labor"}).json()["entries"]) == 1
    assert len(c["admin"].get(f"/reports/published-plans/{plan_id}/entries", params={"group": "labor"}).json()["entries"]) == 2
    assert c["store_manager"].get(f"/reports/published-plans/{plan_id}/progress").status_code == 404
    assert c["pending"].get(f"/reports/published-plans/{plan_id}/progress").status_code == 403


def test_material_progress_counts_consumption_and_distinguishes_missing_and_zero_cost(c, sql, scope):
    cement, water, sand = (scope["project_number"] + suffix for suffix in ("-cement", "-water", "-sand"))
    sql(insert(t.items).values([
        {"id": code, "number": code, "description": label, "uom": unit, "unit_cost": cost}
        for code, label, unit, cost in ((cement, "Cement", "BAG", 1), (water, "Water", "L", 0), (sand, "Sand", "KG", None))]))
    plan = {**scope, "kind": "material", "start_date": "2026-12-01", "end_date": "2026-12-08", "lines": [
        {"item_number": cement, "planned_qty": 80}, {"item_number": water, "planned_qty": 1},
        {"item_number": sand, "planned_qty": 1},
    ]}
    plan_id = _publish(c, plan)
    _entry(sql, {**scope, "crew_id": None}, "material", "2026-12-08", [
        {"item_number": cement, "uom": "BAG", "qty_issued": 100, "qty_returned": 5, "qty_consumed": 95, "cost": 95},
        {"item_number": water, "uom": "L", "qty_consumed": 1, "unit_cost_missing": False, "cost": 0},
        {"item_number": sand, "uom": "KG", "qty_consumed": 1, "unit_cost_missing": True, "cost": 0},
    ], 97, 95, role="store_manager")
    data = _report(c["store_manager"], plan_id)
    rows = {row["key"]: row for row in data["rows"]}
    assert data["personal_scope"]
    assert rows[cement] == {"key": cement, "description": "Cement", "unit": "BAG", "entry_count": 1,
        "approved_entries": 1, "review_entries": 0, "actual_quantities": [{"quantity": 95, "unit": "BAG"}],
        "planned_qty": 80, "actual_qty": 95, "qty_difference": None,
        "planned_cost": 80, "actual_cost": 95, "bonus_cost": 0, "cost_difference": None}
    admin_rows = {row["key"]: row for row in _report(c["admin"], plan_id)["rows"]}
    assert admin_rows[cement]["qty_difference"] == admin_rows[cement]["cost_difference"] == 15
    assert admin_rows[water]["cost_difference"] == 0 and admin_rows[water]["unit"] == "L"
    assert rows[sand]["planned_cost"] is None and rows[sand]["actual_cost"] is None

    # A plan published before this feature has no saved estimate.
    legacy = scope["project_number"] + "-legacy"
    sql(insert(t.plans).values(id=legacy, status="published", **plan))
    sql(update(t.items).where(t.items.c.number == cement).values(unit_cost=2))
    data = _report(c["cost_controller"], legacy)
    assert data["cost_baseline"] == "current_rates" and data["rows"][0]["review_entries"] == 1
    assert data["rows"][0]["planned_cost"] == 160


def _submit(c, scope, kind, lines, *, role="admin", date="2026-12-05", **fields):
    response = c[role].post("/transactions", {**scope, "date": date, "type": kind, "action": "submit",
                                               "lines": lines, **fields})
    assert response.status_code == 200, response.text
    return response.json()


def _crew_plan(sql, scope):
    worker = scope["project_number"] + "-worker"
    sql(insert(t.employees).values(id=worker, number=worker, name="Progress worker"))
    sql(insert(t.rate_cards).values(id=worker, resource_type="labor", key=f"RES:{worker}",
        hour_type="REG", base_rate=20, multiplier=1, premium=0, effective_from="2026-01-01"))
    plan = {**scope, "kind": "crew", "shift": "Day", "start_date": "2026-12-05", "end_date": "2026-12-05",
            "lines": [{"resource_type": "labor", "resource_number": worker, "hours": {"REG": 8}}]}
    return worker, plan


def _material_plans(sql, scope):
    items = [scope["project_number"] + f"-item-{index}" for index in (1, 2)]
    sql(insert(t.items).values([dict(id=item, number=item, description=item, uom="BAG", unit_cost=4)
                               for item in items]))
    return [{**scope, "crew_id": None, "kind": "material", "start_date": "2026-12-05", "end_date": "2026-12-06",
             "lines": [{"item_number": item, "planned_qty": qty}]} for item, qty in zip(items, (80, 50))]


def test_material_issue_uses_each_items_plan_in_reports_and_autofill(c, sql, scope):
    cement_plan, rebar_plan = _material_plans(sql, scope)
    cement, rebar = (plan["lines"][0]["item_number"] for plan in (cement_plan, rebar_plan))
    first, second = (_publish(c, plan) for plan in (cement_plan, rebar_plan))
    entry = _submit(c, {**scope, "crew_id": None}, "material", [
        {"item_number": cement, "qty_issued": 100, "qty_returned": 5}, {"item_number": rebar, "qty_issued": 10},
    ], role="store_manager", plan_id=first)
    assert [(line["planned_qty"], line["period_used"]) for line in entry["lines"]] == [(80, 95), (50, 10)]
    params = {"project_number": scope["project_number"], "task_number": scope["task_number"], "date": "2026-12-05"}
    choice = c["store_manager"].get("/plans/material-autofill", params=params).json()
    assert choice["plan"] is None and {row["id"] for row in choice["plan_choices"]} == {first, second}
    for plan, item, used in ((first, cement, 95), (second, rebar, 10)):
        rows = _report(c["admin"], plan)["rows"]
        assert [(row["key"], row["actual_qty"]) for row in rows] == [(item, used)]
        filled = c["store_manager"].get("/plans/material-autofill", params={**params, "plan_id": plan}).json()
        assert filled["plan"]["id"] == plan and filled["lines"][0]["used_qty"] == used
        assert "baseline_details" not in filled["plan"]


@pytest.mark.parametrize("legacy", [False, True])
def test_new_overlap_keeps_existing_match_but_lists_new_conflict(c, sql, scope, legacy):
    plan, _ = _material_plans(sql, scope)
    item = plan["lines"][0]["item_number"]
    first = _publish(c, plan)
    material_scope = {**scope, "crew_id": None}
    if legacy:
        _entry(sql, material_scope, "material", "2026-12-05",
               [{"item_number": item, "qty_consumed": 95, "uom": "BAG", "cost": 380}], 95, 380)
    else:
        _submit(c, material_scope, "material", [{"item_number": item, "qty_issued": 95}])
    second = _publish(c, plan)
    entry = _submit(c, material_scope, "material", [{"item_number": item, "qty_issued": 10}], date="2026-12-06",
                    role="store_manager", plan_id=second)
    assert entry["lines"][0]["tolerance_status"] == "plan_review"
    for plan_id, recorded in ((first, 95), (second, 0)):
        row = _report(c["admin"], plan_id)["rows"][0]
        assert (row["actual_qty"], row["review_entries"], row["qty_difference"]) == (recorded, 1, None)
        params = {"group": item, "needs_review": True}
        review = c["admin"].get(f"/reports/published-plans/{plan_id}/entries", params=params).json()
        assert [row["ref"] for row in review["entries"]] == [entry["ref"]]
        assert c["foreman"].get(f"/reports/published-plans/{plan_id}/entries", params=params).json()["entries"] == []


def test_plan_estimate_is_preserved_on_repeat_and_protected_after_manual_work(c, sql, scope):
    worker, plan = _crew_plan(sql, scope)
    pid = _publish(c, plan)
    original = _report(c["admin"], pid)
    sql(update(t.rate_cards).where(t.rate_cards.c.id == worker).values(base_rate=50))
    assert c["admin"].put(f"/plans/{pid}", plan).json()["status"] == "published"
    assert c["admin"].post(f"/plans/{pid}/publish").status_code == 200
    assert _report(c["admin"], pid) == original
    _submit(c, scope, "labor", [{"resource_number": worker, "hour_type": "REG", "hours": 8}])
    changed = {**plan, "lines": [{**plan["lines"][0], "hours": {"REG": 12}}]}
    assert c["admin"].put(f"/plans/{pid}", changed).status_code == 409
    assert _report(c["admin"], pid)["rows"][0]["planned_cost"] == 160


def test_stale_plan_link_does_not_hide_hours_and_bonus_is_separate(c, sql, scope):
    worker, plan = _crew_plan(sql, scope)
    first = _publish(c, plan)
    second = _publish(c, {**plan, "start_date": "2026-12-06", "end_date": "2026-12-06"})
    entry = _submit(c, scope, "labor", [{"resource_number": worker, "hour_type": "REG", "hours": 8}],
                    role="foreman", date="2026-12-06", plan_id=first, mode="plan", source="plan",
                    bonuses=[{"resource_number": worker, "bonus_type": "Safety", "amount": 25}])
    assert entry["plan_id"] is None and entry["mode"] == "manual"
    assert sql(select(t.plan_actual_links.c.plan_id).where(t.plan_actual_links.c.transaction_id == entry["id"])).scalar_one() == second
    assert _report(c["admin"], first)["rows"][0]["actual_qty"] == 0
    row = _report(c["admin"], second)["rows"][0]
    assert (row["actual_qty"], row["actual_cost"], row["bonus_cost"], row["cost_difference"]) == (8, 185, 25, 0)
    assert "bonus_cost" not in _report(c["foreman"], second)["rows"][0]


def test_material_units_are_frozen_and_history_remains_separate(c, sql, scope):
    plan, _ = _material_plans(sql, scope)
    item = plan["lines"][0]["item_number"]
    pid = _publish(c, plan)
    material_scope = {**scope, "crew_id": None}
    _submit(c, material_scope, "material", [{"item_number": item, "qty_issued": 100, "qty_returned": 5}])
    sql(update(t.items).where(t.items.c.number == item).values(uom="KG"))
    row = _report(c["admin"], pid)["rows"][0]
    assert row["unit"] == "BAG" and row["actual_quantities"] == [{"unit": "BAG", "quantity": 95}]
    entry = _submit(c, material_scope, "material", [{"item_number": item, "qty_issued": 10}], date="2026-12-06")
    assert entry["lines"][0]["tolerance_status"] == "plan_review"
    row = _report(c["admin"], pid)["rows"][0]
    assert row["actual_qty"] is None and row["qty_difference"] is None
    assert row["actual_quantities"] == [{"unit": "BAG", "quantity": 95}, {"unit": "KG", "quantity": 10}]
