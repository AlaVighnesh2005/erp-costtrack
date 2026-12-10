"""Read-only checks of the configured queue and Oracle connection."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select, func
from backend.core import db, tables
from backend.erp import get_adapter
from backend.server import _prepare_cost_payload_for_oracle
from fastapi import HTTPException


async def main():
    try:
        print("Queue:", await db.all(select(tables.cost_transactions.c.status, func.count()).group_by(tables.cost_transactions.c.status)))
        print("Recent batches:", await db.all(select(tables.erp_batches.c.direction, tables.erp_batches.c.status, tables.erp_batches.c.count).order_by(tables.erp_batches.c.started_at.desc()).limit(4)))
        for row in await db.all(select(tables.cost_transactions).where(tables.cost_transactions.c.status.in_(["queued", "error"]))):
            source = await db.one(select(tables.transactions).where(tables.transactions.c.id == row["transaction_id"]))
            payload = row["payload"]
            print("Line:", row["ref"], row["status"], {k: payload.get(k) for k in ("ProjectNumber", "TaskNumber", "PersonNumber", "ExpenditureItemDate")}, "source_date:", source.get("date") if source else None, "issue:", str((row.get("response") or {}).get("body", ""))[:500])
            if source:
                restored = {**payload, "ProjectNumber": source["project_number"], "TaskNumber": source["task_number"], "ExpenditureItemDate": source["date"]}
                try:
                    await _prepare_cost_payload_for_oracle(restored)
                    print("Preflight: ready")
                except HTTPException as exc:
                    print("Preflight:", exc.detail)
                except ValueError as exc:
                    print("Preflight:", str(exc))
        adapter = get_adapter()
        print("Oracle connection:", await adapter.test() if adapter else "not configured")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
