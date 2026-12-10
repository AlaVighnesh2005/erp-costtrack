"""Oracle result checks are read-only and require verifiable matching identifiers."""
import asyncio
from copy import deepcopy

import httpx
import pytest

from backend.erp import OracleFusionAdapter, oracle_batch_name


def run_check(monkeypatch, handler, **overrides):
    original_client = httpx.AsyncClient
    requests = []

    def get_only(request):
        requests.append(request)
        assert request.method == "GET", "Checking a cost must never send or modify it"
        return handler(request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(**kw, transport=httpx.MockTransport(get_only)))
    adapter = OracleFusionAdapter("https://oracle.example", "test-reader", "fake-password")
    payload = {"OriginalTransactionReference": "CB-LAB-CHECK-1", "ProjectNumber": "TEST-PROJECT",
               "ExpenditureItemDate": "2026-11-18", "Quantity": 7.5, "RawCostInTransactionCurrency": 123.45, **overrides}
    before = deepcopy(payload)
    result = asyncio.run(adapter.check_cost(payload))
    assert payload == before, "Status checks cannot rewrite source cost details"
    return result, requests


def collection(rows):
    return httpx.Response(200, json={"items": rows, "hasMore": False})


def test_imported_result_is_checked_before_staging_and_preserves_long_id(monkeypatch):
    def handler(request):
        assert request.url.path.endswith("/projectCosts")
        assert request.url.params["q"] == "ProjectNumber='TEST-PROJECT' and OriginalTransactionReference='CB-LAB-CHECK-1'"
        return collection([{"ExpenditureItemId": 9007199254740993123, "RawCostInTransactionCurrency": 123.45}])

    result, requests = run_check(monkeypatch, handler)
    assert len(requests) == 1
    assert result["oracle_status"] == "imported" and result["ok"] and result["imported"]
    assert result["body"]["ExpenditureItemId"] == "9007199254740993123"
    assert result["body"]["RawCostInTransactionCurrency"] == 123.45
    assert not result["staged"] and not result["outcome_unknown"] and "check_error" not in result


@pytest.mark.parametrize("saved_key", [None, "CostBridgeOracleBatch", "ExpenditureBatch"])
def test_pending_cost_uses_persisted_or_legacy_batch_and_exact_receipt(monkeypatch, saved_key):
    saved = {saved_key: "A previously saved batch"} if saved_key else {}
    batch = "A previously saved batch" if saved_key else "CB_BATCH_CB-LAB-CHECK-1"

    def handler(request):
        if request.url.path.endswith("/projectCosts"):
            return collection([])
        assert request.url.params["q"] == f"ExpenditureBatch='{batch}' and OriginalTransactionReference='CB-LAB-CHECK-1'"
        return collection([{"UnprocessedTransactionReferenceId": 9007199254740993124, "StatusCode": "P"}])

    result, requests = run_check(monkeypatch, handler, **saved)
    assert len(requests) == 2
    assert result["oracle_status"] == "received" and result["staged"] and result["ok"]
    assert result["body"]["UnprocessedTransactionReferenceId"] == "9007199254740993124"
    assert not result["imported"] and "check_error" not in result


def test_rejected_cost_has_a_correction_message_and_is_not_resent(monkeypatch):
    def handler(request):
        return collection([]) if request.url.path.endswith("/projectCosts") else collection([
            {"UnprocessedTransactionReferenceId": "555", "StatusCode": "R",
             "Errors": [{"MessageName": "PJC_BAD_TYPE", "MessageText": "The expenditure type is inactive"}]}])

    result, requests = run_check(monkeypatch, handler)
    assert len(requests) == 2 and result["oracle_status"] == "needs_correction"
    assert not result["ok"] and not result["outcome_unknown"] and "check_error" not in result
    assert "inactive" in result["parsed_issue"]["message"]
    assert result["parsed_issue"]["action"] == "correct_in_oracle"


def test_verified_absence_remains_unconfirmed_without_claiming_failure_or_resend_safety(monkeypatch):
    result, requests = run_check(monkeypatch, lambda request: collection([]))
    assert len(requests) == 2 and result["oracle_status"] == "unconfirmed"
    assert not result["ok"] and result["outcome_unknown"] and "check_error" not in result
    assert "does not prove it is safe to resend" in result["parsed_issue"]["message"]


@pytest.mark.parametrize("identity", [None, 0, -4, True, 123.0, "not-an-id"])
def test_unverifiable_final_reference_cannot_mark_a_cost_imported(monkeypatch, identity):
    result, requests = run_check(monkeypatch, lambda request: collection([{"ExpenditureItemId": identity}]))
    assert len(requests) == 1 and result["oracle_status"] == "unconfirmed"
    assert result["check_error"] and not result["imported"]


@pytest.mark.parametrize("resource", ["projectCosts", "unprocessedProjectCosts"])
def test_multiple_matches_fail_closed(monkeypatch, resource):
    def handler(request):
        if resource == "unprocessedProjectCosts" and request.url.path.endswith("/projectCosts"):
            return collection([])
        return collection([{"ExpenditureItemId": 1}, {"ExpenditureItemId": 2}])

    result, requests = run_check(monkeypatch, handler)
    assert result["oracle_status"] == "unconfirmed" and result["check_error"]
    assert not result["imported"] and not result["staged"]


