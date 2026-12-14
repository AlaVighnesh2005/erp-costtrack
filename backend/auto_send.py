"""Per-project Oracle delivery permission and per-submitter local cutoffs."""

from datetime import date, datetime, time, timedelta, timezone
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, cast, false, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from backend.core import ACTIVE, IN_ENV, audit, db, new_id, require_role, service_credentials, tables
from backend.cost_delivery import claimable_cost_conditions
from backend.oracle_scheduled_auth import configured_oracle_origin, sender_mode
from backend.scheduled_credentials import (
    PERSONAL_MODE, connection_query, opted_in, revoke_connection, save_connection,
)

router = APIRouter(prefix="/api/erp/auto-send")
FINANCE = ("admin", "cost_controller")
WORKER_ID = "oracle-auto-send"
DEFAULTS = {"enabled": False, "send_time": "18:00", "time_zone": None}


class ProjectSchedule(BaseModel):
    enabled: bool
    time_zone: str = Field(min_length=1, max_length=100)
    send_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


class PersonalSchedule(ProjectSchedule):
    date_times: dict[date, str] = Field(default_factory=dict, max_length=100)
    include_existing: bool = False


class ProjectScheduleUpdate(ProjectSchedule):
    start_my_schedule: bool = False
    include_existing: bool = False
    resume_project: bool = False


def utc_now():
    return datetime.now(timezone.utc)


def cutoff_on(day, tz, send_time, date_times):
    """Advance through a clock gap. For a repeated time, take the first instant."""
    local = datetime.combine(day, time.fromisoformat(date_times.get(day.isoformat(), send_time)))
    while True:
        instants = [local.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc) for fold in (0, 1)]
        valid = [instant for instant in instants if instant.astimezone(tz).replace(tzinfo=None) == local]
        if valid:
            return min(valid)
        local += timedelta(minutes=1)


def next_cutoff(now, schedule):
    tz = ZoneInfo(schedule["time_zone"])
    day = now.astimezone(tz).date()
    times = schedule.get("date_times") or {}
    cutoff = cutoff_on(day, tz, schedule["send_time"], times)
    return cutoff if cutoff > now else cutoff_on(day + timedelta(days=1), tz, schedule["send_time"], times)


async def next_available_cutoff(now, schedule, preference_id):
    cutoff = next_cutoff(now, schedule)
    if not preference_id:
        return cutoff
    tz = ZoneInfo(schedule["time_zone"])
    day = cutoff.astimezone(tz).date()
    runs = tables.erp_auto_send_runs
    dates = {row["local_date"] for row in await db.all(select(runs.c.local_date).where(
        runs.c.preference_id == preference_id, runs.c.local_date >= day.isoformat()))}
    if day.isoformat() not in dates:
        return cutoff
    while day.isoformat() in dates:
        day += timedelta(days=1)
    return cutoff_on(day, tz, schedule["send_time"], schedule.get("date_times") or {})


def latest_cutoff(now, schedule):
    tz = ZoneInfo(schedule["time_zone"])
    day = now.astimezone(tz).date()
    times = schedule["date_times"]
    cutoff = cutoff_on(day, tz, schedule["send_time"], times)
    if cutoff > now:
        day -= timedelta(days=1)
        cutoff = cutoff_on(day, tz, schedule["send_time"], times)
    return day, cutoff


def validate_zone(name):
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise HTTPException(422, "Choose a supported time zone. Ask your administrator to check time zone data if the error persists.") from error


async def worker_state():
    if not (os.environ.get("ORACLE_FUSION_BASE") or "").strip():
        return "missing_oracle_url"
    if os.environ.get("ORACLE_AUTO_SEND_MODE", "").lower() != "external":
        if issue := sender_setup_issue():
            return issue
    worker = await db.one(select(tables.erp_auto_send_worker).where(tables.erp_auto_send_worker.c.id == WORKER_ID))
    if not worker or utc_now() - worker["last_seen_at"] > timedelta(seconds=90):
        return "offline"
    mode = sender_mode()
    if worker["auth_mode"] != mode:
        return "sender_mode_mismatch"
    if worker["state"] == "ready" and worker["oracle_origin"] != configured_oracle_origin():
        return "sender_tenant_mismatch"
    return worker["state"]


