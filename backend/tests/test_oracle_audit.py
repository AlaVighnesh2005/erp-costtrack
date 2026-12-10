"""Audit scripts are GET-only, import-safe, and do not turn unknowns into absence."""
import asyncio
import importlib
import json

import httpx
import pytest
from scripts.investigate_oracle import classify_response, probe, run_audit


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_unavailable_lookup_never_proves_missing_oracle_setup(status):
    result = classify_response(httpx.Response(status, json={"items": []}))
    assert result["state"] == "unknown" and result["http_status"] == status


def test_empty_visible_data_does_not_diagnose_privileges_or_global_absence():
    result = classify_response(httpx.Response(200, json={"items": [], "hasMore": False}))
    assert result["state"] == "not_found_in_visible_scope"
    assert "does not prove global absence" in result["reason"]


@pytest.mark.parametrize("response", [httpx.Response(200, text="Sign in"),
    httpx.Response(200, json={}), httpx.Response(200, json=[]),
    httpx.Response(200, json={"items": [], "hasMore": True})])
def test_malformed_or_incomplete_collection_is_unknown(response):
    assert classify_response(response)["state"] == "unknown"


def test_timeout_stays_unknown():
    async def check():
        def handler(request): raise httpx.ReadTimeout("Unconfirmed Oracle result", request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await probe(client, "https://oracle.example", "staging", "unprocessedProjectCosts", {})
    result = asyncio.run(check())
    assert result["state"] == "unknown" and result["http_status"] is None
    assert "ReadTimeout" in result["reason"]


def test_found_evidence_preserves_large_ids_and_omits_unrelated_fields():
    result = classify_response(httpx.Response(200, json={"items": [{
        "UnprocessedTransactionReferenceId": 9007199254740993123, "OriginalTransactionReference": "CB-1",
        "PersonName": "Do not export unrelated person data", "password": "Never export secrets"}]}))
    assert result["state"] == "found"
    assert result["items"] == [{"UnprocessedTransactionReferenceId": 9007199254740993123, "OriginalTransactionReference": "CB-1"}]


def test_full_audit_uses_only_get_and_correct_expenditure_type_metadata():
    seen = []
    async def check():
        def handler(request):
            assert request.method == "GET"
            seen.append(request)
            return httpx.Response(404) if request.url.path.endswith("/nonlaborResourcesLOV") else httpx.Response(200, json={"items": [], "hasMore": False})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_audit(client, "https://oracle.example", "CB-O'HARE", "SFI20001", ["LOCAL'CEMENT"])
    report = asyncio.run(check())
    assert report["read_only"] and len(seen) == 9
    assert next(x for x in report["evidence"] if x["name"] == "nonlabor_lookup_availability")["state"] == "unknown"
    staging = next(r for r in seen if r.url.path.endswith("/unprocessedProjectCosts"))
    assert "OriginalTransactionReference='CB-O''HARE'" in staging.url.params["q"]
    types = [r for r in seen if r.url.path.endswith("/expenditureTypesLOV")]
    assert len(types) == 2 and all(r.url.params["expand"] == "ExpenditureTypeClassesLOV" for r in types)


def test_query_script_import_does_not_start_network(monkeypatch):
    def fail(*args, **kwargs): raise AssertionError("Importing a diagnostic must not contact Oracle")
    monkeypatch.setattr(httpx, "Client", fail)
    monkeypatch.setattr(httpx, "AsyncClient", fail)
    importlib.reload(importlib.import_module("scripts.test_oracle_query"))


def test_rejected_credentials_stop_after_one_read_instead_of_repeated_failed_logins():
    seen = []
    async def check():
        def handler(request):
            seen.append(request)
            return httpx.Response(401)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_audit(client, "https://oracle.example", "CB-EQP-1", "SFI20001", ["CEMENT"])
    result = asyncio.run(check())
    assert len(seen) == 1 and result["evidence"][0]["state"] == "unknown"
