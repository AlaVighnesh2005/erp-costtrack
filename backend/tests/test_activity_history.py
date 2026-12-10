"""History reads preserve real timestamps and respect the existing page roles."""
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import insert

from backend import server
from backend.core import tables
from backend.tests.test_oracle_push import push_case


@pytest.mark.parametrize("entity,fields", [
    ("employees", {"name": "Local worker", "grade": "Skilled"}),
    ("equipment", {"name": "Local machine", "cls": "Lifting"}),
    ("items", {"description": "Local material", "uom": "EA"}),
])
def test_master_history_records_creation_bulk_edits_and_status(c, entity, fields):
    editor = c["master_data_admin"]
    body = {"number": "HISTORY-" + uuid4().hex[:10].upper(), **fields}
    response = editor.post(f"/md/{entity}", body)
    assert response.status_code == 200, response.text
    record = response.json()
    path = f"/md/{entity}/{record['id']}"
    assert editor.post(f"/md/{entity}/bulk", {"commit": True, "rows": [body]}).json()["committed"] == 1
    assert editor.post(f"{path}/status", {"status": "Inactive"}).status_code == 200
    changed, = editor.get(f"/md/{entity}", params={"q": body["number"]}).json()["rows"]
    events = c["foreman"].get(f"{path}/history").json()
    assert [event["action"] for event in events] == ["status Inactive", "updated via bulk upload", "created"]
    assert events[0]["at"] == changed["updated_at"]
    assert events[-1]["at"] == record["created_at"]
    assert all(event["by"] == "Test master_data_admin" for event in events)
    assert all(set(event) == {"id", "action", "by", "at"} for event in events)
    assert c["pending"].get(f"{path}/history").status_code == 403


def test_older_master_records_use_saved_dates(c, sql):
    record_id = uuid4().hex
    created, updated = "2025-01-02T10:00:00+00:00", "2025-01-03T10:00:00+00:00"
    sql(insert(tables.equipment).values(id=record_id, number=record_id, cls="Lifting", source="local",
        created_at=created, created_by="Older import", updated_at=updated, updated_by="Earlier editor"))
    events = c["foreman"].get(f"/md/equipment/{record_id}/history").json()
    assert [(event["action"], event["at"]) for event in events] == [("updated", updated), ("created", created)]
    assert c["foreman"].get(f"/md/employees/{record_id}/history").status_code == 404


def test_decision_history_is_readable_after_the_queue_moves_on(c):
    submitted = c["foreman"].post("/transactions", {
        "type": "labor", "project_number": "PRJ-1042", "task_number": "Civil-WBS-3",
        "date": "2026-11-30", "action": "submit",
        "lines": [{"resource_number": "E-10021", "hour_type": "REG", "hours": 1}],
    })
    assert submitted.status_code == 200, submitted.text
    entry = submitted.json()
    path = f"/transactions/{entry['id']}"
    approved = c["project_manager"].post(f"{path}/approve", {"comment": "Hours reviewed"})
    assert approved.status_code == 200, approved.text
    rejected = c["cost_controller"].post(f"{path}/reject", {"reason": "Please confirm the work date"})
    assert rejected.status_code == 200, rejected.text

    def decisions(role, kind="labor"):
        data = c[role].get("/approvals/history", params={"type": kind}).json()
        return [event for event in data["rows"] if event["transaction_id"] == entry["id"]]

    admin = decisions("admin")
    assert [(event["decision"], event["step"], event["by"]) for event in admin] == [
        ("rejected", "pending_step2", "Test cost_controller"), ("approved", "pending_step1", "Test project_manager"),
    ]
    assert admin[0]["at"] == rejected.json()["approvals"][-1]["at"]
    assert admin[0]["date"] == entry["date"] and admin[0]["at"] != entry["submitted_at"]
    assert decisions("project_manager") == admin[1:]
    assert decisions("cost_controller") == admin[:1]
    assert decisions("admin", "equipment") == []
    assert c["foreman"].get("/approvals/history").status_code == 403


def test_cost_history_keeps_the_first_push_after_retry_and_import(c, push_case, monkeypatch):
    attempts = []

    class Oracle:
        async def push_cost(self, payload):
            attempts.append(payload["OriginalTransactionReference"])
            if len(attempts) == 1:
                return {"ok": False, "status": 503, "body": "Temporary unavailable"}
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": "9007199254740999999"}}

        async def check_cost(self, _payload):
            return {"ok": True, "imported": True, "status": 200, "body": {"ExpenditureItemId": "9007199254740999998"}}

    monkeypatch.setattr(server, "get_adapter", lambda **_: Oracle())
    a = c["admin"]
    selection = {"cost_ids": [push_case["cost_id"]]}
    first = a.post("/erp/push", selection)
    retry = a.post("/erp/push", {**selection, "retry_errors": True})
    assert first.status_code == retry.status_code == 202
    assert a.post("/erp/reconcile", {**selection, "force": True}).status_code == 202
    row, = a.get("/erp/cost-transactions", params={"batch_id": retry.json()["id"]}).json()
    assert row["push_requested_at"] == retry.json()["started_at"] and row["push_requested_by"] == "Test admin"
    assert row["sent_at"] and row["oracle_last_checked_at"] and row["oracle_status"] == "imported"
    history = f"/erp/cost-transactions/{row['id']}/history"
    events = a.get(history).json()
    assert [event["action"] for event in events] == [
        "Oracle import verified", "Oracle receipt confirmed", "Retry requested", "Cost line needs review", "Push requested",
    ]
    assert events[-1]["at"] == first.json()["started_at"]
    assert events[2]["at"] == row["push_requested_at"]
    assert events[0]["at"] == row["oracle_last_checked_at"]
    assert datetime.fromisoformat(row["sent_at"]) >= datetime.fromisoformat(events[2]["at"])
    assert len(attempts) == 2
    assert c["project_manager"].get(history).status_code == 403
