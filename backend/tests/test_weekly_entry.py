"""Weekly capture preserves the dated accounting and approval workflow."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import insert

from backend import engine, server
from backend.core import db, tables


WEEK_START = "2026-11-23"
MONDAY = WEEK_START
WEDNESDAY = "2026-11-25"


@pytest.fixture
def week_project(local_client):
    number = f"WEEK-{uuid4().hex[:10]}"

    async def create():
        async with db.transaction():
            await db.execute(insert(tables.projects).values(id=number, number=number, name="Weekly test project",
                                                           status="Active", source="local"))
            await db.execute(insert(tables.tasks).values(id=number, project_number=number, number="1",
                                                        name="Weekly work", status="Active"))

    local_client.portal.call(create)
    return number


def weekly(project, kind="labor", action="submit"):
    lines = {
        "labor": [{"resource_number": "E-10021", "hour_type": "REG", "hours": 8}],
        "equipment": [{"resource_number": "EXC-014", "hour_type": "REG", "hours": 4}],
        "material": [{"item_number": "CEM-OPC53", "qty_issued": 10, "qty_returned": 2}],
    }
    first = {"type": kind, "project_number": project, "task_number": "1", "mode": "manual",
             "date": MONDAY, "lines": lines[kind]}
    second = {**first, "date": WEDNESDAY, "lines": deepcopy(first["lines"])}
    return {"id": str(uuid4()), "request_id": str(uuid4()), "week_start": WEEK_START,
            "action": action, "revision": 0, "days": [second, first]}


def decide(client, response, step, day_ids=None, *, reason=None):
    action = "reject" if reason else "approve"
    payload = {"step": step, "transaction_ids": day_ids or [day["id"] for day in response["days"]]}
    payload.update({"reason": reason} if reason else {"comment": "Reviewed actual work"})
    return client.post(f"/transactions/week/{response['id']}/{action}", payload)


@pytest.mark.parametrize("kind,author", [("labor", "foreman"), ("equipment", "foreman"), ("material", "store_manager")])
def test_week_approval_queues_each_real_work_date(c, week_project, kind, author):
    body = weekly(week_project, kind)
    if kind == "equipment":
        body["days"][0]["lines"][0].update(hour_type="DOWN", reason_code="BRK-HYD")
    preview = c[author].post("/transactions/week/preview", body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["valid"], preview.text
    assert c[author].get("/transactions", params={"project_number": week_project}).json() == []

    created = c[author].post("/transactions/week", body)
    assert created.status_code == 200, created.text
    week = created.json()
    assert [day["date"] for day in week["days"]] == [MONDAY, WEDNESDAY]
    assert all(day["status"] == "pending_step1" and day["weekly_entry_id"] == week["id"] for day in week["days"])
    repeat = c[author].post("/transactions/week", body)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json() == week
    day = week["days"][0]
    assert c["admin"].post(f"/transactions/{day['id']}/approve", {"comment": ""}).status_code == 409
    first_review = decide(c["project_manager"], week, "pending_step1")
    assert first_review.status_code == 200, first_review.text
    if kind == "equipment":
        mixed = first_review.json()
        assert [day["status"] for day in mixed["days"]] == ["pending_step2", "pending_special"]
        premature = decide(c["cost_controller"], mixed, "pending_step2")
        assert premature.status_code == 409, premature.text
        special = decide(c["cost_controller"], mixed, "pending_special", [mixed["days"][1]["id"]])
        assert special.status_code == 200, special.text
        assert all(day["status"] == "pending_step2" for day in special.json()["days"])
    final = decide(c["cost_controller"], week, "pending_step2")
    assert final.status_code == 200, final.text
    assert all(day["status"] == "approved" for day in final.json()["days"])
    assert decide(c["cost_controller"], week, "pending_step2").status_code == 409
    for day in week["days"]:
        records = c["admin"].get(f"/transactions/{day['id']}").json()["cost_transactions"]
        project_costs = [row for row in records if row["kind"] == "project_cost"]
        assert len(project_costs) == 1
        cost = project_costs[0]
        assert cost["status"] == "queued" and cost["attempts"] == 0
        assert cost["payload"]["ExpenditureItemDate"] == day["date"]


def test_week_draft_conflicts_replay_and_revision(c, week_project):
    body = weekly(week_project, action="draft")
    daily = {**body["days"][0], "action": "draft"}
    existing = c["foreman"].post("/transactions", daily)
    assert existing.status_code == 200, existing.text
    conflicts = c["foreman"].post("/transactions/week/preview", body).json()
    assert not conflicts["valid"]
    assert conflicts["conflicts"] == [{"date": WEDNESDAY, "ref": existing.json()["ref"]}]
    assert c["foreman"].post("/transactions/week", body).status_code == 409

    body["days"].pop(0)
    saved = c["foreman"].post("/transactions/week", body)
    assert saved.status_code == 200, saved.text
    draft = saved.json()
    assert draft["revision"] == 1 and draft["editable_dates"] == [MONDAY]
    assert c["store_manager"].get(f"/transactions/week/{draft['id']}").status_code == 404
    monday = body["days"][0]
    assert c["foreman"].put(f"/transactions/{draft['days'][0]['id']}", monday).status_code == 409
    assert c["foreman"].post("/transactions", monday).status_code == 409

    edit = {**deepcopy(body), "revision": 1, "request_id": str(uuid4())}
    edit["days"][0]["lines"][0]["hours"] = 6
    revised = c["foreman"].post("/transactions/week", edit)
    assert revised.status_code == 200, revised.text
    assert revised.json()["days"][0]["id"] == draft["days"][0]["id"]
    assert revised.json()["days"][0]["lines"][0]["hours"] == 6
    assert c["foreman"].post("/transactions/week", body).status_code == 409
    assert c["foreman"].get(f"/transactions/week/{draft['id']}").json()["revision"] == 2


def test_week_rejection_leaves_other_days_locked(c, week_project):
    body = weekly(week_project)
    original = c["foreman"].post("/transactions/week", body)
    assert original.status_code == 200, original.text
    week = original.json()
    rejected = decide(c["project_manager"], week, "pending_step1", [week["days"][0]["id"]], reason="Recheck hours")
    assert rejected.status_code == 200, rejected.text
    editable = c["foreman"].get(f"/transactions/week/{week['id']}").json()
    assert editable["status"] == "changes_requested" and editable["editable_dates"] == [MONDAY]

    edit = {**body, "revision": editable["revision"], "request_id": str(uuid4())}
    assert c["foreman"].post("/transactions/week", edit).status_code == 409
    edit["days"] = [next(day for day in body["days"] if day["date"] == MONDAY)]
    edit["days"][0]["lines"][0]["hours"] = 4
    repaired = c["foreman"].post("/transactions/week", edit)
    assert repaired.status_code == 200, repaired.text
    result = repaired.json()
    assert [day["status"] for day in result["days"]] == ["pending_step1", "pending_step1"]
    assert [day["id"] for day in result["days"]] == [day["id"] for day in week["days"]]
    assert result["days"][0]["lines"][0]["hours"] == 4
    assert result["days"][1]["lines"][0]["hours"] == 8


def test_week_cumulative_budget_blocks_second_day_and_rolls_back(c, week_project, local_client, monkeypatch):
    async def budget():
        await db.execute(insert(tables.budgets).values(id=week_project, project_number=week_project,
                                                       task_number="1", resource_type="labor", qty=10))

    async def strict_settings(**options):
        return {**await original_settings(**options), "budget_behavior": "stop"}

    local_client.portal.call(budget)
    original_settings = engine.get_settings
    monkeypatch.setattr(engine, "get_settings", strict_settings)
    monkeypatch.setattr(server, "get_settings", strict_settings)
    body = weekly(week_project)
    review = c["foreman"].post("/transactions/week/preview", body)
    assert review.status_code == 200, review.text
    assert not review.json()["valid"]
    assert review.json()["days"][0]["error"] is None
    assert "Budget exceeded" in review.json()["days"][1]["error"]

    rejected = c["foreman"].post("/transactions/week", body)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"]["days"][0]["date"] == WEDNESDAY
    assert c["foreman"].get(f"/transactions/week/{body['id']}").status_code == 404
    assert c["foreman"].get("/transactions", params={"project_number": week_project}).json() == []


def test_custom_range_persists_inclusive_bounds_and_preserves_work_dates(c, week_project):
    start = "2026-11-25"
    end = "2026-12-03"
    body = weekly(week_project, action="draft")
    body.update(week_start=start, range_end=end)
    body["days"][0]["date"] = end
    body["days"][1]["date"] = start
    duplicate = deepcopy(body)
    duplicate["days"][0]["lines"].append(deepcopy(duplicate["days"][0]["lines"][0]))
    blocked = c["foreman"].post("/transactions/week", duplicate)
    assert blocked.status_code == 400, blocked.text
    assert "once per date" in blocked.text
    body["days"][0]["lines"].append({"resource_number": "E-10021", "hour_type": "OT", "hours": 2})
    saved = c["foreman"].post("/transactions/week", body)
    assert saved.status_code == 200, saved.text
    reopened = c["foreman"].get(f"/transactions/week/{body['id']}")
    assert reopened.status_code == 200, reopened.text
    fetched = reopened.json()
    assert fetched["id"] == saved.json()["id"]
    assert [d["id"] for d in fetched["days"]] == [d["id"] for d in saved.json()["days"]]
    assert [fetched["week_start"], fetched["range_end"]] == [start, end]
    assert [day["date"] for day in fetched["days"]] == [start, end]
    assert {line["hour_type"] for line in fetched["days"][-1]["lines"]} == {"REG", "OT"}


def test_custom_range_validation_handles_more_than_seven_dates():
    from datetime import date, timedelta
    from pydantic import ValidationError
    from backend.server import WeekApprovalDecision, WeekIn

    body = weekly("P")
    day = body["days"][0]
    body.update(week_start="2026-11-25", range_end="2026-12-03", days=[
        {**day, "date": (date(2026, 11, 25) + timedelta(days=offset)).isoformat()} for offset in range(9)
    ])
    assert len(WeekIn.model_validate(body).days) == 9
    assert len(WeekApprovalDecision(step="pending_step1", transaction_ids=[str(uuid4()) for _ in range(9)]).transaction_ids) == 9
    for invalid in ({**body, "range_end": "2026-12-02"}, {**body, "range_end": "2026-11-24"}):
        with pytest.raises(ValidationError):
            WeekIn.model_validate(invalid)

def test_submitting_selected_dates_keeps_the_other_draft_in_the_same_week(c, week_project):
    foreman = c["foreman"]
    body = weekly(week_project, action="draft")
    saved = foreman.post("/transactions/week", body)
    assert saved.status_code == 200, saved.text
    day_by_date = {day["date"]: day for day in saved.json()["days"]}
    first_date = next(day for day in body["days"] if day["date"] == MONDAY)
    submitted = foreman.post("/transactions/week", {
        **body, "action": "submit", "request_id": str(uuid4()), "revision": saved.json()["revision"], "days": [first_date],
    })
    assert submitted.status_code == 200, submitted.text
    week = submitted.json()
    assert [(day["date"], day["status"]) for day in week["days"]] == [(MONDAY, "pending_step1"), (WEDNESDAY, "draft")]
    assert week["days"][1]["id"] == day_by_date[WEDNESDAY]["id"]
    assert week["editable_dates"] == [WEDNESDAY]
    assert sum(row["weekly_entry_id"] == week["id"] for row in foreman.get("/my-work").json()["drafts"]) == 1
    assert c["admin"].get(f"/transactions/week/{week['id']}", params={"mine": True}).status_code == 404
    assert foreman.get(f"/transactions/week/{week['id']}", params={"mine": True}).json()["days"] == week["days"]

    second_date = next(day for day in body["days"] if day["date"] == WEDNESDAY)
    response = foreman.post("/transactions/week", {
        **body, "action": "submit", "request_id": str(uuid4()), "revision": week["revision"], "days": [second_date],
    })
    assert response.status_code == 200, response.text
    assert [day["status"] for day in response.json()["days"]] == ["pending_step1", "pending_step1"]

def test_custom_hour_uses_dated_rates_and_preserves_the_approved_amount(c, local_client, week_project):
    admin, foreman = c["admin"], c["foreman"]
    original_source = admin.get("/settings").json()["rate_source"]["labor"]

    def switch(source):
        return local_client.patch("/api/settings/rate-source/labor", headers=admin.h, json={"source": source})
    assert switch("app").status_code == 200
    try:
        code = "NIGHT_" + uuid4().hex[:7].upper()
        hour = admin.post("/hour-types", {"resource_type": "labor", "code": code, "name": "Night shift",
            "expenditure_type": "QA Night Labor", "requires_reason": False})
        assert hour.status_code == 201, hour.text
        worker = admin.get("/md/employees", params={"q": "E-10021"}).json()["rows"][0]
        entry = {"type": "labor", "project_number": week_project, "task_number": "1", "date": MONDAY,
                 "action": "submit", "mode": "manual", "lines": [{"resource_number": worker["number"],
                     "hour_type": code, "hours": 4}]}
        missing = admin.post("/transactions/preview", entry)
        assert missing.status_code == 200 and missing.json()["lines"][0]["rate_missing"] is True
        rate = {"resource_type": "labor", "key": worker["grade"], "hour_type": code,
                "base_rate": 0, "effective_from": MONDAY, "multiplier": 1, "premium": 0}
        first = admin.post("/rate-cards", rate)
        assert first.status_code == 200, first.text
        first = first.json()

        submitted = foreman.post("/transactions", entry)
        assert submitted.status_code == 200, submitted.text
        ref = submitted.json()["id"]
        endpoint = f"/transactions/{ref}"
        assert c["project_manager"].post(endpoint + "/approve", {"comment": ""}).status_code == 200
        assert c["cost_controller"].post(endpoint + "/approve", {"comment": ""}).status_code == 200

        newer = admin.post(f"/rate-cards?replaces={first['id']}",
                           {**rate, "effective_from": WEDNESDAY, "base_rate": 25})
        assert newer.status_code == 200, newer.text
        assert admin.delete(f"/rate-cards/{first['id']}").status_code == 409
        later = admin.post("/transactions/preview", {**entry, "date": WEDNESDAY})
        assert later.json()["lines"][0]["cost"] == 100
        approved = admin.get(endpoint).json()
        assert approved["lines"][0]["rate_missing"] is False
        cost = approved["cost_transactions"][0]
        assert cost["payload"]["ExpenditureType"] == "QA Night Labor"
        assert cost["payload"]["RawCostInTransactionCurrency"] == 0
    finally:
        assert switch(original_source).status_code == 200