def sender_setup_issue():
    if not (os.environ.get("ORACLE_FUSION_BASE") or "").strip():
        return "missing_oracle_url"
    if sender_mode() in ("user_assertion", PERSONAL_MODE):
        if not configured_oracle_origin():
            return "missing_oracle_url"
        return None
    if sender_mode() != "service":
        return "invalid_oauth_setup"
    if service_credentials() is None:
        return "missing_integration_account"
    return None


async def project_record(number):
    from backend.entry_context import open_record

    project = await db.one(select(tables.projects).where(tables.projects.c.number == number))
    if not project or not (project.get("source") == "oracle" or project.get("erp_id")) or not open_record(project):
        raise HTTPException(404, "Choose an active Oracle project.")
    return project


def owner_scope(project, user_id):
    entry, cost = tables.transactions, tables.cost_transactions
    return (select(entry.c.id).where(entry.c.id == cost.c.transaction_id,
        entry.c.project_number == project, entry.c.submitted_by_id == user_id,
        entry.c.status == "approved", entry.c.sample.is_distinct_from(True)).exists())


async def scheduled_policy(project, *, lock=False):
    policy = tables.erp_auto_send_projects
    query = select(policy).where(policy.c.project_number == project)
    return await db.one(query.with_for_update() if lock else query)


@router.get("/projects/{project}")
async def get_project_schedule(project: str, member=Depends(require_role(*FINANCE))):
    await project_record(project)
    personal = await preference_view(project, member["user_id"])
    policy = ({"project_number": project, "enabled": personal["project_enabled"],
               "time_zone": personal["project_time_zone"], "send_time": personal["project_send_time"]}
              if "project_send_time" in personal else DEFAULTS)
    return {**policy, "worker_state": personal["worker_state"], "auth_mode": sender_mode(),
            "personal": personal, "work": await project_work(project, member["user_id"])}


async def project_work(project, user_id):
    entry, cost = tables.transactions, tables.cost_transactions
    origin = configured_oracle_origin()
    if sender_mode() == PERSONAL_MODE:
        destination = cost.c.oracle_target_origin == origin if origin else false()
    else:
        destination = destination_scope(origin)
    own = (entry.c.project_number == project, entry.c.submitted_by_id == user_id, entry.c.sample.is_distinct_from(True))
    queued = (entry.c.status == "approved", *claimable_cost_conditions(cost, "queued"))
    draft = select(func.json_build_object("id", entry.c.id, "type", entry.c.type, "weekly_entry_id", entry.c.weekly_entry_id)
        ).where(*own, entry.c.status.in_(("draft", "rejected"))).order_by(entry.c.date.desc(), entry.c.id
        ).limit(1).correlate(None).scalar_subquery()
    return await db.one(select(
        func.count(cost.c.id).filter(*queued, destination).label("queued"),
        func.count(cost.c.id).filter(*queued, destination.is_not(True)).label("needs_destination_review"),
        func.count(func.distinct(entry.c.id)).filter(entry.c.status.in_(
            ("pending_step1", "pending_step2", "pending_special"))).label("in_review"),
        func.count(cost.c.id).filter(cost.c.status == "error").label("needs_attention"),
        func.count(cost.c.id).filter(cost.c.status.in_(("sent", "imported"))).label("received"),
        draft.label("draft"),
    ).select_from(entry.outerjoin(cost, cost.c.transaction_id == entry.c.id)).where(*own))


