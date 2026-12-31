"""Signed synthetic credentials only. No provider, Plex or database access."""
from dataclasses import replace
import time
from types import SimpleNamespace
from unittest.mock import Mock

import anyio
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import jwt
import pytest
from pydantic import ValidationError

from api.routes import agent_tools
from api.services import mcp_auth as auth, mcp_server, plex_service, watch_analytics
from tests.test_tracearr_client import LINK, config
from tests.test_watch_analytics import query


ISSUER = "https://issuer.invalid/application/o/shared/"
RESOURCE = "https://resource.invalid/mcp"
CLIENT = "shared-client"
SETTINGS = auth.MCPOAuthSettings(ISSUER, RESOURCE, "email", RESOURCE)


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def signed(key, monkeypatch):
    monkeypatch.setattr(auth, "_get_signing_key", lambda *_: SimpleNamespace(key=key.public_key()))
    monkeypatch.setattr(auth, "get_mcp_oauth_settings", lambda: SETTINGS)
    monkeypatch.setattr(auth, "get_user_by_email", lambda _: dict(user_id=1, username="test", is_admin=True))
    monkeypatch.delenv("PLEXINTEL_AGENT_SERVICE_TOKEN_FILE", raising=False)

    def encode(*, omit=(), **overrides):
        claims = {
            "iss": ISSUER, "sub": "Subject", "aud": RESOURCE, "azp": CLIENT,
            "exp": int(time.time()) + 300, "scope": "plexintel.read offline_access",
            "email": "test@example.invalid", "uid": "never-retain-this",
            "plexintel_principal_type": "end_user", "grant_type": "authorization_code", **overrides,
        }
        return jwt.encode({k: v for k, v in claims.items() if k not in omit}, key, algorithm="RS256")

    return encode


def test_minimal_principal_same_email_distinct_subjects_and_changed_profile(signed, monkeypatch):
    expiry = int(time.time()) + 299
    token = signed(exp=expiry, unnecessary="sensitive-extra")
    result = auth.validate_bearer_token(token)
    actor = result.context
    assert result.status is auth.MCPTokenStatus.VALID and result.claims is None
    assert actor.auth_method == "jwt" and actor.is_admin and actor.user_id == 1
    assert actor.principal == auth.OAuthPrincipal(
        ISSUER, "Subject", expiry, frozenset({"plexintel.read", "offline_access"}),
        CLIENT, auth.PrincipalKind.END_USER, "authorization_code",
    )
    assert actor.end_user_key(authorized_client_id=CLIENT) == (ISSUER, "Subject")
    assert actor.end_user_key(authorized_client_id="different") is None
    assert actor.end_user_key(authorized_client_id="") is None
    for secret in (token, "Subject", "never-retain-this", "sensitive-extra"):
        assert secret not in repr(result)
    second = auth.authenticate_bearer_token(signed(sub="subject"))
    assert actor.user_id == second.user_id and actor.email == second.email
    assert second.end_user_key(authorized_client_id=CLIENT) == (ISSUER, "subject")
    renamed = auth.authenticate_bearer_token(signed(email="new@example.invalid", uid="different"))
    assert renamed.end_user_key(authorized_client_id=CLIENT) == (ISSUER, "Subject")
    missing = auth.validate_bearer_token(signed(omit=["email"]))
    assert missing.status is auth.MCPTokenStatus.UNMAPPED_EMAIL
    assert missing.context.principal.subject == "Subject" and missing.context.user_id is None
    monkeypatch.setattr(auth.time, "time", lambda: expiry)
    assert actor.end_user_key(authorized_client_id=CLIENT) is None


@pytest.mark.parametrize("omit,changed", [
    (["iss"], {}), (["sub"], {}), (["exp"], {}), (["aud"], {}), (["scope"], {}),
    ([], {"iss": ISSUER.rstrip("/")}), ([], {"aud": "other"}), ([], {"scope": "openid"}),
    ([], {"exp": 1}), ([], {"exp": True}), ([], {"exp": "9999999999"}),
    ([], {"exp": []}), ([], {"exp": float("inf")}), ([], {"sub": " "}),
    ([], {"sub": "subject\n"}), ([], {"sub": 1}), ([], {"azp": []}),
    ([], {"azp": " "}), ([], {"client_id": "conflict"}),
    ([], {"scope": ["plexintel.read", 123]}), ([], {"scp": {"role": "admin"}}),
])
def test_invalid_credentials_never_reach_local_mapping(signed, monkeypatch, omit, changed):
    lookup = Mock(side_effect=AssertionError("Unexpected local lookup"))
    monkeypatch.setattr(auth, "get_user_by_email", lookup)
    result = auth.validate_bearer_token(signed(omit=omit, **changed))
    assert result.context is None and result.claims is None
    assert result.status is not auth.MCPTokenStatus.VALID
    lookup.assert_not_called()


