"""Read-only Oracle audit: distinguish unavailable lookups from missing data.

Credentials come from the private backend environment. Only GET requests are used.
Run: .venv/Scripts/python.exe scripts/investigate_oracle.py
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ITEMS = ["CEM-OPC53", "REBAR-GR60-25MM", "RMC-M30", "PIPE-CS-6IN", "CBL-4C-95"]
FIELDS = set("UnprocessedTransactionReferenceId ExpenditureItemId TransactionNumber OriginalTransactionReference StatusCode Status ExpenditureBatch ProjectNumber TaskNumber NonlaborResource InventoryItemNumber Quantity RawCostInTransactionCurrency ExpenditureItemDate Errors ErrorStageCode MessageName ItemId ItemNumber OrganizationCode ItemDescription PrimaryUOMValue ExpenditureTypeId ExpenditureTypeName ExpenditureTypeStartDate ExpenditureTypeEndDate UnitOfMeasure UnitOfMeasureCode ExpenditureTypeClassesLOV ExpenditureTypeClassId ExpTypeClassCode ExpTypeClassName ExpTypeClassStartDate ExpTypeClassEndDate items count hasMore".split())


def safe_fields(value):
    if isinstance(value, list):
        return [safe_fields(item) for item in value]
    if isinstance(value, dict):
        return {key: safe_fields(item) for key, item in value.items() if key in FIELDS}
    return value


def literal(value: str) -> str:
    return str(value).replace("'", "''")


def classify_response(response: httpx.Response) -> dict:
    if not response.is_success:
        return {"http_status": response.status_code, "state": "unknown",
                "reason": "Endpoint unavailable or unauthorized; this does not prove that Oracle master data or configuration is absent."}
    try:
        data = response.json()
    except ValueError:
        return {"http_status": response.status_code, "state": "unknown", "reason": "Response was not JSON."}
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"http_status": response.status_code, "state": "unknown", "reason": "No valid collection was returned."}
    rows = data["items"]
    state = "found" if rows else "unknown" if data.get("hasMore") else "not_found_in_visible_scope"
    return {"http_status": response.status_code, "state": state, "count": len(rows),
            "has_more": data.get("hasMore"), "items": safe_fields(rows),
            "reason": "Results reflect this account's visible records. Empty data does not prove global absence or identify a missing privilege."}


async def probe(client: httpx.AsyncClient, base: str, name: str, resource: str, params: dict) -> dict:
    evidence = {"name": name, "resource": resource, "query": params}
    try:
        response = await client.get(f"{base}/{resource}", params={"onlyData": "true", "limit": 5, **params})
        evidence.update(classify_response(response))
    except httpx.HTTPError as error:
        evidence.update(http_status=None, state="unknown", reason=type(error).__name__ + ": no conclusive response received.")
    return evidence


async def run_audit(client: httpx.AsyncClient, base: str, reference: str, project: str,
                    items: list[str], *, reference_only=False) -> dict:
    identity = await probe(client, base, "credential_check", "projects", {
        "q": f"ProjectNumber='{literal(project)}'", "fields": "ProjectNumber", "limit": 1})
    if identity["http_status"] == 401:
        # Do not fan out repeated failed logins across every diagnostic endpoint.
        return {"checked_at_utc": datetime.now(timezone.utc).isoformat(), "reference": reference,
                "read_only": True, "evidence": [identity],
                "limitations": ["Oracle rejected authentication (HTTP 401). Other probes were not run; no master-data or setup conclusions can be drawn."]}
    ref = literal(reference)
    batch = literal(f"CB_BATCH_{reference}"[:80])
    checks = [
        ("equipment_staging", "unprocessedProjectCosts", {"q": f"ExpenditureBatch='{batch}' and OriginalTransactionReference='{ref}'", "expand": "Errors"}),
        ("equipment_imported", "projectCosts", {"q": f"ProjectNumber='{literal(project)}' and OriginalTransactionReference='{ref}'"}),
    ]
    if not reference_only:
        checks += [("nonlabor_lookup_availability", "nonlaborResourcesLOV", {}),
                   ("source_lookup_availability", "projectTransactionSources", {}),
                   ("item_cost_visibility", "itemCosts", {})]
        checks += [("inventory_item:" + item, "itemsV2", {"q": f"ItemNumber='{literal(item)}'",
                    "fields": "ItemId,ItemNumber,ItemDescription,OrganizationCode,PrimaryUOMValue"}) for item in items]
        checks += [("expenditure_type:" + name, "expenditureTypesLOV", {
                    "q": f"ExpenditureTypeName='{literal(name)}'", "expand": "ExpenditureTypeClassesLOV"})
                   for name in ("11 00 00 Equipment", "NEB-Material")]
    sem = asyncio.Semaphore(3)
    async def bounded(args):
        async with sem:
            result = await probe(client, base, *args)
            print(f"{result['name']}: {result['state']} (HTTP {result['http_status']})", flush=True)
            return result
    results = await asyncio.gather(*(bounded(args) for args in checks))
    return {"checked_at_utc": datetime.now(timezone.utc).isoformat(), "reference": reference,
            "read_only": True, "evidence": [identity, *results],
            "limitations": ["A timeout does not prove rejection or authorize a resend.",
                            "HTTP 404 does not prove an Oracle resource or transaction source is absent.",
                            "No Usage/Inventory route or resource mapping was inferred from an unavailable lookup.",
                            "An empty itemCosts response does not establish its cause; no privilege or costing setup diagnosis was inferred."]}


def configuration():
    load_dotenv(ROOT / "backend" / ".env")
    load_dotenv(ROOT / "backend" / ".env.local", override=False)
    base = os.environ.get("ORACLE_FUSION_BASE", "").strip().rstrip("/")
    user, password = os.environ.get("ORACLE_USER"), os.environ.get("ORACLE_PASSWORD")
    if not base or not user or not password:
        raise SystemExit("Configure ORACLE_FUSION_BASE, ORACLE_USER and ORACLE_PASSWORD in the private backend environment.")
    url = httpx.URL(base)
    if url.scheme != "https" or not url.host or url.username or url.password:
        raise SystemExit("Oracle base must be an HTTPS URL without embedded credentials.")
    return base + "/fscmRestApi/resources/11.13.18.05", (user, password)


async def main(argv=None, *, reference_only=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", default="CB-EQP-00005-1")
    parser.add_argument("--project", default="SFI20001")
    parser.add_argument("--item", action="append")
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--output", type=Path, default=ROOT / ".local" / ("oracle-reference-check.json" if reference_only else "oracle-nonlabor-audit.json"))
    args = parser.parse_args(argv)
    if not 1 <= args.timeout <= 60:
        parser.error("timeout must be between 1 and 60 seconds")
    base, auth = configuration()
    async with httpx.AsyncClient(auth=auth, timeout=args.timeout, headers={"Accept": "application/json"}) as client:
        result = await run_audit(client, base, args.reference, args.project, args.item or DEFAULT_ITEMS, reference_only=reference_only)
    result["checked_by"] = auth[0]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Evidence saved to {args.output}", flush=True)
    return result


if __name__ == "__main__":
    asyncio.run(main())
