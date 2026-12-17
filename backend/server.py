from sqlalchemy import select, insert, update, delete, func, and_, or_, literal, null, Text
from sqlalchemy.dialects.postgresql import insert as pg_insert, JSONB, aggregate_order_by
from sqlalchemy.exc import IntegrityError
import base64
import json
import logging
import os
import time
import httpx
import asyncio
from datetime import date, datetime, timedelta, timezone
from contextlib import AsyncExitStack, suppress
from hashlib import sha256

from typing import Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, model_validator
from uuid import UUID
from backend.oracle_reconcile import oq
from backend.nonlabor import LABOR_ENTRIES, mapped_nonlabor
from backend.cost_queries import (
    APPROVED_STATES, active_conditions, dashboard_entries_query, dashboard_snapshot_query,
    material_plan_units, material_plan_usage, material_plans_for_date,
    material_usage_query, number, special_approval_flag,
)
from backend.cost_delivery import (
    attach_delivery, claimable_cost_conditions, cost_has_reference, delivery_state, mark_imported_transaction,
    result_updates, saved_references,
)
from backend.delivery_jobs import keep_batch_alive, new_claim, owns_batch, recover_expired_batches, recover_push_lines
from backend.oracle_policy import team_eligibility
from backend.oracle_data import unique_records, sync_issue
from backend.sync_results import COLUMNS as SYNC_RESULT_COLUMNS, PAGE_SIZE as SYNC_RESULT_PAGE_SIZE, save_pull_result
from backend.oracle_scheduled_auth import configured_oracle_origin, sender_mode
from backend.core import OracleDelegationEnded, delegated_oracle_adapter, oracle_password_login_enabled
from backend.oracle_sso import router as oracle_sso_router
from backend.plan_progress import (
    PROGRESS_COST_ROLES, PROGRESS_ROLES, plan_fingerprint, plan_has_recorded_work, plan_progress, preserve_existing_matches,
    progress_entries, published_plans, save_entry_plan_links, save_planned_costs,
)
from backend.scheduled_credentials import PERSONAL_MODE, opted_in, revoke_connection, save_connection
from backend.weekly_entries import (
    EDITABLE, check_week_scope, entry_conflicts, entry_scope, get_week, lock_entry_project_task, lock_entry_scope,
    reject_overlap, request_fingerprint, week_days, week_view,
)
from starlette.middleware.cors import CORSMiddleware
from backend.compression import GZipMiddleware
from starlette.responses import JSONResponse

try:
    from backend.clerk_auth import clerk_router
    from backend.core import ACTIVE, ENV, IN_ENV, RANK, ROLES, audit, audit_row, clear_session_cookie, create_session, current_member, database_transaction, database_unit, db, tables, effective_role, new_id, now_iso, oracle_creds, public_member, require_role, revoke_session, service_credentials, set_session_cookie
    from backend import auth_tokens as at
    from backend.engine import DEFAULT_SETTINGS, PENDING, apply_oracle_line_rules, build_cost_transactions, get_settings, missing_rate_errors, next_status, plan_rows, route_on_submit, step_roles, validate, verified_zero_rate
    from backend.erp import get_adapter, sending_for_owner
    from backend.oracle_policy import oracle_expenditure_date
    from backend.masterdata import md, source_modes
    from backend.seed import next_ref, seed
except ModuleNotFoundError:
    from clerk_auth import clerk_router
    from core import ACTIVE, ENV, IN_ENV, RANK, ROLES, audit, audit_row, clear_session_cookie, create_session, current_member, database_transaction, database_unit, db, tables, effective_role, new_id, now_iso, oracle_creds, public_member, require_role, revoke_session, service_credentials, set_session_cookie
    import auth_tokens as at
    from engine import DEFAULT_SETTINGS, PENDING, apply_oracle_line_rules, build_cost_transactions, get_settings, missing_rate_errors, next_status, plan_rows, route_on_submit, step_roles, validate, verified_zero_rate
    from erp import get_adapter, sending_for_owner
    from oracle_policy import oracle_expenditure_date
    from masterdata import md, source_modes
    from seed import next_ref, seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

