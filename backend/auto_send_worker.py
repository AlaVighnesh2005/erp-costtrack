"""Scheduled Oracle delivery for the API or a supervised worker process."""

import asyncio
from contextlib import suppress
from datetime import timedelta
import logging
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from cryptography.exceptions import UnsupportedAlgorithm
import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from backend import server
from backend.auth_tokens import AuthError, validate_config
from backend.auto_send import (
    WORKER_ID, destination_scope, latest_cutoff, next_available_cutoff, owner_is_active, run_scope, sender_setup_issue, utc_now,
)
from backend.core import audit, db, new_id, service_credentials, tables
from backend.delivery_jobs import recover_expired_batches
from backend.entry_context import _verified_project, open_record, oracle_session
from backend.erp import OracleFusionAdapter
from backend.oracle_scheduled_auth import (
    OracleUserAssertionSender, PersonalOracleSender, ScheduledAuthError, configured_oracle_origin, sender_mode,
)
from backend.scheduled_credentials import PERSONAL_MODE, connection_query, open_connection, prune_connections, revoke_connection

log = logging.getLogger("costbridge.auto_send")
ACTOR = {"role": "system", "name": "Automatic Oracle send"}


def sender_scope(pref, origin, mode=None):
    mode = mode or ("user_assertion" if origin is not None else "service")
    if origin is None:
        return and_(pref.c.auth_mode == mode, pref.c.oracle_user.is_(None), or_(pref.c.oracle_origin.is_(None),
                    pref.c.oracle_origin == configured_oracle_origin()))
    return and_(pref.c.auth_mode == mode, pref.c.oracle_user.is_not(None), pref.c.oracle_origin == origin)


def has_connection(pref, mode):
    return connection_query(pref.c.user_id, pref.c.oracle_user, pref.c.oracle_origin).correlate(pref).exists() if mode == PERSONAL_MODE else True


async def materialize_runs(now, origin=None, mode=None):
    run, pref, policy = tables.erp_auto_send_runs, tables.erp_auto_send_preferences, tables.erp_auto_send_projects
    async with db.transaction(independent=True):
        due = await db.all(select(pref).join(policy, policy.c.project_number == pref.c.project_number).where(
            policy.c.enabled.is_(True), pref.c.enabled.is_(True), pref.c.next_run_at <= now, owner_is_active(pref),
            sender_scope(pref, origin, mode), has_connection(pref, mode))
            .order_by(pref.c.next_run_at).limit(100).with_for_update(of=pref, skip_locked=True))
        for row in due:
            day, cutoff = latest_cutoff(now, row)
            if cutoff >= row["next_run_at"]:
                await db.execute(insert(run).values(id=new_id(), preference_id=row["id"], revision=row["revision"],
                    local_date=day.isoformat(), time_zone=row["time_zone"], cutoff_at=cutoff)
                    .on_conflict_do_nothing(index_elements=[run.c.preference_id, run.c.local_date]))
            await db.execute(update(pref).where(pref.c.id == row["id"]).values(
                next_run_at=await next_available_cutoff(now, row, row["id"])))


async def active_preference(run, *, lock=False, origin=None, mode=None):
    pref, policy, projects = tables.erp_auto_send_preferences, tables.erp_auto_send_projects, tables.projects
    project = await db.one(select(projects).join(pref, pref.c.project_number == projects.c.number)
                           .where(pref.c.id == run["preference_id"]))
    if not project or not open_record(project) or not (project.get("source") == "oracle" or project.get("erp_id")):
        return None
    statement = select(pref).join(policy, policy.c.project_number == pref.c.project_number).where(
        pref.c.id == run["preference_id"], pref.c.revision == run["revision"],
        pref.c.enabled.is_(True), policy.c.enabled.is_(True), owner_is_active(pref), sender_scope(pref, origin, mode),
        has_connection(pref, mode))
    return await db.one(statement.with_for_update(read=True, of=(policy, pref)) if lock else statement)


