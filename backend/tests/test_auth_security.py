"""Security tests for the JWT/session/RBAC refactor.

Part 1 needs no database. Part 2 runs through the real FastAPI app on PostgreSQL (TEST_DATABASE_URL), with only
the outbound Oracle credential check replaced (server._oracle_verify), so cookies, CSRF, sessions, encryption
at rest and role handling are all the production code paths.
"""
import base64
import json
import os
import time

import jwt as pyjwt
import pytest
from fastapi import HTTPException

import sys
repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

os.environ.setdefault("AUTH_MASTER_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
from backend import auth_tokens as at  # noqa: E402

ROLES = ["admin", "master_data_admin", "cost_controller", "project_manager", "store_manager", "foreman", "pending"]


# =============================================================== part 1: primitives
def test_master_key_is_required(monkeypatch):
    monkeypatch.setenv("AUTH_MASTER_KEY", "c2hvcnQ")          # 5 bytes
    at.reset_key_cache()
    with pytest.raises(RuntimeError):
        at.validate_config()
    monkeypatch.delenv("AUTH_MASTER_KEY")
    at.reset_key_cache()
    with pytest.raises(RuntimeError):
        at.validate_config()
    monkeypatch.setenv("AUTH_MASTER_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    at.reset_key_cache()


def test_jwt_roundtrip_has_no_secrets_and_expires():
    sid = at.new_session_id()
    tok = at.issue_access_token("oracle_x", sid)
    claims = at.decode_access_token(tok)
    assert claims["sub"] == "oracle_x" and claims["sid"] == sid and claims["exp"] - claims["iat"] == at.ACCESS_TTL
    assert set(claims) == {"iss", "aud", "sub", "sid", "jti", "iat", "nbf", "exp"}      # no role, no password
    assert pyjwt.get_unverified_header(tok)["alg"] == "HS256"
    with pytest.raises(at.AuthError):
        at.decode_access_token(at.issue_access_token("oracle_x", sid, now=time.time() - at.ACCESS_TTL - 60))


def test_jwt_rejects_tampering_none_alg_wrong_key_and_audience():
    sid = at.new_session_id()
    tok = at.issue_access_token("oracle_x", sid)
    h, p, s = tok.split(".")
    forged_payload = base64.urlsafe_b64encode(json.dumps({**at.decode_access_token(tok), "sub": "oracle_admin"}).encode()).rstrip(b"=").decode()
    for bad in (f"{h}.{forged_payload}.{s}", tok[:-2] + ("AA" if not tok.endswith("AA") else "BB")):
        with pytest.raises(at.AuthError):
            at.decode_access_token(bad)
    none_tok = pyjwt.encode(at.decode_access_token(tok), key=None, algorithm="none")
    with pytest.raises(at.AuthError):
        at.decode_access_token(none_tok)
    other = pyjwt.encode({**at.decode_access_token(tok)}, b"x" * 32, algorithm="HS256")
    with pytest.raises(at.AuthError):
        at.decode_access_token(other)
    wrong_aud = pyjwt.encode({**at.decode_access_token(tok), "aud": "someone-else"}, at._keys()["jwt"], algorithm="HS256")
    with pytest.raises(at.AuthError):
        at.decode_access_token(wrong_aud)
    # the AES / CSRF keys are independent of the signing key
    k = at._keys()
    assert len({k["jwt"], k["csrf"], k["aes"]}) == 3


def test_csrf_bound_to_session():
    a, b = at.new_session_id(), at.new_session_id()
    assert at.verify_csrf(a, at.csrf_token_for(a))
    assert not at.verify_csrf(a, at.csrf_token_for(b))
    assert not at.verify_csrf(a, None) and not at.verify_csrf(a, "")


def test_aes_gcm_roundtrip_tamper_and_aad():
    sid = at.new_session_id()
    blob = at.encrypt_secret("Pa55 w0rd! ", sid)
    assert "Pa55" not in blob and at.decrypt_secret(blob, sid) == "Pa55 w0rd! "
    assert at.encrypt_secret("Pa55 w0rd! ", sid) != blob                       # random nonce
    with pytest.raises(at.AuthError):
        at.decrypt_secret(blob, at.new_session_id())                            # bound to its session
    raw = bytearray(base64.urlsafe_b64decode(blob)); raw[-1] ^= 1
    with pytest.raises(at.AuthError):
        at.decrypt_secret(base64.urlsafe_b64encode(bytes(raw)).decode(), sid)


def test_secret_cannot_leak_through_repr_json_or_pickle():
    from fastapi.encoders import jsonable_encoder
    import pickle
    s = at.Secret("hunter2")
    assert "hunter2" not in repr(s) and "hunter2" not in str(s) and "hunter2" not in f"{s}"
    with pytest.raises(Exception):
        jsonable_encoder({"x": s})
    with pytest.raises(TypeError):
        pickle.dumps(s)


def test_throttle_window():
    t = at.LoginThrottle(max_failures=3, window=60)
    assert t.retry_after("k", now=0) == 0
    for i in range(3):
        t.record_failure("k", now=i)
    assert 0 < t.retry_after("k", now=10) <= 60
    assert t.retry_after("k", now=100) == 0                                     # window slid
    t.record_failure("k", now=100); t.reset("k")
    assert t.retry_after("k", now=101) == 0


def test_role_resolution(monkeypatch):
    assert at.resolve_initial_role("Curtis.Feitty", ROLES) == "admin"
    assert at.resolve_initial_role("RAMYA.DM", ROLES) == "foreman"
    assert at.resolve_initial_role("someone.else", ROLES) == "pending"          # default is NOT admin
    monkeypatch.setenv("ORACLE_ROLE_MAP", json.dumps({"New.Person": "project_manager"}))
    assert at.resolve_initial_role("new.person", ROLES) == "project_manager"
    monkeypatch.setenv("ORACLE_ROLE_MAP", json.dumps({"x": "superuser"}))
    with pytest.raises(RuntimeError):
        at.resolve_initial_role("x", ROLES)


# =============================================================== part 2: HTTP, cookies, RBAC
@pytest.fixture()
def api(local_client, monkeypatch):
    from backend import server
    monkeypatch.setenv("COOKIE_SECURE", "0")                                    # TestClient speaks plain http
    monkeypatch.setenv("CORS_ORIGINS", "http://app.test")
    calls = {"n": 0}

    async def fake_verify(username, password):
        calls["n"] += 1
        if password != "correct-horse":
            raise HTTPException(401, server._INVALID)
        return {"username": username, "name": {"curtis.feitty": "Curtis Feitty", "ramya.dm": "Calvin Roth"}.get(username.lower(), username),
                "email": f"{username.lower()}@example.test", "person_id": None, "person_number": None}

    monkeypatch.setattr(server, "_oracle_verify", fake_verify)
    server._throttle._fails.clear()
    local_client.cookies.clear()
    yield local_client
    local_client.cookies.clear()


def login(c, user, pw="correct-horse"):
    return c.post("/api/auth/oracle-login", json={"username": user, "password": pw})


def hdr(c, r):
    return {"X-CSRF-Token": r.json()["csrf_token"], "Origin": "http://app.test"}


def test_curtis_is_admin_and_password_never_leaves_server(api, sql):
    from backend.core import tables
    from sqlalchemy import select
    r = login(api, "Curtis.Feitty")
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert "correct-horse" not in r.text
    # Explicit API callers can still sign in using a bearer token.
    assert r.json()["token"] == api.cookies.get("cb_session")
    set_cookie = r.headers["set-cookie"].lower()
    assert "cb_session=" in set_cookie and "httponly" in set_cookie and "samesite=lax" in set_cookie
    jwt_value = api.cookies.get("cb_session")
    claims = at.decode_access_token(jwt_value)
    assert "correct-horse" not in json.dumps(claims) and "role" not in claims
    row = sql(select(tables.sessions).where(tables.sessions.c.sid == claims["sid"])).mappings().one()
    assert "correct-horse" not in json.dumps(dict(row), default=str)            # encrypted at rest
    assert at.decrypt_secret(row["enc_cred"], row["sid"]) == "correct-horse"
    me = api.get("/api/me")
    assert me.status_code == 200 and me.json()["role"] == "admin"
    assert not ({"oracle_pass", "enc_cred", "_oracle_secret"} & set(me.json())) and "correct-horse" not in me.text


def test_ramya_is_foreman_and_cannot_use_privileged_endpoints(api):
    r = login(api, "ramya.dm")
    assert r.json()["user"]["role"] == "foreman" and r.json()["user"]["name"] == "Calvin Roth"
    assert api.get("/api/users").status_code == 403                             # admin only
    assert api.get("/api/approvals").status_code == 403                         # approvers only
    assert api.get("/api/erp/batches").status_code == 403                       # ERP roles only
    assert api.get("/api/me").json()["role"] == "foreman"


def test_unknown_oracle_user_gets_no_access(api):
    r = login(api, "random.person")
    assert r.json()["user"]["role"] == "pending"
    assert api.get("/api/users").status_code == 403 and api.get("/api/approvals").status_code == 403


def test_relogin_does_not_reset_a_role_an_admin_changed(api, sql):
    from backend.core import tables
    from sqlalchemy import update
    login(api, "ramya.dm")
    sql(update(tables.users).where(tables.users.c.user_id == "oracle_ramya.dm").values(role="project_manager"))
    api.cookies.clear()
    assert login(api, "ramya.dm").json()["user"]["role"] == "project_manager"   # old code forced 'admin' on every login


def test_no_fallback_identity_and_legacy_tokens_are_dead(api):
    assert api.get("/api/me").status_code == 401                                 # old: anonymous became Curtis (admin)
    assert api.get("/api/users").status_code == 401
    forged = "oracle_" + base64.b64encode(json.dumps({"user_id": "oracle_evil", "oracle_user": "evil", "oracle_pass": "x", "role": "admin"}).encode()).decode()
    assert api.get("/api/users", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    assert api.get("/api/users", headers={"X-Oracle-User": "Curtis.Feitty", "X-Oracle-Pass": "x"}).status_code == 401


def test_csrf_and_origin_enforced_for_cookie_sessions(api):
    r = login(api, "Curtis.Feitty")
    assert api.post("/api/auth/logout").status_code == 403                                       # no CSRF token
    assert api.post("/api/auth/logout", headers={"X-CSRF-Token": "x" * 43}).status_code == 403    # wrong token
    bad_origin = {**hdr(api, r), "Origin": "http://evil.test"}
    assert api.post("/api/auth/logout", headers=bad_origin).status_code == 403
    assert api.get("/api/me").status_code == 200                                                  # safe methods need no token
    assert api.post("/api/auth/logout", headers=hdr(api, r)).status_code == 200


def test_logout_revokes_server_side_even_if_cookie_is_replayed(api):
    r = login(api, "Curtis.Feitty")
    stolen = api.cookies.get("cb_session")
    assert api.post("/api/auth/logout", headers=hdr(api, r)).status_code == 200
    api.cookies.clear()
    assert api.get("/api/me", headers={"Authorization": f"Bearer {stolen}"}).status_code == 401


def test_bearer_jwt_works_without_csrf_but_expired_and_forged_do_not(api):
    login(api, "Curtis.Feitty")
    good = api.cookies.get("cb_session"); api.cookies.clear()
    assert api.get("/api/me", headers={"Authorization": f"Bearer {good}"}).status_code == 200
    claims = at.decode_access_token(good)
    expired = at.issue_access_token(claims["sub"], claims["sid"], now=time.time() - at.ACCESS_TTL - 60)
    assert api.get("/api/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    h, p, s = good.split("."); forged = ".".join([h, p, s[::-1]])
    assert api.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    other_user = at.issue_access_token("oracle_curtis.feitty", at.new_session_id())            # valid signature, no such session
    assert api.get("/api/me", headers={"Authorization": f"Bearer {other_user}"}).status_code == 401


def test_sliding_session_reissues_cookie_after_half_life(api, monkeypatch):
    login(api, "Curtis.Feitty")
    claims = at.decode_access_token(api.cookies.get("cb_session"))
    assert "set-cookie" not in api.get("/api/me").headers                                      # fresh token: no churn
    old = at.issue_access_token(claims["sub"], claims["sid"], now=time.time() - at.ACCESS_TTL * 0.75)
    r = api.get("/api/me", headers={"Authorization": f"Bearer {old}"}, cookies={})
    assert r.status_code == 200 and "cb_session=" in r.headers.get("set-cookie", "")
    renewed = r.headers[at.TOKEN_HEADER]
    assert renewed != old
    assert at.decode_access_token(renewed)["sid"] == claims["sid"]
    assert r.headers["cache-control"] == "no-store"
    assert api.get("/api/me", headers={"Authorization": f"Bearer {renewed}"}).status_code == 200


def test_browser_login_and_refresh_deliver_the_token_only_in_the_http_only_cookie(api):
    signed_in = api.post("/api/auth/oracle-login", json={"username": "Curtis.Feitty", "password": "correct-horse",
                                                        "cookie_only": True})
    assert signed_in.status_code == 200
    assert "token" not in signed_in.json()
    assert "httponly" in signed_in.headers["set-cookie"].lower()
    assert signed_in.headers["cache-control"] == "no-store"
    claims = at.decode_access_token(api.cookies.get("cb_session"))
    api.cookies.set("cb_session", at.issue_access_token(claims["sub"], claims["sid"],
                                                        now=time.time() - at.ACCESS_TTL * 0.75),
                    domain="testserver.local", path="/")
    r = api.get("/api/me", headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower()
    assert at.TOKEN_HEADER not in r.headers
    assert r.json()["csrf_token"] == signed_in.json()["csrf_token"]


def test_stale_bearer_can_be_recovered_by_a_valid_cookie_without_accepting_expired_jwts(api, monkeypatch):
    from backend import server
    r = login(api, "Curtis.Feitty")
    cookie = api.cookies.get("cb_session")
    claims = at.decode_access_token(cookie)
    expired = at.issue_access_token(claims["sub"], claims["sid"], now=time.time() - at.ACCESS_TTL - 60)
    seen = []

    class Adapter:
        async def push_cost(self, payload):
            raise AssertionError("This test must not contact Oracle")

    monkeypatch.setattr(server, "get_adapter", lambda **kw: seen.append(kw["user"]) or Adapter())
    # The expired Bearer fails before the push handler and cannot submit anything.
    assert api.post("/api/erp/push", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    assert not seen
    # Retrying /me without Authorization authenticates the still-valid cookie.
    recovered = api.get("/api/me")
    assert recovered.status_code == 200
    assert at.TOKEN_HEADER not in recovered.headers
    assert at.decode_access_token(api.cookies.get("cb_session"))["sid"] == claims["sid"]
    pushed = api.post("/api/erp/push", headers=hdr(api, recovered))
    assert pushed.status_code == 202 and pushed.json()["count"] == 0
    assert seen == ["Curtis.Feitty"]


def test_revoked_session_cannot_be_recovered_using_its_cookie(api):
    r = login(api, "Curtis.Feitty")
    cookie = api.cookies.get("cb_session")
    assert api.post("/api/auth/logout", headers=hdr(api, r)).status_code == 200
    api.cookies.set("cb_session", cookie)
    recovered = api.get("/api/me")
    assert recovered.status_code == 401
    assert at.TOKEN_HEADER not in recovered.headers


def test_absolute_session_expiry_still_rejects_a_fresh_access_token(api, sql):
    from backend.core import tables
    from sqlalchemy import update
    from datetime import datetime, timedelta, timezone
    login(api, "Curtis.Feitty")
    claims = at.decode_access_token(api.cookies.get("cb_session"))
    sql(update(tables.sessions).where(tables.sessions.c.sid == claims["sid"])
        .values(expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()))
    r = api.get("/api/me")
    assert r.status_code == 401 and at.TOKEN_HEADER not in r.headers


def test_failed_logins_are_throttled_then_blocked(api):
    for _ in range(5):
        assert login(api, "Curtis.Feitty", "wrong").status_code == 401
    r = login(api, "Curtis.Feitty", "correct-horse")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0          # protects the real Oracle account from lock-out


def test_login_input_validation(api):
    assert login(api, "bad'name").status_code == 400
    assert login(api, "x" * 101).status_code == 422
    assert api.post("/api/auth/oracle-login", json={"username": "a", "password": "p" * 300}).status_code == 422


@pytest.mark.parametrize("body", [
    {"password": "sensitive-test-value"},
    {"username": "test.user", "password": "sensitive-test-value" * 20},
    {"username": "test.user", "password": {"nested": "sensitive-test-value"}},
])
def test_oracle_login_validation_never_returns_submitted_values(monkeypatch, body):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    if "DATABASE_URL" not in os.environ:
        monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused")
    from backend.server import app

    client = TestClient(app)
    try:
        response = client.post("/api/auth/oracle-login", json=body)
    finally:
        client.close()
    assert response.status_code == 422
    assert response.json() == {"detail": "Enter a valid Oracle username and password."}
    assert "sensitive-test-value" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_oracle_calls_use_the_users_own_decrypted_credentials(api, monkeypatch):
    from backend import server
    seen = {}
    monkeypatch.setattr(server, "get_adapter", lambda user=None, password=None: seen.update(u=user, p=password))
    r = login(api, "Curtis.Feitty")
    api.post("/api/erp/push", headers=hdr(api, r))
    assert seen == {"u": "Curtis.Feitty", "p": "correct-horse"}


def test_clerk_users_do_not_inherit_a_shared_oracle_account(local_client, monkeypatch):
    from backend.core import oracle_creds
    monkeypatch.delenv("ORACLE_SERVICE_USER", raising=False)
    with pytest.raises(HTTPException) as e:
        oracle_creds({"oracle_user": None, "_oracle_secret": None})
    assert e.value.status_code == 401
