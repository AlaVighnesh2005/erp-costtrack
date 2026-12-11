"""Scheduled delivery shares the manual queue and preserves ambiguous Oracle sends."""
import asyncio
import base64
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import BackgroundTasks, HTTPException
import httpx
import jwt
import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from backend import auto_send, auto_send_worker, entry_context, server
from backend.core import db, tables
from backend.delivery_jobs import recover_expired_batches
from backend.erp import OracleFusionAdapter
from backend.oracle_scheduled_auth import OracleUserAssertionSender
from backend.tests.test_oracle_push import push_case  # noqa: F401


def test_cutoffs_resolve_clock_gaps_and_repeated_times():
    zone = ZoneInfo("America/New_York")
    assert auto_send.cutoff_on(date(2026, 3, 8), zone, "02:30", {}) == datetime(2026, 3, 8, 7, tzinfo=timezone.utc)
    assert auto_send.cutoff_on(date(2026, 11, 1), zone, "01:30", {}) == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
    assert auto_send.cutoff_on(date(2026, 11, 1), zone, "18:00", {"2026-11-01": "16:00"}) == datetime(
        2026, 11, 1, 21, tzinfo=timezone.utc)


@pytest.mark.parametrize("run_dates,expected_day", [([], 11), (["2026-12-11"], 12)])
def test_next_cutoff_skips_a_day_the_schedule_has_already_run(monkeypatch, run_dates, expected_day):
    monkeypatch.setattr(auto_send.db, "all", AsyncMock(return_value=[{"local_date": day} for day in run_dates]))
    now = datetime(2026, 12, 11, 12, 59, tzinfo=ZoneInfo("Asia/Calcutta"))
    schedule = {"time_zone": "Asia/Calcutta", "send_time": "13:00"}

    assert asyncio.run(auto_send.next_available_cutoff(now, schedule, "schedule-id")) == datetime(
        2026, 12, expected_day, 7, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("mode,auth_mode,configured,starts", [
    (None, "service", True, True),
    (None, "service", False, False),
    (None, "personal", False, True),
    ("external", "personal", True, False),
])
def test_api_manages_the_configured_sender(monkeypatch, mode, auth_mode, configured, starts):
    from contextlib import asynccontextmanager

    adapter = object()
    closed = []
    running = []

    class Database:
        async def initialize(self):
            pass

        @asynccontextmanager
        async def transaction(self):
            yield

        async def scalar(self, query):
            pass

        async def close(self):
            closed.append(True)

    async def no_op(*args, **kwargs):
        pass

    async def worker(*, managed, adapter):
        running.append((managed, adapter))
        await asyncio.Future()

    monkeypatch.setattr(server, "db", Database())
    monkeypatch.setattr(server, "seed", no_op)
    monkeypatch.setattr(server, "recover_expired_batches", no_op)
    monkeypatch.setattr(auto_send_worker, "integration_adapter", lambda: adapter if configured else None)
    monkeypatch.setattr(auto_send_worker, "run_worker", worker)
    monkeypatch.setenv("ORACLE_AUTO_SEND_AUTH", auth_mode)
    if mode is None:
        monkeypatch.delenv("ORACLE_AUTO_SEND_MODE", raising=False)
    else:
        monkeypatch.setenv("ORACLE_AUTO_SEND_MODE", mode)

    async def exercise():
        await server.startup()
        await asyncio.sleep(0)
        task = getattr(server.app.state, "oracle_send_worker", None)
        assert running == ([(True, adapter if configured else None)] if starts else [])
        await server.shutdown()
        assert closed == [True]
        if starts:
            assert task.cancelled()

    asyncio.run(exercise())


def test_oracle_sign_in_opt_in_requires_its_personal_connection(local_client, push_case, monkeypatch):
    def unexpected_adapter(*args, **kwargs):
        raise AssertionError("An Oracle sign-in without credentials must not use the integration connection")

    monkeypatch.setattr(entry_context, "adapter_for", unexpected_adapter)
    monkeypatch.setenv("ORACLE_AUTO_SEND_AUTH", "personal")
    monkeypatch.setattr(auto_send, "worker_state", AsyncMock(return_value="ready"))
    member = {"auth": "oracle", "user_id": "test-foreman", "oracle_user": "qa-foreman"}
    schedule = auto_send.PersonalSchedule(enabled=True, time_zone="Asia/Kolkata", send_time="18:00")
    with pytest.raises(HTTPException) as error:
        local_client.portal.call(auto_send.put_personal_schedule, push_case["project"], schedule, member)
    assert error.value.status_code == 409
    assert "Sign in again" in error.value.detail


def test_managed_worker_sends_due_approved_cost_without_an_open_page(local_client, push_case, monkeypatch):
    cutoff = datetime(2026, 11, 13, 12, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(auto_send_worker, "utc_now", lambda: cutoff)
    monkeypatch.setattr(auto_send, "utc_now", lambda: cutoff)
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://oracle.example.test")
    monkeypatch.setenv("ORACLE_SERVICE_USER", "qa-scheduled-sender")
    monkeypatch.setenv("ORACLE_SERVICE_PASSWORD", "only-for-the-fixture")
    monkeypatch.delenv("ORACLE_AUTO_SEND_MODE", raising=False)
    posted = []

    class Oracle:
        async def test(self):
            return {"ok": True}

        async def push_cost(self, payload):
            posted.append(payload["OriginalTransactionReference"])
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 76000 + len(posted)}}

    async def exercise():
        project = push_case["project"]
        schedule = {"enabled": True, "time_zone": "Asia/Kolkata", "send_time": "18:00"}
        await db.execute(insert(tables.erp_auto_send_projects).values(project_number=project, **schedule))
        for owner in ("test-foreman", "test-admin"):
            await db.execute(insert(tables.erp_auto_send_preferences).values(id=project + owner, project_number=project,
                user_id=owner, date_times={}, next_run_at=cutoff, revision=1, **schedule))
        entry = tables.transactions
        await db.execute(update(entry).where(entry.c.id == push_case["tx_id"]).values(submitted_by_id="test-foreman"))
        first = await db.one(select(entry).where(entry.c.id == push_case["tx_id"]))
        second = push_case["tx_id"] + "-other-submitter"
        await db.execute(insert(entry).values({**first, "id": second, "ref": second, "submitted_by_id": "test-admin"}))
        costs = tables.cost_transactions
        await db.execute(insert(costs).values(id=second, ref=second, transaction_id=second,
            kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
            payload={**push_case["payload"], "OriginalTransactionReference": second}))
        worker = asyncio.create_task(auto_send_worker.run_worker(managed=True, adapter=Oracle()))
        try:
            async with asyncio.timeout(8):
                while True:
                    saved = await db.one(select(costs).where(costs.c.id == push_case["cost_id"]))
                    other = await db.one(select(costs).where(costs.c.id == second))
                    if saved["status"] == other["status"] == "sent":
                        break
                    await asyncio.sleep(0.04)
            assert sorted(posted) == sorted([push_case["payload"]["OriginalTransactionReference"], second])
            assert {saved["oracle_unprocessed_reference"], other["oracle_unprocessed_reference"]} == {"76001", "76002"}
            assert await auto_send.worker_state() == "ready"
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    local_client.portal.call(exercise)


