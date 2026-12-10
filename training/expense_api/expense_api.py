import os
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import CheckConstraint, Column, Identity, Integer, MetaData, String, Table, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


MAX_INTEGER = 2_147_483_647
ExpenseId = Annotated[int, Path(ge=1, le=MAX_INTEGER)]


class ExpenseIn(BaseModel):
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]
    amount_cents: int = Field(gt=0, le=MAX_INTEGER, strict=True)


class ExpenseOut(ExpenseIn):
    id: int


def create_app(database_url: str | None = None, *, schema: str | None = None) -> FastAPI:
    metadata = MetaData(schema=schema)
    expenses = Table(
        "expenses",
        metadata,
        Column("id", Integer, Identity(always=True), primary_key=True),
        Column("description", String(120), nullable=False),
        Column("amount_cents", Integer, nullable=False),
        CheckConstraint("amount_cents > 0"),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configured_url = database_url or os.environ.get("EXPENSE_DATABASE_URL")
        if not configured_url:
            raise RuntimeError("Set EXPENSE_DATABASE_URL to your practice PostgreSQL database.")
        url = make_url(configured_url)
        if url.get_backend_name() not in {"postgres", "postgresql"}:
            raise ValueError("Expense API requires a PostgreSQL database URL.")
        engine = create_async_engine(url.set(drivername="postgresql+asyncpg"), pool_pre_ping=True)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(metadata.create_all)
            app.state.engine = engine
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="Expense API Capstone", lifespan=lifespan)

    @app.post("/expenses", status_code=201, response_model=ExpenseOut)
    async def create_expense(expense: ExpenseIn):
        statement = (
            insert(expenses)
            .values(description=expense.description, amount_cents=expense.amount_cents)
            .returning(expenses.c.id, expenses.c.description, expenses.c.amount_cents)
        )
        async with app.state.engine.begin() as connection:
            saved = (await connection.execute(statement)).mappings().one()
        return dict(saved)

    @app.get("/expenses/{expense_id}", response_model=ExpenseOut)
    async def get_expense(expense_id: ExpenseId):
        statement = select(expenses).where(expenses.c.id == expense_id)
        async with app.state.engine.connect() as connection:
            expense = (await connection.execute(statement)).mappings().one_or_none()
        if expense is None:
            raise HTTPException(status_code=404, detail="Expense not found")
        return dict(expense)

    return app


app = create_app()
