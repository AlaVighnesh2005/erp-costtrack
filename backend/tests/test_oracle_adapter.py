"""Offline regression tests for Oracle Fusion project-cost integration rules."""

import asyncio
import os
import sys

repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

import pytest
import httpx

from backend.erp import OracleFusionAdapter, _oracle_bool


def make_adapter() -> OracleFusionAdapter:
    return OracleFusionAdapter("https://oracle.example", "api-user", "not-a-real-password")


def base_payload(**overrides):
    payload = {
        "OriginalTransactionReference": "CB-LAB-TEST-0001",
        "ProjectNumber": "SFI20001",
        "TaskNumber": "217",
        "ExpenditureItemDate": "2026-11-10",
        "BusinessUnit": "Supremo US Business Unit",
        "TransactionSource": "External Time Entry System",
        "Document": "Timecard",
        "DocumentEntry": "Straight Time",
        "ExpenditureType": "Regular Labor",
        "UnitOfMeasure": "Hours",
        "PersonNumber": "5189",
        "Quantity": 8,
        "TransactionCurrency": "USD",
    }
    payload.update(overrides)
    return payload


def test_oracle_body_preserves_project_task_person_and_expenditure_date():
    body = OracleFusionAdapter._build_oracle_body(base_payload())
    flex = body["ProjectStandardCostCollectionFlexfields"][0]

    assert flex["_PROJECT_ID_Display"] == "SFI20001"
    assert flex["_TASK_ID_Display"] == "217"
    assert flex["_EXPENDITURE_ITEM_DATE"] == "2026-11-10"
    assert body["PersonNumber"] == "5189"
    assert body["Quantity"] == 8.0
    assert "_ORGANIZATION_ID_Display" not in flex


def test_oracle_body_does_not_silently_replace_values():
    body = OracleFusionAdapter._build_oracle_body(
        base_payload(ProjectNumber="PIN10004", TaskNumber="LEAF-09", ExpenditureItemDate="2026-11-11", PersonNumber="5785")
    )
    flex = body["ProjectStandardCostCollectionFlexfields"][0]
    assert flex["_PROJECT_ID_Display"] == "PIN10004"
    assert flex["_TASK_ID_Display"] == "LEAF-09"
    assert flex["_EXPENDITURE_ITEM_DATE"] == "2026-11-11"
    assert body["PersonNumber"] == "5785"


@pytest.mark.parametrize("person_number", [None, "", "E-10021", "EMP-001", "DUMMY-49"])
def test_labor_cost_requires_real_hcm_person_number(person_number):
    with pytest.raises(ValueError):
        OracleFusionAdapter._build_oracle_body(base_payload(PersonNumber=person_number))


def test_sponsored_cost_requires_award_and_funding_source_together():
    with pytest.raises(ValueError, match="Both AwardNumber and FundingSource"):
        OracleFusionAdapter._build_oracle_body(base_payload(AwardNumber="AWD-1"))
    with pytest.raises(ValueError, match="Both AwardNumber and FundingSource"):
        OracleFusionAdapter._build_oracle_body(base_payload(FundingSource="FUND-1"))


def test_sponsored_cost_maps_award_and_funding_source_to_flexfields():
    body = OracleFusionAdapter._build_oracle_body(
        base_payload(AwardNumber="AWD-900", FundingSource="CAPITAL-FUND-01")
    )
    flex = body["ProjectStandardCostCollectionFlexfields"][0]
    assert flex["_CONTRACT_ID_Display"] == "AWD-900"
    assert flex["_RESERVED_ATTRIBUTE1_Display"] == "CAPITAL-FUND-01"


@pytest.mark.parametrize("quantity", [None, 0, -1, "not-a-number"])
def test_cost_quantity_must_be_positive(quantity):
    with pytest.raises(ValueError, match="quantity must be greater than zero"):
        OracleFusionAdapter._build_oracle_body(base_payload(Quantity=quantity))