app = FastAPI(title="CostBridge")
api = APIRouter(prefix="/api")


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    if request.scope.get("endpoint") is oracle_login:
        return JSONResponse(status_code=422, content={"detail": "Enter a valid Oracle username and password."},
                            headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(IntegrityError)
async def data_conflict(request, exc):
    logger.exception("Database integrity error: %s", exc)
    return JSONResponse(status_code=409, content={"detail": "This change conflicts with an existing or referenced record."})


@app.exception_handler(httpx.HTTPError)
async def upstream_failure(request, exc):
    logger.warning("Upstream request failed on %s: %s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=502, content={"detail": "Oracle is temporarily unavailable. Use the synced master data and retry the Oracle sync later."})


@app.exception_handler(Exception)
async def unexpected_failure(request, exc):
    logger.error("Unhandled API error on %s", request.url.path, exc_info=exc)
    # Starlette's outer 500 handler sits outside CORS. Keep real server errors
    # readable to allowed frontends instead of disguising them as CORS failures.
    headers = {"Cache-Control": "no-store"}
    origin = request.headers.get("origin")
    if origin in _cors:
        headers.update({"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true", "Vary": "Origin"})
    return JSONResponse(status_code=500, content={"detail": "The server could not complete this request. Please retry; the error has been logged."}, headers=headers)

PLANNERS = ["admin", "project_manager", "foreman"]
CAPTURE = {"labor": PLANNERS, "equipment": PLANNERS, "material": ["admin", "store_manager", "foreman"]}
APPROVERS = ["admin", "project_manager", "cost_controller"]
ERP_ROLES = ["admin", "cost_controller"]
OWN_ENTRY_ROLES = ("foreman", "store_manager")
DASHBOARD_DETAIL_ROLES = (*APPROVERS, *OWN_ENTRY_ROLES)


def _oracle_project(project: dict | None) -> bool:
    return bool(project and (project.get("source") == "oracle" or project.get("erp_id")))


def _oracle_flag(value) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text_value = str(value).strip().lower()
    if text_value in {"y", "yes", "true", "1"}:
        return True
    if text_value in {"n", "no", "false", "0"}:
        return False
    return None


def _date_part(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip()[:10]


async def _require_oracle_chargeable_task(project: dict | None, task: dict | None, start_date: str | None = None,
                                           end_date: str | None = None):
    if not _oracle_project(project):
        return
    if task is None:
        raise HTTPException(400, "The selected Oracle task is not synced. Run Tasks / WBS sync.")
    if _oracle_flag(task.get("chargeable")) is not True:
        raise HTTPException(400, f"Oracle task {task.get('number')} is not marked chargeable. Sync Tasks / WBS and select a chargeable task.")
    if _oracle_flag(task.get("lowest_level")) is not True:
        raise HTTPException(400, f"Oracle task {task.get('number')} is not confirmed as a lowest-level WBS task. Sync Tasks / WBS and select a leaf task.")
    task_start, task_end = _date_part(task.get("start_date")), _date_part(task.get("end_date"))
    start_date = oracle_expenditure_date(project["number"], task["number"], start_date) if start_date else None
    end_date = oracle_expenditure_date(project["number"], task["number"], end_date) if end_date else None
    if start_date and task_start and start_date < task_start:
        raise HTTPException(400, f"Oracle task {task.get('number')} starts on {task_start}; the expenditure date must be within its active dates.")
    if (end_date or start_date) and task_end and (end_date or start_date) > task_end:
        raise HTTPException(400, f"Oracle task {task.get('number')} ends on {task_end}; the expenditure date must be within its active dates.")


async def _project_employee_checks(project, employee_numbers, work_date):
    if not employee_numbers or not _oracle_project(project):
        return {}, {}
    members = await db.all(select(tables.project_team_members).where(
        tables.project_team_members.c.project_number == project["number"],
        tables.project_team_members.c.employee_number.in_(employee_numbers),
    ))
    by_employee = {}
    for row in members:
        by_employee.setdefault(row["employee_number"], []).append(row)
    issues = {}
    for number in sorted(employee_numbers):
        issue = team_eligibility(by_employee.get(number, []), work_date)
        if issue:
            issues[number] = issue
    return by_employee, issues


async def _project_employee_issues(project, employee_numbers, work_date):
    _, issues = await _project_employee_checks(project, employee_numbers, work_date)
    return issues


async def _require_project_employees(project, employee_numbers, work_date):
    by_employee, issues = await _project_employee_checks(project, employee_numbers, work_date)
    for employee, issue in issues.items():
        raise HTTPException(400, f"Employee {employee} {issue} for {project['number']}.")
    return by_employee


def all_active():
    return require_role(*ACTIVE)


@app.on_event("startup")
async def startup():
    at.validate_config()          # AUTH_MASTER_KEY must be set (>=32 random bytes)
    await db.initialize()
    async with db.transaction():
        await db.scalar(select(func.pg_advisory_xact_lock(714237)))
        await seed()
    # Another instance may still be sending. Only expired ownership can be recovered.
    await recover_expired_batches(database=db)
    if os.environ.get("ORACLE_AUTO_SEND_MODE", "").lower() != "external":
        from backend.auto_send_worker import integration_adapter, run_worker
        adapter = integration_adapter()
        if adapter is not None or sender_mode() in ("user_assertion", PERSONAL_MODE):
            app.state.oracle_send_worker = asyncio.create_task(run_worker(managed=True, adapter=adapter))


@app.on_event("shutdown")
async def shutdown():
    worker = getattr(app.state, "oracle_send_worker", None)
    if worker is not None:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
        app.state.oracle_send_worker = None
    await db.close()


class OracleLoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=at.MAX_PASSWORD_LEN)
    cookie_only: bool = False


_throttle = at.LoginThrottle(max_failures=5, window=15 * 60)
_INVALID = "Invalid Oracle credentials. Please verify your username and password."


def _client_ip(request: Request) -> str:
    # Only trust X-Forwarded-For when the app really sits behind your own proxy (TRUST_PROXY=1).
    if os.environ.get("TRUST_PROXY") == "1":
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"




async def _oracle_verify(username: str, password: str) -> dict:
    """Authenticate against Oracle Fusion and return the identity Oracle reports.
    Fails closed: the user is only accepted after a successful authenticated Oracle call.
    401 -> bad credentials. 403 on one resource only means 'no privilege there', so we continue to a second probe."""
    base = (os.environ.get("ORACLE_FUSION_BASE") or "").strip().rstrip("/")
    try:
        target = urlsplit(base)
        if target.scheme != "https" or not target.hostname or target.username is not None or target.query or target.fragment:
            raise ValueError("Invalid Oracle HTTPS origin")
    except ValueError as error:
        raise HTTPException(503, "Oracle sign-in needs a configured HTTPS Fusion URL. Ask your CostBridge administrator to set it up.") from error
    ident = {"username": username, "name": username, "email": f"{username.lower()}@oracle.internal",
             "person_id": None, "person_number": None}
    verified = False
    def collection(response):
        try:
            data = response.json()
        except ValueError:
            raise HTTPException(502, "Oracle returned an invalid sign-in verification response")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise HTTPException(502, "Oracle returned an invalid sign-in verification response")
        return data["items"]
    async with httpx.AsyncClient(auth=(username, password), timeout=25) as client:
        try:
            r = await client.get(f"{base}/hcmRestApi/resources/11.13.18.05/userAccounts",
                                 params={"q": f"Username='{oq(username.upper())}'", "limit": 1},
                                 headers={"Accept": "application/json"})
        except httpx.HTTPError:
            raise HTTPException(502, "Oracle Fusion is not reachable right now")
        if r.status_code == 401:
            raise HTTPException(401, _INVALID)
        if r.status_code == 200:
            items = collection(r)
            verified = True
            if items:
                ident["person_id"] = items[0].get("PersonId")
        if not verified:
            try:
                rp = await client.get(f"{base}/fscmRestApi/resources/11.13.18.05/projects",
                                      params={"limit": 1, "fields": "ProjectNumber"}, headers={"Accept": "application/json"})
            except httpx.HTTPError:
                raise HTTPException(502, "Oracle Fusion is not reachable right now")
            if rp.status_code == 401:
                raise HTTPException(401, _INVALID)
            if not rp.is_success:
                raise HTTPException(502 if rp.status_code >= 500 else 403,
                                    "Oracle sign-in verification is unavailable" if rp.status_code >= 500 else "Your Oracle account cannot access the integration resources")
            collection(rp)                  # a redirected HTML login page is not authentication
        if ident["person_id"]:
            try:
                rw = await client.get(f"{base}/hcmRestApi/resources/11.13.18.05/workers",
                                      params={"q": f"PersonId={int(ident['person_id'])}", "expand": "names,emails"},
                                      headers={"Accept": "application/json"})
                if rw.status_code == 200 and rw.json().get("items"):
                    w = rw.json()["items"][0]
                    names = w.get("names", {}).get("items", [{}]) if isinstance(w.get("names"), dict) else w.get("names", [{}])
                    emails = w.get("emails", {}).get("items", [{}]) if isinstance(w.get("emails"), dict) else w.get("emails", [{}])
                    ident["name"] = (names[0] if names else {}).get("DisplayName") or ident["name"]
                    ident["email"] = (emails[0] if emails else {}).get("EmailAddress") or ident["email"]
                    ident["person_number"] = str(w.get("PersonNumber") or "").strip() or None
            except (httpx.HTTPError, ValueError):
                pass                                          # profile enrichment is best-effort
    return ident


@api.post("/auth/oracle-login")
async def oracle_login(body: OracleLoginIn, request: Request, response: Response):
    if not oracle_password_login_enabled():
        raise HTTPException(404, "Use Oracle single sign-on for this CostBridge site.")
    username = body.username.strip()
    password = body.password                      # never strip/alter a password
    if not at.USERNAME_RE.match(username) or not password:
        raise HTTPException(400, "A valid Oracle username and password are required")
    ip = _client_ip(request)
    keys = (f"ip:{ip}", f"user:{username.lower()}")
    wait = _throttle.retry_after(*keys)
    if wait:
        raise HTTPException(429, "Too many failed sign-in attempts. Try again later.", headers={"Retry-After": str(wait)})

    try:
        ident = await _oracle_verify(username, password)
    except HTTPException as exc:
        if exc.status_code == 401:
            _throttle.record_failure(*keys)
            logger.warning("oracle login failed user=%s ip=%s", username.lower(), ip)
        raise
    _throttle.reset(f"user:{username.lower()}")

    cookie_only = body.cookie_only or "origin" in request.headers
    return await _complete_oracle_login(username, password, ident, ip, request, response, cookie_only=cookie_only)


@database_unit
async def _complete_oracle_login(username: str, password: str, ident: dict, ip: str, request: Request, response: Response,
                                 *, cookie_only: bool):

    uid = f"oracle_{username.lower()}"
    initial = at.resolve_initial_role(username, ROLES)       # explicit map, otherwise 'pending'. Never 'admin' by default.
    await db.execute(pg_insert(tables.users).values(
        user_id=uid, role=initial, email=ident["email"], name=ident["name"], created_at=now_iso()
    ).on_conflict_do_update(index_elements=["user_id"], set_={"name": ident["name"], "email": ident["email"]}))   # role is NOT overwritten
    member = await db.one(select(tables.users).where(tables.users.c.user_id == uid))

    origin = configured_oracle_origin()
    sid, token = await create_session(uid, username, password, ip, request.headers.get("user-agent"), oracle_origin=origin)
    if sender_mode() == PERSONAL_MODE and effective_role(member["role"]) in ACTIVE:
        if origin and await db.scalar(select(opted_in(uid, username, origin, permitted=True))):
            await save_connection(uid, username, origin, password, datetime.now(timezone.utc))
    set_session_cookie(response, token)
    response.headers["Cache-Control"] = "no-store"
    await audit("auth", uid, "login", {"name": ident["name"], "user_id": uid, "role": member["role"]}, {"ip": ip})
    return {
        **({} if cookie_only else {"token": token}),
        "user": {"user_id": uid, "name": ident["name"], "email": ident["email"], "role": effective_role(member["role"]),
                 "oracle_user": username, "person_number": ident["person_number"]},
        "csrf_token": at.csrf_token_for(sid),
        "expires_in": at.ACCESS_TTL,
    }


@api.post("/auth/logout")
async def logout(response: Response, member: dict = Depends(current_member)):
    if member.get("sid"):
        await revoke_session(member["sid"])
    clear_session_cookie(response)
    return {"ok": True}


def _oracle_directory_adapter(member):
    from backend import entry_context as ec

    credentials = None if member.get("_oidc_issuer") else oracle_creds(member)
    return ec.adapter_for(member, credentials=credentials)


@api.get("/oracle/my-projects")
@api.get("/oracle/projects")
async def get_my_oracle_projects(member: dict = Depends(current_member)):
    from backend import entry_context as ec
    try:
        rows = await ec.live_projects(_oracle_directory_adapter(member))
        return [{**row, "assigned_to_me": False} for row in rows]
    except Exception as error:
        raise ec.public_failure(error) from error


@api.get("/oracle/projects/{project_number}/tasks")
async def get_project_tasks(project_number: str, member: dict = Depends(current_member)):
    from backend import entry_context as ec
    try:
        adapter = _oracle_directory_adapter(member)
        project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
        if not project or not project.get("erp_id"):
            raise HTTPException(404, "Refresh Projects before loading tasks.")
        rows = await ec.live_tasks(adapter, project)
        async with db.transaction():
            await ec.persist(tables.tasks, rows, ["project_number", "number"])
        return [row for row in rows if row.get("chargeable") is True and row.get("lowest_level") is True]
    except Exception as error:
        raise ec.public_failure(error) from error


@api.get("/oracle/projects/{project_number}/team")
async def get_project_team(project_number: str, member: dict = Depends(current_member)):
    from backend import entry_context as ec
    try:
        adapter = _oracle_directory_adapter(member)
        project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
        if not project or not project.get("erp_id"):
            raise HTTPException(404, "Refresh Projects before loading the team.")
        read_revision = await ec.start_roster_read()
        people, team = await ec.live_team(adapter, project)
        await ec.persist_team(project_number, people, team, read_revision=read_revision)
        names = {person["number"]: person["name"] for person in people}
        return [{**row, "employee_name": names[row["employee_number"]]} for row in team]
    except Exception as error:
        raise ec.public_failure(error) from error


# ---------- Users ----------
@api.get("/me")
async def me(member: dict = Depends(current_member)):
    return public_member(member)


@api.get("/users")
async def list_users(admin: dict = Depends(require_role("admin"))):
    people = await db.all(select(tables.users).where(*IN_ENV).limit(1000))
    return {"roles": [r for r in ROLES if RANK[r] <= RANK[admin["role"]]],
            "users": [{**p, "role": effective_role(p.get("role"))} for p in people]}


class RoleIn(BaseModel):
    role: str


@api.patch("/users/{user_id}/role")
@database_unit
async def set_role(user_id: str, body: RoleIn, admin: dict = Depends(require_role("admin"))):
    if body.role not in ROLES or RANK[body.role] > RANK[admin["role"]]:
        raise HTTPException(403, "Not allowed")
    target = await db.one(select(tables.users).where(tables.users.c['user_id'] == user_id, *IN_ENV))
    if target is None:
        raise HTTPException(404, "Not found")
    if (effective_role(target.get("role")) == "admin" and body.role != "admin"
            and await db.scalar(select(func.count()).select_from(tables.users).where(tables.users.c['role'] == 'admin', *IN_ENV)) <= 1):
        raise HTTPException(409, "Keep at least one admin")
    await db.execute(update(tables.users).where(tables.users.c['user_id'] == user_id).values({'role': body.role}))
    if body.role not in ACTIVE:
        await revoke_connection(user_id)
    await audit("user", user_id, f"role set to {body.role}", admin)
    return {"user_id": user_id, "role": body.role}


# ---------- Master data ----------
def _master_snapshot_query(collections=None):
    """One consistent PostgreSQL snapshot, without fifteen network transactions."""
    parts = []
    active_names = {"projects", "tasks", "employees", "equipment", "items", "stores"}
    names = [*sorted(active_names), "project_team_members", "crews", "reason_codes", "budgets", "lookups", "bonus_rates", "hour_types"]
    if collections is not None:
        names = collections
    for name in names:
        table = getattr(tables, name)
        statement = select(table)
        if name in active_names:
            statement = statement.where(or_(table.c.status.is_(None), table.c.status.not_in(["Inactive", "Closed", "Disposed"])))
        limit = 20000 if name in active_names else 50000 if name == "project_team_members" else 100 if name == "hour_types" else 10000
        if name == "hour_types":
            statement = statement.order_by(table.c["order"], table.c.code)
        rows = (statement if name == "hour_types" else statement.limit(limit)).subquery(name + "_rows")
        value = rows.table_valued()
        aggregate = func.jsonb_agg(aggregate_order_by(value, rows.c["order"].asc())) if name == "hour_types" else func.jsonb_agg(value)
        collection = select(func.coalesce(aggregate, literal([], type_=JSONB))).select_from(rows).scalar_subquery()
        parts.extend([literal(name, type_=Text), collection])
    settings = select(func.to_jsonb(tables.settings.table_valued())).select_from(tables.settings).where(tables.settings.c.id == "global").scalar_subquery()
    parts.extend([literal("settings", type_=Text), settings])
    return select(func.jsonb_build_object(*parts).cast(JSONB))


@api.get("/master")
async def master(member: dict = Depends(all_active())):
    return await _master_data(member)


@api.get("/planning/catalog")
async def planning_catalog(kind: Literal["crew", "material"], member: dict = Depends(all_active())):
    await _plan_roles_check(kind, member)
    field = "hour_types" if kind == "crew" else "items"
    catalog = await _master_data(member, collections=(field,))
    return {field: catalog[field]}


async def _master_data(member, entry_only=False, collections=None):
    # Entry pages use their existing live scoped APIs for project choices.
    if entry_only:
        collections = ("reason_codes", "lookups", "bonus_rates", "hour_types")
    out = await db.scalar(_master_snapshot_query(collections))
    oracle_projects = {p["number"] for p in out.get("projects", []) if _oracle_project(p)}
    # Oracle WBS choices must be positively confirmed as chargeable leaf tasks.
    # Unknown metadata is not treated as True: require a complete Tasks / WBS sync.
    if "tasks" in out:
        out["tasks"] = [
            task for task in out["tasks"]
            if (
                _oracle_flag(task.get("chargeable")) is True
                and _oracle_flag(task.get("lowest_level")) is True
                if task.get("project_number") in oracle_projects
                else _oracle_flag(task.get("chargeable")) is not False
            )
        ]
    if member["role"] == "foreman" and "items" in out:
        out["items"] = [{k: v for k, v in i.items() if k != "unit_cost"} for i in out["items"]]
    out["settings"] = out.get("settings") or DEFAULT_SETTINGS
    return out


@api.get("/bootstrap")
async def bootstrap(entry_only: bool = False, entry_type: Literal["labor", "equipment", "material"] = "labor",
                    workspace: bool = False, work_date: date | None = None,
                    member: dict = Depends(current_member)):
    # Keep the same live session/role check and public data as /me and /master.
    # Pending accounts receive no master data, including in compact startup mode.
    active = member["role"] in ACTIVE
    compact = workspace or (entry_only and member["role"] in CAPTURE[entry_type])
    master, work_default = None, None
    if active and work_date:
        master, work_default = await asyncio.gather(_master_data(member, entry_only=compact),
            work_default_for(member["user_id"], work_date.isoformat()))
    elif active:
        master = await _master_data(member, entry_only=compact)
    return {"me": public_member(member), "master": master, "work_default": work_default,
            "master_complete": active and not compact}


class CrewIn(BaseModel):
    name: str = Field(min_length=1)
    project_number: str
    foreman: str = ""


@api.post("/crews")
@database_unit
async def create_crew(body: CrewIn, member: dict = Depends(require_role(*PLANNERS))):
    if not await db.one(select(tables.projects).where(tables.projects.c.number == body.project_number)):
        raise HTTPException(400, "Select a valid project before creating a crew")
    doc = {"id": new_id(), **body.model_dump()}
    await db.execute(insert(tables.crews).values(doc))
    await audit("crew", doc["id"], "created", member)
    doc.pop("_id", None)
    return doc


# ---------- Planning ----------
class PlanLine(BaseModel):
    resource_type: Optional[Literal["labor", "equipment"]] = None
    resource_number: Optional[str] = None
    hours: dict[str, float] = {}
    item_number: Optional[str] = None
    planned_qty: Optional[float] = None


class PlanIn(BaseModel):
    kind: Literal["crew", "material"]
    project_number: str
    task_number: str
    crew_id: Optional[str] = None
    shift: Optional[str] = None
    period_type: Optional[Literal["weekly", "monthly"]] = None
    start_date: str
    end_date: str
    lines: list[PlanLine] = []


async def _plan_roles_check(kind: str, member: dict):
    allowed = PLANNERS + (["store_manager"] if kind == "material" else [])
    if member["role"] not in allowed:
        raise HTTPException(403, "Not allowed")


async def _plan_doc(body: PlanIn) -> dict:
    try:
        if any(date.fromisoformat(day).isoformat() != day for day in (body.start_date, body.end_date)):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Enter valid start and end dates.") from None
    if body.end_date < body.start_date:
        raise HTTPException(400, "End date is before start date")
    project = await db.one(select(tables.projects).where(tables.projects.c.number == body.project_number))
    if not project:
        raise HTTPException(400, "Unknown Project#")
    task = await db.one(select(tables.tasks).where(
        tables.tasks.c.project_number == body.project_number,
        tables.tasks.c.number == body.task_number,
        or_(tables.tasks.c.status.is_(None), tables.tasks.c.status.not_in(["Closed", "Inactive"])),
    ))
    if not task:
        raise HTTPException(400, "Unknown Project# / Task#")
    await _require_oracle_chargeable_task(project, task, body.start_date, body.end_date)

    if body.kind == "crew" or body.crew_id:
        crew = await db.one(select(tables.crews).where(tables.crews.c.id == body.crew_id)) if body.crew_id else None
        if not crew:
            raise HTTPException(400, "Valid crew is required")
        if _oracle_project(project) and crew.get("project_number") != body.project_number:
            raise HTTPException(400, "Oracle project plans must use a crew created for the same project.")
        if crew.get("project_number") and crew.get("project_number") != body.project_number:
            raise HTTPException(400, "The selected crew belongs to a different project.")
    if body.kind == "crew":
        hours = tables.hour_types
        active_hours = {(row["resource_type"], row["code"]) for row in await db.all(
            select(hours.c.resource_type, hours.c.code).where(hours.c.active.is_(True)))}
        for line in body.lines:
            coll = tables.employees if line.resource_type == "labor" else tables.equipment
            resource = await db.one(select(coll).where(coll.c.number == line.resource_number)) if line.resource_number else None
            if not line.resource_type or not line.resource_number or not resource:
                raise HTTPException(400, "Every plan line needs a valid employee or equipment")
            if any(value < 0 or value > 24 for value in line.hours.values()):
                raise HTTPException(400, "Planned hours must be between 0 and 24")
            if any((line.resource_type, code) not in active_hours for code in line.hours):
                raise HTTPException(422, "Choose active hour types for each planned resource.")
    else:
        for line in body.lines:
            if not line.item_number or not await db.one(select(tables.items).where(tables.items.c.number == line.item_number)):
                raise HTTPException(400, "Every material plan line needs a valid item")
            if not line.planned_qty or line.planned_qty <= 0:
                raise HTTPException(400, f"{line.item_number}: planned quantity must be greater than 0")
    lines = [line.model_dump(exclude_none=True) for line in body.lines]
    return {**body.model_dump(exclude={"lines"}), "lines": lines}


@api.get("/plans")
async def list_plans(kind: Literal["crew", "material"] | None = None,
                     member: dict = Depends(require_role(*PLANNERS, "store_manager"))):
    if member["role"] == "store_manager":
        kind = "material"
    q = [tables.plans.c.kind == kind] if kind else []
    return await db.all(select(tables.plans).where(*q).order_by(tables.plans.c['created_at'].desc()).limit(1000))


@api.post("/plans")
@database_unit
async def create_plan(body: PlanIn, member: dict = Depends(all_active())):
    await _plan_roles_check(body.kind, member)
    doc = {"id": new_id(), **(await _plan_doc(body)), "status": "draft", "created_by": member.get("name"), "created_by_id": member["user_id"], "created_at": now_iso()}
    await db.execute(insert(tables.plans).values(doc))
    await audit("plan", doc["id"], "created (draft)", member)
    doc.pop("_id", None)
    return doc


@api.put("/plans/{plan_id}")
@database_unit
async def update_plan(plan_id: str, body: PlanIn, member: dict = Depends(all_active())):
    plan = await _lock_plan_for_change(plan_id, member)
    if body.kind != plan["kind"]:
        raise HTTPException(422, "Create a new plan to use a different plan type.")
    document = await _plan_doc(body)
    if plan["status"] == "published" and plan_fingerprint(plan) == plan_fingerprint(document):
        return plan
    if plan.get("published_at") or plan["status"] == "published":
        if await plan_has_recorded_work(plan, database=db):
            raise HTTPException(409, "Work was recorded within this plan's scope. Create a new plan for revisions.")
    upd = {**document, "status": "draft", "updated_at": now_iso()}
    await db.execute(update(tables.plans).where(tables.plans.c['id'] == plan_id).values(upd))
    await audit("plan", plan_id, "updated (back to draft)", member)
    return await db.one(select(tables.plans).where(tables.plans.c['id'] == plan_id))


async def _lock_plan_for_change(plan_id, member):
    query = select(tables.plans).where(tables.plans.c.id == plan_id)
    before = await db.one(query)
    if not before:
        raise HTTPException(404, "Not found")
    await _plan_roles_check(before["kind"], member)
    scope = before["project_number"], before["task_number"]
    # Capture already holds this lock when it writes dated work and takes FK locks.
    for kind in ("equipment", "labor") if before["kind"] == "crew" else ("material",):
        await lock_entry_project_task(kind, *scope)
    plan = await db.one(query.with_for_update())
    if not plan:
        raise HTTPException(404, "Not found")
    if (plan["project_number"], plan["task_number"]) != scope:
        raise HTTPException(409, "This plan changed. Reload Planning and try again.")
    return plan


@api.post("/plans/{plan_id}/publish")
@database_unit
async def publish_plan(plan_id: str, member: dict = Depends(all_active())):
    plan = await _lock_plan_for_change(plan_id, member)
    if plan["status"] == "published":
        return plan
    if not plan["lines"]:
        raise HTTPException(400, "Add at least one line before publishing")
    try:
        await _plan_doc(PlanIn(**{k: plan.get(k) for k in PlanIn.model_fields}))
    except HTTPException:
        raise
    if plan["kind"] == "crew":
        others = await db.all(select(tables.plans).where(tables.plans.c['kind'] == 'crew', tables.plans.c['status'] == 'published', tables.plans.c['id'].is_distinct_from(plan_id), tables.plans.c['shift'] == plan.get('shift'), tables.plans.c['start_date'] <= plan['end_date'], tables.plans.c['end_date'] >= plan['start_date']).limit(1000))
        mine = {ln.get("resource_number") for ln in plan["lines"]}
        for o in others:
            clash = mine & {ln.get("resource_number") for ln in o["lines"]}
            if clash:
                raise HTTPException(409, f"Conflict: {', '.join(sorted(clash))} already planned on {o['project_number']}/{o['task_number']} "
                                         f"({o['start_date']} to {o['end_date']}, {o.get('shift')})")
    published_at = now_iso()
    await preserve_existing_matches(plan, database=db)
    await save_planned_costs(plan, published_at, database=db)
    await db.execute(update(tables.plans).where(tables.plans.c['id'] == plan_id).values(status="published", published_at=published_at))
    await audit("plan", plan_id, "published", member)
    return await db.one(select(tables.plans).where(tables.plans.c['id'] == plan_id))


@api.delete("/plans/{plan_id}")
@database_unit
async def delete_plan(plan_id: str, member: dict = Depends(require_role(*PLANNERS, "store_manager"))):
    plan = await db.one(select(tables.plans).where(tables.plans.c.id == plan_id).with_for_update())
    if not plan:
        raise HTTPException(404, "Draft plan not found")
    await _plan_roles_check(plan["kind"], member)
    if plan["status"] != "draft":
        raise HTTPException(404, "Draft plan not found")
    await db.execute(delete(tables.plans).where(tables.plans.c.id == plan_id))
    await audit("plan", plan_id, "deleted", member)
    return {"ok": True}


@api.get("/plans/autofill")
async def autofill(type: Literal["labor", "equipment"], project_number: str, task_number: str, crew_id: str, date: str,
                   plan_id: str | None = None, member: dict = Depends(all_active())):
    _check_capture(type, member)
    from backend.entry_context import crew_plan_choice
    plans = tables.plans
    matching = await db.all(select(plans).where(
        plans.c.kind == "crew", plans.c.status == "published", plans.c.project_number == project_number,
        plans.c.task_number == task_number, plans.c.crew_id == crew_id, plans.c.start_date <= date, plans.c.end_date >= date,
        plans.c.lines.contains([{"resource_type": type}]),
    ).order_by(plans.c.published_at.desc().nulls_last(), plans.c.id))
    plan = (next((row for row in matching if row["id"] == plan_id), None) if plan_id
            else matching[0] if len(matching) == 1 else None)
    if not plan:
        return {"plan": None, "lines": [], "plan_choices": [crew_plan_choice(row) for row in matching]}
    project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
    task = await db.one(select(tables.tasks).where(tables.tasks.c.project_number == project_number, tables.tasks.c.number == task_number))
    await _require_oracle_chargeable_task(project, task, date, date)
    if type == "labor" and _oracle_project(project):
        labor_numbers = {line["resource_number"] for line in plan["lines"]
                         if line.get("resource_type") == "labor" and line.get("resource_number")}
        effective_date = oracle_expenditure_date(project_number, task_number, date)
        skipped = await _project_employee_issues(project, labor_numbers, effective_date)
        if skipped:
            eligible = {**plan, "lines": [line for line in plan["lines"] if line.get("resource_number") not in skipped]}
            return {"plan": plan, "lines": await plan_rows(eligible, type), "skipped_resource_numbers": list(skipped)}
    return {"plan": plan, "lines": await plan_rows(plan, type)}


@api.get("/plans/material-autofill")
@database_unit
async def material_autofill(project_number: str, task_number: str, date: str, plan_id: str | None = None,
                            member: dict = Depends(all_active())):
    _check_capture("material", member)
    from backend.entry_context import material_plan_choice
    plans = await material_plans_for_date(project_number, task_number, date, database=db)
    if not plans:
        return {"plan": None, "lines": []}
    plan = (next((row for row in plans if row["id"] == plan_id), None) if plan_id
            else plans[0] if len(plans) == 1 else None)
    choices = [material_plan_choice(row) for row in plans]
    if not plan:
        return {"plan": None, "lines": [], "plan_choices": choices}
    used_by_item = await material_plan_usage(plan, with_context=True, database=db)
    units = material_plan_units(plan)
    items = tables.items.c
    current_units = {row["number"]: row["uom"] for row in await db.all(
        select(items.number, items.uom).where(items.number.in_({line["item_number"] for line in plan["lines"]})))}
    other_items = {line["item_number"] for other in plans if other["id"] != plan["id"] for line in other["lines"]}
    quantities = {}
    for line in plan["lines"]:
        item = line["item_number"]
        quantities[item] = quantities.get(item, 0) + line["planned_qty"]
    lines = []
    for item, planned in quantities.items():
        history = used_by_item.get(item, {})
        used = history.get("qty") or 0
        current_unit = current_units.get(item)
        known_units = {value for value in (history.get("units") or []) if value}
        if units.get(item):
            known_units.add(units[item])
        review = item in other_items or history.get("needs_review") or bool(known_units - {current_unit})
        remaining = None if review else max(round(planned - used, 2), 0)
        lines.append({"item_number": item, "plan_line": True, "planned_qty": planned, "used_qty": None if review else round(used, 2),
                      "plan_review": bool(review),
                      "qty_issued": remaining or None, "qty_wasted": None, "qty_returned": None})
    return {"plan": {key: value for key, value in plan.items() if key != "baseline_details"},
            "lines": lines, "plan_choices": choices}


# ---------- Capture ----------
class TxLine(BaseModel):
    resource_number: Optional[str] = None
    hour_type: Optional[str] = None
    hours: Optional[float] = Field(default=None, ge=0, le=24)
    planned_hours: Optional[float] = None
    present: bool = True
    plan_line: bool = False
    reason_code: Optional[str] = None
    item_number: Optional[str] = None
    qty_issued: Optional[float] = Field(default=None, ge=0)
    qty_wasted: Optional[float] = Field(default=None, ge=0)
    qty_returned: Optional[float] = Field(default=None, ge=0)
    warehouse: Optional[str] = None


class Bonus(BaseModel):
    resource_number: str
    bonus_type: str = Field(min_length=1)
    amount: float = Field(ge=0)


class TxIn(BaseModel):
    type: Literal["labor", "equipment", "material"]
    project_number: str
    task_number: str
    date: str
    crew_id: Optional[str] = None
    plan_id: Optional[str] = None
    mode: Literal["plan", "manual"] = "manual"
    source: Literal["manual", "plan", "swipe", "iot"] = "manual"
    notes: str = ""
    lines: list[TxLine]
    bonuses: list[Bonus] = []
    action: Literal["draft", "submit"] = "draft"
    entry_context_token: Optional[str] = Field(default=None, max_length=200000)


class DayIn(TxIn):
    request_id: UUID | None = None


async def fresh_entry_selection(body: TxIn, member: dict, *, adapter=None, verified_project=None):
    """Revalidate Oracle-backed choices before opening the save transaction."""
    _check_capture(body.type, member)
    if verified_project is None:
        project = await db.one(select(tables.projects).where(tables.projects.c.number == body.project_number))
        if not _oracle_project(project):
            return
    from backend import entry_context as ec
    selected = {line.item_number if body.type == "material" else line.resource_number for line in body.lines}
    employment = set()
    if body.action == "submit" and body.type == "labor":
        employment = {line.resource_number for line in body.lines if line.present and (line.hours or 0) > 0}
        employment.update(bonus.resource_number for bonus in body.bonuses if bonus.amount > 0)
    try:
        adapter = adapter or ec.adapter_for(member)
        async with ec.oracle_session(adapter):
            plan_id = body.plan_id if body.type != "material" and body.plan_id and not body.plan_id.startswith("team_") else None
            current = await ec.context(member, body.type, body.project_number, body.task_number, body.crew_id or "", body.date,
                                       adapter=adapter, private=True, plan_id=plan_id, verified_project=verified_project,
                                       selected_items=selected if body.type == "material" else None)
            if employment and current["ready"]:
                from backend.staffing import require_active_workers
                work_day = date.fromisoformat(oracle_expenditure_date(body.project_number, body.task_number, body.date))
                await require_active_workers(adapter, [row for row in current["resources"] if row["number"] in employment], work_day)
    except Exception as error:
        raise ec.public_failure(error) from error
    allowed = {row["number"] for row in current["resources"]}
    if not current["ready"] or selected - allowed:
        raise HTTPException(409, "The available resources changed in Oracle or the plan. Refresh the project data and review the selected rows before saving.")
    oracle_selected = ({line.item_number for line in body.lines
                        if (line.qty_issued or 0) > (line.qty_returned or 0)}
                       if body.type == "material" else selected)
    if body.action == "submit" and oracle_selected and not ec.submission_ready(current, oracle_selected):
        raise HTTPException(409, f"Save this entry as a draft while the Cost Controller configures Oracle {body.type} routing and the selected resource mappings for {current['project'].get('client')}. Refresh project data before submitting.")
    return current


async def preview_entry_selection(body: TxIn, member: dict = Depends(all_active())):
    _check_capture(body.type, member)
    if not body.entry_context_token:
        return await fresh_entry_selection(body, member)
    from backend import entry_context as ec
    current = ec.open_context(member, body.entry_context_token, body)
    chosen = {line.item_number if body.type == "material" else line.resource_number for line in body.lines}
    if chosen - {row["number"] for row in current["resources"]}:
        raise HTTPException(409, "Choose a resource from the refreshed project list.")
    return current


def _check_capture(t: str, member: dict):
    if member["role"] not in CAPTURE[t]:
        raise HTTPException(403, "Not allowed")


async def _check_master(body: TxIn):
    task = await db.one(select(tables.tasks).where(tables.tasks.c['project_number'] == body.project_number, tables.tasks.c['number'] == body.task_number, or_(tables.tasks.c['status'].is_(None), tables.tasks.c['status'].not_in(['Closed', 'Inactive']))))
    if not task:
        raise HTTPException(400, "Unknown or closed Project# / Task#")
    proj = await db.one(select(tables.projects).where(tables.projects.c['number'] == body.project_number))
    if proj and proj.get("status") in ("Closed", "On Hold", "Inactive"):
        raise HTTPException(400, f"Project is {proj['status']} - no new entries")
    await _require_oracle_chargeable_task(proj, task, body.date, body.date)
    seen_hours = set()
    for ln in body.lines:
        if body.type == "material" and not ln.item_number:
            raise HTTPException(400, "Item is required on every line")
        if body.type != "material" and (not ln.resource_number or not ln.hour_type):
            raise HTTPException(400, "Resource and Hour Type are required on every line")
        if body.type != "material":
            key = (ln.resource_number, ln.hour_type)
            if key in seen_hours:
                raise HTTPException(400, f"{ln.resource_number}: enter {ln.hour_type} hours once per date.")
            seen_hours.add(key)
    if body.bonuses:
        seen_bonuses = set()
        present = {ln.resource_number for ln in body.lines if ln.present}
        requested_types = {b.bonus_type for b in body.bonuses}
        lookups = tables.lookups
        registered = await db.all(select(lookups.c.meaning, lookups.c.status).where(
            lookups.c.type == "BONUS_TYPE", func.lower(lookups.c.meaning).in_([name.lower() for name in requested_types])))
        enabled_types = {row["meaning"].lower() for row in registered if row["status"] != "Inactive"}
        registered_types = {row["meaning"].lower() for row in registered}
        types = {row["meaning"] for row in registered if row["status"] != "Inactive" and row["meaning"] in requested_types}
        windows = []
        if body.action == "submit" or types != requested_types:
            rates = tables.bonus_rates
            windows = await db.all(select(rates.c.bonus_type, rates.c.effective_from, rates.c.effective_to)
                .where(rates.c.bonus_type.in_(requested_types)))
            # Historical rate-only types are valid. An explicit inactive lookup still takes precedence.
            types.update(row["bonus_type"] for row in windows
                if row["bonus_type"].lower() not in registered_types or row["bonus_type"].lower() in enabled_types)
        if body.action == "submit":
            active_types = {row["bonus_type"] for row in windows if
                (not row["effective_from"] or row["effective_from"] <= body.date)
                and (not row["effective_to"] or row["effective_to"] >= body.date)}
            expired_types = {row["bonus_type"] for row in windows} - active_types
            if expired_types:
                raise HTTPException(422, f"Choose a bonus rate covering {body.date}: {', '.join(sorted(expired_types))}.")
        for b in body.bonuses:
            key = (b.resource_number, b.bonus_type)
            if key in seen_bonuses:
                raise HTTPException(400, f"{b.resource_number}: enter the {b.bonus_type} bonus once per date.")
            seen_bonuses.add(key)
            if b.resource_number not in present:
                raise HTTPException(400, f"Bonus for {b.resource_number}: employee must be on a present row")
            if b.bonus_type not in types:
                raise HTTPException(400, f"Unknown bonus type {b.bonus_type}")
    coll, key = {"labor": (tables.employees, "resource_number"), "equipment": (tables.equipment, "resource_number"), "material": (tables.items, "item_number")}[body.type]
    nums = {getattr(ln, key) for ln in body.lines}
    known = {d["number"] for d in await db.all(select(coll.c.number).where(coll.c['number'].in_(list(nums)), or_(coll.c['status'].is_(None), coll.c['status'].not_in(['Inactive', 'Disposed']))).limit(10000))}
    if nums - known:
        raise HTTPException(400, f"Unknown or inactive: {', '.join(sorted(nums - known))}")
    if body.type == "labor" and _oracle_project(proj):
        effective_date = oracle_expenditure_date(body.project_number, body.task_number, body.date)
        await _require_project_employees(proj, nums, effective_date)
    if body.type != "material":
        requested = {ln.hour_type for ln in body.lines}
        hours = tables.hour_types
        codes = {h["code"] for h in await db.all(select(hours.c.code).where(hours.c.resource_type == body.type,
            hours.c.active.is_(True), hours.c.code.in_(requested)))}
        bad = requested - codes
        if bad:
            raise HTTPException(400, f"Unknown hour type: {', '.join(sorted(bad))}")


def _tx_from(body: TxIn) -> dict:
    lines = [ln.model_dump(exclude_none=True) for ln in body.lines]
    data = body.model_dump(exclude={"lines", "action", "entry_context_token", "request_id"})
    if not data.get("crew_id"):
        data["crew_id"] = None
    if not data.get("plan_id") or str(data.get("plan_id", "")).startswith("team_"):
        data["plan_id"] = None
    return {**data, "lines": lines, "bonuses": [b.model_dump() for b in body.bonuses] if body.type == "labor" else []}


async def _sanitize_tx_foreign_keys(data: dict) -> dict:
    crew_id = data.get("crew_id")
    if not crew_id:
        data["crew_id"] = None
    else:
        crew_exists = await db.one(select(tables.crews.c.id).where(tables.crews.c.id == crew_id))
        if not crew_exists:
            data["crew_id"] = None

    plan_id = data.get("plan_id")
    if not plan_id or str(plan_id).startswith("team_"):
        data["plan_id"] = None
    else:
        plan = tables.plans.c
        material = data["type"] == "material"
        conditions = [plan.id == plan_id, plan.status == "published", plan.kind == ("material" if material else "crew"),
            plan.project_number == data["project_number"], plan.task_number == data["task_number"],
            plan.start_date <= data["date"], plan.end_date >= data["date"]]
        if not material:
            conditions.extend((plan.crew_id == data.get("crew_id"), plan.lines.contains([{"resource_type": data["type"]}])))
        if not await db.one(select(plan.id).where(*conditions)):
            data.update(plan_id=None, mode="manual")
            if data.get("source") == "plan":
                data["source"] = "manual"
    return data


def _blocking_messages(validation: dict) -> list[str]:
    return (validation["errors"] + (["Budget exceeded (Stopper)"] if validation["budget"]["blocked"] else [])
            + (["Plan tolerance breached (Stopper)"] if validation["tolerance"]["blocked"] else []))


async def _finalize(tx: dict, action: str, member: dict, item_costs=None) -> dict | None:
    settings = await get_settings(lock=True) if action == "submit" else None
    v = await validate(tx, item_costs=item_costs, settings=settings)
    if action == "submit":
        if v["blocked"]:
            raise HTTPException(422, "; ".join(_blocking_messages(v)))
        status, note = route_on_submit(tx, settings)
        tx.update(status=status, submitted_at=now_iso(), submitted_by=member.get("name"), submitted_by_id=member["user_id"])
        tx.setdefault("approvals", []).append({"step": "submit", "decision": "submitted", "by": member.get("name"), "role": member["role"],
                                               "at": now_iso(), "comment": note})
        if status in ("pending_step2", "approved"):
            tx["approvals"].append({"step": "pending_step1", "decision": "auto-approved", "by": "System", "role": "system", "at": now_iso(),
                                    "comment": note})
    else:
        tx["status"] = "draft"
    return settings


async def _create_costs(tx: dict, s: dict):
    costs = await build_cost_transactions(tx, s)
    for cost in costs:
        if cost["kind"] == "project_cost":
            cost["payload"]["OriginalTransactionReference"] = f"{cost['ref']}-{tx['id']}"
    queued_at = now_iso()
    oracle_origin = configured_oracle_origin() if not tx.get("sample") else None
    await db.insert_many(tables.cost_transactions, [
        {"id": new_id(), **cost, "transaction_id": tx["id"], "transaction_ref": tx["ref"], "type": tx["type"],
         "status": "sample" if tx.get("sample") else "recorded" if cost["kind"] == "return_to_store" else "queued",
         "created_at": queued_at, "oracle_target_origin": oracle_origin if cost["kind"] == "project_cost" else None}
        for cost in costs
    ])


def _redact(tx: dict, member: dict) -> dict:
    """Foremen see hours and quantities, not cost rates (BRD addendum access rules)."""
    if member["role"] != "foreman":
        return tx
    for ln in tx.get("lines", []):
        for k in ("rate", "cost", "unit_cost", "wastage_cost", "rate_key", "rate_card_id"):
            ln.pop(k, None)
    if tx.get("totals"):
        tx["totals"] = {k: v for k, v in tx["totals"].items() if k != "cost"}
    return tx


@api.post("/transactions/preview")
@database_unit
async def preview(body: TxIn, member: dict = Depends(all_active()), fresh=Depends(preview_entry_selection)):
    _check_capture(body.type, member)
    await _check_master(body)
    tx = await _sanitize_tx_foreign_keys(_tx_from(body))
    await validate(tx, item_costs={row["number"]: row for row in fresh["resources"]} if body.type == "material" and fresh else None)
    return _redact(tx, member)


@api.post("/transactions")
async def create_tx(body: DayIn, member: dict = Depends(all_active())):
    return await _save_day(body, member)


async def _replay_day(request, member):
    requests, entries = tables.daily_entry_requests, tables.transactions
    saved = await db.one(select(entries, requests.c.fingerprint)
        .join(requests, requests.c.transaction_id == entries.c.id)
        .where(requests.c.user_id == request["user_id"], requests.c.request_id == request["request_id"]))
    if saved and saved.pop("fingerprint") != request["fingerprint"]:
        raise HTTPException(409, "Use a new request ID after changing the entry.")
    return _redact(saved, member) if saved else None


async def _save_day(body: DayIn, member: dict, tx_id=None):
    _check_capture(body.type, member)
    entry_id = tx_id or new_id()
    request = None
    if body.request_id is not None:
        fields = body.model_dump(mode="json", exclude={"request_id", "entry_context_token"})
        fingerprint = sha256(json.dumps([tx_id, fields], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        request = {"user_id": member["user_id"], "request_id": str(body.request_id),
                   "fingerprint": fingerprint, "transaction_id": entry_id}
        replay = await _replay_day(request, member)
        if replay is not None:
            return replay

    fresh = await fresh_entry_selection(body, member)
    async with db.transaction():
        if request is not None:
            requests = tables.daily_entry_requests
            # The request reservation and its entry commit together. A second
            # writer with the same ID waits for the first transaction's result.
            claimed = await db.execute(pg_insert(requests).values(request)
                .on_conflict_do_nothing(index_elements=[requests.c.user_id, requests.c.request_id])
                .returning(requests.c.request_id))
            if claimed.scalar_one_or_none() is None:
                return await _replay_day(request, member)

        await lock_entry_scope(body)
        old = await _editable_day(tx_id, member) if tx_id else None
        reject_overlap(await entry_conflicts([body], only_weekly=True, excluded_id=tx_id))
        await _check_master(body)
        if old:
            return await _write_existing_entry(old, body, member, fresh)
        return await _write_new_entry(body, member, fresh, entry_id=entry_id)


async def _write_new_entry(body, member, fresh, *, weekly_entry_id=None, entry_id=None):
    tx_data = await _sanitize_tx_foreign_keys(_tx_from(body))
    tx = {"id": entry_id or new_id(), "ref": await next_ref({"labor": "LAB", "equipment": "EQP", "material": "MAT"}[body.type]), **tx_data,
          "created_by": member.get("name"), "created_by_id": member["user_id"], "submitted_by": member.get("name"),
          "submitted_by_id": member["user_id"], "created_at": now_iso(), "approvals": []}
    if weekly_entry_id is not None:
        tx["weekly_entry_id"] = weekly_entry_id
    settings = await _finalize(tx, body.action, member, item_costs={row["number"]: row for row in fresh["resources"]} if body.type == "material" and fresh else None)
    await db.execute(insert(tables.transactions).values(tx))
    if body.action == "submit":
        await save_entry_plan_links(tx, database=db)
    if tx["status"] == "approved":
        await _create_costs(tx, settings)
    await audit("transaction", tx["id"], f"created ({tx['status']})", member, {"ref": tx["ref"], "cost": tx["totals"]["cost"]})
    tx.pop("_id", None)
    return _redact(tx, member)


@api.put("/transactions/{tx_id}")
async def update_tx(tx_id: str, body: DayIn, member: dict = Depends(all_active())):
    return await _save_day(body, member, tx_id=tx_id)


async def _editable_day(tx_id, member):
    entries = tables.transactions
    old = await db.one(select(entries).where(entries.c.id == tx_id, entries.c.created_by_id == member["user_id"]))
    if not old:
        raise HTTPException(404, "Not found")
    if old.get("weekly_entry_id"):
        raise HTTPException(409, "Open the weekly entry to edit this day.")
    if old["status"] not in EDITABLE:
        raise HTTPException(409, "Only drafts or rejected entries can be edited")
    return old


async def _write_existing_entry(old, body, member, fresh):
    tx_id = old["id"]
    tx_data = await _sanitize_tx_foreign_keys(_tx_from(body))
    tx = {**old, **tx_data}
    if old["status"] == "rejected":
        tx["approvals"] = old.get("approvals", []) + [{"step": "resubmit", "decision": "restarted", "by": member.get("name"),
                                                       "role": member["role"], "at": now_iso(), "comment": "Approval chain restarted"}]
    settings = await _finalize(tx, body.action, member, item_costs={row["number"]: row for row in fresh["resources"]} if body.type == "material" and fresh else None)
    if tx["status"] != "rejected":
        tx["rejection_reason"] = None
    result = await db.execute(update(tables.transactions).where(tables.transactions.c.id == tx_id,
                              tables.transactions.c.status == old["status"]).values(tx))
    if not result.rowcount:
        raise HTTPException(409, "Entry was already actioned by someone else")
    await save_entry_plan_links(tx, previous=old, database=db)
    if tx["status"] == "approved":
        await _create_costs(tx, settings)
    await audit("transaction", tx_id, f"updated ({tx['status']})", member, {"cost": tx["totals"]["cost"]})
    return _redact(tx, member)


# ---------- Weekly capture ----------

class WeekIn(BaseModel):
    id: UUID
    request_id: UUID
    revision: int = Field(default=0, ge=0)
    week_start: date
    range_end: date | None = None
    preserve_unselected_days: bool = True
    action: Literal["draft", "submit"]
    days: list[TxIn] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_dates_and_scope(self):
        start = self.week_start
        if self.range_end is None and start.weekday() != 0:
            raise ValueError("Choose a week starting on a Monday")
        if self.range_end is not None and self.range_end < start:
            raise ValueError("To date must be on or after From date")
        dates = set()
        scope = entry_scope(self.days[0])
        for day in self.days:
            try:
                work_date = date.fromisoformat(day.date)
            except ValueError as exc:
                raise ValueError(f"{day.date}: choose a valid work date") from exc
            inside = start <= work_date <= self.range_end if self.range_end else 0 <= (work_date - start).days < 7
            if work_date.isoformat() != day.date or not inside:
                raise ValueError(f"{day.date}: work date must be inside the selected dates")
            if day.date in dates:
                raise ValueError(f"{day.date}: include each day only once")
            if entry_scope(day) != scope:
                raise ValueError("Use the same entry type, project, task, and crew for all selected dates")
            if not day.lines:
                raise ValueError(f"{day.date}: add a resource or leave the day out of the submission")
            dates.add(day.date)
            day.action = self.action
        self.days.sort(key=lambda day: day.date)
        return self


def _day_error(exc):
    return str(exc.detail.get("message", "Review this date.") if isinstance(exc.detail, dict) else exc.detail)


async def _read_week_selections(body, member):
    # WeekIn requires one project, task, crew and entry type for all dates.
    # Share only the date-independent Oracle checks within this request.
    from backend import entry_context as ec
    first = body.days[0]
    _check_capture(first.type, member)
    project = await db.one(select(tables.projects).where(tables.projects.c.number == first.project_number))
    if not _oracle_project(project):
        return [None] * len(body.days)
    limit = asyncio.Semaphore(3)

    async def read(day, adapter, verified):
        async with limit:
            try:
                return await fresh_entry_selection(day, member, adapter=adapter, verified_project=verified)
            except HTTPException as exc:
                return exc

    try:
        adapter = ec.adapter_for(member)
        async with ec.oracle_session(adapter):
            verified = await ec.read_week_project(adapter, project, first.type)
            try:
                return await ec._gather_reads(*(read(day, adapter, verified) for day in body.days))
            finally:
                for pending in verified.material_reads.values():
                    pending.cancel()
                await asyncio.gather(*verified.material_reads.values(), return_exceptions=True)
    except Exception as error:
        return [ec.public_failure(error)] * len(body.days)


def _weekly_error(day, exc):
    error = _day_error(exc)
    return HTTPException(exc.status_code, detail={
        "message": f"{day.date}: {error}",
        "days": [{"date": day.date, "entry": None, "error": error}],
    })


def _weekly_items(day, fresh):
    return {row["number"]: row for row in fresh["resources"]} if day.type == "material" and fresh else None


@api.post("/transactions/week/preview")
async def preview_week(body: WeekIn, member: dict = Depends(all_active())):
    _check_capture(body.days[0].type, member)
    week = await get_week(body.id)
    if week and week["created_by_id"] != member["user_id"]:
        raise HTTPException(404, "Week not found")
    check_week_scope(week, body)
    selections = await _read_week_selections(body, member)
    results = []
    preceding_entries = []
    async with db.transaction():
        conflicts = await entry_conflicts(body.days, week_id=body.id)
        for day, fresh in zip(body.days, selections):
            entry, error = None, None
            try:
                if isinstance(fresh, HTTPException):
                    raise fresh
                await _check_master(day)
                entry = await _sanitize_tx_foreign_keys(_tx_from(day))
                validation = await validate(entry, item_costs=_weekly_items(day, fresh),
                                            preceding_entries=preceding_entries)
                if body.action == "submit":
                    if validation["blocked"]:
                        error = "; ".join(_blocking_messages(validation))
                    else:
                        preceding_entries.append(entry)
                entry = _redact(entry, member)
            except HTTPException as exc:
                error = _day_error(exc)
            results.append({"date": day.date, "entry": entry, "error": error})
    return {"id": str(body.id), "week_start": body.week_start.isoformat(), "range_end": body.range_end, "days": results,
            "conflicts": conflicts, "valid": not conflicts and all(not day["error"] for day in results)}


@api.get("/transactions/week/{week_id}")
@database_unit
async def read_week(week_id: UUID, mine: bool = False, member: dict = Depends(all_active())):
    owner = member["user_id"] if mine or member["role"] in ("foreman", "store_manager") else None
    week = await get_week(week_id, owner=owner)
    if not week:
        raise HTTPException(404, "Week not found")
    days = await week_days(week_id)
    if member["role"] != "admin" and week["created_by_id"] != member["user_id"]:
        days = [day for day in days if day["status"] != "draft"]
    if not days:
        raise HTTPException(404, "Week not found")
    days = await attach_delivery(days, database=db, tables=tables)
    return week_view(week, days, member, _redact)


async def _check_week_request(week, body, member, fingerprint):
    if not week:
        if body.revision:
            raise HTTPException(409, "This week no longer exists. Reload it before saving.")
        return None
    if week["created_by_id"] != member["user_id"]:
        raise HTTPException(404, "Week not found")
    check_week_scope(week, body)
    if week["last_request_id"] == str(body.request_id):
        hashes = {fingerprint}
        if "preserve_unselected_days" not in body.model_fields_set:
            # Requests saved before the default changed remain replayable.
            hashes.add(request_fingerprint(body.model_copy(update={"preserve_unselected_days": False})))
        if week["request_hash"] not in hashes:
            raise HTTPException(409, "Use a new request ID after editing the week.")
        days = await attach_delivery(await week_days(body.id), database=db, tables=tables)
        return week_view(week, days, member, _redact)
    if week["revision"] != body.revision:
        raise HTTPException(409, "The week was changed in another tab. Open the saved week before making changes.")
    return None


@api.post("/transactions/week")
async def save_week(body: WeekIn, member: dict = Depends(all_active())):
    first = body.days[0]
    _check_capture(first.type, member)
    fingerprint = request_fingerprint(body)
    replay = await _check_week_request(await get_week(body.id), body, member, fingerprint)
    if replay is not None:
        return replay
    selections = await _read_week_selections(body, member)
    for day, fresh in zip(body.days, selections):
        if isinstance(fresh, HTTPException):
            raise _weekly_error(day, fresh)

    async with db.transaction():
        await lock_entry_scope(first)
        # INSERT serializes even a concurrent first use of the same ID from a
        # different scope. The ownership, scope and revision checks follow the lock.
        await db.execute(pg_insert(tables.weekly_entries).values(
            id=str(body.id), week_start=body.week_start.isoformat(),
            range_end=body.range_end.isoformat() if body.range_end else None,
            type=first.type, project_number=first.project_number, task_number=first.task_number,
            crew_id=first.crew_id or None, created_by_id=member["user_id"],
        ).on_conflict_do_nothing(index_elements=["id"]))
        week = await get_week(body.id, lock=True)
        replay = await _check_week_request(week, body, member, fingerprint)
        if replay is not None:
            return replay

        existing = {row["date"]: row for row in await week_days(body.id, lock=True)}
        dates = {day.date for day in body.days}
        if any(existing[day]["status"] not in EDITABLE for day in dates & existing.keys()):
            raise HTTPException(409, "Only draft or rejected days can be changed.")
        if week["submitted"] and dates - existing.keys() and not body.preserve_unselected_days:
            raise HTTPException(409, "Add new dates in a separate entry after the week has been submitted.")
        reject_overlap(await entry_conflicts(body.days, week_id=body.id))

        removable = [] if body.preserve_unselected_days else [
            row["id"] for day, row in existing.items() if day not in dates and row["status"] == "draft"
        ]
        if removable:
            await db.execute(delete(tables.transactions).where(tables.transactions.c.id.in_(removable)))
            for tx_id in removable:
                await audit("transaction", tx_id, "removed from weekly draft", member)
        for day, fresh in zip(body.days, selections):
            try:
                await _check_master(day)
                old = existing.get(day.date)
                if old:
                    await _write_existing_entry(old, day, member, fresh)
                else:
                    await _write_new_entry(day, member, fresh, weekly_entry_id=str(body.id))
            except HTTPException as exc:
                raise _weekly_error(day, exc)

        metadata = {
            "revision": week["revision"] + 1,
            "last_request_id": str(body.request_id),
            "request_hash": fingerprint,
            "submitted": week["submitted"] or body.action == "submit",
        }
        await db.execute(update(tables.weekly_entries).where(tables.weekly_entries.c.id == str(body.id)).values(metadata))
        days = await attach_delivery(await week_days(body.id), database=db, tables=tables)
        return week_view({**week, **metadata}, days, member, _redact)


@api.delete("/transactions/week/{week_id}/draft-days/{work_date}")
@database_unit
async def remove_week_draft(week_id: UUID, work_date: date, revision: int, member: dict = Depends(all_active())):
    week = await get_week(week_id, owner=member["user_id"], lock=True)
    if not week:
        raise HTTPException(404, "Entry sheet not found")
    if week["revision"] != revision:
        raise HTTPException(409, "The sheet changed in another tab. Open it again before removing a date.")
    rows = await week_days(week_id, lock=True)
    day = next((row for row in rows if row["date"] == work_date.isoformat()), None)
    if not day or day["status"] != "draft":
        raise HTTPException(409, "Only a saved draft date can be removed.")
    await db.execute(delete(tables.transactions).where(tables.transactions.c.id == day["id"]))
    await audit("transaction", day["id"], "removed from weekly draft", member)
    remaining = [row for row in rows if row["id"] != day["id"]]
    if not remaining:
        await db.execute(delete(tables.weekly_entries).where(tables.weekly_entries.c.id == str(week_id)))
        return {"days": []}
    metadata = {"revision": revision + 1, "last_request_id": None, "request_hash": None}
    await db.execute(update(tables.weekly_entries).where(tables.weekly_entries.c.id == str(week_id)).values(metadata))
    return week_view({**week, **metadata}, await attach_delivery(remaining, database=db, tables=tables), member, _redact)


def visible_entry_conditions(member, mine=False):
    tx = tables.transactions.c
    is_owner = tx.created_by_id == member["user_id"]
    if mine or member["role"] in OWN_ENTRY_ROLES:
        return [is_owner]
    if member["role"] != "admin":
        return [or_(tx.status != "draft", is_owner)]
    return []


@api.get("/transactions")
async def list_tx(type: Optional[str] = None, status: Optional[str] = None, project_number: Optional[str] = None,
                  mine: bool = False, task_number: Optional[str] = None, crew_id: Optional[str] = None, member: dict = Depends(all_active())):
    q = []
    if type:
        q.append(tables.transactions.c.type == type)
    if status:
        q.append(tables.transactions.c.status == status)
    if project_number:
        q.append(tables.transactions.c.project_number == project_number)
    if task_number:
        q.append(tables.transactions.c.task_number == task_number)
    if crew_id is not None:
        q.append(tables.transactions.c.crew_id == crew_id if crew_id else tables.transactions.c.crew_id.is_(None))
    q.extend(visible_entry_conditions(member, mine))
    rows = await db.all(select(tables.transactions).where(*q).order_by(tables.transactions.c['created_at'].desc()).limit(2000))
    return [_redact(tx, member) for tx in await attach_delivery(rows, database=db, tables=tables)]


@api.get("/transactions/{tx_id}")
@database_unit
async def get_tx(tx_id: str, mine: bool = False, member: dict = Depends(all_active())):
    q = [tables.transactions.c.id == tx_id, *visible_entry_conditions(member, mine)]
    tx = await db.one(select(tables.transactions).where(*q))
    if not tx:
        raise HTTPException(404, "Not found")
    await attach_delivery([tx], database=db, tables=tables)
    tx["audit"] = await db.all(select(tables.audit).where(tables.audit.c['entity_id'] == tx_id).order_by(tables.audit.c['at'].asc()).limit(500))
    tx["cost_transactions"] = [_erp_cost_view(row) for row in await db.all(
        select(tables.cost_transactions).where(tables.cost_transactions.c['transaction_id'] == tx_id).limit(500)
    )] if member["role"] != "foreman" else []
    return _redact(tx, member)


# ---------- Approvals ----------
def approval_conditions(member, statuses):
    tx = tables.transactions
    conditions = [tx.c.status.in_(statuses)]
    if member["role"] != "admin":
        conditions.append(tx.c.submitted_by_id.is_distinct_from(member["user_id"]))
    return conditions


async def visible_approval_conditions(member):
    settings = await get_settings()
    statuses = [status for status in PENDING if member["role"] in step_roles(status, settings)]
    return approval_conditions(member, statuses)


@api.get("/approvals")
@database_unit
async def approvals(member: dict = Depends(require_role(*APPROVERS))):
    conditions = await visible_approval_conditions(member)
    return await db.all(select(tables.transactions).where(*conditions)
                        .order_by(tables.transactions.c.submitted_at.asc()).limit(2000))


@api.get("/my-work")
async def my_work(member: dict = Depends(all_active())):
    tx, cost = tables.transactions, tables.cost_transactions
    project, task, crew = tables.projects, tables.tasks, tables.crews
    labels = tx.outerjoin(project, project.c.number == tx.c.project_number).outerjoin(
        task, (task.c.project_number == tx.c.project_number) & (task.c.number == tx.c.task_number)
    ).outerjoin(crew, crew.c.id == tx.c.crew_id)
    activity_log = tables.audit
    latest_edit = select(func.max(activity_log.c.at)).where(activity_log.c.entity == "transaction",
        activity_log.c.entity_id == tx.c.id).correlate(tx).scalar_subquery()
    activity = func.greatest(tx.c.posted_at, tx.c.approved_at, tx.c.submitted_at, latest_edit, tx.c.created_at)
    role, user_id = member["role"], member["user_id"]
    columns = (tx.c.id, tx.c.ref, tx.c.type, tx.c.status, tx.c.date, tx.c.project_number,
               tx.c.task_number, tx.c.weekly_entry_id, tx.c.crew_id, project.c.name.label("project_name"),
               task.c.name.label("task_name"), crew.c.name.label("crew_name"), activity.label("last_activity_at"))
    own = tx.c.created_by_id == user_id
    capture = tx.c.type.in_([kind for kind, roles in CAPTURE.items() if role in roles])
    group = func.coalesce(tx.c.weekly_entry_id, tx.c.id)
    latest_drafts = select(*columns).select_from(labels).where(own, capture, tx.c.status.in_(("draft", "rejected"))) \
        .distinct(group).order_by(group, activity.desc(), tx.c.date.desc()).subquery()
    drafts = select(latest_drafts).order_by(latest_drafts.c.last_activity_at.desc(), latest_drafts.c.id).limit(8)
    recent = select(*columns).select_from(labels).where(own, tx.c.status.in_([*PENDING, "approved", "posted"])) \
        .order_by(tx.c.submitted_at.desc(), tx.c.id).limit(5)
    plan = tables.plans
    last_plan = func.max(plan.c.published_at)
    planned = select(project.c.number, project.c.name, project.c.source, project.c.erp_id).join(
        plan, plan.c.project_number == project.c.number).where(plan.c.created_by_id == user_id, plan.c.status == "published") \
        .group_by(project.c.id).order_by(last_plan.desc().nulls_last(), project.c.number).limit(12)

    def as_array(query, name):
        rows = query.subquery(name)
        return select(func.coalesce(func.jsonb_agg(func.to_jsonb(rows.table_valued())), literal([], JSONB))) \
            .select_from(rows).scalar_subquery()

    counts = null()
    approver_role = null()
    if role in APPROVERS:
        pending_counts = select(tx.c.status, func.count().label("count")) \
            .where(*approval_conditions(member, PENDING)).group_by(tx.c.status)
        counts = as_array(pending_counts, "mine_approval_counts")
        approver_role = select(func.jsonb_build_object("special_approver_role", tables.settings.c.special_approver_role)) \
            .where(tables.settings.c.id == "global").scalar_subquery()
    attention = select(func.count()).select_from(cost).where(cost.c.status == "error").scalar_subquery() if role in ERP_ROLES else null()
    snapshot = await db.scalar(select(func.jsonb_build_object("drafts", as_array(drafts, "mine_drafts"),
        "recent", as_array(recent, "mine_recent"), "planned_projects", as_array(planned, "mine_planned_projects"),
        "counts", counts, "special_approver", approver_role, "attention", attention)))
    settings = snapshot["special_approver"] or DEFAULT_SETTINGS
    approvals_count = sum(row["count"] for row in snapshot["counts"]
                          if role in step_roles(row["status"], settings)) if role in APPROVERS else None
    return {"drafts": snapshot["drafts"], "recent": await attach_delivery(snapshot["recent"], database=db, tables=tables),
            "planned_projects": snapshot["planned_projects"],
            "approvals": approvals_count, "oracle_attention": snapshot["attention"]}


@api.get("/approvals/history")
async def approval_history(type: Literal["labor", "equipment", "material"] | None = None,
                           offset: int = Query(0, ge=0), member: dict = Depends(require_role(*APPROVERS))):
    log, entry = tables.audit, tables.transactions
    conditions = [log.c.entity == "transaction",
                  or_(log.c.action.like("approved %"), log.c.action.like("rejected at %"))]
    all_decisions = member["role"] == "admin"
    if not all_decisions:
        conditions.append(log.c.by_id == member["user_id"])
    if type:
        conditions.append(entry.c.type == type)
    page_size = 50
    rows = await db.all(select(log.c.id, log.c.action, log.c.by, log.c.at, entry.c.id.label("transaction_id"),
                               entry.c.ref, entry.c.date, entry.c.type, entry.c.project_number, entry.c.task_number)
                        .join(entry, entry.c.id == log.c.entity_id).where(*conditions)
                        .order_by(log.c.at.desc(), log.c.id.desc()).offset(offset).limit(page_size + 1))
    for row in rows[:page_size]:
        decision, _, stage = row.pop("action").partition(" ")
        # The existing events store "approved <step> -> <next>" or "rejected at <step>".
        row["decision"] = decision
        row["step"] = stage.split(" -> ", 1)[0] if decision == "approved" else stage.removeprefix("at ")
    return {"rows": rows[:page_size], "scope": "all" if all_decisions else "mine",
            "previous_offset": max(0, offset - page_size) if offset else None,
            "next_offset": offset + page_size if len(rows) > page_size else None}


class DecisionIn(BaseModel):
    comment: str = ""


@api.post("/transactions/{tx_id}/approve")
@database_unit
async def approve(tx_id: str, body: DecisionIn, member: dict = Depends(require_role(*APPROVERS))):
    s = await get_settings(lock=True)
    tx = await db.one(select(tables.transactions).where(tables.transactions.c['id'] == tx_id))
    if not tx or tx["status"] not in PENDING:
        raise HTTPException(404, "Not pending")
    if member["role"] not in step_roles(tx["status"], s):
        raise HTTPException(403, "Not your approval step")
    if tx.get("submitted_by_id") == member["user_id"] and member["role"] != "admin":
        raise HTTPException(403, "You cannot approve your own entry")
    if tx.get("weekly_entry_id"):
        raise HTTPException(409, "Approve this day from the weekly entry review.")
    return await _approve_tx(tx, body, member, s)


async def _approve_tx(tx, body, member, settings):
    active_source = settings["rate_source"].get(tx["type"])
    submitted_source = tx.get("validation", {}).get("rate_source")
    if submitted_source is not None and submitted_source != active_source:
        raise HTTPException(409, "The pricing setting changed after this entry was submitted. Return it for review and resubmission.")
    problems = missing_rate_errors(tx, active_source)
    if problems:
        raise HTTPException(422, " ".join(problems) + " Return the entry for correction and resubmission.")
    tx_id = tx["id"]
    step = tx["status"]
    new_status = next_status(tx)
    entry = {"step": step, "decision": "approved", "by": member.get("name"), "role": member["role"], "at": now_iso(), "comment": body.comment}
    upd = {"status": new_status, **({"approved_at": entry["at"]} if new_status == "approved" else {})}
    res = await db.execute(update(tables.transactions).where(tables.transactions.c.id == tx_id,
                           tables.transactions.c.status == step).values(**upd, approvals=tx["approvals"] + [entry]))
    if not res.rowcount:
        raise HTTPException(409, "Entry was already actioned by someone else")
    tx = await db.one(select(tables.transactions).where(tables.transactions.c['id'] == tx_id))
    if new_status == "approved":
        await _create_costs(tx, settings)
    await audit("transaction", tx_id, f"approved {step} -> {new_status}", member, {"comment": body.comment}, at=entry["at"])
    return tx


class RejectIn(BaseModel):
    reason: str = Field(min_length=3)


@api.post("/transactions/{tx_id}/reject")
@database_unit
async def reject(tx_id: str, body: RejectIn, member: dict = Depends(require_role(*APPROVERS))):
    s = await get_settings()
    tx = await db.one(select(tables.transactions).where(tables.transactions.c['id'] == tx_id))
    if not tx or tx["status"] not in PENDING:
        raise HTTPException(404, "Not pending")
    if member["role"] not in step_roles(tx["status"], s):
        raise HTTPException(403, "Not your approval step")
    if tx.get("weekly_entry_id"):
        raise HTTPException(409, "Reject this day from the weekly entry review.")
    return await _reject_tx(tx, body, member)


async def _reject_tx(tx, body, member):
    tx_id = tx["id"]
    step = tx["status"]
    entry = {"step": step, "decision": "rejected", "by": member.get("name"), "role": member["role"], "at": now_iso(), "comment": body.reason}
    res = await db.execute(update(tables.transactions).where(tables.transactions.c.id == tx_id,
                           tables.transactions.c.status == step).values(status="rejected",
                           rejection_reason=body.reason, approvals=tx["approvals"] + [entry]))
    if not res.rowcount:
        raise HTTPException(409, "Entry was already actioned by someone else")
    await audit("transaction", tx_id, f"rejected at {step}", member, {"reason": body.reason}, at=entry["at"])
    return await db.one(select(tables.transactions).where(tables.transactions.c['id'] == tx_id))


class WeekApprovalDecision(BaseModel):
    step: Literal["pending_step1", "pending_special", "pending_step2"]
    transaction_ids: set[str] = Field(min_length=1)


class WeekApprovalIn(WeekApprovalDecision, DecisionIn):
    pass


class WeekRejectionIn(WeekApprovalDecision, RejectIn):
    pass


async def _decide_week(week_id, body, member, *, approve_days):
    week = await get_week(week_id, lock=True)
    if not week:
        raise HTTPException(404, "Week not found")
    rows = await week_days(week_id, lock=True)
    selected = [row for row in rows if row["id"] in body.transaction_ids]
    if len(selected) != len(body.transaction_ids) or any(row["status"] != body.step for row in selected):
        raise HTTPException(409, "The selected days changed. Reload the approval list before continuing.")
    if member["role"] != "admin" and any(row["submitted_by_id"] == member["user_id"] for row in selected):
        raise HTTPException(403, "You cannot action your own entry")
    settings = await get_settings(lock=approve_days)
    if member["role"] not in step_roles(body.step, settings):
        raise HTTPException(403, "Not your approval step")
    for day in selected:
        if approve_days:
            await _approve_tx(day, body, member, settings)
        else:
            await _reject_tx(day, body, member)
    return week_view(week, await week_days(week_id), member, _redact)


@api.post("/transactions/week/{week_id}/approve")
@database_unit
async def approve_week(week_id: UUID, body: WeekApprovalIn, member: dict = Depends(require_role(*APPROVERS))):
    return await _decide_week(week_id, body, member, approve_days=True)


@api.post("/transactions/week/{week_id}/reject")
@database_unit
async def reject_week(week_id: UUID, body: WeekRejectionIn, member: dict = Depends(require_role(*APPROVERS))):
    return await _decide_week(week_id, body, member, approve_days=False)


# ---------- Dashboard / reports ----------
@api.get("/reports/published-plans")
async def list_progress_plans(project_number: str, member: dict = Depends(require_role(*PROGRESS_ROLES))):
    plan, task, crew = tables.plans, tables.tasks, tables.crews
    return await db.all(published_plans(member).with_only_columns(
        plan.c.id, plan.c.kind, plan.c.task_number, task.c.name.label("task_name"),
        plan.c.start_date, plan.c.end_date, plan.c.shift, crew.c.name.label("crew_name"),
    ).select_from(plan).join(task, and_(task.c.project_number == plan.c.project_number, task.c.number == plan.c.task_number))
        .outerjoin(crew, crew.c.id == plan.c.crew_id).where(plan.c.project_number == project_number)
        .order_by(plan.c.start_date.desc(), plan.c.task_number, plan.c.id))


@api.get("/reports/published-plans/{plan_id}/progress")
async def get_plan_progress(plan_id: str, member: dict = Depends(require_role(*PROGRESS_ROLES))):
    baseline = tables.plan_cost_baselines
    query = published_plans(member).where(tables.plans.c.id == plan_id).outerjoin(
        baseline, baseline.c.plan_id == tables.plans.c.id).add_columns(baseline.c.details.label("baseline_details"))
    if member["role"] in PROGRESS_COST_ROLES:
        query = query.add_columns(baseline.c.costs)
    plan = await db.one(query)
    if not plan:
        raise HTTPException(404, "Choose a published plan to view progress.")
    return await plan_progress(plan, member, database=db)


@api.get("/reports/published-plans/{plan_id}/entries")
async def list_plan_entries(plan_id: str, group: str | None = None, needs_review: bool = False,
                            offset: int = Query(0, ge=0), member: dict = Depends(require_role(*PROGRESS_ROLES))):
    plan = await db.one(published_plans(member).where(tables.plans.c.id == plan_id))
    if not plan:
        raise HTTPException(404, "Choose a published plan to view entries.")
    return await progress_entries(plan, member, group, needs_review, offset, database=db)


@api.get("/dashboard")
@database_unit
async def dashboard(project_number: Optional[str] = None, member: dict = Depends(all_active())):
    role = member["role"]
    own_entries = role in OWN_ENTRY_ROLES
    show_cost = role != "foreman"
    snapshot = await db.scalar(dashboard_snapshot_query(
        project_number, PENDING, owner_id=member["user_id"] if own_entries else None,
        show_cost=show_cost, show_queue=role in ERP_ROLES,
    ))
    warn = snapshot["warning_pct"] if snapshot["warning_pct"] is not None else DEFAULT_SETTINGS["budget_warning_pct"]
    summaries = snapshot["summaries"]
    material = {(r["project_number"], r["task_number"], r["item_number"]): r
                for r in snapshot["material"]}
    usage = {(r["project_number"], r["task_number"], r["type"]): r for r in summaries}
    budgets = snapshot["budgets"]
    rows = []
    for b in budgets:
        if b["resource_type"] == "material":
            actuals = material.get((b["project_number"], b["task_number"], b["item_number"]), {})
        else:
            actuals = usage.get((b["project_number"], b["task_number"], b["resource_type"]), {})
        actual, cost = actuals.get("qty", 0), actuals.get("cost", 0)
        pct = actual / b["qty"] * 100 if b["qty"] else 0
        rows.append({**b, "actual": round(actual, 2), "actual_cost": None if own_entries else round(cost, 2), "pct": round(pct, 1),
                     "status": "stopped" if pct > 100 else "warning" if pct >= warn else "ok"})
    types = ("labor", "equipment", "material")
    return {
        "scope": "mine" if own_entries else "all",
        "rows": rows,
        "cost_by_type": {t: round(sum(x["cost"] for x in summaries if x["type"] == t), 2) for t in types} if show_cost else {},
        "entries_by_type": {t: sum(x["entry_count"] for x in summaries if x["type"] == t) for t in types},
        "kpis": {
            "actual_cost": round(sum(t["cost"] for t in summaries), 2) if show_cost else None,
            "approved_cost": round(sum(t["approved_cost"] for t in summaries), 2) if show_cost else None,
            "pending_cost": round(sum(t["pending_cost"] for t in summaries), 2) if show_cost else None,
            "entry_count": sum(t["entry_count"] for t in summaries),
            "approved_count": sum(t["approved_count"] for t in summaries),
            "pending_count": sum(t["pending_count"] for t in summaries),
            "flagged_count": sum(t["flagged_count"] for t in summaries),
            "erp_queue": snapshot["queued"],
            "over_budget": sum(1 for r in rows if r["status"] == "stopped"),
        },
    }


@api.get("/dashboard/entries")
@database_unit
async def dashboard_entries(
    status_group: Literal["active", "approved", "pending"],
    project_number: str | None = None, task_number: str | None = None,
    type: Literal["labor", "equipment", "material"] | None = None, item_number: str | None = None,
    actionable_only: bool = False, flagged_only: bool = False,
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    member: dict = Depends(require_role(*DASHBOARD_DETAIL_ROLES)),
):
    tx = tables.transactions.c
    if item_number and type != "material":
        raise HTTPException(422, "Choose Material for an item breakdown.")
    if (actionable_only or flagged_only) and status_group != "pending":
        raise HTTPException(422, "Choose Pending approval for approval filters.")
    conditions = [*active_conditions(), *visible_entry_conditions(member)]
    for column, value in ((tx.project_number, project_number), (tx.task_number, task_number), (tx.type, type)):
        if value:
            conditions.append(column == value)
    if status_group != "active":
        conditions.append(tx.status.in_(PENDING if status_group == "pending" else APPROVED_STATES))
    if flagged_only:
        conditions.append(special_approval_flag())
    if actionable_only:
        if member["role"] not in APPROVERS:
            raise HTTPException(403, "This role cannot approve entries.")
        conditions.extend(await visible_approval_conditions(member))
    result = await db.scalar(dashboard_entries_query(
        conditions, item_number=item_number, show_cost=member["role"] != "foreman", offset=offset, limit=limit,
    ))
    if status_group == "approved":
        await attach_delivery(result["rows"], database=db, tables=tables)
    summary = result["summary"]
    if summary["total_cost"] is not None:
        summary["total_cost"] = round(summary["total_cost"], 2)
    return result


@api.get("/audit")
async def audit_log(member: dict = Depends(require_role("admin", "cost_controller"))):
    return await db.all(select(tables.audit).order_by(tables.audit.c['at'].desc()).limit(500))


# ---------- Setup ----------
class SettingsIn(BaseModel):
    rate_source: dict[str, Literal["app", "erp"]] | None = None
    budget_behavior: Literal["warning", "stop"]
    budget_warning_pct: float = Field(ge=1, le=100)
    tolerance_pct: dict[str, float]
    tolerance_behavior: Literal["warning", "stop"]
    auto_approval: Literal["off", "step1", "full"]
    special_hour_types: list[str]
    special_on_wastage: bool
    special_approver_role: Literal["cost_controller", "project_manager", "admin"]
    oracle: dict


@api.get("/settings")
async def get_settings_route(member: dict = Depends(require_role("admin"))):
    return await get_settings()


@api.put("/settings")
@database_unit
async def put_settings(body: SettingsIn, member: dict = Depends(require_role("admin"))):
    values = body.model_dump(exclude_none=True)
    current = await db.one(select(tables.settings).where(tables.settings.c.id == "global").with_for_update())
    values.setdefault("rate_source", (current or DEFAULT_SETTINGS)["rate_source"])
    # These mappings have their own editor. A stale Setup form must not erase
    # changes made by a Cost Controller on the ERP Integration screen.
    for key in ("nonlabor_routes", "resource_mappings"):
        values["oracle"].pop(key, None)
        if key in ((current or {}).get("oracle") or {}):
            values["oracle"][key] = current["oracle"][key]
    await db.execute(pg_insert(tables.settings).values(id="global", **values)
                     .on_conflict_do_update(index_elements=["id"], set_=values))
    await audit("settings", "global", "updated", member, body.model_dump())
    return await get_settings()


class RateSourceIn(BaseModel):
    source: Literal["app", "erp"]


@api.patch("/settings/rate-source/{resource_type}")
@database_unit
async def update_rate_source(resource_type: Literal["labor", "equipment"], body: RateSourceIn,
                             member: dict = Depends(require_role("admin"))):
    settings = tables.settings
    current = await db.one(select(settings).where(settings.c.id == "global").with_for_update())
    if current is None:
        raise HTTPException(409, "Open Setup and save the system settings before changing the rate source.")
    sources = {**current["rate_source"], resource_type: body.source}
    if sources == current["rate_source"]:
        return {"rate_source": sources}
    await db.execute(update(settings).where(settings.c.id == "global").values(rate_source=sources))
    await audit("settings", "global", "rate source changed", member, {"resource_type": resource_type, "source": body.source})
    return {"rate_source": sources}


@api.get("/rate-cards")
async def rate_cards(member: dict = Depends(require_role("admin", "master_data_admin", "cost_controller", "project_manager"))):
    return await db.all(select(tables.rate_cards).limit(5000))


class RatePeriod(BaseModel):
    effective_from: str = "2026-01-01"
    effective_to: Optional[str] = None

    @model_validator(mode="after")
    def validate_period(self):
        try:
            start = date.fromisoformat(self.effective_from)
            end = date.fromisoformat(self.effective_to) if self.effective_to else None
        except ValueError as error:
            raise ValueError("Use a valid effective date") from error
        if end and end < start:
            raise ValueError("The end date must be on or after the effective date")
        self.effective_from = start.isoformat()
        self.effective_to = end.isoformat() if end else None
        return self


class RateIn(RatePeriod):
    resource_type: Literal["labor", "equipment"]
    key: str = Field(min_length=1)
    hour_type: str
    base_rate: float = Field(ge=0)
    multiplier: float = Field(default=1.0, ge=0)
    premium: float = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_key(self):
        self.key = self.key.strip()
        if not self.key:
            raise ValueError("Choose a grade, class, or resource key")
        return self


def rate_scope(rate):
    return (rate["resource_type"], rate["key"], rate["hour_type"])


async def lock_rate_scopes(*scopes):
    for scope in sorted(set(scopes)):
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(json.dumps(scope), 714241))))


async def check_rate_window(values, excluded_id=None):
    rate = tables.rate_cards
    conditions = [rate.c.resource_type == values["resource_type"], rate.c.key == values["key"], rate.c.hour_type == values["hour_type"],
                  or_(rate.c.effective_to.is_(None), rate.c.effective_to >= values["effective_from"])]
    if excluded_id:
        conditions.append(rate.c.id != excluded_id)
    if values["effective_to"]:
        conditions.append(rate.c.effective_from <= values["effective_to"])
    if await db.one(select(rate.c.id).where(*conditions)):
        raise HTTPException(409, "This rate overlaps another effective rate for the same key and hour type.")


async def rate_in_use(rate, *, after=None):
    tx = tables.transactions
    code = {"hour_type": rate["hour_type"]}
    legacy_key = {"resource_number": rate["key"][4:]} if rate["key"].startswith("RES:") else {"rate_key": rate["key"]}
    legacy = [tx.c.date >= rate["effective_from"], tx.c.lines.contains([{**code, **legacy_key}])]
    if rate.get("effective_to"):
        legacy.append(tx.c.date <= rate["effective_to"])
    condition = or_(tx.c.lines.contains([{"rate_card_id": rate["id"]}]), and_(*legacy))
    return await db.one(select(tx.c.id).where(tx.c.type == rate["resource_type"],
        *([tx.c.date > after] if after else []), tx.c.status.in_([*PENDING, "approved", "posted"]), condition)) is not None


async def require_active_rate_hour(resource_type, hour_type):
    hours = tables.hour_types
    if not await db.one(select(hours.c.id).where(hours.c.resource_type == resource_type,
            hours.c.code == hour_type, hours.c.active.is_(True)).with_for_update(read=True)):
        raise HTTPException(422, "Choose an active hour type for this resource.")


@api.post("/rate-cards")
@database_unit
async def add_rate(body: RateIn, replaces: str | None = None, member: dict = Depends(require_role("admin", "master_data_admin"))):
    values = body.model_dump()
    await lock_rate_scopes(rate_scope(values))
    await require_active_rate_hour(body.resource_type, body.hour_type)
    table = tables.rate_cards
    if replaces:
        old = await db.one(select(table).where(table.c.id == replaces).with_for_update())
        if (not old or rate_scope(old) != rate_scope(values) or body.effective_from <= old["effective_from"]
                or old.get("effective_to") and body.effective_from > old["effective_to"]):
            raise HTTPException(409, "Choose a later start date inside the rate's current period.")
        end = (date.fromisoformat(body.effective_from) - timedelta(days=1)).isoformat()
        if await rate_in_use(old, after=end):
            raise HTTPException(409, "Choose a start date after the work already priced by this rate.")
        await db.execute(update(table).where(table.c.id == replaces).values(effective_to=end))
        await audit("rate_card", replaces, "rate period closed", member, {"effective_to": end})
    await check_rate_window(values)
    doc = {"id": new_id(), **values}
    await db.execute(insert(table).values(doc))
    await audit("rate_card", doc["id"], "created", member, body.model_dump())
    doc.pop("_id", None)
    return doc


@api.put("/rate-cards/{rid}")
@database_unit
async def update_rate(rid: str, body: RateIn, member: dict = Depends(require_role("admin", "master_data_admin"))):
    table = tables.rate_cards
    query = select(table).where(table.c.id == rid)
    current = await db.one(query)
    if current is None:
        raise HTTPException(404, "Not found")
    values = body.model_dump()
    await lock_rate_scopes(rate_scope(current), rate_scope(values))
    locked = await db.one(query.with_for_update())
    if not locked or locked != current:
        raise HTTPException(409, "The rate changed. Refresh it before editing.")
    changed = {key for key, value in values.items() if value != current[key]}
    if changed - {"effective_to"} and await rate_in_use(current):
        raise HTTPException(409, "This rate is used by an entry. Add a new effective rate to preserve history.")
    if changed & {"resource_type", "hour_type"}:
        await require_active_rate_hour(body.resource_type, body.hour_type)
    if values["effective_to"] and (not current["effective_to"] or values["effective_to"] < current["effective_to"]):
        if await rate_in_use(current, after=values["effective_to"]):
            raise HTTPException(409, "Choose an end date that covers the work already priced by this rate.")
    await check_rate_window(values, excluded_id=rid)
    await db.execute(update(table).where(table.c.id == rid).values(**values))
    await audit("rate_card", rid, "updated", member, values)
    return {**current, **values}


@api.delete("/rate-cards/{rid}")
@database_unit
async def delete_unused_rate(rid: str, member: dict = Depends(require_role("admin", "master_data_admin"))):
    table = tables.rate_cards
    query = select(table).where(table.c.id == rid)
    current = await db.one(query)
    if not current:
        raise HTTPException(404, "Rate not found")
    await lock_rate_scopes(rate_scope(current))
    if await db.one(query.with_for_update()) != current:
        raise HTTPException(409, "The rate changed. Refresh it before deleting.")
    if await rate_in_use(current):
        raise HTTPException(409, "This rate has been used. Set an end date to retire it.")
    await db.execute(delete(table).where(table.c.id == rid))
    await audit("rate_card", rid, "unused rate deleted", member, {"key": current["key"], "hour_type": current["hour_type"]})
    return {"deleted": True}


class BonusRateIn(RatePeriod):
    bonus_type: str = Field(min_length=1, max_length=100)
    basis: Literal["per_day", "per_occurrence", "per_hour"]
    amount: float = Field(ge=0)


class NewBonusRate(BonusRateIn):
    create_type: bool = False


def bonus_scope(label):
    return ("bonus", label.lower(), "")


def bonus_lookup(label):
    lookup = tables.lookups
    return select(lookup).where(lookup.c.type == "BONUS_TYPE", func.lower(lookup.c.meaning) == label.lower())


async def bonus_rate_in_use(rate, *, after=None, include_drafts=False):
    tx = tables.transactions
    legacy = [tx.c.bonuses.contains([{"bonus_type": rate["bonus_type"]}]), tx.c.date >= rate["effective_from"]]
    if rate["effective_to"]:
        legacy.append(tx.c.date <= rate["effective_to"])
    used = select(tx.c.id).where(tx.c.type == "labor", or_(
        tx.c.bonuses.contains([{"bonus_rate_id": rate["id"]}]), and_(*legacy)))
    if not include_drafts:
        used = used.where(tx.c.status.in_([*PENDING, "approved", "posted"]))
    if after:
        used = used.where(tx.c.date > after)
    return await db.one(used.limit(1)) is not None


async def lock_bonus_rate(rid, new_label=None):
    query = select(tables.bonus_rates).where(tables.bonus_rates.c.id == rid)
    current = await db.one(query)
    if not current:
        raise HTTPException(404, "Bonus rate not found.")
    await lock_rate_scopes(bonus_scope(current["bonus_type"]), bonus_scope(new_label or current["bonus_type"]))
    if await db.one(query.with_for_update()) != current:
        raise HTTPException(409, "The bonus rate changed. Refresh it and try again.")
    return current


async def check_bonus_window(values, excluded_id=None):
    bonus = tables.bonus_rates
    query = select(bonus.c.id).where(func.lower(bonus.c.bonus_type) == values["bonus_type"].lower(),
        or_(bonus.c.effective_to.is_(None), bonus.c.effective_to >= values["effective_from"]))
    if values["effective_to"]:
        query = query.where(bonus.c.effective_from <= values["effective_to"])
    if excluded_id:
        query = query.where(bonus.c.id != excluded_id)
    overlap = await db.one(query.order_by(bonus.c.effective_from, bonus.c.id).limit(1))
    if overlap:
        raise HTTPException(409, {"message": "This period overlaps an existing bonus rate. Edit that rate or choose other dates.",
                                  "rate_id": overlap["id"]})


@api.post("/bonus-rates")
@database_unit
async def add_bonus_rate(body: NewBonusRate, member: dict = Depends(require_role("admin", "master_data_admin"))):
    values = body.model_dump(exclude={"create_type"})
    label = " ".join(body.bonus_type.split())
    if not label:
        raise HTTPException(422, "Enter a name for the bonus type.")
    values["bonus_type"] = label
    await lock_rate_scopes(bonus_scope(label))
    if body.create_type:
        bonus = tables.bonus_rates
        lookup = tables.lookups
        if await db.one(bonus_lookup(label).limit(1)) or await db.one(select(bonus.c.id).where(
                func.lower(bonus.c.bonus_type) == label.lower()).limit(1)):
            raise HTTPException(409, "This bonus type already exists. Choose it from the list.")
        lookup_id = new_id()
        await db.execute(insert(lookup).values(id=lookup_id, type="BONUS_TYPE", code=lookup_id, meaning=label))
        await audit("lookups", lookup_id, "created", member, {"meaning": label, "type": "BONUS_TYPE"})
    else:
        # Keep a single spelling for each type so entry selections match their rates.
        existing = await db.one(bonus_lookup(label).order_by(tables.lookups.c.id).limit(1))
        if existing:
            values["bonus_type"] = existing["meaning"]
        else:
            bonus = tables.bonus_rates
            existing_rate = await db.one(select(bonus.c.bonus_type).where(func.lower(bonus.c.bonus_type) == label.lower())
                                         .order_by(bonus.c.effective_from, bonus.c.id).limit(1))
            if existing_rate:
                values["bonus_type"] = existing_rate["bonus_type"]
    await check_bonus_window(values)
    doc = {"id": new_id(), **values}
    await db.execute(insert(tables.bonus_rates).values(dict(doc)))
    await audit("bonus_rate", doc["id"], "created", member, values)
    return doc


@api.put("/bonus-rates/{rid}")
@database_unit
async def update_bonus_rate(rid: str, body: BonusRateIn, member: dict = Depends(require_role("admin", "master_data_admin"))):
    bonus = tables.bonus_rates
    label = " ".join(body.bonus_type.split())
    if not label:
        raise HTTPException(422, "Enter a name for the bonus type.")
    current = await lock_bonus_rate(rid, label)
    values = {**body.model_dump(), "bonus_type": label}
    changed = {key for key, value in values.items() if current[key] != value}
    old_label = current["bonus_type"]
    if "bonus_type" in changed:
        same_type = func.lower(bonus.c.bonus_type) == old_label.lower()
        if label.lower() != old_label.lower() and (
            await db.one(bonus_lookup(label).limit(1))
            or await db.one(select(bonus.c.id).where(func.lower(bonus.c.bonus_type) == label.lower()).limit(1))
        ):
            raise HTTPException(409, "That bonus type name is already in use.")
        for rate in await db.all(select(bonus).where(same_type)):
            if await bonus_rate_in_use(rate, include_drafts=True):
                raise HTTPException(409, "This bonus type is used in an entry. Keep its name and create a new bonus type.")
        lookups = await db.all(bonus_lookup(old_label))
        if len(lookups) > 1 or any(row.get("source") == "oracle" for row in lookups):
            raise HTTPException(409, "Manage this bonus type in Master Data before renaming its rates.")
        if lookups:
            lookup_id = lookups[0]["id"]
            await db.execute(update(tables.lookups).where(tables.lookups.c.id == lookup_id).values(meaning=label))
            await audit("lookups", lookup_id, "renamed", member, {"previous": old_label, "meaning": label})
        await db.execute(update(bonus).where(same_type, bonus.c.id != rid).values(bonus_type=label))
    elif changed - {"effective_to"} and await bonus_rate_in_use(current):
        raise HTTPException(409, "This bonus rate is part of submitted work. Preserve its covered dates and add a later rate.")
    if values["effective_to"] and (not current["effective_to"] or values["effective_to"] < current["effective_to"]):
        if await bonus_rate_in_use(current, after=values["effective_to"]):
            raise HTTPException(409, "Choose an end date that covers the work already priced by this bonus rate.")
    await check_bonus_window(values, excluded_id=rid)
    await db.execute(update(bonus).where(bonus.c.id == rid).values(values))
    await audit("bonus_rate", rid, "updated", member, values)
    return {**current, **values}


@api.delete("/bonus-rates/{rid}")
@database_unit
async def delete_bonus_rate(rid: str, member: dict = Depends(require_role("admin", "master_data_admin"))):
    current = await lock_bonus_rate(rid)
    if await bonus_rate_in_use(current, include_drafts=True):
        raise HTTPException(409, "This bonus rate is used in an entry. Set an end date to retire it.")
    bonus = tables.bonus_rates
    label = current["bonus_type"]
    await db.execute(delete(bonus).where(bonus.c.id == rid))
    if not await db.one(select(bonus.c.id).where(func.lower(bonus.c.bonus_type) == label.lower()).limit(1)):
        # Lookups created by Rate Cards have an internal ID as their code.
        lookup = tables.lookups
        generated = await db.execute(delete(lookup).where(lookup.c.type == "BONUS_TYPE",
            lookup.c.id == lookup.c.code, func.lower(lookup.c.meaning) == label.lower()).returning(lookup.c.id))
        for lookup_id in generated.scalars():
            await audit("lookups", lookup_id, "deleted", member, {"meaning": label})
    await audit("bonus_rate", rid, "unused rate deleted", member, {"bonus_type": label})
    return {"deleted": True}


class HourTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    expenditure_type: str = Field(max_length=240)
    requires_reason: bool
    special_approval: bool | None = None
    active: bool | None = None


class NewHourType(HourTypeIn):
    resource_type: Literal["labor", "equipment"]
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,23}$")