def test_managed_sender_requires_an_explicit_integration_account(c, push_case, monkeypatch):
    monkeypatch.delenv("ORACLE_SERVICE_USER", raising=False)
    monkeypatch.delenv("ORACLE_SERVICE_PASSWORD", raising=False)
    monkeypatch.delenv("ORACLE_AUTO_SEND_MODE", raising=False)
    monkeypatch.setenv("ORACLE_AUTO_SEND_AUTH", "service")
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://oracle.example.test")
    path = "/erp/auto-send/projects/" + push_case["project"]
    status = c["admin"].get(path)
    assert status.status_code == 200, status.text
    assert status.json()["worker_state"] == "missing_integration_account"
    response = c["admin"].put(path, {"enabled": True, "time_zone": "Asia/Kolkata", "send_time": "18:00"})
    assert response.status_code == 409
    assert "Oracle integration username" in response.json()["detail"]


def test_automatic_queue_scope_and_cutoffs(local_client, push_case):
    """Two people on one project can send at separate cutoffs while browsers are closed."""
    sent = []

    class Oracle:
        async def push_cost(self, payload):
            sent.append(payload["OriginalTransactionReference"])
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 7000 + len(sent)}}

    async def exercise():
        project = push_case["project"]
        tx, cost = tables.transactions, tables.cost_transactions
        prefs = tables.erp_auto_send_preferences
        early = datetime(2026, 11, 13, 12, 30, tzinfo=timezone.utc)
        late = datetime(2026, 11, 13, 18, tzinfo=timezone.utc)
        await db.execute(insert(tables.erp_auto_send_projects).values(project_number=project, enabled=True,
            time_zone="Europe/London", send_time="18:00"))
        await db.insert_many(prefs, [
            {"id": project + "-asia", "project_number": project, "user_id": "test-foreman",
             "enabled": True, "time_zone": "Asia/Kolkata", "send_time": "18:00", "date_times": {},
             "next_run_at": early, "queue_since": early - timedelta(hours=2), "revision": 1},
            {"id": project + "-uk", "project_number": project, "user_id": "test-admin",
             "enabled": True, "time_zone": "Europe/London", "send_time": "18:00", "date_times": {},
             "next_run_at": late, "queue_since": None, "revision": 1},
        ])
        await db.execute(update(tx).where(tx.c.id == push_case["tx_id"]).values(submitted_by_id="test-foreman"))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"]).values(created_at=(early - timedelta(minutes=1)).isoformat()))

        async def add(suffix, owner="test-foreman", work_date="2026-11-13", status="approved",
                      queued_at=early - timedelta(minutes=1)):
            entry_id, reference = project + "-" + suffix, "CB-" + project + "-" + suffix
            await db.execute(insert(tx).values(id=entry_id, ref=entry_id, type="labor", project_number=project,
                task_number="LEAF", date=work_date, status=status, lines=[], totals={}, validation={}, approvals=[],
                submitted_by_id=owner))
            await db.execute(insert(cost).values(id=entry_id, ref=reference, kind="project_cost", transaction_id=entry_id,
                status="queued", type="labor", amount=480, created_at=queued_at.isoformat(),
                payload={**push_case["payload"], "OriginalTransactionReference": reference}))
            return reference

        uk_reference = await add("uk", owner="test-admin")
        late_reference = await add("late-approval", queued_at=early + timedelta(minutes=5))
        future_reference = await add("future-date", work_date="2026-11-14")
        await add("still-in-review", status="pending_step2")
        await add("old-backlog", queued_at=early - timedelta(days=1))

        await auto_send_worker.tick(Oracle(), early - timedelta(seconds=1))
        assert sent == []
        await auto_send_worker.tick(Oracle(), early)
        assert sent == [push_case["payload"]["OriginalTransactionReference"]]
        await auto_send_worker.tick(Oracle(), early + timedelta(minutes=10))
        assert len(sent) == 1
        await auto_send_worker.tick(Oracle(), late)
        assert sent[1:] == [uk_reference]
        await auto_send_worker.tick(Oracle(), early + timedelta(days=1))
        assert set(sent[2:]) == {late_reference, future_reference}
        assert len(sent) == 4
        row = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        assert row["auto_attempts"] == 1 and row["status"] == "sent"

    local_client.portal.call(exercise)


