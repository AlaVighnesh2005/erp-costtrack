"""Project latency changes preserve complete live collections and identity checks."""
import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, insert, select

from backend import entry_context as ec
from backend.core import db, tables
from backend.erp import CLOSED, OracleFusionAdapter


def upstream_rows(count=556):
    return [{"ProjectId": index+1, "ProjectNumber": "PROJECT-"+str(index), "ProjectName": "Current name "+str(index),
        "ProjectStatus": "Active", "BusinessUnitName": "Current BU", "SponsoredFlag": "N",
        "ProjectStartDate": "2026-01-01", "ProjectEndDate": "2027-01-01"} for index in range(count)]


def use_http(monkeypatch, handler):
    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs))
    return OracleFusionAdapter("https://oracle.example", "fixture-user", "fixture-password")


@pytest.mark.parametrize("server_page_size,offsets", [(500, [0, 500]), (200, [0, 200, 400]), (150, [0, 150, 300, 450])])
def test_larger_project_pages_follow_actual_returned_rows_and_keep_all_data(monkeypatch, server_page_size, offsets):
    rows, calls = upstream_rows(), []
    def handler(request):
        assert request.method == "GET"
        calls.append(request)
        offset = int(request.url.params["offset"])
        size = min(int(request.url.params["limit"]), server_page_size)
        return httpx.Response(200, json={"items": rows[offset:offset+size], "hasMore": offset+size < len(rows), "limit": size})
    result = asyncio.run(use_http(monkeypatch, handler).pull("projects"))
    assert [row["number"] for row in result] == [row["ProjectNumber"] for row in rows]
    assert [int(request.url.params["offset"]) for request in calls] == offsets
    assert all(int(request.url.params["limit"]) == 500 for request in calls)
    assert all(request.url.params["orderBy"] == "ProjectId" and "q" not in request.url.params for request in calls)
    assert all(request.headers.get("REST-Framework-Version") is None for request in calls)
    assert result[0]["client"] == "Current BU" and result[-1]["end_date"] == "2027-01-01"
    assert result[-1]["sponsored_flag"] is False


def test_project_status_filter_nulls_dates_and_identity_conflicts_are_unchanged(monkeypatch):
    rows = upstream_rows(10)
    statuses = ["Active", "Approved", None, "On Hold", "Inactive", "Custom status", *sorted(CLOSED)]
    for row, status in zip(rows, statuses):
        row["ProjectStatus"] = status
    rows[1]["SponsoredFlag"] = "Y"
    rows[1]["ProjectEndDate"] = None
    adapter = use_http(monkeypatch, lambda request: httpx.Response(200, json={"items": rows, "hasMore": False}))
    result = asyncio.run(adapter.pull("projects"))
    assert [row["number"] for row in result] == ["PROJECT-"+str(index) for index in range(6)]
    assert result[1]["sponsored_flag"] is True and result[1]["end_date"] is None
    assert result[2]["status"] == ""


@pytest.mark.parametrize("different_identity", [False, True])
def test_repeated_page_observations_still_deduplicate_or_reject_conflicting_identities(monkeypatch, different_identity):
    rows = upstream_rows(501)
    rows[-1] = {**rows[0], "ProjectName": "Latest observation", **({"ProjectId": 999} if different_identity else {})}
    def handler(request):
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json={"items": rows[offset:offset+500], "hasMore": offset == 0})
    adapter = use_http(monkeypatch, handler)
    if different_identity:
        with pytest.raises(ec.OracleDataConflict):
            asyncio.run(adapter.pull("projects"))
    else:
        result = asyncio.run(adapter.pull("projects"))
        assert len(result) == 500 and result[0]["name"] == "Latest observation"


def test_project_cap_rejects_incomplete_collections_instead_of_publishing_a_partial_list(monkeypatch):
    def handler(request):
        assert int(request.url.params["limit"]) == 300
        return httpx.Response(200, json={"items": upstream_rows(300), "hasMore": True})
    adapter = use_http(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="no partial collection"):
        asyncio.run(adapter._get_all("fscmRestApi", "projects", cap=300, page_size=500))


@pytest.mark.parametrize("status", [401, 403, 500])
def test_needed_page_failures_do_not_publish_the_first_page_or_retry_as_another_identity(monkeypatch, status):
    calls = []
    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json={"items": upstream_rows(500), "hasMore": True})
        return httpx.Response(status)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(use_http(monkeypatch, handler).pull("projects"))
    assert len(calls) == 2
    assert calls[0].headers["authorization"] == calls[1].headers["authorization"]


def test_other_oracle_collections_keep_the_existing_page_size(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"items": [], "hasMore": False})
    assert asyncio.run(use_http(monkeypatch, handler)._get_all("hcmRestApi", "workers")) == []
    assert calls[0].url.params["limit"] == "200"


def test_ordered_project_pages_start_together_and_publish_after_both_succeed(monkeypatch):
    rows = upstream_rows()
    offsets = []

    async def compare():
        second_started = asyncio.Event()

        async def handler(request):
            offset = int(request.url.params["offset"])
            offsets.append(offset)
            if offset == 0:
                await asyncio.wait_for(second_started.wait(), timeout=2)
            else:
                second_started.set()
            return httpx.Response(200, json={"items": rows[offset:offset + 500], "hasMore": offset == 0})

        return await use_http(monkeypatch, handler).pull("projects")

    assert [row["number"] for row in asyncio.run(compare())] == [row["ProjectNumber"] for row in rows]
    assert offsets == [0, 500]


