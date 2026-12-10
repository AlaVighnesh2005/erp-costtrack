"""CostBridge approval and Oracle delivery are separate, verifiable milestones."""
import json
from sqlalchemy import case, func, or_, select, update


def reference_text(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value).strip()
    return value if value.isascii() and value.isdigit() and value.lstrip("0") else None


def response_reference(column, field):
    reference = func.btrim(column[("body", field)].astext)
    return case((reference.op("~")(r"^0*[1-9][0-9]*$"), reference))


def cost_has_reference(cost):
    return or_(cost.c.oracle_unprocessed_reference.is_not(None), cost.c.oracle_final_reference.is_not(None),
               response_reference(cost.c.response, "UnprocessedTransactionReferenceId").is_not(None),
               response_reference(cost.c.response, "ExpenditureItemId").is_not(None))


def claimable_cost_conditions(cost, status):
    return [cost.c.status == status, cost.c.kind == "project_cost", cost.c.check_batch_id.is_(None),
            cost.c.send_started_at.is_(None), ~cost_has_reference(cost)]


def saved_references(line):
    response = line.get("response")
    body = response.get("body") if isinstance(response, dict) else None
    body = body if isinstance(body, dict) else {}
    receipt = reference_text(line.get("oracle_unprocessed_reference")) or reference_text(body.get("UnprocessedTransactionReferenceId"))
    final = reference_text(line.get("oracle_final_reference")) or reference_text(body.get("ExpenditureItemId"))
    return receipt, final


def delivery_state(line):
    if line.get("oracle_status"):
        return line["oracle_status"]
    response = line.get("response")
    response = response if isinstance(response, dict) else {}
    status = line.get("status")
    if status == "imported" or response.get("imported"):
        body = response.get("body") or {}
        final = line.get("oracle_final_reference") or (body.get("ExpenditureItemId") if isinstance(body, dict) else None)
        return "imported" if reference_text(final) else "unconfirmed"
    if status == "sent":
        return "received"
    if status in ("processing", "recorded", "sample"):
        return status
    issue = response.get("parsed_issue") or {}
    if issue.get("code") in {"ORACLE_EXISTING_COST_REJECTED", "ORACLE_COST_REJECTED"}:
        return "needs_correction"
    if status in ("queued", "error") and any(saved_references(line)):
        return "unconfirmed"
    if status == "queued":
        return status
    if response.get("outcome_unknown") or any(word in json.dumps(response.get("body", ""))
            for word in ("ReadTimeout", "WriteTimeout", "interrupted", "result is unknown")):
        return "unconfirmed"
    return "needs_attention"


def result_updates(response, checked_at=None):
    """Only a verified final-cost identifier can establish import completion."""
    body = response.get("body") or {}
    body = body if isinstance(body, dict) else {}
    final = reference_text(body.get("ExpenditureItemId"))
    receipt = reference_text(body.get("UnprocessedTransactionReferenceId"))
    values = {"status": "error", "oracle_status": "needs_attention"}
    if response.get("ok") and response.get("imported") and final:
        values.update(status="imported", oracle_status="imported", oracle_final_reference=final)
    elif response.get("ok") and not response.get("imported") and receipt and not response.get("outcome_unknown"):
        values.update(status="sent", oracle_status="received")
    elif response.get("oracle_status") == "needs_correction" or (response.get("parsed_issue") or {}).get("code") in {
            "ORACLE_EXISTING_COST_REJECTED", "ORACLE_COST_REJECTED"}:
        values["oracle_status"] = "needs_correction"
    elif response.get("outcome_unknown") or response.get("imported") or response.get("ok"):
        values["oracle_status"] = "unconfirmed"
    if receipt:
        values["oracle_unprocessed_reference"] = receipt
    if checked_at:
        values.update(oracle_last_checked_at=checked_at, oracle_check_error=None)
    return values


async def mark_imported_transaction(transaction_id, *, database, tables, now):
    """Do not call a partly imported timesheet complete, or count local returns as costs."""
    costs = await database.all(select(tables.cost_transactions.c.status).where(
        tables.cost_transactions.c.transaction_id == transaction_id,
        tables.cost_transactions.c.kind == "project_cost"))
    if costs and all(row["status"] == "imported" for row in costs):
        await database.execute(update(tables.transactions).where(
            tables.transactions.c.id == transaction_id, tables.transactions.c.status == "approved"
        ).values(status="posted", posted_at=now))


async def attach_delivery(rows, *, database, tables):
    """One scoped query for a page of entries; never expose cost amounts in this summary."""
    if not rows:
        return rows
    costs = await database.all(select(tables.cost_transactions.c.transaction_id,
        tables.cost_transactions.c.kind, tables.cost_transactions.c.status,
        tables.cost_transactions.c.oracle_status, tables.cost_transactions.c.oracle_final_reference,
        tables.cost_transactions.c.oracle_last_checked_at, tables.cost_transactions.c.oracle_check_error,
        tables.cost_transactions.c.response).where(
            tables.cost_transactions.c.transaction_id.in_([row["id"] for row in rows])))
    groups = {}
    for cost in costs:
        groups.setdefault(cost["transaction_id"], []).append(cost)
    for row in rows:
        lines = groups.get(row["id"], [])
        project_costs = [line for line in lines if line["kind"] == "project_cost"]
        states = {delivery_state(line) for line in project_costs}
        if states == {"imported"}:
            state = "imported"
        else:
            state = next((value for value in ("processing", "needs_correction", "unconfirmed", "needs_attention", "queued", "received")
                          if value in states), "recorded" if lines else "none")
        checked = [line["oracle_last_checked_at"] for line in project_costs if line.get("oracle_last_checked_at")]
        row.update(oracle_status=state,
                   oracle_last_checked_at=min(checked) if checked and len(checked) == len(project_costs) else None,
                   oracle_final_reference=project_costs[0].get("oracle_final_reference") if len(project_costs) == 1 else None,
                   oracle_progress={
                       "total": len(project_costs),
                       "received": sum(delivery_state(line) in ("received", "imported") for line in project_costs),
                       "imported": sum(delivery_state(line) == "imported" for line in project_costs),
                   },
                   oracle_check_warning=any(line.get("oracle_check_error") for line in project_costs))
    return rows
