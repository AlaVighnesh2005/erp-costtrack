"""Ownership leases for Oracle delivery and read-only status-check batches.

Leases coordinate web workers; they do not resend costs or claim that an Oracle
request failed. After interruption, a stable source reference must be checked
before another cost POST. All database transactions here are short and independent.
"""
import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
import logging
from uuid import uuid4

from sqlalchemy import case, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB

from backend.core import db, tables
from backend.cost_delivery import cost_has_reference

LEASE_SECONDS = 300
HEARTBEAT_SECONDS = 15
log = logging.getLogger("costbridge.delivery")


def _now():
    return datetime.now(timezone.utc)


def new_claim():
    return {"worker_id": str(uuid4()), "lease_until": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat()}


def _owned(batch, now):
    return (tables.erp_batches.c.id == batch["id"], tables.erp_batches.c.worker_id == batch["worker_id"],
            tables.erp_batches.c.status == "running", tables.erp_batches.c.lease_until > now)


async def owns_batch(batch, *, database=db):
    if not batch.get("id") or not batch.get("worker_id"):
        return False
    async with database.transaction(independent=True):
        return await database.one(select(tables.erp_batches.c.id).where(*_owned(batch, _now().isoformat()))) is not None


async def _renew_batch(batch, *, database):
    if not batch.get("id") or not batch.get("worker_id"):
        return False
    now = _now()
    lease_until = (now + timedelta(seconds=LEASE_SECONDS)).isoformat()
    async with database.transaction(independent=True):
        result = await database.execute(update(tables.erp_batches).where(*_owned(batch, now.isoformat()))
            .values(lease_until=lease_until))
    if result.rowcount:
        batch["lease_until"] = lease_until
        return True
    return False


@asynccontextmanager
async def keep_batch_alive(batch, *, database=db):
    """Renew only this claim; never revive a finished, replaced or expired owner."""
    async def heartbeat():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                if not await _renew_batch(batch, database=database):
                    return
            except Exception:
                # Processing still checks its lease before each result write.
                # An outage must not resurrect ownership after the lease expires.
                log.exception("Could not renew Oracle batch %s", batch.get("id"))
                return

    task = asyncio.create_task(heartbeat(), name="oracle-batch-lease")
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _interrupted_push():
    return {"ok": False, "status": 0, "outcome_unknown": True,
        "body": "Push interrupted by server restart or an expired worker lease. The cost is held while its Oracle reference is checked.",
        "parsed_issue": {"code": "PUSH_INTERRUPTED", "title": "Oracle result needs checking",
            "message": "Sending stopped before its result was saved. Check the original reference to see whether Oracle received the cost.",
            "owner": "Cost Controller", "action": "reconcile"}}


def _interrupted_response(cost):
    # Keep historical receipt and batch details for Check Oracle after recovery.
    interrupted = _interrupted_push()
    outcome = {key: value for key, value in interrupted.items() if key != "body"}
    has_saved_body = cost_has_reference(cost) & (func.jsonb_typeof(cost.c.response["body"]) == "object")
    return case(
        (has_saved_body, cost.c.response.op("||")(literal(outcome, JSONB))),
        else_=literal(interrupted, JSONB),
    )


async def recover_push_lines(batch, *, database=db):
    cost = tables.cost_transactions
    processing = (cost.c.batch_id == batch["id"], cost.c.status == "processing")
    values = {"status": "queued", "oracle_status": "queued", "next_auto_at": None,
              "response": {"ok": False, "proven_unsent": True, "body": "Returned to the queue before sending."}}
    hold = or_(cost.c.send_started_at.is_not(None), cost_has_reference(cost))
    if batch.get("auto_send_run_id"):
        values["auto_attempts"] = func.greatest(0, cost.c.auto_attempts - 1)
    await database.execute(update(cost).where(*processing, ~hold).values(**values))
    check_at = (_now() + timedelta(minutes=5)) if batch.get("auto_send_run_id") else None
    await database.execute(update(cost).where(*processing, hold)
        .values(status="error", oracle_status="unconfirmed", response=_interrupted_response(cost), next_auto_at=check_at,
                send_started_at=func.coalesce(cost.c.send_started_at, _now())))


async def recover_expired_batches(*, database=db):
    """Recover dead/legacy claims without touching another worker's live work.

    The batch row is locked before its owner is compared and changed. An active
    heartbeat therefore wins before recovery, or the expired claim is retired;
    neither can overwrite a replacement owner's claim. Completed line results,
    source payloads, attempts and reference columns are preserved.
    """
    now = _now().isoformat()
    recovered = 0
    async with database.transaction(independent=True):
        expired = await database.all(select(tables.erp_batches).where(
            tables.erp_batches.c.status == "running",
            or_(tables.erp_batches.c.lease_until.is_(None), tables.erp_batches.c.lease_until <= now))
            .order_by(tables.erp_batches.c.id).with_for_update(skip_locked=True))
        for batch in expired:
            owner = (tables.erp_batches.c.worker_id == batch["worker_id"] if batch.get("worker_id")
                     else tables.erp_batches.c.worker_id.is_(None))
            result = await database.execute(update(tables.erp_batches).where(
                tables.erp_batches.c.id == batch["id"], owner, tables.erp_batches.c.status == "running",
                or_(tables.erp_batches.c.lease_until.is_(None), tables.erp_batches.c.lease_until <= now))
                .values(status="error", finished_at=now, lease_until=now,
                    failed=max(int(batch.get("failed") or 0), int(batch.get("count") or 0) - int(batch.get("ok") or 0)),
                    error="Interrupted by server restart or an expired worker lease. Check the remaining results before retrying."))
            if not result.rowcount:
                continue
            recovered += 1
            if batch.get("direction") == "check":
                await database.execute(update(tables.cost_transactions).where(
                    tables.cost_transactions.c.check_batch_id == batch["id"])
                    .values(check_batch_id=None,
                        oracle_check_error="The Oracle status check was interrupted. Your last confirmed result was kept; check again."))
            elif batch.get("direction") == "push":
                await recover_push_lines(batch, database=database)

        # Legacy versions could leave a processing line without a running batch.
        # A new claim inserts its batch and updates its lines atomically, so this
        # cannot collect a committed, healthy claim from another worker.
        running_batch = exists(select(tables.erp_batches.c.id).where(
            tables.erp_batches.c.id == tables.cost_transactions.c.batch_id,
            tables.erp_batches.c.status == "running"))
        orphaned = await database.all(select(tables.cost_transactions.c.id).where(
            tables.cost_transactions.c.status == "processing", ~running_batch).with_for_update(skip_locked=True))
        if orphaned:
            cost = tables.cost_transactions
            conditions = (cost.c.id.in_([row["id"] for row in orphaned]), cost.c.status == "processing", ~running_batch)
            await database.execute(update(cost).where(*conditions).values(status="error", oracle_status="unconfirmed",
                response=_interrupted_response(cost), send_started_at=func.coalesce(cost.c.send_started_at, _now())))
    return recovered
