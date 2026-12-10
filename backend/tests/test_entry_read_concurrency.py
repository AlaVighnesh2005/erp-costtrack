"""Latency-only overlap: identical data, verified identities, no orphan HTTP reads."""
import asyncio

import httpx
import pytest
from fastapi import HTTPException

from backend import entry_context as ec
from backend.oracle_data import OracleDataConflict


PROJECT = {"ProjectNumber": "P1", "ProjectName": "Live project", "ProjectId": 100,
           "ProjectStatus": "Active", "BusinessUnitName": "BU"}
TASK = {"TaskNumber": "A", "TaskName": "Leaf task", "ChargeableFlag": True, "LowestLevelTask": True}


def test_known_project_reads_overlap_without_replacing_live_identity_or_assignment_checks():
    async def check():
        started, all_started = set(), asyncio.Event()
        class Oracle:
            async def _get_all(self, service, resource, params=None, cap=5000):
                if resource == "workers":
                    return [{"PersonId": 541, "PersonNumber": "541", "names": [{"DisplayName": "Current name"}]}]
                started.add(resource)
                if len(started) == 3:
                    all_started.set()
                await all_started.wait()
                if resource == "projects":
                    return [PROJECT]
                if resource.endswith("/Tasks"):
                    return [TASK]
                return [{"TeamMemberId": 51, "PersonId": 541, "TrackTimeFlag": False,
                         "StartDate": "2026-01-01", "FinishDate": "2026-12-31"}]
        result = await asyncio.wait_for(ec.live_project_context(
            Oracle(), {"number": "P1", "erp_id": 100}, "labor", "2026-11-18", []), 1)
        project, tasks, (people, team) = result
        assert project["erp_id"] == 100 and project["name"] == "Live project"
        assert tasks[0]["number"] == "A" and tasks[0]["chargeable"] is True
        assert people[0]["number"] == "541" and people[0]["name"] == "Current name"
        assert team[0]["track_time"] is False and team[0]["end_date"] == "2026-12-31"
    asyncio.run(check())


def test_failed_project_verification_cancels_and_awaits_child_reads():
    async def check():
        child_started, children_ready, cancelled = set(), asyncio.Event(), set()
        class Oracle:
            async def _get_all(self, service, resource, params=None, cap=5000):
                if resource == "projects":
                    await children_ready.wait()
                    raise httpx.ReadTimeout("Mock project lookup unavailable")
                child_started.add(resource)
                if len(child_started) == 2:
                    children_ready.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.add(resource)
        with pytest.raises(httpx.ReadTimeout):
            await asyncio.wait_for(ec.live_project_context(
                Oracle(), {"number": "P1", "erp_id": 100}, "labor", "2026-11-18", []), 1)
        assert cancelled == {"projects/100/child/Tasks", "projects/100/child/ProjectTeamMembers"}
    asyncio.run(check())


def test_changed_project_identity_is_still_rejected():
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            return [{**PROJECT, "ProjectId": 200}] if resource == "projects" else []
    with pytest.raises(OracleDataConflict, match="different identity"):
        asyncio.run(ec.live_project_context(Oracle(), {"number": "P1", "erp_id": 100}, "labor", "2026-11-18", []))


def test_project_without_saved_oracle_id_keeps_the_project_first_lookup():
    calls = []
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            calls.append(resource)
            return [PROJECT] if resource == "projects" else []
    asyncio.run(ec.live_project_context(Oracle(), {"number": "P1"}, "labor", "2026-11-18", []))
    assert calls[0] == "projects"
    assert set(calls[1:]) == {"projects/100/child/Tasks", "projects/100/child/ProjectTeamMembers"}


def test_project_unavailable_keeps_its_original_error_even_if_a_child_read_fails_first():
    async def check():
        child_failed = asyncio.Event()
        class Oracle:
            async def _get_all(self, service, resource, params=None, cap=5000):
                if resource == "projects":
                    await child_failed.wait()
                    return []
                child_failed.set()
                raise httpx.ReadTimeout("Mock child failure")
        with pytest.raises(HTTPException) as error:
            await ec.live_project_context(Oracle(), {"number": "P1", "erp_id": 100}, "labor", "2026-11-18", [])
        assert error.value.status_code == 409
        assert "no longer available" in error.value.detail
    asyncio.run(check())


@pytest.mark.parametrize("kind", ["equipment", "material"])
def test_nonlabor_does_not_gain_a_worker_lookup(kind):
    calls = []
    class Oracle:
        async def _get_all(self, service, resource, params=None, cap=5000):
            calls.append(resource)
            return [PROJECT] if resource == "projects" else [TASK]
    project, tasks, team_data = asyncio.run(ec.live_project_context(
        Oracle(), {"number": "P1", "erp_id": 100}, kind, "2026-11-18", []))
    assert team_data == ([], []) and tasks[0]["number"] == "A"
    assert set(calls) == {"projects", "projects/100/child/Tasks"}


def test_project_snapshot_reuses_oracle_reads_by_session_applies_dated_notices_and_honors_refresh(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(ec, "_project_reads", OrderedDict())

    async def check():
        calls = []

        async def read(adapter, project, kind, day, notices, *, dated_notices):
            calls.append(day)
            dated_notices.append(({"start_date": "2026-11-26"}, "Unverified team member"))
            return project, [], ([], [])

        monkeypatch.setattr(ec, "live_project_context", read)
        adapter, project = object(), {"number": "P1", "erp_id": 100}
        notices = []
        *_, fetched, checked, slot = await ec.entry_project_read(
            adapter, project, "labor", "2026-11-25", notices, session="first")
        slot.update(persisted=True, roster_revision=0)
        assert fetched and not notices
        *_, fetched, same_checked, _ = await ec.entry_project_read(
            adapter, project, "labor", "2026-11-26", notices, session="first")
        assert not fetched and same_checked == checked
        assert notices == ["Unverified team member"]
        assert calls == ["2026-11-25"]
        await ec.entry_project_read(adapter, project, "labor", "2026-11-26", [], session="second")
        *_, slot = await ec.entry_project_read(adapter, project, "labor", "2026-11-26", [], session="first", refresh=True)
        assert len(calls) == 3
        slot.update(persisted=True, roster_revision=0)
        *_, fetched, checked, _ = await ec.entry_project_read(
            adapter, {**project, "roster_revision": 1}, "labor", "2026-11-26", [], session="first")
        assert fetched and len(calls) == 4

    asyncio.run(check())