@api.post("/hour-types", status_code=201)
@database_unit
async def add_hour_type(body: NewHourType, member: dict = Depends(require_role("admin"))):
    name, expenditure_type = body.name.strip(), body.expenditure_type.strip()
    if not name or not expenditure_type:
        raise HTTPException(422, "Enter a name and an Oracle expenditure type.")
    hours = tables.hour_types
    last = await db.scalar(select(func.coalesce(func.max(hours.c["order"]), 0)))
    row = {"id": new_id(), "resource_type": body.resource_type, "code": body.code, "name": name,
           "expenditure_type": expenditure_type, "requires_reason": body.requires_reason and body.resource_type == "equipment",
           "special_approval": bool(body.special_approval), "active": True, "custom": True, "order": last + 1}
    saved = await db.execute(pg_insert(hours).values(row).on_conflict_do_nothing(
        index_elements=[hours.c.resource_type, hours.c.code]).returning(hours.c.id))
    if saved.scalar_one_or_none() is None:
        raise HTTPException(409, "This hour type code is already in use for this resource.")
    await audit("hour_type", row["id"], "created", member, {"code": body.code, "resource_type": body.resource_type})
    return row


@api.put("/hour-types/{hid}")
@database_unit
async def update_hour_type(hid: str, body: HourTypeIn, member: dict = Depends(require_role("admin"))):
    current = await db.one(select(tables.hour_types).where(tables.hour_types.c.id == hid).with_for_update())
    if not current:
        raise HTTPException(404, "Not found")
    values = body.model_dump(exclude_none=True)
    values.update(name=body.name.strip(), expenditure_type=body.expenditure_type.strip())
    if not values["name"] or current["custom"] and not values["expenditure_type"]:
        raise HTTPException(422, "Enter a name and an Oracle expenditure type.")
    if current["code"] == "REG" and values.get("active") is False:
        raise HTTPException(409, "Keep Regular hours available for daily entry and planning.")
    await db.execute(update(tables.hour_types).where(tables.hour_types.c.id == hid).values(**values))
    await audit("hour_type", hid, "updated", member, values)
    return {**current, **values}


