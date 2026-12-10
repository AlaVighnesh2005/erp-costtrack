#!/usr/bin/env python3
"""Read-only probe of the Oracle Fusion REST surface CostBridge depends on.

Run on YOUR machine (the tenant is not reachable from Anthropic's sandbox):

    ORACLE_FUSION_BASE=https://<host> ORACLE_USER=<user> ORACLE_PASSWORD=<pw> \
        python3 probe_oracle.py [PROJECT_NUMBER] [--out probe_out]

Only GET requests are issued. Nothing is created, changed or submitted. Credentials are
read from the environment and are never printed. Output: a status table on stdout and the
raw `describe` metadata saved under --out/, which is the authoritative list of attribute
and flexfield segment names for YOUR tenant.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

V = "11.13.18.05"


def _items(resp: httpx.Response) -> list[dict]:
    try:
        return resp.json().get("items", [])
    except Exception:
        return []


async def probe(base: str, auth: tuple[str, str], project_number: str | None, out: Path,
                transport: httpx.AsyncBaseTransport | None = None) -> list[tuple[str, int, str]]:
    out.mkdir(parents=True, exist_ok=True)
    rows: list[tuple[str, int, str]] = []
    fscm = f"{base.rstrip('/')}/fscmRestApi/resources/{V}"
    hcm = f"{base.rstrip('/')}/hcmRestApi/resources/{V}"

    async with httpx.AsyncClient(auth=auth, timeout=60, transport=transport) as c:
        async def get(label: str, url: str, params: dict | None = None, save: str | None = None,
                      accept: str = "application/json") -> httpx.Response:
            try:
                r = await c.get(url, params=params, headers={"Accept": accept})
                note = "" if r.is_success else r.text[:120].replace("\n", " ")
                rows.append((label, r.status_code, note))
                if save and r.is_success:
                    (out / save).write_text(r.text)
                return r
            except httpx.HTTPError as e:
                rows.append((label, 0, f"{type(e).__name__}"))
                return httpx.Response(0)

        # --- projects / tasks / team
        q = {"limit": 1, "onlyData": "true"}
        if project_number:
            q["q"] = "ProjectNumber='{}'".format(project_number.replace("'", "''"))
        r = await get("GET projects", f"{fscm}/projects", q)
        await get("DESCRIBE projects", f"{fscm}/projects/describe", save="describe_projects.json")
        items = _items(r)
        pid = items[0].get("ProjectId") if items else None
        if pid:
            await get("GET projects/{id}/child/Tasks", f"{fscm}/projects/{pid}/child/Tasks", {"limit": 5, "onlyData": "true"})
            await get("DESCRIBE child/Tasks", f"{fscm}/projects/{pid}/child/Tasks/describe", save="describe_tasks.json")
            await get("GET child/ProjectTeamMembers", f"{fscm}/projects/{pid}/child/ProjectTeamMembers", {"limit": 5, "onlyData": "true"})
            await get("DESCRIBE child/ProjectTeamMembers", f"{fscm}/projects/{pid}/child/ProjectTeamMembers/describe", save="describe_team.json")
        else:
            rows.append(("(no project visible - skipping child resources)", 0, ""))

        # --- staging interface + flexfield metadata (the key discovery calls)
        await get("GET unprocessedProjectCosts", f"{fscm}/unprocessedProjectCosts", {"limit": 1, "onlyData": "true"})
        await get("DESCRIBE unprocessedProjectCosts", f"{fscm}/unprocessedProjectCosts/describe", save="describe_unprocessed.json")
        # --- names used in the brief that I could not confirm in Oracle docs
        for name in ("projectCosts", "projectsUsers", "projectBudgets", "expenditureTypesLOV", "nonlaborResourcesLOV"):
            await get(f"GET {name}", f"{fscm}/{name}", {"limit": 1, "onlyData": "true"})
        # --- ESS monitoring (requestId 0 never exists: 200+empty or 4xx both prove the finder is routed)
        await get("GET erpintegrations ESSJobStatusRF", f"{fscm}/erpintegrations",
                  {"finder": "ESSJobStatusRF;requestId=0"})
        # --- HCM
        await get("GET workers", f"{hcm}/workers", {"limit": 1, "onlyData": "true", "fields": "PersonId,PersonNumber"})
        await get("GET userAccounts", f"{hcm}/userAccounts", {"limit": 1, "onlyData": "true"})

    (out / "summary.json").write_text(json.dumps(rows, indent=2))
    return rows


def flex_segments(describe_json: dict) -> list[str]:
    """Best-effort: every property name starting with '_' anywhere in a describe document."""
    found: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.startswith("_") and not k.startswith("__"):
                    found.add(k)
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(describe_json)
    return sorted(found)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?")
    ap.add_argument("--out", default="probe_out")
    a = ap.parse_args()
    base, user, pw = (os.environ.get(k) for k in ("ORACLE_FUSION_BASE", "ORACLE_USER", "ORACLE_PASSWORD"))
    if not (base and user and pw):
        print("Set ORACLE_FUSION_BASE, ORACLE_USER, ORACLE_PASSWORD", file=sys.stderr)
        return 2
    out = Path(a.out)
    rows = asyncio.run(probe(base, (user, pw), a.project, out))
    w = max(len(r[0]) for r in rows)
    for label, status, note in rows:
        print(f"{label:<{w}}  {status:>3}  {note}")
    d = out / "describe_unprocessed.json"
    if d.exists():
        print("\nFlexfield-style segments in describe_unprocessed.json:")
        print("  " + ", ".join(flex_segments(json.loads(d.read_text()))) or "(none found)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
