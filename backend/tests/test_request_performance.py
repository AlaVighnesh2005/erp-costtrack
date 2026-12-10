"""Query batching, synced page bootstrap and Oracle error regressions."""
from uuid import uuid4
import httpx
from sqlalchemy import event, select, insert
from backend import server
from backend.core import db, tables


def test_master_uses_one_snapshot_query_and_keeps_hour_order_and_redaction(c, local_client):
    statements = []
    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)
    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        response = c["admin"].get("/master")
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert response.status_code == 200
    assert len(statements) == 2, "One live member lookup plus one master snapshot"
    data = response.json()
    assert data["employees"] and data["projects"] and data["settings"]["oracle"]
    orders = [row["order"] for row in data["hour_types"]]
    assert orders == sorted(orders)
    foreman = c["foreman"].get("/master").json()
    assert foreman["items"] and all("unit_cost" not in item for item in foreman["items"])


def test_erp_status_aggregates_counts_in_one_query(c, local_client):
    statements = []
    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)
    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        response = c["admin"].get("/erp/status")
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert response.status_code == 200
    assert len(statements) == 2, "One live member lookup and one ERP status snapshot"
    assert set(response.json()["counts"]) == {"queued", "processing", "sent", "imported", "error", "retryable_error", "recorded", "sample"}


def test_master_snapshot_is_compressed_without_affecting_redaction(local_client):
    response = local_client.get("/api/master", headers={"Authorization": "Bearer foreman", "Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert int(response.headers["content-length"]) < len(response.content)
    assert all("unit_cost" not in item for item in response.json()["items"])


def test_oracle_project_hint_is_not_written_as_a_database_column(c, sql, monkeypatch):
    number = "PERF-" + uuid4().hex[:10]
    requested = []
    class Oracle:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            assert db._connection.get() is None, "Never hold a DB transaction over Oracle HTTP"
            requested.append(url)
            return httpx.Response(200, request=httpx.Request("GET", url), json={"items": [{"ProjectNumber": number, "ProjectName": "Performance test",
                "ProjectId": 777, "ProjectStatus": "Active", "BusinessUnitName": "Test BU", "SponsoredFlag": False}], "hasMore": False})
    monkeypatch.setattr(server, "oracle_creds", lambda member: ("test-user", "fake-password"))
    monkeypatch.setattr(httpx, "AsyncClient", Oracle)
    response = c["admin"].get("/oracle/my-projects")
    assert response.status_code == 200
    assert response.json()[0]["assigned_to_me"] is False
    assert len(requested) == 1 and requested[0].endswith("/projects")
    row = sql(select(tables.projects).where(tables.projects.c.number == number)).mappings().one()
    assert row["source"] == "oracle" and row["name"] == "Performance test"


def test_unexpected_errors_keep_cors_for_the_allowed_frontend(local_client, monkeypatch):
    async def fail(statement): raise RuntimeError("Injected database failure")
    monkeypatch.setattr(db, "all", fail)
    response = local_client.get("/api/erp/batches", headers={"Authorization": "Bearer admin", "Origin": "http://localhost:3000"})
    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "Injected database failure" not in response.text


def test_oracle_timeout_is_a_readable_502_not_a_browser_cors_failure(local_client, monkeypatch):
    class Oracle:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, *args, **kwargs): raise httpx.ReadTimeout("Injected Oracle timeout")
    monkeypatch.setattr(server, "oracle_creds", lambda member: ("test-user", "fake-password"))
    monkeypatch.setattr(httpx, "AsyncClient", Oracle)
    response = local_client.get("/api/oracle/my-projects", headers={"Authorization": "Bearer admin", "Origin": "http://localhost:3000"})
    assert response.status_code == 502
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "temporarily unavailable" in response.json()["detail"]