def test_failure_of_unneeded_speculative_page_keeps_the_complete_first_page(monkeypatch):
    async def compare():
        second_started = asyncio.Event()

        async def handler(request):
            if request.url.params["offset"] == "500":
                second_started.set()
                return httpx.Response(500)
            await asyncio.wait_for(second_started.wait(), timeout=2)
            return httpx.Response(200, json={"items": upstream_rows(3), "hasMore": False})

        return await use_http(monkeypatch, handler).pull("projects")

    assert len(asyncio.run(compare())) == 3


def test_catalog_shares_only_in_progress_reads_for_the_same_oracle_session(monkeypatch):
    async def compare():
        from types import SimpleNamespace

        started = asyncio.Queue()
        release = asyncio.Event()

        async def fetch(adapter, timings):
            started.put_nowait(adapter.project)
            await release.wait()
            timings["oracle"] = 20
            return [adapter.project]

        monkeypatch.setattr(ec, "live_projects", fetch)
        first = SimpleNamespace(base="https://oracle.example", project="First")
        second = SimpleNamespace(base=first.base, project="Second")
        lead = asyncio.create_task(ec.read_project_catalog(first, "one", {}))
        assert await started.get() == "First"
        measures = {}
        joined = asyncio.create_task(ec.read_project_catalog(first, "one", measures))
        await asyncio.sleep(0)
        independent = asyncio.create_task(ec.read_project_catalog(second, "two", {}))
        assert await started.get() == "Second"
        assert started.empty()
        lead.cancel()
        with pytest.raises(asyncio.CancelledError):
            await lead
        release.set()
        assert (await joined)[0] == ["First"]
        assert (await independent)[0] == ["Second"]
        assert "catalog_wait" in measures
        first.project = "Changed"
        assert (await ec.read_project_catalog(first, "one", {}))[0] == ["Changed"]
        assert started.get_nowait() == "Changed"
        assert not ec._catalog_requests

    asyncio.run(asyncio.wait_for(compare(), timeout=4))


def test_matching_project_lookup_preserves_local_codes_and_existing_oracle_ids(c, sql, monkeypatch):
    suffix = uuid4().hex[:8]
    oracle, local, unrelated = ("PROJECT-"+suffix+ending for ending in ("-ORACLE", "-LOCAL", "-OTHER"))
    sql(insert(tables.projects).values([
        {"id": oracle, "number": oracle, "name": "Old Oracle name", "source": "oracle", "erp_id": 101},
        {"id": local, "number": local, "name": "Local name", "source": "local", "erp_id": None},
        {"id": unrelated, "number": unrelated, "name": "Unrelated", "source": "oracle", "erp_id": 909},
    ]))
    class Oracle:
        async def pull(self, entity):
            assert db._connection.get() is None
            return [{"number": oracle, "name": "Fresh name", "erp_id": 101, "status": "Active"},
                    {"number": local, "name": "Must not replace local", "erp_id": 102, "status": "Active"}]
    monkeypatch.setattr(ec, "adapter_for", lambda *args, **kwargs: Oracle())
    statements = []
    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT") and ".projects" in statement:
            statements.append(statement)
    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        response = c["foreman"].get("/entry/projects")
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert response.status_code == 200
    assert [row["number"] for row in response.json()["projects"]] == [oracle]
    assert len(statements) == 1 and "WHERE" in statements[0] and " IN (" in statements[0]
    saved = sql(select(tables.projects).where(tables.projects.c.number.in_([oracle, local, unrelated]))).mappings().all()
    by_number = {row["number"]: row for row in saved}
    assert by_number[oracle]["id"] == oracle and by_number[oracle]["name"] == "Fresh name"
    assert by_number[local]["name"] == "Local name" and by_number[local]["erp_id"] is None
    assert by_number[unrelated]["name"] == "Unrelated"


def test_changed_oracle_identity_still_blocks_the_whole_project_refresh(c, sql, monkeypatch):
    original, new = "PROJECT-"+uuid4().hex[:8], "PROJECT-"+uuid4().hex[:8]
    sql(insert(tables.projects).values(id=original, number=original, name="Original", source="oracle", erp_id=101))
    class Oracle:
        async def pull(self, entity):
            return [{"number": new, "name": "Must not be inserted", "erp_id": 102},
                    {"number": original, "name": "Must not be replaced", "erp_id": 999}]
    monkeypatch.setattr(ec, "adapter_for", lambda *args, **kwargs: Oracle())
    response = c["admin"].get("/entry/projects")
    assert response.status_code == 409
    saved = sql(select(tables.projects.c.name).where(tables.projects.c.number.in_([original, new]))).scalars().all()
    assert saved == ["Original"]


def test_empty_live_list_does_not_scan_or_rewrite_saved_projects(c, monkeypatch):
    class Oracle:
        async def pull(self, entity):
            return []
    monkeypatch.setattr(ec, "adapter_for", lambda *args, **kwargs: Oracle())
    statements = []
    def capture(conn, cursor, statement, parameters, context, many):
        if ".projects" in statement:
            statements.append(statement)
    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        response = c["admin"].get("/entry/projects")
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert response.status_code == 200 and response.json()["projects"] == []
    assert statements == []


def test_project_prefetch_still_requires_an_active_account(c, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No Oracle request is permitted before active-role validation")
    monkeypatch.setattr(ec, "adapter_for", forbidden)
    assert c["pending"].get("/entry/projects").status_code == 403
    assert c["anon"].get("/entry/projects").status_code == 401
