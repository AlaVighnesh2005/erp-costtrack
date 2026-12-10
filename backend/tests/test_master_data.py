# Iteration 3: Master data (source modes, ERP lock, local CRUD, deactivate, bulk), labor bonuses, RES rate override
import time
import uuid

import pytest
from sqlalchemy import select, insert, update, delete
from backend.database import t as tables

SUF = uuid.uuid4().hex[:6].upper()
TODAY = time.strftime("%Y-%m-%d")
CREATED = []  # (entity, id)


@pytest.fixture(scope="module", autouse=True)
def cleanup(c, sql):
    # restore the modes that were set before the run (never force hybrid: the owner may have chosen ERP mode)
    orig = {e["entity"]: e["mode"] for e in c["admin"].get("/md/summary").json()["entities"]}
    yield
    a = c["admin"]
    a.put("/md/source-modes", {"modes": orig})
    for ent, rid in reversed(CREATED):
        if ent in ("rate_cards", "transactions"):
            if ent == "transactions":
                sql(delete(tables.cost_transactions).where(tables.cost_transactions.c['transaction_id'] == rid))
            sql(delete(getattr(tables, ent)).where(getattr(tables, ent).c['id'] == rid))
        else:
            a.delete(f"/md/{ent}/{rid}")


# --- summary & source modes
def test_summary(c):
    r = c["admin"].get("/md/summary")
    assert r.status_code == 200
    ents = {e["entity"]: e for e in r.json()["entities"]}
    assert set(ents) == {"projects", "tasks", "employees", "equipment", "items", "stores", "lookups"}
    assert ents["projects"]["erp"] >= 1 and ents["employees"]["erp"] >= 1


def test_source_mode_erp_blocks_create(c):
    a = c["admin"]
    orig = {e["entity"]: e["mode"] for e in a.get("/md/summary").json()["entities"]}["stores"]
    try:
        r = a.put("/md/source-modes", {"modes": {"stores": "erp"}})
        assert r.status_code == 200 and r.json()["stores"] == "erp"
        r = a.post("/md/stores", {"code": f"TEST-ST{SUF}", "name": "x", "store_type": "Site Store"})
        assert r.status_code == 400, r.text
        r = a.post("/md/stores/bulk", {"rows": [{"code": f"TEST-ST{SUF}", "name": "x", "store_type": "Site Store"}]})
        assert r.json()["counts"]["error"] == 1
    finally:
        assert a.put("/md/source-modes", {"modes": {"stores": orig}}).json()["stores"] == orig


def test_source_mode_non_admin_forbidden(c):
    assert c["master_data_admin"].put("/md/source-modes", {"modes": {"stores": "erp"}}).status_code == 403
    assert c["foreman"].post("/md/stores", {"code": "X", "name": "x", "store_type": "Site Store"}).status_code == 403


# --- local CRUD
def test_create_local_project_and_task(c):
    a = c["master_data_admin"]
    r = a.post("/md/projects", {"number": f"test-p{SUF}", "name": "TEST project", "status": "Active"})
    assert r.status_code == 200, r.text
    p = r.json()
    CREATED.append(("projects", p["id"]))
    assert p["number"] == f"TEST-P{SUF}" and p["source"] == "local"
    assert a.post("/md/projects", {"number": f"TEST-P{SUF}", "name": "dup"}).status_code == 400
    assert a.post("/md/projects", {"number": "00009805", "name": "dup erp"}).status_code == 400
    assert a.post("/md/projects", {"number": "BAD KEY!!", "name": "x"}).status_code == 400
    r = a.post("/md/tasks", {"project_number": "NOPE-XYZ", "number": "T1", "name": "x"})
    assert r.status_code == 400 and "Unknown project" in r.text
    r = a.post("/md/tasks", {"project_number": f"TEST-P{SUF}", "number": "t-1", "name": "TEST task", "status": "Active"})
    assert r.status_code == 200, r.text
    CREATED.append(("tasks", r.json()["id"]))
    lst = a.get("/md/projects", params={"q": f"TEST-P{SUF}"}).json()
    assert lst["total"] == 1 and lst["rows"][0]["name"] == "TEST project"
    # local edit of any field
    r = a.put(f"/md/projects/{p['id']}", {"name": "TEST renamed"})
    assert r.status_code == 200 and r.json()["name"] == "TEST renamed"


