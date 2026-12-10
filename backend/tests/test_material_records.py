"""Returned stock is recorded even when there is no project consumption."""
import asyncio
from copy import deepcopy
from datetime import date

import pytest

from backend import engine


@pytest.mark.parametrize("issued,returned,wasted,consumed,cost,kinds", [
    (6, 6, 0, 0, 0, ["return_to_store"]),
    (10, 2, 1, 8, 80, ["project_cost", "return_to_store"]),
    (10, 0, 2, 10, 100, ["project_cost", "return_to_store"]),
    (10, 0, 0, 10, 100, ["project_cost"]),
])
def test_material_return_records_are_independent_of_positive_consumption(
        monkeypatch, issued, returned, wasted, consumed, cost, kinds):
    class MemoryDatabase:
        async def all(self, query):
            return [{"number": "CEMENT", "description": "Cement", "uom": "BAG", "unit_cost": 10}] if query.get_final_froms()[0].name == "items" else []

        async def one(self, query):
            return None

    monkeypatch.setattr(engine, "db", MemoryDatabase())
    tx = {"type": "material", "ref": "MAT-RETURN", "project_number": "PROJECT", "task_number": "1",
          "date": "2026-11-18", "lines": [{"item_number": "CEMENT", "qty_issued": issued,
          "qty_returned": returned, "qty_wasted": wasted, "reason_code": "DAMAGED" if wasted else ""}]}

    async def build():
        await engine.price(tx)
        return await engine.build_cost_transactions(tx, deepcopy(engine.DEFAULT_SETTINGS))

    records = asyncio.run(build())
    line = tx["lines"][0]
    assert line["qty_consumed"] == consumed and line["cost"] == cost
    assert line["qty_issued"] == issued and line["qty_returned"] == returned
    assert line["wastage_cost"] == wasted * 10
    assert tx["totals"]["cost"] == cost, "Wastage is included in consumption, not charged twice"
    assert [row["kind"] for row in records] == kinds
    costs = [row for row in records if row["kind"] == "project_cost"]
    assert all(row["payload"]["Quantity"] == consumed > 0 and row["amount"] == cost for row in costs)
    movements = [row for row in records if row["kind"] == "return_to_store"]
    if movements:
        assert movements[0]["amount"] == returned * 10
        assert movements[0]["payload"]["ReturnedQuantity"] == returned
        assert movements[0]["payload"]["WastedQuantity"] == wasted


def test_full_material_return_survives_approval_without_an_oracle_queue_cost(c):
    response = c["store_manager"].post("/transactions", {
        "type": "material", "project_number": "PRJ-1042", "task_number": "Struct-WBS-2",
        "date": date.today().isoformat(), "action": "submit", "mode": "manual",
        "lines": [{"item_number": "RMC-M30", "qty_issued": 6, "qty_returned": 6, "qty_wasted": 0}],
    })
    assert response.status_code == 200, response.text
    entry = response.json()
    assert entry["totals"]["cost"] == 0 and entry["lines"][0]["qty_consumed"] == 0
    assert entry["status"] == "pending_step1"
    for role, expected in [("project_manager", "pending_step2"), ("cost_controller", "approved")]:
        approval = c[role].post(f"/transactions/{entry['id']}/approve", {"comment": "All material returned unused"})
        assert approval.status_code == 200, approval.text
        assert approval.json()["status"] == expected

    detail = c["store_manager"].get(f"/transactions/{entry['id']}")
    assert detail.status_code == 200, detail.text
    saved = detail.json()
    assert saved["lines"][0]["qty_issued"] == saved["lines"][0]["qty_returned"] == 6
    assert len(saved["cost_transactions"]) == 1
    movement = saved["cost_transactions"][0]
    assert movement["kind"] == "return_to_store" and movement["status"] == "recorded"
    assert movement["payload"]["ReturnedQuantity"] == 6
    assert movement["attempts"] == 0, "A return record is local, not a new Oracle project cost"


@pytest.mark.parametrize("price,returned,blocked", [(None, 0, True), (0, 0, False), (None, 6, False)])
def test_missing_material_rate_blocks_only_positive_consumption(monkeypatch, price, returned, blocked):
    class MemoryDatabase:
        async def all(self, query):
            return []

    monkeypatch.setattr(engine, "db", MemoryDatabase())
    tx = {"type": "material", "date": "2026-11-18", "lines": [{"item_number": "CEMENT", "qty_issued": 6,
          "qty_returned": returned, "qty_wasted": 0}]}
    asyncio.run(engine.price(tx, item_costs={"CEMENT": {"number": "CEMENT", "uom": "BAG", "unit_cost": price}}))
    assert tx["lines"][0]["unit_cost_missing"] is (price is None)
    assert bool(engine.missing_rate_errors(tx, "app")) is blocked
