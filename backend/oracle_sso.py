"""Interactive Oracle sign-in. Fusion API credentials stay in the web session."""

import base64
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from starlette.responses import JSONResponse, RedirectResponse

from backend import auth_tokens as auth
from backend.core import (DEFAULT_ROLE, audit, create_session, db, effective_role, now_iso,
                          oracle_password_login_enabled, oracle_sso_enabled, oracle_sso_provider, revoke_session,
                          set_session_cookie, tables)
from backend.oracle_scheduled_auth import configured_oracle_origin, https_origin


router = APIRouter(prefix="/api/auth/oracle-sso")
START = "/api/auth/oracle-sso/start"
LAUNCH = "/api/auth/oracle-sso/launch"
CALLBACK = "/api/auth/oracle-sso/callback"
BROWSER_COOKIE = "__Host-cb_oidc"
LAUNCH_STATE_PREFIX = "fusion."
ATTEMPT_TTL = 600
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                   "Content-Security-Policy": "frame-ancestors 'none'"}


class CallbackAccessLogFilter(logging.Filter):
    def filter(self, record):
        # Uvicorn includes the request query in the second argument.
        if isinstance(record.args, tuple) and len(record.args) == 5:
            address, method, target, version, status = record.args
            if isinstance(target, str):
                path = target.partition("?")[0]
                if path in {LAUNCH, CALLBACK}:
                    record.args = (address, method, path, version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(CallbackAccessLogFilter())


class SsoError(Exception):
    pass


@dataclass(frozen=True)
class SsoConfig:
    domain: str
    issuer: str
    provider_key: str
    app_origin: str
    fusion_origin: str
    client_id: str
    scope: str
    audience: str
    key_id: str
    key_file: str
    username_claim: str
    links: dict

    @property
    def redirect_uri(self):
        return self.app_origin + CALLBACK

    def hash_state(self, state):
        return digest(json.dumps([self.provider_key, self.client_id, self.redirect_uri, self.fusion_origin, state]))


def config():
    domain, issuer, provider_key = oracle_sso_provider()
    app_origin = os.getenv("ORACLE_OIDC_APP_ORIGIN", "")
    fusion_origin = configured_oracle_origin()
    client_id, scope, audience, key_id, key_file = (
        os.getenv("ORACLE_OIDC_" + suffix, "").strip()
        for suffix in ("CLIENT_ID", "FUSION_SCOPE", "FUSION_AUDIENCE", "KEY_ID", "KEY_FILE")
    )
    links = json.loads(os.getenv("ORACLE_OIDC_ACCOUNT_LINKS", "{}"))
    if (app_origin != https_origin(app_origin) or not fusion_origin
            or not all([client_id, scope, audience, key_id, key_file])
            or any(char.isspace() for char in scope) or scope in {"openid", "profile", "email", "offline_access"}
            or not isinstance(links, dict) or any(
                not isinstance(value, str) or not auth.USERNAME_RE.fullmatch(value) for value in links.values()
            ) or len({value.lower() for value in links.values()}) != len(links)):
        raise SsoError("invalid configuration")
    return SsoConfig(domain, issuer, provider_key, app_origin, fusion_origin, client_id, scope, audience, key_id,
                     key_file, os.getenv("ORACLE_OIDC_USERNAME_CLAIM", "sub").strip(), links)


def digest(value):
    return sha256(value.encode()).hexdigest()


def private_response(detail, status_code):
    return JSONResponse({"detail": detail}, status_code=status_code, headers=PRIVATE_HEADERS)


def client():
    return httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False)


def trusted_endpoint(settings, url):
    if not isinstance(url, str):
        raise SsoError("missing provider endpoint")
    destination = httpx.URL(url)
    origin = destination.copy_with(path="/", query=None, fragment=None)
    if str(origin).rstrip("/") != settings.domain or destination.userinfo or destination.query or destination.fragment:
        raise SsoError("untrusted provider endpoint")
    return str(destination)


async def discover(http, settings):
    response = await http.get(settings.domain + "/.well-known/openid-configuration")
    response.raise_for_status()
    metadata = response.json()
    if (not isinstance(metadata, dict) or metadata.get("issuer") != settings.issuer
            or "S256" not in (metadata.get("code_challenge_methods_supported") or [])):
        raise SsoError("expected issuer and S256 discovery")
    return {key: trusted_endpoint(settings, metadata.get(key))
            for key in ("authorization_endpoint", "token_endpoint", "jwks_uri")}