@pytest.mark.parametrize("reconnect,include_existing", [(False, False), (False, True), (True, True)])
def test_include_existing_costs_requires_owner_and_matching_oracle_destination(
    local_client, push_case, monkeypatch, reconnect, include_existing,
):
    project = push_case["project"]
    origin = "https://oracle.example.test"
    now = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
    cutoff = now + timedelta(minutes=30)
    member = {"auth": "oracle", "user_id": "test-admin", "role": "admin", "oracle_user": "qa-admin"}
    schedule = {"enabled": True, "send_time": "18:00", "time_zone": "Asia/Kolkata"}
    monkeypatch.setenv("ORACLE_FUSION_BASE", origin)
    monkeypatch.setenv("ORACLE_AUTO_SEND_AUTH", "user_assertion" if reconnect else "service")
    monkeypatch.setattr(auto_send, "utc_now", lambda: now)

    async def ready():
        return "ready"

    async def verify(*args):
        return {"oracle_user": "qa-admin" if reconnect else None, "oracle_origin": origin}

    monkeypatch.setattr(auto_send, "worker_state", ready)
    monkeypatch.setattr(auto_send, "verify_schedule_access", verify)

    async def exercise():
        tx, cost, pref = tables.transactions, tables.cost_transactions, tables.erp_auto_send_preferences
        await db.execute(update(tx).where(tx.c.id == push_case["tx_id"]).values(submitted_by_id=member["user_id"]))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"]).values(oracle_target_origin=origin))
        for suffix, destination, extra in (
            ("unknown", None, {}),
            ("other-tenant", "https://another.example.test", {}),
            ("already-received", origin, {"oracle_unprocessed_reference": "444"}),
        ):
            line_id = push_case["cost_id"] + "-" + suffix
            await db.execute(insert(cost).values(id=line_id, ref=line_id, transaction_id=push_case["tx_id"],
                kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
                oracle_target_origin=destination, payload={}, **extra))
        other_id = project + "-other-submitter"
        await db.execute(insert(tx).values(id=other_id, ref=other_id, type="labor", project_number=project,
            task_number="LEAF", date="2026-11-13", status="approved", lines=[], totals={}, validation={}, approvals=[],
            submitted_by_id="test-foreman"))
        await db.execute(insert(cost).values(id=other_id, ref=other_id, transaction_id=other_id,
            kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
            oracle_target_origin=origin, payload={}))
        if reconnect:
            await db.execute(insert(tables.erp_auto_send_projects).values(project_number=project, **schedule))
            await db.execute(insert(pref).values(id=project, project_number=project, user_id=member["user_id"],
                oracle_origin=origin, revision=1, next_run_at=cutoff, **schedule))
        view = (await auto_send.get_project_schedule(project, member))["personal"]
        assert view.get("identity_changed", False) == reconnect
        assert view["queued_before_enablement"] == 1 and view["queued_for_review"] == 2

        if reconnect:
            await auto_send.put_personal_schedule(project, auto_send.PersonalSchedule(
                **schedule, include_existing=include_existing), member)
        else:
            await auto_send.put_project_schedule(project, auto_send.ProjectScheduleUpdate(
                **schedule, start_my_schedule=True, include_existing=include_existing), member)
        saved = await db.one(select(pref).where(pref.c.project_number == project))
        assert saved["queue_since"] == now and saved["include_existing"] == include_existing
        assert saved["oracle_origin"] == origin
        run = {"cutoff_at": cutoff, "local_date": "2026-11-13"}
        eligible = await db.all(select(cost.c.id).where(*server.claimable_costs(), *auto_send.run_scope(run, saved)))
        assert eligible == ([{"id": push_case["cost_id"]}] if include_existing else [])

    local_client.portal.call(exercise)


