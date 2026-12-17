from sqlalchemy import select, insert, update, delete, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import wraps

import requests
import httpx
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

if os.environ.get("PYTHON_DOTENV_DISABLED") != "1":
    load_dotenv(Path(__file__).parent / ".env")
    load_dotenv(Path(__file__).parent / ".env.local", override=False)

try:
    from backend.clerk_auth import require_user
    from backend.database import Database, t as tables
    from backend import auth_tokens as at
except ModuleNotFoundError:
    from clerk_auth import require_user
    from database import Database, t as tables
    import auth_tokens as at

db = Database(os.environ["DATABASE_URL"])

# Highest first; "pending" has no access until an admin assigns a role.
ROLES = ["admin", "master_data_admin", "cost_controller", "project_manager", "store_manager", "foreman", "pending"]
DEFAULT_ROLE = "pending"
RETIRED_ROLES = {}
RANK = {r: len(ROLES) - i for i, r in enumerate(ROLES)}
ACTIVE = [r for r in ROLES if r != "pending"]

ENV = "live" if os.environ.get("CLERK_PUBLISHABLE_KEY", "").startswith("pk_live_") else "preview"
IN_ENV = [or_(tables.users.c.env == ENV, tables.users.c.env.is_(None))]


async def database_transaction():
    async with db.transaction():
        yield


def database_unit(handler):
    """Share one short DB transaction after auth; use only for DB-only handlers."""
    @wraps(handler)
    async def wrapped(*args, **kwargs):
        async with db.transaction():
            return await handler(*args, **kwargs)
    return wrapped


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def effective_role(role) -> str:
    role = RETIRED_ROLES.get(role, role)
    return role if role in ROLES else DEFAULT_ROLE


def _clerk_profile(user_id: str) -> dict:
    """One Clerk lookup on first sign-in: name, email and whether it's a verified admin email."""
    admins = {e.strip().lower() for e in os.environ.get("ADMIN_EMAIL", "").split(",") if e.strip()}
    r = requests.get(f"https://api.clerk.com/v1/users/{user_id}", timeout=10,
                     headers={"Authorization": f"Bearer {os.environ['CLERK_SECRET_KEY']}", "User-Agent": "emergent-app"})
    r.raise_for_status()
    data = r.json()
    emails = data.get("email_addresses", [])
    is_admin = any(e["email_address"].lower() in admins and (e.get("verification") or {}).get("status") == "verified" for e in emails)
    email = emails[0]["email_address"] if emails else ""
    name = " ".join(x for x in [data.get("first_name"), data.get("last_name")] if x) or email.split("@")[0]
    return {"is_admin": is_admin, "email": email, "name": name}


log = logging.getLogger("costbridge.auth")


# --------------------------------------------------------------------------------------------- sessions
def _cookie_settings() -> dict:
    """Secure by default. Local plain-http development: COOKIE_SECURE=0.
    Frontend on a different *site* than the API: COOKIE_SAMESITE=none (requires Secure)."""
    samesite = os.environ.get("COOKIE_SAMESITE", "lax").lower()
    secure = os.environ.get("COOKIE_SECURE", "1") != "0"
    if samesite == "none" and not secure:
        raise RuntimeError("COOKIE_SAMESITE=none requires COOKIE_SECURE=1")
    return {"httponly": True, "secure": secure, "samesite": samesite, "path": "/"}


def set_session_cookie(response: Response, jwt_token: str, *, oidc=False) -> None:
    settings = {"httponly": True, "secure": True, "samesite": "lax", "path": "/"} if oidc else _cookie_settings()
    response.set_cookie(at.COOKIE_NAME, jwt_token, max_age=at.ACCESS_TTL, **settings)


def clear_session_cookie(response: Response) -> None:
    s = _cookie_settings()
    response.delete_cookie(at.COOKIE_NAME, path=s["path"], secure=s["secure"], httponly=True, samesite=s["samesite"])


