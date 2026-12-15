"""Live, selection-scoped Oracle data for field capture.

Oracle reads complete before short persistence transactions. Responses use the
current caller's Oracle credentials and never fall back to an old roster after
a failed refresh. Crews, plans and application rates remain local business data.
"""
import asyncio
import json
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date as Date
from fastapi import APIRouter, Depends, HTTPException, Query, Response
import httpx
from sqlalchemy import and_, case, select, update, delete, or_, func, literal, exists, null
from sqlalchemy.dialects.postgresql import insert as pg_insert, JSONB
from backend.core import ACTIVE, db, delegated_oracle_adapter, tables, new_id, now_iso, oracle_creds, require_role
from backend.database import roster_revisions
from backend.erp import get_adapter, _oracle_bool, _iso_date
from backend.engine import DEFAULT_SETTINGS
from backend.oracle_data import unique_records, OracleDataConflict
from backend.oracle_policy import oracle_expenditure_date, team_eligibility
from backend.oracle_reconcile import oq
from backend.nonlabor import cost_route, LABOR_ENTRIES
from backend import auth_tokens as at

router = APIRouter(prefix="/api/entry")
PROJECT_FIELDS = "ProjectId,ProjectNumber,ProjectName,ProjectStatus,BusinessUnitName,SponsoredFlag,ProjectStartDate,ProjectEndDate"
PROJECT_READ_TTL = 45
PROJECT_READ_LIMIT = 128
_project_reads = OrderedDict()
_catalog_requests = {}

TASK_FIELDS = "TaskNumber,TaskName,ChargeableFlag,LowestLevelTask,TaskStartDate,TaskFinishDate,TransactionStartDate,TransactionCompletionDate"
CAPTURE = {"labor": {"admin", "foreman", "project_manager"}, "equipment": {"admin", "foreman", "project_manager"},
           "material": {"admin", "foreman", "store_manager"}}


def adapter_for(member, optional=False, credentials=None):
    if member.get("_oidc_issuer"):
        return delegated_oracle_adapter(member)
    try:
        user, password = credentials or oracle_creds(member)
    except HTTPException:
        if optional:
            return None
        raise HTTPException(409, "Sign in with an authorized Oracle account to refresh this project.")
    adapter = get_adapter(user=user, password=password)
    if not adapter and not optional:
        raise HTTPException(409, "Configure the Oracle connection before using Oracle projects.")
    return adapter


def project_record(row):
    return {"number": str(row["ProjectNumber"]).strip(), "name": (row.get("ProjectName") or "").strip(),
            "client": (row.get("BusinessUnitName") or "").strip(), "erp_id": row.get("ProjectId"),
            "status": row.get("ProjectStatus") or "Active", "sponsored_flag": _oracle_bool(row.get("SponsoredFlag")) is True,
            "source": "oracle", "start_date": _iso_date(row.get("ProjectStartDate")), "end_date": _iso_date(row.get("ProjectEndDate") or row.get("ProjectFinishDate"))}


def open_record(row):
    return str(row.get("status") or "Active").casefold() not in {"closed", "inactive", "completed", "cancelled", "rejected", "on hold", "disposed"}


def in_window(row, day):
    return (not row.get("start_date") or row["start_date"] <= day) and (not row.get("end_date") or day <= row["end_date"])


def equipment_choices(resources, mappings, project_number, plans, business_unit=None):
    """Offer mapped or registered Business Unit equipment, including legacy draft assignments."""
    mapped = {row["local_number"]: row for row in mappings if row.get("local_number")
        and str(row.get("oracle_resource") or "").strip() and str(row.get("organization") or "").strip()}
    planned = {line.get("resource_number") for plan in plans for line in plan.get("lines", []) if line.get("resource_type") == "equipment"}
    out = []
    for row in resources:
        if not open_record(row) or str(row.get("availability") or "").casefold() == "disposed":
            continue
        mapping = mapped.get(row["number"])
        unit = row.get("business_unit_name")
        in_unit = bool(unit and unit == business_unit)
        legacy = not unit and (row.get("current_project") == project_number or row["number"] in planned)
        if not mapping and (row.get("source") == "sample" or not (in_unit or legacy)):
            continue
        out.append({**row, "oracle_resource": mapping["oracle_resource"] if mapping else None,
            "oracle_mapping_ready": bool(mapping), "checked_by": "configured_mapping" if mapping else
            "business_unit_catalog" if in_unit else "project_equipment_assignment"})
    return out


def submission_ready(context, selected):
    integration = context.get("integration") or {}
    if not integration.get("required"):
        return True
    mapped = {row["number"] for row in context["resources"] if row.get("oracle_mapping_ready")}
    return bool(integration.get("route_ready") and set(selected) <= mapped)


def seal_context(member, kind, scope, resources):
    # The foreman must not be able to decode material rates from a signed JWT.
    # AES-GCM protects prices, binds the snapshot to this login and scope, and
    # gives previews a short lifetime. Saves always re-read Oracle independently.
    snapshot = {"user": member["user_id"], "role": member["role"], "kind": kind, "scope": scope,
                "expires": time.time()+90, "resources": [{k: row.get(k) for k in ("number", "unit_cost", "uom")} for row in resources]}
    return at.encrypt_secret(json.dumps(snapshot), "entry:" + (member.get("sid") or member["user_id"]))