def test_erp_record_lock(c, sql):
    a = c["admin"]
    p = a.get("/md/projects", params={"q": "00009805"}).json()["rows"][0]
    assert p["source"] == "oracle"
    r = a.put(f"/md/projects/{p['id']}", {"name": "hacked"})
    assert r.status_code == 400
    orig = p.get("site")
    try:
        r = a.put(f"/md/projects/{p['id']}", {"site": "TEST site"})
        assert r.status_code == 200 and r.json()["site"] == "TEST site"
        assert r.json()["name"] == p["name"]
    finally:
        sql(update(tables.projects).where(tables.projects.c['id'] == p['id']).values(({'site': orig} if orig is not None else {'site': None})))
    e = a.get("/md/employees", params={"source": "erp"}).json()["rows"][0]
    try:
        r = a.put(f"/md/employees/{e['id']}", {"badge_id": "TEST-B1"})
        assert r.status_code == 200 and r.json()["badge_id"] == "TEST-B1"
        assert a.put(f"/md/employees/{e['id']}", {"grade": "Foreman-XX"}).status_code == 400
    finally:
        sql(update(tables.employees).where(tables.employees.c['id'] == e['id']).values(({'badge_id': e['badge_id']} if 'badge_id' in e else {'badge_id': None})))


def test_delete_rules(c):
    a = c["admin"]
    erp = a.get("/md/projects", params={"q": "00009805"}).json()["rows"][0]
    assert a.delete(f"/md/projects/{erp['id']}").status_code == 409
    emp = a.get("/md/employees", params={"q": "E-10021"}).json()["rows"][0]
    assert a.delete(f"/md/employees/{emp['id']}").status_code == 409


def test_inactive_employee_hidden_and_rejected(c):
    a = c["admin"]
    if {e["entity"]: e["mode"] for e in a.get("/md/summary").json()["entities"]}["employees"] == "erp":
        pytest.skip("employees source mode is ERP (owner setting) - local create blocked")
    r = a.post("/md/employees", {"number": f"TEST-E{SUF}", "name": "TEST emp", "grade": "Skilled"})
    assert r.status_code == 200, r.text
    eid = r.json()["id"]
    CREATED.append(("employees", eid))
    nums = lambda: {e["number"] for e in a.get("/master").json()["employees"]}
    assert f"TEST-E{SUF}" in nums()
    body = {"type": "labor", "project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": TODAY,
            "lines": [{"resource_number": f"TEST-E{SUF}", "hour_type": "REG", "hours": 8}]}
    assert a.post("/transactions/preview", body).status_code == 200
    assert a.post(f"/md/employees/{eid}/status", {"status": "Inactive"}).status_code == 200
    assert f"TEST-E{SUF}" not in nums()
    r = a.post("/transactions/preview", body)
    assert r.status_code == 400 and "inactive" in r.text.lower()
    assert a.post(f"/md/employees/{eid}/status", {"status": "Active"}).status_code == 200
    assert f"TEST-E{SUF}" in nums()


