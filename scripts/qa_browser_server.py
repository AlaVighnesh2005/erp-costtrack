"""Disposable browser-test server. Oracle is a fixture, never a real endpoint.

Only this process substitutes Oracle verification/POST; production app code has
no test-auth switch. Shutdown after --seconds drops the isolated schema.
"""
import argparse
import asyncio
import base64
import json
import os
import re
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
QA_USERS = {
    "qa.admin": "admin",
    "qa.foreman": "foreman",
    "qa.controller": "cost_controller",
    "qa.manager": "project_manager",
    "qa.stores": "store_manager",
    "qa.master": "master_data_admin",
    "qa.pending": "pending",
}


async def main():
    # Protect even direct-HTTP Oracle routes that bypass the adapter fixture.
    # A QA browser must never address the real tenant from backend/.env.
    os.environ["ORACLE_FUSION_BASE"] = "https://127.0.0.1:9"
    os.environ["ORACLE_AUTO_SEND_MODE"] = "external"
    os.environ.setdefault("ORACLE_AUTO_SEND_AUTH", "personal")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    for variable in ("ORACLE_USER", "ORACLE_PASSWORD", "ORACLE_SERVICE_USER", "ORACLE_SERVICE_PASSWORD"):
        os.environ.pop(variable, None)
    os.environ["CLERK_SECRET_KEY"] = "qa-only"
    os.environ["CLERK_PUBLISHABLE_KEY"] = ""
    os.environ["AUTH_MASTER_KEY"] = base64.urlsafe_b64encode(os.urandom(32)).decode()
    test_url = os.environ.get("TEST_DATABASE_URL")
    if not test_url:
        raise SystemExit("Set TEST_DATABASE_URL to a disposable PostgreSQL database.")
    os.environ["DATABASE_URL"] = test_url
    from backend import auto_send, server, entry_context
    from backend.core import db, tables, ENV
    from backend.engine import DEFAULT_SETTINGS
    from fastapi import Depends, HTTPException
    from sqlalchemy import insert, update
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.schema import CreateSchema, DropSchema
    from starlette.staticfiles import StaticFiles
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=1200)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "frontend" / "build")
    args = parser.parse_args()
    if not (args.build_dir / "index.html").is_file():
        parser.error("build-dir must contain a built frontend")
    qa_dir = ROOT / ".local" / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    schema = "costbridge_browser_" + uuid4().hex
    original = db.engine
    async with original.begin() as conn:
        await conn.execute(CreateSchema(schema))
    db.engine = create_async_engine(original.url, pool_pre_ping=True,
        execution_options={"schema_translate_map": {None: schema}})

    class OracleFixture:
        name = "Oracle Fusion PPM (QA fixture)"
        base = "https://oracle.example"
        def __init__(self):
            self.push_count = 0
            self.check_count = 0
            self.received = set()
            self.import_ready = set()
            self.added_members = {}
            self.assignment_posts = 0
        @staticmethod
        def worker(pid):
            name = f"QA Worker {pid}"
            return {"PersonId": pid, "PersonNumber": str(pid), "DisplayName": name, "names": {"items": [{"DisplayName": name}]},
                    "workRelationships": [{"WorkerType": "E", "assignments": [{"AssignmentStatusType": "ACTIVE",
                        "EffectiveStartDate": "2020-01-01", "EffectiveEndDate": "2030-12-31"}]}]}
        async def worker_search_page(self, params, offset, limit):
            query = params.get("q", "").lower()
            matches = [self.worker(pid) for pid in (99000001, 99000002) if str(pid) in query or "qa worker" in query]
            return matches[offset:offset + limit], len(matches) > offset + limit
        async def create_project_team_member(self, project_id, payload):
            self.assignment_posts += 1
            identifier = 99001000 + self.assignment_posts
            self.added_members.setdefault(int(project_id), []).append({"TeamMemberId": identifier, "TrackTimeFlag": True, **payload})
            return str(identifier)
        async def test(self): return {"ok": True, "status": 200}
        async def push_cost(self, payload):
            self.push_count += 1
            self.received.add(payload["OriginalTransactionReference"])
            return {"ok": True, "staged": True, "status": 201,
                    "body": {"UnprocessedTransactionReferenceId": "990000000000001", "StatusCode": "P"}}
        async def check_cost(self, payload):
            self.check_count += 1
            reference = payload["OriginalTransactionReference"]
            if reference in self.import_ready:
                return {"ok": True, "staged": False, "imported": True, "status": 200,
                        "oracle_status": "imported", "body": {"ExpenditureItemId": "9007199254740993123",
                            "ProjectNumber": payload["ProjectNumber"], "OriginalTransactionReference": reference}}
            if reference in self.received:
                return {"ok": True, "staged": True, "status": 200, "oracle_status": "received",
                        "body": {"UnprocessedTransactionReferenceId": "990000000000001", "StatusCode": "P"}}
            return {"ok": False, "status": 200, "oracle_status": "unconfirmed", "outcome_unknown": True}
        async def reconcile_cost(self, payload): return None
        async def pull(self, entity):
            assert entity == "projects"
            return [{"number": number, "name": "QA Browser Project", "erp_id": identity,
                     "client": "QA Draft Business Unit" if number == "QA-DRAFT" else "QA Business Unit", "source": "oracle", "status": "Active"}
                    for number, identity in (("QA-PROJECT",99001),("QA-SECOND",99002),("QA-DRAFT",99003))]
        async def search_projects(self, term, fields):
            return [{"ProjectNumber": row["number"], "ProjectName": row["name"], "ProjectId": row["erp_id"],
                     "ProjectStatus": row["status"], "BusinessUnitName": row["client"]}
                    for row in await self.pull("projects") if term.casefold() in f'{row["number"]} {row["name"]}'.casefold()]
        async def _get_all(self, service, resource, params=None, cap=5000):
            assert db._connection.get() is None
            params = params or {}
            if resource == "projects":
                second = "QA-SECOND" in params.get("q", "")
                draft = "QA-DRAFT" in params.get("q", "")
                return [{"ProjectNumber": "QA-DRAFT" if draft else "QA-SECOND" if second else "QA-PROJECT", "ProjectName": "QA Browser Project",
                    "ProjectId":99003 if draft else 99002 if second else 99001,"ProjectStatus":"Active",
                    "BusinessUnitName":"QA Draft Business Unit" if draft else "QA Business Unit",
                    "ProjectStartDate":"2020-01-01","ProjectEndDate":"2030-12-31"}]
            if resource.endswith("/Tasks"):
                return [{"TaskNumber":"1", "TaskName":"QA Chargeable Task", "ChargeableFlag":True,"LowestLevelTask":True,
                         "TaskStartDate":"2020-01-01","TaskFinishDate":"2030-12-31"},
                        {"TaskNumber":"OLD", "TaskName":"Expired Task", "ChargeableFlag":True,"LowestLevelTask":True,
                         "TaskStartDate":"2018-01-01","TaskFinishDate":"2019-12-31"}]
            if resource.endswith("/ProjectTeamMembers"):
                project_id = int(resource.split("/")[1])
                pid = 99000002 if project_id == 99002 else 99000001
                rows = [{"TeamMemberId": pid, "PersonId": pid, "TrackTimeFlag": True, "StartDate": "2020-01-01"},
                        *self.added_members.get(project_id, [])]
                match = re.fullmatch(r"PersonId=(\d+)", params.get("q", ""))
                return [row for row in rows if not match or str(row["PersonId"]) == match[1]]
            if resource == "projectRolesLOV":
                return [{"RoleName": "Project Team Member", "ProjectRoleName": "Project Participant"}]
            if resource == "workers":
                pid=99000002 if "99000002" in params["q"] else 99000001
                return [self.worker(pid)]
            if resource == "itemsV2":
                return [{"ItemNumber":"QA-CEM-OPC53","PrimaryUOMValue":"BAG"}]
            if resource == "itemCosts":
                return [{"ItemNumber":"QA-CEM-OPC53","TotalUnitCost":9.5,"CurrencyCode":"USD", "CostOrganizationName":"QA Cost Org",
                         "CostBook":"QA Book","CostAsOfDate":"2026-01-01"}]
            raise AssertionError(resource)

    oracle_fixture = OracleFixture()
    server.get_adapter = lambda **kwargs: oracle_fixture
    entry_context.adapter_for = lambda *args, **kwargs: oracle_fixture

    # Controls belong only to this disposable process, never to the production application.
    @server.app.get("/api/qa/oracle-fixture")
    async def fixture_counts(member=Depends(server.require_role("admin"))):
        return {"push_count": oracle_fixture.push_count, "check_count": oracle_fixture.check_count,
                "assignment_posts": oracle_fixture.assignment_posts}

    @server.app.post("/api/qa/oracle-fixture/import-ready")
    async def fixture_import_ready(body: dict, member=Depends(server.require_role("admin"))):
        references = set(body.get("references", []))
        if not references <= oracle_fixture.received:
            raise HTTPException(409, "Stage the selected fixture references before marking them imported")
        oracle_fixture.import_ready.update(references)
        return {"ready": len(references)}

    async def verify(username, password):
        if username not in QA_USERS or password != "qa-only":
            raise HTTPException(401, "Invalid Oracle username or password")
        return {"person_id": None, "person_number": None, "name": username, "email": username + "@example.test"}
    server._oracle_verify = verify

    async def ready_worker():
        return "ready"

    auto_send.worker_state = ready_worker
    stop_file = qa_dir / "browser-stop"

    @server.app.on_event("startup")
    async def fixtures():
        async with db.transaction():
            await db.insert_many(tables.users, [{"user_id": "oracle_" + name, "name": name,
                "role": role, "env": ENV} for name, role in QA_USERS.items()])
            await db.execute(insert(tables.projects).values(id="qa-project", number="QA-PROJECT", name="QA Browser Project",
                source="oracle", erp_id=99001, status="Active", client="QA Business Unit"))
            await db.execute(insert(tables.tasks).values(id="qa-task", project_number="QA-PROJECT", number="1", name="QA Chargeable Task",
                source="oracle", chargeable=True, lowest_level=True, start_date="2020-01-01", end_date="2030-12-31"))
            await db.execute(insert(tables.employees).values(id="qa-worker", number="99000001", name="QA Worker", grade="Skilled", person_id=99000001, source="oracle"))
            await db.execute(insert(tables.employees).values(id="qa-worker-2", number="99000002", name="QA Worker 2", grade="Skilled", person_id=99000002, source="oracle"))
            await db.execute(insert(tables.projects).values(id="qa-project-2", number="QA-SECOND", name="QA Second Project", source="oracle", erp_id=99002, status="Active", client="QA Business Unit"))
            await db.execute(insert(tables.tasks).values(id="qa-task-2", project_number="QA-SECOND", number="1", name="QA Second Task", source="oracle", chargeable=True, lowest_level=True))
            await db.execute(insert(tables.projects).values(id="qa-draft",number="QA-DRAFT",name="QA Project Pending Equipment Setup",source="oracle",erp_id=99003,status="Active",client="QA Draft Business Unit"))
            await db.execute(insert(tables.tasks).values(id="qa-draft-task",project_number="QA-DRAFT",number="1",name="QA Draft Task",source="oracle",chargeable=True,lowest_level=True))
            await db.execute(insert(tables.equipment).values(id="qa-assigned-asset",number="QA-ASSIGNED",name="QA Business Unit Asset",cls="Haulage",source="local",business_unit_name="QA Draft Business Unit",status="Active"))
            await db.execute(insert(tables.project_team_members).values(id="qa-team", project_number="QA-PROJECT",
                employee_number="99000001", person_id=99000001, team_member_id=99000001, track_time=True))
            await db.execute(insert(tables.crews).values(id="qa-crew", name="QA Crew", project_number="QA-PROJECT"))
            await db.execute(insert(tables.crews).values(id="qa-unplanned-crew", name="QA Unplanned Crew", project_number="QA-SECOND"))
            await db.execute(insert(tables.plans).values(id="qa-crew-plan", kind="crew", status="published", project_number="QA-PROJECT", task_number="1", crew_id="qa-crew",
                created_by_id="oracle_qa.foreman", start_date="2026-01-01", end_date="2026-12-31", lines=[{"resource_type":"labor","resource_number":"99000001","hours":{"REG":8}},
                    {"resource_type":"equipment","resource_number":"DMP-031","hours":{"REG":6}}]))
            await db.execute(insert(tables.plans).values(id="qa-material-plan",kind="material",status="published",project_number="QA-PROJECT",task_number="1",
                start_date="2026-01-01",end_date="2026-12-31",lines=[{"item_number":"CEM-OPC53","planned_qty":1000}]))
            oracle = {**DEFAULT_SETTINGS["oracle"], "nonlabor_routes": [], "resource_mappings": []}
            for kind, resource in (("equipment", "DMP-031"), ("material", "CEM-OPC53")):
                oracle["nonlabor_routes"].append({"business_unit_name": "QA Business Unit", "type": kind,
                    "transaction_source": "QA Nonlabor", "document": "QA Usage", "document_entry": "Usage" if kind == "equipment" else "Inventory",
                    "expenditure_type": "QA Equipment" if kind == "equipment" else "QA Material", "expenditure_org": "QA Org"})
                oracle["resource_mappings"].append({"business_unit_name": "QA Business Unit", "type": kind,
                    "local_number": resource, "oracle_resource": "QA-" + resource, "organization": "QA Org"})
            await db.execute(update(tables.settings).where(tables.settings.c.id == "global").values(oracle=oracle, auto_approval="off"))
        print("QA browser server ready; isolated schema; mocked Oracle; port 8101", flush=True)

    class SPA(StaticFiles):
        async def get_response(self, path, scope):
            try:
                return await super().get_response(path, scope)
            except Exception as exc:
                if getattr(exc, "status_code", None) == 404 and "." not in Path(path).name:
                    return await super().get_response("index.html", scope)
                raise

    server.app.mount("/", SPA(directory=args.build_dir, html=True), name="qa-static")
    instance = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=8101, log_level="warning"))

    async def finish():
        for _ in range(args.seconds):
            if stop_file.exists():
                break
            await asyncio.sleep(1)
        instance.should_exit = True
    shutdown = asyncio.create_task(finish())
    try:
        stop_file.unlink(missing_ok=True)
        (qa_dir / "browser-schema.json").write_text(json.dumps({"schema": schema}), encoding="utf-8")
        await instance.serve()
    finally:
        shutdown.cancel()
        await db.close()
        db.engine = original
        async with original.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await original.dispose()
        print("Disposable browser schema removed", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
