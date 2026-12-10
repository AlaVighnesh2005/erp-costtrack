"""Personal work selections, scoped to the signed-in user and calendar dates."""

from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert

from backend.core import ACTIVE, db, new_id, require_role, tables
from backend.entry_context import in_window, public_failure, work_options
from backend.oracle_policy import oracle_expenditure_date

router = APIRouter(prefix="/api/my-work")


class WorkSelection(BaseModel):
    project_number: str = Field(min_length=1, max_length=200)
    task_number: str = Field(min_length=1, max_length=200)
    crew_id: str | None = Field(default=None, max_length=200)
    period: Literal["day", "week", "custom"]
    start_date: date
    end_date: date


async def work_default_for(user_id, day):
    work = tables.work_defaults
    selected = work.alias("selected_work_default")
    # Use one snapshot so a save cannot change the date set between reads.
    dates = select(func.array_agg(aggregate_order_by(work.c.work_date, work.c.work_date))).where(
        work.c.user_id == selected.c.user_id, work.c.selection_id == selected.c.selection_id,
        work.c.work_date.between(selected.c.selection["start_date"].astext, selected.c.selection["end_date"].astext),
    ).scalar_subquery()
    row = await db.one(select(selected.c.selection, dates.label("included")).where(
        selected.c.user_id == user_id, selected.c.work_date == day))
    return {**row["selection"], "date": day, "included": row["included"]} if row else None


@router.get("/default")
async def get_work_default(date: date, member=Depends(require_role(*ACTIVE))):
    return await work_default_for(member["user_id"], date.isoformat())


@router.put("/default")
async def save_work_default(body: WorkSelection, member=Depends(require_role(*ACTIVE))):
    span = (body.end_date - body.start_date).days
    if span < 0 or span >= 31:
        raise HTTPException(422, "Choose a range of 1 to 31 work dates.")
    if body.period == "day" and span != 0:
        raise HTTPException(422, "Choose one work date for a day entry.")
    if body.period == "week" and (body.start_date.weekday() != 0 or span != 6):
        raise HTTPException(422, "Choose a Monday to Sunday work week.")
    try:
        options = await work_options(member, body.project_number)
    except Exception as error:
        raise public_failure(error) from error
    project = options["project"]
    task = next((row for row in options["tasks"] if row["number"] == body.task_number), None)
    if not task:
        raise HTTPException(422, "Choose an available task for this project.")
    crew = next((row for row in options["crews"] if row["id"] == body.crew_id), None)
    if body.crew_id and not crew:
        raise HTTPException(422, "Choose a crew from this project or select Manual entry.")

    dates = [(body.start_date + timedelta(days=offset)).isoformat() for offset in range(span + 1)]
    for day in dates:
        effective = oracle_expenditure_date(body.project_number, body.task_number, day) if options["oracle"] else day
        if not in_window(project, effective) or not in_window(task, effective):
            raise HTTPException(422, f"The selected project or task is unavailable on {day}. Choose dates within its work window.")
    selection = {**body.model_dump(mode="json"), "project_name": project["name"], "task_name": task["name"],
                 "crew_name": crew["name"] if crew else "Manual entry"}
    work = tables.work_defaults
    selection_id = new_id()
    statement = insert(work).values([{"user_id": member["user_id"], "work_date": day,
        "selection_id": selection_id, "selection": selection} for day in dates])
    await db.execute(statement.on_conflict_do_update(index_elements=[work.c.user_id, work.c.work_date],
        set_={"selection": statement.excluded.selection, "selection_id": statement.excluded.selection_id}))
    return {**selection, "date": dates[0], "included": dates}