# --- bulk upload
def test_bulk_validate_commit(c):
    a = c["admin"]
    rows = [{"code": f"TEST-B{SUF}A", "name": "TEST bulk A", "store_type": "Site Store"},
            {"code": f"TEST-B{SUF}A", "name": "dup", "store_type": "Site Store"},
            {"code": f"TEST-B{SUF}B", "store_type": "Site Store"},
            {"code": f"TEST-B{SUF}C", "name": "TEST bulk C", "store_type": "Laydown Yard"}]
    v = a.post("/md/stores/bulk", {"rows": rows}).json()
    assert v["counts"] == {"new": 2, "update": 0, "error": 2}, v
    errs = [r["error"] for r in v["results"] if r["result"] == "error"]
    assert any("Duplicate" in e for e in errs) and any("Required" in e for e in errs)
    assert a.get("/md/stores", params={"q": f"TEST-B{SUF}"}).json()["total"] == 0
    cm = a.post("/md/stores/bulk", {"rows": rows, "commit": True}).json()
    assert cm["committed"] == 2
    got = a.get("/md/stores", params={"q": f"TEST-B{SUF}"}).json()["rows"]
    CREATED.extend(("stores", g["id"]) for g in got)
    assert len(got) == 2
    # second upload -> update
    v2 = a.post("/md/stores/bulk", {"rows": [{"code": f"TEST-B{SUF}C", "name": "TEST C2", "store_type": "Laydown Yard"}], "commit": True}).json()
    assert v2["counts"]["update"] == 1
    assert a.get("/md/stores", params={"q": f"TEST-B{SUF}C"}).json()["rows"][0]["name"] == "TEST C2"


def test_bulk_erp_rows(c):
    a = c["admin"]
    v = a.post("/md/projects/bulk", {"rows": [{"number": "00009805", "name": "changed via bulk"}]}).json()
    assert v["counts"]["error"] == 1, v
    p = a.get("/md/projects", params={"q": "00009805"}).json()["rows"][0]
    v = a.post("/md/projects/bulk", {"rows": [{"number": "00009805", "name": p["name"], "site": p.get("site", "")}]}).json()
    assert v["counts"]["update"] == 1, v


# --- labor bonuses, RES override, foreman hiding
def test_foreman_bonus_amount_visible(c):
    # iteration 4: bonus amounts are sent to foreman for pre-fill (labor rates are still redacted)
    br = c["foreman"].get("/master").json()["bonus_rates"]
    assert br and all("amount" in b for b in br)


def test_bonus_in_totals_and_cost_lines(c, sql):
    a = c["admin"]
    body = {"type": "labor", "project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": TODAY, "action": "submit",
            "notes": "TEST_bonus", "lines": [{"resource_number": "E-10021", "hour_type": "REG", "hours": 1}],
            "bonuses": [{"resource_number": "E-10021", "bonus_type": "Safety", "amount": 10}]}
    pv = a.post("/transactions/preview", body).json()
    assert pv["totals"]["bonus"] == 10
    assert pv["totals"]["cost"] == round(pv["lines"][0]["cost"] + 10, 2)
    r = a.post("/transactions", body)
    assert r.status_code == 200, r.text
    tx = r.json()
    CREATED.append(("transactions", tx["id"]))
    for _ in range(4):
        if tx["status"] == "approved":
            break
        tx = a.post(f"/transactions/{tx['id']}/approve", {"comment": "TEST"}).json()
    assert tx["status"] == "approved"
    cts = list(sql(select(tables.cost_transactions).where(tables.cost_transactions.c['transaction_id'] == tx['id'])).mappings().all())
    b = [x for x in cts if x["ref"].endswith("-B1")]
    assert len(b) == 1 and b[0]["amount"] == 10 and "Bonus" in b[0]["payload"]["ExpenditureType"]


def test_res_rate_override(c):
    a = c["admin"]
    body = {"type": "labor", "project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": TODAY,
            "lines": [{"resource_number": "E-10021", "hour_type": "REG", "hours": 2}, {"resource_number": "E-10022", "hour_type": "REG", "hours": 2}]}
    before = a.post("/transactions/preview", body).json()["lines"]
    r = a.post("/rate-cards", {"resource_type": "labor", "key": "RES:E-10021", "hour_type": "REG", "base_rate": 77.77, "effective_from": "2025-01-01"})
    assert r.status_code == 200, r.text
    CREATED.append(("rate_cards", r.json()["id"]))
    after = a.post("/transactions/preview", body).json()["lines"]
    assert after[0]["rate"] == 77.77 and after[0]["cost"] == 155.54
    assert after[1]["rate"] == before[1]["rate"]


def test_weekend_holiday_rates_present(c):
    rc = c["admin"].get("/rate-cards").json()
    hts = {r["hour_type"] for r in rc if r["resource_type"] == "labor"}
    assert {"WKD", "HOL"} <= hts