@pytest.mark.parametrize("overrides,kind", [
    ({"omit": ["plexintel_principal_type"]}, "unclassified"),
    ({"omit": ["azp"]}, "unclassified"),
    ({"omit": ["azp"], "client_id": CLIENT}, "unclassified"),
    ({"plexintel_principal_type": "service"}, "service"),
    ({"grant_type": "client_credentials"}, "service"),
    ({"gty": "client-credentials"}, "service"),
    ({"is_service_account": True}, "service"),
    ({"act": {"sub": "another"}}, "delegated"),
    ({"impersonator": "another"}, "delegated"),
    ({"grant_type": "unknown"}, "unclassified"),
    ({"omit": ["grant_type"]}, "unclassified"),
    ({"omit": ["grant_type"], "gty": "refresh_token"}, "unclassified"),
    ({"grant_type": "authorization_code", "gty": "refresh_token"}, "unclassified"),
])
def test_non_user_and_unproven_grants_have_no_end_user_key(signed, overrides, kind):
    actor = auth.authenticate_bearer_token(signed(**overrides))
    assert actor.principal.kind.value == kind
    assert actor.end_user_key(authorized_client_id=CLIENT) is None


def test_unauthorized_client_and_static_mapping_do_not_supply_keys(signed):
    other = auth.authenticate_bearer_token(signed(azp="another"))
    assert other.end_user_key(authorized_client_id=CLIENT) is None
    static = auth.resolve_context_from_email("test@example.invalid", "static")
    assert static.principal is None and static.end_user_key(authorized_client_id=CLIENT) is None
    assert replace(other, auth_method="static").end_user_key(authorized_client_id="another") is None


def test_mcp_request_context_scoped_and_header_cannot_override_jwt(signed, monkeypatch):
    settings = mcp_server.MCPRuntimeSettings(
        True, "jwt", None, (), ISSUER, RESOURCE, "email", RESOURCE,
        ("plexintel.read",), "X-OpenWebUI-User-Email",
    )
    monkeypatch.setattr(mcp_server, "get_mcp_runtime_settings", lambda: settings)
    seen = []

    async def downstream(scope, receive, send):
        seen.append(mcp_server.get_current_mcp_auth_context())
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = mcp_server.MCPAccessControlApp(SimpleNamespace(get_asgi_app=lambda: downstream))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=RESOURCE) as client:
            await client.get("/", headers={"Authorization": "Bearer " + signed(),
                                           "X-OpenWebUI-User-Email": "different@example.invalid"})
            assert mcp_server.get_current_mcp_auth_context() is None
            await client.get("/")

    anyio.run(exercise)
    assert seen[0].principal.subject == "Subject" and seen[0].email == "test@example.invalid"
    assert seen[1] is None


def test_rest_real_validator_still_denies_mapped_jwt_pending_separate_fix(signed, monkeypatch):
    app = FastAPI()
    app.include_router(agent_tools.router, prefix="/api/agent")
    query = Mock()
    monkeypatch.setattr(agent_tools, "get_agent_watch_history", query)
    with TestClient(app) as client:
        response = client.get("/api/agent/watch-history", headers={"Authorization": "Bearer " + signed()})
    assert response.status_code == 401
    assert response.json()["detail"] == "Access token requires an expiration"
    query.assert_not_called()


def test_new_setting_never_grants_access_or_relaxes_machine_guard(signed, tmp_path):
    actor = auth.authenticate_bearer_token(signed())
    assert config(tmp_path).verified_self_enabled is False
    machine = dict(identity_machine_id="machine", catalog_verified=True, reviewed=[LINK])
    for enabled in [False, True]:
        settings = config(tmp_path, **machine, verified_self_enabled=enabled)
        assert watch_analytics.authorize(actor, query(), settings) is None
        with pytest.raises(watch_analytics.AnalyticsError, match="personal_disabled"):
            watch_analytics.authorize(actor, query(scope="self"), settings)
        with pytest.raises(ValidationError):
            config(tmp_path, **machine, verified_self_enabled=enabled, personal_enabled=True)
    with pytest.raises(ValidationError):
        config(tmp_path, verified_self_enabled="true")


@pytest.mark.parametrize("value,expected", [
    (1234, 1234), ("1234", 1234), (None, None), (True, None), (1.5, None), (-1, None),
    (0, None), ("001", None), (" 3", None), ("１２", None), ("5" * 32, None), (2**63, None),
])
def test_plex_account_id_json_preserves_login_fields(monkeypatch, value, expected):
    monkeypatch.setattr(plex_service, "_build_plex_headers", lambda **kwargs: {})
    user = {"username": "login", "email": "login@example.invalid", "id": value, "authToken": "ignored"}
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, json={"user": user}))
    profile = {"username": "login", "email": "login@example.invalid"}
    if expected is not None:
        profile["plex_account_id"] = expected
    assert plex_service.get_plex_user_info("fixture") == profile


def test_plex_account_id_xml_and_unauthorized(monkeypatch):
    monkeypatch.setattr(plex_service, "_build_plex_headers", lambda **kwargs: {})
    for xml, expected in [('<user id="9001" username="login"/>', 9001), ('<user username="login"/>', None)]:
        response = httpx.Response(200, text=xml, headers={"Content-Type": "application/xml"})
        monkeypatch.setattr(httpx, "get", lambda *a, **kw: response)
        profile = plex_service.get_plex_user_info("fixture")
        assert profile["username"] == "login" and profile.get("plex_account_id") == expected
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(401))
    assert plex_service.get_plex_user_info("fixture") is None