@api.delete("/hour-types/{hid}")
@database_unit
async def delete_hour_type(hid: str, member: dict = Depends(require_role("admin"))):
    hours = tables.hour_types
    current = await db.one(select(hours).where(hours.c.id == hid).with_for_update())
    if not current:
        raise HTTPException(404, "Hour type not found.")
    if not current["custom"]:
        raise HTTPException(409, "Built-in hour types cannot be deleted.")
    kind, code = current["resource_type"], current["code"]
    rates, tx, plans = tables.rate_cards, tables.transactions, tables.plans
    plan_lines = select(func.jsonb_array_elements(plans.c.lines).label("line")).where(plans.c.kind == "crew").subquery()
    used = select(or_(
        select(rates.c.id).where(rates.c.resource_type == kind, rates.c.hour_type == code).exists(),
        select(tx.c.id).where(tx.c.type == kind, tx.c.lines.contains([{"hour_type": code}])).exists(),
        select(plan_lines.c.line).where(plan_lines.c.line.op("->>")("resource_type") == kind,
            func.jsonb_exists(plan_lines.c.line.op("->")("hours"), code)).exists(),
    ))
    if await db.scalar(used):
        raise HTTPException(409, "This hour type is used in a rate, plan, or entry. Make it inactive instead.")
    await db.execute(delete(hours).where(hours.c.id == hid))
    await audit("hour_type", hid, "unused hour type deleted", member, {"code": code, "resource_type": kind})
    return {"deleted": True}


