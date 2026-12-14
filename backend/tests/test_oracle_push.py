"""Queue/transaction regressions in a disposable PostgreSQL schema; Oracle is mocked."""
from uuid import uuid4
import json

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from backend import server
from backend.core import db, tables
from backend.engine import build_cost_transactions, DEFAULT_SETTINGS


@pytest.fixture
def push_case(local_client, monkeypatch):
    suffix = uuid4().hex[:10]
    project = "PUSH-" + suffix
    tx_id, cost_id = "tx-" + suffix, "cost-" + suffix
    payload = {
        "OriginalTransactionReference": "CB-" + suffix,
        "ProjectNumber": project, "TaskNumber": "LEAF", "PersonNumber": "5189",
        "ExpenditureItemDate": "2019-03-30", "Quantity": 8,
        "RawCostInTransactionCurrency": 480, "UnitOfMeasure": "Hours",
        "ExpenditureType": "Professional", "TransactionSource": "External Time Entry System",
        "Document": "Timecard", "DocumentEntry": "Straight Time",
    }

    async def seed():
        # Keep each test's queue isolated from other API tests in the session.
        async with db.transaction(independent=True):
            await db.execute(update(tables.cost_transactions).where(
                tables.cost_transactions.c.status.in_(["queued", "error"])).values(status="sample"))
            await db.execute(insert(tables.projects).values(id=project, number=project, name=project,
                source="oracle", client="Test BU", status="Active", erp_id=8771))
            await db.execute(pg_insert(tables.employees).values(id="qa-5189", number="5189", name="QA Worker", person_id=5189)
                             .on_conflict_do_nothing(index_elements=["number"]))
            await db.execute(insert(tables.project_team_members).values(id="team-" + suffix, project_number=project,
                employee_number="5189", person_id=5189, team_member_id=5189, track_time=True,
                start_date="2026-01-01", end_date="2026-12-31"))
            await db.execute(insert(tables.tasks).values(id="task-" + suffix, project_number=project,
                number="LEAF", name="Leaf", source="oracle", chargeable=True, lowest_level=True,
                start_date="2026-01-01", end_date="2026-12-31"))
            await db.execute(insert(tables.transactions).values(id=tx_id, ref=tx_id, type="labor",
                project_number=project, task_number="LEAF", date="2026-11-13", status="approved",
                lines=[{"resource_number": "5189", "hour_type": "REG", "hours": 8, "cost": 480}],
                totals={}, validation={}, approvals=[]))
            await db.execute(insert(tables.cost_transactions).values(id=cost_id, ref=payload["OriginalTransactionReference"],
                transaction_id=tx_id, kind="project_cost", type="labor", amount=480, payload=payload,
                status="queued", created_at="2026-11-13"))

    local_client.portal.call(seed)
    monkeypatch.setattr(server, "oracle_creds", lambda member: ("test-user", "fake-password"))
    return {"project": project, "tx_id": tx_id, "cost_id": cost_id, "payload": payload}


def test_claim_commits_before_worker_and_prevents_second_claim(local_client, push_case, monkeypatch):
    calls = []

    class Adapter:
        async def push_cost(self, payload):
            calls.append(payload)
            return {"ok": True, "status": 201, "staged": True, "body": {"UnprocessedTransactionReferenceId": 1001, "StatusCode": "P"}}

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        background = BackgroundTasks()
        async with db.transaction():
            batch = await server.erp_push(background, {"name": "Tester", "role": "admin"})
            assert batch["status"] == "running" and batch["count"] == 1
            assert not calls, "No Oracle call belongs in the browser request"
            async with db.transaction(independent=True):
                row = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
                assert row["status"] == "processing" and row["batch_id"] == batch["id"]
                assert row["attempts"] == 1, "Persist the attempt before sending anything to Oracle"
            second = await server.erp_push(BackgroundTasks(), {"name": "Tester", "role": "admin"})
            assert second["count"] == 0
        await background()
        row = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert row["status"] == "sent" and row["attempts"] == 1
        assert calls[0]["ExpenditureItemDate"] == "2026-11-13"
        assert calls[0]["PersonNumber"] == "5189" and calls[0]["Quantity"] == 8
        assert calls[0]["RawCostInTransactionCurrency"] == 480
        assert "ExpenditureOrganization" not in calls[0]
        assert (await db.one(select(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"])))["status"] == "approved"
        finished = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]))
        assert finished["status"] == "success" and finished["ok"] == 1

    local_client.portal.call(check)


