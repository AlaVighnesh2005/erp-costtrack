"""Explicit demo-pod date mappings. Real entry dates remain in CostBridge."""
import json
import os
from datetime import date, timedelta
from urllib.parse import urlparse


def oracle_expenditure_date(project_number: str, task_number: str, source_date: str) -> str:
    mapping = os.environ.get("ORACLE_DEMO_DATE_OVERRIDES", "").strip()
    if not mapping:
        return source_date
    host = (urlparse(os.environ.get("ORACLE_FUSION_BASE", "")).hostname or "").lower()
    if not host.endswith(".oraclepdemos.com"):
        # A copied demo .env must never backdate costs in a production tenant.
        return source_date
    overrides = json.loads(mapping)
    if not isinstance(overrides, dict):
        raise ValueError("ORACLE_DEMO_DATE_OVERRIDES must be a JSON object keyed by project/task")
    target = overrides.get(f"{project_number}/{task_number}")
    return date.fromisoformat(target).isoformat() if target else source_date


def team_eligibility(assignments: list[dict], start: str, end: str | None = None) -> str | None:
    """Require actual project assignment throughout the inclusive period.

    Oracle TrackTimeFlag controls expected/missing timecard reporting, not a
    general authorization to import external project costs. Preserve that flag
    as metadata; do not invent a restriction from its false/default value.
    """
    if not assignments:
        return "is not in the synced Oracle project team; sync Project Teams and select an assigned member"
    eligible = assignments
    finish = date.fromisoformat(end or start)
    cursor = date.fromisoformat(start)
    for row in sorted(eligible, key=lambda item: item.get("start_date") or "0001-01-01"):
        lower = date.fromisoformat(row["start_date"][:10]) if row.get("start_date") else date.min
        upper = date.fromisoformat(row["end_date"][:10]) if row.get("end_date") else date.max
        if lower > cursor:
            break
        if upper >= cursor:
            if upper >= finish:
                return None
            cursor = upper + timedelta(days=1)
    return "has no project assignment covering the expenditure dates in Oracle"