class ReasonIn(BaseModel):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    resource_type: Literal["equipment", "material"]


@api.post("/reason-codes")
@database_unit
async def add_reason(body: ReasonIn, member: dict = Depends(require_role("admin"))):
    if await db.one(select(tables.reason_codes).where(tables.reason_codes.c['code'] == body.code)):
        raise HTTPException(409, "Code already exists")
    doc = {"id": new_id(), **body.model_dump()}
    await db.execute(insert(tables.reason_codes).values(doc))
    doc.pop("_id", None)
    return doc


@api.delete("/reason-codes/{rid}")
@database_unit
async def del_reason(rid: str, member: dict = Depends(require_role("admin"))):
    await db.execute(delete(tables.reason_codes).where(tables.reason_codes.c['id'] == rid))
    return {"ok": True}


# ---------- ERP integration ----------
@api.get("/erp/status")
async def erp_status(member: dict = Depends(all_active()), summary: bool = False):
    a = get_adapter()
    if summary:
        return {"connected": a is not None}
    grouped = (select(tables.cost_transactions.c.status, func.count().label("count"),
        func.count().filter(*claimable_costs("error")).label("retryable"))
        .group_by(tables.cost_transactions.c.status).subquery("erp_totals"))
    batch = tables.erp_batches
    last_batch = select(func.to_jsonb(batch.table_valued())).order_by(batch.c.started_at.desc()).limit(1).scalar_subquery()
    snapshot = await db.scalar(select(func.jsonb_build_object(
        "totals", select(func.coalesce(func.jsonb_agg(func.to_jsonb(grouped.table_valued())), literal([], JSONB)))
            .select_from(grouped).scalar_subquery(),
        "last", last_batch,
    )))
    counts = dict.fromkeys(["queued", "processing", "sent", "imported", "error", "recorded", "sample"], 0)
    counts.update({row["status"]: row["count"] for row in snapshot["totals"] if row["status"] in counts})
    counts["retryable_error"] = next((row["retryable"] for row in snapshot["totals"] if row["status"] == "error"), 0)
    last = snapshot["last"]
    return {"connected": a is not None, "system": a.name if a else "Oracle Fusion PPM",
            "base_url": os.environ.get("ORACLE_FUSION_BASE", "") if member["role"] in ERP_ROLES else "",
            "counts": counts, "last_batch": _batch_view(last) if last else None, "env": ENV}


