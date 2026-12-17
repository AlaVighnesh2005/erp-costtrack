"""Record which master-data rows were saved by each Oracle pull."""

from backend.database import t as tables


PAGE_SIZE = 100
COLUMNS = {
    "projects": (("number", "Project #"), ("name", "Project"), ("client", "Business Unit"), ("status", "Status")),
    "tasks": (("project_number", "Project #"), ("number", "Task #"), ("name", "Task"), ("chargeable", "Chargeable")),
    "employees": (("number", "Worker #"), ("name", "Worker")),
    "project_team_members": (("project_number", "Project #"), ("employee_number", "Worker #"),
                             ("project_role", "Project role"), ("start_date", "Starts"), ("end_date", "Ends")),
    "items": (("number", "Item #"), ("description", "Item"), ("cost_org", "Cost organization"),
              ("uom", "Unit"), ("unit_cost", "Unit cost"), ("currency", "Currency")),
    "budgets": (("project_number", "Project #"), ("erp_id", "Oracle budget version"), ("total_cost", "Planned raw cost")),
}


async def save_pull_result(database, batch, rows):
    """Write paged summaries in the same transaction as the master data."""
    columns = COLUMNS[batch["entity"]]
    pages = []
    # An empty first page distinguishes a successful empty pull from a legacy batch.
    for offset in range(0, max(len(rows), 1), PAGE_SIZE):
        records = [{key: row.get(key) for key, _ in columns} for row in rows[offset:offset + PAGE_SIZE]]
        if batch["entity"] == "budgets":
            for record in records:
                record["erp_id"] = str(record["erp_id"])
        pages.append({"batch_id": batch["id"], "page": offset // PAGE_SIZE + 1, "records": records})
    await database.insert_many(tables.erp_pull_result_pages, pages)