def test_project_wide_pause_stops_claimed_run_and_leaves_other_project_scheduled(local_client, push_case, monkeypatch):
    project = push_case["project"]
    other_project = project + "-other"
    cutoff = datetime(2026, 11, 13, 12, 30, tzinfo=timezone.utc)
    later = cutoff.replace(hour=18, minute=0)
    member = {"user_id": "test-admin", "role": "admin", "name": "QA Admin"}
    schedules = {project: {"enabled": True, "time_zone": "Asia/Kolkata", "send_time": "18:00"},
                 other_project: {"enabled": True, "time_zone": "UTC", "send_time": "18:00"}}
    calls = []
    adapter = OracleFusionAdapter("https://oracle.example.test", "qa", "password-fixture")
    monkeypatch.setattr(adapter, "read_cost_roster", None)
    client = httpx.AsyncClient

    def respond(request):
        assert request.method == "POST" and request.url.path.endswith("/unprocessedProjectCosts")
        calls.append(json.loads(request.content)["OriginalTransactionReference"])
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": 70001})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)))

    async def exercise():
        tx, cost, pref = tables.transactions, tables.cost_transactions, tables.erp_auto_send_preferences
        await db.execute(insert(tables.projects).values(id=other_project, number=other_project, name=other_project,
                                                       client="Test BU", source="oracle", status="Active", erp_id=8772))
        for table in (tables.tasks, tables.project_team_members):
            source = await db.one(select(table).where(table.c.project_number == project))
            await db.execute(insert(table).values({**source, "id": source["id"] + "-other", "project_number": other_project}))
        await db.execute(update(tx).where(tx.c.id == push_case["tx_id"]).values(submitted_by_id=member["user_id"]))
        first = await db.one(select(tx).where(tx.c.id == push_case["tx_id"]))
        await db.execute(insert(tx).values({**first, "id": other_project, "ref": other_project,
                                            "project_number": other_project}))
        await db.execute(insert(cost).values(id=other_project, ref=other_project, transaction_id=other_project,
            kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
            payload={**push_case["payload"], "OriginalTransactionReference": other_project, "ProjectNumber": other_project}))
        for number, next_run_at in ((project, cutoff), (other_project, later)):
            await db.execute(insert(tables.erp_auto_send_projects).values(project_number=number, **schedules[number]))
            await db.execute(insert(pref).values(id=number, project_number=number, user_id=member["user_id"],
                next_run_at=next_run_at, revision=1, **schedules[number]))
        original = server._run_push

        async def pause_after_claim(adapter, lines, batch, actor, **options):
            if lines[0]["id"] == push_case["cost_id"]:
                pause = auto_send.ProjectScheduleUpdate(**{**schedules[project], "enabled": False})
                await auto_send.put_project_schedule(project, pause, member)
            await original(adapter, lines, batch, actor, **options)

        monkeypatch.setattr(server, "_run_push", pause_after_claim)
        await auto_send_worker.tick(adapter, cutoff)
        paused_line = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        assert paused_line["status"] == "queued" and paused_line["send_started_at"] is None
        assert calls == []
        await auto_send_worker.tick(adapter, later)
        assert calls == [other_project]
        run = tables.erp_auto_send_runs
        assert (await db.one(select(run).where(run.c.preference_id == project)))["finished_at"] == later
        assert (await db.one(select(pref).where(pref.c.id == project)))["next_run_at"] is None
        assert (await db.one(select(pref).where(pref.c.id == other_project)))["next_run_at"] > later

    local_client.portal.call(exercise)


def test_simultaneous_manual_and_scheduled_send_claim_the_cost_once(local_client, push_case, monkeypatch):
    posts = []

    class Oracle:
        async def push_cost(self, payload):
            posts.append(payload["OriginalTransactionReference"])
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 7001}}

    adapter = Oracle()
    monkeypatch.setattr(server, "get_adapter", lambda **kwargs: adapter)
    member = {"role": "admin", "name": "Test operator"}
    cost = tables.cost_transactions

    async def exercise():
        project = push_case["project"]
        cutoff = datetime(2026, 11, 13, 12, 30, tzinfo=timezone.utc)
        await db.execute(insert(tables.erp_auto_send_projects).values(
            project_number=project, enabled=True, time_zone="Asia/Kolkata", send_time="18:00"))
        await db.execute(insert(tables.erp_auto_send_preferences).values(
            id=project + "-race", project_number=project, user_id="test-foreman", enabled=True,
            time_zone="Asia/Kolkata", send_time="18:00", date_times={}, next_run_at=cutoff, revision=1))
        await db.execute(update(tables.transactions).where(
            tables.transactions.c.id == push_case["tx_id"]).values(submitted_by_id="test-foreman"))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"]).values(
            created_at=(cutoff - timedelta(minutes=1)).isoformat()))

        async def send_now():
            background = BackgroundTasks()
            await server.erp_push(background, member, server.PushCostsIn(cost_ids=[push_case["cost_id"]]))
            await background()

        await asyncio.gather(send_now(), auto_send_worker.tick(adapter, cutoff))
        saved = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        assert posts == [push_case["payload"]["OriginalTransactionReference"]]
        assert saved["status"] == "sent" and saved["attempts"] == 1
        assert saved["oracle_unprocessed_reference"] == "7001"

    local_client.portal.call(exercise)


