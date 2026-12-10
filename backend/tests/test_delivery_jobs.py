"""Lease ownership and recovery; database cases use disposable QA schemas."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import insert, select, update

from backend import delivery_jobs as jobs
from backend.core import db, tables
from backend.tests.test_oracle_push import push_case


def test_claim_has_unique_owner_and_five_minute_utc_lease():
    before = datetime.now(timezone.utc)
    first, second = jobs.new_claim(), jobs.new_claim()
    assert first["worker_id"] != second["worker_id"]
    UUID(first["worker_id"])
    expiry = datetime.fromisoformat(first["lease_until"])
    assert expiry.tzinfo is not None
    assert 299 <= (expiry - before).total_seconds() <= 301


def test_heartbeat_is_cancelled_cleanly_with_context(monkeypatch):
    monkeypatch.setattr(jobs, "HEARTBEAT_SECONDS", 0.001)
    async def check():
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def renew(batch, *, database):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        monkeypatch.setattr(jobs, "_renew_batch", renew)
        async with jobs.keep_batch_alive({"id": "heartbeat", **jobs.new_claim()}, database=object()):
            await asyncio.wait_for(entered.wait(), 1)
        assert cancelled.is_set()
        assert not [task for task in asyncio.all_tasks() if task.get_name() == "oracle-batch-lease" and not task.done()]
    asyncio.run(check())


def test_active_owner_survives_other_worker_recovery_and_wrong_token(local_client, push_case):
    async def check():
        batch = {"id": push_case["cost_id"] + "-active", "direction": "push", "entity": "unprocessedProjectCosts",
                 "status": "running", "count": 1, "ok": 0, "failed": 0, **jobs.new_claim()}
        async with db.transaction(independent=True):
            await db.execute(insert(tables.erp_batches).values(batch))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])
                .values(status="processing", batch_id=batch["id"], attempts=1))
        assert await jobs.owns_batch(batch, database=db)
        assert not await jobs.owns_batch({**batch, "worker_id": "another-worker"}, database=db)
        assert not await jobs._renew_batch({**batch, "worker_id": "another-worker"}, database=db)
        await jobs.recover_expired_batches(database=db)
        saved = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert saved["status"] == "processing" and saved["attempts"] == 1
        assert await jobs.owns_batch(batch, database=db), "Starting another worker must not interrupt a live claim"
        async with db.transaction(independent=True):
            await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]).values(status="success"))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]).values(status="sample"))
    local_client.portal.call(check)


def test_expired_push_preserves_source_attempts_references_and_completed_results(local_client, push_case):
    async def check():
        batch = {"id": push_case["cost_id"] + "-expired", "direction": "push", "entity": "unprocessedProjectCosts",
                 "status": "running", "count": 2, "ok": 1, "failed": 0, **jobs.new_claim()}
        batch["lease_until"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        accepted = {"ok": True, "body": {"UnprocessedTransactionReferenceId": "9007199254740993123"}}
        async with db.transaction(independent=True):
            await db.execute(insert(tables.erp_batches).values(batch))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])
                .values(status="processing", batch_id=batch["id"], attempts=3, send_started_at=datetime.now(timezone.utc),
                    oracle_unprocessed_reference="prior-receipt", oracle_final_reference="prior-final"))
            await db.execute(insert(tables.cost_transactions).values(id=push_case["cost_id"] + "-sent",
                ref=push_case["payload"]["OriginalTransactionReference"] + "-sent", transaction_id=push_case["tx_id"],
                kind="project_cost", type="labor", amount=480, payload=push_case["payload"], status="sent", attempts=1,
                batch_id=batch["id"], response=accepted))
        assert not await jobs.owns_batch(batch, database=db)
        assert not await jobs._renew_batch(batch, database=db), "An expired owner cannot revive its claim"
        await asyncio.gather(jobs.recover_expired_batches(database=db), jobs.recover_expired_batches(database=db))
        pending = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert pending["status"] == "error" and pending["attempts"] == 3
        assert pending["payload"] == push_case["payload"] and pending["ref"] == push_case["payload"]["OriginalTransactionReference"]
        assert pending["oracle_unprocessed_reference"] == "prior-receipt" and pending["oracle_final_reference"] == "prior-final"
        assert pending["response"]["outcome_unknown"] and pending["oracle_status"] == "unconfirmed" and pending["send_started_at"] is not None
        completed = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"] + "-sent"))
        assert completed["status"] == "sent" and completed["response"] == accepted and completed["attempts"] == 1
        saved_batch = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]))
        assert saved_batch["status"] == "error" and saved_batch["ok"] == 1 and saved_batch["failed"] == 1
        assert saved_batch["finished_at"] and "restart" in saved_batch["error"]
    local_client.portal.call(check)


def test_expired_check_releases_only_check_without_changing_confirmed_result(local_client, push_case):
    async def check():
        batch = {"id": push_case["cost_id"] + "-check", "direction": "check", "entity": "projectCosts",
                 "status": "running", "count": 1, **jobs.new_claim()}
        batch["lease_until"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        accepted = {"ok": True, "body": {"UnprocessedTransactionReferenceId": "998"}}
        async with db.transaction(independent=True):
            await db.execute(insert(tables.erp_batches).values(batch))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])
                .values(status="sent", check_batch_id=batch["id"], response=accepted, oracle_status="staged",
                    oracle_unprocessed_reference="998", oracle_last_checked_at="2026-11-18T10:00:00+00:00", attempts=2))
        await jobs.recover_expired_batches(database=db)
        line = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert line["check_batch_id"] is None and "last confirmed result was kept" in line["oracle_check_error"]
        assert line["status"] == "sent" and line["oracle_status"] == "staged" and line["response"] == accepted
        assert line["oracle_unprocessed_reference"] == "998" and line["attempts"] == 2
        assert line["oracle_last_checked_at"] == "2026-11-18T10:00:00+00:00"
    local_client.portal.call(check)


def test_legacy_orphan_processing_line_is_reviewable_without_resending(local_client, push_case):
    async def check():
        await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])
            .values(status="processing", batch_id=None, attempts=1))
        await jobs.recover_expired_batches(database=db)
        row = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
        assert row["status"] == "error" and row["attempts"] == 1
        assert row["payload"] == push_case["payload"] and row["response"]["outcome_unknown"]
    local_client.portal.call(check)