def test_equipment_requires_expenditure_organization():
    payload = base_payload(PersonNumber=None, NonlaborResource="CRANE-01")
    with pytest.raises(ValueError, match="NonlaborResourceOrganization"):
        OracleFusionAdapter._build_oracle_body(payload)


def test_equipment_uses_explicit_resource_and_organization_without_person_fallback():
    body = OracleFusionAdapter._build_oracle_body(
        base_payload(PersonNumber=None, NonlaborResource="CRANE-01", NonlaborResourceOrganization="MFG-EAST",
                     Document="Equipment Usage", DocumentEntry="Usage", ExpenditureOrganization="MFG-EAST")
    )
    assert body["NonlaborResource"] == "CRANE-01"
    assert body["NonlaborResourceOrganization"] == "MFG-EAST"
    assert "PersonNumber" not in body


def test_oracle_boolean_values_are_normalized():
    assert _oracle_bool("Y") is True
    assert _oracle_bool("N") is False
    assert _oracle_bool(True) is True
    assert _oracle_bool("unknown") is None


def test_project_team_sync_resolves_person_id_to_hcm_person_number():
    adapter = make_adapter()

    async def fake_get_all(service, resource, params=None, cap=5000, *, page_size=200, prefetch_second=False):
        if service == "fscmRestApi" and resource == "projects":
            return [{
                "ProjectId": 180691627,
                "ProjectNumber": "SFI20001",
                "ProjectName": "FIT3000",
                "ProjectStatus": "Active",
                "BusinessUnitName": "Supremo US Business Unit",
                "SponsoredFlag": "N",
            }]
        if service == "hcmRestApi" and resource == "workers":
            return [
                {"PersonId": 501, "PersonNumber": "5189", "names": [{"DisplayName": "Fiona Young"}]},
                {"PersonId": 502, "PersonNumber": "5203", "names": [{"DisplayName": "Marisol Kris"}]},
            ]
        if resource.endswith("/child/ProjectTeamMembers"):
            return [
                {"TeamMemberId": 9001, "PersonId": 501, "PersonName": "Fiona Young", "ProjectRole": "Project Manager",
                 "StartDate": "2026-01-01", "FinishDate": "2026-12-31", "TrackTimeFlag": "Y"},
                {"TeamMemberId": 9002, "PersonId": 502, "PersonName": "Marisol Kris", "ProjectRole": "Team Member",
                 "StartDate": "2026-02-01", "FinishDate": None, "TrackTimeFlag": "N"},
            ]
        raise AssertionError(f"Unexpected Oracle request: {service} {resource}")

    adapter._get_all = fake_get_all
    rows = asyncio.run(adapter.pull("project_team_members"))

    assert [row["employee_number"] for row in rows] == ["5189", "5203"]
    assert [row["person_id"] for row in rows] == [501, 502]
    assert [row["team_member_id"] for row in rows] == [9001, 9002]
    assert rows[0]["track_time"] is True
    assert rows[1]["track_time"] is False


def test_project_team_sync_fails_closed_when_person_id_is_not_in_hcm():
    adapter = make_adapter()

    async def fake_get_all(service, resource, params=None, cap=5000, *, page_size=200, prefetch_second=False):
        if service == "fscmRestApi" and resource == "projects":
            return [{"ProjectId": 7, "ProjectNumber": "PROJECT-7", "ProjectStatus": "Active"}]
        if service == "hcmRestApi" and resource == "workers":
            return [{"PersonId": 99, "PersonNumber": "5999", "names": []}]
        if resource.endswith("/child/ProjectTeamMembers"):
            return [{"TeamMemberId": 1, "PersonId": 12345, "PersonName": "Unknown Worker"}]
        raise AssertionError(f"Unexpected Oracle request: {service} {resource}")

    adapter._get_all = fake_get_all
    with pytest.raises(RuntimeError, match="missing from the HCM worker sync"):
        asyncio.run(adapter.pull("project_team_members"))


