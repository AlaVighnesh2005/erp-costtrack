"""Time-limited Oracle credentials scoped to a user's opt-in scheduling."""

from datetime import timedelta, timezone
import json

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from backend import auth_tokens as at
from backend.core import ACTIVE, IN_ENV, db, new_id, tables

PERSONAL_MODE = "personal"
CONNECTION_TTL = timedelta(days=7)


def _context(connection):
    return json.dumps([connection["id"], connection["user_id"], connection["oracle_user"],
                       connection["oracle_origin"], connection["expires_at"].astimezone(timezone.utc).isoformat()])


def connection_query(user_id, oracle_user, origin):
    table = tables.erp_auto_send_connections
    return select(table).where(table.c.user_id == user_id, func.lower(table.c.oracle_user) == func.lower(oracle_user),
                               table.c.oracle_origin == origin, table.c.expires_at > func.now())


async def save_connection(user_id, oracle_user, origin, password, now):
    connection = {"id": new_id(), "user_id": user_id, "oracle_user": oracle_user,
                  "oracle_origin": origin, "expires_at": now + CONNECTION_TTL}
    connection["enc_cred"] = at.encrypt_secret(password, _context(connection), purpose="scheduled")
    table = tables.erp_auto_send_connections
    statement = insert(table).values(**connection)
    await db.execute(statement.on_conflict_do_update(index_elements=[table.c.user_id],
        set_={key: statement.excluded[key] for key in connection if key != "user_id"}))


def open_connection(connection):
    return at.Secret(at.decrypt_secret(connection["enc_cred"], _context(connection), purpose="scheduled"))


async def revoke_connection(user_id, connection_id=None):
    table = tables.erp_auto_send_connections
    conditions = [table.c.user_id == user_id]
    if connection_id is not None:
        conditions.append(table.c.id == connection_id)
    await db.execute(delete(table).where(*conditions))


def opted_in(user_id, username, origin, *, permitted=False):
    pref = tables.erp_auto_send_preferences
    statement = select(pref.c.id).where(pref.c.user_id == user_id, func.lower(pref.c.oracle_user) == func.lower(username),
        pref.c.oracle_origin == origin, pref.c.auth_mode == PERSONAL_MODE, pref.c.enabled.is_(True))
    if permitted:
        policy = tables.erp_auto_send_projects
        statement = statement.join(policy, policy.c.project_number == pref.c.project_number).where(policy.c.enabled.is_(True))
    return statement.correlate(tables.erp_auto_send_connections).exists()


async def prune_connections():
    table, users = tables.erp_auto_send_connections, tables.users
    active = select(users.c.user_id).where(users.c.user_id == table.c.user_id, users.c.role.in_(ACTIVE), *IN_ENV).exists()
    await db.execute(delete(table).where((table.c.expires_at <= func.now()) | ~active))
