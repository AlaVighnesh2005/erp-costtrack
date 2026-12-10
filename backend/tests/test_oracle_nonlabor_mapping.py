"""Nonlabor mappings must be explicit and must preserve source transaction values."""
import copy
import pytest
from backend.nonlabor import mapped_nonlabor
from backend.erp import OracleFusionAdapter


def configuration(kind="equipment"):
    return {"nonlabor_routes": [{"business_unit_name": "Test BU", "type": kind,
        "transaction_source": "Third Party Costs", "document": "Equipment Usage" if kind == "equipment" else "Inventory",
        "document_entry": "Usage" if kind == "equipment" else "Inventory", "expenditure_type": "Verified Tenant Type",
        "expenditure_org": "Expenditure Org"}], "resource_mappings": [{"business_unit_name": "Test BU", "type": kind,
        "local_number": "DMP-031" if kind == "equipment" else "LOCAL-CEMENT", "oracle_resource": "Oracle Truck" if kind == "equipment" else "CEMENT-ORACLE",
        "organization": "Resource Org" if kind == "equipment" else "Inventory Org"}]}


def payload(kind="equipment"):
    return {"OriginalTransactionReference": "CB-TEST-1", "ProjectNumber": "SFI20001", "TaskNumber": "217",
        "BusinessUnit": "Test BU", "ExpenditureItemDate": "2019-03-30", "Quantity": 6,
        "UnitOfMeasure": "Hours" if kind == "equipment" else "BAG", "RawCostInTransactionCurrency": 510,
        "NonlaborResource" if kind == "equipment" else "InventoryItemNumber": "DMP-031" if kind == "equipment" else "LOCAL-CEMENT"}


@pytest.mark.parametrize("kind", ["equipment", "material"])
def test_verified_route_and_resource_preserve_source_values(kind):
    original = payload(kind)
    before = copy.deepcopy(original)
    mapped = mapped_nonlabor(original, configuration(kind), "Test BU", kind)
    body = OracleFusionAdapter._build_oracle_body(mapped)
    assert original == before
    for key in ["OriginalTransactionReference", "Quantity", "UnitOfMeasure", "RawCostInTransactionCurrency"]:
        assert body[key] == original[key]
    assert body["DocumentEntry"] != "Straight Time" and "PersonNumber" not in body
    assert body["ProjectStandardCostCollectionFlexfields"][0]["_EXPENDITURE_TYPE_ID_Display"] == "Verified Tenant Type"
    if kind == "equipment":
        assert body["NonlaborResource"] == "Oracle Truck"
        assert body["NonlaborResourceOrganization"] == "Resource Org"
    else:
        assert body["InventoryItemNumber"] == "CEMENT-ORACLE"
        assert body["ProjectStandardCostCollectionFlexfields"][0]["_ORGANIZATION_ID_Display"] == "Inventory Org"
    assert mapped_nonlabor(mapped, configuration(kind), "Test BU", kind) == mapped


@pytest.mark.parametrize("kind", ["equipment", "material"])
def test_missing_route_and_mapping_block_instead_of_using_labor_defaults(kind):
    with pytest.raises(ValueError, match="routing"):
        mapped_nonlabor(payload(kind), {}, "Test BU", kind)
    config = configuration(kind)
    config["resource_mappings"] = []
    with pytest.raises(ValueError, match="Map"):
        mapped_nonlabor(payload(kind), config, "Test BU", kind)
    with pytest.raises(ValueError, match="routing"):
        mapped_nonlabor(payload(kind), configuration(kind), "Another BU", kind)


def test_nonlabor_organization_is_not_guessed_from_business_unit():
    config = configuration()
    config["resource_mappings"][0]["organization"] = ""
    with pytest.raises(ValueError, match="cannot be inferred"):
        mapped_nonlabor(payload(), config, "Test BU", "equipment")


@pytest.mark.parametrize("kind", ["equipment", "material"])
def test_labor_document_entries_are_rejected_before_network_io(kind):
    config = configuration(kind)
    config["nonlabor_routes"][0]["document_entry"] = "Straight Time"
    with pytest.raises(ValueError, match="labor entry"):
        mapped_nonlabor(payload(kind), config, "Test BU", kind)
    invalid = {**payload(kind), "TransactionSource": "External Time Entry System", "Document": "Timecard",
               "DocumentEntry": "Straight Time", "ExpenditureType": "Test", "NonlaborResourceOrganization": "Org"}
    with pytest.raises(ValueError, match="labor document entry"):
        OracleFusionAdapter._build_oracle_body(invalid)