def test_saving_identical_preferences_preserves_a_due_run(local_client, push_case, monkeypatch):
    project = push_case["project"]
    cutoff = datetime(2026, 11, 13, 12, 30, tzinfo=timezone.utc)
    now = cutoff + timedelta(seconds=2)
    prefs, runs, costs = tables.erp_auto_send_preferences, tables.erp_auto_send_runs, tables.cost_transactions
    schedule = {"enabled": True, "time_zone": "Asia/Kolkata", "send_time": "18:00"}
    member = {"role": "foreman", "user_id": "test-foreman", "name": "Test foreman"}
    posted = []

    class Oracle:
        async def push_cost(self, payload):
            posted.append(payload["OriginalTransactionReference"])
            return {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 7002}}

    async def verified_project(adapter, saved):
        assert saved["number"] == project
        return saved

    monkeypatch.setattr(auto_send, "utc_now", lambda: now)
    monkeypatch.setattr(entry_context, "_verified_project", verified_project)
    monkeypatch.setattr(entry_context, "adapter_for", lambda member: Oracle())
    monkeypatch.setenv("ORACLE_AUTO_SEND_AUTH", "service")

    async def exercise():
        pref_id = project + "-personal"
        await db.execute(insert(tables.erp_auto_send_projects).values(project_number=project, **schedule))
        await db.execute(insert(prefs).values(id=pref_id, project_number=project, user_id=member["user_id"],
            date_times={}, next_run_at=cutoff, revision=1, **schedule))
        await db.execute(update(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"])
            .values(submitted_by_id=member["user_id"]))
        await db.execute(update(costs).where(costs.c.id == push_case["cost_id"])
            .values(created_at=(cutoff - timedelta(minutes=1)).isoformat()))
        await auto_send_worker.materialize_runs(cutoff)
        due = await db.one(select(runs).where(runs.c.preference_id == pref_id))
        assert due["revision"] == 1 and due["finished_at"] is None

        await auto_send.put_personal_schedule(project, auto_send.PersonalSchedule(**schedule), member)
        saved = await db.one(select(prefs).where(prefs.c.id == pref_id))
        assert saved["revision"] == due["revision"]
        await auto_send_worker.tick(Oracle(), now)
        assert posted == [push_case["payload"]["OriginalTransactionReference"]]

    local_client.portal.call(exercise)


def test_ambiguous_post_is_checked_without_resending(local_client, push_case, monkeypatch):
    posted, calls = [], []
    visible = False
    original = httpx.AsyncClient

    def oracle(request):
        resource = request.url.path.rsplit("/", 1)[-1]
        calls.append((request.method, resource))
        if request.method == "POST":
            import json
            posted.append(json.loads(request.content))
            return httpx.Response(503, text="Response lost after staging")
        if resource == "unprocessedProjectCosts" and visible:
            return httpx.Response(200, json={"items": [{**posted[0], "UnprocessedTransactionReferenceId": 55555, "StatusCode": "P"}]})
        return httpx.Response(200, json={"items": [], "hasMore": False})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(oracle)))
    adapter = OracleFusionAdapter("https://oracle.example", "fake-user", "fake-password")
    monkeypatch.setattr(adapter, "read_cost_roster", None)
    monkeypatch.setattr(server, "get_adapter", lambda **kwargs: adapter)
    member = {"role": "admin", "name": "Test operator"}
    cost = tables.cost_transactions

    async def exercise():
        nonlocal visible
        background = BackgroundTasks()
        assert (await server.erp_push(background, member))["count"] == 1
        await background()
        row = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        assert row["send_started_at"] and row["oracle_status"] == "unconfirmed"
        assert server._erp_cost_view(row)["resend_held"] is True
        first_check = await adapter.check_cost(row["payload"])
        assert first_check["oracle_status"] == "unconfirmed"
        retry = server.PushCostsIn(retry_errors=True, cost_ids=[row["id"]])
        background = BackgroundTasks()
        assert (await server.erp_push(background, member, retry))["count"] == 0
        await background()
        assert len(posted) == 1

        visible = True
        async with db.transaction(independent=True):
            batch, lines = await server.claim_cost_checks(member, [cost.c.id == row["id"]], limit=1)
        await server._run_cost_check(adapter, lines, batch, member)
        recovered = await db.one(select(cost).where(cost.c.id == row["id"]))
        assert recovered["status"] == "sent" and recovered["oracle_unprocessed_reference"] == "55555"
        assert [request for request in calls if request[0] == "POST"] == [("POST", "unprocessedProjectCosts")]

    local_client.portal.call(exercise)


def test_expired_claim_requeues_only_lines_not_started(local_client, push_case):
    async def exercise():
        cost = tables.cost_transactions
        other = push_case["cost_id"] + "-unsent"
        payload = {**push_case["payload"], "OriginalTransactionReference": other}
        await db.execute(insert(cost).values(id=other, ref=other, transaction_id=push_case["tx_id"], kind="project_cost",
            type="labor", amount=480, status="queued", created_at="2026-11-13", payload=payload))
        legacy = push_case["cost_id"] + "-legacy"
        await db.execute(insert(cost).values(id=legacy, ref=legacy, transaction_id=push_case["tx_id"], kind="project_cost",
            type="labor", amount=480, status="queued", created_at="2026-11-13",
            payload={**payload, "OriginalTransactionReference": legacy}))
        async with db.transaction(independent=True):
            batch, lines = await server.claim_cost_push({"name": "QA"}, selected_ids=[push_case["cost_id"], other, legacy])
            assert len(lines) == 3
        saved_receipt = {"body": {"UnprocessedTransactionReferenceId": "9007199254740993120", "ExpenditureBatch": "LEGACY-BATCH"}}
        await db.execute(update(cost).where(cost.c.id == legacy).values(response=saved_receipt))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"]).values(send_started_at=auto_send.utc_now()))
        await db.execute(update(tables.erp_batches).where(tables.erp_batches.c.id == batch["id"])
            .values(lease_until=(auto_send.utc_now() - timedelta(seconds=1)).isoformat()))
        await recover_expired_batches(database=db)
        async with db.transaction(independent=True):
            _, new_claim = await server.claim_cost_push({"name": "QA"}, selected_ids=[push_case["cost_id"], other])
        assert [line["id"] for line in new_claim] == [other]
        row = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        assert row["oracle_status"] == "unconfirmed" and row["attempts"] == 1
        old = await db.one(select(cost).where(cost.c.id == legacy))
        assert old["oracle_status"] == "unconfirmed" and old["response"]["outcome_unknown"]
        assert old["response"]["body"] == saved_receipt["body"]

    local_client.portal.call(exercise)


