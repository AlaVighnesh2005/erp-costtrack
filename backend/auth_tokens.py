"""Authentication primitives for CostBridge (no database access in this module).

* One master secret (AUTH_MASTER_KEY, >=32 random bytes, base64) is expanded with HKDF-SHA256 into
  independent 256-bit keys for JWTs, CSRF, sign-in credentials, and scheduled credentials.
* The JWT carries NO secrets and NO role: only subject, session id and timing claims. The role is read from
  the database on every request, so a demotion takes effect immediately.
* The user's Oracle password is only ever stored AES-256-GCM encrypted (AAD = session id) in the sessions table.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache

import jwt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ISSUER = "costbridge"
AUDIENCE = "costbridge-api"
ACCESS_TTL = 15 * 60          # JWT lifetime; re-issued while the user is active (sliding idle timeout)
ABSOLUTE_TTL = 8 * 60 * 60    # hard cap for a session, no matter how active
COOKIE_NAME = "cb_session"
CSRF_HEADER = "x-csrf-token"
TOKEN_HEADER = "X-CostBridge-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@\-]{1,100}$")
MAX_PASSWORD_LEN = 256


class AuthError(Exception):
    """Raised for any token / crypto failure. Never include secrets in the message."""


# ------------------------------------------------------------------ keys
def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@lru_cache(maxsize=1)
def _keys() -> dict[str, bytes]:
    raw = os.environ.get("AUTH_MASTER_KEY", "")
    try:
        master = _b64d(raw) if raw else b""
    except Exception:
        master = b""
    if len(master) < 32:
        raise RuntimeError("AUTH_MASTER_KEY must be base64 of at least 32 random bytes "
                           "(generate: python -c \"import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())\")")
    def derive(label: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"costbridge/" + label).derive(master)
    return {"jwt": derive(b"jwt-hs256"), "csrf": derive(b"csrf"), "aes": derive(b"credential-aes256gcm"),
            "scheduled": derive(b"scheduled-credential-aes256gcm"),
            "oidc": derive(b"oracle-oidc-aes256gcm")}


def validate_config() -> None:
    """Call at startup: fail fast instead of failing on the first login."""
    _keys()


def reset_key_cache() -> None:  # tests / key rotation
    _keys.cache_clear()


# ------------------------------------------------------------------ JWT (HMAC-SHA256)
def new_session_id() -> str:
    return secrets.token_urlsafe(32)


def issue_access_token(user_id: str, sid: str, *, now: float | None = None) -> str:
    now = int(now if now is not None else time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": user_id, "sid": sid, "jti": secrets.token_urlsafe(12),
              "iat": now, "nbf": now, "exp": now + ACCESS_TTL}
    return jwt.encode(claims, _keys()["jwt"], algorithm="HS256")


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, _keys()["jwt"], algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,
                          leeway=5, options={"require": ["exp", "iat", "nbf", "sub", "sid", "jti"]})
    except jwt.PyJWTError as exc:
        raise AuthError(type(exc).__name__) from None


def token_needs_refresh(claims: dict, *, now: float | None = None) -> bool:
    """Re-issue once more than half the lifetime has elapsed (sliding window)."""
    return (now if now is not None else time.time()) - claims["iat"] > ACCESS_TTL / 2


# ------------------------------------------------------------------ CSRF (stateless, bound to the session)
def csrf_token_for(sid: str) -> str:
    mac = hmac.new(_keys()["csrf"], b"csrf|" + sid.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def verify_csrf(sid: str, presented: str | None) -> bool:
    return bool(presented) and hmac.compare_digest(csrf_token_for(sid), presented)


# ------------------------------------------------------------------ AES-256-GCM for the Oracle credential
def encrypt_secret(plaintext: str, sid: str, *, purpose: str = "aes") -> str:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_keys()[purpose]).encrypt(nonce, plaintext.encode(), sid.encode())
    return base64.urlsafe_b64encode(b"\x01" + nonce + ct).decode()      # 0x01 = key/format version


def decrypt_secret(blob: str, sid: str, *, purpose: str = "aes") -> str:
    try:
        raw = _b64d(blob)
        if raw[:1] != b"\x01":
            raise AuthError("bad version")
        return AESGCM(_keys()[purpose]).decrypt(raw[1:13], raw[13:], sid.encode()).decode()
    except (InvalidTag, ValueError) as exc:
        raise AuthError("cannot decrypt credential") from exc


class Secret:
    """Wraps a credential so it can't be serialised by accident (JSON, repr, logs, /api/me)."""
    __slots__ = ("_v",)

    def __init__(self, value: str):
        object.__setattr__(self, "_v", value)

    def reveal(self) -> str:
        return self._v

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("Secret cannot be pickled")


# ------------------------------------------------------------------ login throttling (per process)
class LoginThrottle:
    """Sliding-window failure counter. Protects Oracle accounts from lock-out attacks through our login form.
    Per-process: behind several workers use a shared store (Redis) with the same keys."""

    def __init__(self, max_failures: int = 5, window: int = 15 * 60):
        self.max, self.window = max_failures, window
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if not q:
            self._fails.pop(key, None)
        return self._fails[key] if key in self._fails else deque()

    def retry_after(self, *keys: str, now: float | None = None) -> int:
        """Seconds the caller must wait (0 = allowed)."""
        now = now if now is not None else time.time()
        with self._lock:
            wait = 0
            for k in keys:
                q = self._prune(k, now)
                if len(q) >= self.max:
                    wait = max(wait, int(self.window - (now - q[0])) + 1)
            return wait

    def record_failure(self, *keys: str, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        with self._lock:
            for k in keys:
                self._fails[k].append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._fails.pop(k, None)


# ------------------------------------------------------------------ RBAC bootstrap map
# Oracle usernames are the identifier (display names are not unique and must never drive access).
# Role names are the ones the app already enforces (core.ROLES / engine.step_roles):
#   foreman  -> captures and submits timesheets   (the "field foreman / submitter")
#   admin    -> includes every approval step (step 1, special and step 2) and ERP push
DEFAULT_ROLE_MAP = {
    "curtis.feitty": "admin",   # approver_step2 + admin
    "ramya.dm": "foreman",      # field foreman / submitter (Calvin Roth)
}


def role_map(valid_roles) -> dict[str, str]:
    mapping = dict(DEFAULT_ROLE_MAP)
    extra = os.environ.get("ORACLE_ROLE_MAP", "").strip()
    if extra:
        mapping.update({str(k).lower(): v for k, v in json.loads(extra).items()})
    bad = {u: r for u, r in mapping.items() if r not in valid_roles or r == "pending"}
    if bad:
        raise RuntimeError(f"ORACLE_ROLE_MAP contains unknown roles: {bad}")
    return mapping


def resolve_initial_role(username: str, valid_roles) -> str:
    """Role for a first-time Oracle user: the explicit mapping, otherwise 'pending' (no access until an admin
    assigns a role in the Users screen). Never 'admin' by default."""
    return role_map(valid_roles).get(username.strip().lower(), "pending")