@api.post("/erp/test")
async def erp_test(member: dict = Depends(require_role(*ERP_ROLES))):
    a = get_adapter()
    if not a:
        raise HTTPException(400, "Oracle connection is not configured")
    try:
        return await a.test()
    except Exception as e:
        return {"ok": False, "status": 0, "message": str(e)[:300]}


class SyncIn(BaseModel):
    entities: list[Literal["projects", "tasks", "employees", "project_team_members", "items", "budgets"]]


def oracle_connection(member):
    if member.get("_oidc_issuer"):
        return member["oracle_user"], delegated_oracle_adapter(member)
    user, password = oracle_creds(member)
    return user, get_adapter(user=user, password=password)


KEYS = {
    "projects": ("projects", ["number"]),
    "tasks": ("tasks", ["project_number", "number"]),
    "employees": ("employees", ["number"]),
    "project_team_members": ("project_team_members", ["project_number", "team_member_id"]),
    "items": ("items", ["number"]),
    "budgets": ("erp_budget_versions", ["project_number", "erp_id"]),
}


@api.post("/erp/sync")
async def erp_sync(body: SyncIn, background_tasks: BackgroundTasks, member: dict = Depends(require_role("admin"))):
    try:
        _, a = oracle_connection(member)
    except OracleDelegationEnded:
        raise
    except HTTPException:
        if get_adapter() is None:
            raise HTTPException(400, "Oracle connection is not configured")
        raise HTTPException(400, "Sign in with an authorized Oracle account before syncing master data.")
    if not a:
        raise HTTPException(400, "Oracle connection is not configured")
    await recover_expired_batches(database=db)
    requested = list(dict.fromkeys(body.entities))
    # Team membership depends on the project IDs and HCM PersonId -> PersonNumber map.
    # If requested on its own, pull those prerequisites first as well.
    if "project_team_members" in requested:
        requested = list(dict.fromkeys(["projects", "employees", *requested]))
    order = {"projects": 0, "employees": 1, "tasks": 2, "project_team_members": 3, "items": 4, "budgets": 5}
    entities = sorted(requested, key=lambda entity: order[entity])
    batches = [{"id": new_id(), "direction": "pull", "entity": ent, "started_at": now_iso(), "by": member.get("name"), "status": "running", "count": 0, **new_claim()}
               for ent in entities]
    async with db.transaction(independent=True):
        await db.scalar(select(func.pg_advisory_xact_lock(714238)))
        if await db.one(select(tables.erp_batches).where(tables.erp_batches.c.direction == "pull", tables.erp_batches.c.status == "running")):
            raise HTTPException(409, "A master data sync is already running")
        await db.insert_many(tables.erp_batches, [dict(b) for b in batches])
    background_tasks.add_task(_run_sync, a, batches)
    await audit("erp", "sync", "master data pull started", member, {"entities": entities})
    return [_batch_view(batch) for batch in batches]


async def _run_sync(a, batches: list[dict]):
    async with AsyncExitStack() as stack:
        for batch in batches:
            await stack.enter_async_context(keep_batch_alive(batch, database=db))
        await _process_sync(a, batches)


async def _process_sync(a, batches: list[dict]):
    modes = await source_modes()
    synced_projects = None
    for batch in batches:
        if not await owns_batch(batch, database=db):
            continue
        try:
            if modes.get(batch["entity"]) == "local":
                raise RuntimeError(f"{batch['entity']} source mode is Local - ERP sync is off")
            read_revision = None
            if batch["entity"] == "project_team_members":
                from backend.entry_context import start_roster_read
                read_revision = await start_roster_read()
            rows = await a.pull(batch["entity"])
            collection, keys = KEYS[batch["entity"]]
            rows = unique_records(rows, keys, "erp_id" if batch["entity"] == "projects" else "person_id" if batch["entity"] == "employees" else None)
            table = getattr(tables, collection)
            async with db.transaction(independent=True):
                if not await _lock_delivery_batch(batch):
                    continue
                if batch["entity"] == "tasks":
                    # Never attach an Oracle WBS to a local project that won a
                    # project-number conflict; the project must be reconciled first.
                    for project_number in sorted({row["project_number"] for row in rows if row.get("project_number")}):
                        project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
                        if not _oracle_project(project):
                            raise RuntimeError(
                                f"Project {project_number} is not present as an Oracle-synced project. "
                                "Resolve the project master-data conflict and re-sync Projects before Tasks / WBS."
                            )

                if batch["entity"] == "project_team_members":
                    if synced_projects is None:
                        raise RuntimeError("Refresh Projects successfully before replacing project teams.")
                    # Lock the same project rows used by live entry refreshes in stable order.
                    # Fetch references together instead of two database round trips per member.
                    projects = await db.all(select(tables.projects).where(
                        tables.projects.c.number.in_(synced_projects))
                        .order_by(tables.projects.c.number).with_for_update())
                    projects_by_number = {project["number"]: project for project in projects}
                    employee_numbers = {row["employee_number"] for row in rows}
                    employees = await db.all(select(tables.employees.c.number, tables.employees.c.source,
                        tables.employees.c.person_id).where(tables.employees.c.number.in_(employee_numbers))) if employee_numbers else []
                    employees_by_number = {employee["number"]: employee for employee in employees}
                    # Do not publish a roster that points at a local/conflicting worker
                    # or a project that failed to sync from Oracle.
                    for row in rows:
                        if row["project_number"] not in synced_projects:
                            raise RuntimeError("Oracle returned a team outside the refreshed project list. Refresh Projects and Project Teams together.")
                        project = projects_by_number.get(row["project_number"])
                        if not _oracle_project(project):
                            raise RuntimeError(f"Project {row['project_number']} is not present as an Oracle-synced project. Re-sync Projects.")
                        employee = employees_by_number.get(row["employee_number"])
                        if not employee or employee.get("source") != "oracle" or str(employee.get("person_id")) != str(row["person_id"]):
                            raise RuntimeError(
                                f"Worker {row['employee_number']} (PersonId {row['person_id']}) is missing or conflicts with a local worker. "
                                "Resolve the Employees master-data conflict before syncing Project Teams."
                            )
                    replaceable_projects = {project["number"] for project in projects if project["roster_revision"] < read_revision}
                    rows = [row for row in rows if row["project_number"] in replaceable_projects]
                    # Replace the previous Oracle roster only after the complete API pull
                    # and all worker/project references have been checked successfully.
                    await db.execute(delete(table).where(table.c.source == "oracle", table.c.project_number.in_(replaceable_projects)))
                    documents = [{"id": new_id(), **row, "source": "oracle", "synced_at": now_iso()} for row in rows]
                    for offset in range(0, len(documents), 500):
                        chunk = documents[offset:offset + 500]
                        statement = pg_insert(table).values(chunk)
                        await db.execute(statement.on_conflict_do_update(
                            index_elements=keys,
                            set_={key: statement.excluded[key] for key in chunk[0] if key != "id" and key not in keys},
                        ))
                    await db.execute(update(tables.projects).where(tables.projects.c.number.in_(replaceable_projects))
                                     .values(roster_revision=read_revision))
                    await save_pull_result(db, batch, rows)
                    await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                                     .values(status="success", count=len(rows), finished_at=now_iso()))
                    continue

                local_rows = await db.all(select(table).where(table.c.source.is_distinct_from("oracle")))
                local_keys = {tuple(record.get(key) for key in keys) for record in local_rows}
                clashes = [row for row in rows if tuple(row.get(key) for key in keys) in local_keys]
                if clashes:
                    await db.insert_many(tables.erp_conflicts, [{
                        "id": new_id(), "entity": collection,
                        "key": " / ".join(str(row.get(key)) for key in keys), "erp": row, "at": now_iso(),
                    } for row in clashes])
                rows = [row for row in rows if tuple(row.get(key) for key in keys) not in local_keys]
                if batch["entity"] == "projects":
                    synced_projects = {row["number"] for row in rows}
                for offset in range(0, len(rows), 1000):
                    chunk = rows[offset:offset + 1000]
                    if not chunk:
                        continue
                    documents = [{"id": new_id(), "status": "Active", **row,
                                  "source": "oracle", "external_id": str(row.get("erp_id") or row.get(keys[-1])),
                                  "synced_at": now_iso()} for row in chunk]
                    statement = pg_insert(table).values(documents)
                    await db.execute(statement.on_conflict_do_update(
                        index_elements=keys,
                        set_={key: statement.excluded[key] for key in documents[0]
                              if key != "id" and key not in keys and (key != "status" or any("status" in row for row in chunk))},
                    ))
                await save_pull_result(db, batch, rows)
                await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                                 .values(status="success", count=len(rows), finished_at=now_iso(),
                                         error=f"{len(clashes)} key conflicts with local records - see Master Data" if clashes else None))
        except Exception as error:
            if batch["entity"] == "projects":
                synced_projects = None
            logger.exception("ERP sync %s failed", batch["entity"])
            async with db.transaction(independent=True):
                if not await _lock_delivery_batch(batch):
                    continue
                await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                                 .values(status="error", error=sync_issue(error), finished_at=now_iso()))


class PushCostsIn(BaseModel):
    retry_errors: bool = False
    cost_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)


@api.get("/erp/push-preview")
async def preview_cost_push(project_number: str | None = None, through_date: date | None = None,
                            member: dict = Depends(require_role(*ERP_ROLES))):
    cost = tables.cost_transactions
    source = tables.transactions
    query = select(cost.c.id, cost.c.ref, cost.c.type, cost.c.amount, source.c.project_number,
        source.c.date.label("work_date")).join(source, source.c.id == cost.c.transaction_id).where(
        *claimable_costs(), source.c.status.in_(("approved", "posted")), source.c.sample.is_not(True))
    if project_number:
        query = query.where(source.c.project_number == project_number)
    if through_date:
        query = query.where(source.c.date <= through_date.isoformat())
    return await db.all(query.order_by(cost.c.created_at, cost.c.id).limit(100))


@api.post("/erp/push", status_code=202)
@api.post("/erp/push-oracle", status_code=202)
async def erp_push(background_tasks: BackgroundTasks, member: dict = Depends(require_role(*ERP_ROLES)), body: Optional[PushCostsIn] = None):
    try:
        username, adapter = oracle_connection(member)
    except OracleDelegationEnded:
        raise
    except HTTPException:
        raise HTTPException(400, "Oracle connection is not configured: sign in with an Oracle account (or set ORACLE_SERVICE_USER / ORACLE_SERVICE_PASSWORD)")
    if not adapter:
        raise HTTPException(400, "Oracle connection is not configured")
    selected_status = "error" if body and body.retry_errors else "queued"
    selected_ids = body.cost_ids if body else None
    await recover_expired_batches(database=db)

    async with db.transaction(independent=True):
        batch, pending = await claim_cost_push(member, status=selected_status, selected_ids=selected_ids)

    if pending:
        actor = {key: member.get(key) for key in ("user_id", "name", "email", "role")}
        actor["oracle_send_account"] = username
        background_tasks.add_task(_run_push, adapter, pending, batch, actor)
    return _batch_view(batch)


def claimable_costs(status="queued"):
    cost = tables.cost_transactions
    clauses = claimable_cost_conditions(cost, status)
    if status == "error":
        clauses.append(cost.c.oracle_status.is_distinct_from("needs_correction"))
    return clauses


async def claim_cost_push(member, *, status="queued", selected_ids=None, scope=(), run_id=None):
    """Manual and scheduled calls commit the same row claim before any POST."""
    cost = tables.cost_transactions
    conditions = [*claimable_costs(status), *scope]
    if selected_ids:
        conditions.append(cost.c.id.in_(selected_ids))
    pending = await db.all(select(cost).where(*conditions).order_by(cost.c.created_at, cost.c.id)
                           .limit(100).with_for_update(skip_locked=True))
    batch = {"id": new_id(), "direction": "push", "entity": "unprocessedProjectCosts",
             "started_at": now_iso(), "by": member.get("name"), "status": "running" if pending else "success",
             "count": len(pending), "ok": 0, "failed": 0, **new_claim()}
    if run_id:
        if not pending:
            return None, []
        batch["auto_send_run_id"] = run_id
    if not pending:
        batch["finished_at"] = batch["started_at"]
    await db.execute(insert(tables.erp_batches).values(batch))
    if pending:
        values = {"status": "processing", "batch_id": batch["id"], "oracle_status": "processing",
                  "attempts": cost.c.attempts + 1, "next_auto_at": None}
        if run_id:
            values["auto_attempts"] = cost.c.auto_attempts + 1
        await db.execute(update(cost).where(cost.c.id.in_([row["id"] for row in pending])).values(**values))
        action = "Scheduled push claimed" if run_id else "Retry requested" if status == "error" else "Push requested"
        await db.insert_many(tables.audit, [audit_row("cost_transaction", row["id"], action, member,
                                   {"batch_id": batch["id"], "run_id": run_id}, at=batch["started_at"]) for row in pending])
    return batch, pending


async def _verify_live_labor_cost(read_roster, labor, cache):
    project_id, revision, person_id, work_date = labor
    saved = cache.get(project_id)
    if saved is None or saved[0] != revision or saved[1] <= time.monotonic():
        try:
            roster = await read_roster(project_id)
        except (httpx.HTTPError, RuntimeError, ValueError) as error:
            raise HTTPException(502, {"code": "ORACLE_TEAM_UNAVAILABLE", "title": "Oracle project team could not be checked",
                "message": "CostBridge needs to verify the current project team before sending this labor cost. Try again after Oracle access is available.",
                "owner": "Cost Controller", "action": "retry"}) from error
        saved = cache[project_id] = (revision, time.monotonic() + 30, roster)
    if team_eligibility(saved[2].get(person_id, []), work_date):
        raise HTTPException(409, {"code": "ORACLE_ASSIGNMENT_CHANGED", "title": "Oracle project assignment changed",
            "message": "Oracle no longer shows a project assignment for this worker on the expenditure date. Review the assignment before retrying.",
            "owner": "Project Manager", "action": "review"})


class ScheduledSendPaused(Exception):
    pass


def oracle_sender(adapter, username):
    base = getattr(adapter, "base", "")
    if base and username:
        return sha256(f"{base.rstrip('/').casefold()}\0{username.strip().casefold()}".encode()).hexdigest()
    return None