@pytest.mark.parametrize(("discovery", "fusion", "expected"), [
    ("expected", 401, {"ok": True}),
    ("mismatched", 401, {"ok": False, "state": "invalid_oauth_setup"}),
    ("timeout", 401, {"ok": False, "state": "oauth_unavailable"}),
    ("expected", 503, {"ok": False, "state": "oracle_unavailable"}),
])
def test_delegated_worker_checks_public_endpoints_without_credentials(monkeypatch, discovery, fusion, expected):
    sender = object.__new__(OracleUserAssertionSender)
    sender.base, sender.domain = "https://oracle.example.test", "https://identity.example.test"
    client = httpx.AsyncClient
    requests = []

    def respond(request):
        assert request.method == "GET" and "authorization" not in request.headers and not request.content
        requests.append(request.url.host)
        if request.url.host == "identity.example.test":
            assert request.url.path == "/.well-known/openid-configuration"
            if discovery == "timeout":
                raise httpx.ReadTimeout("fixture timeout")
            endpoint = sender.domain if discovery == "expected" else "https://other.example.test"
            return httpx.Response(200, json={"token_endpoint": endpoint + "/oauth2/v1/token"})
        assert request.url.path.endswith("/projects")
        return httpx.Response(fusion)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)))
    assert asyncio.run(sender.test()) == expected
    assert sorted(requests) == ["identity.example.test", "oracle.example.test"]


@pytest.mark.parametrize("outcome", ["sent", "expired", "invalid", "paused"])
def test_signed_in_user_schedules_with_no_service_account_and_can_sign_out(
    local_client, push_case, monkeypatch, outcome,
):
    from backend.auth_tokens import AuthError
    from backend.oracle_scheduled_auth import PersonalOracleSender
    from backend.scheduled_credentials import CONNECTION_TTL, open_connection

    project, origin = push_case["project"], "https://oracle.example.test"
    username = f"QA-Scheduler-{outcome}"
    password = "qa-personal-credential"
    owner = f"oracle_{username.lower()}"
    connection, tx, cost = tables.erp_auto_send_connections, tables.transactions, tables.cost_transactions
    now = datetime.now(timezone.utc)
    later = (now + timedelta(minutes=3)).strftime("%H:%M")
    policy = {"enabled": True, "time_zone": "UTC", "send_time": later}
    path = f"/api/erp/auto-send/projects/{project}"
    monkeypatch.delenv("ORACLE_AUTO_SEND_AUTH", raising=False)
    monkeypatch.delenv("ORACLE_SERVICE_USER", raising=False)
    monkeypatch.delenv("ORACLE_SERVICE_PASSWORD", raising=False)
    monkeypatch.setenv("ORACLE_FUSION_BASE", origin)
    monkeypatch.setenv("ORACLE_ROLE_MAP", json.dumps({username: "admin"}))
    monkeypatch.setattr(OracleFusionAdapter, "read_cost_roster", None)
    client = httpx.AsyncClient
    allow = True
    posts = []
    second_id = push_case["cost_id"] + "-2"
    second_ref = push_case["payload"]["OriginalTransactionReference"] + "-2"

    async def verify(user, secret):
        assert (user, secret) == (username, password)
        return {"name": user, "email": "qa-scheduler@example.test", "person_number": None}

    async def ready():
        return "ready"

    def oracle(request):
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
        assert request.headers["authorization"] == f"Basic {encoded}"
        assert str(request.url).startswith(origin + "/")
        if request.url.path.endswith("/projects"):
            if not allow:
                return httpx.Response(401)
            return httpx.Response(200, json={"items": [{"ProjectNumber": project, "ProjectName": project,
                "ProjectId": 8771, "ProjectStatus": "Active"}], "hasMore": False})
        assert request.method == "POST" and request.url.path.endswith("/unprocessedProjectCosts")
        posts.append(json.loads(request.content))
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": str(76122 + len(posts))})

    monkeypatch.setattr(server, "_oracle_verify", verify)
    monkeypatch.setattr(auto_send, "worker_state", ready)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(oracle)))

    def sign_in():
        response = local_client.post("/api/auth/oracle-login", json={"username": username, "password": password})
        assert response.status_code == 200, response.text
        return {"Authorization": "Bearer " + response.json()["token"]}

    headers = sign_in()
    assert local_client.portal.call(db.one, select(connection).where(connection.c.user_id == owner)) is None

    async def seed():
        await db.execute(update(tx).where(tx.c.id == push_case["tx_id"]).values(submitted_by_id=owner))
        original = await db.one(select(tx).where(tx.c.id == push_case["tx_id"]))
        for state in ("draft", "pending_step2"):
            entry_id = project + "-" + state
            await db.execute(insert(tx).values({**original, "id": entry_id, "ref": entry_id, "status": state}))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"]).values(oracle_target_origin=origin))
        if outcome == "sent":
            await db.execute(insert(cost).values(id=second_id, ref=second_ref, transaction_id=push_case["tx_id"],
                kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
                oracle_target_origin=origin, payload={**push_case["payload"], "OriginalTransactionReference": second_ref}))
        for suffix, destination in (("legacy", None), ("other-tenant", "https://another.example.test")):
            line_id = push_case["cost_id"] + "-" + suffix
            await db.execute(insert(cost).values(id=line_id, ref=line_id, transaction_id=push_case["tx_id"],
                kind="project_cost", type="labor", amount=480, status="queued", created_at="2026-11-13",
                oracle_target_origin=destination, payload={}))
        await db.execute(insert(tables.erp_auto_send_projects).values(project_number=project, **{**policy, "enabled": False}))

    local_client.portal.call(seed)
    offered = local_client.get(path, headers=headers)
    assert offered.status_code == 200, offered.text
    assert offered.json()["auth_mode"] == "personal"
    work = offered.json()["work"]
    assert work["queued"] == (2 if outcome == "sent" else 1) and work["needs_destination_review"] == 2
    assert work["in_review"] == 1 and work["draft"]["id"] == project + "-draft"
    request = {**policy, "start_my_schedule": True, "include_existing": True}
    assert local_client.put(path, json=request, headers=headers).status_code == 409
    scheduled = local_client.put(path, json={**request, "resume_project": True}, headers=headers)
    assert scheduled.status_code == 200, scheduled.text
    assert password not in scheduled.text and "enc_cred" not in scheduled.text
    assert scheduled.json()["work"]["needs_destination_review"] == 2
    summary = scheduled.json()["personal"]
    cutoff = datetime.fromisoformat(summary["next_run_at"])
    saved = local_client.portal.call(db.one, select(connection).where(connection.c.user_id == owner))
    assert saved["enc_cred"] and password not in saved["enc_cred"]
    assert now < saved["expires_at"] <= datetime.now(timezone.utc) + CONNECTION_TTL
    with pytest.raises(AuthError):
        open_connection({**saved, "oracle_origin": "https://different.example.test"})
    if outcome == "paused":
        reply = local_client.put(f"/api/erp/auto-send/preferences/{project}",
            json={**policy, "enabled": False}, headers=headers)
        assert reply.status_code == 200, reply.text
        assert local_client.portal.call(db.one, select(connection).where(connection.c.user_id == owner)) is None
    assert local_client.post("/api/auth/logout", headers=headers).status_code == 200
    assert local_client.get("/api/me", headers=headers).status_code == 401
    if outcome == "expired":
        local_client.portal.call(db.execute, update(connection).where(connection.c.user_id == owner)
                                 .values(expires_at=now - timedelta(minutes=1)))
    if outcome == "invalid":
        allow = False

    sender = auto_send_worker.integration_adapter()
    assert isinstance(sender, PersonalOracleSender)
    local_client.portal.call(auto_send_worker.tick, sender, cutoff)
    line = local_client.portal.call(db.one, select(cost).where(cost.c.id == push_case["cost_id"]))
    if outcome == "sent":
        second = local_client.portal.call(db.one, select(cost).where(cost.c.id == second_id))
        assert sorted(p["OriginalTransactionReference"] for p in posts) == sorted([
            push_case["payload"]["OriginalTransactionReference"], second_ref,
        ])
        assert {line["oracle_unprocessed_reference"], second["oracle_unprocessed_reference"]} == {"76123", "76124"}
        assert all(row["send_mode"] == "personal" and row["send_started_at"] for row in (line, second))
    else:
        assert posts == [] and line["status"] == "queued" and line["send_started_at"] is None
        if outcome == "invalid":
            assert local_client.portal.call(db.one, select(connection).where(connection.c.user_id == owner)) is None
            allow = True
            sign_in()
            local_client.portal.call(auto_send_worker.tick, sender, cutoff)
            assert len(posts) == 1