def open_context(member, token, body):
    try:
        snapshot = json.loads(at.decrypt_secret(token, "entry:" + (member.get("sid") or member["user_id"])))
        scope = {"project_number": body.project_number, "task_number": body.task_number, "crew_id": body.crew_id or "", "date": body.date}
        if snapshot["user"] != member["user_id"] or snapshot["role"] != member["role"] or snapshot["kind"] != body.type or snapshot["scope"] != scope or snapshot["expires"] < time.time():
            raise ValueError("Stale selection")
        return {"ready": True, "resources": snapshot["resources"]}
    except (at.AuthError, ValueError, KeyError, TypeError):
        raise HTTPException(409, "Refresh the project data before checking or submitting these rows.")


async def persist(table, rows, keys, fields=None):
    """Upsert only ERP-owned fields; keep IDs, local grades and local rate overrides."""
    rows = unique_records(rows, keys, "erp_id" if table.name == "projects" else "person_id" if table.name == "employees" else None)
    if not rows:
        return
    allowed = set(table.c.keys()) - {"id"}
    documents = [{"id": new_id(), **{k: v for k, v in row.items() if k in allowed}, "source": "oracle", "synced_at": now_iso()} for row in rows]
    for offset in range(0, len(documents), 500):
        chunk = documents[offset:offset + 500]
        statement = pg_insert(table).values(chunk)
        changed = set(fields or chunk[0].keys()) - {"id", *keys}
        await db.execute(statement.on_conflict_do_update(index_elements=keys,
            set_={k: statement.excluded[k] for k in changed},
            where=or_(table.c.source == "oracle", table.c.erp_id.is_not(None)) if table.name == "projects"
                else table.c.source == "oracle" if "source" in table.c else None))


class RosterChanged(OracleDataConflict):
    def __init__(self):
        super().__init__("The Oracle project team changed during this check. Refresh the project data and try again.")


async def start_roster_read():
    return await db.scalar(select(roster_revisions.next_value()))


async def advance_roster(project_number, read_revision):
    projects = tables.projects
    # A database-issued revision orders readers across processes. The project
    # retains it even when the last team member is removed.
    result = await db.execute(update(projects).where(projects.c.number == project_number,
        projects.c.roster_revision < read_revision).values(roster_revision=read_revision).returning(projects.c.number))
    if result.scalar_one_or_none() is None:
        raise RosterChanged()


async def persist_team(project_number, people, team, *, read_revision):
    """Publish a complete roster and its revision together after Oracle returns."""
    async with db.transaction():
        await advance_roster(project_number, read_revision)
        numbers = {person["number"]: person for person in people}
        stored = await db.all(select(tables.employees.c.number, tables.employees.c.person_id, tables.employees.c.source)
            .where(tables.employees.c.number.in_(numbers))) if numbers else []
        for row in stored:
            incoming = numbers[row["number"]]
            if row.get("source") != "oracle" or (row.get("person_id") is not None
                    and str(row["person_id"]) != str(incoming["person_id"])):
                raise OracleDataConflict(f"Employee {row['number']} conflicts with an existing employee identity. Ask the project setup team to resolve it before refreshing.")
        await persist(tables.employees, people, ["number"])
        await db.execute(delete(tables.project_team_members).where(
            tables.project_team_members.c.project_number == project_number))
        await persist(tables.project_team_members, team, ["project_number", "team_member_id"])


def public_failure(error):
    if isinstance(error, HTTPException):
        return error
    if isinstance(error, OracleDataConflict):
        return HTTPException(409, str(error))
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (401, 403):
        return HTTPException(502, "Oracle access could not be verified. Sign in with an authorized Oracle account and refresh. Your entry has been kept.")
    return HTTPException(502, "Oracle is temporarily unavailable. Your entry has been kept; refresh the project data before submitting.")


async def live_projects(adapter, timings=None):
    async with oracle_session(adapter):
        return await _live_projects(adapter, timings)


@dataclass
class CatalogRequest:
    task: asyncio.Task
    waiters: int = 0


async def read_project_catalog(adapter, session, timings):
    """Share simultaneous full-list reads during an authenticated session."""
    async def load():
        rows = await live_projects(adapter, timings)
        return rows, now_iso()

    if not session:
        return await load()
    key = (session, getattr(adapter, "base", ""))
    request = _catalog_requests.get(key)
    joined = request is not None and not request.task.done()
    started = time.monotonic()
    if not joined:
        request = CatalogRequest(asyncio.create_task(load()))
        _catalog_requests[key] = request
    request.waiters += 1
    try:
        result = await asyncio.shield(request.task)
        if joined:
            timings["catalog_wait"] = (time.monotonic() - started) * 1000
        return result
    finally:
        request.waiters -= 1
        if not request.waiters:
            if _catalog_requests.get(key) is request:
                _catalog_requests.pop(key)
            request.task.cancel()
            await asyncio.gather(request.task, return_exceptions=True)


@asynccontextmanager
async def oracle_session(adapter):
    if adapter is not None and callable(getattr(adapter, "connection", None)):
        async with adapter.connection():
            yield
    else:
        yield


async def _live_projects(adapter, timings=None):
    started = time.monotonic()
    rows = await adapter.pull("projects")
    if timings is not None:
        timings["oracle"] = (time.monotonic() - started) * 1000
    started = time.monotonic()
    rows = await save_project_choices(rows)
    if timings is not None:
        timings["postgresql"] = (time.monotonic() - started) * 1000
    return rows


