"""Server-side Oracle Fusion OAuth for password-free scheduled delivery."""

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import httpx
import jwt

from backend.erp import API_VERSION, OracleFusionAdapter

GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"


def sender_mode():
    explicit = (os.environ.get("ORACLE_AUTO_SEND_AUTH") or "").strip().lower()
    if explicit:
        return explicit
    return "service" if os.environ.get("ORACLE_SERVICE_USER") and os.environ.get("ORACLE_SERVICE_PASSWORD") else "personal"


def https_origin(value):
    try:
        url = httpx.URL(value.strip())
    except httpx.InvalidURL:
        raise ValueError("An HTTPS origin is required.") from None
    if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
            or url.path != "/"):
        raise ValueError("An HTTPS origin is required.")
    return str(url).rstrip("/")


def configured_oracle_origin():
    try:
        return https_origin(os.environ.get("ORACLE_FUSION_BASE", ""))
    except ValueError:
        return None


class ScheduledAuthError(Exception):
    def __init__(self, temporary=False):
        super().__init__("Oracle OAuth could not authorize scheduled sending.")
        self.temporary = temporary


async def public_fusion_probe(client, origin):
    try:
        return await client.get(f"{origin}/fscmRestApi/resources/{API_VERSION}/projects",
            params={"limit": 1, "fields": "ProjectId", "onlyData": "true"})
    except httpx.TransportError:
        return None


def fusion_reachable(response):
    return response is not None and (response.is_success or response.status_code in (401, 403))


class PersonalOracleSender:
    mode = "personal"

    def __init__(self, base):
        self.base = base

    async def test(self):
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            result = await public_fusion_probe(client, self.base)
        return {"ok": fusion_reachable(result)}


class OracleUserAssertionSender:
    mode = "user_assertion"
    def __init__(self):
        self.base = https_origin(os.environ["ORACLE_FUSION_BASE"])
        self.domain = https_origin(os.environ["ORACLE_AUTO_SEND_OAUTH_DOMAIN"])
        self.client_name = os.environ["ORACLE_AUTO_SEND_OAUTH_CLIENT_NAME"].strip()
        self.certificate = os.environ["ORACLE_AUTO_SEND_OAUTH_KEY_ID"].strip()
        self.scope = os.environ["ORACLE_AUTO_SEND_OAUTH_SCOPE"].strip()
        if not all((self.client_name, self.certificate, self.scope)):
            raise ValueError("Oracle OAuth settings are incomplete.")
        self.key = load_pem_private_key(Path(os.environ["ORACLE_AUTO_SEND_OAUTH_KEY_FILE"]).read_bytes(), password=None)
        if not isinstance(self.key, rsa.RSAPrivateKey) or self.key.key_size < 2048:
            raise ValueError("An RSA signing key of at least 2048 bits is required.")

    async def test(self):
        # These public requests use neither the signing key nor a user's identity.
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            async def get(url, **kwargs):
                try:
                    return await client.get(url, **kwargs)
                except httpx.TransportError:
                    return None

            discovery, fusion = await asyncio.gather(
                get(f"{self.domain}/.well-known/openid-configuration"),
                public_fusion_probe(client, self.base),
            )
        if discovery is None or discovery.status_code == 429 or discovery.status_code >= 500:
            return {"ok": False, "state": "oauth_unavailable"}
        try:
            metadata = discovery.json() if discovery.is_success else None
        except ValueError:
            metadata = None
        endpoint = "/oauth2/v1/token"
        if not isinstance(metadata, dict) or metadata.get("token_endpoint") not in (endpoint, self.domain + endpoint):
            return {"ok": False, "state": "invalid_oauth_setup"}
        if not fusion_reachable(fusion):
            return {"ok": False, "state": "oracle_unavailable"}
        return {"ok": True}

    def assertion(self, subject):
        issued = int(datetime.now(timezone.utc).timestamp())
        return jwt.encode({"iss": self.client_name, "sub": subject,
                           "aud": [self.domain + "/", "https://identity.oraclecloud.com/"],
                           "iat": issued, "exp": issued + 120, "jti": str(uuid4())},
                          self.key, algorithm="RS256", headers={"kid": self.certificate})

    async def for_user(self, username):
        # Secrets and OAuth error bodies stay out of logs, database rows and browser responses.
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.post(f"{self.domain}/oauth2/v1/token", data={
                    "grant_type": GRANT, "assertion": self.assertion(username), "scope": self.scope,
                    "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                    "client_assertion": self.assertion(self.client_name),
                })
                response.raise_for_status()
                body = response.json()
        except httpx.TransportError:
            raise ScheduledAuthError(temporary=True) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ScheduledAuthError(temporary=status == 429 or status >= 500) from None
        except ValueError:
            raise ScheduledAuthError() from None
        token = body.get("access_token") if isinstance(body, dict) else None
        if (not isinstance(token, str) or not token or not token.isascii()
                or not token.isprintable() or any(char.isspace() for char in token)):
            raise ScheduledAuthError()
        return OracleFusionAdapter(self.base, username, bearer_token=token)