@pytest.mark.parametrize("outcome", ["accepted", "denied", "response_503", "read_timeout"])
def test_personal_schedule_uses_short_lived_oracle_identity(local_client, push_case, monkeypatch, tmp_path, outcome):
    """Exercise the real assertion exchange, PPM staging and read-back against mocked HTTPS."""
    project = push_case["project"]
    second = project + "-2"
    origin, identity_domain = "https://oracle.example.test", "https://identity.example.test"
    signup = datetime(2026, 11, 13, 12, tzinfo=timezone.utc)
    cutoff = signup + timedelta(minutes=30)
    monkeypatch.setattr(auto_send, "utc_now", lambda: signup)
    for name, value in {
        "ORACLE_FUSION_BASE": origin, "ORACLE_AUTO_SEND_AUTH": "user_assertion",
        "ORACLE_AUTO_SEND_OAUTH_DOMAIN": identity_domain, "ORACLE_AUTO_SEND_OAUTH_CLIENT_NAME": "qa-oauth-client",
        "ORACLE_AUTO_SEND_OAUTH_KEY_ID": "qa-certificate", "ORACLE_AUTO_SEND_OAUTH_SCOPE": "urn:qa:oracle-ppm",
        "ORACLE_SERVICE_USER": "must-not-send", "ORACLE_SERVICE_PASSWORD": "unused-fixture-password",
    }.items():
        monkeypatch.setenv(name, value)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = tmp_path / "qa-private.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    monkeypatch.setenv("ORACLE_AUTO_SEND_OAUTH_KEY_FILE", str(pem))
    sender = auto_send_worker.integration_adapter()
    assert isinstance(sender, OracleUserAssertionSender)
    monkeypatch.setattr(OracleFusionAdapter, "read_cost_roster", None)
    auth_requests, posts = [], []
    receipt = {}
    visible = outcome == "accepted"
    original_client = httpx.AsyncClient

    def respond(request):
        resource = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "identity.example.test":
            assert request.method == "POST" and request.url.path == "/oauth2/v1/token"
            assert "authorization" not in request.headers
            form = parse_qs(request.content.decode())
            assert form["grant_type"][0].endswith(":jwt-bearer")
            assert form["scope"] == ["urn:qa:oracle-ppm"]
            assertions = []
            for field in ("assertion", "client_assertion"):
                token = form[field][0]
                assert jwt.get_unverified_header(token)["kid"] == "qa-certificate"
                claims = jwt.decode(token, key.public_key(), algorithms=["RS256"],
                                    audience=identity_domain + "/", issuer="qa-oauth-client")
                assert claims["exp"] - claims["iat"] == 120
                assertions.append(claims)
            user, client = assertions
            assert user["sub"] == "qa-worker-owner" and client["sub"] == "qa-oauth-client"
            assert user["jti"] != client["jti"]
            auth_requests.append(user["jti"])
            if outcome == "denied":
                return httpx.Response(403)
            return httpx.Response(200, json={"access_token": "qa-short-lived-token"})
        if resource == "projects":
            # The settings request uses the active Oracle sign-in. The worker
            # rechecks the project with its own short-lived delegated token.
            assert request.headers["authorization"].startswith(("Basic ", "Bearer qa-short-lived-token"))
            number = second if second in request.url.params["q"] else project
            return httpx.Response(200, json={"items": [{"ProjectNumber": number, "ProjectName": number,
                "ProjectId": 8771 if number == project else 8772, "ProjectStatus": "Active"}], "hasMore": False})
        assert request.headers["authorization"] == "Bearer qa-short-lived-token"
        if request.method == "POST":
            assert resource == "unprocessedProjectCosts"
            posted = json.loads(request.content)
            posts.append(posted)
            receipt.update(posted, UnprocessedTransactionReferenceId="70055", StatusCode="P")
            if outcome == "response_503":
                return httpx.Response(503, text="Fixture staged the cost before losing the response")
            if outcome == "read_timeout":
                raise httpx.ReadTimeout("Fixture staged the cost before timing out")
            return httpx.Response(201, json=receipt)
        return httpx.Response(200, json={"items": [receipt] if resource == "unprocessedProjectCosts" and receipt and visible else [],
                                         "hasMore": False})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        **kwargs, transport=httpx.MockTransport(respond)))
    monkeypatch.setattr(entry_context, "adapter_for", lambda member: OracleFusionAdapter(
        origin, member["oracle_user"], "temporary-qa-login"))
    admin = {"auth": "oracle", "user_id": "test-admin", "role": "admin", "name": "QA Admin",
             "oracle_user": "qa-worker-owner", "_oracle_secret": object()}
    first_settings = auto_send.ProjectScheduleUpdate(enabled=True, time_zone="Asia/Kolkata", send_time="18:00",
                                                     start_my_schedule=True)
    second_settings = auto_send.ProjectScheduleUpdate(enabled=True, time_zone="Europe/London", send_time="18:00",
                                                      start_my_schedule=True)

    async def exercise():
        nonlocal visible
        health = {"last_seen_at": signup, "state": "ready", "auth_mode": "user_assertion", "oracle_origin": origin}
        await db.execute(pg_insert(tables.erp_auto_send_worker).values(id=auto_send.WORKER_ID, **health)
                         .on_conflict_do_update(index_elements=["id"], set_=health))
        await db.execute(insert(tables.projects).values(id=second, number=second, name=second,
                                                       source="oracle", status="Active", erp_id=8772))
        own = await auto_send.put_project_schedule(project, first_settings, admin)
        other = await auto_send.put_project_schedule(second, second_settings, admin)
        assert own["personal"]["enabled"] and own["personal"]["next_run_at"] == cutoff
        assert other["personal"]["next_run_at"] == cutoff.replace(hour=18, minute=0)
        assert "oracle_user" not in own["personal"]
        await auto_send.put_personal_schedule(second, auto_send.PersonalSchedule(
            enabled=False, time_zone="Europe/London", send_time="18:00"), admin)
        assert (await auto_send.get_project_schedule(project, admin))["personal"]["next_run_at"] == cutoff

        tx, cost = tables.transactions, tables.cost_transactions
        await db.execute(update(tx).where(tx.c.id == push_case["tx_id"]).values(submitted_by_id="test-admin"))
        await db.execute(update(cost).where(cost.c.id == push_case["cost_id"])
                         .values(created_at=(signup + timedelta(minutes=5)).isoformat()))
        admin.pop("_oracle_secret")
        await auto_send_worker.materialize_runs(cutoff, sender.base)
        assert await auto_send_worker.claim_run(cutoff) is None
        assert auth_requests == []
        await auto_send_worker.tick(sender, cutoff)
        row = await db.one(select(cost).where(cost.c.id == push_case["cost_id"]))
        if outcome != "denied":
            assert len(posts) == 1
            assert posts[0]["ProjectStandardCostCollectionFlexfields"][0]["_EXPENDITURE_ITEM_DATE"] == "2026-11-13"
            assert row["send_mode"] == "user_assertion"
            assert row["send_account"] == server.oracle_sender(sender, admin["oracle_user"])
            if outcome != "accepted":
                assert row["oracle_status"] == "unconfirmed" and row["send_started_at"] and row["next_auto_at"]
                await db.execute(update(cost).where(cost.c.id == row["id"]).values(next_auto_at=cutoff))
                await auto_send_worker.tick(sender, cutoff)
                assert len(posts) == 1
                still_held = await db.one(select(cost).where(cost.c.id == row["id"]))
                assert still_held["oracle_status"] == "unconfirmed" and still_held["auto_checks"] == 1
                visible = True
            else:
                assert row["oracle_unprocessed_reference"] == "70055"
            await db.execute(update(cost).where(cost.c.id == row["id"]).values(next_auto_at=cutoff))
            await auto_send_worker.tick(sender, cutoff)
            checks = 1 if outcome == "accepted" else 2
            assert len(auth_requests) == 1 + checks and len(posts) == 1
            saved = await db.one(select(cost).where(cost.c.id == row["id"]))
            assert saved["oracle_status"] == "received" and saved["oracle_unprocessed_reference"] == "70055"
            assert saved["auto_checks"] == checks
        else:
            assert len(auth_requests) == 1 and posts == []
            assert row["send_started_at"] is None and row["send_account"] is None
            assert row["response"]["parsed_issue"]["code"] == "ORACLE_SCHEDULE_AUTH"

    local_client.portal.call(exercise)