async def create_session(user_id: str, oracle_user: str, credential: str, ip: str | None,
                         user_agent: str | None, *, oracle_origin: str | None = None,
                         oidc_issuer: str | None = None, access_expires_at: datetime | None = None) -> tuple[str, str]:
    """Persist a login session; returns (session_id, access_jwt)."""
    sid = at.new_session_id()
    now = datetime.now(timezone.utc)
    await db.execute(delete(tables.sessions).where(tables.sessions.c.expires_at < now.isoformat()))   # opportunistic GC
    expires_at = now + timedelta(seconds=at.ABSOLUTE_TTL)
    if access_expires_at is not None:
        expires_at = min(expires_at, access_expires_at)
    await db.execute(insert(tables.sessions).values(
        sid=sid, user_id=user_id, oracle_user=oracle_user, oracle_origin=oracle_origin,
        oidc_issuer=oidc_issuer, enc_cred=at.encrypt_secret(credential, sid, purpose="oidc" if oidc_issuer else "aes"),
        created_at=now.isoformat(), last_seen=now.isoformat(),
        expires_at=expires_at.isoformat(),
        ip=ip, user_agent=(user_agent or "")[:300]))
    return sid, at.issue_access_token(user_id, sid)


async def revoke_session(sid: str) -> None:
    await db.execute(update(tables.sessions).where(tables.sessions.c.sid == sid, tables.sessions.c.revoked_at.is_(None))
                     .values(revoked_at=now_iso(), enc_cred=None))


def oracle_sso_enabled() -> bool:
    return os.getenv("ORACLE_OIDC_ENABLED") == "1"


def oracle_password_login_enabled() -> bool:
    return os.getenv("ORACLE_PASSWORD_LOGIN_ENABLED", "0" if oracle_sso_enabled() else "1") == "1"


def oracle_sso_provider():
    from backend.oracle_scheduled_auth import https_origin

    issuer = os.getenv("ORACLE_OIDC_ISSUER", "").strip()
    issuer_origin = https_origin(issuer)
    domain = https_origin(os.getenv("ORACLE_OIDC_DOMAIN", "").strip() or issuer)
    # A shared Oracle issuer serves many domains. Keep bindings local to the configured tenant.
    provider_key = issuer if domain == issuer_origin else f"{domain}|{issuer}"
    return domain, issuer, provider_key


def current_sso_issuer(issuer) -> bool:
    if not oracle_sso_enabled():
        return False
    try:
        _, _, provider_key = oracle_sso_provider()
    except ValueError:
        return False
    return issuer == provider_key


