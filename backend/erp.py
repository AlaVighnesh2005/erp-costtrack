"""Oracle Fusion REST adapter.

This module deliberately does not invent project, task, employee, or date values.
Project-cost transactions are submitted with the identifiers captured and validated
by CostBridge, then remain in the Oracle unprocessed-cost staging area until Oracle's
Import Costs process completes.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import os
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from dotenv import load_dotenv
import httpx
from backend.oracle_data import unique_records
from backend.oracle_reconcile import oq

if os.environ.get("PYTHON_DOTENV_DISABLED") != "1":
    load_dotenv(Path(__file__).parent / ".env")
    load_dotenv(Path(__file__).parent / ".env.local", override=False)

API_VERSION = "11.13.18.05"
CLOSED = {"Closed", "Completed", "Rejected", "Cancelled"}
_send_owner = ContextVar("oracle_send_owner", default=(None, None, True))


@asynccontextmanager
async def sending_for_owner(guard, *, record_dispatch=None, retry_connection=True):
    """Check worker ownership immediately before a financial HTTP request."""
    token = _send_owner.set((guard, record_dispatch, retry_connection))
    try:
        yield
    finally:
        _send_owner.reset(token)


class ErpAdapter(Protocol):
    name: str
    async def test(self) -> dict: ...
    async def pull(self, entity: str) -> list[dict]: ...
    async def push_cost(self, payload: dict) -> dict: ...
    async def check_cost(self, payload: dict) -> dict: ...


def oracle_batch_name(payload: dict) -> str:
    """Keep persisted Oracle batch identities stable across checks and retries."""
    saved = payload.get("CostBridgeOracleBatch") or payload.get("ExpenditureBatch")
    if saved is not None:
        batch = str(saved).strip()
        if batch:
            return batch
    reference = str(payload.get("OriginalTransactionReference") or "").strip()
    return f"CB_BATCH_{reference}"[:80]


def _positive_oracle_id(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    identity = str(value).strip()
    return identity if identity.isascii() and identity.isdecimal() and int(identity) > 0 else None


CATALOG = {
    "PJC_AWARD_NOT_PROVIDED": {
        "title": "Award Required",
        "message": "This sponsored project requires an active Award allocation in Oracle Grants Management.",
        "owner": "Cost Controller",
        "action": "assign_award",
    },
    "PJC_FS_NOT_PROVIDED": {
        "title": "Funding Source Required",
        "message": "This sponsored project requires a valid Funding Source allocation in Oracle Grants Management.",
        "owner": "Cost Controller",
        "action": "assign_award",
    },
    "PJC_TXN_EXP_ITEM_DATE": {
        "title": "Date Outside Project Window",
        "message": "The expenditure date is outside the active project, task, or organization date window.",
        "owner": "Foreman",
        "action": "edit_line",
    },
}


def parse_oracle_error(status: int, body: Any) -> dict:
    import json

    raw = json.dumps(body, default=str) if isinstance(body, (dict, list)) else str(body or "")
    upper = raw.upper()
    for key, info in CATALOG.items():
        if key in upper:
            return {"code": key, **info}
    if "AWARD" in upper or "FUNDING SOURCE" in upper or "_CONTRACT_ID" in upper:
        return {
            "code": "PJC_AWARD_REQUIRED",
            "title": "Award Required (Sponsored Project)",
            "message": "Configure an Award and Funding Source for this sponsored project, then retry the cost line.",
            "owner": "Cost Controller",
            "action": "assign_award",
        }
    if "TASK_ID" in upper or "TASK NUMBER" in upper or "CHARGEABLE" in upper:
        return {
            "code": "PJC_INVALID_TASK",
            "title": "Task Cannot Be Charged",
            "message": "Sync Tasks / WBS and select an active, chargeable lowest-level task. CostBridge will not substitute another task.",
            "owner": "Project Manager",
            "action": "edit_line",
        }
    return {
        "code": "ORACLE_ERROR",
        "title": f"Oracle Rejected (HTTP {status})",
        "message": raw[:500] if raw else "Unknown Oracle rejection",
        "owner": "Admin",
        "action": "retry" if status in (0, 429, 500, 502, 503, 504) else "contact_admin",
    }


def _oracle_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"y", "yes", "true", "1"}:
        return True
    if text in {"n", "no", "false", "0"}:
        return False
    return None


def _iso_date(value: Any) -> str | None:
    if value in (None, ""):
        return None
    value = str(value).strip()
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def _cost_reference_conflict(payload: dict, row: dict) -> dict | None:
    fields = ("OriginalTransactionReference", "ProjectNumber", "TaskNumber", "PersonNumber",
              "NonlaborResource", "InventoryItemNumber", "TransactionSource", "Document", "DocumentEntry")
    different = [field for field in fields if payload.get(field) not in (None, "") and row.get(field) not in (None, "")
                 and str(payload[field]).strip() != str(row[field]).strip()]
    if payload.get("ExpenditureItemDate") and row.get("ExpenditureItemDate"):
        if _iso_date(payload["ExpenditureItemDate"]) != _iso_date(row["ExpenditureItemDate"]):
            different.append("ExpenditureItemDate")
    if payload.get("Quantity") is not None and row.get("Quantity") is not None:
        try:
            if Decimal(str(payload["Quantity"])) != Decimal(str(row["Quantity"])):
                different.append("Quantity")
        except InvalidOperation:
            different.append("Quantity")
    if not different:
        return None
    message = f"Oracle shows different values for {', '.join(different)} under this reference. Review the original cost in Oracle before sending again."
    return {"ok": False, "status": 200, "reconciled": True, "outcome_unknown": True, "reference_conflict": True,
            "imported": False, "staged": False, "check_error": message,
            "oracle_status": "unconfirmed", "parsed_issue": {
                "code": "ORACLE_COST_VALUES_DIFFER", "title": "Oracle cost details differ",
                "message": message,
                "owner": "Cost Controller", "action": "reconcile"}}


class OracleBearerAuth(httpx.Auth):
    def __init__(self, token: str):
        self._token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


class OracleFusionAdapter:
    name = "Oracle Fusion PPM"

    def __init__(self, base: str, user: str, password: str = "", *, bearer_token: str | None = None,
                 request_auth: httpx.Auth | None = None, trust_env: bool = True):
        self.base = "".join(base.split()).rstrip("/")
        self.auth = request_auth or (OracleBearerAuth(bearer_token) if bearer_token else (user.strip(), password))
        self.trust_env = trust_env
        self._session = ContextVar("oracle_http_session", default=None)

    @asynccontextmanager
    async def connection(self):
        existing = self._session.get()
        if existing is not None:
            yield existing
            return
        async with httpx.AsyncClient(auth=self.auth, timeout=60, trust_env=self.trust_env) as client:
            token = self._session.set(client)
            try:
                yield client
            finally:
                self._session.reset(token)

    def _url(self, service: str, resource: str) -> str:
        return f"{self.base}/{service}/resources/{API_VERSION}/{resource}"

    async def search_projects(self, term, fields):
        value = f"'%{oq(term)}%'"
        async with self.connection() as client:
            response = await client.get(self._url("fscmRestApi", "projects"),
                params={"q": f"UPPER(ProjectNumber) LIKE UPPER({value}) OR UPPER(ProjectName) LIKE UPPER({value})",
                        "fields": fields, "limit": 30, "onlyData": "true"},
                headers={"Accept": "application/json", "REST-Framework-Version": "4"}, timeout=18)
        response.raise_for_status()
        body = response.json()
        rows = body.get("items") if isinstance(body, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Oracle returned an invalid project search response")
        return rows

    async def worker_search_page(self, params: dict, offset: int, limit: int) -> tuple[list[dict], bool]:
        async with self.connection() as client:
            response = await client.get(self._url("hcmRestApi", "workers"),
                params={**params, "limit": limit, "offset": offset, "onlyData": "true"},
                headers={"Accept": "application/json", "REST-Framework-Version": "4"})
        response.raise_for_status()
        body = response.json()
        rows = body.get("items") if isinstance(body, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Invalid Oracle worker search response")
        return rows, bool(body.get("hasMore"))

    async def create_project_team_member(self, project_id: int, payload: dict) -> str | None:
        async with self.connection() as client:
            response = await client.post(self._url("fscmRestApi", f"projects/{project_id}/child/ProjectTeamMembers"),
                json=payload, headers={"Accept": "application/json"}, timeout=30)
        response.raise_for_status()
        body = response.json()
        return _positive_oracle_id(body.get("TeamMemberId")) if isinstance(body, dict) else None

    async def read_cost_roster(self, project_id: int) -> dict:
        rows = await self._get_all("fscmRestApi", f"projects/{project_id}/child/ProjectTeamMembers", {
            "fields": "PersonId,TeamMemberId,StartDate,FinishDate", "orderBy": "TeamMemberId"}, cap=20000)
        roster = {}
        for row in rows:
            person = _positive_oracle_id(row.get("PersonId"))
            if not person:
                continue
            start, end = _iso_date(row.get("StartDate")), _iso_date(row.get("FinishDate"))
            if (not _positive_oracle_id(row.get("TeamMemberId")) or (row.get("StartDate") and not start)
                    or (row.get("FinishDate") and not end) or (start and end and end < start)):
                raise ValueError("Oracle returned an incomplete project assignment")
            roster.setdefault(person, []).append({"start_date": start, "end_date": end})
        return roster

    async def _get_all(
        self,
        service: str,
        resource: str,
        params: dict | None = None,
        cap: int = 5000,
        *,
        page_size: int = 200,
        prefetch_second: bool = False,
    ) -> list[dict]:
        out: list[dict] = []
        async with self.connection() as client:
            async def read_page(offset):
                response = await client.get(
                    self._url(service, resource),
                    params={**(params or {}), "limit": min(page_size, cap - offset), "offset": offset, "onlyData": "true"},
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                body = response.json()
                rows = body.get("items") if isinstance(body, dict) else None
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise RuntimeError(f"Oracle returned an invalid collection for {resource}")
                return rows, bool(body.get("hasMore"))

            # Overlap at most one ordered page. If Oracle caps the first page below
            # the requested limit, continue using the actual returned row count.
            ahead = asyncio.create_task(read_page(page_size)) if prefetch_second and page_size < cap else None
            has_more = False
            try:
                while len(out) < cap:
                    offset = len(out)
                    if ahead is not None and offset == page_size:
                        rows, has_more = await ahead
                    else:
                        rows, has_more = await read_page(offset)
                    out.extend(rows)
                    if not has_more or not rows:
                        break
                    if offset == 0 and ahead is not None and len(rows) != page_size:
                        ahead.cancel()
                        await asyncio.gather(ahead, return_exceptions=True)
                        ahead = None
                if has_more:
                    raise RuntimeError(f"Oracle {resource} exceeded the supported collection size; no partial collection will be published")
            finally:
                if ahead is not None:
                    ahead.cancel()
                    await asyncio.gather(ahead, return_exceptions=True)
        return out

    async def test(self) -> dict:
        try:
            async with httpx.AsyncClient(auth=self.auth, timeout=60.0, trust_env=self.trust_env) as client:
                response = await client.get(
                    self._url("fscmRestApi", "projects"),
                    params={"limit": 1, "onlyData": "true", "fields": "ProjectNumber"},
                    headers={"Accept": "application/json"},
                )
            return {"ok": response.is_success, "status": response.status_code,
                    "message": "" if response.is_success else response.text[:300]}
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            err = str(exc) or repr(exc)
            return {"ok": False, "status": 0, "message": f"Connection timed out: {err}"}

    async def pull(self, entity: str) -> list[dict]:
        if entity == "projects":
            rows = await self._get_all(
                "fscmRestApi", "projects",
                {"fields": "ProjectId,ProjectNumber,ProjectName,ProjectStatus,BusinessUnitName,SponsoredFlag,ProjectStartDate,ProjectEndDate", "orderBy": "ProjectId"},
                page_size=500, prefetch_second=True,
            )
            return unique_records([
                {
                    "number": str(row["ProjectNumber"]).strip(),
                    "name": (row.get("ProjectName") or "").strip(),
                    "erp_id": row.get("ProjectId"),
                    "client": (row.get("BusinessUnitName") or "").strip(),
                    "status": row.get("ProjectStatus") or "",
                    "sponsored_flag": bool(_oracle_bool(row.get("SponsoredFlag")) or False),
                    "start_date": _iso_date(row.get("ProjectStartDate")),
                    "end_date": _iso_date(row.get("ProjectEndDate")),
                }
                for row in rows
                if row.get("ProjectNumber") and row.get("ProjectStatus") not in CLOSED
            ], ["number"], "erp_id")

        if entity == "tasks":
            projects = [p for p in await self.pull("projects") if p.get("erp_id")]
            sem = asyncio.Semaphore(10)

            async def pull_project_tasks(project: dict) -> list[dict]:
                async with sem:
                    rows = await self._get_all(
                        "fscmRestApi",
                        f"projects/{project['erp_id']}/child/Tasks",
                        {"fields": "TaskNumber,TaskName,ChargeableFlag,LowestLevelTask,ParentTaskId,TaskStartDate,TaskFinishDate,TransactionStartDate,TransactionCompletionDate"},
                    )
                out = []
                for row in rows:
                    if not row.get("TaskNumber"):
                        continue
                    out.append({
                        "project_number": project["number"],
                        "number": str(row["TaskNumber"]),
                        "name": (row.get("TaskName") or str(row["TaskNumber"])).strip(),
                        "chargeable": _oracle_bool(row.get("ChargeableFlag")),
                        "lowest_level": _oracle_bool(row.get("LowestLevelTask")),
                        "parent_task": str(row.get("ParentTaskId")) if row.get("ParentTaskId") is not None else None,
                        "start_date": _iso_date(row.get("TransactionStartDate") or row.get("TaskStartDate")),
                        "end_date": _iso_date(row.get("TransactionCompletionDate") or row.get("TaskFinishDate")),
                    })
                return out

            # Fail the sync as a whole if any project's WBS cannot be read. A partial
            # WBS sync could make non-chargeable or unknown tasks look valid locally.
            results = await asyncio.gather(*(pull_project_tasks(project) for project in projects))
            return [task for result in results for task in result]

        if entity == "employees":
            rows = await self._get_all(
                "hcmRestApi", "workers",
                {"expand": "names", "fields": "PersonId,PersonNumber;names:DisplayName"},
                cap=50000,
            )
            out = []
            for row in rows:
                names = row.get("names") or []
                names = names.get("items", []) if isinstance(names, dict) else names
                out.append({
                    "number": str(row.get("PersonNumber") or "").strip(),
                    "person_id": row.get("PersonId"),
                    "name": (names[0].get("DisplayName") if names else row.get("PersonNumber")) or row.get("PersonNumber"),
                    "grade": "Skilled",
                    "trade": "",
                })
            return [row for row in out if row["number"]]

        if entity == "project_team_members":
            projects, employees = await asyncio.gather(self.pull("projects"), self.pull("employees"))
            person_numbers = {
                int(row["person_id"]): row["number"]
                for row in employees
                if row.get("person_id") not in (None, "") and row.get("number")
            }
            sem = asyncio.Semaphore(10)

            async def pull_project_team(project: dict) -> list[dict]:
                async with sem:
                    rows = await self._get_all(
                        "fscmRestApi",
                        f"projects/{project['erp_id']}/child/ProjectTeamMembers",
                        {"fields": "TeamMemberId,PersonId,PersonName,ProjectRole,StartDate,FinishDate,TrackTimeFlag"},
                    )
                out = []
                for row in rows:
                    if row.get("PersonId") in (None, ""):
                        continue
                    person_id = int(row["PersonId"])
                    person_number = person_numbers.get(person_id)
                    if not person_number:
                        raise RuntimeError(
                            f"Project {project['number']} has team member PersonId {person_id} "
                            "that is missing from the HCM worker sync. Sync Workers (HCM), "
                            "check HCM REST permissions, and retry Project Teams."
                        )
                    team_member_id = row.get("TeamMemberId")
                    if team_member_id in (None, ""):
                        raise RuntimeError(
                            f"Oracle omitted TeamMemberId for PersonId {person_id} on project {project['number']}"
                        )
                    out.append({
                        "project_number": project["number"],
                        "employee_number": person_number,
                        "person_id": person_id,
                        "team_member_id": int(team_member_id),
                        "project_role": row.get("ProjectRole") or "",
                        "start_date": _iso_date(row.get("StartDate")),
                        "end_date": _iso_date(row.get("FinishDate")),
                        "track_time": _oracle_bool(row.get("TrackTimeFlag")),
                    })
                return out

            projects_with_ids = [p for p in projects if p.get("erp_id")]
            results = await asyncio.gather(*(pull_project_team(project) for project in projects_with_ids))
            return [member for result in results for member in result]

        if entity == "items":
            rows = await self._get_all("fscmRestApi", "itemCosts", cap=50000)
            latest = {}
            for row in rows:
                number = row.get("ItemNumber")
                if number and (number not in latest or (row.get("CostAsOfDate") or "") > (latest[number].get("CostAsOfDate") or "")):
                    latest[number] = row
            return [
                {"number": number, "description": row.get("ItemDescription") or number,
                 "uom": row.get("UOMName") or row.get("UOMCode") or "Ea",
                 "unit_cost": float(row["TotalUnitCost"]) if row.get("TotalUnitCost") not in (None, "") else None,
                 "category": row.get("ItemCategory") or "", "cost_org": row.get("CostOrganizationName") or "",
                 "currency": row.get("CurrencyCode") or "USD"}
                for number, row in latest.items()
            ]

        if entity == "budgets":
            rows = await self._get_all("fscmRestApi", "projectBudgets", {"q": "PlanVersionStatus='Current Baseline'"})
            seen = {}
            for row in rows:
                seen[(row.get("ProjectNumber"), row.get("PlanVersionId"))] = {
                    "project_number": row.get("ProjectNumber"), "erp_id": row.get("PlanVersionId"),
                    "total_cost": float(row.get("TotalPlannedRawCostInProjectCurrency") or row.get("PCRawCostAmounts") or 0),
                }
            return list(seen.values())

        raise ValueError(f"Unsupported entity {entity}")

    async def _find_existing_reference(self, reference: str, batch: str | None = None) -> dict | None:
        # A stable original reference lets a retry check Oracle before sending again.
        escaped = reference.replace("'", "''")
        q = f"OriginalTransactionReference='{escaped}'"
        if batch:
            b_esc = batch.replace("'", "''")
            q = f"ExpenditureBatch='{b_esc}' and " + q
        rows = await self._get_all(
            "fscmRestApi", "unprocessedProjectCosts",
            {"q": q},
            cap=2,
        )
        if len(rows) > 1:
            raise RuntimeError(f"Multiple Oracle costs share reference {reference}; reconcile them in Oracle before retrying")
        return rows[0] if rows else None

    async def _find_costed_reference(self, reference: str, project_number: str | None = None) -> dict | None:
        """Query final project costs using the original reference and project scope."""
        escaped = reference.replace("'", "''")
        q = f"OriginalTransactionReference='{escaped}'"
        if project_number:
            p_esc = project_number.replace("'", "''")
            q = f"ProjectNumber='{p_esc}' and " + q
        rows = await self._get_all(
            "fscmRestApi", "projectCosts",
            # Tenant releases expose different cost attribute names (RawCost
            # is rejected by the current demo pod). Request the resource's
            # supported default representation rather than an invalid fields list.
            {"q": q},
            cap=2,
        )
        if len(rows) > 1:
            raise RuntimeError(f"Multiple Oracle project costs share reference {reference}; reconcile them in Oracle before retrying")
        return rows[0] if rows else None

    @staticmethod
    def _build_oracle_body(payload: dict) -> dict:
        reference = str(payload.get("OriginalTransactionReference") or "").strip()
        project_number = str(payload.get("ProjectNumber") or "").strip()
        task_number = str(payload.get("TaskNumber") or "").strip()
        person_number = str(payload.get("PersonNumber") or "").strip() if payload.get("PersonNumber") is not None else ""
        nonlabor_resource = str(payload.get("NonlaborResource") or "").strip()
        nonlabor_org = str(payload.get("NonlaborResourceOrganization") or "").strip()
        inventory_item = str(payload.get("InventoryItemNumber") or "").strip()
        expenditure_date = _iso_date(payload.get("ExpenditureItemDate"))
        business_unit = str(payload.get("BusinessUnit") or "").strip()
        transaction_source = str(payload.get("TransactionSource") or "").strip()
        document = str(payload.get("Document") or "").strip()
        document_entry = str(payload.get("DocumentEntry") or "").strip()
        expenditure_type = str(payload.get("ExpenditureType") or "").strip()
        uom = str(payload.get("UnitOfMeasure") or "").strip()
        try:
            quantity = float(payload.get("Quantity"))
        except (TypeError, ValueError):
            quantity = 0.0

        required = {
            "OriginalTransactionReference": reference,
            "ProjectNumber": project_number,
            "TaskNumber": task_number,
            "ExpenditureItemDate": expenditure_date,
            "BusinessUnit": business_unit,
            "TransactionSource": transaction_source,
            "Document": document,
            "DocumentEntry": document_entry,
            "ExpenditureType": expenditure_type,
            "UnitOfMeasure": uom,
        }
        missing = [key for key, value in required.items() if not value]
        if missing:
            raise ValueError(f"Oracle cost line is missing required values: {', '.join(missing)}")
        if not person_number and not nonlabor_resource and not inventory_item:
            raise ValueError("A labor PersonNumber, equipment NonlaborResource, or InventoryItemNumber is required")
        if person_number and (person_number.startswith(("E-", "EMP-", "DUMMY-")) or not person_number):
            raise ValueError(f"{person_number} is not a valid synced Oracle HCM Person Number")
        if nonlabor_resource and not nonlabor_org:
            raise ValueError("NonlaborResourceOrganization is required for equipment costs")
        if (nonlabor_resource or inventory_item) and document_entry.casefold() in {"straight time", "overtime", "labor"}:
            raise ValueError("Equipment and material costs cannot use a labor document entry. Configure their Oracle routing in ERP Integration.")
        if (nonlabor_resource or inventory_item) and not str(payload.get("ExpenditureOrganization") or "").strip():
            raise ValueError("An explicit Oracle expenditure organization is required for nonlabor costs")
        if quantity <= 0:
            raise ValueError("Oracle cost quantity must be greater than zero")
        if len(reference) > 120:
            raise ValueError("OriginalTransactionReference exceeds Oracle's 120-character limit")

        flex = {
            "_PROJECT_ID_Display": project_number,
            "_TASK_ID_Display": task_number,
            "_EXPENDITURE_ITEM_DATE": expenditure_date,
            "_EXPENDITURE_TYPE_ID_Display": expenditure_type,
        }
        expenditure_org = str(payload.get("ExpenditureOrganization") or "").strip()
        if expenditure_org:
            flex["_ORGANIZATION_ID_Display"] = expenditure_org
        award_number = str(payload.get("AwardNumber") or "").strip()
        funding_source = str(payload.get("FundingSource") or "").strip()
        if bool(award_number) != bool(funding_source):
            raise ValueError("Both AwardNumber and FundingSource are required together for sponsored-project costs")
        if award_number:
            flex["_CONTRACT_ID_Display"] = award_number
            flex["_RESERVED_ATTRIBUTE1_Display"] = funding_source

        body = {
            "ExpenditureBatch": oracle_batch_name(payload),
            "BusinessUnit": business_unit,
            "TransactionSource": transaction_source,
            "Document": document,
            "DocumentEntry": document_entry,
            "Quantity": quantity,
            "UnitOfMeasure": uom,
            "TransactionCurrency": payload.get("TransactionCurrency") or "USD",
            "OriginalTransactionReference": reference,
            "ProjectStandardCostCollectionFlexfields": [flex],
        }
        if person_number:
            body["PersonNumber"] = person_number
        if nonlabor_resource:
            body["NonlaborResource"] = nonlabor_resource
            body["NonlaborResourceOrganization"] = nonlabor_org
        if inventory_item:
            body["InventoryItemNumber"] = inventory_item
        if payload.get("RawCostInTransactionCurrency") is not None:
            body["RawCostInTransactionCurrency"] = float(payload["RawCostInTransactionCurrency"])
        return body


    async def push_cost(self, payload: dict) -> dict:
        if payload.get("CostBridgeCheckExisting", True):
            existing_result = await self.reconcile_cost(payload)
            if existing_result:
                return existing_result
        body = self._build_oracle_body(payload)
        if body.get("InventoryItemNumber"):
            # Cost lookup data can be empty even when the item catalog is readable.
            # Validate the actual catalog identifier before attempting a cost POST.
            try:
                items = await self._get_all("fscmRestApi", "itemsV2", {
                    "q": "ItemNumber='" + body["InventoryItemNumber"].replace("'", "''") + "'",
                    "fields": "ItemId,ItemNumber,OrganizationCode,PrimaryUOMValue"}, cap=2000)
            except httpx.HTTPError as exc:
                raise ValueError("Could not verify the Oracle inventory item; no material cost was posted. Check item permissions/connectivity and retry.") from exc
            if not any(str(item.get("ItemNumber") or "").strip() == body["InventoryItemNumber"] for item in items):
                raise ValueError(f"Oracle inventory item {body['InventoryItemNumber']} was not found or is not accessible. Correct the material resource mapping; no cost was posted.")
        return await self._create_cost(body)

    async def reconcile_cost(self, payload: dict) -> dict | None:
        # Lookup must also work for legacy malformed bodies. It sends no POST and
        # runs before new mapping validation, so accepted costs can be recovered.
        reference = str(payload.get("OriginalTransactionReference") or "").strip()
        if not reference:
            raise ValueError("OriginalTransactionReference is required for reconciliation")
        return await self._reconcile_cost({"OriginalTransactionReference": reference,
                                           "ExpenditureBatch": oracle_batch_name(payload)}, payload)

    async def check_cost(self, payload: dict) -> dict:
        """Read Oracle's result without creating, updating or deleting any cost.

        Verified absence remains unconfirmed. Lookup failures additionally carry
        check_error so callers can preserve their last confirmed Oracle result.
        """
        reference = str(payload.get("OriginalTransactionReference") or "").strip()
        project = str(payload.get("ProjectNumber") or "").strip()
        if not reference or not project:
            raise ValueError("ProjectNumber and OriginalTransactionReference are required to check Oracle results")

        def unconfirmed(message, *, status=200, body=None, failed=False):
            result = {"ok": False, "status": status, "body": body, "staged": False, "imported": False,
                      "reconciled": True, "outcome_unknown": True, "oracle_status": "unconfirmed",
                      "parsed_issue": {"code": "ORACLE_CHECK_UNAVAILABLE" if failed else "ORACLE_RESULT_UNCONFIRMED",
                                       "title": "Oracle Status Could Not Be Checked" if failed else "Oracle Result Unconfirmed",
                                       "message": message, "owner": "Cost Controller", "action": "reconcile"}}
            if failed:
                result["check_error"] = message
            return result

        lookup = "final project costs"
        try:
            async with self.connection():
                costed = await self._find_costed_reference(reference, project)
                if costed is not None:
                    conflict = _cost_reference_conflict(payload, costed)
                    if conflict:
                        return conflict
                    identity = _positive_oracle_id(costed.get("ExpenditureItemId"))
                    if not identity:
                        return unconfirmed("Oracle returned a project cost without a verifiable matching final cost reference. No cost was sent.",
                                           body=costed, failed=True)
                    body = {**costed, "ExpenditureItemId": identity}
                    return {"ok": True, "status": 200, "body": body, "staged": False, "imported": True,
                            "reconciled": True, "outcome_unknown": False, "oracle_status": "imported", "parsed_issue": None}

                lookup = "received project costs"
                existing = await self._find_existing_reference(reference, oracle_batch_name(payload))
                if existing is None:
                    return {**unconfirmed("No matching cost is currently visible in Oracle's received or final project costs. This does not prove it is safe to resend."),
                            "oracle_absent": True}
                conflict = _cost_reference_conflict(payload, existing)
                if conflict:
                    return conflict
                identity = _positive_oracle_id(existing.get("UnprocessedTransactionReferenceId"))
                if not identity:
                    return unconfirmed("Oracle returned a received cost without a verifiable matching receipt reference. No cost was sent.",
                                       body=existing, failed=True)
                body = {**existing, "UnprocessedTransactionReferenceId": identity}
                state = str(existing.get("StatusCode") or "").strip().upper()
                description = str(existing.get("Status") or "").strip().lower()
                if state == "R" or description == "rejected":
                    errors = existing.get("Errors") or []
                    if isinstance(errors, dict):
                        errors = errors.get("items", [])
                    details = "; ".join(str(error.get("MessageText") or error.get("MessageName") or "").strip()
                                        for error in errors if isinstance(error, dict))[:500] if isinstance(errors, list) else ""
                    message = (f"Oracle's message: {details}. " if details else "Oracle received this cost but rejected it. ")
                    return {"ok": False, "status": 200, "body": body, "staged": False, "imported": False,
                            "reconciled": True, "outcome_unknown": False, "oracle_status": "needs_correction",
                            "parsed_issue": {"code": "ORACLE_EXISTING_COST_REJECTED", "title": "Oracle Cost Needs Correction",
                                "message": message + "Review the errors in Manage Unprocessed Costs, correct the existing transaction, then check its status again. Checking never resends the cost.",
                                "owner": "Cost Controller", "action": "correct_in_oracle"}}
                if state == "P" or (not state and description == "pending"):
                    return {"ok": True, "status": 200, "body": body, "staged": True, "imported": False,
                            "reconciled": True, "outcome_unknown": False, "oracle_status": "received", "parsed_issue": None}
                return unconfirmed("Oracle returned an unfamiliar transaction status. Review the original reference in Oracle; no cost was sent.",
                                   body=body, failed=True)
        except httpx.HTTPStatusError as error:
            return unconfirmed(f"Oracle returned HTTP {error.response.status_code} while checking {lookup}. Verify Oracle read access and try again; no cost was sent.",
                               status=error.response.status_code, failed=True)
        except httpx.TransportError:
            return unconfirmed(f"Oracle could not be reached while checking {lookup}. Try checking again; no cost was sent.", status=0, failed=True)
        except (RuntimeError, ValueError, TypeError):
            return unconfirmed(f"Oracle returned incomplete or conflicting results while checking {lookup}. Review the original reference in Oracle; no cost was sent.", failed=True)

    async def _reconcile_cost(self, body: dict, payload: dict) -> dict | None:
        # Reconcile retries and previously attempted queued lines before another
        # create, including results lost after an accepted POST.
        existing = await self._find_existing_reference(body["OriginalTransactionReference"], body["ExpenditureBatch"])
        if existing:
            conflict = _cost_reference_conflict(payload, existing)
            if conflict:
                return conflict
            rejected = str(existing.get("StatusCode") or "").upper() == "R" or str(existing.get("Status") or "").lower() == "rejected"
            unknown = not rejected and (str(existing.get("StatusCode") or "P").upper() != "P"
                or not _positive_oracle_id(existing.get("UnprocessedTransactionReferenceId")))
            return {
                "ok": not rejected and not unknown, "status": 200, "body": existing, "staged": not rejected and not unknown,
                "outcome_unknown": unknown,
                "reconciled": True,
                "parsed_issue": ({"code": "ORACLE_RESULT_UNKNOWN", "title": "Oracle Result Unconfirmed",
                    "message": "An existing Oracle row has no verifiable pending transaction reference. Review it in Manage Unprocessed Costs; no duplicate was sent.",
                    "owner": "Cost Controller", "action": "reconcile"} if unknown else {
                    "code": "ORACLE_EXISTING_COST_REJECTED", "title": "Existing Oracle Cost Rejected",
                    "message": "This reference is already in Oracle and was rejected. Correct it in Manage Unprocessed Costs; no duplicate was sent.",
                    "owner": "Cost Controller", "action": "reconcile",
                } if rejected else None),
            }
        costed = await self._find_costed_reference(body["OriginalTransactionReference"], payload.get("ProjectNumber"))
        if costed is not None:
            conflict = _cost_reference_conflict(payload, costed)
            if conflict:
                return conflict
            identity = _positive_oracle_id(costed.get("ExpenditureItemId"))
            if not identity:
                return {"ok": False, "status": 200, "body": costed, "staged": False, "imported": False,
                        "reconciled": True, "outcome_unknown": True, "oracle_status": "unconfirmed",
                        "parsed_issue": {"code": "ORACLE_RESULT_UNKNOWN", "title": "Oracle Result Unconfirmed",
                            "message": "An existing Oracle project cost has no verifiable final cost reference. Review it in Oracle; no duplicate was sent.",
                            "owner": "Cost Controller", "action": "reconcile"}}
            return {"ok": True, "status": 200, "body": {**costed, "ExpenditureItemId": identity}, "staged": False,
                    "imported": True, "reconciled": True, "oracle_status": "imported", "parsed_issue": None}
        return None

    async def _create_cost(self, body: dict) -> dict:
        response = None
        last_error = None
        guard, record_dispatch, retry_connection = _send_owner.get()
        attempts = 2 if retry_connection else 1
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(auth=self.auth, timeout=90.0, trust_env=self.trust_env) as client:
                    if guard is not None and not await guard():
                        raise RuntimeError("The sending worker no longer owns this batch. No new cost was sent.")
                    if record_dispatch is not None:
                        await record_dispatch(body, attempt > 0)
                    response = await client.post(
                        self._url("fscmRestApi", "unprocessedProjectCosts"),
                        json=body,
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                    )
                break
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(2.0)
                    continue
            except httpx.TransportError as exc:
                # A read/write timeout may occur after Oracle accepted the cost.
                # Do not automatically POST again with an unknown outcome.
                last_error = exc
                break

        if response is None:
            err_msg = str(last_error) or repr(last_error)
            unknown = not isinstance(last_error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            return {
                "ok": False,
                "status": 0,
                "body": f"Network/Timeout connecting to Oracle: {err_msg}",
                "outcome_unknown": unknown,
                "proven_unsent": not unknown,
                "temporary_before_send": not unknown,
                "parsed_issue": {
                    "code": "ORACLE_RESULT_UNKNOWN" if unknown else "ORACLE_CONNECTION_ERROR",
                    "title": "Oracle Result Unconfirmed" if unknown else "Oracle Connection Error",
                    "message": ("Oracle did not return a response; it may have accepted this cost. Recheck using the original reference before resending. " if unknown else "Could not connect to Oracle. ") + err_msg,
                    "owner": "Admin",
                    "action": "reconcile",
                },
                "staged": False,
            }

        try:
            response_body = response.json() if response.content else None
        except ValueError:
            response_body = response.text[:1000]
        accepted = response.is_success
        # A gateway/server failure can arrive after Oracle committed the cost.
        # An authorization or validation denial is a settled refusal only when
        # it carries no Oracle receipt and indicates a rejected request.
        unknown = response.status_code >= 500 or response.status_code in (408, 409, 429)
        parsed = None if accepted else parse_oracle_error(response.status_code, response_body)
        if accepted:
            result = response_body if isinstance(response_body, dict) else {}
            submitted = {**body}
            flexfields = body.get("ProjectStandardCostCollectionFlexfields") or []
            if flexfields:
                submitted.update(ProjectNumber=flexfields[0].get("_PROJECT_ID_Display"),
                                 TaskNumber=flexfields[0].get("_TASK_ID_Display"),
                                 ExpenditureItemDate=flexfields[0].get("_EXPENDITURE_ITEM_DATE"))
            if conflict := _cost_reference_conflict(submitted, result):
                return {**conflict, "status": response.status_code, "reconciled": False}
            state = str(result.get("StatusCode") or "P").upper()
            if state == "R" or str(result.get("Status") or "").lower() == "rejected":
                accepted = False
                parsed = {"code": "ORACLE_COST_REJECTED", "title": "Oracle Cost Rejected",
                          "message": "Oracle returned a rejected cost. Review its errors in Manage Unprocessed Costs; do not create a duplicate.",
                          "owner": "Cost Controller", "action": "reconcile"}
            elif not _positive_oracle_id(result.get("UnprocessedTransactionReferenceId")) or state != "P":
                # HTML/empty/ambiguous 2xx responses cannot establish acceptance.
                # Preserve the original reference so retry reconciles first.
                accepted, unknown = False, True
                parsed = {"code": "ORACLE_RESULT_UNKNOWN", "title": "Oracle Result Unconfirmed",
                          "message": "Oracle returned no verifiable pending transaction reference. Recheck the original reference before resending.",
                          "owner": "Admin", "action": "reconcile"}
        if unknown and not accepted:
            parsed = {"code": "ORACLE_RESULT_UNKNOWN", "title": "Oracle receipt unconfirmed",
                      "message": "Oracle returned an uncertain result. Check the original reference for its receipt.",
                      "owner": "Cost Controller", "action": "reconcile"}
        return {
            "ok": accepted,
            "status": response.status_code,
            "body": response_body,
            "parsed_issue": parsed,
            "staged": accepted,
            "outcome_unknown": unknown,
            "proven_unsent": not accepted and not unknown and response.status_code in (400, 401, 403, 404, 405, 415, 422)
                and not (isinstance(response_body, dict) and response_body.get("UnprocessedTransactionReferenceId")),
        }


def get_adapter(user: str | None = None, password: str | None = None) -> ErpAdapter | None:
    base = os.environ.get("ORACLE_FUSION_BASE")
    user = user or os.environ.get("ORACLE_USER")
    password = password or os.environ.get("ORACLE_PASSWORD")
    if base and user and password:
        return OracleFusionAdapter(base, user, password)
    return None
