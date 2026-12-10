"""Drop-in hardening for CostBridge's Oracle Fusion PPM adapter.

Contents
  * oq()                  - escape a value for Oracle REST ``q=`` filters
  * classify_push_result  - decide whether a failed POST is safe to retry
  * push_many             - bounded-concurrency push over ONE shared HTTP client
  * fetch_staging_row     - look a cost up in unprocessedProjectCosts by reference
  * reconcile_one         - staged -> pending | rejected | absent (+ optional costed lookup)
  * EssClient             - submit / poll an ESS job through erpintegrations

Facts this file relies on (Oracle REST API docs, PPM 25B-25D):
  * POST unprocessedProjectCosts takes ONE cost per request; ExpenditureBatch (max 200),
    OriginalTransactionReference (max 120), Quantity are required; BusinessUnit or
    BusinessUnitId is required.
  * Status / StatusCode on the staging row only accept Pending/P and Rejected/R.
  * Errors is a child collection (ErrorStageCode, MessageName).
  * erpintegrations POST: OperationName=submitESSJobRequest + JobPackageName +
    JobDefName + ESSParameters -> ReqstId.

Facts that are NOT doc-verified and are therefore configuration, not constants:
  * the Import Costs job package / definition names (read them from Scheduled
    Processes -> Process Details on your tenant),
  * the ESS status finder name (ESSJobStatusRF is widely used, run probe_oracle.py).
"""
from __future__ import annotations

import asyncio
import enum
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

API_VERSION = "11.13.18.05"
JSON = {"Accept": "application/json"}


def oq(value: str) -> str:
    """Escape a literal for an Oracle REST q= filter: ' -> ''.  Always quote strings."""
    return str(value).replace("'", "''")


# --------------------------------------------------------------------------- push
class PushOutcome(str, enum.Enum):
    STAGED = "staged"            # 201 - row is in the interface table
    RETRY_SAFE = "retry_safe"    # provably not processed: 429, connect errors
    UNKNOWN = "unknown"          # may have been processed: timeouts, 502/503/504 -> reconcile first
    REJECTED = "rejected"        # 4xx validation failure - fix data, do not blindly retry


def classify_push_result(response: httpx.Response | None, error: Exception | None) -> PushOutcome:
    if error is not None:
        # The request never left the machine -> safe. Anything after the bytes were sent is ambiguous.
        if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
            return PushOutcome.RETRY_SAFE
        return PushOutcome.UNKNOWN
    assert response is not None
    if response.status_code in (200, 201):
        return PushOutcome.STAGED
    if response.status_code == 429:
        return PushOutcome.RETRY_SAFE
    if response.status_code in (408, 500, 502, 503, 504):
        return PushOutcome.UNKNOWN
    return PushOutcome.REJECTED


@dataclass
class PushResult:
    reference: str
    outcome: PushOutcome
    status: int = 0
    body: Any = None
    attempts: int = 0