@router.put("/projects/{project}")
async def put_project_schedule(project: str, body: ProjectScheduleUpdate, member=Depends(require_role(*FINANCE))):
    if body.enabled:
        validate_zone(body.time_zone)
    saved_project = await project_record(project)
    health = await worker_state()
    if body.enabled and health != "ready":
        guidance = {
            "missing_oracle_url": "Set the Oracle Fusion URL on the CostBridge server and restart the API.",
            "missing_integration_account": "Set the Oracle integration username and password on the CostBridge server, then restart the API.",
            "oracle_unavailable": "The sending account could not connect to Oracle. Check its access and refresh worker status.",
            "oauth_unavailable": "The worker could not reach Oracle's identity service. Check the configured address and try again.",
            "invalid_oauth_setup": "The worker needs the Oracle Fusion OAuth configuration.",
            "sender_mode_mismatch": "The API and the sending worker must use the same Oracle authentication mode.",
            "sender_tenant_mismatch": "The API and the sending worker must use the same Oracle Fusion URL.",
        }
        raise HTTPException(409, guidance.get(health, "Start the Oracle sending worker and refresh its status before enabling this project."))
    policy = tables.erp_auto_send_projects
    if body.start_my_schedule:
        if not body.enabled:
            raise HTTPException(422, "Choose a time and time zone to turn on automatic sending.")
        personal_body = PersonalSchedule(enabled=True, time_zone=body.time_zone, send_time=body.send_time,
                                         include_existing=body.include_existing)
        connection = await verify_schedule_access(saved_project, member)
        # A first-time opt-in creates project permission. An explicit project pause
        # still requires the separate project-wide action to resume other users.
        async with db.transaction(independent=True):
            inserted = await db.execute(insert(policy).values(project_number=project, enabled=True,
                time_zone=body.time_zone, send_time=body.send_time).on_conflict_do_nothing(
                    index_elements=[policy.c.project_number]))
            current = await scheduled_policy(project, lock=True)
            if not current["enabled"]:
                if not body.resume_project:
                    raise HTTPException(409, "Automatic sending is paused for this project. Choose to resume it before scheduling.")
                await db.execute(update(policy).where(policy.c.project_number == project).values(enabled=True))
                await update_project_preferences(project, enabled=True)
                await audit("oracle_send_schedule", project, "Project schedule resumed", member)
                current = {**current, "enabled": True}
            if inserted.rowcount:
                await audit("oracle_send_schedule", project, "Project schedule enabled", member,
                            body.model_dump(exclude={"start_my_schedule", "include_existing", "resume_project"}))
            await save_preference(project, personal_body, member, connection, preserve_exceptions=True)
        return {**current, "worker_state": health, "auth_mode": sender_mode(),
                "personal": await preference_view(project, member["user_id"]), "work": await project_work(project, member["user_id"])}
    async with db.transaction():
        current = await scheduled_policy(project, lock=True)
        values = body.model_dump(exclude={"start_my_schedule", "include_existing", "resume_project"})
        await db.execute(insert(policy).values(project_number=project, **values)
                         .on_conflict_do_update(index_elements=[policy.c.project_number], set_=values))
        if current and current["enabled"] != body.enabled:
            await update_project_preferences(project, enabled=body.enabled)
        await audit("oracle_send_schedule", project, "Project schedule enabled" if body.enabled else "Project schedule paused",
                    member, values)
    return {**values, "project_number": project, "worker_state": health, "auth_mode": sender_mode(),
            "personal": await preference_view(project, member["user_id"]), "work": await project_work(project, member["user_id"])}


async def update_project_preferences(project, *, enabled):
    pref = tables.erp_auto_send_preferences
    for row in await db.all(select(pref).where(pref.c.project_number == project, pref.c.enabled.is_(True))):
        await db.execute(update(pref).where(pref.c.id == row["id"]).values(
            revision=pref.c.revision + 1,
            next_run_at=await next_available_cutoff(utc_now(), row, row["id"]) if enabled else None))


