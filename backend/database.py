"""PostgreSQL schema and request-scoped transactions."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from types import SimpleNamespace

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, Integer, MetaData, Numeric, Sequence, Table, Text, UniqueConstraint,
    and_, case, func, insert, inspect, or_, text, update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateColumn

metadata = MetaData()
roster_revisions = Sequence("project_roster_revision_seq", metadata=metadata)


def identity():
    return Column("id", Text, primary_key=True)


def money(name, **kwargs):
    # Preserve the numeric JSON API while PostgreSQL stores exact decimal values.
    return Column(name, Numeric(20, 6, asdecimal=False), **kwargs)


def task_reference():
    return ForeignKeyConstraint(["project_number", "task_number"], ["tasks.project_number", "tasks.number"])


Table("projects", metadata, identity(), Column("number", Text, nullable=False, unique=True),
      Column("name", Text, nullable=False), Column("client", Text), Column("status", Text),
      Column("erp_id", BigInteger), Column("source", Text), Column("synced_at", Text),
      Column("sponsored_flag", Boolean, server_default="false"),
      Column("roster_revision", BigInteger, nullable=False, server_default="0"))
Table("tasks", metadata, identity(), Column("project_number", Text, ForeignKey("projects.number"), nullable=False),
      Column("number", Text, nullable=False), Column("name", Text), Column("source", Text), Column("synced_at", Text),
      UniqueConstraint("project_number", "number"))
Table("employees", metadata, identity(), Column("number", Text, nullable=False, unique=True),
      Column("name", Text), Column("grade", Text), Column("trade", Text), Column("person_id", BigInteger), Column("source", Text), Column("synced_at", Text))
Table("equipment", metadata, identity(), Column("number", Text, nullable=False, unique=True),
      Column("name", Text), Column("type", Text), Column("cls", Text), Column("organization", Text),
      Column("source", Text), Column("synced_at", Text))
Table("items", metadata, identity(), Column("number", Text, nullable=False, unique=True),
       Column("description", Text), Column("uom", Text), money("unit_cost"),
      Column("category", Text), Column("cost_org", Text), Column("currency", Text),
      Column("source", Text), Column("synced_at", Text), CheckConstraint("unit_cost >= 0"))
Table("crews", metadata, identity(), Column("name", Text, nullable=False),
      Column("project_number", Text, ForeignKey("projects.number"), nullable=True), Column("foreman", Text))
Table("hour_types", metadata, identity(), Column("resource_type", Text, nullable=False),
      Column("code", Text, nullable=False), Column("name", Text), Column("requires_reason", Boolean),
      Column("expenditure_type", Text), money("order"),
      Column("active", Boolean, nullable=False, server_default="true"),
      Column("custom", Boolean, nullable=False, server_default="false"),
      Column("special_approval", Boolean, nullable=False, server_default="false"),
      UniqueConstraint("resource_type", "code"))
Table("reason_codes", metadata, identity(), Column("code", Text, nullable=False, unique=True),
      Column("name", Text), Column("resource_type", Text))
Table("budgets", metadata, identity(), Column("project_number", Text, nullable=False),
      Column("task_number", Text, nullable=False), Column("resource_type", Text, nullable=False),
      Column("item_number", Text, ForeignKey("items.number")), money("qty", nullable=False),
      Column("uom", Text), Column("source", Text), task_reference(), CheckConstraint("qty >= 0"),
      UniqueConstraint("project_number", "task_number", "resource_type", "item_number", postgresql_nulls_not_distinct=True))
Table("rate_cards", metadata, identity(), Column("resource_type", Text, nullable=False),
      Column("key", Text, nullable=False), Column("hour_type", Text, nullable=False),
      money("base_rate", nullable=False), money("multiplier", nullable=False), money("premium", nullable=False),
      Column("effective_from", Text), Column("effective_to", Text),
      UniqueConstraint("resource_type", "key", "hour_type", "effective_from", name="uq_rate_card_effective_date"),
      ForeignKeyConstraint(["resource_type", "hour_type"], ["hour_types.resource_type", "hour_types.code"]),
      CheckConstraint("base_rate >= 0 AND multiplier >= 0 AND premium >= 0"))
Table("users", metadata, Column("user_id", Text, primary_key=True), Column("role", Text),
      Column("email", Text), Column("name", Text), Column("env", Text), Column("created_at", Text))

# Oracle passwords and delegated access tokens are encrypted on the server.
Table("sessions", metadata, Column("sid", Text, primary_key=True), Column("user_id", Text, nullable=False),
      Column("oracle_user", Text), Column("oracle_origin", Text), Column("enc_cred", Text), Column("created_at", Text, nullable=False),
      Column("last_seen", Text), Column("expires_at", Text, nullable=False), Column("revoked_at", Text),
      Column("ip", Text), Column("user_agent", Text), Column("oidc_issuer", Text))
Table("oracle_sso_accounts", metadata, Column("issuer", Text, primary_key=True),
      Column("subject", Text, primary_key=True), Column("fusion_origin", Text, primary_key=True),
      Column("directory_user_id", Text, nullable=False), Column("oracle_user", Text, nullable=False),
      Column("user_id", Text, ForeignKey("users.user_id"), nullable=False, unique=True),
      UniqueConstraint("issuer", "fusion_origin", "directory_user_id"))
Table("oracle_sso_attempts", metadata, Column("state_hash", Text, primary_key=True),
      Column("browser_hash", Text, nullable=False), Column("encrypted_verifier", Text, nullable=False),
      Column("nonce", Text, nullable=False), Column("expires_at", DateTime(timezone=True), nullable=False, index=True))
Table("settings", metadata, identity(), Column("rate_source", JSONB, nullable=False),
      Column("budget_behavior", Text, nullable=False), money("budget_warning_pct", nullable=False),
      Column("tolerance_pct", JSONB, nullable=False), Column("tolerance_behavior", Text, nullable=False),
      Column("auto_approval", Text, nullable=False), Column("special_hour_types", JSONB, nullable=False),
      Column("special_on_wastage", Boolean, nullable=False), Column("special_approver_role", Text, nullable=False),
      Column("currency", Text, nullable=False, server_default="USD"), Column("oracle", JSONB, nullable=False),
      Column("source_modes", JSONB))
# shortcut: plan and entry lines stay JSONB to preserve the API; normalize for SQL reports across individual lines.
Table("plans", metadata, identity(), Column("kind", Text, nullable=False), Column("status", Text, nullable=False),
      Column("project_number", Text, nullable=False), Column("task_number", Text, nullable=False),
      Column("crew_id", Text, ForeignKey("crews.id")), Column("shift", Text), Column("period_type", Text),
      Column("start_date", Text, nullable=False), Column("end_date", Text, nullable=False),
      Column("lines", JSONB, nullable=False), Column("created_by", Text), Column("created_by_id", Text),
      Column("created_at", Text), Column("updated_at", Text), Column("published_at", Text),
      task_reference(), CheckConstraint("end_date >= start_date"), CheckConstraint("kind IN ('crew', 'material')"))
Table("plan_cost_baselines", metadata,
      Column("plan_id", Text, ForeignKey("plans.id", ondelete="CASCADE"), primary_key=True),
      Column("costs", JSONB, nullable=False), Column("details", JSONB))
Table("weekly_entries", metadata, identity(), Column("week_start", Text, nullable=False), Column("range_end", Text),
      Column("type", Text, nullable=False), Column("project_number", Text, nullable=False),
      Column("task_number", Text, nullable=False), Column("crew_id", Text),
      Column("created_by_id", Text, nullable=False), Column("revision", Integer, nullable=False, server_default="0"),
      Column("submitted", Boolean, nullable=False, server_default="false"),
      Column("last_request_id", Text), Column("request_hash", Text))
Table("transactions", metadata, identity(), Column("ref", Text, nullable=False, unique=True),
      Column("weekly_entry_id", Text, ForeignKey("weekly_entries.id")),
      Column("type", Text, nullable=False), Column("project_number", Text, nullable=False),
      Column("task_number", Text, nullable=False), Column("date", Text, nullable=False),
      Column("crew_id", Text, ForeignKey("crews.id")), Column("plan_id", Text, ForeignKey("plans.id", ondelete="SET NULL")),
      Column("mode", Text), Column("source", Text), Column("notes", Text), Column("sample", Boolean, server_default="false"),
      Column("lines", JSONB, nullable=False), Column("bonuses", JSONB, nullable=False, server_default="[]"),
      Column("totals", JSONB, nullable=False), Column("validation", JSONB, nullable=False),
      Column("status", Text, nullable=False), Column("approvals", JSONB, nullable=False), Column("rejection_reason", Text),
      Column("created_by", Text), Column("created_by_id", Text), Column("created_at", Text),
      Column("submitted_by", Text), Column("submitted_by_id", Text), Column("submitted_at", Text),
      Column("approved_at", Text), Column("posted_at", Text), task_reference(),
      CheckConstraint("type IN ('labor', 'equipment', 'material')"))
Table("plan_actual_links", metadata,
      Column("transaction_id", Text, ForeignKey("transactions.id", ondelete="CASCADE"), primary_key=True),
      Column("resource_key", Text, primary_key=True),
      Column("plan_id", Text, ForeignKey("plans.id"), nullable=False, index=True))
Table("daily_entry_requests", metadata,
      Column("user_id", Text, primary_key=True), Column("request_id", Text, primary_key=True),
      Column("fingerprint", Text, nullable=False),
      Column("transaction_id", Text, ForeignKey("transactions.id", ondelete="CASCADE",
                                                deferrable=True, initially="DEFERRED"), nullable=False, index=True))
Table("erp_batches", metadata, identity(), Column("direction", Text, nullable=False), Column("entity", Text, nullable=False),
      Column("started_at", Text), Column("finished_at", Text), Column("by", Text), Column("status", Text),
      Column("count", Integer), Column("ok", Integer), Column("failed", Integer), Column("error", Text),
      Column("worker_id", Text), Column("lease_until", Text), Column("auto_send_run_id", Text))
Table("erp_pull_result_pages", metadata,
      Column("batch_id", Text, ForeignKey("erp_batches.id", ondelete="CASCADE"), primary_key=True),
      Column("page", Integer, primary_key=True), Column("records", JSONB, nullable=False))
Table("erp_auto_send_projects", metadata,
      Column("project_number", Text, ForeignKey("projects.number", ondelete="CASCADE"), primary_key=True),
      Column("enabled", Boolean, nullable=False), Column("time_zone", Text, nullable=False),
      Column("send_time", Text, nullable=False))
Table("erp_auto_send_preferences", metadata, identity(),
      Column("project_number", Text, ForeignKey("erp_auto_send_projects.project_number", ondelete="CASCADE"), nullable=False),
      Column("user_id", Text, ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
      Column("enabled", Boolean, nullable=False), Column("time_zone", Text, nullable=False),
      Column("send_time", Text, nullable=False), Column("date_times", JSONB, nullable=False, server_default="{}"),
      Column("queue_since", DateTime(timezone=True)), Column("next_run_at", DateTime(timezone=True)),
      Column("include_existing", Boolean, nullable=False, server_default="false"),
      Column("revision", Integer, nullable=False), Column("oracle_user", Text), Column("oracle_origin", Text),
      Column("auth_mode", Text, nullable=False, server_default="service"),
      UniqueConstraint("project_number", "user_id"))
Table("erp_auto_send_connections", metadata,
      Column("user_id", Text, ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True),
      Column("id", Text, nullable=False), Column("oracle_user", Text, nullable=False),
      Column("oracle_origin", Text, nullable=False), Column("enc_cred", Text, nullable=False),
      Column("expires_at", DateTime(timezone=True), nullable=False))
Table("erp_auto_send_runs", metadata, identity(),
      Column("preference_id", Text, ForeignKey("erp_auto_send_preferences.id", ondelete="CASCADE"), nullable=False),
      Column("revision", Integer, nullable=False), Column("local_date", Text, nullable=False),
      Column("time_zone", Text, nullable=False), Column("cutoff_at", DateTime(timezone=True), nullable=False),
      Column("finished_at", DateTime(timezone=True)), UniqueConstraint("preference_id", "local_date"))
Table("erp_auto_send_worker", metadata, identity(), Column("last_seen_at", DateTime(timezone=True), nullable=False),
      Column("state", Text, nullable=False), Column("auth_mode", Text, nullable=False, server_default="service"),
      Column("oracle_origin", Text))
Table("erp_budget_versions", metadata, identity(), Column("project_number", Text, nullable=False),
      Column("erp_id", BigInteger, nullable=False), money("total_cost"), Column("source", Text), Column("synced_at", Text),
      Column("external_id", Text), Column("status", Text),
      UniqueConstraint("project_number", "erp_id"))
Table("cost_transactions", metadata, identity(), Column("ref", Text, nullable=False, unique=True),
      Column("transaction_id", Text, ForeignKey("transactions.id"), nullable=False), Column("transaction_ref", Text),
      Column("type", Text), Column("kind", Text, nullable=False), money("amount", nullable=False),
      Column("payload", JSONB, nullable=False), Column("status", Text, nullable=False), Column("created_at", Text),
      Column("attempts", Integer, nullable=False, server_default="0"), Column("response", JSONB),
      Column("batch_id", Text, ForeignKey("erp_batches.id", deferrable=True, initially="DEFERRED")), Column("sent_at", Text),
      Column("check_batch_id", Text), Column("oracle_status", Text), Column("oracle_final_reference", Text),
      Column("oracle_unprocessed_reference", Text), Column("oracle_last_checked_at", Text), Column("oracle_check_error", Text),
      Column("send_started_at", DateTime(timezone=True)), Column("send_finished_at", DateTime(timezone=True)),
      Column("send_account", Text), Column("send_mode", Text), Column("auto_attempts", Integer, nullable=False, server_default="0"),
      Column("oracle_target_origin", Text),
      Column("auto_checks", Integer, nullable=False, server_default="0"), Column("next_auto_at", DateTime(timezone=True)))
Table("audit", metadata, identity(), Column("entity", Text), Column("entity_id", Text, index=True),
      Column("action", Text), Column("by", Text), Column("by_id", Text), Column("role", Text),
      Column("at", Text), Column("detail", JSONB))
Table("counters", metadata, identity(), Column("n", BigInteger, nullable=False))

Table("stores", metadata, identity(), Column("code", Text, nullable=False, unique=True),
      Column("name", Text, nullable=False), Column("store_type", Text, nullable=False),
      Column("linked_projects", Text), Column("address", Text), Column("store_keeper", Text))
Table("lookups", metadata, identity(), Column("type", Text, nullable=False), Column("code", Text, nullable=False),
      Column("meaning", Text, nullable=False), Column("description", Text), money("order"),
      UniqueConstraint("type", "code"))
Table("bonus_rates", metadata, identity(), Column("bonus_type", Text, nullable=False),
      Column("basis", Text, nullable=False), money("amount", nullable=False),
      Column("effective_from", Text), Column("effective_to", Text), CheckConstraint("amount >= 0"))
Table("erp_conflicts", metadata, identity(), Column("entity", Text), Column("key", Text),
      Column("erp", JSONB), Column("at", Text), Column("resolved", Boolean, server_default="false"))
Table("md_uploads", metadata, identity(), Column("entity", Text), Column("by", Text), Column("at", Text),
      Column("counts", JSONB), Column("committed", Integer))
Table("erp_bu_config", metadata, identity(), Column("business_unit_name", Text, nullable=False, unique=True),
      Column("transaction_source", Text, nullable=False, server_default="External Time Entry System"),
      Column("labor_document", Text, nullable=False, server_default="Timecard"),
      Column("labor_document_entry", Text, nullable=False, server_default="Straight Time"),
      Column("currency", Text, nullable=False, server_default="USD"),
      Column("default_expenditure_org", Text, nullable=True))
Table("project_award_map", metadata, identity(), Column("project_number", Text, ForeignKey("projects.number"), nullable=False),
      Column("task_number", Text), Column("award_number", Text, nullable=False),
      Column("funding_source", Text, nullable=False), Column("created_at", Text, nullable=False))
Table("project_team_members", metadata, identity(),
      Column("project_number", Text, ForeignKey("projects.number", ondelete="CASCADE"), nullable=False),
      Column("employee_number", Text, ForeignKey("employees.number"), nullable=False),
      Column("person_id", BigInteger, nullable=False), Column("team_member_id", BigInteger, nullable=False),
      Column("project_role", Text), Column("start_date", Text), Column("end_date", Text),
      Column("track_time", Boolean), Column("source", Text), Column("synced_at", Text),
      UniqueConstraint("project_number", "team_member_id", name="uq_project_team_member"))
Table("oracle_team_assignment_attempts", metadata, identity(),
      Column("project_number", Text, ForeignKey("projects.number"), nullable=False),
      Column("person_id", BigInteger, nullable=False), Column("project_role", Text, nullable=False),
      Column("start_date", Text, nullable=False), Column("end_date", Text, nullable=False),
      Column("employee_number", Text), Column("oracle_project_id", BigInteger), Column("oracle_reference", BigInteger),
      Column("created_at", DateTime(timezone=True)), Column("lease_until", DateTime(timezone=True)),
      Column("created_by_id", Text),
      Column("dispatched_at", DateTime(timezone=True)), Column("settled_at", DateTime(timezone=True)),
      UniqueConstraint("project_number", "person_id", name="uq_oracle_team_assignment_attempt"))
Table("schema_migrations", metadata, identity())

MASTER_FIELDS = {
    "projects": "customer project_type currency start_date end_date project_manager site",
    "tasks": "parent_task chargeable lowest_level start_date end_date task_manager allowed_types",
    "employees": "worker_type subcontractor_firm home_org supervisor hire_date termination_date badge_id email mobile",
    "equipment": "ownership vendor make model serial_no default_operator meter_type current_project availability business_unit_name",
    "items": "item_type cost_effective_from default_store lot_controlled business_unit_name",
    "stores": "",
    "lookups": "",
}
for entity, fields in MASTER_FIELDS.items():
    table = metadata.tables[entity]
    for name in ("source external_id synced_at created_at created_by updated_at updated_by " + fields).split():
        if name not in table.c:
            table.append_column(Column(name, JSONB if name in {"chargeable", "lowest_level"} else Text))
    if "status" not in table.c:
        table.append_column(Column("status", Text, server_default="Active"))

Table("work_defaults", metadata,
      Column("user_id", Text, primary_key=True), Column("work_date", Text, primary_key=True),
      Column("selection_id", Text, nullable=False), Column("selection", JSONB, nullable=False))

t = SimpleNamespace(**metadata.tables)
Index("ix_transactions_project_task", t.transactions.c.project_number, t.transactions.c.task_number)
Index("ix_transactions_status", t.transactions.c.status)
Index("uq_transactions_week_day", t.transactions.c.weekly_entry_id, t.transactions.c.date, unique=True)
Index("ix_plans_project_task", t.plans.c.project_number, t.plans.c.task_number)
Index("ix_cost_transactions_queue", t.cost_transactions.c.status, t.cost_transactions.c.kind)
Index("ix_project_team_employee", t.project_team_members.c.project_number, t.project_team_members.c.employee_number)
Index("ix_employee_person_id", t.employees.c.person_id)
Index("ix_erp_batch_lease", t.erp_batches.c.status, t.erp_batches.c.lease_until)
Index("ix_erp_auto_send_due", t.erp_auto_send_preferences.c.enabled, t.erp_auto_send_preferences.c.next_run_at)
Index("ix_erp_auto_send_open", t.erp_auto_send_runs.c.finished_at, t.erp_auto_send_runs.c.cutoff_at)


class Database:
    def __init__(self, url):
        parsed = make_url(url)
        if parsed.get_backend_name() not in ("postgresql", "postgres"):
            raise ValueError("DATABASE_URL must point to PostgreSQL")
        self.engine = create_async_engine(parsed.set(drivername="postgresql+asyncpg"), pool_pre_ping=True)
        self._connection = ContextVar("database_connection", default=None)

    @asynccontextmanager
    async def transaction(self, *, independent=False):
        connection = self._connection.get()
        if connection is not None and not independent:
            yield connection
            return
        async with self.engine.begin() as connection:
            token = self._connection.set(connection)
            try:
                yield connection
            finally:
                self._connection.reset(token)

    async def initialize(self):
        async with self.engine.begin() as connection:
            await connection.execute(text("SELECT pg_advisory_xact_lock(714236)"))
            await connection.run_sync(metadata.create_all)
            await connection.run_sync(_upgrade_master_data)

    async def execute(self, statement, parameters=None):
        async with self.transaction() as connection:
            return await connection.execute(statement, parameters)

    async def _read(self, statement):
        # Keep reads inside explicit units on the same connection, including
        # locks and visibility of the unit's uncommitted writes.
        if (self._connection.get() is not None or not statement.is_select
                or getattr(statement, "_for_update_arg", None) is not None):
            return await self.execute(statement)
        async with self.engine.connect() as connection:
            reader = await connection.execution_options(isolation_level="AUTOCOMMIT")
            return await reader.execute(statement)

    async def scalar(self, statement):
        return (await self._read(statement)).scalar_one()

    async def insert_many(self, table, documents):
        groups = {}
        for document in documents:
            groups.setdefault(tuple(sorted(document)), []).append(document)
        async with self.transaction():
            for group in groups.values():
                await self.execute(insert(table), group)

    async def all(self, statement):
        result = await self._read(statement)
        return [dict(row) for row in result.mappings()]

    async def one(self, statement):
        result = await self._read(statement.limit(1))
        row = result.mappings().first()
        return dict(row) if row is not None else None

    async def close(self):
        await self.engine.dispose()


def _upgrade_master_data(connection):
    """Add main's master-data fields to the original PostgreSQL schema, preserving rows."""
    migration_id = "002_master_data"
    roster_migration_id = "003_project_rosters"
    migrations = metadata.tables["schema_migrations"]
    migration_002_done = connection.execute(migrations.select().where(migrations.c.id == migration_id)).first() is not None
    migration_003_done = connection.execute(migrations.select().where(migrations.c.id == roster_migration_id)).first() is not None
    inspector = inspect(connection)
    schema = connection.get_execution_options().get("schema_translate_map", {}).get(None)
    quote = connection.dialect.identifier_preparer.quote

    def qualified(name):
        return (quote(schema) + "." if schema else "") + quote(name)

    if not migration_002_done:
        for table in metadata.sorted_tables:
            existing = {column["name"] for column in inspector.get_columns(table.name, schema=schema)}
            for column in table.c:
                if column.name not in existing:
                    definition = str(CreateColumn(column).compile(dialect=connection.dialect))
                    connection.execute(text(f"ALTER TABLE {qualified(table.name)} ADD COLUMN {definition}"))
        connection.execute(text(f'ALTER TABLE {qualified("hour_types")} ALTER COLUMN "order" TYPE NUMERIC(20,6)'))
        connection.execute(text(f'ALTER TABLE {qualified("items")} ALTER COLUMN unit_cost SET DEFAULT 0'))
        old_key = {"resource_type", "key", "hour_type"}
        for constraint in inspector.get_unique_constraints("rate_cards", schema=schema):
            if set(constraint["column_names"]) == old_key:
                connection.execute(text(f'ALTER TABLE {qualified("rate_cards")} DROP CONSTRAINT {quote(constraint["name"])}'))
        constraints = inspector.get_unique_constraints("rate_cards", schema=schema)
        if not any(c["name"] == "uq_rate_card_effective_date" for c in constraints):
            connection.execute(text(f'ALTER TABLE {qualified("rate_cards")} ADD CONSTRAINT uq_rate_card_effective_date '
                                    'UNIQUE (resource_type, key, hour_type, effective_from)'))
        connection.execute(insert(migrations).values(id=migration_id))

    # Migration 003 is deliberately independent of 002: existing installations may
    # already have recorded 002 before project-roster support was introduced.
    if not migration_003_done:
        connection.execute(text(f'ALTER TABLE {qualified("employees")} ADD COLUMN IF NOT EXISTS person_id BIGINT'))
        connection.execute(text(f'ALTER TABLE {qualified("tasks")} ADD COLUMN IF NOT EXISTS lowest_level JSONB'))
        connection.execute(text(f'ALTER TABLE {qualified("erp_bu_config")} ALTER COLUMN default_expenditure_org DROP NOT NULL'))
        connection.execute(text(f'CREATE INDEX IF NOT EXISTS ix_project_team_employee ON {qualified("project_team_members")} (project_number, employee_number)'))
        connection.execute(text(f'CREATE INDEX IF NOT EXISTS ix_employee_person_id ON {qualified("employees")} (person_id)'))
        connection.execute(insert(migrations).values(id=roster_migration_id))

    delivery_migration_id = "004_cost_delivery"
    if connection.execute(migrations.select().where(migrations.c.id == delivery_migration_id)).first() is None:
        for table_name, names in {
            "erp_batches": ("worker_id", "lease_until"),
            "cost_transactions": ("check_batch_id", "oracle_status", "oracle_final_reference",
                                  "oracle_unprocessed_reference", "oracle_last_checked_at", "oracle_check_error"),
        }.items():
            for name in names:
                connection.execute(text(f"ALTER TABLE {qualified(table_name)} ADD COLUMN IF NOT EXISTS {quote(name)} TEXT"))
        connection.execute(text(f"CREATE INDEX IF NOT EXISTS ix_erp_batch_lease ON {qualified('erp_batches')} (status, lease_until)"))
        connection.execute(insert(migrations).values(id=delivery_migration_id))

    weekly_migration_id = "005_weekly_entries"
    if connection.execute(migrations.select().where(migrations.c.id == weekly_migration_id)).first() is None:
        transactions = qualified("transactions")
        weeks = qualified("weekly_entries")
        connection.execute(text(f"ALTER TABLE {transactions} ADD COLUMN IF NOT EXISTS weekly_entry_id TEXT REFERENCES {weeks}(id)"))
        connection.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_transactions_week_day ON {transactions} (weekly_entry_id, date)"))
        connection.execute(insert(migrations).values(id=weekly_migration_id))

    range_migration_id = "006_custom_entry_ranges"
    if connection.execute(migrations.select().where(migrations.c.id == range_migration_id)).first() is None:
        connection.execute(text(f"ALTER TABLE {qualified('weekly_entries')} ADD COLUMN IF NOT EXISTS range_end TEXT"))
        connection.execute(insert(migrations).values(id=range_migration_id))

    staffing_migration_id = "007_assignment_recovery_and_roster_order"
    if connection.execute(migrations.select().where(migrations.c.id == staffing_migration_id)).first() is None:
        additions = {"projects": ("roster_revision",), "oracle_team_assignment_attempts": (
            "employee_number", "oracle_project_id", "oracle_reference", "created_at", "lease_until", "dispatched_at", "settled_at",
        )}
        for table_name, names in additions.items():
            for name in names:
                column = metadata.tables[table_name].c[name]
                definition = str(CreateColumn(column).compile(dialect=connection.dialect))
                connection.execute(text(f"ALTER TABLE {qualified(table_name)} ADD COLUMN IF NOT EXISTS {definition}"))
        connection.execute(insert(migrations).values(id=staffing_migration_id))

    send_migration_id = "008_scheduled_cost_delivery"
    if connection.execute(migrations.select().where(migrations.c.id == send_migration_id)).first() is None:
        for table_name, fields in {
            "erp_batches": ("auto_send_run_id",),
            "cost_transactions": ("send_started_at", "auto_attempts", "auto_checks", "next_auto_at"),
        }.items():
            for field in fields:
                definition = str(CreateColumn(metadata.tables[table_name].c[field]).compile(dialect=connection.dialect))
                connection.execute(text(f"ALTER TABLE {qualified(table_name)} ADD COLUMN IF NOT EXISTS {definition}"))
        # Pre-upgrade claims cannot prove whether a POST started. The marker is
        # a hold for those rows, not an assertion of when they were sent.
        costs = qualified("cost_transactions")
        connection.execute(text(f"""UPDATE {costs}
            SET send_started_at = clock_timestamp(),
                status = CASE WHEN status = 'queued' THEN 'error' ELSE status END,
                oracle_status = 'unconfirmed'
            WHERE send_started_at IS NULL AND attempts > 0
                AND status IN ('queued', 'processing', 'error')
                AND oracle_unprocessed_reference IS NULL AND oracle_final_reference IS NULL
                AND oracle_status IS DISTINCT FROM 'needs_correction'
                AND coalesce(response #>> '{{body,UnprocessedTransactionReferenceId}}', '') !~ '^[1-9][0-9]*$'
                AND coalesce(response #>> '{{body,ExpenditureItemId}}', '') !~ '^[1-9][0-9]*$'
                AND coalesce(response #>> '{{parsed_issue,code}}', '') NOT IN (
                    'ORACLE_EXISTING_COST_REJECTED', 'ORACLE_COST_REJECTED',
                    'ORACLE_TEAM_UNAVAILABLE', 'ORACLE_ASSIGNMENT_CHANGED', 'COSTBRIDGE_RATE_MISSING'
                )"""))
        connection.execute(insert(migrations).values(id=send_migration_id))

    hour_migration_id = "009_custom_hour_types"
    if connection.execute(migrations.select().where(migrations.c.id == hour_migration_id)).first() is None:
        for field in ("active", "custom", "special_approval"):
            definition = str(CreateColumn(t.hour_types.c[field]).compile(dialect=connection.dialect))
            connection.execute(text(f'ALTER TABLE {qualified("hour_types")} ADD COLUMN IF NOT EXISTS {definition}'))
        connection.execute(insert(migrations).values(id=hour_migration_id))

    receipt_migration_id = "010_legacy_oracle_receipts"
    if connection.execute(migrations.select().where(migrations.c.id == receipt_migration_id)).first() is None:
        from backend.cost_delivery import cost_has_reference, response_reference

        costs = t.cost_transactions
        receipt = response_reference(costs.c.response, "UnprocessedTransactionReferenceId")
        final = response_reference(costs.c.response, "ExpenditureItemId")
        issue = costs.c.response[("parsed_issue", "code")].astext
        rejected = or_(costs.c.oracle_status == "needs_correction",
                       issue.in_(("ORACLE_EXISTING_COST_REJECTED", "ORACLE_COST_REJECTED")))
        must_check = costs.c.status.in_(("queued", "error"))
        connection.execute(update(costs).where(costs.c.kind == "project_cost", or_(
            costs.c.oracle_unprocessed_reference.is_(None) & receipt.is_not(None),
            costs.c.oracle_final_reference.is_(None) & final.is_not(None),
            (costs.c.status == "queued") & cost_has_reference(costs),
        )).values(
            oracle_unprocessed_reference=func.coalesce(costs.c.oracle_unprocessed_reference, receipt),
            oracle_final_reference=func.coalesce(costs.c.oracle_final_reference, final),
            status=case((costs.c.status == "queued", "error"), else_=costs.c.status),
            oracle_status=case(
                (must_check & rejected, "needs_correction"), (must_check, "unconfirmed"),
                else_=costs.c.oracle_status,
            ),
        ))
        connection.execute(insert(migrations).values(id=receipt_migration_id))

    material_price_migration = "011_material_prices_distinguish_missing"
    if connection.execute(migrations.select().where(migrations.c.id == material_price_migration)).first() is None:
        items = qualified("items")
        connection.execute(text(f"ALTER TABLE {items} ALTER COLUMN unit_cost DROP DEFAULT, ALTER COLUMN unit_cost DROP NOT NULL"))
        # Older item records cannot distinguish an entered zero from the old default.
        # Approved lines keep their original pricing snapshots.
        connection.execute(update(t.items).where(t.items.c.unit_cost == 0).values(unit_cost=None))
        connection.execute(insert(migrations).values(id=material_price_migration))

    repair_migration = "012_proven_unsent_legacy_costs"
    if connection.execute(migrations.select().where(migrations.c.id == repair_migration)).first() is None:
        from backend.cost_delivery import cost_has_reference
        from backend.core import audit_row, now_iso

        cost = t.cost_transactions
        response = cost.c.response
        issue = response[("parsed_issue", "code")].astext
        # A single recorded refusal or local validation failure is evidence only
        # when there is no receipt, connection ambiguity or reference conflict.
        repaired = connection.execute(update(cost).where(
            cost.c.kind == "project_cost", cost.c.status == "error", cost.c.oracle_status == "unconfirmed",
            cost.c.attempts == 1, cost.c.check_batch_id.is_(None), cost.c.send_started_at.is_not(None),
            ~cost_has_reference(cost), response["outcome_unknown"].astext.is_distinct_from("true"),
            response["reference_conflict"].astext.is_distinct_from("true"),
            or_(response["proven_unsent"].astext == "true", and_(
                response["status"].astext.in_(("400", "401", "403", "404", "405", "415", "422")),
                issue.in_(("INVALID_COST_LINE", "ORACLE_ERROR", "PJC_AWARD_NOT_PROVIDED", "PJC_FS_NOT_PROVIDED",
                           "PJC_AWARD_REQUIRED", "PJC_INVALID_TASK", "PJC_TXN_EXP_ITEM_DATE")),
            )),
        ).values(send_started_at=None, oracle_status="needs_attention", next_auto_at=None)
            .returning(cost.c.id, cost.c.batch_id, issue.label("issue"))).mappings().all()
        if repaired:
            connection.execute(insert(t.audit), [audit_row("cost_transaction", row["id"],
                "Legacy hold cleared after a recorded pre-staging refusal", {"name": "CostBridge upgrade"},
                {"batch_id": row["batch_id"], "issue": row["issue"]}, at=now_iso()) for row in repaired])
        connection.execute(insert(migrations).values(id=repair_migration))

    owner_migration = "013_assignment_attempt_owner"
    if connection.execute(migrations.select().where(migrations.c.id == owner_migration)).first() is None:
        connection.execute(text(f"ALTER TABLE {qualified('oracle_team_assignment_attempts')} ADD COLUMN IF NOT EXISTS created_by_id TEXT"))
        connection.execute(insert(migrations).values(id=owner_migration))

    settle_migration = "014_cost_send_settlement"
    if connection.execute(migrations.select().where(migrations.c.id == settle_migration)).first() is None:
        for name in ("send_finished_at", "send_account"):
            definition = str(CreateColumn(t.cost_transactions.c[name]).compile(dialect=connection.dialect))
            connection.execute(text(f"ALTER TABLE {qualified('cost_transactions')} ADD COLUMN IF NOT EXISTS {definition}"))
        connection.execute(insert(migrations).values(id=settle_migration))

    units_migration = "015_resource_business_units"
    if connection.execute(migrations.select().where(migrations.c.id == units_migration)).first() is None:
        for entity in ("equipment", "items"):
            connection.execute(text(f'ALTER TABLE {qualified(entity)} ADD COLUMN IF NOT EXISTS business_unit_name TEXT'))
        connection.execute(insert(migrations).values(id=units_migration))

    oauth_migration = "016_oracle_scheduled_identity"
    if connection.execute(migrations.select().where(migrations.c.id == oauth_migration)).first() is None:
        for table_name, columns in {
            "erp_auto_send_preferences": ("oracle_user", "oracle_origin"),
            "erp_auto_send_worker": ("auth_mode", "oracle_origin"),
            "cost_transactions": ("send_mode",),
        }.items():
            for name in columns:
                definition = str(CreateColumn(metadata.tables[table_name].c[name]).compile(dialect=connection.dialect))
                connection.execute(text(f"ALTER TABLE {qualified(table_name)} ADD COLUMN IF NOT EXISTS {definition}"))
        connection.execute(insert(migrations).values(id=oauth_migration))

    backlog_migration = "017_oracle_scheduled_backlog"
    if connection.execute(migrations.select().where(migrations.c.id == backlog_migration)).first() is None:
        for table, name in ((t.erp_auto_send_preferences, "include_existing"), (t.cost_transactions, "oracle_target_origin")):
            definition = str(CreateColumn(table.c[name]).compile(dialect=connection.dialect))
            connection.execute(text(f"ALTER TABLE {qualified(table.name)} ADD COLUMN IF NOT EXISTS {definition}"))
        connection.execute(insert(migrations).values(id=backlog_migration))

    personal_sender_migration = "018_oracle_personal_sender"
    if connection.execute(migrations.select().where(migrations.c.id == personal_sender_migration)).first() is None:
        pref = t.erp_auto_send_preferences
        definition = str(CreateColumn(pref.c.auth_mode).compile(dialect=connection.dialect))
        connection.execute(text(f"ALTER TABLE {qualified(pref.name)} ADD COLUMN IF NOT EXISTS {definition}"))
        connection.execute(pref.update().where(pref.c.oracle_user.is_not(None), pref.c.auth_mode == "service")
                           .values(auth_mode="user_assertion"))
        connection.execute(text(f"ALTER TABLE {qualified('sessions')} ADD COLUMN IF NOT EXISTS oracle_origin TEXT"))
        connection.execute(insert(migrations).values(id=personal_sender_migration))

    sso_migration = "019_oracle_interactive_sso"
    if connection.execute(migrations.select().where(migrations.c.id == sso_migration)).first() is None:
        connection.execute(text(f"ALTER TABLE {qualified('sessions')} ADD COLUMN IF NOT EXISTS oidc_issuer TEXT"))
        connection.execute(insert(migrations).values(id=sso_migration))

    baseline_migration = "020_plan_baseline_details"
    if connection.execute(migrations.select().where(migrations.c.id == baseline_migration)).first() is None:
        connection.execute(text(f"ALTER TABLE {qualified('plan_cost_baselines')} ADD COLUMN IF NOT EXISTS details JSONB"))
        connection.execute(insert(migrations).values(id=baseline_migration))
