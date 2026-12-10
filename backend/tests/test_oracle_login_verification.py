"""Oracle sign-in always verifies current credentials; no static demo fallback."""
import asyncio
import httpx
import pytest
from fastapi import HTTPException
from backend import server


def transport(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("username", ["Curtis.Feitty", "ramya.dm"])
def test_known_demo_user_still_requires_successful_oracle_authentication(monkeypatch, username):
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(401)
    transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server._oracle_verify(username, "previous-demo-password"))
    assert error.value.status_code == 401 and len(seen) == 1


def test_oracle_outage_cannot_authenticate_a_demo_user(monkeypatch):
    def handler(request): raise httpx.ReadTimeout("Oracle unavailable", request=request)
    transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server._oracle_verify("ramya.dm", "test-password"))
    assert error.value.status_code == 502


def test_projects_can_verify_an_account_without_hcm_access(monkeypatch):
    def handler(request):
        return httpx.Response(403) if "hcmRestApi" in request.url.path else httpx.Response(200, json={"items": []})
    transport(monkeypatch, handler)
    identity = asyncio.run(server._oracle_verify("ramya.dm", "test-password"))
    assert identity["username"] == "ramya.dm" and "password" not in identity


@pytest.mark.parametrize("status,expected", [(403,403), (500,502)])
def test_denied_or_failed_probes_never_issue_a_demo_identity(monkeypatch,status,expected):
    transport(monkeypatch, lambda request: httpx.Response(status))
    with pytest.raises(HTTPException) as error:
        asyncio.run(server._oracle_verify("ramya.dm", "test-password"))
    assert error.value.status_code == expected


@pytest.mark.parametrize("hcm", [True,False])
def test_html_login_page_is_not_successful_authentication(monkeypatch,hcm):
    def handler(request):
        if not hcm and "hcmRestApi" in request.url.path: return httpx.Response(403)
        return httpx.Response(200,text="<html>Sign in</html>")
    transport(monkeypatch,handler)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server._oracle_verify("ramya.dm", "test-password"))
    assert error.value.status_code == 502


def test_verified_identity_uses_oracle_profile(monkeypatch):
    def handler(request):
        if request.url.path.endswith("/userAccounts"):
            return httpx.Response(200,json={"items":[{"PersonId":123}]})
        return httpx.Response(200,json={"items":[{"PersonNumber":"5189","names":[{"DisplayName":"Verified Person"}],"emails":[{"EmailAddress":"verified@example.test"}]}]})
    transport(monkeypatch,handler)
    identity=asyncio.run(server._oracle_verify("ramya.dm","test-password"))
    assert identity["person_number"]=="5189" and identity["name"]=="Verified Person"
@pytest.mark.parametrize("base", [None, "", "http://oracle.example.test"])
def test_unconfigured_or_insecure_oracle_signin_never_sends_credentials(monkeypatch, base):
    if base is None:
        monkeypatch.delenv("ORACLE_FUSION_BASE", raising=False)
    else:
        monkeypatch.setenv("ORACLE_FUSION_BASE", base)

    def no_network(**kwargs):
        pytest.fail("Sign-in must refuse credentials before opening an HTTP client")

    monkeypatch.setattr(httpx, "AsyncClient", no_network)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server._oracle_verify("synthetic-account", "test-password"))
    assert error.value.status_code == 503