def test_bonus_rate_edit_restore(c):
    a = c["admin"]
    payload = {"bonus_type": "QA unused bonus", "basis": "per_occurrence", "amount": 10,
               "effective_from": "2025-01-01", "effective_to": "2025-12-31"}
    created = a.post("/bonus-rates", payload)
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    try:
        r = a.put(f"/bonus-rates/{rid}", {**payload, "amount": 11})
        assert r.status_code == 200 and r.json()["amount"] == 11
    finally:
        assert a.put(f"/bonus-rates/{rid}", payload).json()["amount"] == payload["amount"]


def test_new_bonus_type_and_overlapping_dates(c):
    admin = c["admin"]
    name = f"QA site bonus {SUF}"
    rate = {"bonus_type": name, "basis": "per_day", "amount": 10, "create_type": True,
            "effective_from": "2026-10-01", "effective_to": "2026-10-10"}
    created = admin.post("/bonus-rates", rate)
    assert created.status_code == 200, created.text
    assert any(row["type"] == "BONUS_TYPE" and row["meaning"] == name for row in admin.get("/master").json()["lookups"])
    conflict = admin.post("/bonus-rates", {**rate, "create_type": False, "effective_from": "2026-10-10"})
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["rate_id"] == created.json()["id"]
    later = admin.post("/bonus-rates", {**rate, "create_type": False, "effective_from": "2026-10-11", "effective_to": None})
    assert later.status_code == 200, later.text
    assert c["foreman"].post("/bonus-rates", rate).status_code == 403


