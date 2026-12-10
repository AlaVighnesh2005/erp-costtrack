"""Oracle reference presentation, precision, filtering and access checks."""
from uuid import uuid4

import pytest
from sqlalchemy import insert
from backend import server
from backend.core import db, tables


def test_reference_is_text_and_never_loses_large_integer_precision():
    reference = 9007199254740993123
    original = {"ref": "CB-LAB-REFERENCE-1", "response": {"body": {"UnprocessedTransactionReferenceId": reference}}}
    result = server._erp_cost_view(original)
    assert result["oracle_unprocessed_reference"] == "9007199254740993123"
    assert "oracle_unprocessed_reference" not in original
    assert result["response"]["body"]["UnprocessedTransactionReferenceId"] == reference


@pytest.mark.parametrize("response", [None, {"body": "Oracle unavailable"}, {"body": []},
    {"body": {"ExpenditureItemId": 123}}, {"body": {"UnprocessedTransactionReferenceId": None}}])
def test_missing_reference_does_not_substitute_another_identifier(response):
    result = server._erp_cost_view({"ref": "CB-LAB-REFERENCE-1", "response": response})
    assert result["oracle_unprocessed_reference"] is None


@pytest.fixture
def reference_case(local_client):
    suffix = uuid4().hex
    batch_a, batch_b, tx_id = "batch-a-" + suffix, "batch-b-" + suffix, "tx-" + suffix
    ref_a, ref_b = "CB-REF-A-" + suffix, "CB-REF-B-" + suffix

    async def seed():
        async with db.transaction(independent=True):
            await db.execute(insert(tables.erp_batches), [
                {"id": batch_a, "direction": "push", "entity": "unprocessedProjectCosts", "count": 1, "status": "success"},
                {"id": batch_b, "direction": "push", "entity": "unprocessedProjectCosts", "count": 1, "status": "running"},
            ])
            await db.execute(insert(tables.transactions).values(id=tx_id, ref=tx_id, type="labor", date="2026-11-13",
                project_number="PRJ-1042", task_number="Civil-WBS-3", lines=[], totals={}, validation={}, approvals=[],
                status="approved", created_by_id="test-foreman", submitted_by_id="test-foreman"))
            await db.execute(insert(tables.cost_transactions), [
                {"id": ref_a, "ref": ref_a, "transaction_id": tx_id, "kind": "project_cost", "type": "labor", "amount": 480,
                 "payload": {"OriginalTransactionReference": ref_a}, "status": "sent", "batch_id": batch_a,
                 "response": {"ok": True, "status": 201, "body": {"UnprocessedTransactionReferenceId": 9007199254740993123}}},
                {"id": ref_b, "ref": ref_b, "transaction_id": tx_id, "kind": "project_cost", "type": "labor", "amount": 480,
                 "payload": {"OriginalTransactionReference": ref_b}, "status": "queued", "batch_id": batch_b, "response": None},
            ])
    local_client.portal.call(seed)
    return {"batch_a": batch_a, "batch_b": batch_b, "ref_a": ref_a, "ref_b": ref_b, "tx_id": tx_id}


def test_batch_filter_returns_exact_lines_and_reference_strings(c, reference_case):
    case = reference_case
    response = c["admin"].get("/erp/cost-transactions", params={"batch_id": case["batch_a"]})
    assert response.status_code == 200
    assert [r["ref"] for r in response.json()] == [case["ref_a"]]
    assert response.json()[0]["oracle_unprocessed_reference"] == "9007199254740993123"
    assert c["admin"].get("/erp/cost-transactions", params={"batch_id": case["batch_a"], "status": "queued"}).json() == []
    assert c["admin"].get("/erp/cost-transactions", params={"batch_id": "missing-batch"}).json() == []
    queued = c["admin"].get("/erp/cost-transactions", params={"batch_id": case["batch_b"]}).json()
    assert queued[0]["oracle_unprocessed_reference"] is None


def test_transaction_detail_includes_references_without_exposing_costs_to_foremen(c, reference_case):
    response = c["admin"].get(f"/transactions/{reference_case['tx_id']}")
    assert response.status_code == 200
    line = next(r for r in response.json()["cost_transactions"] if r["ref"] == reference_case["ref_a"])
    assert line["oracle_unprocessed_reference"] == "9007199254740993123"
    foreman = c["foreman"].get(f"/transactions/{reference_case['tx_id']}")
    assert foreman.status_code == 200 and foreman.json()["cost_transactions"] == []
    assert c["foreman"].get("/erp/cost-transactions", params={"batch_id": reference_case["batch_a"]}).status_code == 403