async def save_project_choices(rows):
    rows = unique_records([{**row, "source": "oracle"} for row in rows], ["number"], "erp_id")
    if not rows:
        return []
    async with db.transaction():
        project = tables.projects
        fields = ({field for row in rows for field in row} & set(project.c.keys())) | {"erp_id"}
        stored = await db.all(select(*(project.c[field] for field in sorted(fields)))
            .where(project.c.number.in_([row["number"] for row in rows])))
        by_number = {row["number"]: row for row in stored}
        for row in rows:
            existing = by_number.get(row["number"])
            if existing and existing.get("erp_id") and str(existing["erp_id"]) != str(row.get("erp_id")):
                raise OracleDataConflict(f"Oracle project {row['number']} has a different identity from the saved project. Ask the integration administrator to reconcile it.")
        local = {r["number"] for r in stored if r.get("source") != "oracle" and not r.get("erp_id")}
        rows = [row for row in rows if row["number"] not in local]
        changes = [row for row in rows if row["number"] not in by_number or any(
            row[field] != by_number[row["number"]].get(field) for field in fields if field in row)]
        await persist(project, changes, ["number"])
    return [row for row in rows if open_record(row)]


async def live_tasks(adapter, project):
    raw = await adapter._get_all("fscmRestApi", f"projects/{project['erp_id']}/child/Tasks",
        {"fields": TASK_FIELDS, "orderBy": "TaskNumber"}, cap=20000)
    return unique_records([{"project_number": project["number"], "number": str(r["TaskNumber"]).strip(),
        "name": r.get("TaskName") or str(r["TaskNumber"]), "chargeable": _oracle_bool(r.get("ChargeableFlag")),
        "lowest_level": _oracle_bool(r.get("LowestLevelTask")), "start_date": _iso_date(r.get("TransactionStartDate") or r.get("TaskStartDate")),
        "end_date": _iso_date(r.get("TransactionCompletionDate") or r.get("TaskFinishDate")), "source": "oracle", "status": "Active"}
        for r in raw if r.get("TaskNumber")], ["project_number", "number"])


async def _gather_reads(*awaitables):
    """Overlap independent HTTP reads and finish cancellation before closing the client."""
    tasks = [asyncio.create_task(awaitable) for awaitable in awaitables]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def live_team(adapter, project, day=None, notices=None, *, dated_notices=None):
    raw = await adapter._get_all("fscmRestApi", f"projects/{project['erp_id']}/child/ProjectTeamMembers",
        {"fields": "TeamMemberId,PersonId,PersonName,ProjectRole,StartDate,FinishDate,TrackTimeFlag", "orderBy": "TeamMemberId"}, cap=20000)
    # The saved roster serves all work dates, not only the current picker's day.
    # Resolve this project's complete roster before replacing it; otherwise a
    # cold May/June refresh could remove one another's otherwise valid members.
    ids = sorted({int(r["PersonId"]) for r in raw if r.get("PersonId")})
    semaphore = asyncio.Semaphore(4)
    async def workers(person_id):
        async with semaphore:
            return await adapter._get_all("hcmRestApi", "workers", {"q": f"PersonId={person_id}",
                "fields": "PersonId,PersonNumber;names:DisplayName", "expand": "names"}, cap=2)
    # A missing current HCM identity must not be supplied by a saved identity.
    # TrackTimeFlag is preserved as metadata, never invented as a permission.
    batches = await _gather_reads(*(workers(person_id) for person_id in ids))
    people = {}
    for person_id, batch in zip(ids, batches):
        for worker in batch:
            if str(worker.get("PersonId")) != str(person_id) or not worker.get("PersonNumber"):
                continue
            names = worker.get("names") or []
            names = names.get("items", []) if isinstance(names, dict) else names
            people[int(worker["PersonId"])] = {"number": str(worker["PersonNumber"]).strip(), "person_id": int(worker["PersonId"]),
                "name": (names[0].get("DisplayName") if names else None) or str(worker["PersonNumber"]), "source": "oracle", "status": "Active"}
    team = []
    for row in raw:
        person = people.get(int(row["PersonId"])) if row.get("PersonId") else None
        if person and not row.get("TeamMemberId"):
            raise OracleDataConflict("Oracle returned a team assignment without its reference. The saved team was kept; refresh or ask the project team owner to check the assignment.")
        if not person:
            window = {"start_date": _iso_date(row.get("StartDate")), "end_date": _iso_date(row.get("FinishDate"))}
            name = str(row.get("PersonName") or "A project team member").strip()
            message = f"{name} is not available for time entry because Oracle has not supplied a verified employee record. Ask the project team owner to check the employee link, then refresh."
            if dated_notices is not None:
                dated_notices.append((window, message))
            elif notices is not None and (not day or in_window(window, day)):
                notices.append(message)
            continue
        team.append({"project_number": project["number"], "employee_number": person["number"], "person_id": person["person_id"],
            "team_member_id": int(row["TeamMemberId"]), "project_role": row.get("ProjectRole"), "start_date": _iso_date(row.get("StartDate")),
            "end_date": _iso_date(row.get("FinishDate")), "track_time": _oracle_bool(row.get("TrackTimeFlag")), "source": "oracle"})
    return unique_records(list(people.values()), ["number"], "person_id"), unique_records(team, ["project_number", "team_member_id"], "person_id")