def test_unused_bonus_type_rename_and_delete_reach_foreman_entry(c):
    admin, foreman = c["admin"], c["foreman"]
    original, renamed = f"QA bonus {SUF}", f"QA renamed {SUF}"
    initial = {"bonus_type": original, "basis": "per_day", "amount": 10, "effective_from": "2026-01-01",
               "effective_to": "2026-10-25", "create_type": True}
    first = admin.post("/bonus-rates", initial)
    assert first.status_code == 200, first.text
    later = admin.post("/bonus-rates", {**initial, "effective_from": "2026-10-26", "effective_to": None, "create_type": False})
    assert later.status_code == 200, later.text
    path = f"/bonus-rates/{first.json()['id']}"
    later_path = f"/bonus-rates/{later.json()['id']}"
    scope = {"project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "type": "labor", "date": "2026-11-15"}

    updated = admin.put(path, {**initial, "bonus_type": renamed, "amount": 13})
    assert updated.status_code == 200, updated.text
    assert updated.json()["amount"] == 13
    options = foreman.get("/entry/context", params=scope)
    assert options.status_code == 200, options.text
    bonus_rows = options.json()["bonus_rates"]
    assert sorted(row["amount"] for row in bonus_rows if row["bonus_type"] == renamed) == [10, 13]
    assert not any(row["bonus_type"] == original for row in bonus_rows)
    assert foreman.delete(path).status_code == 403
    assert admin.delete(path).status_code == 200
    assert admin.delete(later_path).status_code == 200
    options = foreman.get("/entry/context", params=scope).json()
    assert not any(row["bonus_type"] == renamed for row in options["bonus_rates"])
    assert not any(row["meaning"] == renamed for row in options["lookups"])


def test_used_bonus_cannot_be_deleted_or_renamed(c, sql):
    admin = c["admin"]
    name = f"QA recorded bonus {SUF}"
    rate = {"bonus_type": name, "basis": "per_day", "amount": 10, "effective_from": "2026-01-01", "create_type": True}
    created = admin.post("/bonus-rates", rate)
    assert created.status_code == 200, created.text
    path = f"/bonus-rates/{created.json()['id']}"
    # Attach the bonus to an existing sampled work record in the disposable schema.
    tx = tables.transactions
    record = sql(select(tx.c.id, tx.c.bonuses).where(tx.c.type == "labor", tx.c.status == "approved").limit(1)).mappings().one()
    try:
        sql(update(tx).where(tx.c.id == record["id"]).values(
            bonuses=[{"bonus_type": name, "bonus_rate_id": created.json()["id"], "amount": 10}]))
        assert admin.delete(path).status_code == 409
        assert admin.put(path, {**rate, "bonus_type": f"{name} renamed"}).status_code == 409
    finally:
        sql(update(tx).where(tx.c.id == record["id"]).values(bonuses=record["bonuses"]))
        assert admin.delete(path).status_code == 200


@pytest.mark.parametrize("kind", ["labor", "equipment"])
def test_rate_and_custom_hour_changes_reach_planning(c, kind):
    admin, foreman = c["admin"], c["foreman"]
    hour = {"resource_type": kind, "code": f"QA_{SUF}", "name": "QA standby", "expenditure_type": "Standby",
            "requires_reason": False}
    created = admin.post("/hour-types", hour)
    assert created.status_code == 201, created.text
    path = f"/hour-types/{created.json()['id']}"
    edited = admin.put(path, hour | {"name": "QA revised standby"})
    assert edited.status_code == 200, edited.text
    catalog = foreman.get("/planning/catalog", params={"kind": "crew"})
    assert any(row["id"] == created.json()["id"] and row["name"] == "QA revised standby"
               for row in catalog.json()["hour_types"])
    rate = {"resource_type": kind, "key": f"QA grade {SUF}", "hour_type": hour["code"], "base_rate": 22,
            "effective_from": "2026-01-01"}
    response = admin.post("/rate-cards", rate)
    assert response.status_code == 200, response.text
    rate_path = f"/rate-cards/{response.json()['id']}"
    assert admin.put(rate_path, rate | {"base_rate": 23}).json()["base_rate"] == 23
    assert admin.delete(path).status_code == 409
    assert foreman.delete(path).status_code == 403
    assert admin.delete(rate_path).status_code == 200
    assert admin.delete(path).status_code == 200
    assert not any(row["id"] == created.json()["id"]
                   for row in foreman.get("/planning/catalog", params={"kind": "crew"}).json()["hour_types"])


def test_material_price_changes_keep_foreman_rates_private(c, sql):
    admin, foreman = c["admin"], c["foreman"]
    item = {"number": f"MAT-{SUF}", "description": "QA material", "uom": "EA", "unit_cost": 8}
    response = admin.post("/md/items", item)
    assert response.status_code == 200, response.text
    item_id = response.json()["id"]
    path = f"/md/items/{item_id}"
    assert admin.put(path, {"unit_cost": 9}).json()["unit_cost"] == 9
    assert next(row for row in admin.get("/planning/catalog", params={"kind": "material"}).json()["items"]
                if row["id"] == item_id)["unit_cost"] == 9
    assert "unit_cost" not in next(row for row in foreman.get("/planning/catalog", params={"kind": "material"}).json()["items"]
                                   if row["id"] == item_id)
    assert foreman.delete(path).status_code == 403
    plan_id = str(uuid.uuid4())
    sql(insert(tables.plans).values(id=plan_id, kind="material", project_number="PRJ-1042",
        task_number="Civil-WBS-3", start_date="2026-11-01", end_date="2026-11-30", status="draft",
        lines=[{"item_number": item["number"], "planned_qty": 3}]))
    try:
        assert admin.delete(path).status_code == 409
    finally:
        sql(delete(tables.plans).where(tables.plans.c.id == plan_id))
    assert admin.delete(path).status_code == 200
    assert not any(row["id"] == item_id
                   for row in foreman.get("/planning/catalog", params={"kind": "material"}).json()["items"])


def test_equipment_down_requires_reason(c):
    a = c["admin"]
    eq = a.get("/master").json()["equipment"][0]["number"]
    body = {"type": "equipment", "project_number": "PRJ-1042", "task_number": "Civil-WBS-3", "date": TODAY,
            "lines": [{"resource_number": eq, "hour_type": "DOWN", "hours": 2}]}
    v = a.post("/transactions/preview", body).json()["validation"]
    assert any("reason code is required" in e for e in v["errors"])
