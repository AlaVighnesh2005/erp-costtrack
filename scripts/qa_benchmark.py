"""Repeatable 10-user DB/API workload; never connects to Oracle or public tables.

Runs the real FastAPI handlers, JWT/session checks and production QueuePool using
an ASGI transport (excludes browser rendering/local TCP overhead). Uses a random
PostgreSQL schema and always drops it. Results contain timings/counts only.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4
from collections import defaultdict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=120)
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args()
    os.environ["ORACLE_FUSION_BASE"] = "http://127.0.0.1:9"
    from backend.core import db, tables, create_session, ENV
    from backend import server
    from fastapi.testclient import TestClient
    import httpx
    from sqlalchemy import select, insert, event
    from sqlalchemy.schema import CreateSchema, DropSchema
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    schema = "costbridge_qa_" + uuid4().hex
    original = db.engine
    url = original.url
    admin_engine = create_async_engine(url, poolclass=NullPool)

    async def schema_action(create):
        async with admin_engine.begin() as conn:
            await conn.execute(CreateSchema(schema) if create else DropSchema(schema, cascade=True))
        await admin_engine.dispose()

    asyncio.run(schema_action(True))
    db.engine = create_async_engine(url, pool_pre_ping=True,
        execution_options={"schema_translate_map": {None: schema}})
    server.get_adapter = lambda: None  # Only this standalone test process.
    observations = defaultdict(list)
    queries = 0

    def counted(*unused):
        nonlocal queries
        queries += 1

    event.listen(db.engine.sync_engine, "before_cursor_execute", counted)

    async def prepare():
        async with db.transaction():
            await db.execute(insert(tables.users).values(user_id="qa-admin", name="QA Admin", role="admin", env=ENV))
            tokens = [(await create_session("qa-admin", "qa.offline", "offline-fixture", None, "QA benchmark"))[1]
                      for _ in range(args.users)]
            items = [{"id": "qa-item-" + str(i), "number": "QA-" + str(i), "description": "QA Item " + str(i),
                      "uom": "EA", "unit_cost": 9.5} for i in range(20)]
            await db.insert_many(tables.items, items)
            await db.insert_many(tables.budgets, [{"id": "qa-budget-" + str(i), "project_number": "PRJ-1042",
                "task_number": "Civil-WBS-3", "resource_type": "material", "item_number": item["number"],
                "qty": 100000, "uom": "EA"} for i, item in enumerate(items)])
            await db.insert_many(tables.transactions, [{"id": "qa-history-" + str(i), "ref": "QA-HISTORY-" + str(i),
                "project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": "2026-11-01", "type": "material",
                "lines": [{"item_number": item["number"], "qty_consumed": 2, "cost": 19} for item in items],
                "totals": {"qty": 40, "cost": 380}, "validation": {"special": {"required": False}},
                "status": "approved", "approvals": []} for i in range(1000)])
        return tokens

    async def workload(tokens):
        base = {"project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": "2026-11-14",
                "mode": "manual", "action": "draft", "bonuses": []}
        routes = [
            ("dashboard", "GET", "/api/dashboard", None),
            ("material_preview", "POST", "/api/transactions/preview", {**base, "type": "material",
                "lines": [{"item_number": "QA-" + str(i), "qty_issued": 3, "qty_wasted": 0, "qty_returned": 0} for i in range(20)]}),
            ("labor_preview", "POST", "/api/transactions/preview", {**base, "type": "labor",
                "lines": [{"resource_number": "E-10021", "hour_type": "REG", "hours": 8, "present": True}]}),
            ("equipment_preview", "POST", "/api/transactions/preview", {**base, "type": "equipment",
                "lines": [{"resource_number": "DMP-031", "hour_type": "REG", "hours": 6, "present": True}]}),
            ("master", "GET", "/api/master", None),
            ("erp_status", "GET", "/api/erp/status", None),
        ]
        start = time.perf_counter()
        measurement_start = start + args.warmup
        end = measurement_start + args.seconds

        async def user(index):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://qa.test",
                    headers={"Authorization": "Bearer " + tokens[index]}, timeout=120) as client:
                iteration = index
                while time.perf_counter() < end:
                    name, method, path, body = routes[iteration % len(routes)]
                    before = time.perf_counter()
                    try:
                        response = await client.request(method, path, json=body)
                        status, size = response.status_code, len(response.content)
                    except Exception as exc:
                        status, size = type(exc).__name__, 0
                    elapsed = (time.perf_counter() - before) * 1000
                    if before >= measurement_start:
                        observations[name].append({"ms": elapsed, "status": status, "bytes": size})
                    iteration += 1
                    await asyncio.sleep(1)
        print("Warmup/measurement started:", args.label, "users:", args.users, flush=True)
        await asyncio.gather(*(user(i) for i in range(args.users)))

    try:
        with TestClient(server.app, raise_server_exceptions=False) as client:
            tokens = client.portal.call(prepare)
            client.portal.call(workload, tokens)
        report = {"label": args.label, "users": args.users, "warmup_seconds": args.warmup,
                  "measurement_seconds": args.seconds, "think_seconds": 1,
                  "history_documents": 1000, "history_lines_per_document": 20,
                  "pool": "AsyncAdaptedQueuePool size=5 max_overflow=10 pre_ping=true",
                  "transport": "in-process ASGI; real PostgreSQL; no Oracle calls", "routes": {}}
        for name, samples in observations.items():
            values = sorted(x["ms"] for x in samples)
            report["routes"][name] = {"count": len(values), "p50_ms": round(values[(len(values)-1)//2], 1),
                "p95_ms": round(values[min(len(values)-1, int(len(values)*.95))], 1),
                "errors": sum(x["status"] != 200 for x in samples),
                "statuses": sorted({str(x["status"]) for x in samples}),
                "response_bytes": max(x["bytes"] for x in samples)}
        destination = ROOT / ".local" / "qa" / (args.label + ".json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
    finally:
        asyncio.run(db.close())
        db.engine = original
        asyncio.run(schema_action(False))
        print("Disposable benchmark schema removed", flush=True)


if __name__ == "__main__":
    main()
