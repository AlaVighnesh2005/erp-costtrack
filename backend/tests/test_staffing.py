"""Oracle staffing through CostBridge sessions, with a simulated Oracle tenant."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import json
from threading import Event
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import insert, select, update

from backend import server, staffing
from backend.core import db, tables
from backend.erp import OracleFusionAdapter


@pytest.fixture
def staffing_case(local_client, sql, monkeypatch):
    suffix = uuid4().hex[:8]
    project_number = f"STAFF-{suffix}"
    employee_number = f"002-{suffix}"
    person_id = 9007199254740995 + int(suffix, 16)
    team_id = person_id + 2
    role = "Project Participant"
    start_date, end_date = "2026-11-30", "2026-12-01"
    project = {"ProjectId": 1001, "ProjectNumber": project_number, "ProjectName": "Construction",
               "ProjectStatus": "Active", "ProjectStartDate": "2026-01-01", "ProjectEndDate": "2026-12-31"}
    worker = {"PersonId": person_id, "PersonNumber": employee_number, "DisplayName": "D'Arcy Installer",
              "names": {"items": [{"DisplayName": "D'Arcy Installer"}]}}
    calls, roster = [], []
    controls = {"denied": False, "timeout": False, "hide_team": False, "inactive_date": None}

    async def oracle(request):
        assert db._connection.get() is None, "Oracle requests must run outside database transactions"
        account = base64.b64decode(request.headers["Authorization"].split()[1]).decode().split(":")[0]
        resource = request.url.path.split("/resources/11.13.18.05/")[1]
        params = dict(request.url.params)
        if request.method == "POST":
            calls.append((account, resource, json.loads(request.content)))
            if controls["denied"]:
                return httpx.Response(403, text="private error details")
            if controls.get("post_status"):
                return httpx.Response(controls["post_status"])
            if controls.get("dispatched"):
                controls["dispatched"].set()
                assert await asyncio.to_thread(controls["release"].wait, 30)
            row = {**calls[-1][2], "TeamMemberId": team_id, "TrackTimeFlag": False}
            roster.append(row)
            if controls["timeout"]:
                controls["hide_team"] = True
                raise httpx.ReadTimeout("Delivery unknown", request=request)
            return httpx.Response(201, json=row)

        if resource == "projects":
            rows = [project] if project_number in params.get("q", "") else []
        elif resource == "workers":
            assert "q" in params
            if params["q"].startswith("UPPER"):
                assert "D''ARCY" in params["q"]
            day, gap = params.get("effectiveDate"), controls["inactive_date"]
            active = {"AssignmentStatusType": "ACTIVE"}
            if not controls.get("point_lookup"):
                start, end = "2026-01-01", "2026-12-31"
                if gap and day and day < gap:
                    end = (date.fromisoformat(gap) - timedelta(days=1)).isoformat()
                if gap and day and day > gap:
                    start = (date.fromisoformat(gap) + timedelta(days=1)).isoformat()
                active.update(EffectiveStartDate=start, EffectiveEndDate=end)
            rows = [{**worker, "workRelationships": [] if gap and day == gap else [
                {"WorkerType": "E", "assignments": [active]},
            ]}]
        elif resource == "projectRolesLOV":
            rows = [{"ProjectRoleName": role, "RoleName": "Project Team Member"},
                    {"ProjectRoleName": "Project Manager", "RoleName": "Project Manager"}]
        elif resource.endswith("/child/ProjectTeamMembers"):
            rows = [] if controls["hide_team"] else roster
        elif resource.endswith("/child/Tasks"):
            rows = [{"TaskNumber": "1", "TaskName": "Chargeable task", "ChargeableFlag": True,
                     "LowestLevelTask": True, "TaskStartDate": "2026-01-01", "TaskFinishDate": "2026-12-31"}]
        else:
            raise AssertionError(resource)
        return httpx.Response(200, json={"items": rows, "hasMore": False})

    @asynccontextmanager
    async def connection(adapter):
        async with httpx.AsyncClient(auth=adapter.auth, transport=httpx.MockTransport(oracle)) as client:
            yield client

    async def verify(username, password):
        assert password == "staffing-test-only"
        return {"username": username, "name": username, "email": "", "person_id": None, "person_number": None}

    manager = f"planner.{suffix}"
    foreman = f"foreman.{suffix}"
    admin = f"admin.{suffix}"
    monkeypatch.setenv("ORACLE_ROLE_MAP", json.dumps({manager: "project_manager", foreman: "foreman", admin: "admin"}))
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://oracle.test")
    monkeypatch.setattr(server, "_oracle_verify", verify)
    monkeypatch.setattr(OracleFusionAdapter, "connection", connection)

    def login(account):
        reply = local_client.post("/api/auth/oracle-login", json={"username": account, "password": "staffing-test-only"})
        assert reply.status_code == 200, reply.text
        local_client.cookies.clear()
        return {"Authorization": f"Bearer {reply.json()['token']}"}

    sql(insert(tables.projects).values(id=project_number, number=project_number, name="Construction", source="oracle", erp_id=1001))
    sql(insert(tables.tasks).values(id=project_number+"-1", project_number=project_number, number="1", name="Chargeable",
        source="oracle", chargeable=True, lowest_level=True, start_date="2026-01-01", end_date="2026-12-31"))
    body = {"project_number": project_number, "employee_number": employee_number, "person_id": str(person_id),
            "project_role": role, "start_date": start_date, "end_date": end_date}
    controls["admin_headers"] = login(admin)
    return local_client, body, login(manager), login(foreman), manager, team_id, calls, roster, controls


def test_pending_assignments_are_read_only_and_scoped_to_their_author(staffing_case):
    client, body, manager, foreman, _, team_id, calls, _, controls = staffing_case
    controls["timeout"] = True
    assert client.post("/api/staffing/assignments", json=body, headers=manager).status_code == 409
    path = "/api/staffing/assignments/pending"
    params = {"project_number": body["project_number"]}
    rows = client.get(path, params=params, headers=manager)
    assert rows.status_code == 200, rows.text
    original, = rows.json()
    assert all(original[key] == body[key] for key in ("person_id", "employee_number", "start_date", "end_date", "project_role"))
    assert client.get(path, params=params, headers=controls["admin_headers"]).json() == []
    assert client.get(path, params=params, headers=foreman).status_code == 403
    assert len(calls) == 1
    controls["hide_team"] = False
    verified = client.post("/api/staffing/assignments/check", json=body, headers=manager)
    assert verified.json()["assignment"]["team_member_id"] == str(team_id)
    assert client.get(path, params=params, headers=manager).json() == []
    assert len(calls) == 1


def test_manager_assigns_one_worker_and_loads_a_published_plan_on_eligible_dates(staffing_case, sql):
    client, body, manager, foreman, manager_name, team_id, calls, roster, _ = staffing_case
    search = client.get("/api/staffing/workers", params={"q": "D'Arcy"}, headers=manager)
    assert search.status_code == 200, search.text
    assert search.json()["workers"][0]["person_id"] == body["person_id"]
    assert not sql(select(tables.employees).where(tables.employees.c.number == body["employee_number"])).all()

    assignment_url = "/api/staffing/assignments"
    assert client.post(assignment_url, json=body, headers=foreman).status_code == 403
    assert client.post(assignment_url, json=body, headers={"Authorization": "Bearer project_manager"}).status_code == 403
    assert client.post(assignment_url, json={**body, "project_role":"Project Manager"}, headers=manager).status_code == 409
    assert not calls
    earlier_revision = client.portal.call(staffing.ec.start_roster_read)
    response = client.post(assignment_url, json=body, headers=manager)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "assigned"
    assert response.json()["assignment"]["team_member_id"] == str(team_id)
    async def save_earlier_snapshot():
        with pytest.raises(staffing.ec.RosterChanged):
            await staffing.ec.persist_team(body["project_number"], [], [], read_revision=earlier_revision)
    client.portal.call(save_earlier_snapshot)
    assert sql(select(tables.project_team_members.c.team_member_id).where(
        tables.project_team_members.c.project_number == body["project_number"])).scalar_one() == team_id
    assert calls == [(manager_name, "projects/1001/child/ProjectTeamMembers", {"PersonId": int(body["person_id"]),
        "ProjectRole": body["project_role"], "StartDate": body["start_date"], "FinishDate": body["end_date"]})]
    again = client.post(assignment_url, json=body, headers=manager)
    assert again.status_code == 200 and again.json()["status"] == "already_assigned"
    overlap = client.post(assignment_url, headers=manager, json={**body, "end_date":"2026-12-02"})
    assert overlap.status_code == 409 and "overlapping" in overlap.json()["detail"]
    assert len(calls) == len(roster) == 1

    crew = client.post("/api/crews", headers=manager, json={"name": "Staffing crew", "project_number": body["project_number"]})
    assert crew.status_code == 200, crew.text
    scope = {"project_number": body["project_number"], "task_number":"1", "crew_id":crew.json()["id"]}
    plan = client.post("/api/plans", headers=manager, json={**scope, "kind": "crew", "shift": f"Shift {scope['crew_id']}",
        "start_date": body["start_date"], "end_date":"2026-12-02",
        "lines":[{"resource_type":"labor", "resource_number":body["employee_number"], "hours":{"REG": 8}}]})
    assert plan.status_code == 200, plan.text
    publication = client.post(f"/api/plans/{plan.json()['id']}/publish", headers=manager)
    assert publication.status_code == 200, publication.text
    for day, expected in [(body["start_date"], True), (body["end_date"], True), ("2026-12-02", False)]:
        params = {**scope, "date": day, "type": "labor"}
        context = client.get("/api/entry/context", headers=foreman, params={**params, "refresh": True})
        assert context.status_code == 200, context.text
        assert any(row["number"] == body["employee_number"] for row in context.json()["resources"]) is expected
        loaded = client.get("/api/plans/autofill", headers=foreman, params=params)
        assert loaded.status_code == 200, loaded.text
        assert any(row["resource_number"] == body["employee_number"] for row in loaded.json()["lines"]) is expected


def test_timeout_and_delayed_visibility_reconcile_without_another_create(staffing_case, sql):
    client, body, manager, _, _, team_id, calls, _, controls = staffing_case
    url = "/api/staffing/assignments"
    absent = client.post(f"{url}/check", json=body, headers=manager)
    assert absent.status_code == 404 and not calls
    controls["timeout"] = True
    for _ in range(2):
        response = client.post(url, json=body, headers=manager)
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "assignment_unconfirmed"
    assert len(calls) == 1
    assert not sql(select(tables.project_team_members).where(tables.project_team_members.c.project_number == body["project_number"])).all()
    controls.update(hide_team=False, inactive_date=body["start_date"])
    checked = client.post(f"{url}/check", json=body, headers=manager)
    assert checked.status_code == 200, checked.text
    assert checked.json()["status"] == "confirmed" and checked.json()["assignment"]["team_member_id"] == str(team_id)
    assert len(calls) == 1
    assert not sql(select(staffing.attempts).where(staffing.attempts.c.project_number == body["project_number"])).all()


def test_oracle_confirmation_can_finish_after_a_local_save_failure(staffing_case, monkeypatch):
    client, body, manager, _, _, _, calls, _, _ = staffing_case
    url = "/api/staffing/assignments"

    async def save_unavailable(*args, **kwargs):
        raise RuntimeError("Simulated local save failure")

    with monkeypatch.context() as patch:
        patch.setattr(staffing, "finish_confirmation", save_unavailable)
        response = client.post(url, json=body, headers=manager)
    assert response.status_code == 409
    assert "Oracle verified the assignment. CostBridge could not save it." in response.json()["detail"]["message"]
    confirmed = client.post(url + "/check", json=body, headers=manager)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed" and len(calls) == 1


def test_concurrent_assignment_requests_send_one_oracle_post(staffing_case):
    client, body, manager, _, _, _, calls, _, controls = staffing_case
    url = "/api/staffing/assignments"
    controls.update(dispatched=Event(), release=Event())

    def assign():
        return client.post(url, json=body, headers=manager)

    with ThreadPoolExecutor(max_workers=2) as callers:
        first = callers.submit(assign)
        try:
            assert controls["dispatched"].wait(25)
            second = callers.submit(assign).result(timeout=25)
            assert second.status_code == 409 and second.json()["detail"]["code"] == "assignment_unconfirmed"
        finally:
            controls["release"].set()
        assert first.result(timeout=25).json()["status"] == "assigned"
    assert len(calls) == 1


def test_exact_import_preserves_employee_identity_and_local_fields(staffing_case, sql):
    client, body, manager, _, _, _, calls, _, _ = staffing_case
    identity = {key: body[key] for key in ("employee_number", "person_id")}
    probe = client.get("/api/staffing/workers", params={"q": identity["employee_number"], "exact": True}, headers=manager)
    assert probe.status_code == 200 and probe.json()["workers"][0]["person_id"] == identity["person_id"]
    sql(insert(tables.employees).values(id=body["project_number"] + "-worker", number=identity["employee_number"],
        person_id=int(identity["person_id"]), name="Earlier name", source="oracle", grade="Skilled"))
    bad = client.post("/api/staffing/workers", json={**identity, "person_id":"100"}, headers=manager)
    assert bad.status_code == 409
    imported = client.post("/api/staffing/workers", json=identity, headers=manager)
    assert imported.status_code == 200 and imported.json()["status"] == "already_saved"
    saved = sql(select(tables.employees).where(tables.employees.c.number == identity["employee_number"])).mappings().one()
    assert saved["id"].endswith("-worker") and saved["grade"] == "Skilled" and saved["name"] == "D'Arcy Installer"
    assert not calls


def test_oracle_denial_and_inactive_worker_leave_no_assignment(staffing_case, sql):
    client, body, manager, _, _, _, calls, roster, controls = staffing_case
    url = "/api/staffing/assignments"
    controls["inactive_date"] = body["end_date"]
    refused = client.post(url, json=body, headers=manager)
    assert refused.status_code == 409 and "no active worker assignment" in refused.json()["detail"]
    assert not calls
    controls.update(denied=True, inactive_date=None)
    refused = client.post(url, json=body, headers=manager)
    assert refused.status_code == 403 and "private error details" not in refused.text
    assert len(calls) == 1 and not roster
    assert not sql(select(staffing.attempts).where(staffing.attempts.c.project_number == body["project_number"])).all()


@pytest.mark.parametrize("point_lookup", [False, True])
def test_assignment_checks_the_middle_of_the_requested_range(staffing_case, point_lookup):
    client, body, manager, _, _, _, calls, _, controls = staffing_case
    controls.update(inactive_date="2026-12-01", point_lookup=point_lookup)
    response = client.post("/api/staffing/assignments", json={**body, "end_date": "2026-12-02"}, headers=manager)
    assert response.status_code == 409, response.text
    assert "no active worker assignment on 2026-12-01" in response.json()["detail"]
    assert not calls


def test_expired_reservation_before_dispatch_is_recoverable(staffing_case, sql):
    client, body, manager, _, _, _, calls, _, _ = staffing_case
    url = "/api/staffing/assignments"
    sql(insert(staffing.attempts).values(id=str(uuid4()), project_number=body["project_number"],
        person_id=int(body["person_id"]), project_role=body["project_role"], start_date=body["start_date"],
        end_date=body["end_date"], lease_until=datetime.now(timezone.utc) - timedelta(minutes=1)))
    check = client.post(url + "/check", json=body, headers=manager)
    assert check.status_code == 409 and check.json()["detail"]["code"] == "assignment_retry_available"
    assert not calls
    retry = client.post(url, json=body, headers=manager)
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "assigned" and len(calls) == 1


@pytest.mark.parametrize("status", [429, 503])
def test_unknown_outcome_requires_admin_resolution_before_another_post(staffing_case, sql, status):
    client, body, manager, _, _, _, calls, roster, controls = staffing_case
    url = "/api/staffing/assignments"
    controls["post_status"] = status
    first = client.post(url, json=body, headers=manager)
    assert first.status_code == 409 and first.json()["detail"]["code"] == "assignment_unconfirmed"
    repeated = client.post(url, json=body, headers=manager)
    detail = repeated.json()["detail"]
    assert repeated.status_code == 409 and detail["can_resolve"] and len(calls) == 1
    resolution = {**body, "attempt_id": detail["attempt_id"], "evidence": "Test Oracle owner confirmed no assignment."}
    assert client.post(url + "/resolve", json=resolution, headers=manager).status_code == 403
    admin = controls["admin_headers"]
    assert client.post(url + "/resolve", json={**resolution, "attempt_id": str(uuid4())}, headers=admin).status_code == 409
    released = client.post(url + "/resolve", json=resolution, headers=admin)
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "retry_available" and len(calls) == 1
    activity = sql(select(tables.audit.c.detail).where(tables.audit.c.entity_id == detail["attempt_id"])).scalar_one()
    assert activity["evidence"] == resolution["evidence"]
    controls["post_status"] = None
    retry = client.post(url, json=body, headers=manager)
    assert retry.status_code == 200, retry.text
    assert len(calls) == 2 and len(roster) == 1


def test_newer_empty_roster_cannot_be_repopulated_by_older_read(staffing_case, sql):
    client, body, manager, _, _, _, _, _, _ = staffing_case
    response = client.post("/api/staffing/assignments", json=body, headers=manager)
    assert response.status_code == 200, response.text
    table = tables.project_team_members
    scope = table.c.project_number == body["project_number"]
    member = dict(sql(select(table).where(scope)).mappings().one())

    async def refresh_in_reverse_order():
        older = await staffing.ec.start_roster_read()
        newer = await staffing.ec.start_roster_read()
        await staffing.ec.persist_team(body["project_number"], [], [], read_revision=newer)
        with pytest.raises(staffing.ec.RosterChanged):
            await staffing.ec.persist_team(body["project_number"], [], [member], read_revision=older)

    client.portal.call(refresh_in_reverse_order)
    assert not sql(select(table).where(scope)).all()


@pytest.mark.parametrize("pricing", ["app", "erp"])
def test_staffed_employee_without_rate_can_save_draft_and_use_zero_or_oracle_pricing(staffing_case, sql, pricing):
    client, body, manager, foreman, _, _, _, _, controls = staffing_case
    admin = controls["admin_headers"]
    assignment = client.post("/api/staffing/assignments", json=body, headers=manager)
    assert assignment.status_code == 200, assignment.text
    settings = tables.settings
    scope = settings.c.id == "global"
    original = sql(select(settings.c.rate_source).where(scope)).scalar_one()
    sql(update(settings).where(scope).values(rate_source={**original, "labor": pricing}))
    entry = {"type": "labor", "project_number": body["project_number"], "task_number": "1", "date": body["start_date"],
             "lines": [{"resource_number": body["employee_number"], "hour_type": "REG", "hours": 8}]}
    try:
        draft = client.post("/api/transactions", json={**entry, "action": "draft"}, headers=foreman)
        assert draft.status_code == 200, draft.text
        assert draft.json()["validation"]["blocked"] is (pricing == "app")
        entry_url = f"/api/transactions/{draft.json()['id']}"
        submit = {**entry, "action": "submit"}
        if pricing == "app":
            blocked = client.put(entry_url, json=submit, headers=foreman)
            assert blocked.status_code == 422 and "Rate Card" in blocked.text
            saved = sql(select(tables.transactions.c.status).where(tables.transactions.c.id == draft.json()["id"]))
            assert saved.scalar_one() == "draft"
            new_rate = client.post("/api/rate-cards", headers=admin, json={
                "resource_type": "labor", "key": f"RES:{body['employee_number']}", "hour_type": "REG",
                "effective_from": "2026-01-01", "base_rate": 0})
            assert new_rate.status_code == 200, new_rate.text
        submitted = client.put(entry_url, json=submit, headers=foreman)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["status"] == "pending_step1"
        for status in ("pending_step2", "approved"):
            approved = client.post(entry_url + "/approve", json={"comment": ""}, headers=admin)
            assert approved.status_code == 200, approved.text
            assert approved.json()["status"] == status
        assert approved.json()["lines"][0]["rate_missing"] is (pricing == "erp")
        cost, = client.get(entry_url, headers=admin).json()["cost_transactions"]
        assert cost["status"] == "queued"
        if pricing == "app":
            assert cost["payload"]["RawCostInTransactionCurrency"] == 0
        else:
            assert "RawCostInTransactionCurrency" not in cost["payload"]
    finally:
        sql(update(settings).where(scope).values(rate_source=original))
