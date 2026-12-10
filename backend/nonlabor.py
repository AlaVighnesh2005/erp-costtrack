"""Explicit Oracle nonlabor mappings. Never invent resources or reuse labor routing."""

KINDS = {"equipment", "material"}
LABOR_ENTRIES = {"straight time", "overtime", "labor"}


def cost_route(oracle: dict, business_unit: str, kind: str) -> dict | None:
    return next((row for row in oracle.get("nonlabor_routes", [])
                 if row.get("business_unit_name") == business_unit and row.get("type") == kind), None)


def mapped_nonlabor(payload: dict, oracle: dict, business_unit: str, kind: str) -> dict:
    """Map a stable local identifier to the approved Oracle resource and route."""
    route = cost_route(oracle, business_unit, kind)
    if not route or any(not str(route.get(key) or "").strip() for key in
                        ("transaction_source", "document", "document_entry", "expenditure_type", "expenditure_org")):
        raise ValueError(f"Configure {kind} routing for {business_unit} in ERP Integration → Equipment / Material routing before pushing.")
    if str(route["document_entry"]).strip().casefold() in LABOR_ENTRIES:
        raise ValueError(f"{kind.title()} costs require their own Oracle document entry; {route['document_entry']} is a labor entry.")
    local = str(payload.get("CostBridgeResourceNumber") or payload.get("NonlaborResource")
                or payload.get("InventoryItemNumber") or "").strip()
    mapping = next((row for row in oracle.get("resource_mappings", [])
                    if row.get("business_unit_name") == business_unit and row.get("type") == kind
                    and row.get("local_number") == local), None)
    if not mapping or not str(mapping.get("oracle_resource") or "").strip():
        raise ValueError(f"Map {kind} {local} to its Oracle {'Nonlabor Resource' if kind == 'equipment' else 'Inventory Item'} in ERP Integration → Resource mappings. Local/demo identifiers are not Oracle master data.")
    if kind == "equipment" and not str(mapping.get("organization") or "").strip():
        raise ValueError(f"Configure the Oracle Nonlabor Resource Organization for {local}; it cannot be inferred from the Business Unit.")
    out = {**payload, "CostBridgeResourceNumber": local,
           "TransactionSource": route["transaction_source"].strip(), "Document": route["document"].strip(),
           "DocumentEntry": route["document_entry"].strip(), "ExpenditureType": route["expenditure_type"].strip(),
           "ExpenditureOrganization": route["expenditure_org"].strip()}
    if kind == "equipment":
        out["ExpenditureType"] = payload.get("CostBridgeHourExpenditureType") or out["ExpenditureType"]
        out["NonlaborResource"] = mapping["oracle_resource"].strip()
        out["NonlaborResourceOrganization"] = mapping["organization"].strip()
    else:
        out["InventoryItemNumber"] = mapping["oracle_resource"].strip()
        # Inventory expenditure organization is the item's configured inventory organization.
        if mapping.get("organization"):
            out["ExpenditureOrganization"] = mapping["organization"].strip()
    return out