async def _submit_cost_line(adapter, cost_line: dict, batch=None, roster_cache=None, authorize_send=None, actor=None):
    payload = dict(cost_line["payload"])
    saved_body = (cost_line.get("response") or {}).get("body") or {}
    if isinstance(saved_body, dict) and saved_body.get("ExpenditureBatch"):
        payload.setdefault("CostBridgeOracleBatch", saved_body["ExpenditureBatch"])
    retry = bool(cost_line.get("attempts") or cost_line.get("status") == "error") and not (cost_line.get("response") or {}).get("proven_unsent")
    checked = retry and callable(getattr(adapter, "reconcile_cost", None))
    if checked:
        existing = await adapter.reconcile_cost(payload)
        if existing is not None:
            return payload, existing
    read_roster = getattr(adapter, "read_cost_roster", None)
    labor_check = []
    async with db.transaction(independent=True):
        source = await db.one(select(tables.transactions).where(tables.transactions.c.id == cost_line["transaction_id"]))
        if not source or source.get("sample") or source.get("status") not in ("approved", "posted"):
            raise HTTPException(400, "Only approved, non-sample source transactions can be pushed to Oracle")
        raw_cost = payload.get("RawCostInTransactionCurrency")
        if raw_cost is not None:
            problems = missing_rate_errors(source, "app")
            if problems:
                raise HTTPException(400, {"code": "COSTBRIDGE_RATE_MISSING", "title": "Approved cost needs a rate",
                    "message": " ".join(problems) + " Ask the Cost Controller to review the approved entry before sending.",
                    "owner": "Cost Controller", "action": "review"})
            if (source["type"] in ("labor", "equipment", "material") and float(raw_cost) == 0
                    and not verified_zero_rate(source, cost_line["ref"])):
                raise HTTPException(409, {"code": "COSTBRIDGE_ZERO_RATE_UNVERIFIED",
                    "title": "Approved zero cost needs review",
                    "message": "The saved entry does not show whether a zero rate was configured. Ask the Cost Controller to verify the approved cost before sending.",
                    "owner": "Cost Controller", "action": "review"})
        payload.update(ProjectNumber=source["project_number"], TaskNumber=source["task_number"], ExpenditureItemDate=source["date"])
        if callable(read_roster) and payload.get("PersonNumber"):
            payload = await _prepare_cost_payload_for_oracle(payload, labor_check=labor_check)
        else:
            payload = await _prepare_cost_payload_for_oracle(payload)
    if labor_check:
        await _verify_live_labor_cost(read_roster, labor_check, roster_cache if roster_cache is not None else {})
    payload["CostBridgeCheckExisting"] = retry and not checked
    if batch is not None and not await owns_batch(batch, database=db):
        raise RuntimeError("Oracle batch ownership expired before sending; no new cost was sent")
    async def record_dispatch(body, proven_previous_unsent):
        cost = tables.cost_transactions
        async with db.transaction(independent=True):
            if not await _lock_delivery_batch(batch):
                raise RuntimeError("Oracle batch ownership expired before dispatch")
            if authorize_send is not None and not await authorize_send(cost_line):
                raise ScheduledSendPaused
            conditions = [cost.c.id == cost_line["id"], cost.c.batch_id == batch["id"], cost.c.status == "processing"]
            if not proven_previous_unsent:
                conditions.append(cost.c.send_started_at.is_(None))
            dispatched_at = datetime.now(timezone.utc)
            sent_payload = {**payload, **body, "CostBridgeOracleBatch": body["ExpenditureBatch"]}
            account = (actor or {}).get("oracle_send_account")
            result = await db.execute(update(cost).where(*conditions).values(send_started_at=dispatched_at,
                send_finished_at=None, send_account=oracle_sender(adapter, account),
                send_mode=(actor or {}).get("oracle_send_mode"), payload=sent_payload))
            if not result.rowcount:
                raise RuntimeError("Oracle cost is already held or the send claim has changed")
            await audit("cost_transaction", cost_line["id"], "Oracle POST started", actor or {},
                        {"batch_id": batch["id"], "run_id": batch.get("auto_send_run_id")}, at=dispatched_at.isoformat())

    async with sending_for_owner((lambda: owns_batch(batch, database=db)) if batch is not None else None,
                                 record_dispatch=record_dispatch if batch is not None else None,
                                 retry_connection=not (batch and batch.get("auto_send_run_id"))):
        return payload, await adapter.push_cost(payload)


async def _run_push(adapter, pending: list[dict], batch: dict, member: dict, authorize_send=None, prepare_sender=None):
    async with keep_batch_alive(batch, database=db):
        preflight_error = None
        if prepare_sender is not None:
            from backend.oracle_scheduled_auth import ScheduledAuthError

            try:
                adapter = await prepare_sender()
            except (ScheduledAuthError, ScheduledSendPaused) as error:
                preflight_error = error
        await _process_push(adapter, pending, batch, member, authorize_send=authorize_send,
                            preflight_error=preflight_error)


async def _lock_delivery_batch(batch):
    """Use the same batch -> parent -> cost lock order as recovery and checks."""
    return await db.one(select(tables.erp_batches.c.id).where(
        tables.erp_batches.c.id == batch["id"], tables.erp_batches.c.worker_id == batch["worker_id"],
        tables.erp_batches.c.status == "running", tables.erp_batches.c.lease_until > now_iso()
    ).with_for_update()) is not None


ORACLE_ACTIVITY = {
    "received": "Oracle receipt confirmed",
    "imported": "Oracle import verified",
    "needs_correction": "Oracle entry needs correction",
    "unconfirmed": "Oracle result unconfirmed",
    "needs_attention": "Cost line needs review",
    "queued": "Cost line returned to queue",
}


async def _process_push(adapter, pending: list[dict], batch: dict, member: dict, authorize_send=None, preflight_error=None):
    """Save each result independently so a later failure cannot undo accepted costs."""
    succeeded = failed = 0
    roster_cache = {}
    try:
        # Sequential processing also avoids sharing an asyncpg connection between
        # concurrent tasks through the request's inherited ContextVar.
        for cost_line in pending:
            if not await owns_batch(batch, database=db):
                return
            payload = cost_line["payload"]
            completed = False
            try:
                if isinstance(preflight_error, ScheduledSendPaused):
                    raise preflight_error
                if preflight_error is None:
                    payload, response = await _submit_cost_line(adapter, cost_line, batch, roster_cache, authorize_send, member)
                    completed = True
                else:
                    response = {"ok": False, "status": 503 if preflight_error.temporary else 403,
                                "proven_unsent": True, "temporary_before_send": preflight_error.temporary,
                                "parsed_issue": {"code": "ORACLE_SCHEDULE_AUTH", "title": "Automatic sending needs Oracle access",
                                    "message": "The scheduling account could not access this Oracle project. Ask your Oracle administrator to check its access and the CostBridge OAuth setup.",
                                    "owner": "Admin", "action": "review"}}
            except (ScheduledSendPaused, OracleDelegationEnded):
                response = {"ok": False, "paused": True, "proven_unsent": True}
            except HTTPException as error:
                detail = error.detail if isinstance(error.detail, dict) else {"message": str(error.detail)}
                response = {"ok": False, "status": error.status_code, "body": detail,
                            "parsed_issue": detail if detail.get("code") else {
                                "code": "INVALID_COST_LINE", "title": "Cost Line Needs Correction",
                                "message": detail.get("message") or str(detail), "owner": "Cost Controller", "action": "edit_line"}}
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                response = {"ok": False, "status": status, "body": error.response.text[:1000],
                            "parsed_issue": {"code": "ORACLE_LOOKUP_FAILED", "title": "Oracle Reference Check Failed",
                                             "message": f"Oracle returned HTTP {status} while checking for existing costs. Verify Oracle read permissions and connectivity, then retry. No new cost was sent.",
                                             "owner": "Admin", "action": "retry"}}
            except httpx.TransportError as error:
                response = {"ok": False, "status": 0, "outcome_unknown": True, "body": type(error).__name__,
                            "parsed_issue": {"code": "ORACLE_REFERENCE_CHECK_UNAVAILABLE", "title": "Oracle Result Unconfirmed",
                                             "message": "Oracle's existing-cost lookup is unavailable. No new POST was sent. Check this CostBridge reference in Manage Unprocessed Costs before retrying.",
                                             "owner": "Admin", "action": "reconcile"}}
            except (ValueError, TypeError) as error:
                response = {"ok": False, "status": 400, "body": str(error),
                            "parsed_issue": {"code": "INVALID_COST_LINE", "title": "Cost Line Needs Correction",
                                             "message": str(error), "owner": "Cost Controller", "action": "edit_line"}}
            except Exception as error:
                logger.exception("Oracle cost push failed for %s", cost_line["ref"])
                response = {"ok": False, "status": 0, "outcome_unknown": True,
                            "body": "The send was interrupted. Check the original reference before trying again.",
                            "parsed_issue": {"code": "ORACLE_CONNECTION_ERROR", "title": "Oracle Connection Error",
                                             "message": "Check the original reference to see whether Oracle received the cost.",
                                             "owner": "Admin", "action": "reconcile"}}
            async with db.transaction(independent=True):
                if not await _lock_delivery_batch(batch):
                    return
                await db.one(select(tables.transactions.c.id).where(tables.transactions.c.id == cost_line["transaction_id"]).with_for_update())
                cost = tables.cost_transactions
                current = await db.one(select(cost).where(cost.c.id == cost_line["id"]).with_for_update())
                if not current or current["batch_id"] != batch["id"] or current["status"] != "processing":
                    return
                dispatched = current["send_started_at"] is not None
                if dispatched:
                    payload = current["payload"]
                updates = result_updates(response)
                if dispatched and updates["oracle_status"] == "needs_attention" and not response.get("proven_unsent"):
                    response = {**response, "outcome_unknown": True}
                    updates = result_updates(response)
                accepted = updates["status"] in ("sent", "imported")
                if response.get("ok") and not accepted:
                    response = {**response, "ok": False, "outcome_unknown": True,
                                "parsed_issue": {"code": "ORACLE_RESULT_UNKNOWN", "title": "Oracle receipt unconfirmed",
                                    "message": "No valid Oracle reference was returned. Use the original reference to check for the cost.",
                                    "owner": "Cost Controller", "action": "reconcile"}}
                recorded_at = now_iso()
                next_auto_at = None
                if response.get("paused"):
                    updates.update(status="queued", oracle_status="queued", auto_attempts=cost_line["auto_attempts"])
                elif batch.get("auto_send_run_id") and not accepted:
                    issue_code = (response.get("parsed_issue") or {}).get("code")
                    if (response.get("temporary_before_send") or issue_code == "ORACLE_TEAM_UNAVAILABLE") and current["auto_attempts"] < 3:
                        next_auto_at = datetime.now(timezone.utc) + timedelta(minutes=(5, 15)[current["auto_attempts"] - 1])
                        updates.update(status="queued", oracle_status="queued")
                    elif dispatched and updates["oracle_status"] == "unconfirmed":
                        next_auto_at = datetime.now(timezone.utc) + timedelta(minutes=5)
                elif updates["oracle_status"] == "received":
                    next_auto_at = datetime.now(timezone.utc) + timedelta(minutes=5)
                if response.get("proven_unsent"):
                    updates.update(send_started_at=None, send_finished_at=None, send_account=None, send_mode=None)
                elif dispatched and completed:
                    updates["send_finished_at"] = datetime.now(timezone.utc)
                elif response.get("reference_conflict") and not dispatched:
                    # A reference already belongs to a different cost. Hold it even if this run never posted.
                    updates["send_started_at"] = datetime.now(timezone.utc)
                result = await db.execute(update(tables.cost_transactions).where(
                    tables.cost_transactions.c.id == cost_line["id"],
                    tables.cost_transactions.c.batch_id == batch["id"],
                    tables.cost_transactions.c.status == "processing")
                                  .values(**updates, response=response, next_auto_at=next_auto_at,
                                         payload=payload, batch_id=batch["id"],
                                         sent_at=(cost_line.get("sent_at") or recorded_at) if accepted else cost_line.get("sent_at")))
                if not result.rowcount:
                    return
                await audit("cost_transaction", cost_line["id"], ORACLE_ACTIVITY[updates["oracle_status"]], member,
                            {"batch_id": batch["id"]}, at=recorded_at)
                await mark_imported_transaction(cost_line["transaction_id"], database=db, tables=tables, now=now_iso())
                await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                                 .values(ok=succeeded + int(bool(response.get("ok"))),
                                         failed=failed + int(not response.get("ok"))))
            succeeded += int(bool(response.get("ok")))
            failed += int(not response.get("ok"))

        # Oracle staging is not proof that Import Costs created a final project cost.
        async with db.transaction(independent=True):
            if not await _lock_delivery_batch(batch):
                return
            await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]).values(
                status="success" if not failed else "partial" if succeeded else "error",
                ok=succeeded, failed=failed, finished_at=now_iso()))
            await audit("erp", batch["id"], "cost lines submitted to Oracle staging", member,
                        {"staged": succeeded, "failed": failed})
    except Exception:
        logger.exception("Oracle push batch %s interrupted", batch["id"])
        async with db.transaction(independent=True):
            if not await _lock_delivery_batch(batch):
                return
            await recover_push_lines(batch, database=db)
            await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"]).values(
                status="error", ok=succeeded, failed=len(pending) - succeeded, finished_at=now_iso(),
                error="Push interrupted. Unsent lines returned to the queue. Check uncertain Oracle results."))


class CheckCostsIn(BaseModel):
    cost_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)
    force: bool = False
    received_only: bool = False


@api.post("/erp/reconcile", status_code=202)
async def check_oracle_costs(background_tasks: BackgroundTasks,
                            member: dict = Depends(require_role(*ERP_ROLES)), body: Optional[CheckCostsIn] = None):
    """Check Oracle only. This action never creates, edits, deletes or retries a cost."""
    _, adapter = oracle_connection(member)
    if not adapter or not callable(getattr(adapter, "check_cost", None)):
        raise HTTPException(400, "Oracle status checking is not configured for this connection.")
    await recover_expired_batches(database=db)
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    selected = body.cost_ids if body else None
    cost = tables.cost_transactions
    conditions = [cost.c.kind == "project_cost", cost.c.status.in_(["sent", "error"]),
                  or_(cost.c.status == "sent", cost.c.attempts > 0, cost.c.send_started_at.is_not(None), cost_has_reference(cost)),
                  cost.c.check_batch_id.is_(None)]
    if selected:
        conditions.append(tables.cost_transactions.c.id.in_(selected))
    if body and body.received_only:
        conditions.append(tables.cost_transactions.c.status == "sent")
    if not body or not body.force:
        conditions.append(or_(tables.cost_transactions.c.oracle_last_checked_at.is_(None),
                              tables.cost_transactions.c.oracle_last_checked_at < cutoff))
    async with db.transaction(independent=True):
        batch, pending = await claim_cost_checks(member, conditions, limit=100 if selected else 25)
    if not pending:
        return {"id": None, "direction": "check", "status": "success", "count": 0}
    actor = {key: member.get(key) for key in ("user_id", "name", "role")}
    background_tasks.add_task(_run_cost_check, adapter, pending, batch, actor)
    return _batch_view(batch)


async def claim_cost_checks(member, conditions, *, limit, automatic=False):
    cost = tables.cost_transactions
    pending = await db.all(select(cost).where(*conditions)
        .order_by(cost.c.oracle_last_checked_at.asc().nulls_first(), cost.c.created_at)
        .limit(limit).with_for_update(skip_locked=True))
    if not pending:
        return None, []
    batch = {"id": new_id(), "direction": "check", "entity": "projectCosts", "status": "running",
             "started_at": now_iso(), "by": member.get("name"), "count": len(pending), "ok": 0, "failed": 0, **new_claim()}
    await db.execute(insert(tables.erp_batches).values(batch))
    await db.execute(update(cost).where(cost.c.id.in_([row["id"] for row in pending])).values(check_batch_id=batch["id"]))
    if automatic:
        # Persist each read attempt so a restart does not cause unbounded polling.
        for row in pending:
            checks = row["auto_checks"] + 1
            next_at = datetime.now(timezone.utc) + timedelta(minutes=(10, 45)[checks - 1]) if checks < 3 else None
            await db.execute(update(cost).where(cost.c.id == row["id"]).values(auto_checks=checks, next_auto_at=next_at))
    return batch, pending


COST_CHECK_CONCURRENCY = 4


async def _check_cost_line(adapter, cost):
    payload = dict(cost["payload"])
    original_body = (cost.get("response") or {}).get("body") or {}
    if isinstance(original_body, dict) and original_body.get("ExpenditureBatch"):
        payload["CostBridgeOracleBatch"] = original_body["ExpenditureBatch"]
    try:
        response = await adapter.check_cost(payload)
    except Exception:
        logger.exception("Oracle result check failed for %s", cost["ref"])
        response = {"check_error": "Oracle status could not be checked. The last saved result is unchanged. No cost was sent."}
    return cost, payload, response


def hold_review_available(row):
    grace = os.environ.get("ORACLE_COST_VISIBILITY_GRACE_SECONDS", "")
    if not grace.isascii() or not grace.isdecimal() or len(grace) > 6:
        return False
    finished = row.get("send_finished_at")
    return (row["status"] == "error" and row.get("oracle_status") == "unconfirmed" and
            bool(row.get("send_started_at") and finished and row.get("send_account")) and
            not row.get("check_batch_id") and not any(saved_references(row)) and
            not (row.get("response") or {}).get("reference_conflict") and
            (datetime.now(timezone.utc) - finished).total_seconds() >= max(90, int(grace)))


class ReleaseCostHoldIn(BaseModel):
    evidence: str = Field(min_length=20, max_length=500)


@api.post("/erp/cost-transactions/{cost_id}/release-hold")
async def release_cost_hold(cost_id: str, body: ReleaseCostHoldIn, member: dict = Depends(require_role("admin"))):
    """Allow a later manual retry after an operator has verified the settled attempt."""
    cost = tables.cost_transactions
    query = select(cost).where(cost.c.id == cost_id, cost.c.kind == "project_cost")
    row = await db.one(query)
    if not row or not hold_review_available(row):
        raise HTTPException(409, "The saved request is still on hold. Use Check Oracle to look for its original receipt.")
    evidence = body.evidence.strip()
    if len(evidence) < 20 or row["ref"] not in evidence:
        raise HTTPException(422, "Include the CostBridge reference and the Oracle support or project owner confirmation in your evidence.")
    user, adapter = oracle_connection(member)
    if oracle_sender(adapter, user) != row["send_account"]:
        if member.get("_oidc_issuer"):
            raise HTTPException(409, "Recheck with the same Oracle account that sent the cost before clearing its hold.")
        credentials = service_credentials()
        if credentials is not None:
            user, password = credentials[0], credentials[1].reveal()
            adapter = get_adapter(user=user, password=password)
        if oracle_sender(adapter, user) != row["send_account"]:
            raise HTTPException(409, "Recheck with the same Oracle account that sent the cost before clearing its hold.")
    if not adapter or not callable(getattr(adapter, "check_cost", None)):
        raise HTTPException(409, "Oracle status checking is unavailable for the sending account.")
    _, _, result = await _check_cost_line(adapter, row)
    if not result.get("oracle_absent") or result.get("check_error"):
        raise HTTPException(409, "Oracle did not confirm absence for this reference. Use Check Oracle to review the saved result.")
    async with db.transaction(independent=True):
        current = await db.one(query.with_for_update())
        if not current or not hold_review_available(current) or any(current[k] != row[k] for k in (
                "batch_id", "response", "payload", "send_started_at", "send_finished_at", "send_account")):
            raise HTTPException(409, "This cost changed while you checked Oracle. Refresh its status before continuing.")
        await db.execute(update(cost).where(cost.c.id == cost_id).values(send_started_at=None, send_finished_at=None,
            send_account=None, send_mode=None, oracle_status="needs_attention", next_auto_at=None, oracle_check_error=None,
            response={"ok": False, "parsed_issue": {"code": "ORACLE_HOLD_RELEASED", "title": "Ready for manual retry",
                "message": "An administrator reviewed the previous send. Retry this line when you are ready.",
                "owner": "Cost Controller", "action": "retry"}}))
        await audit("cost_transaction", cost_id, "Oracle send hold cleared for manual review", member,
                    {"evidence": evidence, "batch_id": row["batch_id"], "reference": row["payload"].get("OriginalTransactionReference")})
    return {"status": "needs_attention"}