async def live_materials(adapter, mappings, items, day, currency, notices, *, observations=None):
    known = {row["number"]: row for row in items}
    sem = asyncio.Semaphore(4)

    async def read(remote):
        return await _gather_reads(
            adapter._get_all("fscmRestApi", "itemsV2", {"q": f"ItemNumber='{oq(remote)}'"}, cap=2000),
            adapter._get_all("fscmRestApi", "itemCosts", {"q": f"ItemNumber='{oq(remote)}'"}, cap=5000))

    async def verify(mapping):
        local = known.get(mapping.get("local_number"))
        if not local or not open_record(local):
            return None
        remote = str(mapping.get("oracle_resource") or "").strip()
        if not remote:
            return None
        async with sem:
            if observations is None:
                inventory, costs = await read(remote)
            else:
                # The Oracle queries are undated. Apply the work date and cost
                # rules below to their raw results separately for each entry.
                pending = observations.get(remote)
                if pending is None:
                    pending = observations[remote] = asyncio.create_task(read(remote))
                inventory, costs = await asyncio.shield(pending)
        inventory = [row for row in inventory if str(row.get("ItemNumber") or "").strip() == remote]
        units = {str(row.get(key) or "").strip().casefold() for row in inventory for key in ("PrimaryUOMValue", "PrimaryUOMCode")}
        unit = str(local.get("uom") or "").strip().casefold()
        equivalent_each = unit in {"ea", "each"} and bool(units & {"ea", "each"})
        if not inventory or (unit not in units and not equivalent_each):
            notices.append(f"{local['number']}: Oracle item or matching unit could not be verified; this item is unavailable.")
            return None
        candidates = [row for row in costs if str(row.get("ItemNumber") or "").strip() == remote
            and row.get("TotalUnitCost") is not None and (not row.get("CurrencyCode") or row["CurrencyCode"] == currency)
            and (not row.get("EffectiveStartDate") or row["EffectiveStartDate"][:10] <= day)
            and (not row.get("EffectiveEndDate") or row["EffectiveEndDate"][:10] >= day)
            and (not row.get("CostAsOfDate") or row["CostAsOfDate"][:10] <= day)
            and (not local.get("cost_org") or row.get("CostOrganizationName") == local["cost_org"])]
        latest = max((row.get("CostAsOfDate") or "" for row in candidates), default=None)
        candidates = [row for row in candidates if row.get("CostAsOfDate", "") == latest]
        choices = {(row.get("CostOrganizationName"), row.get("CostBook"), float(row["TotalUnitCost"])) for row in candidates}
        if len(choices) != 1:
            notices.append(f"{local['number']}: Oracle did not return a unique unit cost for this date and currency. Consumption charges need a verified price.")
            return {**local, "unit_cost": None, "currency": currency, "oracle_resource": remote,
                    "oracle_mapping_ready": True, "checked_by": "oracle_inventory"}
        cost = candidates[0]
        return {**local, "unit_cost": float(cost["TotalUnitCost"]), "cost_org": cost.get("CostOrganizationName"),
                "currency": currency, "oracle_resource": remote, "oracle_mapping_ready": True, "checked_by": "oracle_inventory_and_cost"}
    return [row for row in await _gather_reads(*(verify(mapping) for mapping in mappings)) if row]


def context_snapshot(kind, project_number, task_number, day, *, issue_roster_revision=True):
    project_filter = tables.projects.c.number == project_number
    oracle_project = exists(select(tables.projects.c.number).where(project_filter,
        or_(tables.projects.c.source == "oracle", tables.projects.c.erp_id.is_not(None))))
    resource_table = getattr(tables, {"labor": "employees", "equipment": "equipment", "material": "items"}[kind])
    def rows(table, *conditions):
        query = select(table).where(*conditions)
        if table.name == "hour_types": query = query.order_by(table.c["order"])
        if table.name == "plans": query = query.order_by(table.c.published_at.desc().nulls_last(), table.c.id)
        data = query.subquery(table.name + "_context")
        return select(func.coalesce(func.jsonb_agg(func.to_jsonb(data.table_valued())), literal([], JSONB))).select_from(data).scalar_subquery()
    project = select(func.to_jsonb(tables.projects.table_valued())).where(project_filter).scalar_subquery()
    settings = select(func.to_jsonb(tables.settings.table_valued())).where(tables.settings.c.id == "global").scalar_subquery()
    resources = (rows(resource_table, or_(~oracle_project, resource_table.c.source.is_distinct_from("oracle")))
        if kind == "labor" else rows(resource_table) if task_number else literal([], JSONB))
    roster_read = case((oracle_project, roster_revisions.next_value())) if kind == "labor" and issue_roster_revision else null()
    return select(func.jsonb_build_object(
        "project", project, "settings", settings, "resources", resources,
        "roster_read_revision", roster_read,
        "plans", rows(tables.plans, tables.plans.c.project_number == project_number, tables.plans.c.task_number == task_number,
            tables.plans.c.status == "published", tables.plans.c.start_date <= day, tables.plans.c.end_date >= day),
        "crews", rows(tables.crews, or_(tables.crews.c.project_number == project_number,
            and_(~oracle_project, tables.crews.c.project_number.is_(None)))),
        "tasks", rows(tables.tasks, tables.tasks.c.project_number == project_number, ~oracle_project),
        "hour_types", rows(tables.hour_types, tables.hour_types.c.resource_type == kind),
        "reasons", rows(tables.reason_codes, tables.reason_codes.c.resource_type == kind),
        "bonuses", rows(tables.bonus_rates) if kind == "labor" else literal([], JSONB),
        "lookups", rows(tables.lookups, tables.lookups.c.type == "BONUS_TYPE") if kind == "labor" else literal([], JSONB),
        "business_units", rows(tables.erp_bu_config)).cast(JSONB))


async def context(member, kind, project_number, task_number, crew_id, day, adapter=None, private=False, reuse_project=False,
                  refresh=False, plan_id=None, *, verified_project=None, selected_items=None):
    adapter = adapter or adapter_for(member, optional=True)
    async with oracle_session(adapter):
        try:
            return await _context(member, kind, project_number, task_number, crew_id, day, adapter, private, reuse_project,
                                  refresh, plan_id, verified_project=verified_project, selected_items=selected_items)
        except RosterChanged:
            return await _context(member, kind, project_number, task_number, crew_id, day, adapter, private, reuse_project,
                                  True, plan_id, verified_project=verified_project, selected_items=selected_items)