def client_assertion(settings):
    key = load_pem_private_key(Path(settings.key_file).read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise SsoError("invalid signing key")
    issued = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode({"iss": settings.client_id, "sub": settings.client_id,
                       "aud": [settings.domain + "/", "https://identity.oraclecloud.com/"],
                       "iat": issued, "exp": issued + 120, "jti": secrets.token_urlsafe(24)},
                      key, algorithm="RS256", headers={"kid": settings.key_id})


def verify_jwt(token, keys, settings, audience, required):
    if not isinstance(token, str) or len(token) > 32000:
        raise SsoError("invalid token")
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise SsoError("unsupported signing key")
    matches = [entry for entry in keys if isinstance(entry, dict) and entry.get("kid") == kid
               and entry.get("kty") == "RSA" and entry.get("use", "sig") == "sig"
               and entry.get("alg", "RS256") == "RS256"]
    if len(matches) != 1:
        raise SsoError("untrusted signing key")
    key = jwt.PyJWK.from_dict(matches[0], algorithm="RS256").key
    if key.key_size < 2048:
        raise SsoError("unsupported signing key")
    return jwt.decode(token, key, algorithms=["RS256"], issuer=settings.issuer, audience=audience,
                      options={"require": required})


def verify_tokens(body, keys, settings, nonce):
    if not isinstance(body, dict) or str(body.get("token_type", "")).lower() != "bearer" or not isinstance(keys, list):
        raise SsoError("invalid provider response")
    identity = verify_jwt(body.get("id_token"), keys, settings, settings.client_id,
                          ["iss", "aud", "exp", "iat", "sub", "nonce", "user_id"])
    if (identity["aud"] not in (settings.client_id, [settings.client_id])
            or identity.get("azp", settings.client_id) != settings.client_id
            or not isinstance(identity["nonce"], str) or not hmac.compare_digest(identity["nonce"].encode(), nonce.encode())):
        raise SsoError("invalid identity binding")
    access = verify_jwt(body.get("access_token"), keys, settings, settings.audience,
                        ["iss", "aud", "exp", "iat", "sub_type", "client_id", "user_id", "scope"])
    if (access["sub_type"] != "user" or access["client_id"] != settings.client_id
            or not isinstance(identity["user_id"], str) or not identity["user_id"] or len(identity["user_id"]) > 255
            or access["user_id"] != identity["user_id"]
            or not isinstance(access["scope"], str)
            or settings.scope not in access["scope"].split()
            or not set(access["scope"].split()) <= {settings.scope, "openid", "profile"}):
        raise SsoError("invalid delegated token")
    username = identity.get(settings.username_claim)
    if (not isinstance(username, str) or not auth.USERNAME_RE.fullmatch(username)
            or not identity["sub"] or len(identity["sub"]) > 255):
        raise SsoError("invalid Oracle identity")
    return identity, username, datetime.fromtimestamp(access["exp"], timezone.utc)


async def exchange(settings, code, attempt):
    async with client() as http:
        metadata = await discover(http, settings)
        response = await http.post(metadata["token_endpoint"], data={
            "grant_type": "authorization_code", "client_id": settings.client_id,
            "code": code, "redirect_uri": settings.redirect_uri,
            "code_verifier": auth.decrypt_secret(attempt["encrypted_verifier"], attempt["state_hash"], purpose="oidc"),
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": client_assertion(settings),
        })
        response.raise_for_status()
        body = response.json()
        jwks = await http.get(metadata["jwks_uri"])
        jwks.raise_for_status()
        keys = jwks.json()
    identity, username, expires = verify_tokens(body, keys.get("keys") if isinstance(keys, dict) else None,
                                               settings, attempt["nonce"])
    return identity, username, body["access_token"], expires


async def resolve_account(settings, identity, username):
    accounts, users = tables.oracle_sso_accounts, tables.users
    issuer, subject, directory_user_id = settings.provider_key, identity["sub"], identity["user_id"]
    match = select(accounts).where(accounts.c.issuer == issuer, accounts.c.subject == subject,
                                   accounts.c.fusion_origin == settings.fusion_origin)
    account = await db.one(match)
    link = settings.links.get(directory_user_id)
    target = f"oracle_{link.lower()}" if link else "sso_" + digest(json.dumps([issuer, settings.fusion_origin, subject]))
    if not account:
        if link:
            if link.lower() != username.lower() or not await db.one(select(users.c.user_id).where(users.c.user_id == target)):
                raise SsoError("approved account did not match")
        else:
            name = identity.get("name")
            await db.execute(insert(users).values(user_id=target, role=DEFAULT_ROLE,
                name=name[:200] if isinstance(name, str) and name.strip() else username,
                created_at=now_iso()).on_conflict_do_nothing(index_elements=["user_id"]))
        await db.execute(insert(accounts).values(issuer=issuer, subject=subject, fusion_origin=settings.fusion_origin,
            directory_user_id=directory_user_id, oracle_user=username, user_id=target).on_conflict_do_nothing())
        account = await db.one(match)
    if (not account or account["directory_user_id"] != directory_user_id
            or account["user_id"] != target or account["oracle_user"].lower() != username.lower()):
        raise SsoError("account binding changed")
    return await db.one(select(users).where(users.c.user_id == account["user_id"]))


async def establish_session(settings, identity, username, credential, expires, request, response):
    async with db.transaction():
        account = await resolve_account(settings, identity, username)
        if not account:
            raise SsoError("account unavailable")
        previous = request.cookies.get(auth.COOKIE_NAME)
        if previous:
            try:
                claims = auth.decode_access_token(previous)
            except auth.AuthError:
                pass
            else:
                await revoke_session(claims["sid"])
        _, cookie = await create_session(account["user_id"], username, credential,
            request.client.host if request.client else None, request.headers.get("user-agent"),
            oracle_origin=settings.fusion_origin, oidc_issuer=settings.provider_key, access_expires_at=expires)
        await audit("auth", account["user_id"], "Oracle SSO login",
                    {**account, "role": effective_role(account["role"])})
    set_session_cookie(response, cookie, oidc=True)


@router.get("/config")
async def sign_in_config():
    return JSONResponse({"oracle_sso": oracle_sso_enabled(), "password": oracle_password_login_enabled()},
                        headers=PRIVATE_HEADERS)


@router.get("/start")
@router.get("/launch")
async def start(request: Request):
    if not oracle_sso_enabled():
        return private_response("Oracle single sign-on is not enabled.", 404)
    launched_from_fusion = request.url.path == LAUNCH
    if launched_from_fusion and request.url.query:
        return private_response("Use the CostBridge launcher URL without any parameters.", 400)
    try:
        settings = config()
        async with client() as http:
            metadata = await discover(http, settings)
    except (SsoError, TypeError, ValueError, httpx.HTTPError, httpx.InvalidURL):
        return private_response("Oracle single sign-on is unavailable. Contact your CostBridge administrator.", 503)
    state, browser, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(4))
    if launched_from_fusion:
        state = LAUNCH_STATE_PREFIX + state
    state_hash = settings.hash_state(state)
    now = datetime.now(timezone.utc)
    async with db.transaction():
        await db.execute(delete(tables.oracle_sso_attempts).where(tables.oracle_sso_attempts.c.expires_at <= now))
        await db.execute(insert(tables.oracle_sso_attempts).values(state_hash=state_hash,
            browser_hash=digest(browser), encrypted_verifier=auth.encrypt_secret(verifier, state_hash, purpose="oidc"),
            nonce=nonce, expires_at=now + timedelta(seconds=ATTEMPT_TTL)))
    params = {"response_type": "code", "scope": f"openid profile {settings.scope}",
        "client_id": settings.client_id, "redirect_uri": settings.redirect_uri, "state": state, "nonce": nonce,
        "code_challenge": base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("="),
        "code_challenge_method": "S256"}
    if launched_from_fusion:
        params["prompt"] = "none"
    response = RedirectResponse(metadata["authorization_endpoint"] + "?" + urlencode(params), 302, headers=PRIVATE_HEADERS)
    response.set_cookie(BROWSER_COOKIE, browser, httponly=True, secure=True, samesite="lax", path="/", max_age=ATTEMPT_TTL)
    return response