def mock_cost_http(monkeypatch, adapter, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(
        **kwargs, transport=httpx.MockTransport(handler)))


def test_push_sends_original_labor_details_and_amount(monkeypatch):
    adapter = make_adapter()
    posts = []

    def handler(request):
        if request.method == "GET":
            assert "fields" not in request.url.params, "Tenant-specific fields lists can make reference checks fail with HTTP 400"
            return httpx.Response(200, json={"items": [], "hasMore": False})
        import json
        posts.append(json.loads(request.content))
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": 123, "StatusCode": "P"})

    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload(RawCostInTransactionCurrency=480)))
    assert result["ok"] and result["staged"]
    assert len(posts) == 1
    assert posts[0]["PersonNumber"] == "5189"
    assert posts[0]["Quantity"] == 8
    assert posts[0]["RawCostInTransactionCurrency"] == 480
    assert posts[0]["ProjectStandardCostCollectionFlexfields"][0]["_EXPENDITURE_ITEM_DATE"] == "2026-11-10"


@pytest.mark.parametrize("status,ok", [("P", True), ("R", False), ("X", False)])
def test_push_reconciles_existing_staging_reference_without_post(monkeypatch, status, ok):
    adapter = make_adapter()

    def handler(request):
        assert request.method == "GET", "An existing reference must never be posted twice"
        assert "ExpenditureBatch=" in request.url.params["q"]
        return httpx.Response(200, json={"items": [{"UnprocessedTransactionReferenceId": 123, "StatusCode": status}], "hasMore": False})

    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload()))
    assert result["reconciled"] and result["ok"] is ok
    if status == "R":
        assert result["parsed_issue"]["code"] == "ORACLE_EXISTING_COST_REJECTED"
    if status == "X":
        assert result["outcome_unknown"] and not result["staged"]


def test_reconciliation_with_no_oracle_identifier_cannot_claim_staged(monkeypatch):
    adapter = make_adapter()
    def handler(request):
        assert request.method == "GET", "An ambiguous existing row must not be posted again"
        return httpx.Response(200, json={"items": [{"StatusCode": "P"}], "hasMore": False})
    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload()))
    assert not result["ok"] and not result["staged"] and result["outcome_unknown"]


def test_push_does_not_duplicate_already_imported_cost(monkeypatch):
    adapter = make_adapter()

    def handler(request):
        assert request.method == "GET"
        rows = [{"ExpenditureItemId": 987}] if request.url.path.endswith("/projectCosts") else []
        return httpx.Response(200, json={"items": rows, "hasMore": False})

    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload()))
    assert result["ok"] and result["imported"] and result["reconciled"]


def test_read_timeout_does_not_blindly_repeat_post(monkeypatch):
    adapter = make_adapter()
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"items": [], "hasMore": False})
        posts.append(request)
        raise httpx.ReadTimeout("Response lost after send", request=request)

    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload()))
    assert not result["ok"] and result["status"] == 0
    assert len(posts) == 1
    assert result["parsed_issue"]["action"] == "reconcile"
    assert result["outcome_unknown"] and result["parsed_issue"]["code"] == "ORACLE_RESULT_UNKNOWN"


def test_lookup_failure_blocks_post(monkeypatch):
    adapter = make_adapter()

    def handler(request):
        assert request.method == "GET"
        return httpx.Response(403, json={"detail": "Missing Oracle read privilege"})

    mock_cost_http(monkeypatch, adapter, handler)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(adapter.push_cost(base_payload()))


def test_first_attempt_posts_without_slow_collection_lookup(monkeypatch):
    adapter = make_adapter()
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": 123})

    mock_cost_http(monkeypatch, adapter, handler)
    result = asyncio.run(adapter.push_cost(base_payload(CostBridgeCheckExisting=False)))
    assert result["ok"] and len(requests) == 1


