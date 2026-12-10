"""A lost lease during Oracle preflight must not turn into a new cost POST."""
import asyncio

import httpx
import pytest

from backend.erp import OracleFusionAdapter, sending_for_owner
from backend.tests.test_oracle_adapter import base_payload


def test_ownership_is_rechecked_after_inventory_lookup_before_post(monkeypatch):
    original_client = httpx.AsyncClient
    requests = []
    owner = {"valid": True}
    def handler(request):
        requests.append(request.method)
        assert request.method == "GET", "An expired sender must not create an Oracle cost"
        owner["valid"] = False
        return httpx.Response(200, json={"items": [{"ItemNumber": "REAL-ITEM"}], "hasMore": False})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(**kw, transport=httpx.MockTransport(handler)))
    adapter = OracleFusionAdapter("https://oracle.example", "qa", "fake-password")
    payload = base_payload(PersonNumber=None, InventoryItemNumber="REAL-ITEM", ExpenditureOrganization="QA Org",
                           Document="Materials", DocumentEntry="Inventory", CostBridgeCheckExisting=False)
    async def exercise():
        async def guard():
            return owner["valid"]
        async with sending_for_owner(guard):
            with pytest.raises(RuntimeError, match="no longer owns"):
                await adapter.push_cost(payload)
    asyncio.run(exercise())
    assert requests == ["GET"]


def test_owner_guard_does_not_leak_to_another_request(monkeypatch):
    original_client = httpx.AsyncClient
    calls = []
    def handler(request):
        calls.append(request.method)
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": 123, "StatusCode": "P"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original_client(**kw, transport=httpx.MockTransport(handler)))
    adapter = OracleFusionAdapter("https://oracle.example", "qa", "fake-password")
    async def exercise():
        async def expired():
            return False
        async with sending_for_owner(expired):
            with pytest.raises(RuntimeError):
                await adapter.push_cost(base_payload(CostBridgeCheckExisting=False))
        result = await adapter.push_cost(base_payload(CostBridgeCheckExisting=False))
        assert result["ok"] and result["body"]["UnprocessedTransactionReferenceId"] == 123
    asyncio.run(exercise())
    assert calls == ["POST"]