async def _verified_project(adapter, saved_project):
    project_number = saved_project["number"]
    raw = await adapter._get_all("fscmRestApi", "projects", {
        "q": f"ProjectNumber='{oq(project_number)}'", "fields": PROJECT_FIELDS}, cap=100)
    projects = unique_records([project_record(row) for row in raw if row.get("ProjectNumber")], ["number"], "erp_id")
    if len(projects) != 1 or projects[0]["number"] != project_number:
        raise HTTPException(409, "This project is no longer available to your Oracle account. Refresh the project list.")
    if saved_project.get("erp_id") and str(saved_project["erp_id"]) != str(projects[0]["erp_id"]):
        raise OracleDataConflict("This Oracle project has a different identity from the saved project. Ask the integration administrator to reconcile it.")
    return projects[0]


async def live_project_context(adapter, saved_project, kind, day, notices, *, dated_notices=None):
    """Fetch the same live data without waiting for the project GET before its children.

    A known Oracle ID lets these GETs overlap. Identity/access verification still
    has to succeed before anything is published. Legacy rows without an ID take
    the original project-first path. There is no completed-response cache.
    """
    async def children(project):
        team = (live_team(adapter, project, day, notices, dated_notices=dated_notices)
                if kind == "labor" else asyncio.sleep(0, result=([], [])))
        return await _gather_reads(live_tasks(adapter, project), team)

    if saved_project.get("erp_id"):
        project_read = asyncio.create_task(_verified_project(adapter, saved_project))
        child_read = asyncio.create_task(children(saved_project))
        try:
            # Preserve the original project-verification error precedence while
            # allowing its independent child GETs to run during that wait.
            project = await project_read
            tasks, team_data = await child_read
        finally:
            for read in (project_read, child_read):
                if not read.done():
                    read.cancel()
            await asyncio.gather(project_read, child_read, return_exceptions=True)
    else:
        project = await _verified_project(adapter, saved_project)
        tasks, team_data = await children(project)
    return project, tasks, team_data


@dataclass(frozen=True)
class VerifiedProject:
    project: dict
    tasks: list[dict]
    people: list[dict]
    team: list[dict]
    checked_at: str
    notices: list[str]
    dated_notices: list[tuple[dict, str]]
    material_reads: dict[str, asyncio.Task] = field(default_factory=dict)


def exclude_local_workers(people, team, local_numbers, notices):
    if any(person["number"] in local_numbers for person in people):
        notices.append("Some Oracle workers conflict with local employee IDs and were excluded. Ask the master-data administrator to reconcile them.")
        people = [person for person in people if person["number"] not in local_numbers]
        team = [row for row in team if row["employee_number"] not in local_numbers]
    return people, team


async def persist_entry_project(project, tasks, people, team, *, read_revision, persist_header=True):
    async with db.transaction():
        if read_revision is not None:
            await persist_team(project["number"], people, team, read_revision=read_revision)
        if persist_header:
            await persist_project_tasks(project, tasks)


async def read_week_project(adapter, saved_project, kind):
    """Verify and publish the shared Oracle data once per week request."""
    for attempt in range(2):
        revision = await start_roster_read() if kind == "labor" else None
        notices, dated_notices = [], []
        project, tasks, (people, team) = await live_project_context(adapter, saved_project, kind, None,
                                                                  notices, dated_notices=dated_notices)
        checked_at = now_iso()
        if people:
            employee = tables.employees
            local_numbers = await db.all(select(employee.c.number).where(employee.c.source.is_distinct_from("oracle"),
                employee.c.number.in_({person["number"] for person in people})))
            people, team = exclude_local_workers(people, team, {row["number"] for row in local_numbers}, notices)
        try:
            await persist_entry_project(project, tasks, people, team, read_revision=revision)
        except RosterChanged:
            if attempt == 1:
                raise
        else:
            return VerifiedProject(project, tasks, people, team, checked_at, notices, dated_notices)


async def entry_project_read(adapter, saved_project, kind, day, notices, *, session, refresh=False):
    """Reuse only date-independent Oracle reads for this authenticated session."""
    if not session:
        result = await live_project_context(adapter, saved_project, kind, day, notices)
        return (*result, True, now_iso(), None)
    group = "labor" if kind == "labor" else "nonlabor"
    key = (session, getattr(adapter, "base", ""), group, saved_project["number"], saved_project.get("erp_id"))
    alternate = key[:2] + ("nonlabor" if group == "labor" else "labor",) + key[3:]
    cached = _project_reads.get(key)
    current_revision = saved_project.get("roster_revision", 0) if kind == "labor" else None
    if not refresh and cached and cached.get("persisted") and cached.get("roster_revision") == current_revision and cached["expires"] > time.monotonic():
        _project_reads.move_to_end(key)
        notices.extend(message for window, message in cached["notices"] if in_window(window, day))
        return (*cached["data"], False, cached["checked_at"], None)
    sibling = _project_reads.get(alternate)
    reuse_header = not refresh and sibling and sibling.get("persisted") and sibling["expires"] > time.monotonic()
    if refresh:
        _project_reads.pop(alternate, None)
    if reuse_header and group == "nonlabor":
        project, tasks, _ = sibling["data"]
        return project, tasks, ([], []), False, sibling["checked_at"], None
    # An earlier request finishing after a refresh must not repopulate the cache.
    slot = {"expires": 0}
    _project_reads[key] = slot
    _project_reads.move_to_end(key)
    if len(_project_reads) > PROJECT_READ_LIMIT:
        _project_reads.popitem(last=False)
    dated_notices = []
    try:
        if reuse_header:
            project, tasks, _ = sibling["data"]
            team = await live_team(adapter, project, day, notices, dated_notices=dated_notices)
            result = project, tasks, team
        else:
            result = await live_project_context(adapter, saved_project, kind, day, notices, dated_notices=dated_notices)
    except (Exception, asyncio.CancelledError):
        if _project_reads.get(key) is slot:
            _project_reads.pop(key)
        raise
    checked_at = now_iso()
    expires = min(time.monotonic() + PROJECT_READ_TTL, sibling["expires"]) if reuse_header else time.monotonic() + PROJECT_READ_TTL
    slot.update(expires=expires, data=result, notices=dated_notices, checked_at=checked_at, reused_header=bool(reuse_header))
    notices.extend(message for window, message in dated_notices if in_window(window, day))
    return (*result, True, checked_at, slot)


