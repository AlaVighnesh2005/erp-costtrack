"""Retries of one Day save reuse the original entry and its approval trail."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from backend import server
from backend.core import db, tables
from backend.tests.test_weekly_entry import week_project, weekly


@pytest.mark.parametrize("kind,role", [("labor", "foreman"), ("equipment", "foreman"), ("material", "store_manager")])
def test_concurrent_day_requests_reuse_one_entry(c, week_project, kind, role):
    submitter = c[role]
    day = {**weekly(week_project, kind)["days"][0], "action": "submit", "request_id": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, retry = executor.map(lambda _: submitter.post("/transactions", day), range(2))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    entry = first.json()
    assert retry.json()["id"] == entry["id"]
    assert retry.json()["ref"] == entry["ref"]

    edited = {**day, "notes": "Separate shift"}
    assert submitter.post("/transactions", edited).status_code == 409
    other = submitter.post("/transactions", {**edited, "request_id": str(uuid4())})
    assert other.status_code == 200 and other.json()["id"] != entry["id"]


def test_replaying_draft_submission_does_not_add_an_approval_or_a_cost(c, week_project):
    foreman = c["foreman"]
    day = weekly(week_project)["days"][0]
    draft = foreman.post("/transactions", {**day, "action": "draft", "request_id": str(uuid4())})
    assert draft.status_code == 200, draft.text
    path = f"/transactions/{draft.json()['id']}"
    requested = {**day, "action": "submit", "request_id": str(uuid4())}
    initial = foreman.put(path, requested)
    assert initial.status_code == 200, initial.text
    again = foreman.put(path, {**requested, "entry_context_token": "A refreshed token"})
    assert again.status_code == 200, again.text
    assert again.json()["approvals"] == initial.json()["approvals"]
    assert c["admin"].put(path, requested).status_code == 404
    assert c["project_manager"].post(path + "/approve", {"comment": "Reviewed"}).status_code == 200
    assert c["cost_controller"].post(path + "/approve", {"comment": "Approved"}).status_code == 200
    assert foreman.put(path, requested).status_code == 200
    cost, = c["admin"].get(path).json()["cost_transactions"]
    assert cost["status"] == "queued" and cost["payload"]["ExpenditureItemDate"] == day["date"]


def test_approval_holds_the_pricing_settings_lock_until_cost_is_queued(c, week_project, monkeypatch):
    foreman = c["foreman"]
    day = {**weekly(week_project)["days"][0], "action": "submit"}
    created = foreman.post("/transactions", day)
    assert created.status_code == 200, created.text
    path = f"/transactions/{created.json()['id']}"
    assert c["project_manager"].post(path + "/approve", {"comment": "Reviewed"}).status_code == 200
    approve = server._approve_tx

    async def approval(tx, body, member, pricing_settings):
        settings = tables.settings
        with pytest.raises(DBAPIError) as blocked:
            async with db.transaction(independent=True):
                await db.one(select(settings).where(settings.c.id == "global").with_for_update(nowait=True))
        assert blocked.value.orig.sqlstate == "55P03"
        return await approve(tx, body, member, pricing_settings)

    monkeypatch.setattr(server, "_approve_tx", approval)
    final = c["cost_controller"].post(path + "/approve", {"comment": "Approved"})
    assert final.status_code == 200 and final.json()["status"] == "approved", final.text
    cost, = c["admin"].get(path).json()["cost_transactions"]
    assert cost["payload"]["RawCostInTransactionCurrency"] == final.json()["lines"][0]["cost"]
