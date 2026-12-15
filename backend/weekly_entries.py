"""Keep weekly submissions grouped while accounting continues to use dated entries."""

from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.core import db, tables


EDITABLE = ("draft", "rejected")


def entry_scope(body):
    return body.type, body.project_number, body.task_number, body.crew_id or None


def request_fingerprint(body):
    data = body.model_dump(mode="json", exclude={"request_id", "days"})
    if data.get("range_end") is None:
        data.pop("range_end", None)
    if not data.get("preserve_unselected_days"):
        data.pop("preserve_unselected_days", None)
    data["days"] = [day.model_dump(mode="json", exclude={"entry_context_token", "action"}) for day in body.days]
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def lock_entry_scope(body):
    # Weekly and daily writes take the same lock before checking for overlap.
    await lock_entry_project_task(*entry_scope(body)[:3])


async def lock_entry_project_task(kind, project, task):
    key = json.dumps((kind, project, task), separators=(",", ":"))
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 714239))))


async def get_week(week_id, *, owner=None, lock=False):
    query = select(tables.weekly_entries).where(tables.weekly_entries.c.id == str(week_id))
    if owner is not None:
        query = query.where(tables.weekly_entries.c.created_by_id == owner)
    return await db.one(query.with_for_update() if lock else query)


async def week_days(week_id, *, lock=False):
    table = tables.transactions
    query = select(table).where(table.c.weekly_entry_id == str(week_id)).order_by(table.c.date)
    return await db.all(query.with_for_update() if lock else query)


def check_week_scope(week, body):
    if not week:
        return
    first = body.days[0]
    range_end = body.range_end.isoformat() if body.range_end else None
    if (week["week_start"], week.get("range_end")) != (body.week_start.isoformat(), range_end) or (
        week["type"], week["project_number"], week["task_number"], week["crew_id"]
    ) != entry_scope(first):
        raise HTTPException(409, "Start a new entry to change the date range, project, task, or crew.")


def week_view(week, days, member, redact):
    editable = [row["date"] for row in days if row["status"] in EDITABLE]
    is_owner = week["created_by_id"] == member["user_id"]
    statuses = {row["status"] for row in days}
    status = "draft"
    if week["submitted"]:
        status = "changes_requested" if "rejected" in statuses else "partially_submitted" if "draft" in statuses else "submitted"
    return {
        "id": week["id"],
        "week_start": week["week_start"],
        "range_end": week.get("range_end"),
        "status": status,
        "revision": week["revision"],
        "editable_dates": editable if is_owner else [],
        "can_add_dates": is_owner,
        "days": [redact(row, member) for row in days],
    }


def _resource_keys(lines, kind):
    if kind == "material":
        return {
            (line["item_number"], str(line.get("warehouse") or "").strip().casefold())
            for line in lines if line.get("item_number")
        }
    return {(line["resource_number"], "") for line in lines if line.get("resource_number")}


def _has_overlap(wanted, existing):
    return any(
        a == b and (not store or not other_store or store == other_store)
        for a, store in wanted for b, other_store in existing
    )


async def entry_conflicts(days, *, week_id=None, only_weekly=False, excluded_id=None):
    first = days[0]
    table = tables.transactions
    keys = {day.date: _resource_keys([line.model_dump() for line in day.lines], day.type) for day in days}
    query = select(table.c.date, table.c.ref, table.c.lines).where(
        table.c.type == first.type,
        table.c.project_number == first.project_number,
        table.c.task_number == first.task_number,
        table.c.date.in_(list(keys)),
        table.c.status != "rejected",
        table.c.sample.is_distinct_from(True),
    ).order_by(table.c.date, table.c.ref)
    if only_weekly:
        query = query.where(table.c.weekly_entry_id.is_not(None))
    if week_id is not None:
        query = query.where(table.c.weekly_entry_id.is_distinct_from(str(week_id)))
    if excluded_id is not None:
        query = query.where(table.c.id != excluded_id)
    return [
        {"date": row["date"], "ref": row["ref"]}
        for row in await db.all(query)
        if _has_overlap(keys[row["date"]], _resource_keys(row["lines"], first.type))
    ]


def reject_overlap(conflicts):
    if conflicts:
        raise HTTPException(409, detail={
            "message": "Some dates already contain the same resources. Review those entries before saving.",
            "conflicts": conflicts,
        })