def invalidate_project_reads(project_number, kind):
    group = "labor" if kind == "labor" else "nonlabor"
    for key in list(_project_reads):
        if key[2:4] == (group, project_number):
            _project_reads.pop(key, None)


async def persist_project_tasks(project, tasks):
    await persist(tables.projects, [project], ["number"])
    await persist(tables.tasks, tasks, ["project_number", "number"])
    await db.execute(update(tables.tasks).where(tables.tasks.c.project_number == project["number"],
        tables.tasks.c.source == "oracle", tables.tasks.c.number.not_in([row["number"] for row in tasks])).values(status="Inactive"))


async def work_options(member, project_number, refresh=False):
    """Load the project header without fetching workers, material costs or rate cards."""
    project = await db.one(select(tables.projects).where(tables.projects.c.number == project_number))
    if not project or not open_record(project):
        raise HTTPException(404, "Choose an available project from the project list.")
    is_oracle = project.get("source") == "oracle" or bool(project.get("erp_id"))
    if is_oracle:
        adapter = adapter_for(member)
        async with oracle_session(adapter):
            project, tasks, _, fetched, _, slot = await entry_project_read(adapter, project, "equipment",
                Date.today().isoformat(), [], session=member.get("sid"), refresh=refresh)
        if fetched:
            async with db.transaction():
                await persist_project_tasks(project, tasks)
            if slot is not None:
                slot.update(persisted=True, roster_revision=None)
        if not open_record(project):
            raise HTTPException(409, "Oracle has closed this project. Choose another project.")
    else:
        tasks = await db.all(select(tables.tasks).where(tables.tasks.c.project_number == project_number))
    crew, plan = tables.crews, tables.plans
    crew_scope = crew.c.project_number == project_number if is_oracle else or_(
        crew.c.project_number == project_number, crew.c.project_number.is_(None))
    crews, plans = await _gather_reads(
        db.all(select(crew.c.id, crew.c.name).where(crew_scope).order_by(crew.c.name)),
        db.all(select(plan.c.kind, plan.c.task_number, plan.c.crew_id, plan.c.start_date, plan.c.end_date,
            plan.c.lines.contains([{"resource_type": "labor"}]).label("labor"),
            plan.c.lines.contains([{"resource_type": "equipment"}]).label("equipment"))
            .where(plan.c.project_number == project_number, plan.c.status == "published")),
    )
    eligible = [row for row in tasks if open_record(row) and (
        (_oracle_bool(row.get("chargeable")) is True and _oracle_bool(row.get("lowest_level")) is True)
        if is_oracle else _oracle_bool(row.get("chargeable")) is not False)]
    return {"project": project, "oracle": is_oracle, "tasks": eligible, "crews": crews, "plans": plans}


@router.get("/work-options")
async def entry_work_options(project_number: str, refresh: bool = False, member: dict = Depends(require_role(*ACTIVE))):
    try:
        return await work_options(member, project_number, refresh=refresh)
    except Exception as error:
        raise public_failure(error) from error


async def labor_plan_preview(plan, resources, saved, live_workers, *, is_oracle):
    planned = {line["resource_number"]: line.get("hours", {}) for line in plan["lines"]
               if line.get("resource_type") == "labor" and line.get("resource_number")}
    available = {row["number"] for row in resources}
    workers = {row["number"]: row for row in saved + live_workers if row["number"] in planned}
    missing = planned.keys() - workers.keys()
    if missing:
        employees = tables.employees
        rows = await db.all(select(employees.c.number, employees.c.name, employees.c.source, employees.c.status)
                            .where(employees.c.number.in_(missing)))
        workers.update((row["number"], row) for row in rows)

    rows = []
    for number, hours in planned.items():
        worker = workers.get(number, {})
        if number in available:
            reason = None
        elif worker.get("source") == "sample" and is_oracle:
            reason = "Sample employee. Replace with the actual Oracle worker in Planning."
        elif worker and not open_record(worker):
            reason = "Inactive employee in Master Data."
        elif worker.get("source") == "local" and is_oracle:
            reason = "Local employee. Select the actual Oracle worker in Planning."
        elif is_oracle:
            reason = "No verified Oracle project assignment for this date."
        else:
            reason = "Employee unavailable in Master Data."
        rows.append({"number": number, "name": worker.get("name"), "hours": hours, "reason": reason})
    return rows


def crew_plan_choice(plan):
    return {key: plan.get(key) for key in ("id", "shift", "start_date", "end_date")}


def material_plan_choice(plan):
    return {**crew_plan_choice(plan), "items": sorted({line["item_number"] for line in plan["lines"]})}