def test_push_uses_live_roster_before_sending_an_approved_labor_cost(local_client, push_case, monkeypatch):
    reads = []

    class Adapter:
        async def read_cost_roster(self, project_id):
            assert db._connection.get() is None
            reads.append(project_id)
            return {}

        async def push_cost(self, payload):
            pytest.fail("Oracle no longer has a project assignment for this worker")

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        background = BackgroundTasks()
        await server.erp_push(background, {"name": "Tester", "role": "admin"})
        await background()
        saved = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert saved["status"] == "error"
        assert saved["response"]["parsed_issue"]["code"] == "ORACLE_ASSIGNMENT_CHANGED"
        assert saved["payload"]["RawCostInTransactionCurrency"] == 480 and reads == [8771]

    local_client.portal.call(check)


def test_delegated_sign_in_ending_before_oracle_post_leaves_cost_queued(local_client, push_case, monkeypatch):
    class Adapter:
        def __init__(self):
            self.name = "Oracle Fusion QA"

        async def push_cost(self, payload):
            # Simulate HTTP authentication refusing to send after the dispatch record is committed.
            from backend.erp import _send_owner
            _, record_dispatch, _ = _send_owner.get()
            await record_dispatch({"ExpenditureBatch": "BATCH-QA"}, False)
            raise server.OracleDelegationEnded()

    monkeypatch.setattr(server, "delegated_oracle_adapter", lambda member: Adapter())

    async def check():
        background = BackgroundTasks()
        await server.erp_push(background, {"name": "Tester", "role": "admin",
                                           "_oidc_issuer": "https://test.invalid", "oracle_user": "qa.sender"})
        await background()
        line = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert line["status"] == "queued" and line["send_started_at"] is None
        assert line["response"]["proven_unsent"] is True

    local_client.portal.call(check)


def test_legacy_missing_rate_cost_is_not_sent_or_repriced(local_client, push_case, monkeypatch):
    class Adapter:
        async def push_cost(self, payload):
            pytest.fail("An approved labor line with a missing rate was sent")

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        lines = [{"resource_number": "5189", "hour_type": "REG", "hours": 8, "cost": 0, "rate_missing": True}]
        await db.execute(update(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"]).values(lines=lines))
        background = BackgroundTasks()
        await server.erp_push(background, {"name": "Tester", "role": "admin"})
        await background()
        saved = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert saved["status"] == "error" and saved["response"]["parsed_issue"]["code"] == "COSTBRIDGE_RATE_MISSING"
        assert saved["payload"] == push_case["payload"]
        original = await db.one(select(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"]))
        assert original["status"] == "approved" and original["lines"] == lines

    local_client.portal.call(check)


@pytest.mark.parametrize("configured", [False, True])
def test_zero_cost_delivery_checks_the_approved_rate_provenance(local_client, push_case, monkeypatch, configured):
    posted = []

    class Adapter:
        async def push_cost(self, payload):
            posted.append(payload["RawCostInTransactionCurrency"])
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 1003}}

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        entries, costs = tables.transactions, tables.cost_transactions
        entry = await db.one(select(entries).where(entries.c.id == push_case["tx_id"]))
        lines = [{"resource_number": "5189", "hour_type": "REG", "hours": 8, "cost": 0}]
        if configured:
            lines[0]["rate_missing"] = False
        await db.execute(update(entries).where(entries.c.id == entry["id"]).values(lines=lines))
        reference = f"CB-{entry['ref']}-1"
        payload = {**push_case["payload"], "OriginalTransactionReference": reference, "RawCostInTransactionCurrency": 0}
        await db.execute(update(costs).where(costs.c.id == push_case["cost_id"]).values(ref=reference, amount=0, payload=payload))
        background = BackgroundTasks()
        await server.erp_push(background, {"name": "Tester", "role": "admin"})
        await background()
        saved = await db.one(select(costs).where(costs.c.id == push_case["cost_id"]))
        if configured:
            assert posted == [0] and saved["status"] == "sent"
        else:
            assert posted == [] and saved["status"] == "error"
            assert saved["response"]["parsed_issue"]["code"] == "COSTBRIDGE_ZERO_RATE_UNVERIFIED"
            assert saved["payload"] == payload
        assert (await db.one(select(entries).where(entries.c.id == entry["id"])))["lines"] == lines

    local_client.portal.call(check)


def test_bad_line_does_not_rollback_successful_oracle_result(local_client, push_case, monkeypatch):
    class Adapter:
        async def push_cost(self, payload):
            if payload["OriginalTransactionReference"].endswith("-bad"):
                raise RuntimeError("Oracle connection interrupted")
            return {"ok": True, "status": 201, "staged": True, "body": {"UnprocessedTransactionReferenceId": 1002, "StatusCode": "P"}}

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        await db.execute(insert(tables.cost_transactions).values(id=push_case["cost_id"] + "-bad",
            ref=push_case["payload"]["OriginalTransactionReference"] + "-bad", transaction_id=push_case["tx_id"],
            kind="project_cost", type="labor", amount=480,
            payload={**push_case["payload"], "OriginalTransactionReference": push_case["payload"]["OriginalTransactionReference"] + "-bad"},
            status="queued", created_at="2026-11-14"))
        background = BackgroundTasks()
        batch = await server.erp_push(background, {"name": "Tester", "role": "admin"})
        await background()
        rows = await db.all(select(tables.cost_transactions).where(tables.cost_transactions.c.transaction_id == push_case["tx_id"]).order_by(tables.cost_transactions.c.created_at))
        assert [r["status"] for r in rows] == ["sent", "error"]
        assert [r["attempts"] for r in rows] == [1, 1]
        assert rows[1]["response"]["parsed_issue"]["code"] == "ORACLE_CONNECTION_ERROR"
        finished = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]))
        assert finished["status"] == "partial" and finished["ok"] == finished["failed"] == 1

    local_client.portal.call(check)


