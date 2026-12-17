import base64
import json
import logging
import os
import time
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


DOMAIN = "https://identity.example.test"
ISSUER = "https://identity.oraclecloud.com/"
APP = "https://costbridge.example.test"
FUSION = "https://fusion.example.test"
CLIENT = "test-costbridge-client"
SCOPE = "urn:example:fusion:scope"
AUDIENCE = "urn:example:fusion"


@pytest.fixture
def pilot(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_URL", os.environ.get("TEST_DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused"))
    monkeypatch.setenv("AUTH_MASTER_KEY", base64.urlsafe_b64encode(bytes(range(32))).decode())
    from backend import auth_tokens, oracle_sso

    auth_tokens.reset_key_cache()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "test.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    for name, value in {
        "ORACLE_OIDC_ENABLED": "1", "ORACLE_OIDC_ISSUER": ISSUER, "ORACLE_OIDC_DOMAIN": DOMAIN,
        "ORACLE_OIDC_APP_ORIGIN": APP,
        "ORACLE_FUSION_BASE": FUSION, "ORACLE_OIDC_CLIENT_ID": CLIENT, "ORACLE_OIDC_FUSION_SCOPE": SCOPE,
        "ORACLE_OIDC_FUSION_AUDIENCE": AUDIENCE, "ORACLE_OIDC_KEY_ID": "pilot",
        "ORACLE_OIDC_KEY_FILE": str(key_path), "ORACLE_OIDC_ACCOUNT_LINKS": "{}",
        "ORACLE_OIDC_USERNAME_CLAIM": "sub", "ORACLE_PASSWORD_LOGIN_ENABLED": "0",
    }.items():
        monkeypatch.setenv(name, value)

    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="pilot", use="sig", alg="RS256")

    def tokens(nonce="nonce", subject="worker", *, identity=None, access=None):
        now = int(time.time())
        shared = {"iss": ISSUER, "sub": subject, "iat": now, "exp": now + 300, "user_id": subject + "-guid"}
        id_claims = {**shared, "aud": CLIENT, "nonce": nonce, "name": subject, **(identity or {})}
        access_claims = {**shared, "aud": AUDIENCE, "client_id": CLIENT, "sub_type": "user",
                         "scope": f"openid profile {SCOPE}", **(access or {})}

        def signed(claims):
            return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "pilot"})

        return {"id_token": signed(id_claims), "access_token": signed(access_claims), "token_type": "Bearer"}

    yield oracle_sso, [jwk], tokens
    auth_tokens.reset_key_cache()


def test_rejects_invalid_identity_or_delegation(pilot):
    sso, keys, tokens = pilot
    settings = sso.config()
    identity, name, expiry = sso.verify_tokens(tokens(), keys, settings, "nonce")
    assert name == "worker" and identity["user_id"] == "worker-guid" and expiry.timestamp() > time.time()
    for claims in [{"nonce": "different"}, {"iss": "https://other.example.test/"}, {"aud": ["wrong"]},
                   {"exp": 1}, {"azp": "wrong"}]:
        with pytest.raises((sso.SsoError, jwt.PyJWTError)):
            sso.verify_tokens(tokens(identity=claims), keys, settings, "nonce")
    for claims in [{"aud": CLIENT}, {"user_id": "other-guid"}, {"sub_type": "client"},
                   {"client_id": "wrong"}, {"scope": "openid"}, {"scope": f"{SCOPE} broader"}]:
        with pytest.raises((sso.SsoError, jwt.PyJWTError)):
            sso.verify_tokens(tokens(access=claims), keys, settings, "nonce")