async def preference_view(project, user_id):
    policy, pref, cost = tables.erp_auto_send_projects, tables.erp_auto_send_preferences, tables.cost_transactions
    row = await db.one(select(policy, pref.c.id, pref.c.enabled.label("personal_enabled"),
        pref.c.time_zone.label("personal_time_zone"), pref.c.send_time.label("personal_send_time"),
        pref.c.date_times, pref.c.next_run_at, pref.c.oracle_user, pref.c.oracle_origin, pref.c.auth_mode).outerjoin(pref, (pref.c.project_number == policy.c.project_number)
        & (pref.c.user_id == user_id)).where(policy.c.project_number == project))
    mode, origin = sender_mode(), configured_oracle_origin()
    identity_changed = bool(row and row["personal_enabled"] and (
        row["auth_mode"] != mode
        or bool(row["oracle_origin"] and row["oracle_origin"] != origin)))
    connection_state = {}
    if row and row["personal_enabled"] and mode == PERSONAL_MODE and not identity_changed:
        connection = await db.one(connection_query(user_id, row["oracle_user"], origin)
                                  .with_only_columns(tables.erp_auto_send_connections.c.expires_at))
        connection_state = {"connection_expires_at": connection["expires_at"] if connection else None,
                            "connection_needed": not connection}
    queued = held = 0
    if not row or not row["personal_enabled"] or identity_changed:
        statement = select(func.count().label("total"))
        if origin:
            statement = statement.add_columns(func.count().filter(cost.c.oracle_target_origin == origin).label("matching"))
        counts = await db.one(statement.select_from(cost).where(*claimable_cost_conditions(cost, "queued"),
                                                                owner_scope(project, user_id)))
        queued = counts.get("matching", 0)
        held = counts["total"] - queued
    backlog = {"queued_before_enablement": queued, "queued_for_review": held}
    health = await worker_state()
    if not row:
        return {"project_enabled": False, "worker_state": health, "auth_mode": mode, **backlog}
    return {"project_enabled": row["enabled"], "project_time_zone": row["time_zone"],
            "project_send_time": row["send_time"], "enabled": bool(row["personal_enabled"]),
            "time_zone": row["personal_time_zone"] or row["time_zone"],
            "send_time": row["personal_send_time"] or row["send_time"], "date_times": row["date_times"] or {},
            "next_run_at": row["next_run_at"] if row["enabled"] and not identity_changed
                and not connection_state.get("connection_needed") else None,
            "identity_changed": identity_changed, "auth_mode": mode,
            **backlog, **connection_state, "worker_state": health}


async def verify_schedule_access(project, member):
    from backend.entry_context import _verified_project, adapter_for, oracle_session, public_failure

    if member.get("_oidc_issuer"):
        raise HTTPException(409, "This Oracle sign-in covers your current session. Automatic sending needs a separately configured sending connection.")
    personal = member.get("auth") == "oracle"
    mode = sender_mode()
    origin = configured_oracle_origin()
    if (mode in ("user_assertion", PERSONAL_MODE) or personal) and not (
        personal and member.get("oracle_user") and member.get("_oracle_secret")
    ):
        raise HTTPException(409, "Sign in again with your Oracle account before enabling automatic sending.")
    if mode == PERSONAL_MODE and (not origin or member.get("_oracle_origin") != origin):
        raise HTTPException(409, "Sign in again to connect automatic sending to this Oracle instance.")
    try:
        adapter = adapter_for(member)
        async with oracle_session(adapter):
            await _verified_project(adapter, project)
    except Exception as error:
        raise public_failure(error) from error
    identity = {"oracle_user": None, "oracle_origin": origin}
    if mode in ("user_assertion", PERSONAL_MODE):
        if not origin:
            raise HTTPException(409, "The sending worker needs an HTTPS Oracle Fusion URL.")
        username = member["oracle_user"].strip()
        identity = {"oracle_user": username, "oracle_origin": origin}
    return identity