def test_push_api_returns_accepted_with_cors_and_pollable_batch(c, local_client, push_case, monkeypatch):
    class Adapter:
        async def push_cost(self, payload):
            return {"ok": True, "status": 201, "staged": True, "body": {"UnprocessedTransactionReferenceId": 1003, "StatusCode": "P"}}

    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())
    response = local_client.post("/api/erp/push", headers={
        "Authorization": "Bearer admin", "Origin": "http://localhost:3000"})
    assert response.status_code == 202
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.json()["status"] == "running"
    batch = next(b for b in c["admin"].get("/erp/batches").json() if b["id"] == response.json()["id"])
    assert batch["status"] == "success" and batch["ok"] == 1


def test_preflight_rejects_closed_dates_without_rewriting_them(local_client, push_case):
    async def check():
        await db.execute(update(tables.tasks).where(tables.tasks.c.project_number == push_case["project"])
                         .values(start_date="2019-01-01", end_date="2019-04-02"))
        payload = {**push_case["payload"], "ExpenditureItemDate": "2026-11-13"}
        with pytest.raises(HTTPException) as error:
            await server._prepare_cost_payload_for_oracle(payload)
        assert error.value.status_code == 400
        assert "2019-04-02" in error.value.detail
        assert payload["ExpenditureItemDate"] == "2026-11-13"

    local_client.portal.call(check)


def test_labor_queue_builder_preserves_source_date(local_client, push_case):
    async def check():
        source = await db.one(select(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"]))
        source["project_number"] = "SFI20001"
        lines = await build_cost_transactions(source, DEFAULT_SETTINGS)
        assert lines[0]["payload"]["ExpenditureItemDate"] == source["date"] == "2026-11-13"
    local_client.portal.call(check)


def test_demo_override_preserves_source_date_and_uses_valid_oracle_date(local_client, push_case, monkeypatch):
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://tenant.oraclepdemos.com")
    monkeypatch.setenv("ORACLE_DEMO_DATE_OVERRIDES", json.dumps({push_case["project"] + "/LEAF": "2019-03-30"}))

    async def check():
        await db.execute(update(tables.tasks).where(tables.tasks.c.project_number == push_case["project"])
                         .values(start_date="2019-03-29", end_date="2019-04-02"))
        await db.execute(update(tables.project_team_members).where(tables.project_team_members.c.project_number == push_case["project"])
                         .values(start_date="2018-10-19", end_date="2019-04-02"))
        original = {**push_case["payload"], "ExpenditureItemDate": "2026-11-13"}
        prepared = await server._prepare_cost_payload_for_oracle(original)
        assert prepared["ExpenditureItemDate"] == "2019-03-30"
        assert prepared["CostBridgeSourceExpenditureItemDate"] == "2026-11-13"
        assert original["ExpenditureItemDate"] == "2026-11-13"
    local_client.portal.call(check)


def test_normal_push_excludes_errors_and_explicit_retry_claims_them(local_client, push_case, monkeypatch):
    class Adapter:
        async def push_cost(self, payload):
            return {"ok": True, "status": 201, "staged": True, "body": {"UnprocessedTransactionReferenceId": 1004, "StatusCode": "P"}}
    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())

    async def check():
        error_id = push_case["cost_id"] + "-error"
        await db.execute(insert(tables.cost_transactions).values(id=error_id,
            ref=push_case["payload"]["OriginalTransactionReference"] + "-error", transaction_id=push_case["tx_id"],
            kind="project_cost", type="labor", amount=480, payload=push_case["payload"], status="error"))
        background = BackgroundTasks()
        batch = await server.erp_push(background, {"name": "Tester", "role": "admin"})
        assert batch["count"] == 1
        assert (await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == error_id)))["status"] == "error"
        await background()
        retry = BackgroundTasks()
        retried = await server.erp_push(retry, {"name": "Tester", "role": "admin"}, server.PushCostsIn(retry_errors=True))
        assert retried["count"] == 1
        await retry()
        assert (await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == error_id)))["status"] == "sent"
    local_client.portal.call(check)