@pytest.mark.parametrize("body,expected,unknown", [
    ({"UnprocessedTransactionReferenceId": 123, "StatusCode": "P"}, True, False),
    ({"UnprocessedTransactionReferenceId": 123, "StatusCode": "R"}, False, False),
    ({"UnprocessedTransactionReferenceId": 123, "StatusCode": "unexpected"}, False, True),
    ({"StatusCode": "P"}, False, True),
    ({}, False, True),
])
def test_http_201_alone_does_not_prove_oracle_staging(monkeypatch, body, expected, unknown):
    adapter = make_adapter()
    mock_cost_http(monkeypatch, adapter, lambda request: httpx.Response(201, json=body))
    result = asyncio.run(adapter.push_cost(base_payload(CostBridgeCheckExisting=False)))
    assert result["ok"] is expected and result["staged"] is expected
    assert result["outcome_unknown"] is unknown
    if not expected:
        assert result["parsed_issue"]["action"] == "reconcile"


def test_html_success_response_is_unconfirmed(monkeypatch):
    adapter = make_adapter()
    mock_cost_http(monkeypatch, adapter, lambda request: httpx.Response(200, text="<html>Sign in</html>"))
    result = asyncio.run(adapter.push_cost(base_payload(CostBridgeCheckExisting=False)))
    assert not result["ok"] and result["outcome_unknown"]


def test_old_invalid_nonlabor_body_can_be_reconciled_before_new_mapping_validation(monkeypatch):
    adapter = make_adapter()
    def handler(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"items": [{"UnprocessedTransactionReferenceId": 998, "StatusCode": "P"}], "hasMore": False})
    mock_cost_http(monkeypatch, adapter, handler)
    old = base_payload(PersonNumber=None, NonlaborResource="DMP-031")
    result = asyncio.run(adapter.push_cost(old))
    assert result["ok"] and result["reconciled"] and result["body"]["UnprocessedTransactionReferenceId"] == 998


@pytest.mark.parametrize("exists", [True, False])
def test_material_item_is_verified_before_cost_post(monkeypatch, exists):
    adapter = make_adapter()
    posts = []
    def handler(request):
        if request.method == "GET":
            assert request.url.path.endswith("/itemsV2")
            return httpx.Response(200, json={"items": [{"ItemNumber": "CEMENT-1"}] if exists else [], "hasMore": False})
        posts.append(request)
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId": 999})
    mock_cost_http(monkeypatch, adapter, handler)
    payload = base_payload(PersonNumber=None, InventoryItemNumber="CEMENT-1", Document="Inventory", DocumentEntry="Inventory",
                           ExpenditureOrganization="Inventory Org", CostBridgeCheckExisting=False)
    if exists:
        assert asyncio.run(adapter.push_cost(payload))["ok"] and len(posts) == 1
    else:
        with pytest.raises(ValueError, match="not found"):
            asyncio.run(adapter.push_cost(payload))
        assert not posts


def test_material_catalog_with_multiple_organizations_is_fully_read_before_post(monkeypatch):
    adapter = make_adapter()
    offsets, posts = [], []
    def handler(request):
        if request.method == "GET":
            offset = int(request.url.params["offset"])
            offsets.append(offset)
            return httpx.Response(200, json={"items": [{"ItemNumber":"CEMENT-1", "OrganizationCode":str(offset)}] * (2 if offset == 0 else 1),
                "hasMore": offset == 0})
        posts.append(request)
        return httpx.Response(201, json={"UnprocessedTransactionReferenceId":999, "StatusCode":"P"})
    mock_cost_http(monkeypatch, adapter, handler)
    payload = base_payload(PersonNumber=None, InventoryItemNumber="CEMENT-1", Document="Inventory", DocumentEntry="Inventory",
        ExpenditureOrganization="Inventory Org", CostBridgeCheckExisting=False)
    assert asyncio.run(adapter.push_cost(payload))["ok"]
    assert offsets == [0, 2] and len(posts) == 1
