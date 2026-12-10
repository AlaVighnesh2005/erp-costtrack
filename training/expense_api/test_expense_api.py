import asyncio
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from expense_api import create_app


@pytest.fixture(scope="module")
def practice_database():
    database_url = os.environ.get("EXPENSE_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set EXPENSE_TEST_DATABASE_URL to a PostgreSQL practice database.")
    schema = "expense_capstone_test_" + uuid4().hex
    url = make_url(database_url).set(drivername="postgresql+asyncpg")

    async def prepare_schema():
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(CreateSchema(schema))
        finally:
            await engine.dispose()

    async def clean_schema():
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            expenses = Table("expenses", MetaData(schema=schema))
            async with engine.begin() as connection:
                await connection.run_sync(expenses.drop, checkfirst=True)
                await connection.execute(DropSchema(schema))
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT to_regnamespace(:name)"), {"name": schema}) is None
        finally:
            await engine.dispose()

    asyncio.run(prepare_schema())
    try:
        yield database_url, schema
    finally:
        asyncio.run(clean_schema())


@pytest.fixture(scope="module")
def client(practice_database):
    database_url, schema = practice_database
    with TestClient(create_app(database_url, schema=schema)) as test_client:
        yield test_client


def test_create_then_read_expense(client):
    payload = {"description": "Taxi", "amount_cents": 1250}
    created = client.post("/expenses", json=payload)
    assert created.status_code == 201
    expense_id = created.json()["id"]
    opened = client.get(f"/expenses/{expense_id}")
    assert opened.status_code == 200
    assert opened.json() == {"id": expense_id, **payload}


def test_invalid_expense_does_not_insert_a_row(client, practice_database):
    _, schema = practice_database
    expenses = Table("expenses", MetaData(schema=schema))

    async def count_expenses():
        async with client.app.state.engine.connect() as connection:
            return await connection.scalar(select(func.count()).select_from(expenses))

    before = client.portal.call(count_expenses)
    response = client.post("/expenses", json={"description": "Taxi", "amount_cents": "1250"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "amount_cents"]
    assert client.portal.call(count_expenses) == before


@pytest.mark.parametrize("path, status", [("/expenses/2147483647", 404), ("/expenses/-3", 422)])
def test_expense_lookup_errors(client, path, status):
    assert client.get(path).status_code == status


def test_expense_survives_app_restart(practice_database):
    database_url, schema = practice_database
    with TestClient(create_app(database_url, schema=schema)) as first_app:
        created = first_app.post("/expenses", json={"description": "Safety glasses", "amount_cents": 1800})
        assert created.status_code == 201
        expense = created.json()

    with TestClient(create_app(database_url, schema=schema)) as restarted_app:
        opened = restarted_app.get(f"/expenses/{expense['id']}")
        assert opened.status_code == 200
        assert opened.json() == expense


def test_generated_docs_describe_both_routes(client):
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/expenses"]
    assert "get" in paths["/expenses/{expense_id}"]
