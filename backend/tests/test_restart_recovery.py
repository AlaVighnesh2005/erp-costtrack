"""Interrupted in-process worker recovery in the disposable application schema."""
from datetime import datetime, timezone

from sqlalchemy import insert, select, update
from backend import server
from backend.core import db, tables
from backend.tests.test_oracle_push import push_case


def test_restart_preserves_ambiguous_reference_and_never_resends(local_client, push_case, monkeypatch):
    def no_oracle(*args, **kwargs):
        raise AssertionError("Startup recovery must never submit an Oracle cost")
    monkeypatch.setattr(server, "get_adapter", no_oracle)

    async def check():
        batch_id = push_case["cost_id"] + "-restart"
        async with db.transaction():
            await db.execute(insert(tables.erp_batches).values(id=batch_id, direction="push",
                entity="unprocessedProjectCosts", status="running", count=1, ok=0, failed=0))
            await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])
                .values(status="processing", batch_id=batch_id, attempts=1, send_started_at=datetime.now(timezone.utc)))
            await db.execute(insert(tables.cost_transactions).values(id=push_case["cost_id"] + "-sent",
                ref=push_case["payload"]["OriginalTransactionReference"] + "-sent", transaction_id=push_case["tx_id"],
                kind="project_cost", type="labor", amount=480, payload=push_case["payload"], status="sent", attempts=1,
                response={"ok": True, "body": {"UnprocessedTransactionReferenceId": 998}}))
        await server.startup()
        async with db.transaction():
            line = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]))
            assert line["status"] == "error" and line["attempts"] == 1
            assert line["ref"] == push_case["payload"]["OriginalTransactionReference"]
            assert line["payload"] == push_case["payload"]
            assert line["oracle_status"] == "unconfirmed" and line["send_started_at"] is not None
            batch = await db.one(select(tables.erp_batches).where(tables.erp_batches.c.id == batch_id))
            assert batch["status"] == "error" and "restart" in batch["error"]
            prior = await db.one(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"] + "-sent"))
            assert prior["status"] == "sent" and prior["response"]["body"]["UnprocessedTransactionReferenceId"] == 998
    local_client.portal.call(check)
