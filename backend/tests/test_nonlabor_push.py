"""Equipment/material queue integration: Oracle is mocked; database schema is disposable."""
import httpx
import pytest
from sqlalchemy import insert, select, update
from backend import server
from backend.core import db, tables
from backend.erp import OracleFusionAdapter
from backend.tests.test_oracle_push import push_case


@pytest.mark.parametrize("kind", ["equipment", "material"])
def test_nonlabor_mapping_configuration_and_queue_reflection(c, sql, local_client, push_case, monkeypatch, kind):
    route = {"business_unit_name": "Test BU", "type": kind, "transaction_source": "Verified External Costs",
             "document": "Equipment Usage" if kind == "equipment" else "Inventory", "document_entry": "Usage" if kind == "equipment" else "Inventory",
             "expenditure_type": "Verified Equipment" if kind == "equipment" else "Verified Materials", "expenditure_org": "Charge Org"}
    assert c["foreman"].put("/erp/nonlabor/routes", route).status_code == 403
    assert c["admin"].put("/erp/nonlabor/routes", {**route, "document_entry": "Straight Time"}).status_code == 422
    assert c["admin"].put("/erp/nonlabor/routes", route).status_code == 200
    local = "DMP-031" if kind == "equipment" else "CEM-OPC53"
    mapping = {"business_unit_name": "Test BU", "type": kind, "local_number": local,
               "oracle_resource": "Verified Truck" if kind == "equipment" else "Verified Cement", "organization": "Resource Org" if kind == "equipment" else "Inventory Org"}
    assert c["admin"].put("/erp/nonlabor/resources", mapping).status_code == 200
    config = c["admin"].get("/erp/nonlabor").json()
    assert route in config["routes"] and mapping in config["resources"]
    # Setup's older master snapshot must not erase mappings saved in this editor.
    settings = c["admin"].get("/settings").json()
    settings["oracle"].pop("nonlabor_routes", None)
    settings["oracle"].pop("resource_mappings", None)
    assert c["admin"].put("/settings", settings).status_code == 200
    assert c["admin"].get("/erp/nonlabor").json() == config
    payload = {k: v for k, v in push_case["payload"].items() if k != "PersonNumber"}
    payload["NonlaborResource" if kind == "equipment" else "InventoryItemNumber"] = local
    payload["CostBridgeResourceNumber"] = local
    sql(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]).values(type=kind, payload=payload))
    sql(update(tables.transactions).where(tables.transactions.c.id == push_case["tx_id"]).values(type=kind))
    posted = []
    class Adapter:
        async def push_cost(self, data):
            assert db._connection.get() is None
            posted.append(OracleFusionAdapter._build_oracle_body(data))
            return {"ok": True, "status": 201, "staged": True, "body": {"UnprocessedTransactionReferenceId": 300000353260001}}
    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())
    response = c["admin"].post("/erp/push", {"cost_ids": [push_case["cost_id"]]})
    assert response.status_code == 202 and response.json()["count"] == 1
    row = sql(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])).mappings().one()
    assert row["status"] == "sent"
    assert row["payload"]["CostBridgeResourceNumber"] == local
    assert posted[0]["Quantity"] == 8 and posted[0]["RawCostInTransactionCurrency"] == 480
    assert posted[0]["OriginalTransactionReference"] == push_case["payload"]["OriginalTransactionReference"]
    assert posted[0]["DocumentEntry"] == route["document_entry"] and "PersonNumber" not in posted[0]
    assert posted[0]["NonlaborResource" if kind == "equipment" else "InventoryItemNumber"] == mapping["oracle_resource"]
    view = next(row for row in c["admin"].get("/erp/cost-transactions").json() if row["id"] == push_case["cost_id"])
    assert view["oracle_unprocessed_reference"] == "300000353260001"


def test_unknown_retry_reconciles_before_validation_and_does_not_retry_other_errors(c, sql, local_client, push_case, monkeypatch):
    sql(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]).values(status="error", attempts=1))
    other = dict(sql(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])).mappings().one())
    other.update(id=other["id"]+"-other", ref=other["ref"]+"-other")
    sql(insert(tables.cost_transactions).values(other))
    async def fail_validation(payload): raise AssertionError("Reconcile existing reference before validating new mapping")
    monkeypatch.setattr(server, "_prepare_cost_payload_for_oracle", fail_validation)
    seen = []
    class Adapter:
        async def reconcile_cost(self, payload):
            assert db._connection.get() is None
            seen.append(payload["OriginalTransactionReference"])
            return {"ok": True, "status": 200, "staged": True, "reconciled": True, "body": {"UnprocessedTransactionReferenceId": 42}}
        async def push_cost(self, payload): raise AssertionError("Never resend an already accepted cost")
    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())
    response = c["admin"].post("/erp/push", {"retry_errors": True, "cost_ids": [push_case["cost_id"]]})
    assert response.status_code == 202 and response.json()["count"] == 1
    assert seen == [push_case["payload"]["OriginalTransactionReference"]]
    assert sql(select(tables.cost_transactions.c.status).where(tables.cost_transactions.c.id == other["id"])).scalar_one() == "error"


def test_unavailable_reconciliation_blocks_all_posts(c, sql, local_client, push_case, monkeypatch):
    sql(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]).values(status="error", attempts=1))
    class Adapter:
        async def reconcile_cost(self, payload): raise httpx.ReadTimeout("Oracle lookup unavailable")
        async def push_cost(self, payload): raise AssertionError("A failed lookup cannot authorize another POST")
    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())
    response = c["admin"].post("/erp/push", {"retry_errors": True, "cost_ids": [push_case["cost_id"]]})
    assert response.status_code == 202
    row = sql(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])).mappings().one()
    assert row["status"] == "error" and row["response"]["outcome_unknown"]
    assert row["response"]["parsed_issue"]["code"] == "ORACLE_REFERENCE_CHECK_UNAVAILABLE"


def test_missing_nonlabor_mapping_is_a_clear_preflight_failure(c, sql, local_client, push_case, monkeypatch):
    payload = {k: v for k, v in push_case["payload"].items() if k != "PersonNumber"}
    payload["NonlaborResource"] = "UNMAPPED-LOCAL-ASSET"
    sql(update(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"]).values(type="equipment", payload=payload))
    class Adapter:
        async def push_cost(self, payload): raise AssertionError("No invalid Oracle POST")
    monkeypatch.setattr(server, "get_adapter", lambda **kw: Adapter())
    response = c["admin"].post("/erp/push", {"cost_ids": [push_case["cost_id"]]})
    assert response.status_code == 202
    row = sql(select(tables.cost_transactions).where(tables.cost_transactions.c.id == push_case["cost_id"])).mappings().one()
    assert row["status"] == "error" and row["response"]["status"] == 400
    assert "Map equipment" in row["response"]["body"]
