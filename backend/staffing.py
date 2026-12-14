"""Find existing Oracle workers and manage their project-team assignments."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StringConstraints, model_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from backend import entry_context as ec
from backend.core import audit, db, new_id, now_iso, require_role, tables
from backend.erp import _iso_date, _oracle_bool, _positive_oracle_id
from backend.oracle_data import OracleDataConflict, unique_records
from backend.oracle_reconcile import oq

router = APIRouter(prefix="/api/staffing")
ASSIGNERS = ("admin", "project_manager")
IMPORTERS = (*ASSIGNERS, "master_data_admin")
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
WORKER_FIELDS = "PersonId,PersonNumber,DisplayName"
WORK_DETAILS = ("workRelationships:WorkerType;workRelationships.assignments:"
                "AssignmentStatusType,AssignmentStatusTypeCode,EffectiveStartDate,EffectiveEndDate")
TEAM_FIELDS = "TeamMemberId,PersonId,ProjectRole,StartDate,FinishDate,TrackTimeFlag"
PAGE_SIZE = 25
attempts = tables.oracle_team_assignment_attempts
PREPARATION_LEASE = timedelta(minutes=2)
SEND_TIMEOUT_SECONDS = 60


class WorkerIn(BaseModel):
    employee_number: Identifier
    person_id: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]


class AssignmentRange(BaseModel):
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_range(self):
        if self.end_date < self.start_date:
            raise ValueError("End date must be on or after start date")
        return self


class AssignmentIn(WorkerIn, AssignmentRange):
    project_number: Identifier
    project_role: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class ResolveAssignmentIn(AssignmentIn):
    attempt_id: UUID
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@asynccontextmanager
async def oracle_staffing(member):
    user = (member.get("oracle_user") or "").strip()
    secret = member.get("_oracle_secret")
    if member.get("auth") != "oracle" or not user or not (member.get("_oidc_issuer") or (secret and secret.reveal())):
        raise HTTPException(403, "Sign in with your own Oracle account to use employee staffing.")
    adapter = ec.adapter_for(member, credentials=(user, secret.reveal()) if secret else None)
    try:
        async with ec.oracle_session(adapter):
            yield adapter
    except OracleDataConflict as error:
        raise HTTPException(409, str(error)) from error
    except httpx.HTTPStatusError as error:
        if error.response.status_code in (401, 403):
            raise HTTPException(403, "Your Oracle account could not access this staffing information. Check your Oracle sign-in and permissions.") from error
        raise HTTPException(502, "Oracle could not read the requested staffing information. Try again shortly.") from error
    except (httpx.RequestError, RuntimeError, ValueError) as error:
        raise HTTPException(502, "Oracle staffing information is temporarily unavailable. Try again shortly.") from error


def worker_record(row):
    number = str(row.get("PersonNumber") or "").strip()
    identity = _positive_oracle_id(row.get("PersonId"))
    if not number or not identity or int(identity) > 2**63 - 1:
        raise OracleDataConflict("Oracle returned a worker without a usable employee identity.")
    return {"number": number, "person_id": int(identity), "name": str(row.get("DisplayName") or number),
            "source": "oracle", "status": "Active"}


def worker_view(worker):
    return {"number": worker["number"], "name": worker["name"], "person_id": str(worker["person_id"]),
            "source": "oracle", "status": worker["status"]}


@router.get("/workers")
async def search_workers(q: Identifier, exact: bool = False, offset: int = Query(0, ge=0),
                         effective_date: date | None = None, member: dict = Depends(require_role(*IMPORTERS))):
    if not exact and (member["role"] not in ASSIGNERS or not any(character.isalnum() for character in q)):
        raise HTTPException(400, "Enter an exact Oracle employee number or search by a name or number in Planning.")
    if not q.isprintable():
        raise HTTPException(400, "Enter a valid Oracle employee name or number.")
    if exact:
        condition = f"PersonNumber='{oq(q)}'"
    else:
        term = oq(q.upper())
        condition = f"UPPER(DisplayName) LIKE '%{term}%' OR UPPER(PersonNumber) LIKE '%{term}%'"
    params = {"q": condition, "fields": WORKER_FIELDS, "orderBy": "PersonNumber,PersonId"}
    if effective_date:
        params["effectiveDate"] = effective_date.isoformat()
    async with oracle_staffing(member) as adapter:
        rows, more = await adapter.worker_search_page(params, offset, PAGE_SIZE)
        workers = unique_records([worker_record(row) for row in rows
            if not exact or str(row.get("PersonNumber")) == q], ["number"], "person_id")
        return {"workers": [worker_view(worker) for worker in workers],
                "next_offset": offset + len(rows) if more and rows else None}


def child_rows(row, key):
    records = row.get(key) or []
    return records.get("items", []) if isinstance(records, dict) else records


async def worker_at(adapter, worker, effective_date=None, *, require_active=True):
    params = {"q": f"PersonNumber='{oq(worker.employee_number)}'", "fields": f"{WORKER_FIELDS};{WORK_DETAILS}"}
    if effective_date:
        params["effectiveDate"] = effective_date.isoformat()
    rows = await adapter._get_all("hcmRestApi", "workers", params, cap=10)
    matching = [row for row in rows if str(row.get("PersonNumber")) == worker.employee_number]
    verified = unique_records([worker_record(row) for row in matching], ["number"], "person_id")
    if len(verified) != 1 or str(verified[0]["person_id"]) != worker.person_id:
        raise HTTPException(409, "Oracle could not verify this employee for the selected date. Search again and choose the correct worker.")
    active = [assignment for row in matching for relationship in child_rows(row, "workRelationships")
              if relationship.get("WorkerType") in ("E", "C") for assignment in child_rows(relationship, "assignments")
              if assignment.get("AssignmentStatusType") == "ACTIVE" or assignment.get("AssignmentStatusTypeCode") == "ACTIVE_PROCESS"]
    if effective_date:
        day = effective_date.isoformat()
        active = [assignment for assignment in active if ec.in_window({
            "start_date": _iso_date(assignment.get("EffectiveStartDate")),
            "end_date": _iso_date(assignment.get("EffectiveEndDate")),
        }, day)]
    if require_active and not active:
        when = f" on {effective_date.isoformat()}" if effective_date else " today"
        raise HTTPException(409, f"Oracle shows no active worker assignment{when}. Check the worker or the assignment dates.")
    return verified[0], active


async def verified_worker(adapter, worker, effective_date=None, *, require_active=True):
    record, _ = await worker_at(adapter, worker, effective_date, require_active=require_active)
    return record


async def verify_assignment_dates(adapter, body):
    day = body.start_date
    while True:
        worker, active = await worker_at(adapter, body, day)
        # Use continuous coverage when provided. A successful point-in-time
        # lookup without interval data only establishes this particular date.
        end = max((_iso_date(row.get("EffectiveEndDate")) or day.isoformat()
                   for row in active if _iso_date(row.get("EffectiveStartDate"))), default=day.isoformat())
        through = date.fromisoformat(end)
        if through >= body.end_date:
            return worker
        day = through + timedelta(days=1)


async def require_active_workers(adapter, workers, day):
    limit = asyncio.Semaphore(4)

    async def check(worker):
        async with limit:
            return await verified_worker(adapter, WorkerIn(employee_number=worker["number"], person_id=str(worker["person_id"])), day)

    await ec._gather_reads(*(check(worker) for worker in workers))


async def stored_worker(worker):
    employee = tables.employees
    rows = await db.all(select(employee.c.number, employee.c.person_id, employee.c.source).where(or_(
        employee.c.number == worker["number"], employee.c.person_id == worker["person_id"])))
    if any(row["number"] != worker["number"] or row["source"] != "oracle"
           or row["person_id"] not in (None, worker["person_id"]) for row in rows):
        raise OracleDataConflict("This worker conflicts with a saved employee identity. Ask the Master Data administrator to reconcile the records.")
    return bool(rows)


async def save_worker(worker):
    employee = tables.employees
    statement = insert(employee).values(id=new_id(), synced_at=now_iso(), **worker)
    row = (await db.execute(statement.on_conflict_do_update(index_elements=[employee.c.number],
        set_={key: statement.excluded[key] for key in ("name", "person_id", "status", "synced_at")},
        where=(employee.c.source == "oracle") & or_(employee.c.person_id.is_(None), employee.c.person_id == worker["person_id"]),
    ).returning(employee.c.id))).scalar_one_or_none()
    if row is None:
        raise OracleDataConflict("This employee number is already used by a different local or Oracle record. Ask the Master Data administrator to reconcile it.")
    return row


@router.post("/workers")
async def import_worker(body: WorkerIn, member: dict = Depends(require_role(*IMPORTERS))):
    async with oracle_staffing(member) as adapter:
        worker = await verified_worker(adapter, body)
        async with db.transaction():
            existing = await stored_worker(worker)
            employee_id = await save_worker(worker)
            await audit("employees", employee_id, "Oracle worker verified", member, {"employee_number": worker["number"]})
    return {"status": "already_saved" if existing else "saved", "worker": worker_view(worker)}


async def verified_project(adapter, project_number, dates=None):
    project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
    if not project or not (project.get("erp_id") or project.get("source") == "oracle"):
        raise HTTPException(404, "Select an Oracle project in Planning before assigning an employee.")
    project = await ec._verified_project(adapter, project)
    if not _positive_oracle_id(project.get("erp_id")):
        raise OracleDataConflict("Oracle did not supply a valid project identity. Refresh the project in Master Data.")
    if dates and (not ec.open_record(project) or not all(ec.in_window(project, day.isoformat()) for day in (dates.start_date, dates.end_date))):
        raise HTTPException(409, "Choose assignment dates within the Oracle project's active dates.")
    return project


async def project_roles(adapter, dates):
    # Project roles can grant privileges. Offer only roles Oracle maps to its regular team member role.
    rows = await adapter._get_all("fscmRestApi", "projectRolesLOV", {
        "q": "RoleName='Project Team Member'", "fields": "ProjectRoleName,RoleName,StartDateActive,EndDateActive"}, cap=500)
    start, end = dates.start_date.isoformat(), dates.end_date.isoformat()
    return sorted({row["ProjectRoleName"] for row in rows
        if row.get("RoleName") == "Project Team Member" and row.get("ProjectRoleName")
        and (not row.get("StartDateActive") or (_iso_date(row["StartDateActive"]) or "9999-12-31") <= start)
        and (not row.get("EndDateActive") or (_iso_date(row["EndDateActive"]) or "0001-01-01") >= end)})


@router.get("/project-roles")
async def available_roles(project_number: Identifier, start_date: date, end_date: date,
                          member: dict = Depends(require_role(*ASSIGNERS))):
    if end_date < start_date:
        raise HTTPException(400, "End date must be on or after start date.")
    dates = AssignmentRange(start_date=start_date, end_date=end_date)
    async with oracle_staffing(member) as adapter:
        _, roles = await ec._gather_reads(verified_project(adapter, project_number, dates), project_roles(adapter, dates))
    return {"roles": roles}


async def worker_team(adapter, project, worker):
    rows = await adapter._get_all("fscmRestApi", f"projects/{project['erp_id']}/child/ProjectTeamMembers", {
        "q": f"PersonId={worker['person_id']}", "fields": TEAM_FIELDS, "orderBy": "TeamMemberId"}, cap=1000)
    memberships = []
    for row in rows:
        if _positive_oracle_id(row.get("PersonId")) != str(worker["person_id"]):
            continue
        team_id = _positive_oracle_id(row.get("TeamMemberId"))
        start, end = _iso_date(row.get("StartDate")), _iso_date(row.get("FinishDate"))
        if not team_id or (row.get("StartDate") and not start) or (row.get("FinishDate") and not end) or (start and end and end < start):
            raise OracleDataConflict("Oracle returned an incomplete assignment. Ask the Oracle project owner to review the team before trying again.")
        memberships.append({"project_number": project["number"], "employee_number": worker["number"],
            "person_id": worker["person_id"], "team_member_id": int(team_id), "project_role": row.get("ProjectRole"),
            "start_date": start, "end_date": end, "track_time": _oracle_bool(row.get("TrackTimeFlag"))})
    return unique_records(memberships, ["project_number", "team_member_id"], "person_id")


def covering(memberships, start, end):
    return next((row for row in memberships if ec.in_window(row, start) and ec.in_window(row, end)), None)


def confirmed(memberships, request, reference=None):
    return next((row for row in memberships if (not reference or str(row["team_member_id"]) == reference)
        and all(row[key] == request[key] for key in ("project_role", "start_date", "end_date"))), None)


def pending_confirmation(attempt=None, *, message=None):
    detail = {"code": "assignment_unconfirmed", "message": message or
        "Oracle has not confirmed this assignment. Use Check Oracle to look again. If it stays unconfirmed, ask the Oracle project owner to review it."}
    if attempt:
        detail["attempt_id"] = attempt["id"]
        detail["can_resolve"] = bool(attempt["reviewable"] and not attempt.get("oracle_reference"))
        detail["start_date"] = attempt["start_date"]
        detail["end_date"] = attempt["end_date"]
        detail["project_role"] = attempt["project_role"]
    return HTTPException(409, detail)


def attempt_scope(project_number, person_id):
    return (attempts.c.project_number == project_number, attempts.c.person_id == person_id)


async def pending_attempt(project_number, person_id):
    expired = attempts.c.lease_until <= func.clock_timestamp()
    return await db.one(select(attempts,
        (expired & attempts.c.dispatched_at.is_(None)).label("expired_before_send"),
        attempts.c.settled_at.is_not(None).label("reviewable"),
    ).where(*attempt_scope(project_number, person_id)))


async def release_unsent(*conditions):
    result = await db.execute(delete(attempts).where(*conditions, attempts.c.dispatched_at.is_(None),
        attempts.c.lease_until <= func.clock_timestamp()).returning(attempts.c.id))
    return result.scalar_one_or_none()


def retry_available(message="The previous attempt expired before sending. You can retry the assignment."):
    return HTTPException(409, {"code": "assignment_retry_available", "message": message})


async def finish_confirmation(project, worker, membership, member, status, attempt=None, *, read_revision=None):
    async with db.transaction():
        await ec.advance_roster(project["number"], read_revision if read_revision is not None else await ec.start_roster_read())
        saved = await db.one(select(tables.projects.c.erp_id).where(tables.projects.c.number == project["number"]))
        if not saved or saved.get("erp_id") not in (None, int(project["erp_id"])):
            raise OracleDataConflict("The saved project changed during assignment. Refresh the project before checking Oracle again.")
        await stored_worker(worker)
        await save_worker(worker)
        team = tables.project_team_members
        statement = insert(team).values(id=new_id(), source="oracle", synced_at=now_iso(), **membership)
        saved_id = (await db.execute(statement.on_conflict_do_update(
            index_elements=[team.c.project_number, team.c.team_member_id],
            set_={column: statement.excluded[column] for column in (
                "employee_number", "project_role", "start_date", "end_date", "track_time", "source", "synced_at")},
            where=(team.c.person_id == worker["person_id"]) & or_(team.c.source == "oracle", team.c.source.is_(None)),
        ).returning(team.c.id))).scalar_one_or_none()
        if saved_id is None:
            raise OracleDataConflict("The Oracle reference conflicts with a saved assignment. Ask the project administrator to reconcile it.")
        reference = str(membership["team_member_id"])
        await audit("project_team_members", reference, f"Oracle assignment {status}", member,
                    {"project_number": project["number"], "employee_number": worker["number"],
                     "start_date": membership["start_date"], "end_date": membership["end_date"]})
        if attempt:
            await db.execute(delete(attempts).where(attempts.c.id == attempt["id"]))
    ec.invalidate_project_reads(project["number"], "labor")
    return {"status": status, "worker": worker_view(worker),
            "assignment": {**membership, "person_id": str(worker["person_id"]), "team_member_id": reference, "source": "oracle"}}


async def save_confirmation(project, worker, match, member, status, attempt, read_revision):
    try:
        return await finish_confirmation(project, worker, match, member, status, attempt, read_revision=read_revision)
    except OracleDataConflict as error:
        raise pending_confirmation(message=f"Oracle verified the assignment. {error} Use Check Oracle again.") from error
    except (SQLAlchemyError, RuntimeError) as error:
        raise pending_confirmation(message="Oracle verified the assignment. CostBridge could not save it. Use Check Oracle to finish saving.") from error


def matching_attempt(memberships, attempt):
    reference = attempt.get("oracle_reference")
    if reference:
        return next((row for row in memberships if row["team_member_id"] == reference), None)
    return confirmed(memberships, attempt)


async def check_confirmation(adapter, project, worker, request, member, previous):
    if previous and previous["expired_before_send"] and await release_unsent(attempts.c.id == previous["id"]):
        raise retry_available()
    read_revision = await ec.start_roster_read()
    memberships = await worker_team(adapter, project, worker)
    match = matching_attempt(memberships, previous) if previous else covering(memberships, request["start_date"], request["end_date"])
    if not match:
        if previous:
            raise pending_confirmation(previous)
        raise HTTPException(404, {"code": "assignment_not_found", "message": "Oracle did not show an assignment covering these dates."})
    status = "confirmed" if previous else "already_assigned"
    if not covering([match], request["start_date"], request["end_date"]):
        status = "previous_assignment"
    return await save_confirmation(project, worker, match, member, status, previous, read_revision)


def membership_overlaps(row, start, end):
    return (not row["end_date"] or start <= row["end_date"]) and (not row["start_date"] or end >= row["start_date"])


async def create_assignment(adapter, project, worker, request, dates, member):
    # Commit the reservation before dispatch. Any timeout or process exit then leaves an intent to
    # check in Oracle, and another CostBridge worker cannot send a second create for this person.
    attempt = {"id": new_id(), **request, "employee_number": worker["number"], "oracle_project_id": int(project["erp_id"]),
               "created_by_id": member["user_id"]}
    scope = attempt_scope(request["project_number"], request["person_id"])
    async with db.transaction():
        await stored_worker(worker)
        await release_unsent(*scope)
        claim = insert(attempts).values(**attempt, created_at=func.clock_timestamp(),
            lease_until=func.clock_timestamp() + PREPARATION_LEASE).on_conflict_do_nothing(index_elements=["project_number", "person_id"])
        owns_attempt = (await db.execute(claim.returning(attempts.c.id))).scalar_one_or_none() is not None
        previous = None if owns_attempt else await pending_attempt(request["project_number"], request["person_id"])
    if not owns_attempt:
        return await check_confirmation(adapter, project, worker, request, member, previous)

    async def clear_attempt():
        await db.execute(delete(attempts).where(attempts.c.id == attempt["id"]))

    try:
        read_revision = await ec.start_roster_read()
        memberships = await worker_team(adapter, project, worker)
        start, end = request["start_date"], request["end_date"]
        existing = covering(memberships, start, end)
        if existing:
            return await save_confirmation(project, worker, existing, member, "already_assigned", attempt, read_revision)
        if any(membership_overlaps(row, start, end) for row in memberships):
            raise HTTPException(409, "This worker already has an overlapping assignment. Choose different dates or ask the Oracle project owner to adjust the existing assignment.")
        team = tables.project_team_members
        if await db.one(select(team.c.team_member_id).where(team.c.project_number == project["number"], team.c.person_id == worker["person_id"],
            or_(team.c.end_date.is_(None), team.c.end_date >= start), or_(team.c.start_date.is_(None), team.c.start_date <= end))):
            raise HTTPException(409, "CostBridge already has a team assignment for these dates. Refresh the project team and review the assignment in Oracle before trying again.")
        if request["project_role"] not in await project_roles(adapter, dates):
            raise HTTPException(409, "Choose an Oracle team member role available for these dates.")
    except (Exception, asyncio.CancelledError):
        await clear_attempt()
        raise

    payload = {"PersonId": worker["person_id"], "ProjectRole": request["project_role"], "StartDate": start, "FinishDate": end}
    dispatched = await db.execute(update(attempts).where(attempts.c.id == attempt["id"], attempts.c.dispatched_at.is_(None),
        attempts.c.lease_until > func.clock_timestamp()).values(dispatched_at=func.clock_timestamp(),
        lease_until=func.clock_timestamp() + timedelta(seconds=SEND_TIMEOUT_SECONDS + 30)).returning(attempts.c.id))
    if dispatched.scalar_one_or_none() is None:
        raise retry_available()

    async def settle(reference=None):
        try:
            await db.execute(update(attempts).where(attempts.c.id == attempt["id"])
                .values(settled_at=func.clock_timestamp(), oracle_reference=int(reference) if reference else None))
        except SQLAlchemyError as error:
            raise pending_confirmation() from error

    try:
        reference = await asyncio.wait_for(adapter.create_project_team_member(project["erp_id"], payload),
                                           timeout=SEND_TIMEOUT_SECONDS)
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        if code in (400, 401, 403, 404, 405, 422):
            await clear_attempt()
            if code in (401, 403):
                raise HTTPException(403, "Your Oracle account cannot add team members to this project. Ask the Oracle project owner to check your access.") from error
            raise HTTPException(409, "Oracle declined the assignment. Check the worker's project resource setup, role and dates with the Oracle project owner.") from error
        await settle()
        raise pending_confirmation() from error
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
        await clear_attempt()
        raise retry_available("CostBridge could not connect to Oracle to send the assignment. You can retry shortly.") from error
    except (httpx.RequestError, ValueError, asyncio.TimeoutError) as error:
        await settle()
        raise pending_confirmation() from error

    await settle(reference)
    try:
        read_revision = await ec.start_roster_read()
        match = confirmed(await worker_team(adapter, project, worker), request, reference)
    except (httpx.HTTPError, RuntimeError, ValueError) as error:
        raise pending_confirmation() from error
    if not match:
        raise pending_confirmation()
    return await save_confirmation(project, worker, match, member, "assigned", attempt, read_revision)


async def verify_attempt_identity(adapter, body, previous):
    effective_date = date.fromisoformat(previous["start_date"]) if previous else body.start_date
    project, worker = await ec._gather_reads(verified_project(adapter, body.project_number),
        verified_worker(adapter, body, effective_date, require_active=False))
    if previous and (previous.get("employee_number") not in (None, worker["number"]) or
                     previous.get("oracle_project_id") not in (None, int(project["erp_id"]))):
        raise HTTPException(409, "The Oracle identity changed. Ask the project administrator to review the pending assignment.")
    return project, worker


async def assignment_request(body, member, check_only):
    async with oracle_staffing(member) as adapter:
        previous = await pending_attempt(body.project_number, int(body.person_id)) if int(body.person_id) < 2**63 else None
        checking = check_only or (previous is not None and not previous["expired_before_send"])
        if checking:
            project, worker = await verify_attempt_identity(adapter, body, previous)
        else:
            project, worker = await ec._gather_reads(verified_project(adapter, body.project_number, body), verify_assignment_dates(adapter, body))
        request = {"project_number": project["number"], "person_id": worker["person_id"], "project_role": body.project_role,
                   "start_date": body.start_date.isoformat(), "end_date": body.end_date.isoformat()}
        if checking:
            return await check_confirmation(adapter, project, worker, request, member, previous)
        return await create_assignment(adapter, project, worker, request, body, member)


@router.post("/assignments")
async def assign_worker(body: AssignmentIn, member: dict = Depends(require_role(*ASSIGNERS))):
    return await assignment_request(body, member, check_only=False)


@router.get("/assignments/pending")
async def resume_assignments(project_number: Identifier, member: dict = Depends(require_role(*ASSIGNERS))):
    async with oracle_staffing(member) as adapter:
        worker = tables.employees
        rows = await db.all(select(attempts.c.id, attempts.c.employee_number, attempts.c.person_id,
            attempts.c.start_date, attempts.c.end_date, attempts.c.project_role, attempts.c.oracle_project_id, worker.c.name)
            .outerjoin(worker, (worker.c.number == attempts.c.employee_number) & (worker.c.person_id == attempts.c.person_id))
            .where(attempts.c.project_number == project_number, attempts.c.created_by_id == member["user_id"],
                   attempts.c.employee_number.is_not(None))
            .order_by(attempts.c.created_at.desc(), attempts.c.id).limit(100))
        if not rows:
            return []
        project = await verified_project(adapter, project_number)
    return [{**{key: value for key, value in row.items() if key != "oracle_project_id"}, "person_id": str(row["person_id"])}
            for row in rows if row["oracle_project_id"] == project["erp_id"]]


@router.post("/assignments/check")
async def check_assignment(body: AssignmentIn, member: dict = Depends(require_role(*ASSIGNERS))):
    return await assignment_request(body, member, check_only=True)


@router.post("/assignments/resolve")
async def resolve_assignment(body: ResolveAssignmentIn, member: dict = Depends(require_role("admin"))):
    async with oracle_staffing(member) as adapter:
        previous = await pending_attempt(body.project_number, int(body.person_id)) if int(body.person_id) < 2**63 else None
        if not previous or previous["id"] != str(body.attempt_id):
            raise HTTPException(409, "The pending attempt changed. Use Check Oracle again.")
        project, worker = await verify_attempt_identity(adapter, body, previous)
        if not previous["reviewable"] or previous.get("oracle_reference"):
            raise pending_confirmation(previous)
        read_revision = await ec.start_roster_read()
        members = await worker_team(adapter, project, worker)
        match = matching_attempt(members, previous)
        if match:
            status = "confirmed" if covering([match], body.start_date.isoformat(), body.end_date.isoformat()) else "previous_assignment"
            return await save_confirmation(project, worker, match, member, status, previous, read_revision)
        if any(membership_overlaps(row, previous["start_date"], previous["end_date"]) for row in members):
            raise HTTPException(409, "Oracle shows an overlapping assignment. Review the project team before closing the attempt.")
        async with db.transaction():
            result = await db.execute(delete(attempts).where(attempts.c.id == previous["id"], attempts.c.oracle_reference.is_(None),
                attempts.c.settled_at.is_not(None))
                .returning(attempts.c.id))
            retired = result.scalar_one_or_none()
            if not retired:
                raise HTTPException(409, "The pending attempt changed. Use Check Oracle again.")
            await audit("project_team_members", retired, "unconfirmed Oracle assignment closed", member,
                {"project_number": project["number"], "employee_number": worker["number"], "evidence": body.evidence})
        return {"status": "retry_available", "message": "The pending attempt is closed. You can retry the assignment."}