async def save_preference(project, body, member, identity, *, preserve_exceptions=False):
    pref = tables.erp_auto_send_preferences
    user_id = member["user_id"]
    mode = sender_mode()
    if mode == PERSONAL_MODE:
        users = tables.users
        owner = await db.one(select(users.c.user_id).where(users.c.user_id == user_id,
                             users.c.role.in_(ACTIVE), *IN_ENV).with_for_update())
        if not owner:
            raise HTTPException(403, "Your CostBridge access changed. Sign in again to continue.")
    current = await db.one(select(pref).where(pref.c.project_number == project, pref.c.user_id == user_id)
                           .with_for_update())
    values = body.model_dump(mode="json", exclude={"include_existing"})
    if current and preserve_exceptions:
        values["date_times"] = current["date_times"]
    if identity is not None:
        values.update(identity)
        values["auth_mode"] = mode
    if mode == PERSONAL_MODE and body.enabled:
        await save_connection(user_id, identity["oracle_user"], identity["oracle_origin"],
                              member["_oracle_secret"].reveal(), utc_now())
    same_username = current and identity and (
        (current["oracle_user"] or "").casefold() == (identity["oracle_user"] or "").casefold()
        if mode == PERSONAL_MODE else current["oracle_user"] == identity["oracle_user"])
    same_identity = identity is None or (current and same_username
        and current["auth_mode"] == mode
        and (current["oracle_origin"] == identity["oracle_origin"] or
             not current["oracle_origin"] and not current["oracle_user"]))
    continuing = bool(current and current["enabled"] and same_identity)
    if body.enabled:
        values["include_existing"] = current["include_existing"] if continuing else bool(
            body.include_existing and identity and identity["oracle_origin"])
    if current is not None:
        changes = {key: value for key, value in values.items() if current[key] != value}
        if not changes:
            return
        if continuing and changes.keys() == {"oracle_origin"}:
            # Recording the service destination on an existing schedule keeps its due run valid.
            await db.execute(update(pref).where(pref.c.id == current["id"]).values(**changes))
            return
    now = utc_now()
    since = current["queue_since"] if continuing else now
    values.update(queue_since=since, revision=(current["revision"] + 1) if current else 1,
                  next_run_at=await next_available_cutoff(now, values, current["id"] if current else None) if body.enabled else None)
    await db.execute(insert(pref).values(id=new_id(), project_number=project, user_id=user_id, **values)
                     .on_conflict_do_update(index_elements=[pref.c.project_number, pref.c.user_id], set_=values))
    if mode == PERSONAL_MODE and not body.enabled and current and not await db.scalar(
        select(opted_in(user_id, current["oracle_user"], current["oracle_origin"]))):
        await revoke_connection(user_id)
    audit_details = {**body.model_dump(mode="json"), "date_times": values["date_times"]}
    if body.enabled:
        audit_details["access_checked_as"] = "oracle_account" if member.get("auth") == "oracle" else "integration_account"
        audit_details["sender_mode"] = sender_mode()
    await audit("oracle_send_schedule", project, "Personal schedule saved", member, audit_details)


@router.get("/preferences/{project}")
async def get_personal_schedule(project: str, member=Depends(require_role(*ACTIVE))):
    return await preference_view(project, member["user_id"])


@router.put("/preferences/{project}")
async def put_personal_schedule(project: str, body: PersonalSchedule, member=Depends(require_role(*ACTIVE))):
    if body.enabled:
        validate_zone(body.time_zone)
    for value in body.date_times.values():
        try:
            if time.fromisoformat(value).isoformat(timespec="minutes") != value:
                raise ValueError
        except ValueError as error:
            raise HTTPException(422, "Use an hours and minutes value for each date exception.") from error
    saved_project = await project_record(project)
    if body.enabled and sender_mode() == PERSONAL_MODE and await worker_state() != "ready":
        raise HTTPException(409, "Automatic sending is temporarily offline. Refresh the schedule and try again.")
    identity = await verify_schedule_access(saved_project, member) if body.enabled else None
    async with db.transaction(independent=True):
        policy = await scheduled_policy(project, lock=True)
        if not policy or body.enabled and not policy["enabled"]:
            raise HTTPException(409, "Automatic sending is paused for this project.")
        user_id = member["user_id"]
        await save_preference(project, body, member, identity)
    return await preference_view(project, user_id)


def owner_is_active(pref):
    users = tables.users
    return select(users.c.user_id).where(users.c.user_id == pref.c.user_id,
        users.c.role.in_(ACTIVE), *IN_ENV).exists()


def destination_scope(origin):
    destination = tables.cost_transactions.c.oracle_target_origin
    return or_(destination.is_(None), destination == origin) if origin else destination.is_(None)


def run_scope(run, pref):
    cost, entry = tables.cost_transactions, tables.transactions
    queued_at = cast(cost.c.created_at, DateTime(timezone=True))
    conditions = [owner_scope(pref["project_number"], pref["user_id"]), queued_at <= run["cutoff_at"],
                  select(entry.c.id).where(entry.c.id == cost.c.transaction_id, entry.c.date <= run["local_date"]).exists()]
    origin = pref["oracle_origin"] or configured_oracle_origin()
    conditions.append(cost.c.oracle_target_origin == origin if pref["auth_mode"] == PERSONAL_MODE else destination_scope(origin))
    if pref["queue_since"] is not None:
        since = queued_at >= pref["queue_since"]
        if pref["include_existing"] and origin:
            since = or_(since, cost.c.oracle_target_origin == origin)
        conditions.append(since)
    return conditions