def test_untrusted_provider_urls_and_callback_logs(pilot):
    sso, _, _ = pilot
    settings = sso.config()
    assert sso.trusted_endpoint(settings, DOMAIN + "/token") == DOMAIN + "/token"
    for url in ["http://identity.example.test/token", "https://other.example.test/token",
                ISSUER + "token", "https://identity.example.test/token?x=y", "https://x@identity.example.test/token"]:
        with pytest.raises(sso.SsoError):
            sso.trusted_endpoint(settings, url)
    for path in (sso.LAUNCH, sso.CALLBACK):
        access_log = logging.LogRecord("uvicorn.access", logging.INFO, "", 1,
            '%s "%s %s HTTP/%s" %d', ("local", "GET", path + "?code=hush&state=private", "1.1", 303), None)
        sso.CallbackAccessLogFilter().filter(access_log)
        assert "hush" not in access_log.getMessage() and "private" not in access_log.getMessage()


def test_sso_browser_callback_is_single_use_and_cookie_only(pilot, local_client, monkeypatch):
    sso, keys, tokens = pilot
    from backend import auth_tokens
    from backend.core import db, tables
    from backend import entry_context as ec
    from sqlalchemy import insert, select, update

    # Existing demo-name privileges are only inherited with explicit identity linking.
    local_client.portal.call(db.execute, insert(tables.users).values(
        user_id="oracle_pilot_manager", name="Pilot Manager", role="project_manager"))
    local_client.portal.call(db.execute, insert(tables.users).values(
        user_id="oracle_pilot_foreman", name="Pilot Foreman", role="foreman"))
    monkeypatch.setenv("ORACLE_OIDC_ACCOUNT_LINKS", '{"pilot_manager-guid":"pilot_manager","pilot_foreman-guid":"pilot_foreman"}')
    observed = {}
    exchanges = []

    def provider(request):
        assert request.url.host == "identity.example.test"
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "code_challenge_methods_supported": ["S256"],
                "authorization_endpoint": DOMAIN + "/authorize",
                "token_endpoint": DOMAIN + "/token", "jwks_uri": DOMAIN + "/keys",
            })
        if request.url.path == "/keys":
            return httpx.Response(200, json={"keys": keys})
        assert request.url.path == "/token"
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        assert form["redirect_uri"] == APP + sso.CALLBACK
        assert form["grant_type"] == "authorization_code"
        assert form["client_assertion_type"].endswith("jwt-bearer")
        assert base64.urlsafe_b64encode(sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=") == observed["challenge"]
        exchanges.append(form["code"])
        return httpx.Response(200, json=tokens(observed["nonce"], form["code"]))

    monkeypatch.setattr(sso, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider)))
    sso_config = local_client.get(APP + "/api/auth/oracle-sso/config")
    assert sso_config.json() == {"oracle_sso": True, "password": False}

    def begin(*, launch=False):
        path = sso.LAUNCH if launch else sso.START + "?return_to=https://wrong.example.test"
        start = local_client.get(APP + path, follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        assert urlsplit(start.headers["location"]).hostname == "identity.example.test"
        assert query["redirect_uri"] == [APP + sso.CALLBACK]
        assert query.get("prompt") == (["none"] if launch else None)
        observed.update(nonce=query["nonce"][0], challenge=query["code_challenge"][0])
        assert "Secure" in start.headers["set-cookie"] and "HttpOnly" in start.headers["set-cookie"]
        return query["state"][0]

    def complete(state, user):
        return local_client.get(APP + sso.CALLBACK, params={"state": state, "code": user}, follow_redirects=False)

    state = begin()
    browser = local_client.cookies.get(sso.BROWSER_COOKIE, domain="costbridge.example.test")
    local_client.cookies.delete(sso.BROWSER_COOKIE, domain="costbridge.example.test", path="/")
    assert complete(state, "pilot_manager").status_code == 400 and not exchanges
    local_client.cookies.set(sso.BROWSER_COOKIE, browser, domain="costbridge.example.test", path="/")
    completed = complete(state, "pilot_manager")
    assert completed.status_code == 303 and completed.headers["location"] == APP + "/my-work?oracle-sso=complete"
    assert complete(state, "pilot_manager").status_code == 400 and exchanges == ["pilot_manager"]
    previous_cookie = local_client.cookies.get(auth_tokens.COOKIE_NAME, domain="costbridge.example.test")
    me = local_client.get(APP + "/api/me")
    assert me.json()["role"] == "project_manager" and me.json()["oracle_sso"] is True
    assert "X-CostBridge-Token" not in me.headers and "access_token" not in me.text
    assert local_client.get(APP + "/api/me", headers={"Authorization": "Bearer " + previous_cookie}).status_code == 401

    def read_fusion(request):
        assert request.url.host == "fusion.example.test"
        assert request.method == "GET", "Role change should stop the request before transport"
        assert request.headers["Authorization"].startswith("Bearer ")
        verified = jwt.decode(request.headers["Authorization"].split()[1], options={"verify_signature": False})
        assert verified["user_id"] == "pilot_manager-guid"
        return httpx.Response(200, json={"items": [], "hasMore": False})

    async def check_adapter():
        from backend.core import OracleDelegationEnded, current_member
        from fastapi import Request, Response
        request = Request({"type": "http", "method": "GET", "path": "/api/me",
                           "headers": [(b"cookie", f"{auth_tokens.COOKIE_NAME}={previous_cookie}".encode())]})
        member = await current_member(request, Response())
        adapter = ec.adapter_for(member)
        async with httpx.AsyncClient(transport=httpx.MockTransport(read_fusion), auth=adapter.auth) as http:
            assert (await http.get(FUSION + "/projects")).status_code == 200
            with pytest.raises(OracleDelegationEnded):
                await http.get(ISSUER + "projects")
            # A pending API request must not keep using permissions from before a role change.
            users = tables.users
            manager = users.c.user_id == "oracle_pilot_manager"
            await db.execute(update(users).where(manager).values(role="foreman"))
            try:
                with pytest.raises(OracleDelegationEnded):
                    await http.post(FUSION + "/projects")
            finally:
                await db.execute(update(users).where(manager).values(role="project_manager"))

    local_client.portal.call(check_adapter)
    assert local_client.get(APP + sso.LAUNCH, params={"jwt": "unverified"}, follow_redirects=False).status_code == 400
    state = begin(launch=True)
    assert complete(state.removeprefix(sso.LAUNCH_STATE_PREFIX), "pilot_foreman").status_code == 400
    launched = complete(state, "pilot_foreman")
    assert launched.status_code == 303 and launched.headers["location"] == APP + "/my-work?oracle-sso=launched"
    assert local_client.get(APP + "/api/me").json()["role"] == "foreman"
    assert local_client.get(APP + "/api/erp/cost-transactions").status_code == 403
    with monkeypatch.context() as different_domain:
        different_domain.setenv("ORACLE_OIDC_DOMAIN", "https://other-domain.example.test")
        assert local_client.get(APP + "/api/me").status_code == 401
    assert complete(state, "pilot_foreman").status_code == 400

    attempts_before_error = len(exchanges)
    no_session = local_client.get(APP + sso.CALLBACK,
        params={"state": begin(launch=True), "error": "login_required"}, follow_redirects=False)
    assert no_session.status_code == 303 and no_session.headers["location"] == APP + "/oracle-launch-status"
    assert len(exchanges) == attempts_before_error
    assert auth_tokens.COOKIE_NAME not in no_session.headers["set-cookie"]

    assert complete(begin(launch=True), "curtis.feitty").status_code == 303
    pending = local_client.get(APP + "/api/me")
    assert pending.json()["role"] == "pending"
    assert local_client.get(APP + "/api/entry/projects").status_code == 403
    assert local_client.get(APP + "/api/bootstrap").json()["master"] is None
    revoked = local_client.portal.call(db.one, select(tables.sessions).where(
        tables.sessions.c.sid == auth_tokens.decode_access_token(previous_cookie)["sid"]))
    assert revoked["revoked_at"] and revoked["enc_cred"] is None
    assert local_client.post(APP + "/api/auth/logout", headers={"Origin": APP}).status_code == 403
    assert local_client.post(APP + "/api/auth/logout", headers={
        "Origin": APP, "X-CSRF-Token": pending.json()["csrf_token"],
    }).status_code == 200