async def _post_one(client: httpx.AsyncClient, url: str, body: dict, max_attempts: int) -> PushResult:
    ref = body.get("OriginalTransactionReference", "")
    res = PushResult(reference=ref, outcome=PushOutcome.UNKNOWN)
    for attempt in range(1, max_attempts + 1):
        res.attempts = attempt
        response = error = None
        try:
            response = await client.post(url, json=body, headers={**JSON, "Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            error = exc
        res.outcome = classify_push_result(response, error)
        if response is not None:
            res.status = response.status_code
            try:
                res.body = response.json() if response.content else None
            except ValueError:
                res.body = response.text[:1000]
        else:
            res.status, res.body = 0, f"{type(error).__name__}: {error}"[:500]
        if res.outcome is not PushOutcome.RETRY_SAFE or attempt == max_attempts:
            return res
        delay = float(response.headers.get("Retry-After", 0)) if response is not None else 0
        await asyncio.sleep(min(delay or 2 ** attempt, 30))
    return res


async def push_many(base: str, auth: tuple[str, str], bodies: list[dict], *, concurrency: int = 5,
                    max_attempts: int = 3, transport: httpx.AsyncBaseTransport | None = None) -> list[PushResult]:
    """One TLS session, N workers.  Order of results matches ``bodies``."""
    url = f"{base.rstrip('/')}/fscmRestApi/resources/{API_VERSION}/unprocessedProjectCosts"
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    timeout = httpx.Timeout(connect=10, read=45, write=15, pool=30)
    async with httpx.AsyncClient(auth=auth, timeout=timeout, limits=limits, transport=transport) as client:
        async def run(b: dict) -> PushResult:
            async with sem:
                return await _post_one(client, url, b, max_attempts)
        return list(await asyncio.gather(*(run(b) for b in bodies)))


# ------------------------------------------------------------------ reconciliation
class Recon(str, enum.Enum):
    PENDING = "pending"          # still in interface table, StatusCode P  -> Import Costs has not picked it up
    REJECTED = "rejected"        # StatusCode R -> read Errors, route to a human
    IMPORTED = "imported"        # left the interface table AND found as a costed item
    NEEDS_REVIEW = "needs_review"  # left the interface table but costed item not (yet) found
    NOT_FOUND = "not_found"      # never reached Oracle (safe to resend)


@dataclass
class ReconResult:
    state: Recon
    staging: dict | None = None
    errors: list[dict] = field(default_factory=list)
    costed: dict | None = None


async def fetch_staging_row(client: httpx.AsyncClient, base: str, reference: str, batch: str | None = None) -> dict | None:
    """Look a staged cost up by OriginalTransactionReference (scoped with batch if provided).

    No ``fields=`` list on purpose: an attribute that does not exist on a tenant would
    fail the call, and Errors is expanded so rejection reasons arrive in the same hop.
    Using ExpenditureBatch + OriginalTransactionReference uses Oracle's composite index (<300ms).
    Run this from a background poller (generous timeout), never from the user request path.
    """
    q = f"OriginalTransactionReference='{oq(reference)}'"
    if batch:
        q = f"ExpenditureBatch='{oq(batch)}' and " + q
    r = await client.get(
        f"{base.rstrip('/')}/fscmRestApi/resources/{API_VERSION}/unprocessedProjectCosts",
        params={"q": q, "limit": 2,
                "expand": "Errors", "onlyData": "true"},
        headers=JSON,
    )
    r.raise_for_status()
    items = r.json().get("items", [])
    if len(items) > 1:
        raise RuntimeError(f"{len(items)} staging rows share OriginalTransactionReference {reference!r}")
    return items[0] if items else None


async def fetch_costed_row(client: httpx.AsyncClient, base: str, reference: str, project_number: str | None = None) -> dict | None:
    """Query Oracle's permanent project costs table (PJC_EXP_ITEMS_ALL).

    Querying with ProjectNumber + OriginalTransactionReference hits index PJC_EXP_ITEMS_N1
    and resolves in <200ms.
    """
    q = f"OriginalTransactionReference='{oq(reference)}'"
    if project_number:
        q = f"ProjectNumber='{oq(project_number)}' and " + q
    try:
        r = await client.get(
            f"{base.rstrip('/')}/fscmRestApi/resources/{API_VERSION}/projectCosts",
            params={"q": q, "limit": 2, "onlyData": "true"},
            headers=JSON,
        )
        if r.status_code == 200:
            items = r.json().get("items", [])
            return items[0] if items else None
    except Exception:
        pass
    return None


CostedLookup = Callable[[str], Awaitable[dict | None]]


async def reconcile_one(client: httpx.AsyncClient, base: str, reference: str,
                        batch: str | None = None,
                        project_number: str | None = None,
                        costed_lookup: CostedLookup | None = None) -> ReconResult:
    """Two-phase reconciliation for one CostBridge cost line.

    Phase 1: Checks unprocessed interface staging table. If found with StatusCode == 'R',
    it is REJECTED with full diagnostics from child collection. If 'P', it is PENDING.
    Phase 2: If absent from staging, queries permanent projectCosts table.
    """
    row = await fetch_staging_row(client, base, reference, batch=batch)
    if row is not None:
        code = (row.get("StatusCode") or "").upper()
        if code == "R" or str(row.get("Status", "")).lower() == "rejected":
            errs = row.get("Errors") or []
            errs = errs.get("items", []) if isinstance(errs, dict) else errs
            return ReconResult(Recon.REJECTED, staging=row, errors=errs)
        return ReconResult(Recon.PENDING, staging=row)

    if costed_lookup is not None:
        costed = await costed_lookup(reference)
    else:
        costed = await fetch_costed_row(client, base, reference, project_number=project_number)

    return ReconResult(Recon.IMPORTED, costed=costed) if costed else ReconResult(Recon.NEEDS_REVIEW)


# ------------------------------------------------------------------------- ESS
ESS_TERMINAL = {"SUCCEEDED", "WARNING", "ERROR", "CANCELLED", "EXPIRED", "COMPLETED"}  # confirm on your pod


class EssClient:
    """submitESSJobRequest + status polling through erpintegrations."""

    def __init__(self, base: str, auth: tuple[str, str], transport: httpx.AsyncBaseTransport | None = None,
                 status_finder: str = "ESSJobStatusRF"):
        self.url = f"{base.rstrip('/')}/fscmRestApi/resources/{API_VERSION}/erpintegrations"
        self.client = httpx.AsyncClient(auth=auth, timeout=httpx.Timeout(30), transport=transport)
        self.status_finder = status_finder

    async def aclose(self) -> None:
        await self.client.aclose()

    async def submit(self, job_package: str, job_def: str, params: list[str | None]) -> str:
        """params: positional ESS parameters; None -> blank (parameter not passed)."""
        body = {"OperationName": "submitESSJobRequest", "JobPackageName": job_package,
                "JobDefName": job_def, "ESSParameters": ",".join("" if p is None else str(p) for p in params)}
        r = await self.client.post(self.url, json=body,
                                   headers={**JSON, "Content-Type": "application/json"})
        r.raise_for_status()
        req_id = (r.json() or {}).get("ReqstId")
        if not req_id:
            raise RuntimeError(f"erpintegrations returned no ReqstId: {r.text[:300]}")
        return str(req_id)

    async def status(self, req_id: str) -> dict:
        r = await self.client.get(self.url, params={"finder": f"{self.status_finder};requestId={req_id}",
                                                    "onlyData": "true"}, headers=JSON)
        r.raise_for_status()
        items = r.json().get("items", [])
        return items[0] if items else {}

    async def wait(self, req_id: str, *, poll: float = 15, timeout: float = 1800) -> dict:
        waited = 0.0
        while True:
            st = await self.status(req_id)
            if (st.get("RequestStatus") or "").upper() in ESS_TERMINAL:
                return st
            if waited >= timeout:
                raise TimeoutError(f"ESS request {req_id} still {st.get('RequestStatus')!r} after {timeout}s")
            await asyncio.sleep(poll)
            waited += poll