async def claim_run(now, origin=None, mode=None):
    run, batch, cost = tables.erp_auto_send_runs, tables.erp_batches, tables.cost_transactions
    preferences = tables.erp_auto_send_preferences
    running = select(batch.c.id).where(batch.c.auto_send_run_id == run.c.id, batch.c.status == "running").exists()
    # Do not hold a run lock while talking to Oracle. Share the claim used by Push now.
    async with db.transaction(independent=True):
        work = await db.all(select(run).join(preferences, preferences.c.id == run.c.preference_id)
                           .where(run.c.finished_at.is_(None), ~running, sender_scope(preferences, origin, mode),
                                  has_connection(preferences, mode))
                           .order_by(run.c.cutoff_at, run.c.id).with_for_update(of=run, skip_locked=True))
        for occurrence in work:
            pref = await active_preference(occurrence, origin=origin, mode=mode)
            if pref:
                scope = run_scope(occurrence, pref)
                saved_batch, pending = await server.claim_cost_push(ACTOR, run_id=occurrence["id"],
                    scope=[*scope, or_(cost.c.next_auto_at.is_(None), cost.c.next_auto_at <= now)])
                if pending:
                    return occurrence, saved_batch, pending
                # Another push may briefly hold a row lock, or a pre-send retry
                # may be waiting for its backoff. Keep this occurrence available.
                if await db.one(select(cost.c.id).where(*server.claimable_costs(), *scope)):
                    continue
            else:
                await audit("oracle_send_run", occurrence["id"], "Scheduled send closed after a settings or access change",
                            ACTOR, {"preference_id": occurrence["preference_id"], "local_date": occurrence["local_date"],
                                    "cutoff_at": occurrence["cutoff_at"].isoformat()})
            await db.execute(update(run).where(run.c.id == occurrence["id"]).values(finished_at=now))
    return None


async def authorize_dispatch(occurrence, line, origin=None, mode=None, connection_id=None):
    # The caller takes these shared locks inside the durable dispatch commit.
    # Finance and personal edits can pause all send attempts which have yet to start.
    pref = await active_preference(occurrence, lock=True, origin=origin, mode=mode)
    if not pref:
        return False
    if mode == PERSONAL_MODE:
        credentials = tables.erp_auto_send_connections
        query = connection_query(pref["user_id"], pref["oracle_user"], origin).with_only_columns(credentials.c.id)
        if not await db.one(query.where(credentials.c.id == connection_id).with_for_update(read=True)):
            return False
    cost = tables.cost_transactions
    return await db.one(select(cost.c.id).where(cost.c.id == line["id"], *run_scope(occurrence, pref))) is not None


class PersonalCostAdapter(OracleFusionAdapter):
    def __init__(self, connection):
        self.connection_id, self.owner = connection["id"], connection["user_id"]
        password = open_connection(connection)
        super().__init__(connection["oracle_origin"], connection["oracle_user"], password.reveal(), trust_env=False)

    async def invalidate_connection(self):
        await revoke_connection(self.owner, self.connection_id)

    async def reconcile_cost(self, payload):
        try:
            return await super().reconcile_cost(payload)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 401:
                raise
            await self.invalidate_connection()
            raise server.ScheduledSendPaused() from None

    async def push_cost(self, payload):
        result = await super().push_cost(payload)
        if result.get("status") == 401:
            await self.invalidate_connection()
            if result.get("proven_unsent"):
                raise server.ScheduledSendPaused()
        return result

    async def check_cost(self, payload):
        result = await super().check_cost(payload)
        if result.get("status") == 401:
            await self.invalidate_connection()
        return result


async def user_adapter(sender, user_id, username):
    if sender.mode != PERSONAL_MODE:
        return await sender.for_user(username)
    connection = await db.one(connection_query(user_id, username, sender.base))
    if not connection:
        raise server.ScheduledSendPaused()
    try:
        return PersonalCostAdapter(connection)
    except AuthError:
        await revoke_connection(user_id, connection["id"])
        raise server.ScheduledSendPaused() from None


async def prepare_user_sender(sender, occurrence, username):
    pref = await active_preference(occurrence, origin=sender.base, mode=sender.mode)
    if not pref or pref["oracle_user"] != username:
        raise server.ScheduledSendPaused()
    project = await db.one(select(tables.projects).where(tables.projects.c.number == pref["project_number"]))
    if not project:
        raise server.ScheduledSendPaused()
    adapter = await user_adapter(sender, pref["user_id"], username)
    try:
        async with oracle_session(adapter):
            verified = await _verified_project(adapter, project)
        if not open_record(verified):
            raise ScheduledAuthError()
    except httpx.TransportError:
        raise ScheduledAuthError(temporary=True) from None
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        if status == 401 and sender.mode == PERSONAL_MODE:
            await adapter.invalidate_connection()
            raise server.ScheduledSendPaused() from None
        raise ScheduledAuthError(temporary=status == 429 or status >= 500) from None
    except (HTTPException, ValueError):
        raise ScheduledAuthError() from None
    return adapter