def _allowed_origins() -> set[str]:
    return {o.strip().rstrip("/") for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"}


def _enforce_csrf(request: Request, sid: str) -> None:
    """Cookie-authenticated, state-changing requests need (a) a matching Origin and (b) the per-session CSRF token."""
    if request.method in at.SAFE_METHODS:
        return
    origin = request.headers.get("origin")
    allowed = _allowed_origins()
    if origin and allowed and origin.rstrip("/") not in allowed:
        raise HTTPException(403, "Origin not allowed")
    if not at.verify_csrf(sid, request.headers.get(at.CSRF_HEADER)):
        raise HTTPException(403, "CSRF token missing or invalid")


def _extract_token(request: Request) -> tuple[str | None, bool]:
    """(token, came_from_cookie). Clerk JWTs also arrive as Bearer tokens; they are told apart by the issuer."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), False
    cookie = request.cookies.get(at.COOKIE_NAME)
    return (cookie, True) if cookie else (None, False)


async def _member_from_session(request: Request, response: Response, token: str, from_cookie: bool) -> dict | None:
    """Returns the member for one of OUR tokens, None if the token is not ours (e.g. a Clerk token),
    and raises 401 for ours-but-invalid."""
    try:
        claims = at.decode_access_token(token)
    except at.AuthError as exc:
        if str(exc) in ("InvalidIssuerError", "InvalidAudienceError", "DecodeError", "InvalidSignatureError", "InvalidAlgorithmError") and not from_cookie:
            return None                      # not a CostBridge token -> let the Clerk branch try
        raise HTTPException(401, "Session expired or invalid")
    if from_cookie:
        _enforce_csrf(request, claims["sid"])
    # Read the live session and role together. Do not cache either: revocation
    # and permission changes must apply to the next request.
    sess = await db.one(select(tables.sessions, *[
        column.label("member_" + column.name) for column in tables.users.c
    ]).select_from(tables.sessions.outerjoin(tables.users,
        tables.sessions.c.user_id == tables.users.c.user_id)).where(tables.sessions.c.sid == claims["sid"]))
    now = datetime.now(timezone.utc)
    if (not sess or sess["user_id"] != claims["sub"] or sess.get("revoked_at")
            or datetime.fromisoformat(sess["expires_at"]) <= now):
        raise HTTPException(401, "Session expired or invalid")
    issuer = sess.get("oidc_issuer")
    if issuer:
        from backend.oracle_scheduled_auth import configured_oracle_origin

        if (not from_cookie or not current_sso_issuer(issuer) or not sess.get("oracle_origin")
                or sess["oracle_origin"] != configured_oracle_origin()):
            raise HTTPException(401, "Session expired or invalid")
        endpoint = request.scope.get("endpoint")
        if (effective_role(sess.get("member_role")) == DEFAULT_ROLE
                and getattr(endpoint, "__name__", "") not in {"me", "bootstrap", "logout"}):
            raise HTTPException(403, "Awaiting access")
        if request.method not in at.SAFE_METHODS and request.headers.get("origin") != os.getenv("ORACLE_OIDC_APP_ORIGIN"):
            raise HTTPException(403, "Origin not allowed")
    elif not oracle_password_login_enabled():
        raise HTTPException(401, "Session expired or invalid")
    member = {column.name: sess["member_" + column.name] for column in tables.users.c}
    if not member.get("user_id"):
        raise HTTPException(401, "Unknown user")
    try:
        encrypted = sess.get("enc_cred")
        secret = at.Secret(at.decrypt_secret(encrypted, sess["sid"], purpose="oidc" if issuer else "aes")) if encrypted else None
    except at.AuthError:
        raise HTTPException(401, "Session expired or invalid")
    if at.token_needs_refresh(claims):          # sliding idle timeout: re-issue while the user is active
        token = at.issue_access_token(claims["sub"], claims["sid"])
        set_session_cookie(response, token, oidc=bool(issuer))
        await db.execute(update(tables.sessions).where(tables.sessions.c.sid == sess["sid"]).values(last_seen=now.isoformat()))
    # Explicit API bearer clients can read their renewed token. Cookie clients
    # receive session credentials exclusively through Set-Cookie.
    if not from_cookie:
        response.headers[at.TOKEN_HEADER] = token
    response.headers["Cache-Control"] = "no-store"
    return {**member, "env": ENV, "role": effective_role(member["role"]), "auth": "oracle", "sid": sess["sid"],
            "oracle_user": sess.get("oracle_user"), "_oracle_origin": sess.get("oracle_origin"),
            "_oracle_secret": None if issuer else secret,
            "_oidc_issuer": issuer, "_oracle_access_token": secret if issuer else None}


def service_credentials() -> tuple[str, at.Secret] | None:
    """Optional integration user for Clerk-authenticated users. Explicit env only; there is no default in code."""
    user, pw = os.environ.get("ORACLE_SERVICE_USER"), os.environ.get("ORACLE_SERVICE_PASSWORD")
    return (user, at.Secret(pw)) if user and pw else None


def oracle_creds(member: dict) -> tuple[str, str]:
    """Basic credentials for the existing password and integration paths."""
    if member.get("_oidc_issuer"):
        raise HTTPException(401, "This action requires a delegated Oracle connection.")
    secret = member.get("_oracle_secret")
    user = member.get("oracle_user")
    if secret is None or not user:
        svc = service_credentials()
        if svc is None:
            raise HTTPException(401, "Sign in with your Oracle Fusion account to use this feature")
        user, secret = svc
    return user, secret.reveal()


class OracleDelegationEnded(HTTPException):
    def __init__(self):
        super().__init__(401, "Oracle sign-in expired or changed. Reopen CostBridge from Oracle.")


class DelegatedOracleAuth(httpx.Auth):
    def __init__(self, member, origin):
        self.member = member
        self.origin = origin

    async def async_auth_flow(self, request):
        member = self.member
        if (str(request.url.copy_with(path="/", query=None, fragment=None)).rstrip("/") != self.origin
                or not current_sso_issuer(member["_oidc_issuer"])):
            raise OracleDelegationEnded()
        sessions, users = tables.sessions, tables.users
        async with db.transaction(independent=True):
            saved = await db.one(select(sessions.c.expires_at, users.c.role)
                .join(users, users.c.user_id == sessions.c.user_id).where(
                    sessions.c.sid == member["sid"], sessions.c.user_id == member["user_id"],
                    sessions.c.revoked_at.is_(None), sessions.c.oracle_origin == self.origin,
                    sessions.c.oidc_issuer == member["_oidc_issuer"]))
        if (not saved or effective_role(saved["role"]) != member["role"]
                or datetime.fromisoformat(saved["expires_at"]) <= datetime.now(timezone.utc)):
            raise OracleDelegationEnded()
        request.headers["Authorization"] = f'Bearer {member["_oracle_access_token"].reveal()}'
        yield request


def delegated_oracle_adapter(member):
    from backend.erp import OracleFusionAdapter
    from backend.oracle_scheduled_auth import configured_oracle_origin

    origin = configured_oracle_origin()
    if (not origin or member.get("_oracle_origin") != origin or not member.get("_oracle_access_token")
            or not member.get("oracle_user") or member.get("role") not in ACTIVE):
        raise OracleDelegationEnded()
    return OracleFusionAdapter(origin, member["oracle_user"], request_auth=DelegatedOracleAuth(member, origin),
                               trust_env=False)


def public_member(member: dict) -> dict:
    """Allow-list for anything that is sent to the browser. Never serialise the raw member dict."""
    keys = ("user_id", "name", "email", "role", "env", "created_at")
    out = {k: member.get(k) for k in keys}
    out["auth"] = member.get("auth", "clerk")
    if member.get("_oidc_issuer"):
        out["oracle_sso"] = True
    out["oracle_user"] = member.get("oracle_user") if member.get("auth") == "oracle" else None
    if member.get("sid"):
        out["csrf_token"] = at.csrf_token_for(member["sid"])
    return out


async def current_member(request: Request, response: Response) -> dict:
    token, from_cookie = _extract_token(request)
    if not token:
        raise HTTPException(401, "Not signed in")

    # 1. CostBridge session JWT (Oracle sign-in): cookie (+CSRF) or Bearer
    member = await _member_from_session(request, response, token, from_cookie)
    if member is not None:
        return member

    # 2. Clerk
    if os.environ.get("CLERK_SECRET_KEY"):
        try:
            verifier = request.app.dependency_overrides.get(require_user, require_user)   # lets tests swap the Clerk verifier
            user = verifier(request)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(401, "Not signed in")
        uid = user["user_id"]
        member = await db.one(select(tables.users).where(tables.users.c['user_id'] == uid))
        if member is None or not member.get("role"):
            prof = await run_in_threadpool(_clerk_profile, uid)
            role = "admin" if prof["is_admin"] else DEFAULT_ROLE
            await db.execute(update(tables.users).where(tables.users.c.user_id == uid,
                             or_(tables.users.c.role.is_(None), tables.users.c.role == "")).values(role=role))
            await db.execute(pg_insert(tables.users).values(user_id=uid, role=role, email=prof["email"],
                             name=prof["name"], created_at=now_iso()).on_conflict_do_nothing(index_elements=["user_id"]))
            member = await db.one(select(tables.users).where(tables.users.c.user_id == uid))
        if member.get("env") != ENV:
            await db.execute(update(tables.users).where(tables.users.c['user_id'] == uid).values({'env': ENV}))
        svc = service_credentials()
        return {**member, "env": ENV, "role": effective_role(member["role"]), "auth": "clerk",
                "oracle_user": svc[0] if svc else None, "_oracle_secret": svc[1] if svc else None}

    raise HTTPException(401, "Not signed in")


def require_role(*roles: str):
    async def check(member: dict = Depends(current_member)) -> dict:
        if member["role"] not in roles:
            raise HTTPException(status_code=403, detail="Not allowed")
        return member
    return check


def audit_row(entity: str, entity_id: str, action: str, member: dict, detail: dict | None = None, *, at: str | None = None) -> dict:
    return {"id": new_id(), "entity": entity, "entity_id": entity_id, "action": action,
            "by": member.get("name") or member.get("email"), "by_id": member.get("user_id"),
            "role": member.get("role"), "at": at or now_iso(), "detail": detail or {}}


async def audit(entity: str, entity_id: str, action: str, member: dict, detail: dict | None = None, *, at: str | None = None):
    await db.execute(insert(tables.audit).values(audit_row(entity, entity_id, action, member, detail, at=at)))
