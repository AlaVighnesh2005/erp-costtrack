"""Upgrade an already populated pre-delivery and pre-weekly schema without rewriting cost history."""
import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.database import Database, roster_revisions, t


def test_delivery_and_weekly_upgrade_preserves_existing_records():
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL for the schema upgrade test")
    async def check():
        schema = "costbridge_delivery_upgrade_" + uuid4().hex
        database = Database(database_url)
        original_engine = database.engine
        database.engine = create_async_engine(original_engine.url, poolclass=NullPool,
            execution_options={"schema_translate_map": {None: schema}})
        added = {"transactions": ("weekly_entry_id",),
                 "erp_batches": ("worker_id", "lease_until"),
                 "cost_transactions": ("check_batch_id", "oracle_status", "oracle_final_reference",
                     "oracle_unprocessed_reference", "oracle_last_checked_at", "oracle_check_error")}
        try:
            async with database.engine.begin() as connection:
                await connection.execute(CreateSchema(schema))
            await database.initialize()
            async with database.transaction():
                await database.execute(insert(t.projects).values(id="p", number="P", name="Preserved project"))
                await database.execute(insert(t.tasks).values(id="t", project_number="P", number="T"))
                await database.execute(insert(t.transactions).values(id="tx", ref="CB-OLD", type="labor",
                    project_number="P", task_number="T", date="2026-11-18", lines=[], totals={"cost": 80},
                    validation={}, status="approved", approvals=[]))
                await database.execute(insert(t.erp_batches).values(id="old-push", direction="push",
                    entity="unprocessedProjectCosts", status="success", count=1, ok=1, failed=0))
                await database.insert_many(t.cost_transactions, [
                    {"id": "received", "ref": "CB-OLD-1", "transaction_id": "tx", "kind": "project_cost",
                     "type": "labor", "amount": 80, "status": "sent", "attempts": 2, "batch_id": "old-push",
                     "payload": {"OriginalTransactionReference": "CB-OLD-1", "ExpenditureItemDate": "2026-11-18"},
                     "response": {"ok": True, "body": {"UnprocessedTransactionReferenceId": "9007199254740993123"}}},
                    {"id": "queued", "ref": "CB-OLD-2", "transaction_id": "tx", "kind": "project_cost",
                     "type": "labor", "amount": 40, "status": "queued", "attempts": 0,
                     "payload": {"OriginalTransactionReference": "CB-OLD-2"}},
                ])
                before = await database.all(select(t.cost_transactions).order_by(t.cost_transactions.c.id))
            async with database.transaction():
                # Simulate a deployed schema where migrations 002/003 already ran.
                # All DDL is confined to this randomly named disposable schema.
                await database.execute(delete(t.schema_migrations).where(t.schema_migrations.c.id.in_(("004_cost_delivery", "005_weekly_entries"))))
                for table_name, columns in added.items():
                    for column in columns:
                        await database.execute(text(f'ALTER TABLE "{schema}"."{table_name}" DROP COLUMN "{column}"'))
                await database.execute(text(f'DROP TABLE "{schema}"."weekly_entries"'))
            await database.initialize()
            await database.initialize()  # Repeated startup must be safe.
            after = await database.all(select(t.cost_transactions).order_by(t.cost_transactions.c.id))
            assert after == before
            old_entry = await database.one(select(t.transactions).where(t.transactions.c.id == "tx"))
            assert old_entry["date"] == "2026-11-18" and old_entry["weekly_entry_id"] is None
            assert not await database.all(select(t.weekly_entries))
            assert await database.one(select(t.schema_migrations).where(t.schema_migrations.c.id == "005_weekly_entries"))
            batch = await database.one(select(t.erp_batches).where(t.erp_batches.c.id == "old-push"))
            assert batch["status"] == "success" and batch["worker_id"] is None and batch["lease_until"] is None
            assert await database.one(select(t.schema_migrations).where(t.schema_migrations.c.id == "004_cost_delivery"))
            async with database.transaction():
                await database.execute(insert(t.weekly_entries).values(id="legacy-week", week_start="2026-11-16",
                    type="labor", project_number="P", task_number="T", created_by_id="test-user"))
                await database.execute(text(f'ALTER TABLE "{schema}"."weekly_entries" DROP COLUMN range_end'))
                await database.execute(delete(t.schema_migrations).where(t.schema_migrations.c.id == "006_custom_entry_ranges"))
            await database.initialize()
            legacy_week = await database.one(select(t.weekly_entries).where(t.weekly_entries.c.id == "legacy-week"))
            assert legacy_week["week_start"] == "2026-11-16" and legacy_week["range_end"] is None
            assert await database.one(select(t.schema_migrations).where(t.schema_migrations.c.id == "006_custom_entry_ranges"))

            attempts = t.oracle_team_assignment_attempts
            migration = "007_assignment_recovery_and_roster_order"
            attempt = {"project_number": "P", "person_id": 9007199254740997, "project_role": "Project Participant",
                       "start_date": "2026-11-19", "end_date": "2026-11-20"}
            async with database.transaction():
                await database.execute(insert(attempts).values(id="old-attempt", **attempt))
                for column in ("employee_number", "oracle_project_id", "oracle_reference", "created_at",
                               "lease_until", "dispatched_at", "settled_at"):
                    await database.execute(text(f'ALTER TABLE "{schema}"."{attempts.name}" DROP COLUMN "{column}"'))
                await database.execute(text(f'ALTER TABLE "{schema}"."projects" DROP COLUMN roster_revision'))
                await database.execute(text(f'DROP SEQUENCE "{schema}"."{roster_revisions.name}"'))
                await database.execute(delete(t.schema_migrations).where(t.schema_migrations.c.id == migration))
            await database.initialize()
            await database.initialize()
            saved = await database.one(select(attempts).where(attempts.c.id == "old-attempt"))
            assert {key: saved[key] for key in attempt} == attempt
            assert saved["lease_until"] is None and saved["dispatched_at"] is None
            assert await database.scalar(select(t.projects.c.roster_revision).where(t.projects.c.id == "p")) == 0
            assert await database.scalar(select(roster_revisions.next_value())) > 0
            with pytest.raises(IntegrityError):
                await database.execute(insert(attempts).values(id="duplicate-attempt", **attempt))

            costs = t.cost_transactions
            references = {
                "legacy-receipt": ("UnprocessedTransactionReferenceId", "9007199254740993101"),
                "legacy-final": ("ExpenditureItemId", "9007199254740993102"),
            }
            for name, (field, reference) in references.items():
                await database.execute(insert(costs).values(
                    id=name, ref=name, transaction_id="tx", kind="project_cost", type="labor",
                    amount=80, attempts=1, status="queued" if name == "legacy-receipt" else "error",
                    payload={"OriginalTransactionReference": name}, response={"body": {field: reference}},
                ))
            await database.execute(delete(t.schema_migrations).where(t.schema_migrations.c.id == "010_legacy_oracle_receipts"))
            await database.initialize()
            await database.initialize()
            receipt = await database.one(select(costs).where(costs.c.id == "legacy-receipt"))
            final = await database.one(select(costs).where(costs.c.id == "legacy-final"))
            assert receipt["status"] == "error" and receipt["oracle_status"] == "unconfirmed"
            assert receipt["oracle_unprocessed_reference"] == references["legacy-receipt"][1]
            assert final["status"] == "error" and final["oracle_status"] == "unconfirmed"
            assert final["oracle_final_reference"] == references["legacy-final"][1]
            assert receipt["amount"] == final["amount"] == 80
            assert (await database.one(select(costs).where(costs.c.id == "queued")))["status"] == "queued"

            repair = "012_proven_unsent_legacy_costs"
            refusal = {"status": 400, "parsed_issue": {"code": "INVALID_COST_LINE"}}
            for name, attempts, response in [
                ("proven-unsent", 1, refusal),
                ("earlier-attempt", 2, refusal),
                ("uncertain-delivery", 1, {"status": 503, "outcome_unknown": True}),
            ]:
                await database.execute(insert(costs).values(id=name, ref=name, transaction_id="tx",
                    kind="project_cost", type="labor", amount=80, attempts=attempts, status="error",
                    oracle_status="unconfirmed", send_started_at=datetime.now(timezone.utc),
                    payload={"OriginalTransactionReference": name}, response=response))
            await database.execute(delete(t.schema_migrations).where(t.schema_migrations.c.id == repair))
            await database.initialize()
            await database.initialize()
            recovered = await database.one(select(costs).where(costs.c.id == "proven-unsent"))
            assert recovered["status"] == "error" and recovered["oracle_status"] == "needs_attention"
            assert recovered["send_started_at"] is None and recovered["response"] == refusal
            for name in ("earlier-attempt", "uncertain-delivery"):
                held = await database.one(select(costs).where(costs.c.id == name))
                assert held["send_started_at"] and held["oracle_status"] == "unconfirmed"
            assert len(await database.all(select(t.audit).where(t.audit.c.entity_id == "proven-unsent"))) == 1
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
            await database.close()
            await original_engine.dispose()
    asyncio.run(check())