def due_checks(now):
    cost = tables.cost_transactions
    return [
        cost.c.kind == "project_cost", cost.c.check_batch_id.is_(None), cost.c.next_auto_at <= now,
        cost.c.auto_checks < 3,
        or_(and_(cost.c.status == "error", cost.c.oracle_status == "unconfirmed", cost.c.send_started_at.is_not(None)),
            and_(cost.c.status == "sent", cost.c.oracle_status.in_(("received", "unconfirmed")))),
    ]


async def check_delegated_costs(sender, now):
    cost, entry = tables.cost_transactions, tables.transactions
    pref, policy = tables.erp_auto_send_preferences, tables.erp_auto_send_projects
    # Scope the read to the original Oracle username and the still-enabled owner
    # and project. A different user's token cannot reconcile this result.
    scope = [*due_checks(now), cost.c.send_mode == sender.mode, has_connection(pref, sender.mode),
             sender_scope(pref, sender.base, sender.mode), pref.c.enabled.is_(True), policy.c.enabled.is_(True), owner_is_active(pref)]
    source = cost.join(entry, entry.c.id == cost.c.transaction_id).join(
        pref, and_(pref.c.user_id == entry.c.submitted_by_id, pref.c.project_number == entry.c.project_number)
    ).join(policy, policy.c.project_number == pref.c.project_number)
    saved = await db.one(select(pref.c.oracle_user, pref.c.project_number, pref.c.user_id,
                                cost.c.id, cost.c.send_account, cost.c.next_auto_at)
                         .select_from(source).where(*scope, cost.c.send_account.is_not(None))
                         .order_by(cost.c.next_auto_at, cost.c.id).limit(1))
    if not saved:
        return
    username = saved["oracle_user"]
    if saved["send_account"] != server.oracle_sender(sender, username):
        # An identity change leaves the earlier receipt for an authorized manual check.
        await db.execute(update(cost).where(cost.c.id == saved["id"], cost.c.send_account == saved["send_account"],
            cost.c.next_auto_at == saved["next_auto_at"], cost.c.check_batch_id.is_(None)).values(next_auto_at=None))
        return
    still_enabled = select(pref.c.id).join(policy, policy.c.project_number == pref.c.project_number).where(
        pref.c.project_number == saved["project_number"], pref.c.user_id == saved["user_id"],
        pref.c.oracle_user == username, pref.c.enabled.is_(True), policy.c.enabled.is_(True),
        owner_is_active(pref), sender_scope(pref, sender.base, sender.mode), has_connection(pref, sender.mode)).exists()
    owned = select(entry.c.id).where(entry.c.id == cost.c.transaction_id,
        entry.c.project_number == saved["project_number"], entry.c.submitted_by_id == saved["user_id"]).exists()
    async with db.transaction(independent=True):
        batch, lines = await server.claim_cost_checks(ACTOR, [*due_checks(now), still_enabled, owned,
            cost.c.send_mode == sender.mode, cost.c.send_account == saved["send_account"]],
            limit=10, automatic=True)
    if not lines:
        return
    try:
        adapter = await user_adapter(sender, saved["user_id"], username)
    except (ScheduledAuthError, server.ScheduledSendPaused):
        class Unavailable:
            async def check_cost(self, payload):
                return {"check_error": "Oracle could not authorize this status check. The saved receipt is unchanged."}

        adapter = Unavailable()
    await server._run_cost_check(adapter, lines, batch, ACTOR)