@pytest.mark.parametrize("body", [{}, {"items": {}}, {"items": [None]}, {"items": [{}]}, []])
def test_malformed_lookup_is_a_failed_check_not_verified_absence(monkeypatch, body):
    result, requests = run_check(monkeypatch, lambda request: httpx.Response(200, json=body))
    assert result["oracle_status"] == "unconfirmed" and result["check_error"]
    assert len(requests) == 1


@pytest.mark.parametrize("resource", ["projectCosts", "unprocessedProjectCosts"])
@pytest.mark.parametrize("failure", ["http", "timeout"])
def test_unavailable_lookup_never_claims_absence_or_import_success(monkeypatch, resource, failure):
    def handler(request):
        if resource == "unprocessedProjectCosts" and request.url.path.endswith("/projectCosts"):
            return collection([])
        if failure == "timeout":
            raise httpx.ReadTimeout("Injected unreachable Oracle", request=request)
        return httpx.Response(403, json={"detail": "Not authorized"})

    result, requests = run_check(monkeypatch, handler)
    assert result["oracle_status"] == "unconfirmed" and result["check_error"]
    assert result["status"] == (403 if failure == "http" else 0)
    assert not result["ok"] and not result["imported"] and result["outcome_unknown"]


@pytest.mark.parametrize("state", [None, "X"])
def test_unknown_receipt_state_is_not_reported_as_received(monkeypatch, state):
    def handler(request):
        return collection([]) if request.url.path.endswith("/projectCosts") else collection([
            {"UnprocessedTransactionReferenceId": 123, "StatusCode": state}])

    result, requests = run_check(monkeypatch, handler)
    assert result["oracle_status"] == "unconfirmed" and result["check_error"]


def test_reference_filters_escape_quotes_and_reject_returned_identity_mismatch(monkeypatch):
    def handler(request):
        assert request.url.params["q"] == "ProjectNumber='PROJECT''ONE' and OriginalTransactionReference='CB-O''NEIL'"
        return collection([{"ExpenditureItemId": 123, "ProjectNumber": "DIFFERENT-PROJECT"}])

    result, requests = run_check(monkeypatch, handler, ProjectNumber="PROJECT'ONE", OriginalTransactionReference="CB-O'NEIL")
    assert len(requests) == 1 and result["check_error"] and not result["imported"]


@pytest.mark.parametrize("resource,reference", [("projectCosts", "ExpenditureItemId"),
                                             ("unprocessedProjectCosts", "UnprocessedTransactionReferenceId")])
def test_same_reference_with_different_work_is_held(monkeypatch, resource, reference):
    def handler(request):
        if not request.url.path.endswith("/" + resource):
            return collection([])
        return collection([{reference: "9007199254740993123", "StatusCode": "P", "PersonNumber": "OTHER",
                            "TaskNumber": "2", "ExpenditureItemDate": "2026-11-20", "Quantity": 1}])

    result, _ = run_check(monkeypatch, handler, PersonNumber="1", TaskNumber="1")
    assert result["reference_conflict"] and not result["ok"] and not result.get("oracle_absent")
    assert all(field in result["parsed_issue"]["message"] for field in ("PersonNumber", "TaskNumber", "ExpenditureItemDate", "Quantity"))


def test_batch_identity_uses_one_shared_function_for_create_retry_and_check(monkeypatch):
    from backend.tests.test_oracle_adapter import base_payload
    payload = base_payload(CostBridgeOracleBatch="Original batch", ExpenditureBatch="Other batch")
    assert oracle_batch_name(payload) == "Original batch"
    assert OracleFusionAdapter._build_oracle_body(payload)["ExpenditureBatch"] == "Original batch"
    assert oracle_batch_name(base_payload()) == "CB_BATCH_CB-LAB-TEST-0001"
    adapter = OracleFusionAdapter("https://oracle.example", "test-reader", "fake-password")

    async def reconcile(body, original):
        assert body["ExpenditureBatch"] == "Original batch"
        assert body["OriginalTransactionReference"] == payload["OriginalTransactionReference"]
        return {"reconciled": True}

    monkeypatch.setattr(adapter, "_reconcile_cost", reconcile)
    assert asyncio.run(adapter.reconcile_cost(payload))["reconciled"]


@pytest.mark.parametrize("missing", ["ProjectNumber", "OriginalTransactionReference"])
def test_status_check_requires_source_scope_before_any_oracle_request(monkeypatch, missing):
    with pytest.raises(ValueError, match="required"):
        run_check(monkeypatch, lambda request: pytest.fail("Missing source scope must not issue an Oracle request"), **{missing: ""})


@pytest.mark.parametrize("identity", [0, None, True, "invalid"])
def test_retry_cannot_report_imported_when_final_reference_is_unverifiable(monkeypatch, identity):
    from backend.tests.test_oracle_adapter import base_payload
    original_client = httpx.AsyncClient
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET", "An ambiguous existing cost must not be resent"
        return collection([{"ExpenditureItemId": identity}]) if request.url.path.endswith("/projectCosts") else collection([])

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(**kw, transport=httpx.MockTransport(handler)))
    adapter = OracleFusionAdapter("https://oracle.example", "test-reader", "fake-password")
    result = asyncio.run(adapter.push_cost(base_payload()))
    assert len(requests) == 2 and not result["ok"] and not result["imported"] and result["outcome_unknown"]
