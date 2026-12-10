"""Live selection, refresh, validation and safe sync in disposable PostgreSQL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pytest
import httpx
from sqlalchemy import delete, event, insert, select, update
from backend import entry_context as ec, server
from backend.core import db, tables
from backend.oracle_data import unique_records, OracleDataConflict


def test_duplicate_observations_collapse_but_different_oracle_identities_are_not_guessed():
    rows = [{"number": " P1 ", "erp_id": 1, "name": "Old"}, {"number": "P1", "erp_id": 1, "name": "Current"}]
    assert unique_records(rows, ["number"], "erp_id") == [{"number": "P1", "erp_id": 1, "name": "Current"}]
    with pytest.raises(OracleDataConflict):
        unique_records([*rows, {"number": "P1", "erp_id": 2}], ["number"], "erp_id")


@pytest.mark.parametrize("changes,offered", [
    ({}, True), ({"source":"sample"}, False), ({"current_project":"OTHER"}, False),
    ({"current_project":None}, False), ({"status":"Inactive"}, False), ({"availability":"Disposed"}, False),
])
def test_unmapped_equipment_requires_a_real_project_assignment(changes, offered):
    asset={"number":"REAL-ASSET","source":"local","current_project":"P1","status":"Active",**changes}
    choices=ec.equipment_choices([asset],[],"P1",[])
    assert bool(choices) is offered
    if offered:
        assert choices[0]["oracle_mapping_ready"] is False
        assert choices[0]["checked_by"] == "project_equipment_assignment"


def test_only_actual_planned_equipment_or_an_explicit_approved_mapping_can_resolve_assignment():
    asset={"number":"REAL-ASSET","source":"local","status":"Active"}
    plan={"lines":[{"resource_type":"equipment","resource_number":"REAL-ASSET"}]}
    assert ec.equipment_choices([asset],[],"P1",[plan])
    mapping={"local_number":"REAL-ASSET","oracle_resource":"Verified Resource","organization":"Verified Org"}
    mapped=ec.equipment_choices([{**asset,"source":"sample"}],[mapping],"P1",[])
    assert mapped[0]["oracle_mapping_ready"] is True
    assert not ec.equipment_choices([{**asset,"source":"sample"}],[],"P1",[plan])


def test_complete_live_team_does_not_depend_on_selected_work_date():
    """Fresh project rosters must not depend on whether May or June was opened."""
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            if resource.endswith("/ProjectTeamMembers"):
                return [{"TeamMemberId": 51, "PersonId": 51, "StartDate": "2026-05-01", "FinishDate": "2026-05-31", "TrackTimeFlag": False},
                        {"TeamMemberId": 52, "PersonId": 52, "StartDate": "2026-06-01", "FinishDate": "2026-06-30", "TrackTimeFlag": None}]
            person_id = int(params["q"].split("=")[1])
            return [{"PersonId": person_id, "PersonNumber": str(person_id), "names": [{"DisplayName": "Current worker"}]}]
    async def check():
        may, june = await asyncio.gather(*(ec.live_team(Oracle(), {"number": "P", "erp_id": 1}, day)
                                          for day in ("2026-05-15", "2026-06-15")))
        assert may == june
        assert {row["number"] for row in may[0]} == {"51", "52"}
        assert {row["employee_number"] for row in may[1]} == {"51", "52"}
        assert [row["track_time"] for row in may[1]] == [False, None]
    asyncio.run(check())


def test_unresolved_live_team_members_are_explained_not_guessed():
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            if resource.endswith("/ProjectTeamMembers"):
                return [{"TeamMemberId": 51, "PersonId": None, "PersonName": "Email-only collaborator"},
                        {"TeamMemberId": 52, "PersonId": 52, "PersonName": "Unavailable worker"},
                        {"TeamMemberId": 53, "PersonId": 53, "PersonName": "Old member", "FinishDate": "2025-12-31"},
                        {"TeamMemberId": 54, "PersonId": 54}]
            person_id = int(params["q"].split("=")[1])
            return [{"PersonId": 54, "PersonNumber": "54"}] if person_id == 54 else []
    async def check():
        notices = []
        people, team = await ec.live_team(Oracle(), {"number": "P", "erp_id": 1}, "2026-06-15", notices)
        assert [row["number"] for row in people] == ["54"]
        assert [row["employee_number"] for row in team] == ["54"]
        assert len(notices) == 2
        assert all("verified employee record" in message for message in notices)
        assert "Email-only collaborator" in notices[0] and "Unavailable worker" in notices[1]
        assert all("Old member" not in message for message in notices)
    asyncio.run(check())


def test_incomplete_team_assignment_cannot_publish_a_partial_roster():
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            if resource.endswith("/ProjectTeamMembers"):
                return [{"TeamMemberId": 51, "PersonId": 51}, {"PersonId": 52}]
            person_id = int(params["q"].split("=")[1])
            return [{"PersonId": person_id, "PersonNumber": str(person_id)}]
    with pytest.raises(OracleDataConflict, match="assignment without its reference"):
        asyncio.run(ec.live_team(Oracle(), {"number": "P", "erp_id": 1}, "2026-06-15"))


@pytest.fixture(scope="module")
def case(local_client):
    suffix = uuid4().hex[:9]
    project, crew, other_crew = "LIVE-" + suffix, "crew-" + suffix, "other-" + suffix
    class Oracle:
        revoked = False
        price = 9.5
        fail = False
        missing_person = None
        calls = []
        def reset(self):
            self.revoked, self.price, self.fail = False, 9.5, False
            self.missing_person = None
            self.calls = []
        async def pull(self, entity):
            assert db._connection.get() is None
            assert entity == "projects"
            return [{"number": project, "name": "Live project", "erp_id": 9901, "client": "Live BU", "status": "Active", "source": "oracle"}] * 2
        async def _get_all(self, service, resource, params=None, cap=5000):
            assert db._connection.get() is None, "Oracle HTTP must not hold a PostgreSQL transaction"
            self.calls.append((resource, params))
            if self.fail:
                raise httpx.ReadTimeout("injected timeout")
            if resource == "projects":
                return [{"ProjectNumber": project, "ProjectName": "Current project name", "ProjectId": 9901,
                    "BusinessUnitName": "Live BU", "ProjectStatus": "Active", "ProjectStartDate": "2026-01-01", "ProjectEndDate": "2026-12-31"}]
            if resource.endswith("/Tasks"):
                return [{"TaskNumber": number, "TaskName": number, "ChargeableFlag": number != "SUMMARY", "LowestLevelTask": "Y" if number != "SUMMARY" else "N",
                    "TaskStartDate": "2019-01-01" if number == "OLD" else "2026-01-01",
                    "TaskFinishDate": "2019-12-31" if number == "OLD" else "2026-12-31"} for number in ("A", "B", "OLD", "SUMMARY")]
            if resource.endswith("/ProjectTeamMembers"):
                return [{"TeamMemberId": pid, "PersonId": pid, "TrackTimeFlag": flag, "StartDate": "2025-01-01", "FinishDate": end}
                        for pid, flag, end in ((9911, True, None), (9912, False, None), (9913, True, "2025-12-31"), (9914, None, None))
                        if not self.revoked or pid != 9911]
            if resource == "workers":
                pid = int(params["q"].split("=")[1].strip("'"))
                return [] if pid == self.missing_person else [{"PersonId": pid, "PersonNumber": str(pid),
                    "names": {"items": [{"DisplayName": "Live Worker " + str(pid)}]},
                    "workRelationships": [{"WorkerType": "E", "assignments": [{"AssignmentStatusType": "ACTIVE"}]}]}]
            if resource == "itemsV2":
                cement = "ORACLE-CEMENT" in params["q"]
                return [{"ItemNumber": "ORACLE-CEMENT" if cement else "ORACLE-STEEL", "PrimaryUOMValue": "BAG" if cement else "TON"}]
            if resource == "itemCosts":
                cement = "ORACLE-CEMENT" in params["q"]
                return [{"ItemNumber": "ORACLE-CEMENT" if cement else "ORACLE-STEEL", "TotalUnitCost": self.price if cement else 820,
                    "CurrencyCode": "USD", "CostOrganizationName": "Live Cost Org", "CostBook": "Live Book", "CostAsOfDate": "2026-01-01"}]
            raise AssertionError(resource)
    oracle = Oracle()

    async def seed():
        async with db.transaction():
            original = await db.one(select(tables.settings).where(tables.settings.c.id == "global"))
            original_items = await db.all(select(tables.items).where(tables.items.c.number.in_(["CEM-OPC53", "REBAR-GR60-25MM"])))
            await db.execute(insert(tables.projects).values(id=project, number=project, name="Old name", client="Live BU", erp_id=9901, source="oracle", status="Active"))
            await db.insert_many(tables.tasks, [{"id": project+number, "project_number": project, "number": number, "source": "oracle"} for number in ("A", "B")])
            await db.insert_many(tables.employees, [{"id": project+str(pid), "number": str(pid), "name": "Old name", "grade": "Skilled", "person_id": pid, "source": "oracle"} for pid in (9911,9912,9913,9914,9922)])
            await db.insert_many(tables.crews, [{"id": crew, "name": "Crew A", "project_number": project}, {"id": other_crew, "name": "Crew B", "project_number": project}])
            await db.insert_many(tables.plans, [{"id": crew, "kind": "crew", "status": "published", "project_number": project, "task_number": "A", "crew_id": crew,
                "start_date": "2026-01-01", "end_date": "2026-12-31", "lines": [{"resource_type": "labor", "resource_number": "9911", "hours": {"REG": 8}},
                    {"resource_type": "equipment", "resource_number": "DMP-031", "hours": {"REG": 6}}]},
                {"id": other_crew, "kind": "crew", "status": "published", "project_number": project, "task_number": "B", "crew_id": other_crew,
                "start_date": "2026-01-01", "end_date": "2026-12-31", "lines": [{"resource_type": "labor", "resource_number": "9911", "hours": {"REG": 8}}]},
                {"id": project+"material", "kind": "material", "status": "published", "project_number": project, "task_number": "A", "crew_id": None,
                "start_date": "2026-01-01", "end_date": "2026-12-31", "lines": [{"item_number": "CEM-OPC53", "planned_qty": 1000}]}])
            routing = {**original["oracle"], "nonlabor_routes": [], "resource_mappings": []}
            for kind, number, remote in (("equipment", "DMP-031", "ORACLE-TRUCK"), ("material", "CEM-OPC53", "ORACLE-CEMENT"), ("material", "REBAR-GR60-25MM", "ORACLE-STEEL")):
                routing["nonlabor_routes"].append({"business_unit_name": "Live BU", "type": kind, "transaction_source": "Live Source", "document": "Live Document",
                    "document_entry": "Usage" if kind=="equipment" else "Inventory", "expenditure_type": "Live Expenditure", "expenditure_org": "Live Org"})
                routing["resource_mappings"].append({"business_unit_name": "Live BU", "type": kind, "local_number": number, "oracle_resource": remote, "organization": "Live Org"})
            await db.execute(update(tables.items).where(tables.items.c.number.in_(["CEM-OPC53", "REBAR-GR60-25MM"])).values(cost_org=None))
            await db.execute(update(tables.settings).where(tables.settings.c.id == "global").values(oracle=routing))
        return original["oracle"], original_items
    original, original_items = local_client.portal.call(seed)
    patch = pytest.MonkeyPatch()
    patch.setattr(ec, "adapter_for", lambda *args, **kwargs: oracle)
    try:
        yield {"project": project, "crew": crew, "other_crew": other_crew, "oracle": oracle}
    finally:
        patch.undo()
        local_client.portal.call(db.execute, update(tables.settings).where(tables.settings.c.id=="global").values(oracle=original))
        for item in original_items:
            local_client.portal.call(db.execute, update(tables.items).where(tables.items.c.number==item["number"]).values(unit_cost=item["unit_cost"],cost_org=item["cost_org"]))


def params(case, **changes):
    case["oracle"].reset()
    return {"type": "labor", "project_number": case["project"], "task_number": "A", "date": "2026-11-15", **changes}


def test_live_projects_deduplicate_before_persistence(c, case):
    response = c["admin"].get("/entry/projects")
    assert response.status_code == 200, response.text
    assert [row["number"] for row in response.json()["projects"]] == [case["project"]]


def test_quick_project_search_uses_the_current_oracle_account_without_loading_the_catalog(c, case, monkeypatch):
    oracle, project = case["oracle"], case["project"]

    async def search(term, fields):
        assert term == "found" and "ProjectNumber" in fields
        return [{"ProjectNumber": project, "ProjectName": "Found Project", "ProjectId": 9901,
                 "ProjectStatus": "Active", "BusinessUnitName": "Live BU"},
                {"ProjectNumber": "UNRELATED", "ProjectName": "Other Project", "ProjectId": 9942, "ProjectStatus": "Active"}]

    async def no_catalog(*args):
        pytest.fail("A search should use the targeted Oracle request")

    monkeypatch.setattr(oracle, "search_projects", search, raising=False)
    monkeypatch.setattr(oracle, "pull", no_catalog)
    response = c["foreman"].get("/entry/projects", params={"search": "found"})
    assert response.status_code == 200
    assert [row["number"] for row in response.json()["projects"]] == [project]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("kind,table", [("equipment", tables.equipment), ("material", tables.items)])
def test_manual_nonlabor_draft_resources_follow_business_unit(c, case, local_client, kind, table):
    prefix = "BU-TEST-" + uuid4().hex[:10]

    async def seed():
        await db.insert_many(table, [{"id": prefix + suffix, "number": prefix + suffix, "name": "Real Resource",
            "source": "local", "status": "Active", "business_unit_name": unit}
            for suffix, unit in (("-same", "Live BU"), ("-other", "Another Business Unit"))])

    local_client.portal.call(seed)
    try:
        response = c["admin"].get("/entry/context", params=params(case, type=kind, task_number="B"))
        assert response.status_code == 200, response.text
        data = response.json()
        resources = {row["number"]: row for row in data["resources"]}
        assert data["ready"]
        assert resources[prefix + "-same"]["oracle_mapping_ready"] is False
        assert prefix + "-other" not in resources
        assert not ec.submission_ready(data, [prefix + "-same"])
    finally:
        local_client.portal.call(db.execute, delete(table).where(table.c.id.in_([prefix + "-same", prefix + "-other"])))


def test_live_context_filters_tasks_assignment_dates_and_crews(c, sql, case):
    response = c["foreman"].get("/entry/context", params=params(case))
    assert response.status_code == 200, response.text
    data = response.json()
    assert {row["number"] for row in data["tasks"]} == {"A", "B"}
    assert [row["number"] for row in data["resources"]] == ["9911", "9912", "9914"]
    assert data["resources"][0]["name"] == "Live Worker 9911"
    assert [row["id"] for row in data["crews"]] == [case["crew"]]
    assert data["source"] == "oracle" and data["checked_at"] and data["ready"]
    flags = sql(select(tables.project_team_members.c.employee_number, tables.project_team_members.c.track_time)
        .where(tables.project_team_members.c.project_number==case["project"])).all()
    assert dict(flags)["9912"] is False and dict(flags)["9914"] is None


def test_labor_project_selection_loads_tasks_before_the_worker_roster(c, case):
    response = c["foreman"].get("/entry/context", params=params(case, task_number=""))
    assert response.status_code == 200, response.text
    assert "A" in {task["number"] for task in response.json()["tasks"]}
    assert response.json()["resources"] == []
    assert all(not path.endswith("/ProjectTeamMembers") and path != "workers" for path, _ in case["oracle"].calls)


def test_worker_missing_from_current_hcm_is_not_offered_from_old_cache(c, sql, case):
    query = params(case)
    case["oracle"].missing_person = 9912
    response = c["admin"].get("/entry/context", params=query)
    assert response.status_code == 200, response.text
    assert "9912" not in {row["number"] for row in response.json()["resources"]}
    assert not sql(select(tables.project_team_members.c.id).where(
        tables.project_team_members.c.project_number == case["project"],
        tables.project_team_members.c.employee_number == "9912")).all()
    assert any("verified employee record" in message for message in response.json()["messages"])


def test_concurrent_work_dates_preserve_complete_roster_and_scope_picker(c, sql, case, monkeypatch):
    params(case)
    original = case["oracle"]._get_all
    numbers = {9951: "MAY-" + case["project"], 9952: "JUNE-" + case["project"]}
    async def scoped(service, resource, arguments=None, cap=5000):
        if resource.endswith("/ProjectTeamMembers"):
            return [{"TeamMemberId": pid, "PersonId": pid, "StartDate": f"2026-{month}-01", "FinishDate": f"2026-{month}-{last}"}
                    for pid, month, last in ((9951, "05", "31"), (9952, "06", "30"))]
        if resource == "workers":
            pid = int(arguments["q"].split("=")[1])
            return [{"PersonId": pid, "PersonNumber": numbers[pid], "names": [{"DisplayName": numbers[pid]}]}]
        return await original(service, resource, arguments, cap)
    monkeypatch.setattr(case["oracle"], "_get_all", scoped)
    def fetch(day):
        return c["admin"].get("/entry/context", params={"type": "labor", "project_number": case["project"],
            "task_number": "A", "date": day})
    with ThreadPoolExecutor(max_workers=2) as executor:
        may, june = list(executor.map(fetch, ("2026-05-15", "2026-06-15")))
    assert may.status_code == june.status_code == 200, (may.text, june.text)
    assert [row["number"] for row in may.json()["resources"]] == [numbers[9951]]
    assert [row["number"] for row in june.json()["resources"]] == [numbers[9952]]
    saved = sql(select(tables.project_team_members.c.employee_number).where(
        tables.project_team_members.c.project_number == case["project"])).scalars().all()
    assert set(saved) == set(numbers.values()), "A date-scoped picker must not overwrite the complete planning roster"


def test_partial_hcm_failure_does_not_replace_saved_roster(c, sql, case, monkeypatch):
    query = params(case)
    assert c["admin"].get("/entry/context", params=query).status_code == 200
    def saved():
        return set(sql(select(tables.project_team_members.c.employee_number).where(
            tables.project_team_members.c.project_number == case["project"])).scalars().all())
    before = saved()
    original = case["oracle"]._get_all
    async def failing(service, resource, arguments=None, cap=5000):
        if resource == "workers" and arguments["q"] == "PersonId=9912":
            raise httpx.ReadTimeout("one employee lookup failed")
        return await original(service, resource, arguments, cap)
    monkeypatch.setattr(case["oracle"], "_get_all", failing)
    response = c["admin"].get("/entry/context", params=query)
    assert response.status_code == 502
    assert saved() == before


def test_wrong_task_or_crew_never_returns_another_contexts_people(c, case):
    for changes in ({"task_number": "OLD"}, {"crew_id": case["other_crew"]}):
        response = c["admin"].get("/entry/context", params=params(case, **changes))
        assert response.status_code == 200, response.text
        assert not response.json()["resources"] and not response.json()["ready"]


def test_revoked_live_assignment_replaces_old_roster_and_prevents_save(c, sql, case):
    query = params(case)
    assert c["admin"].get("/entry/context", params=query).json()["ready"]
    case["oracle"].revoked = True
    refreshed = c["admin"].get("/entry/context", params=query)
    assert refreshed.status_code == 200 and "9911" not in [row["number"] for row in refreshed.json()["resources"]]
    saved = sql(select(tables.project_team_members.c.track_time).where(tables.project_team_members.c.project_number==case["project"], tables.project_team_members.c.employee_number=="9911")).first()
    assert saved is None, "Removed Oracle assignments must not linger in the saved roster"
    response = c["foreman"].post("/transactions", {"type":"labor", "project_number":case["project"], "task_number":"A", "date":"2026-11-15",
        "lines":[{"resource_number":"9911","hour_type":"REG","hours":8}], "action":"draft"})
    assert response.status_code == 409


def test_equipment_and_material_choices_follow_plan_and_live_cost(c, case):
    equipment = c["admin"].get("/entry/context", params=params(case, type="equipment", crew_id=case["crew"]))
    assert equipment.status_code == 200, equipment.text
    assert [row["number"] for row in equipment.json()["resources"]] == ["DMP-031"]
    query = params(case, type="material")
    materials = c["admin"].get("/entry/context", params=query)
    assert materials.status_code == 200, materials.text
    items = {row["number"]: row for row in materials.json()["resources"]}
    assert set(items) == {"CEM-OPC53", "REBAR-GR60-25MM"}
    assert items["REBAR-GR60-25MM"]["unit_cost"] == 820.0
    assert items["REBAR-GR60-25MM"]["oracle_mapping_ready"] is True
    assert materials.json()["resources"][0]["unit_cost"] == 9.5
    case["oracle"].price = 11.25
    assert c["admin"].get("/entry/context", params=query).json()["resources"][0]["unit_cost"] == 11.25
    foreman = c["foreman"].get("/entry/context", params=query).json()
    assert all("unit_cost" not in item for item in foreman["resources"])


def test_work_defaults_are_date_scoped_and_private(c, case):
    project = case["project"]
    options = c["foreman"].get("/entry/work-options", params={"project_number": project})
    assert options.status_code == 200, options.text
    assert case["crew"] in {row["id"] for row in options.json()["crews"]}
    body = {"project_number": project, "task_number": "A", "crew_id": case["crew"],
            "period": "custom", "start_date": "2026-11-14", "end_date": "2026-11-15"}
    saved = c["foreman"].put("/my-work/default", body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["included"] == ["2026-11-14", "2026-11-15"]
    params_for_day = {"date": "2026-11-15"}
    assert c["admin"].get("/my-work/default", params=params_for_day).json() is None
    assert c["foreman"].get("/my-work/default", params=params_for_day).json()["task_number"] == "A"
    replacement = c["foreman"].put("/my-work/default", {**body, "crew_id": None, "period": "day",
                                                       "start_date": "2026-11-15"})
    assert replacement.status_code == 200, replacement.text
    assert c["foreman"].get("/my-work/default", params=params_for_day).json()["crew_name"] == "Manual entry"
    previous = c["foreman"].get("/my-work/default", params={"date": "2026-11-14"}).json()
    assert previous["included"] == ["2026-11-14"]
    assert previous["crew_id"] == case["crew"]


def test_missing_equipment_erp_setup_allows_assigned_real_asset_draft_but_blocks_submission(c, sql, case):
    number="REAL-"+uuid4().hex[:9]
    original=sql(select(tables.settings.c.oracle).where(tables.settings.c.id=="global")).scalar_one()
    sql(insert(tables.equipment).values(id=number,number=number,name="Assigned real asset",cls="Haulage",source="local",
        current_project=case["project"],status="Active"))
    try:
        sql(update(tables.settings).where(tables.settings.c.id=="global").values(oracle={**original,"nonlabor_routes":[],"resource_mappings":[]}))
        query=params(case,type="equipment",task_number="B")
        response=c["foreman"].get("/entry/context",params=query)
        assert response.status_code==200,response.text
        data=response.json()
        assert data["selection"]["project_available"] and data["selection"]["task_available"]
        assert data["project"]["client"] == "Live BU"
        assert data["ready"] and [row["number"] for row in data["resources"]]==[number]
        assert data["integration"]["required"] and not data["integration"]["route_ready"]
        assert not data["resources"][0]["oracle_mapping_ready"]
        body={"type":"equipment","project_number":case["project"],"task_number":"B","date":"2026-11-15",
            "entry_context_token":data["context_token"],"lines":[{"resource_number":number,"hour_type":"REG","hours":1}],"action":"draft"}
        draft=c["foreman"].post("/transactions",body)
        assert draft.status_code==200,draft.text
        assert draft.json()["status"]=="draft" and "cost" not in draft.json()["totals"]
        denied=c["foreman"].put("/transactions/"+draft.json()["id"],{**body,"action":"submit"})
        assert denied.status_code==409 and "Save this entry as a draft" in denied.json()["detail"]
        assert sql(select(tables.cost_transactions).where(tables.cost_transactions.c.transaction_id==draft.json()["id"])).all()==[]
    finally:
        sql(update(tables.settings).where(tables.settings.c.id=="global").values(oracle=original))


def test_material_preview_is_scoped_and_save_uses_fresh_price_without_changing_other_units(c, sql, case):
    query = params(case, type="material")
    case["oracle"].price = 11.25
    data = c["foreman"].get("/entry/context", params=query).json()
    assert "11.25" not in data["context_token"] and "unit_cost" not in data["resources"][0]
    body = {"type":"material", "project_number":case["project"], "task_number":"A", "date":"2026-11-15", "action":"draft",
        "entry_context_token": data["context_token"], "lines":[{"item_number":"CEM-OPC53", "qty_issued":10, "qty_returned":2, "qty_wasted":0}]}
    calls = len(case["oracle"].calls)
    preview = c["foreman"].post("/transactions/preview", body)
    assert preview.status_code == 200, preview.text
    assert len(case["oracle"].calls) == calls, "Typing must not issue a full Oracle refresh"
    assert "cost" not in preview.json()["totals"]
    tampered = c["foreman"].post("/transactions/preview", {**body,"task_number":"B"})
    assert tampered.status_code == 409
    case["oracle"].price = 12
    saved = c["foreman"].post("/transactions", body)
    assert saved.status_code == 200, saved.text
    tx = sql(select(tables.transactions).where(tables.transactions.c.id==saved.json()["id"])).mappings().one()
    assert tx["totals"]["cost"] == 96 and tx["lines"][0]["unit_cost"] == 12
    master_cost = sql(select(tables.items.c.unit_cost).where(tables.items.c.number=="CEM-OPC53")).scalar_one()
    assert master_cost == 9.5, "One BU's live cost must not overwrite another BU's shared master rate"


def test_oracle_labor_week_reads_project_and_roster_once_and_checks_every_work_date(c, sql, case, monkeypatch):
    oracle = case["oracle"]
    oracle.reset()
    original_get = oracle._get_all
    original_persist = ec.persist_team
    roster_writes = []

    async def dated_workers(service, resource, arguments=None, cap=5000):
        rows = await original_get(service, resource, arguments, cap)
        if resource == "workers" and arguments.get("effectiveDate") == "2026-11-27":
            for worker in rows:
                worker["workRelationships"] = []
        return rows

    async def save_roster(*args, **kwargs):
        roster_writes.append(kwargs["read_revision"])
        return await original_persist(*args, **kwargs)

    monkeypatch.setattr(oracle, "_get_all", dated_workers)
    monkeypatch.setattr(ec, "persist_team", save_roster)
    dates = [f"2026-11-{day}" for day in range(23, 28)]
    entry = {"type": "labor", "project_number": case["project"], "task_number": "A", "crew_id": case["crew"],
             "lines": [{"resource_number": "9911", "hour_type": "REG", "hours": 4}]}
    body = {"id": str(uuid4()), "request_id": str(uuid4()), "week_start": dates[0], "action": "submit",
            "days": [{**entry, "date": day} for day in dates]}
    preview = c["foreman"].post("/transactions/week/preview", body)
    assert preview.status_code == 200, preview.text
    assert [row["error"] for row in preview.json()["days"][:4]] == [None] * 4
    assert "no active worker assignment" in preview.json()["days"][-1]["error"]
    assert sum(resource == "projects" for resource, _ in oracle.calls) == 1
    assert sum(resource.endswith("/Tasks") for resource, _ in oracle.calls) == 1
    assert sum(resource.endswith("/ProjectTeamMembers") for resource, _ in oracle.calls) == 1
    assert len(roster_writes) == 1
    dated_calls = [args["effectiveDate"] for resource, args in oracle.calls if resource == "workers" and "effectiveDate" in args]
    assert sorted(dated_calls) == dates

    oracle.calls.clear()
    blocked = c["foreman"].post("/transactions/week", body)
    assert blocked.status_code == 409 and "2026-11-27" in blocked.text, blocked.text
    assert sum(resource.endswith("/ProjectTeamMembers") for resource, _ in oracle.calls) == 1
    assert len(roster_writes) == 2, "The final submit must get a fresh roster"
    assert sql(select(tables.weekly_entries.c.id).where(tables.weekly_entries.c.id == body["id"])).first() is None


def test_custom_material_entry_reuses_item_reads_with_separate_effective_costs(c, case, monkeypatch):
    oracle = case["oracle"]
    oracle.reset()
    original_get = oracle._get_all

    async def dated_costs(service, resource, arguments=None, cap=5000):
        rows = await original_get(service, resource, arguments, cap)
        if resource == "itemCosts":
            return [{**rows[0], "EffectiveEndDate": "2026-11-24"},
                    {**rows[0], "EffectiveStartDate": "2026-11-25", "TotalUnitCost": 12}]
        return rows

    monkeypatch.setattr(oracle, "_get_all", dated_costs)
    dates = ["2026-11-24", "2026-12-04"]
    entry = {"type": "material", "project_number": case["project"], "task_number": "A",
             "lines": [{"item_number": "CEM-OPC53", "qty_issued": 2}]}
    saved = c["admin"].post("/transactions/week", {"id": str(uuid4()), "request_id": str(uuid4()), "week_start": dates[0],
        "range_end": dates[-1], "action": "draft", "days": [{**entry, "date": day} for day in dates]})
    assert saved.status_code == 200, saved.text
    assert [row["totals"]["cost"] for row in saved.json()["days"]] == [19, 24]
    item_calls = [(resource, args["q"]) for resource, args in oracle.calls if resource in ("itemsV2", "itemCosts")]
    assert sorted(item_calls) == [("itemCosts", "ItemNumber='ORACLE-CEMENT'"), ("itemsV2", "ItemNumber='ORACLE-CEMENT'")]


def test_oracle_failure_does_not_serve_a_stale_success(c, case):
    query = params(case)
    case["oracle"].fail = True
    response = c["admin"].get("/entry/context", params=query)
    assert response.status_code == 502
    assert "temporarily unavailable" in response.json()["detail"]
    assert "sqlalchemy" not in response.text


def test_permissions_and_date_validation(c, case):
    assert c["pending"].get("/entry/projects").status_code == 403
    assert c["cost_controller"].get("/entry/context", params=params(case)).status_code == 403
    assert c["admin"].get("/entry/context", params=params(case, date="bad-date")).status_code == 422


def test_sync_error_view_hides_historical_sql_and_parameters():
    old = {"error": "(sqlalchemy.asyncpg.CardinalityViolationError) ON CONFLICT cannot affect row a second time [SQL: secret]"}
    visible = server._batch_view(old)
    assert "duplicate" in visible["error"] and "secret" not in visible["error"]


def test_bulk_sync_publishes_repeated_rows_once_and_preserves_data_on_identity_conflict(local_client, case):
    async def check():
        class Pull:
            conflict = False
            async def pull(self, entity):
                return [{"number":case["project"],"name":"Synced name","erp_id":9901},
                        {"number":case["project"],"name":"Synced name","erp_id":9902 if self.conflict else 9901}]
        adapter=Pull()
        for conflict in (False, True):
            adapter.conflict=conflict
            batch={"id":"sync-"+uuid4().hex,"direction":"pull","entity":"projects","status":"running", **server.new_claim()}
            await db.execute(insert(tables.erp_batches).values(batch))
            await server._run_sync(adapter,[batch])
            saved=await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id==batch["id"]))
            assert saved["status"] == ("error" if conflict else "success")
            if conflict:
                assert "different identities" in saved["error"] and "SQL" not in saved["error"]
            else:
                assert saved["count"] == 1
            project=await db.one(select(tables.projects).where(tables.projects.c.number==case["project"]))
            assert project["erp_id"] == 9901
    local_client.portal.call(check)


def test_bulk_team_refresh_preserves_other_projects_and_rejects_unscoped_rows(local_client, case):
    async def check():
        outside = "other-" + uuid4().hex
        await db.execute(insert(tables.projects).values(id=outside, number=outside, name="Other account project",
            erp_id=9933, source="oracle", status="Active"))
        await db.insert_many(tables.project_team_members, [
            {"id": outside + "-old", "project_number": case["project"], "employee_number": "9911",
             "person_id": 9911, "team_member_id": 100, "source": "oracle"},
            {"id": outside + "-keep", "project_number": outside, "employee_number": "9912",
             "person_id": 9912, "team_member_id": 200, "source": "oracle"},
        ])
        class Pull:
            mode = "valid"
            async def pull(self, entity):
                if entity == "projects":
                    if self.mode == "project_failure":
                        raise RuntimeError("Upstream project lookup failed")
                    return [{"number": case["project"], "name": "Synced project", "erp_id": 9901}]
                return [{"project_number": outside if self.mode == "foreign_team" else case["project"],
                         "employee_number": "9911", "person_id": 9911, "team_member_id": 101 + offset}
                        for offset in range(600 if self.mode == "valid" else 1)]
        adapter = Pull()
        for mode in ("valid", "foreign_team", "project_failure"):
            adapter.mode = mode
            batches = [{"id": "scoped-" + uuid4().hex, "direction": "pull", "entity": entity,
                        "status": "running", **server.new_claim()} for entity in ("projects", "project_team_members")]
            await db.insert_many(tables.erp_batches, batches)
            employee_reads = []
            def counted(connection, cursor, statement, parameters, context, many):
                if statement.lstrip().upper().startswith("SELECT") and ".employees" in statement:
                    employee_reads.append(statement)
            event.listen(db.engine.sync_engine, "before_cursor_execute", counted)
            try:
                await server._run_sync(adapter, batches)
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", counted)
            result = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batches[1]["id"]))
            assert result["status"] == ("success" if mode == "valid" else "error")
            current = await db.all(select(tables.project_team_members).where(
                tables.project_team_members.c.project_number == case["project"]))
            preserved = await db.all(select(tables.project_team_members).where(
                tables.project_team_members.c.project_number == outside))
            assert {(row["employee_number"], row["team_member_id"]) for row in current} == {
                ("9911", 101 + offset) for offset in range(600)}
            assert [(row["employee_number"], row["team_member_id"]) for row in preserved] == [("9912", 200)]
            if mode == "valid":
                assert len(employee_reads) == 1, "Worker validation must not issue a query per team assignment"
    local_client.portal.call(check)


def test_preview_snapshot_is_private_bound_to_scope_and_rejects_tampering():
    member={"user_id":"privacy-user", "role":"foreman", "sid":"privacy-session"}
    body=server.TxIn(type="material",project_number="P",task_number="T",date="2026-11-15",lines=[])
    scope={"project_number":"P","task_number":"T","crew_id":"","date":"2026-11-15"}
    token=ec.seal_context(member,"material",scope,[{"number":"I","unit_cost":123.45,"uom":"EA"}])
    assert "123.45" not in token
    assert ec.open_context(member,token,body)["resources"][0]["unit_cost"] == 123.45
    for alternate in ({**member,"sid":"another-session"},{**member,"role":"admin"}):
        with pytest.raises(Exception) as error:
            ec.open_context(alternate,token,body)
        assert error.value.status_code == 409
    with pytest.raises(Exception) as error:
        ec.open_context(member,"invalid-token",body)
    assert error.value.status_code == 409


def test_labor_plan_preview_identifies_sample_workers_and_keeps_hours():
    plan = {"lines": [
        {"resource_type": "labor", "resource_number": "SAMPLE", "hours": {"REG": 8}},
        {"resource_type": "labor", "resource_number": "REAL", "hours": {"REG": 6}},
        {"resource_type": "equipment", "resource_number": "ASSET", "hours": {"REG": 4}},
    ]}
    sample = {"number": "SAMPLE", "source": "sample", "name": "Sample Worker"}
    real = {"number": "REAL", "source": "oracle", "name": "Oracle Worker"}
    rows = asyncio.run(ec.labor_plan_preview(plan, [real], [sample], [real], is_oracle=True))
    assert rows == [
        {"number": "SAMPLE", "name": "Sample Worker", "hours": {"REG": 8},
         "reason": "Sample employee. Replace with the actual Oracle worker in Planning."},
        {"number": "REAL", "name": "Oracle Worker", "hours": {"REG": 6}, "reason": None},
    ]
