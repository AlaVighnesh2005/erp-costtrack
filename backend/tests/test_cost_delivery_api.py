"""Result checking uses read-only Oracle calls and preserves accepted source identity."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import insert, select, update

from backend import server
from backend.core import db, tables
from backend.cost_delivery import result_updates
from backend.tests.test_oracle_push import push_case


def stage(local_client, case, *, attempts=1):
    batch = "original-push-" + uuid4().hex
    response = {"ok": True, "staged": True, "status": 201,
                "body": {"UnprocessedTransactionReferenceId": 9007199254740993121,
                         "ExpenditureBatch": "LEGACY-SAVED-BATCH", "StatusCode": "P"}}
    async def seed():
        async with db.transaction():
            await db.execute(insert(tables.erp_batches).values(id=batch, direction="push", entity="unprocessedProjectCosts", status="success"))
            await db.execute(update(tables.transactions).where(tables.transactions.c.id == case["tx_id"])
                .values(created_by_id="test-foreman"))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == case["cost_id"])
                .values(status="sent", attempts=attempts, response=response, batch_id=batch))
    local_client.portal.call(seed)
    return batch, response


class ReadOnlyAdapter:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def check_cost(self, payload):
        assert db._connection.get() is None, "Never hold a database transaction during Oracle HTTP"
        self.calls.append(deepcopy(payload))
        return deepcopy(self.result)

    async def push_cost(self, payload):
        raise AssertionError("Checking results must never create or retry a cost")


def read_cost(local_client, case):
    return local_client.portal.call(db.one, select(tables.cost_transactions).where(tables.cost_transactions.c.id == case["cost_id"]))


def check(c, case):
    response = c["admin"].post("/erp/reconcile", {"cost_ids": [case["cost_id"]], "force": True})
    assert response.status_code == 202, response.text
    return response.json()


@pytest.mark.parametrize("role", ["project_manager", "foreman", "store_manager", "master_data_admin"])
def test_delivery_actions_and_history_are_finance_only(c, role):
    assert c[role].get("/erp/push-preview").status_code == 403
    assert c[role].post("/erp/push", {}).status_code == 403
    assert c[role].post("/erp/reconcile", {}).status_code == 403
    assert c[role].get("/erp/cost-transactions/unknown/history").status_code == 403


def test_final_result_preserves_receipt_attempt_and_original_batch(c, local_client, push_case, monkeypatch):
    batch, original = stage(local_client, push_case, attempts=0)  # historical sent records may have no attempt counter
    adapter = ReadOnlyAdapter({"ok": True, "imported": True, "oracle_status": "imported", "status": 200,
                               "body": {"ExpenditureItemId": "9007199254740993123"}})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    assert check(c, push_case)["count"] == 1
    saved = read_cost(local_client, push_case)
    assert saved["status"] == "imported" and saved["oracle_final_reference"] == "9007199254740993123"
    assert saved["oracle_unprocessed_reference"] == "9007199254740993121"
    assert saved["batch_id"] == batch and saved["attempts"] == 0 and saved["check_batch_id"] is None
    assert saved["payload"]["CostBridgeOracleBatch"] == "LEGACY-SAVED-BATCH"
    assert adapter.calls[0]["Quantity"] == 8 and adapter.calls[0]["ProjectNumber"] == push_case["project"]
    detail = c["admin"].get(f"/transactions/{push_case['tx_id']}").json()
    assert detail["status"] == "posted" and detail["oracle_status"] == "imported"
    assert detail["oracle_final_reference"] == "9007199254740993123"
    private = c["foreman"].get(f"/transactions/{push_case['tx_id']}").json()
    assert private["oracle_status"] == "imported" and private["cost_transactions"] == []
    assert "cost" not in private["totals"] and "unit_cost" not in private["lines"][0]
    assert check(c, push_case)["count"] == 0 and len(adapter.calls) == 1


def test_failed_lookup_preserves_last_confirmed_result(c, local_client, push_case, monkeypatch):
    batch, original = stage(local_client, push_case)
    adapter = ReadOnlyAdapter({"check_error": "Oracle could not be reached. No cost was sent."})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    check(c, push_case)
    saved = read_cost(local_client, push_case)
    assert saved["status"] == "sent" and saved["response"] == original and saved["batch_id"] == batch
    assert saved["oracle_last_checked_at"] is None and "could not be reached" in saved["oracle_check_error"]
    assert saved["check_batch_id"] is None and saved["attempts"] == 1


def test_hold_release_requires_settlement_and_fresh_absence_and_sends_nothing(c, local_client, push_case, monkeypatch):
    adapter = ReadOnlyAdapter({"ok": False, "oracle_absent": True, "outcome_unknown": True})
    adapter.base = "https://oracle.example.test"
    monkeypatch.setattr(server, "get_adapter", lambda **kwargs: adapter)
    monkeypatch.setenv("ORACLE_COST_VISIBILITY_GRACE_SECONDS", "90")
    cost = tables.cost_transactions
    line = cost.c.id == push_case["cost_id"]
    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    local_client.portal.call(db.execute, update(cost).where(line).values(status="error", oracle_status="unconfirmed",
        attempts=1, send_started_at=past, send_account=server.oracle_sender(adapter, "test-user")))
    path = f"/erp/cost-transactions/{push_case['cost_id']}/release-hold"
    evidence = {"evidence": f"Oracle Support SR-123 confirmed {push_case['payload']['OriginalTransactionReference']} never staged."}
    assert c["cost_controller"].post(path, evidence).status_code == 403
    assert c["admin"].post(path, evidence).status_code == 409
    assert not adapter.calls
    local_client.portal.call(db.execute, update(cost).where(line).values(send_finished_at=past))
    adapter.result = {"ok": False, "check_error": "Unavailable"}
    assert c["admin"].post(path, evidence).status_code == 409
    adapter.result = {"ok": False, "oracle_absent": True, "outcome_unknown": True}
    reply = c["admin"].post(path, evidence)
    assert reply.status_code == 200, reply.text
    saved = read_cost(local_client, push_case)
    assert saved["status"] == "error" and saved["attempts"] == 1 and saved["send_started_at"] is None
    audit = tables.audit
    release = local_client.portal.call(db.one, select(audit).where(audit.c.entity_id == push_case["cost_id"],
        audit.c.action == "Oracle send hold cleared for manual review"))
    assert release["detail"]["evidence"] == evidence["evidence"] and len(adapter.calls) == 2


def test_retry_excludes_legacy_receipt_and_an_empty_lookup_preserves_it(c, local_client, push_case, monkeypatch):
    stage(local_client, push_case, attempts=0)
    cost = tables.cost_transactions
    selected = [push_case["cost_id"]]
    local_client.portal.call(db.execute, update(cost).where(cost.c.id.in_(selected)).values(status="error"))
    adapter = ReadOnlyAdapter({"ok": False, "oracle_status": "unconfirmed", "outcome_unknown": True})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    reply = c["admin"].post("/erp/push", {"cost_ids": selected, "retry_errors": True})
    assert reply.status_code == 202 and reply.json()["count"] == 0
    row, = [line for line in c["admin"].get("/erp/cost-transactions").json() if line["id"] in selected]
    assert row["resend_held"] is True and row["oracle_status"] == "unconfirmed"
    assert check(c, push_case)["count"] == 1
    saved = read_cost(local_client, push_case)
    assert saved["status"] == "error"
    assert saved["oracle_unprocessed_reference"] == "9007199254740993121"
    assert c["admin"].post("/erp/push", {"cost_ids": selected, "retry_errors": True}).json()["count"] == 0


@pytest.mark.parametrize("state,result_status", [("received", "sent"), ("needs_correction", "error"), ("unconfirmed", "sent")])
def test_pending_rejected_or_absent_cost_never_becomes_posted(c, local_client, push_case, monkeypatch, state, result_status):
    stage(local_client, push_case)
    result = {"ok": state == "received", "oracle_status": state, "status": 200,
              "outcome_unknown": state == "unconfirmed",
              "body": {"UnprocessedTransactionReferenceId": "9007199254740993121", "StatusCode": "R" if state == "needs_correction" else "P"}}
    if state == "unconfirmed":
        result["body"] = None
    adapter = ReadOnlyAdapter(result)
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    check(c, push_case)
    saved = read_cost(local_client, push_case)
    assert saved["oracle_status"] == state and saved["status"] == result_status and saved["attempts"] == 1
    assert c["admin"].get(f"/transactions/{push_case['tx_id']}").json()["status"] == "approved"
    if state == "needs_correction":
        retried = c["admin"].post("/erp/push", {"retry_errors": True, "cost_ids": [push_case["cost_id"]]})
        assert retried.status_code == 202 and retried.json()["count"] == 0
        assert read_cost(local_client, push_case)["attempts"] == 1
    # Replacing the last response must not lose the actual historical batch on another check.
    check(c, push_case)
    assert adapter.calls[-1]["CostBridgeOracleBatch"] == "LEGACY-SAVED-BATCH"


def test_parent_waits_for_every_cost_line(c, local_client, push_case, monkeypatch):
    stage(local_client, push_case)
    second = push_case["cost_id"] + "-second"
    async def seed():
        await db.execute(insert(tables.cost_transactions).values(id=second, ref=second,
            transaction_id=push_case["tx_id"], kind="project_cost", type="labor", amount=20,
            payload={**push_case["payload"], "OriginalTransactionReference": second}, status="sent", attempts=1))
    local_client.portal.call(seed)
    adapter = ReadOnlyAdapter({"ok": True, "imported": True, "oracle_status": "imported",
                               "body": {"ExpenditureItemId": "12345"}})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    check(c, push_case)
    partial = c["admin"].get(f"/transactions/{push_case['tx_id']}").json()
    assert partial["status"] == "approved"
    assert partial["oracle_progress"] == {"total": 2, "received": 2, "imported": 1}
    response = c["admin"].post("/erp/reconcile", {"cost_ids": [second], "force": True})
    assert response.status_code == 202
    complete = c["admin"].get(f"/transactions/{push_case['tx_id']}").json()
    assert complete["status"] == "posted"
    assert complete["oracle_progress"] == {"total": 2, "received": 2, "imported": 2}


def test_status_check_claim_prevents_competing_retry_and_observes_freshness(local_client, push_case, monkeypatch):
    stage(local_client, push_case)
    adapter = ReadOnlyAdapter({"ok": True, "oracle_status": "received",
                               "body": {"UnprocessedTransactionReferenceId": "123"}})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)
    async def exercise():
        background = BackgroundTasks()
        member = {"name": "Tester", "role": "admin"}
        body = server.CheckCostsIn(cost_ids=[push_case["cost_id"]], force=True)
        first = await server.check_oracle_costs(background, member, body)
        second = await server.check_oracle_costs(BackgroundTasks(), member, body)
        assert first["count"] == 1 and second["count"] == 0 and not adapter.calls
        await background()
        due = await server.check_oracle_costs(BackgroundTasks(), member, server.CheckCostsIn(cost_ids=[push_case["cost_id"]]))
        assert due["count"] == 0 and len(adapter.calls) == 1
    local_client.portal.call(exercise)


def test_automatic_checks_overlap_reads_and_leave_failed_lines_available_for_retry(local_client, push_case, monkeypatch):
    stage(local_client, push_case)
    received = [push_case["cost_id"]] + [f"{push_case['cost_id']}-{index}" for index in range(6)]
    failed = f"{push_case['cost_id']}-failed"

    class DelayedAdapter(ReadOnlyAdapter):
        name = "Oracle test adapter"
        active = 0
        peak = 0

        async def check_cost(self, payload):
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                await asyncio.sleep(0.05)
                return await super().check_cost(payload)
            finally:
                self.active -= 1

        async def reconcile_cost(self, payload):
            return deepcopy(self.result)

    adapter = DelayedAdapter({"ok": True, "staged": True, "oracle_status": "received",
                              "body": {"UnprocessedTransactionReferenceId": "123"}})
    monkeypatch.setattr(server, "get_adapter", lambda **kw: adapter)

    async def exercise():
        for cost_id in received[1:] + [failed]:
            await db.execute(insert(tables.cost_transactions).values(id=cost_id, ref=cost_id,
                transaction_id=push_case["tx_id"], kind="project_cost", type="labor", amount=20,
                payload={**push_case["payload"], "OriginalTransactionReference": cost_id},
                status="error" if cost_id == failed else "sent", attempts=1))

        member = {"name": "Tester", "role": "admin"}
        check_tasks, retry_tasks = BackgroundTasks(), BackgroundTasks()
        batch = await server.check_oracle_costs(check_tasks, member,
            server.CheckCostsIn(cost_ids=received + [failed], received_only=True))
        assert batch["count"] == len(received)
        assert (await server.erp_status(member))["counts"]["retryable_error"] == 1
        retried = await server.erp_push(retry_tasks, member, server.PushCostsIn(retry_errors=True, cost_ids=[failed]))
        assert retried["count"] == 1
        assert (await server.erp_status(member))["counts"]["retryable_error"] == 0
        await asyncio.gather(check_tasks(), retry_tasks())

        finished = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]))
        assert finished["status"] == "success" and finished["ok"] == len(received)
        assert adapter.peak == server.COST_CHECK_CONCURRENCY
        assert len(adapter.calls) == len(received)
        assert not any(payload["OriginalTransactionReference"] == failed for payload in adapter.calls)
        assert (await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == failed)))["status"] == "sent"

    local_client.portal.call(exercise)


@pytest.mark.parametrize("body", [None, {}, {"UnprocessedTransactionReferenceId": 0}, {"ExpenditureItemId": False}])
def test_unverifiable_success_never_claims_receipt_or_import(body):
    values = result_updates({"ok": True, "body": body})
    assert values["status"] == "error" and values["oracle_status"] == "unconfirmed"


@pytest.mark.parametrize("reference", [None, True, 0, -1, "-20", "1.2", "١٢٣"])
def test_invalid_final_reference_never_proves_import(reference):
    values = result_updates({"ok": True, "imported": True, "body": {"ExpenditureItemId": reference}})
    assert values["status"] == "error" and values["oracle_status"] == "unconfirmed"
    assert "oracle_final_reference" not in values