async def _run_cost_check(adapter, pending, batch, member):
    from backend.entry_context import oracle_session

    succeeded = failed = 0
    async with keep_batch_alive(batch, database=db):
        try:
            async with oracle_session(adapter):
                for offset in range(0, len(pending), COST_CHECK_CONCURRENCY):
                    if not await owns_batch(batch, database=db):
                        return
                    group = pending[offset:offset + COST_CHECK_CONCURRENCY]
                    # Overlap only Oracle reads. Each result is still committed
                    # under its original batch, parent and cost locks.
                    results = await asyncio.gather(*(_check_cost_line(adapter, cost) for cost in group))
                    for cost, payload, response in results:
                        async with db.transaction(independent=True):
                            if not await _lock_delivery_batch(batch):
                                return
                            await db.one(select(tables.transactions.c.id).where(tables.transactions.c.id == cost["transaction_id"]).with_for_update())
                            current = await db.one(select(tables.cost_transactions).where(
                                tables.cost_transactions.c.id == cost["id"], tables.cost_transactions.c.check_batch_id == batch["id"]
                            ).with_for_update())
                            if not current:
                                continue
                            error = response.get("check_error")
                            checked_at = now_iso()
                            values = {"check_batch_id": None, "oracle_check_error": error}
                            if payload.get("CostBridgeOracleBatch") and not current["payload"].get("CostBridgeOracleBatch"):
                                values["payload"] = {**current["payload"], "CostBridgeOracleBatch": payload["CostBridgeOracleBatch"]}
                            if not error or response.get("reference_conflict"):
                                values.update(result_updates(response, checked_at=checked_at))
                                # Oracle may temporarily omit an accepted line.
                                if response.get("reference_conflict"):
                                    values["send_started_at"] = current["send_started_at"] or datetime.now(timezone.utc)
                                    values.update(next_auto_at=None, oracle_check_error=error)
                                elif not response.get("ok") and (current.get("response") or {}).get("reference_conflict"):
                                    values.update(status=current["status"], oracle_status=current["oracle_status"],
                                                  oracle_check_error=current["oracle_check_error"])
                                    response = current["response"]
                                elif response.get("oracle_status") == "unconfirmed":
                                    values["status"] = current["status"]
                                else:
                                    if response.get("imported") or not response.get("ok"):
                                        values["next_auto_at"] = None
                                receipt, final = saved_references(current)
                                if receipt:
                                    values.setdefault("oracle_unprocessed_reference", receipt)
                                if final:
                                    values.setdefault("oracle_final_reference", final)
                                values["response"] = response
                            await db.execute(update(tables.cost_transactions).where(
                                tables.cost_transactions.c.id == cost["id"], tables.cost_transactions.c.check_batch_id == batch["id"]
                            ).values(**values))
                            # Keep the latest check time on the line and log changes in the outcome.
                            action = None
                            if response.get("reference_conflict") and not (current.get("response") or {}).get("reference_conflict"):
                                action = "Oracle reference matches a different cost"
                            elif error and not current.get("oracle_check_error"):
                                action = "Oracle status check unavailable"
                            if not error and (values["oracle_status"] != delivery_state(current) or current.get("oracle_check_error")):
                                action = ORACLE_ACTIVITY[values["oracle_status"]]
                            if action:
                                await audit("cost_transaction", cost["id"], action, member, {"batch_id": batch["id"]}, at=checked_at)
                            await mark_imported_transaction(cost["transaction_id"], database=db, tables=tables, now=now_iso())
                            succeeded += int(not error)
                            failed += int(bool(error))
                            await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                                .values(ok=succeeded, failed=failed))
            async with db.transaction(independent=True):
                if not await _lock_delivery_batch(batch):
                    return
                await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                    .values(status="success" if not failed else "partial" if succeeded else "error",
                            ok=succeeded, failed=failed, finished_at=now_iso()))
                await audit("erp", batch["id"], "Oracle results checked without resending costs", member,
                            {"checked": succeeded, "unavailable": failed})
        except Exception:
            logger.exception("Oracle status-check batch %s interrupted", batch["id"])
            async with db.transaction(independent=True):
                if not await _lock_delivery_batch(batch):
                    return
                await db.execute(update(tables.cost_transactions).where(tables.cost_transactions.c.check_batch_id == batch["id"])
                    .values(check_batch_id=None, oracle_check_error="The status check was interrupted. No cost was sent; check again."))
                await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
                    .values(status="error", finished_at=now_iso(), error="Status check interrupted. Last saved results were preserved."))


class ProjectAwardMapIn(BaseModel):
    project_number: str = Field(min_length=1)
    task_number: Optional[str] = None
    award_number: str = Field(min_length=1, max_length=120)
    funding_source: str = Field(min_length=1, max_length=120)


@api.get("/erp/project-awards")
async def list_project_awards(member: dict = Depends(require_role(*ERP_ROLES))):
    return await db.all(select(tables.project_award_map).order_by(tables.project_award_map.c.project_number,
                                                                   tables.project_award_map.c.task_number))


@api.put("/erp/project-awards")
@database_unit
async def save_project_award(body: ProjectAwardMapIn, member: dict = Depends(require_role(*ERP_ROLES))):
    project = await db.one(select(tables.projects).where(tables.projects.c.number == body.project_number))
    if not _oracle_project(project):
        raise HTTPException(400, "Select an Oracle-synced project")
    if not project.get("sponsored_flag"):
        raise HTTPException(400, "Award mappings are only required for sponsored projects")
    if body.task_number and not await db.one(select(tables.tasks).where(
        tables.tasks.c.project_number == body.project_number, tables.tasks.c.number == body.task_number
    )):
        raise HTTPException(400, "The task does not belong to the selected project")
    condition = [tables.project_award_map.c.project_number == body.project_number]
    condition.append(tables.project_award_map.c.task_number.is_(None) if not body.task_number
                     else tables.project_award_map.c.task_number == body.task_number)
    existing = await db.one(select(tables.project_award_map).where(*condition))
    values = {"project_number": body.project_number, "task_number": body.task_number,
              "award_number": body.award_number.strip(), "funding_source": body.funding_source.strip()}
    if existing:
        await db.execute(update(tables.project_award_map).where(tables.project_award_map.c.id == existing["id"]).values(values))
        result = {**existing, **values}
    else:
        result = {"id": new_id(), **values, "created_at": now_iso()}
        await db.execute(insert(tables.project_award_map).values(result))
    await audit("erp", body.project_number, "project award mapping saved", member,
                {"task_number": body.task_number, "award_number": body.award_number, "funding_source": body.funding_source})
    return result


class BusinessUnitConfigIn(BaseModel):
    business_unit_name: str = Field(min_length=1, max_length=240)
    transaction_source: str = Field(min_length=1, max_length=240)
    labor_document: str = Field(min_length=1, max_length=240)
    labor_document_entry: str = Field(min_length=1, max_length=240)
    currency: str = Field(min_length=3, max_length=3)
    default_expenditure_org: Optional[str] = None


@api.get("/erp/business-units")
async def list_erp_business_units(member: dict = Depends(require_role(*ERP_ROLES))):
    return await db.all(select(tables.erp_bu_config).order_by(tables.erp_bu_config.c.business_unit_name))


@api.put("/erp/business-units")
@database_unit
async def save_erp_business_unit(body: BusinessUnitConfigIn, member: dict = Depends(require_role(*ERP_ROLES))):
    name = body.business_unit_name.strip()
    project = await db.one(select(tables.projects).where(tables.projects.c.client == name, tables.projects.c.source == "oracle"))
    if not project:
        raise HTTPException(400, "The Business Unit must match BusinessUnitName from a synced Oracle project")
    values = {**body.model_dump(), "business_unit_name": name,
              "default_expenditure_org": (body.default_expenditure_org or "").strip() or None}
    existing = await db.one(select(tables.erp_bu_config).where(tables.erp_bu_config.c.business_unit_name == name))
    if existing:
        await db.execute(update(tables.erp_bu_config).where(tables.erp_bu_config.c.id == existing["id"]).values(values))
        result = {**existing, **values}
    else:
        result = {"id": new_id(), **values}
        await db.execute(insert(tables.erp_bu_config).values(result))
    await audit("erp", name, "business unit mapping saved", member,
                {"default_expenditure_org": bool(values["default_expenditure_org"])})
    return result


class NonlaborRouteIn(BaseModel):
    business_unit_name: str = Field(min_length=1, max_length=240)
    type: Literal["equipment", "material"]
    transaction_source: str = Field(min_length=1, max_length=240)
    document: str = Field(min_length=1, max_length=240)
    document_entry: str = Field(min_length=1, max_length=240)
    expenditure_type: str = Field(min_length=1, max_length=240)
    expenditure_org: str = Field(min_length=1, max_length=240)


class ResourceMappingIn(BaseModel):
    business_unit_name: str = Field(min_length=1, max_length=240)
    type: Literal["equipment", "material"]
    local_number: str = Field(min_length=1, max_length=300)
    oracle_resource: str = Field(min_length=1, max_length=300)
    organization: str = Field(default="", max_length=240)


async def _save_nonlabor_config(key: str, value: dict, keys: tuple, member: dict):
    value = {k: v.strip() if isinstance(v, str) else v for k, v in value.items()}
    if any(not value[k] for k in keys):
        raise HTTPException(422, "Business Unit, type and resource values must not be blank")
    if not await db.one(select(tables.projects.c.number).where(tables.projects.c.client == value["business_unit_name"], tables.projects.c.source == "oracle")):
        raise HTTPException(422, "Select a synced Oracle Business Unit")
    saved = await db.one(select(tables.settings).where(tables.settings.c.id == "global").with_for_update())
    oracle = dict((saved or DEFAULT_SETTINGS).get("oracle") or {})
    oracle[key] = [row for row in oracle.get(key, []) if any(row.get(k) != value[k] for k in keys)] + [value]
    if saved:
        await db.execute(update(tables.settings).where(tables.settings.c.id == "global").values(oracle=oracle))
    else:
        await db.execute(insert(tables.settings).values({**DEFAULT_SETTINGS, "oracle": oracle}))
    await audit("erp", value["business_unit_name"], key + " saved", member, value)
    return value


@api.get("/erp/nonlabor")
async def nonlabor_config(member: dict = Depends(require_role(*ERP_ROLES))):
    oracle = (await get_settings()).get("oracle") or {}
    return {"routes": oracle.get("nonlabor_routes", []), "resources": oracle.get("resource_mappings", [])}


@api.put("/erp/nonlabor/routes")
@database_unit
async def save_nonlabor_route(body: NonlaborRouteIn, member: dict = Depends(require_role(*ERP_ROLES))):
    values = body.model_dump()
    if any(not value.strip() for value in values.values()):
        raise HTTPException(422, "Complete all Oracle routing fields")
    if body.document_entry.strip().casefold() in LABOR_ENTRIES:
        raise HTTPException(422, "Straight Time / Overtime are labor entries. Select a Usage entry for equipment or an Inventory entry for materials enabled in Oracle.")
    return await _save_nonlabor_config("nonlabor_routes", values, ("business_unit_name", "type"), member)


@api.put("/erp/nonlabor/resources")
@database_unit
async def save_resource_mapping(body: ResourceMappingIn, member: dict = Depends(require_role(*ERP_ROLES))):
    values = body.model_dump()
    if not body.oracle_resource.strip() or (body.type == "equipment" and not body.organization.strip()):
        raise HTTPException(422, "Enter the Oracle resource and its Nonlabor Resource Organization")
    table = tables.equipment if body.type == "equipment" else tables.items
    if not await db.one(select(table.c.number).where(table.c.number == body.local_number.strip())):
        raise HTTPException(422, "Select an existing CostBridge resource")
    return await _save_nonlabor_config("resource_mappings", values, ("business_unit_name", "type", "local_number"), member)


@api.get("/erp/nonlabor/inventory-items")
async def oracle_inventory_items(number: str, member: dict = Depends(require_role(*ERP_ROLES))):
    if not number.strip() or len(number) > 300:
        raise HTTPException(422, "Enter an exact Oracle inventory item number")
    _, adapter = oracle_connection(member)
    if not adapter:
        raise HTTPException(400, "Oracle connection is not configured")
    return await adapter._get_all("fscmRestApi", "itemsV2", {
        "q": f"ItemNumber='{oq(number.strip())}'", "fields": "ItemId,ItemNumber,OrganizationCode,PrimaryUOMValue,ItemDescription"}, cap=20)


async def _prepare_cost_payload_for_oracle(payload: dict, *, labor_check: list | None = None) -> dict:
    """Resolve Oracle context, preserving source details and recording explicit demo date mappings."""
    prepared = dict(payload)
    project_number = str(prepared.get("ProjectNumber") or "").strip()
    task_number = str(prepared.get("TaskNumber") or "").strip()
    expenditure_date = _date_part(prepared.get("ExpenditureItemDate"))

    if not project_number or not task_number or not expenditure_date:
        raise HTTPException(400, "Cost line is missing its original project, task or expenditure date")
    source_date = prepared.get("CostBridgeSourceExpenditureItemDate") or expenditure_date
    expenditure_date = oracle_expenditure_date(project_number, task_number, source_date)
    prepared["ExpenditureItemDate"] = expenditure_date
    if expenditure_date != source_date:
        prepared["CostBridgeSourceExpenditureItemDate"] = source_date
    else:
        prepared.pop("CostBridgeSourceExpenditureItemDate", None)
    project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
    if not _oracle_project(project):
        raise HTTPException(400, f"Project {project_number} is not synced from Oracle; sample/local projects cannot be pushed")
    task = await db.one(select(tables.tasks).where(
        tables.tasks.c.project_number == project_number, tables.tasks.c.number == task_number,
        or_(tables.tasks.c.status.is_(None), tables.tasks.c.status.not_in(["Closed", "Inactive"])),
    ))
    await _require_oracle_chargeable_task(project, task, expenditure_date, expenditure_date)

    person_number = str(prepared.get("PersonNumber") or "").strip()
    if person_number:
        members = await _require_project_employees(project, {person_number}, expenditure_date)
        if labor_check is not None:
            ids = {str(row["person_id"]) for row in members[person_number] if not team_eligibility([row], expenditure_date)}
            if len(ids) != 1 or not project.get("erp_id"):
                raise HTTPException(409, "Refresh the project and worker identity before sending this labor cost.")
            labor_check.extend((project["erp_id"], project["roster_revision"], ids.pop(), expenditure_date))
    business_unit = project.get("client") or project.get("business_unit_name")
    if not business_unit:
        raise HTTPException(400, f"Project {project_number} has no synced Oracle Business Unit. Sync Projects before retrying.")

    prepared["BusinessUnit"] = business_unit
    bu_config = await db.one(select(tables.erp_bu_config).where(tables.erp_bu_config.c.business_unit_name == business_unit))
    settings = await get_settings()
    oracle_settings = settings.get("oracle") or {}
    ts = (bu_config or {}).get("transaction_source") or prepared.get("TransactionSource") or oracle_settings.get("transaction_source")
    if not ts or ts == "CostBridge":
        ts = "External Time Entry System"
    prepared["TransactionSource"] = ts

    # Document / DocumentEntry, ExpenditureType and NonlaborResourceOrganization rules live in
    # engine.apply_oracle_line_rules so build_cost_transactions() and this push-time check never drift apart.
    prepared = apply_oracle_line_rules(prepared, ts, bu_config, oracle_settings)

    prepared["TransactionCurrency"] = (bu_config or {}).get("currency") or prepared.get("TransactionCurrency") or settings.get("currency", "USD")
    expenditure_org = (bu_config or {}).get("default_expenditure_org")
    if expenditure_org:
        prepared["ExpenditureOrganization"] = expenditure_org
    else:
        prepared.pop("ExpenditureOrganization", None)

    kind = "equipment" if prepared.get("NonlaborResource") else "material" if prepared.get("InventoryItemNumber") else None
    if kind:
        prepared = mapped_nonlabor(prepared, oracle_settings, business_unit, kind)

    if project.get("sponsored_flag"):
        mapping = None
        if task_number:
            mapping = await db.one(select(tables.project_award_map).where(
                tables.project_award_map.c.project_number == project_number,
                tables.project_award_map.c.task_number == task_number,
            ))
        if not mapping:
            mapping = await db.one(select(tables.project_award_map).where(
                tables.project_award_map.c.project_number == project_number,
                tables.project_award_map.c.task_number.is_(None),
            ))
        if not mapping or not mapping.get("award_number") or not mapping.get("funding_source"):
            raise HTTPException(400, detail={
                "code": "PJC_AWARD_REQUIRED", "title": "Award and Funding Source Required",
                "message": f"Sponsored project {project_number} needs a task-specific or project-level Award and Funding Source mapping.",
                "owner": "Cost Controller", "action": "assign_award",
            })
        prepared["AwardNumber"] = mapping["award_number"]
        prepared["FundingSource"] = mapping["funding_source"]
    else:
        prepared.pop("AwardNumber", None)
        prepared.pop("FundingSource", None)
    return prepared


@api.get("/erp/batches")
async def erp_batches(before: str | None = Query(None, max_length=128), member: dict = Depends(require_role(*ERP_ROLES))):
    await recover_expired_batches(database=db)
    batch = tables.erp_batches
    started = func.coalesce(batch.c.started_at, "")
    query = select(batch).order_by(started.desc(), batch.c.id.desc()).limit(200)
    if before:
        anchor = await db.one(select(batch.c.started_at).where(batch.c.id == before))
        if not anchor:
            raise HTTPException(404, "Batch history changed. Refresh the page and try again.")
        date = anchor["started_at"] or ""
        query = query.where(or_(started < date, and_(started == date, batch.c.id < before)))
    return [_batch_view(row) for row in await db.all(query)]


@api.get("/erp/batches/{batch_id}/synced-records")
async def erp_synced_records(batch_id: str, page: int = Query(1, ge=1, le=2147483647),
                             member: dict = Depends(require_role(*ERP_ROLES))):
    batch = tables.erp_batches
    pages = tables.erp_pull_result_pages
    result = await db.one(select(batch.c.entity, batch.c.count, pages.c.records)
        .select_from(batch.outerjoin(pages, and_(pages.c.batch_id == batch.c.id, pages.c.page == page)))
        .where(batch.c.id == batch_id, batch.c.direction == "pull", batch.c.status == "success"))
    if not result or result["entity"] not in SYNC_RESULT_COLUMNS:
        raise HTTPException(404, "Completed data pull not found")
    total = result["count"] or 0
    if page > 1 and (page - 1) * SYNC_RESULT_PAGE_SIZE >= total:
        raise HTTPException(404, "Synced records page not found")
    return {"columns": SYNC_RESULT_COLUMNS[result["entity"]], "records": result["records"],
            "total": total, "page_size": SYNC_RESULT_PAGE_SIZE}


def _batch_view(row):
    error = row.get("error") or ""
    if any(marker in error.lower() for marker in ("sqlalchemy", "asyncpg", "[sql:", "on conflict")):
        error = ("Oracle returned duplicate master-data keys. Refresh the sync; ask the integration administrator to reconcile conflicting Oracle identities if it continues."
                 if "cardinality" in error.lower() or "second time" in error.lower() else
                 "Master-data refresh failed. Saved data was preserved; ask the integration administrator to review the server log.")
    return {**{key: value for key, value in row.items() if key not in {"worker_id", "lease_until"}}, "error": error or None}


@api.get("/erp/cost-transactions")
async def erp_costs(status: Optional[str] = None, member: dict = Depends(require_role(*ERP_ROLES)),
                    batch_id: Optional[str] = None, search: str | None = Query(None, max_length=128)):
    cost, batch = tables.cost_transactions, tables.erp_batches
    tx, run = tables.transactions, tables.erp_auto_send_runs
    q = [cost.c.status == status] if status else []
    if batch_id:
        q.append(cost.c.batch_id == batch_id)
    if search and (term := search.strip().lower()):
        q.append(or_(*(func.lower(field).contains(term, autoescape=True) for field in (
            cost.c.ref, cost.c.oracle_unprocessed_reference, cost.c.oracle_final_reference,
            cost.c.payload["OriginalTransactionReference"].astext, cost.c.payload["PersonNumber"].astext,
            cost.c.payload["ProjectNumber"].astext, cost.c.payload["TaskNumber"].astext))))
    return [_erp_cost_view(row) for row in await db.all(
        select(cost, tx.c.date.label("work_date"), batch.c.started_at.label("push_requested_at"),
               batch.c.by.label("push_requested_by"), run.c.cutoff_at.label("scheduled_for"),
               run.c.time_zone.label("schedule_time_zone"))
        .join(tx, tx.c.id == cost.c.transaction_id)
        .outerjoin(batch, (batch.c.id == cost.c.batch_id) & (batch.c.direction == "push"))
        .outerjoin(run, run.c.id == batch.c.auto_send_run_id)
        .where(*q).order_by(cost.c.created_at.desc()).limit(2000)
    )]


@api.get("/erp/cost-transactions/{cost_id}/history")
async def erp_cost_history(cost_id: str, member: dict = Depends(require_role(*ERP_ROLES))):
    log, cost = tables.audit, tables.cost_transactions
    return await db.all(select(log.c.id, log.c.action, log.c.by, log.c.at)
                        .join(cost, cost.c.id == log.c.entity_id)
                        .where(log.c.entity == "cost_transaction", cost.c.id == cost_id)
                        .order_by(log.c.at.desc(), log.c.id.desc()).limit(100))


def _erp_cost_view(row: dict) -> dict:
    """Expose Oracle's returned identifier as text, preserving large ID precision."""
    reference, final_reference = saved_references(row)
    state = delivery_state(row)
    held = bool(row.get("send_started_at") or reference or final_reference)
    if state in ("queued", "needs_attention") and held:
        state = "unconfirmed"
    public = {key: value for key, value in row.items() if key != "send_account"}
    return {**public, "oracle_status": state, "resend_held": state == "unconfirmed" and held,
            "hold_review_available": hold_review_available(row),
            "oracle_unprocessed_reference": reference or None,
            "oracle_final_reference": final_reference}


app.include_router(api)
app.include_router(oracle_sso_router)
from backend.entry_context import router as entry_router
app.include_router(entry_router)
from backend.staffing import router as staffing_router
app.include_router(staffing_router)
from backend.auto_send import router as auto_send_router
app.include_router(auto_send_router)
from backend.work_defaults import router as work_defaults_router, work_default_for
app.include_router(work_defaults_router)
app.include_router(md)
app.include_router(clerk_router)
_cors = [o.strip().rstrip("/") for o in os.environ.get("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()]
if "*" in _cors:
    raise RuntimeError("CORS_ORIGINS must list explicit origins: '*' cannot be combined with credentialed cookies")
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(CORSMiddleware, allow_credentials=True, allow_origins=_cors,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
                   expose_headers=[at.TOKEN_HEADER])
