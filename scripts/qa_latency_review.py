"""Measure local ASGI requests with real PostgreSQL in a disposable schema.

No Oracle calls, production-table writes or credentials in output. Run before and
after a change with the same options; timings include authentication/DB checkout,
but exclude browser rendering, local TCP and the real Oracle network.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--startup", choices=("legacy", "combined", "combined-full"),
        help="Measure the old sequential /me + /master startup or combined /bootstrap")
    args = parser.parse_args()
    if not args.label.replace("-", "").isalnum() or not 1 <= args.samples <= 20:
        parser.error("Use an alphanumeric/hyphen label and 1–20 samples")
    os.environ["ORACLE_FUSION_BASE"] = "http://127.0.0.1:9"
    from backend.core import db, tables, create_session, ENV
    from backend import server
    from fastapi.testclient import TestClient
    from sqlalchemy import Text, cast, event, func, insert, literal, select, text
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlalchemy.schema import CreateSchema, DropSchema

    schema = "costbridge_latency_" + uuid4().hex
    original = db.engine
    admin_engine = create_async_engine(original.url, poolclass=NullPool)

    async def schema_action(create):
        async with admin_engine.begin() as connection:
            if not create:
                # A failed TestClient startup can leave its pool on a closed loop.
                # Release only this UUID-named test schema's connections before DDL.
                await connection.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid <> pg_backend_pid() AND query LIKE :scope").bindparams(scope="%" + schema + "%"))
            await connection.execute(CreateSchema(schema) if create else DropSchema(schema, cascade=True))
        await admin_engine.dispose()

    asyncio.run(schema_action(True))
    db.engine = create_async_engine(original.url, pool_pre_ping=True, connect_args={"command_timeout": 60},
        execution_options={"schema_translate_map": {None: schema}})
    server.get_adapter = lambda **kwargs: None  # This standalone process only.
    counts = []

    def counted(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            counts.append(statement)

    async def prepare():
        async with db.transaction():
            await db.execute(insert(tables.users).values(user_id="qa-latency", name="QA latency",
                role="admin", env=ENV))
            token = (await create_session("qa-latency", "qa.offline", "offline-fixture", None, "QA latency"))[1]
            await db.insert_many(tables.items, [{"id": "latency-item-" + str(i), "number": "LATENCY-" + str(i),
                "description": "Synthetic latency fixture item " + str(i), "uom": "EA", "unit_cost": 9.5}
                for i in range(1000)])
            series = func.generate_series(1, 5000).table_valued("value").render_derived()
            identity = literal("latency-history-") + cast(series.c.value, Text)
            await db.execute(insert(tables.transactions).from_select(
                ["id", "ref", "type", "project_number", "task_number", "date", "lines", "totals", "validation", "approvals", "status"],
                select(identity, identity, literal("labor"), literal("PRJ-1042"), literal("Civil-WBS-3"),
                    literal("2026-11-01"), literal([], JSONB), literal({"qty": 1, "cost": 2}, JSONB),
                    literal({}, JSONB), literal([], JSONB), literal("approved"))))
        return token

    report = {"label": args.label, "samples_per_route": args.samples,
        "transport": "In-process ASGI; real PostgreSQL; isolated schema; Oracle disabled",
        "pool": "AsyncAdaptedQueuePool; pre_ping=true",
        "extra_history_entries": 5000, "extra_master_items": 1000,
        "server_sha256": hashlib.sha256((ROOT / "backend/server.py").read_bytes()).hexdigest(),
        "startup_mode": args.startup, "routes": {}}
    try:
        print("Source loaded; starting disposable API", flush=True)
        with TestClient(server.app, raise_server_exceptions=False) as client:
            print("Disposable API ready; creating benchmark fixtures", flush=True)
            token = client.portal.call(prepare)
            headers = {"Authorization": "Bearer " + token, "Accept-Encoding": "gzip"}
            event.listen(db.engine.sync_engine, "before_cursor_execute", counted)
            try:
                routes = [("dashboard", ("/api/dashboard",)), ("master", ("/api/master",))]
                if args.startup:
                    paths = ("/api/me", "/api/master") if args.startup == "legacy" else (
                        "/api/bootstrap?entry_only=true" if args.startup == "combined" else "/api/bootstrap",)
                    routes = [("startup", paths)]
                for name, paths in routes:
                    print("Measuring " + name, flush=True)
                    for path in paths:
                        warmup = client.get(path, headers=headers)
                        if warmup.status_code != 200:
                            raise RuntimeError(f"{name} warmup failed with HTTP {warmup.status_code}")
                    samples = []
                    for _ in range(args.samples):
                        counts.clear()
                        started = time.perf_counter()
                        responses = [client.get(path, headers=headers) for path in paths]
                        samples.append({"ms": round((time.perf_counter() - started) * 1000, 1),
                            "status": next((response.status_code for response in responses if response.status_code != 200), 200),
                            "http_requests": len(responses), "selects": len(counts),
                            "encoding": responses[-1].headers.get("content-encoding"),
                            "wire_body_bytes": sum(int(response.headers.get("content-length", len(response.content))) for response in responses),
                            "decoded_bytes": sum(len(response.content) for response in responses)})
                    report["routes"][name] = {"samples": samples,
                        "median_ms": statistics.median(sample["ms"] for sample in samples),
                        "errors": sum(sample["status"] != 200 for sample in samples)}
            finally:
                event.remove(db.engine.sync_engine, "before_cursor_execute", counted)
                client.portal.call(db.close)
        destination = ROOT / ".local" / "qa" / (args.label + ".json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
        return int(any(route["errors"] for route in report["routes"].values()))
    finally:
        db.engine = original
        asyncio.run(schema_action(False))
        print("Disposable latency schema removed", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
