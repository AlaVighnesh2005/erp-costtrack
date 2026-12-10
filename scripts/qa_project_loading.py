"""Compare project startup scheduling using real PostgreSQL in an owned schema.

Oracle is an in-process HTTP fixture with an explicit per-page delay, never the
real tenant. The baseline files are source snapshots, not an installed version.
Outputs contain only counts/timings; no credentials, sessions or business rows.
"""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import statistics
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_snapshot(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--oracle-page-ms", type=int, default=200)
    args = parser.parse_args()
    baseline = args.baseline_dir.resolve()
    if not 1 <= args.samples <= 5 or not 0 <= args.oracle_page_ms <= 2000:
        parser.error("Use 1–5 samples and a 0–2000 ms mock page delay")
    for name in ("erp.py", "entry_context.py"):
        if not (baseline / name).is_file():
            parser.error("The baseline directory must contain erp.py and entry_context.py")
    os.environ["ORACLE_FUSION_BASE"] = "http://127.0.0.1:9"
    import httpx
    from fastapi.testclient import TestClient
    from sqlalchemy import event, insert, text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlalchemy.schema import CreateSchema, DropSchema
    from backend import entry_context as ec, erp, server
    from backend.core import ENV, create_session, db, tables

    before_erp = load_snapshot(baseline / "erp.py", "qa_project_before_erp")
    before_entry = load_snapshot(baseline / "entry_context.py", "qa_project_before_entry")
    current_live_projects = ec.live_projects
    original = db.engine
    admin_engine = create_async_engine(original.url, poolclass=NullPool)
    schema = "costbridge_project_latency_" + uuid4().hex

    async def schema_action(create):
        async with admin_engine.begin() as connection:
            if not create:
                await connection.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid <> pg_backend_pid() AND query LIKE :scope").bindparams(scope="%"+schema+"%"))
            await connection.execute(CreateSchema(schema) if create else DropSchema(schema, cascade=True))
        await admin_engine.dispose()

    asyncio.run(schema_action(True))
    db.engine = create_async_engine(original.url, pool_pre_ping=True, connect_args={"command_timeout": 60},
        execution_options={"schema_translate_map": {None: schema}})
    server.get_adapter = lambda **kwargs: None
    pages, statements = [], []
    rows = [{"ProjectId": index+1, "ProjectNumber": "QA-PROJECT-"+str(index), "ProjectName": "Synthetic project "+str(index),
        "ProjectStatus": "Active" if index < 277 else "Closed", "BusinessUnitName": "QA BU", "SponsoredFlag": False,
        "ProjectStartDate": "2026-01-01", "ProjectEndDate": "2027-12-31"} for index in range(556)]

    async def oracle_http(request):
        assert request.method == "GET" and request.url.path.endswith("/projects")
        assert db._connection.get() is None
        await asyncio.sleep(args.oracle_page_ms / 1000)
        offset, size = int(request.url.params["offset"]), int(request.url.params["limit"])
        pages.append({"offset": offset, "requested_limit": size})
        return httpx.Response(200, json={"items": rows[offset:offset+size], "hasMore": offset+size < len(rows), "limit": size})

    def fixture_adapter(base_class):
        class Fixture(base_class):
            @asynccontextmanager
            async def connection(self):
                existing = self._session.get()
                if existing is not None:
                    yield existing
                    return
                async with httpx.AsyncClient(transport=httpx.MockTransport(oracle_http)) as client:
                    token = self._session.set(client)
                    try:
                        yield client
                    finally:
                        self._session.reset(token)
        return Fixture("https://oracle.example", "qa-fixture", "qa-fixture")

    async def prepare():
        async with db.transaction():
            await db.execute(insert(tables.users).values(user_id="qa-project-loading", name="QA project loading", role="foreman", env=ENV))
            session = await create_session("qa-project-loading", "qa.fixture", "fixture-password", None, "QA project loading")
            await db.insert_many(tables.projects, [{"id": "unrelated-"+str(i), "number": "UNRELATED-"+str(i),
                "name": "Unrelated synthetic record", "source": "oracle", "erp_id": 90000+i, "status": "Active"} for i in range(1000)])
        return session[1]

    def counted(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    report = {"transport": "In-process ASGI; real PostgreSQL; disposable schema; Oracle HTTP mocked",
        "mock_page_delay_ms": args.oracle_page_ms, "samples_per_mode": args.samples,
        "upstream_projects": 556, "eligible_projects": 277, "unrelated_stored_projects": 1000,
        "production_writes": 0, "actual_live_oracle": False, "results": {"sequential_before": [], "overlapped_after": []}}
    reference = None
    try:
        with TestClient(server.app, raise_server_exceptions=False) as client:
            token = client.portal.call(prepare)
            headers = {"Authorization": "Bearer "+token}
            event.listen(db.engine.sync_engine, "before_cursor_execute", counted)
            try:
                for sample in range(args.samples+1):
                    for mode in (("sequential_before", "overlapped_after") if sample % 2 == 0 else ("overlapped_after", "sequential_before")):
                        ec.live_projects = before_entry.live_projects if mode == "sequential_before" else current_live_projects
                        adapter = fixture_adapter(before_erp.OracleFusionAdapter if mode == "sequential_before" else erp.OracleFusionAdapter)
                        ec.adapter_for = lambda *args, _adapter=adapter, **kwargs: _adapter
                        pages.clear()
                        statements.clear()
                        started = time.perf_counter()
                        paths = ("/api/bootstrap?entry_only=true&entry_type=equipment", "/api/entry/projects")
                        if mode == "sequential_before":
                            responses = [client.get(path, headers=headers) for path in paths]
                        else:
                            with ThreadPoolExecutor(max_workers=2) as workers:
                                responses = list(workers.map(lambda path: client.get(path, headers=headers), paths))
                        elapsed = round((time.perf_counter()-started)*1000, 1)
                        if any(response.status_code != 200 for response in responses):
                            raise RuntimeError("A benchmark request failed: "+str([response.status_code for response in responses]))
                        projects = responses[1].json()["projects"]
                        if reference is None:
                            reference = projects
                        if projects != reference or len(projects) != 277:
                            raise RuntimeError("Project payloads were not identical")
                        result = {"ms": elapsed, "selects": len(statements), "oracle_gets": len(pages), "http_requests": 2}
                        if sample:
                            report["results"][mode].append(result)
                            print(json.dumps({"sample": sample, "mode": mode, **result}), flush=True)
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", counted)
                client.portal.call(db.close)
        report["identical_eligible_payloads"] = True
        report["median_ms"] = {mode: statistics.median(row["ms"] for row in samples) for mode, samples in report["results"].items()}
        destination = ROOT / ".local" / "qa" / "project-startup-comparison.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key != "results"}), flush=True)
        return 0
    finally:
        db.engine = original
        asyncio.run(schema_action(False))
        print("Disposable project latency schema removed", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