async def _context(member, kind, project_number, task_number, crew_id, day, adapter=None, private=False,
                   reuse_project=False, refresh=False, plan_id=None, *, verified_project=None, selected_items=None):
    if kind not in CAPTURE or member["role"] not in CAPTURE[kind]:
        raise HTTPException(403, "Not allowed")
    Date.fromisoformat(day)
    notices = []
    snapshot = await db.scalar(context_snapshot(kind, project_number, task_number, day,
                                                issue_roster_revision=verified_project is None))
    project, settings = snapshot["project"], snapshot["settings"] or DEFAULT_SETTINGS
    plans, all_crews, local_resources = snapshot["plans"], snapshot["crews"], snapshot["resources"]
    is_oracle = bool(project and (project.get("source") == "oracle" or project.get("erp_id")))
    hour_types, reasons, bonuses, lookups = snapshot["hour_types"], snapshot["reasons"], snapshot["bonuses"], snapshot["lookups"]
    tasks = snapshot["tasks"] if not is_oracle else []
    if not project:
        raise HTTPException(404, "Select a project from the refreshed project list.")
    people, team = [], []
    checked_at = None
    if verified_project is not None:
        verified = verified_project.project
        if not is_oracle or project["number"] != verified["number"] or str(project.get("erp_id")) != str(verified["erp_id"]):
            raise OracleDataConflict("The saved Oracle project changed during this check. Refresh the project and try again.")
        project, tasks = verified, verified_project.tasks
        people, team, checked_at = verified_project.people, verified_project.team, verified_project.checked_at
        effective_day = oracle_expenditure_date(project_number, task_number, day)
        notices.extend(verified_project.notices)
        notices.extend(message for window, message in verified_project.dated_notices if in_window(window, effective_day))
    elif is_oracle:
        adapter = adapter or adapter_for(member)
        effective_day = oracle_expenditure_date(project_number, task_number, day) if task_number else day
        session = member.get("sid") if reuse_project and not private else None
        reads_team = kind == "labor" and bool(task_number)
        read_kind = "equipment" if kind == "labor" and not reads_team else kind
        read_revision = snapshot["roster_read_revision"] if reads_team else None
        project, tasks, team_data, fetched, checked_at, cache_slot = await entry_project_read(
            adapter, project, read_kind, effective_day, notices, session=session, refresh=refresh)
        conflicting = {row["number"] for row in local_resources if kind == "labor" and row.get("source") != "oracle"}
        people, team = exclude_local_workers(*team_data, conflicting, notices)
        if fetched:
            await persist_entry_project(project, tasks, people, team, read_revision=read_revision,
                                        persist_header=not (cache_slot and cache_slot.get("reused_header")))
            if cache_slot is not None:
                cache_slot.update(persisted=True, roster_revision=read_revision)
    bu = next((row for row in snapshot["business_units"] if row["business_unit_name"] == project.get("client")), None)
    task_options = [row for row in tasks if open_record(row) and (
        (_oracle_bool(row.get("chargeable")) is True and _oracle_bool(row.get("lowest_level")) is True)
        if is_oracle else _oracle_bool(row.get("chargeable")) is not False)]
    eligible_tasks = [row for row in task_options
        if in_window(row, oracle_expenditure_date(project_number, row["number"], day))
        and in_window(project, oracle_expenditure_date(project_number, row["number"], day)) and open_record(project)]
    selected_task = next((row for row in eligible_tasks if row["number"] == task_number), None)
    if not eligible_tasks:
        notices.append("No chargeable tasks are available for this work date. Review the task dates in Oracle or select the actual date of work.")
    elif task_number and not selected_task:
        notices.append("The selected task is no longer available for this date. Select a task from the refreshed list.")
    crew_plans = [plan for plan in plans if plan["kind"] == "crew" and any(line.get("resource_type") == kind for line in plan["lines"])]
    crews = [crew for crew in all_crews if any(plan.get("crew_id") == crew["id"] for plan in crew_plans)]
    material = kind == "material"
    options = ([row for row in plans if row["kind"] == "material"] if material
               else [row for row in crew_plans if crew_id and row.get("crew_id") == crew_id])
    choices = options if selected_task else []
    plan = next((row for row in choices if row["id"] == plan_id), None) if plan_id else choices[0] if len(choices) == 1 else None
    if choices and not plan and (len(choices) > 1 or plan_id):
        notices.append("Choose a material plan to fill the rows, or add items manually." if material
                       else "Choose a published shift plan for this crew and work date, or switch to manual entry.")
    crew_valid = not crew_id or any(crew["id"] == crew_id for crew in all_crews)
    unplanned_crew = bool(crew_id and kind != "material" and not choices)
    resources = [row for row in local_resources if open_record(row)]
    integration = {"required": is_oracle and kind in {"equipment", "material"}, "type": kind,
        "business_unit_name": project.get("client"), "route_ready": True, "mapping_count": 0, "messages": []}
    if is_oracle and kind == "labor":
        effective = oracle_expenditure_date(project_number, task_number, day) if task_number else day
        resources = [person for person in people if team_eligibility([row for row in team if row["employee_number"] == person["number"]], effective) is None]
        if selected_task and not resources:
            notices.append("No employees have a verified Oracle project assignment covering this date. Ask the project manager to update the Oracle team, then refresh.")
    elif is_oracle:
        oracle = settings.get("oracle") or {}
        route = cost_route(oracle, project.get("client"), kind)
        mappings = [row for row in oracle.get("resource_mappings", []) if row.get("business_unit_name") == project.get("client") and row.get("type") == kind]
        integration["route_ready"] = bool(route and all(str(route.get(key) or "").strip() for key in
            ("transaction_source", "document", "document_entry", "expenditure_type", "expenditure_org"))
            and str(route.get("document_entry", "")).strip().casefold() not in LABOR_ENTRIES)
        integration["mapping_count"] = sum(bool(str(row.get("oracle_resource") or "").strip())
            and (kind == "material" or bool(str(row.get("organization") or "").strip())) for row in mappings)
        if kind == "material":
            mapped_numbers = {row["local_number"] for row in mappings}
            planned_numbers = {line.get("item_number") for option in choices for line in option["lines"]}
            verify_mappings = mappings if selected_items is None else [row for row in mappings if row["local_number"] in selected_items]
            verified = await live_materials(adapter, verify_mappings, resources, oracle_expenditure_date(project_number, task_number, day),
                (bu or {}).get("currency") or settings.get("currency", "USD"), notices,
                observations=verified_project.material_reads if verified_project is not None else None
            ) if selected_task and integration["route_ready"] else []
            by_number = {row["number"]: row for row in verified}
            # Pulling items from a plan and creating manual rows use the same Business Unit catalog.
            unit_name = integration["business_unit_name"]
            resources = [by_number.get(row["number"], {**row, "oracle_mapping_ready": False, "unit_cost": None})
                for row in resources if row["number"] in mapped_numbers
                or (row.get("source") != "sample" and bool(unit_name) and row.get("business_unit_name") == unit_name)
                or (not row.get("business_unit_name") and row["number"] in planned_numbers)]
        else:
            resources = equipment_choices(resources, mappings, project_number, crew_plans, project.get("client"))
    if crew_id and kind == "labor":
        allowed = {line.get("resource_number") for line in (plan or {}).get("lines", []) if line.get("resource_type") == kind}
        resources = [row for row in resources if row["number"] in allowed]
    if not selected_task or not crew_valid:
        resources = []
    integration["ready"] = not integration["required"] or bool(integration["route_ready"] and any(row.get("oracle_mapping_ready") for row in resources))
    scope = {"project_number": project_number, "task_number": task_number, "crew_id": crew_id or "", "date": day}
    token = seal_context(member, kind, scope, resources) if is_oracle else None
    labor_plan = None
    if not private and kind == "labor" and plan and selected_task:
        labor_plan = await labor_plan_preview(plan, resources, local_resources, people, is_oracle=is_oracle)
    if member["role"] == "foreman" and not private:
        resources = [{k: v for k, v in row.items() if k != "unit_cost"} for row in resources]
    return {"project": project, "tasks": eligible_tasks, "task_options": task_options, "crews": crews,
            "crew_options": all_crews, "resources": resources,
            "unplanned_crew": unplanned_crew, "crew_available": crew_valid,
            "selection": {"project_available": open_record(project), "task_available": bool(selected_task), "task": selected_task,
                          "oracle_expenditure_date": oracle_expenditure_date(project_number, task_number, day) if is_oracle and selected_task else None},
            "integration": integration, "labor_plan": labor_plan,
            "hour_types": hour_types, "reason_codes": reasons, "bonus_rates": bonuses, "lookups": lookups,
            "plan": plan if selected_task else None,
            "plan_choices": [(material_plan_choice if material else crew_plan_choice)(row) for row in choices],
            "messages": list(dict.fromkeys(notices + integration["messages"])), "source": "oracle" if is_oracle else "local",
            "checked_at": checked_at or now_iso(), "scope": scope, "context_token": token,
            "ready": bool(selected_task and resources and crew_valid and (kind != "labor" or not unplanned_crew))}