@router.get("/callback")
async def callback(request: Request):
    if not oracle_sso_enabled():
        return private_response("Oracle single sign-on is not enabled.", 404)
    try:
        settings = config()
    except (SsoError, ValueError):
        return private_response("Oracle single sign-on is unavailable. Contact your CostBridge administrator.", 503)
    params = request.query_params
    state, browser = params.get("state", ""), request.cookies.get(BROWSER_COOKIE, "")
    launched_from_fusion = state.startswith(LAUNCH_STATE_PREFIX)
    if len(state.removeprefix(LAUNCH_STATE_PREFIX)) != 43 or len(browser) != 43 or len(params.getlist("state")) != 1:
        return private_response("This sign-in attempt expired or could not be verified. Reopen CostBridge from Oracle.", 400)
    attempts = tables.oracle_sso_attempts
    deleted = await db.execute(delete(attempts).where(attempts.c.state_hash == settings.hash_state(state),
        attempts.c.browser_hash == digest(browser), attempts.c.expires_at > datetime.now(timezone.utc)).returning(attempts))
    attempt = deleted.mappings().one_or_none()
    if not attempt:
        return private_response("This sign-in attempt expired or could not be verified. Reopen CostBridge from Oracle.", 400)
    result = "launched" if launched_from_fusion else "complete"
    response = RedirectResponse(settings.app_origin + f"/my-work?oracle-sso={result}", 303, headers=PRIVATE_HEADERS)
    response.delete_cookie(BROWSER_COOKIE, httponly=True, secure=True, samesite="lax", path="/")
    try:
        code = params.get("code", "")
        if "error" in params or len(params.getlist("code")) != 1 or not code or len(code) > 4096:
            raise SsoError("authorization failed")
        identity, username, access_token, expires = await exchange(settings, code, attempt)
        await establish_session(settings, identity, username, access_token, expires, request, response)
    except (SsoError, auth.AuthError, httpx.HTTPError, httpx.InvalidURL, jwt.PyJWTError,
            ValueError, TypeError, OSError, OverflowError, UnsupportedAlgorithm):
        failure_path = "/oracle-launch-status" if launched_from_fusion else "/sign-in?oracle-sso=failed"
        response.headers["location"] = settings.app_origin + failure_path
    return response
