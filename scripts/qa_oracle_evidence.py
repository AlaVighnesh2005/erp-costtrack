"""GET-only verification of the supplied Oracle demo test matrix.

Uses private environment credentials. Does not sync/alter master data, create
costs, retry costs or run ESS. Evidence contains no passwords or access tokens.
"""
import asyncio
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main():
    import httpx
    from sqlalchemy import select
    from scripts.investigate_oracle import configuration
    from backend.core import db, tables
    from backend.erp import _oracle_bool
    from backend.oracle_policy import oracle_expenditure_date, team_eligibility

    base, auth = configuration()
    report = {"checked_on": date.today().isoformat(), "account": auth[0], "mode": "GET only",
              "new_source_entries": [], "new_oracle_references": [], "projects": []}
    try:
        workers = {str(row["person_id"]): row["number"] for row in await db.all(
            select(tables.employees.c.person_id, tables.employees.c.number)) if row["person_id"]}
        async with httpx.AsyncClient(auth=auth, timeout=45) as client:
            async def get(path, params):
                response = await client.get(base + "/" + path, params={"onlyData": "true", "limit": 500, **params})
                response.raise_for_status()
                body = response.json()
                if body.get("hasMore"):
                    raise ValueError("Incomplete collection; do not infer eligibility")
                return body.get("items", [])

            for project, project_id, task_number in (("PEC20005", 300000313349258, "1.0"),
                                                      ("SFI20001", 300000180691627, "217")):
                result = {"project": project, "task": task_number}
                report["projects"].append(result)
                try:
                    tasks = await get(f"projects/{project_id}/child/Tasks", {"fields":
                        "TaskNumber,ChargeableFlag,LowestLevelTask,TaskStartDate,TaskFinishDate,TransactionStartDate,TransactionCompletionDate"})
                    team = await get(f"projects/{project_id}/child/ProjectTeamMembers", {"fields":
                        "TeamMemberId,PersonId,StartDate,FinishDate,TrackTimeFlag"})
                    target = oracle_expenditure_date(project, task_number, date.today().isoformat())
                    task = next((row for row in tasks if str(row.get("TaskNumber")) == task_number), {})
                    result.update(expenditure_date=target, task_details=task, team=[])
                    start = task.get("TransactionStartDate") or task.get("TaskStartDate")
                    end = task.get("TransactionCompletionDate") or task.get("TaskFinishDate")
                    task_ok = bool(task and _oracle_bool(task.get("ChargeableFlag")) is True
                                   and _oracle_bool(task.get("LowestLevelTask")) is True
                                   and (not start or target >= start[:10]) and (not end or target <= end[:10]))
                    members = {}
                    for row in team:
                        number = workers.get(str(row.get("PersonId")))
                        assignment = {"employee_number": number, "start_date": row.get("StartDate"),
                            "end_date": row.get("FinishDate"), "track_time": _oracle_bool(row.get("TrackTimeFlag"))}
                        result["team"].append(assignment)
                        if number:
                            members.setdefault(number, []).append(assignment)
                    eligible = [number for number, assignments in members.items() if team_eligibility(assignments, target) is None]
                    result.update(task_eligible=task_ok, eligible_workers=eligible,
                                  live_staging_status="ELIGIBLE FOR CONTROLLED TEST" if task_ok and eligible else "BLOCKED")
                except (httpx.HTTPError, ValueError) as exc:
                    result.update(live_staging_status="BLOCKED", issue=type(exc).__name__)
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 401:
                        result["http_status"] = 401
                        break
        async with db.transaction():
            settings = await db.one(select(tables.settings).where(tables.settings.c.id == "global"))
            oracle = (settings or {}).get("oracle") or {}
            report["nonlabor"] = {"configured_routes": len(oracle.get("nonlabor_routes", [])),
                                  "configured_resources": len(oracle.get("resource_mappings", [])),
                                  "live_staging_status": "BLOCKED" if not oracle.get("nonlabor_routes") or not oracle.get("resource_mappings") else "NEEDS VERIFICATION"}
    finally:
        await db.close()
    destination = ROOT / ".local" / "qa" / "oracle-live-evidence.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
