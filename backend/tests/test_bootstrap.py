"""Startup projections preserve live access checks and the existing master data."""
import pytest
from sqlalchemy import event, update

from backend import server
from backend.core import db, tables


@pytest.mark.parametrize("role", ["admin", "foreman", "store_manager"])
def test_full_bootstrap_matches_existing_endpoints(c, role, monkeypatch):
    def no_oracle(**kwargs):
        raise AssertionError("Startup must not wait for Oracle HTTP")
    monkeypatch.setattr(server, "get_adapter", no_oracle)
    response = c[role].get("/bootstrap")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["master_complete"] is True
    assert result["me"] == c[role].get("/me").json()
    assert result["master"] == c[role].get("/master").json()
    if role == "foreman":
        assert all("unit_cost" not in row for row in result["master"]["items"])


def test_entry_startup_reads_only_reference_tables_and_keeps_identical_values(c, local_client):
    statements = []
    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)
    event.listen(db.engine.sync_engine, "before_cursor_execute", capture)
    try:
        response = c["foreman"].get("/bootstrap", params={"entry_only": True})
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["master_complete"] is False
    assert len(statements) == 2, "One live member lookup and one compact snapshot"
    assert not any(".employees" in statement or ".tasks" in statement or ".project_team_members" in statement for statement in statements)
    full = c["foreman"].get("/master").json()
    assert set(result["master"]) == {"settings", "hour_types", "reason_codes", "lookups", "bonus_rates"}
    for key, value in result["master"].items():
        assert value == full[key]


@pytest.mark.parametrize("entry_only", [True, False])
def test_pending_and_anonymous_accounts_cannot_get_master_data(c, entry_only):
    response = c["pending"].get("/bootstrap", params={"entry_only": entry_only})
    assert response.status_code == 200
    assert response.json()["me"]["role"] == "pending"
    assert response.json()["master"] is None
    assert response.json()["master_complete"] is False
    assert c["anon"].get("/bootstrap", params={"entry_only": entry_only}).status_code == 401


def test_changed_role_is_checked_again_on_next_startup(c, local_client):
    try:
        assert c["foreman"].get("/bootstrap", params={"entry_only": True}).json()["me"]["role"] == "foreman"
        local_client.portal.call(db.execute, update(tables.users).where(
            tables.users.c.user_id == "test-foreman").values(role="pending"))
        response = c["foreman"].get("/bootstrap", params={"entry_only": True})
        assert response.status_code == 200
        assert response.json()["me"]["role"] == "pending" and response.json()["master"] is None
    finally:
        local_client.portal.call(db.execute, update(tables.users).where(
            tables.users.c.user_id == "test-foreman").values(role="foreman"))


@pytest.mark.parametrize("role,entry_type,complete", [
    ("cost_controller", "labor", True), ("store_manager", "labor", True), ("store_manager", "material", False),
])
def test_existing_role_redirects_do_not_require_an_extra_catalog_read(c, role, entry_type, complete):
    response = c[role].get("/bootstrap", params={"entry_only": True, "entry_type": entry_type})
    assert response.status_code == 200, response.text
    assert response.json()["master_complete"] is complete
    assert ("employees" in response.json()["master"]) is complete