@router.get("/projects")
async def projects(response: Response, search: str | None = Query(None, min_length=2, max_length=80),
                   member: dict = Depends(require_role(*ACTIVE))):
    response.headers["Cache-Control"] = "no-store"
    term = search.strip() if search is not None else None
    if term is not None and len(term) < 2:
        raise HTTPException(422, "Enter at least two characters of the project name or number.")

    def matches(row):
        return term is None or term.casefold() in f"{row['number']} {row['name']}".casefold()

    try:
        adapter = adapter_for(member, optional=True)
        if adapter:
            if term is not None:
                observed = await adapter.search_projects(term, PROJECT_FIELDS)
                records = [project_record(row) for row in observed if row.get("ProjectNumber") and row.get("ProjectId")]
                rows = await save_project_choices([row for row in records if matches(row) and open_record(row)])
                return {"projects": rows, "source": "oracle", "checked_at": now_iso()}
            timings = {}
            rows, checked_at = await read_project_catalog(adapter, member.get("sid"), timings)
            response.headers["Server-Timing"] = ", ".join(f"{name};dur={duration:.1f}" for name, duration in timings.items())
            return {"projects": rows, "source": "oracle", "checked_at": checked_at}
        rows = await db.all(select(tables.projects).where(tables.projects.c.source.is_distinct_from("oracle"), tables.projects.c.erp_id.is_(None)))
        return {"projects": [row for row in rows if open_record(row) and matches(row)], "source": "local", "checked_at": now_iso()}
    except Exception as error:
        raise public_failure(error) from error


@router.get("/context")
async def entry_context(type: str, project_number: str, work_date: Date = Query(alias="date"), task_number: str = "", crew_id: str = "",
                        refresh: bool = False, plan_id: str | None = None, member: dict = Depends(require_role(*ACTIVE))):
    try:
        return await context(member, type, project_number, task_number, crew_id, work_date.isoformat(),
                             reuse_project=True, refresh=refresh, plan_id=plan_id)
    except Exception as error:
        raise public_failure(error) from error