async def tick(adapter, now=None):
    now = now or utc_now()
    personal = isinstance(adapter, (OracleUserAssertionSender, PersonalOracleSender))
    origin = adapter.base if personal else None
    mode = adapter.mode if personal else "service"
    await recover_expired_batches(database=db)
    await materialize_runs(now, origin, mode)
    work = await claim_run(now, origin, mode)
    if work:
        occurrence, batch, lines = work

        prepared = None

        async def allowed(line):
            return await authorize_dispatch(occurrence, line, origin, mode, getattr(prepared, "connection_id", None))

        if personal:
            pref = await db.one(select(tables.erp_auto_send_preferences)
                               .where(tables.erp_auto_send_preferences.c.id == occurrence["preference_id"]))
            username = pref["oracle_user"] if pref else None
            actor = {**ACTOR, "oracle_send_account": username, "oracle_send_mode": mode}

            async def prepare():
                nonlocal prepared
                prepared = await prepare_user_sender(adapter, occurrence, username)
                return prepared

            await server._run_push(None, lines, batch, actor, authorize_send=allowed,
                                   prepare_sender=prepare)
        else:
            credentials = service_credentials()
            actor = {**ACTOR, "oracle_send_account": credentials[0]} if credentials else ACTOR
            await server._run_push(adapter, lines, batch, actor, authorize_send=allowed)

    if personal:
        await check_delegated_costs(adapter, now)
    elif callable(getattr(adapter, "check_cost", None)):
        cost = tables.cost_transactions
        async with db.transaction(independent=True):
            batch, lines = await server.claim_cost_checks(ACTOR, [
                *due_checks(now), cost.c.send_mode.is_distinct_from("user_assertion"), cost.c.send_mode.is_distinct_from(PERSONAL_MODE),
                destination_scope(configured_oracle_origin()),
            ], limit=10, automatic=True)
        if lines:
            await server._run_cost_check(adapter, lines, batch, ACTOR)
    return work is not None


def integration_adapter():
    if sender_mode() == PERSONAL_MODE:
        origin = configured_oracle_origin()
        return PersonalOracleSender(origin) if origin else None
    if sender_mode() == "user_assertion":
        try:
            return OracleUserAssertionSender()
        except (OSError, KeyError, TypeError, ValueError, UnsupportedAlgorithm):
            return None
    if sender_mode() != "service":
        return None
    credentials = service_credentials()
    if credentials is None or not (os.environ.get("ORACLE_FUSION_BASE") or "").strip():
        return None
    username, password = credentials
    return server.get_adapter(user=username, password=password.reveal())


async def run_worker(*, managed=False, adapter=None):
    if not managed:
        if sender_mode() == PERSONAL_MODE:
            validate_config()
        await db.initialize()
    adapter = adapter if managed else integration_adapter()
    status = "starting"
    origin = configured_oracle_origin()

    async def publish_health():
        worker = tables.erp_auto_send_worker
        try:
            values = {"last_seen_at": utc_now(), "state": status, "auth_mode": sender_mode(),
                      "oracle_origin": origin}
            await db.execute(insert(worker).values(id=WORKER_ID, **values)
                .on_conflict_do_update(index_elements=[worker.c.id], set_=values))
        except Exception:
            log.exception("Could not record Oracle worker heartbeat")

    async def heartbeat_loop():
        while True:
            await publish_health()
            await asyncio.sleep(15)

    async def set_status(state):
        nonlocal status
        if state != status:
            status = state
            await publish_health()

    heartbeat = asyncio.create_task(heartbeat_loop())
    next_probe = 0.0
    next_cleanup = 0.0
    probe_state = "starting"
    loop = asyncio.get_running_loop()
    try:
        while True:
            advanced = False
            try:
                ZoneInfo("UTC")
                if loop.time() >= next_cleanup:
                    await prune_connections()
                    next_cleanup = loop.time() + 60
                if adapter is None:
                    await set_status(sender_setup_issue() or "invalid_oauth_setup")
                else:
                    if loop.time() >= next_probe:
                        try:
                            result = await asyncio.wait_for(adapter.test(), timeout=12)
                            probe_state = "ready" if result["ok"] else result.get("state", "oracle_unavailable")
                        except asyncio.TimeoutError:
                            probe_state = "oracle_unavailable"
                        next_probe = loop.time() + (180 if probe_state == "ready" else 30)
                    await set_status(probe_state)
                    if probe_state == "ready":
                        advanced = await tick(adapter)
            except ZoneInfoNotFoundError:
                await set_status("missing_time_zones")
            except Exception:
                await set_status("error")
                log.exception("Oracle scheduled delivery could not advance")
            # Drain due runs in sequence. Sleep when there is no batch ready to send.
            await asyncio.sleep(0 if advanced else 15)
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat
        if not managed:
            await db.close()


if __name__ == "__main__":
    asyncio.run(run_worker())
