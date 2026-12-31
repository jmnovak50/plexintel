"""Synthetic contract for the exact review-only Authentik expression."""

from pathlib import Path
import sys
from textwrap import indent
from types import SimpleNamespace as Obj
import time

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

from api.services import enrollment as svc, mcp_auth


@pytest.fixture
def evaluate(monkeypatch):
    text = Path("docs/authentik-enrollment.mapping").read_text()
    scope = {}
    exec("def mapping(user,request,http_request,provider,token):\n" + indent(text, "    "), scope)
    source = Obj(
        objects=Obj(
            filter=lambda **kw: Obj(exists=lambda: kw == dict(pk=9, enabled=True, slug="google"))
        )
    )
    monkeypatch.setitem(sys.modules, "authentik.core.models", Obj(Source=source))
    monkeypatch.setitem(sys.modules, "authentik.events.signals", Obj(get_login_event=lambda s: s.login))

    def run(
        grant="authorization_code",
        *,
        active=True,
        kind="internal",
        session=True,
        expired=False,
        owner=7,
        actor=None,
        entitled=True,
        broad=False,
        current=True,
        family=True,
        source_id=9,
        switched=False,
        impersonated=False,
        same_login=True,
        login_present=True,
    ):
        user = Obj(
            pk=7,
            type=kind,
            is_active=active,
            email="same@example.invalid",
            username="a",
            attributes={"plexintel_principal_type": "end_user"},
        )
        groups = [
            Obj(
                group_id=i,
                group=Obj(is_member=lambda u: entitled),
                policy_id=None,
                user_id=None,
                negate=False,
                expiring=False,
                dry_run=False,
            )
            for i in (1, 2)
        ]
        app = Obj(
            slug="plexintel-chatgpt", policy_engine_mode="any", bindings=Obj(filter=lambda **kw: groups)
        )
        grants = ["authorization_code", "refresh_token"] + (["hybrid"] if broad else [])
        provider = Obj(pk=12, application=app, grant_types=grants)
        login = Obj(
            action="login",
            created=100 if same_login else 101,
            user={"pk": 7, **({"on_behalf_of": {}} if impersonated else {})},
            context={
                "source": dict(app="authentik_sources_oauth", model_name="oauthsource", pk=source_id),
                "is_user_switch": switched,
            },
        )
        token = Obj(
            provider_id=12,
            user_id=7,
            session_id=session,
            actor_id=actor,
            family=family,
            auth_time=100,
            session=Obj(
                user_id=owner,
                is_current=current,
                session=Obj(is_expired=expired),
                login=login if login_present else None,
            ),
        )
        http = Obj(method="POST", path="/application/o/token/", POST={"grant_type": grant})
        return scope["mapping"](user, Obj(user=user), http, provider, token)

    return run


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "service_account"},
        {"kind": "internal_service_account"},
        {"active": False},
        {"owner": 8},
        {"actor": 8},
        {"entitled": False},
        {"broad": True},
        {"current": False},
        {"expired": True},
        {"source_id": 10},
        {"switched": True},
        {"impersonated": True},
        {"same_login": False},
        {"login_present": False},
        {"grant": "refresh_token", "session": False},
        {"grant": "refresh_token", "family": False},
        {"grant": "refresh_token", "entitled": False},
        {"grant": "password"},
        {"grant": "client_credentials"},
        {"grant": "urn:ietf:params:oauth:grant-type:device_code"},
        {"grant": "urn:ietf:params:oauth:grant-type:token-exchange"},
        {"grant": "implicit"},
        {"grant": "hybrid"},
    ],
)
def test_no_positive_assertion_without_authoritative_evidence(evaluate, overrides):
    claims = evaluate(**overrides)
    assert "plexintel_principal_type" not in claims and claims["aud"] == svc.RESOURCE


def test_signed_refresh_continuity(evaluate, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(mcp_auth, "_get_signing_key", lambda *_: Obj(key=key.public_key()))
    for grant in ["authorization_code", "refresh_token"]:
        claims = evaluate(grant, kind="external")
        claims.update(
            iss=svc.ISSUER,
            sub="immutable",
            exp=int(time.time()) + 300,
            scope="plexintel.read offline_access",
            azp="shared",
            uid=grant,
        )
        token = jwt.encode(claims, key, "RS256")
        actor = mcp_auth.validate_oauth_identity(token, svc.OAUTH).context
        assert actor.end_user_key(authorized_client_id="shared") == (svc.ISSUER, "immutable")


@pytest.mark.parametrize(
    "lost",
    [
        {"session": False},
        {"expired": True},
        {"current": False},
        {"owner": 8},
        {"active": False},
        {"actor": 8},
        {"switched": True},
        {"impersonated": True},
        {"same_login": False},
        {"login_present": False},
        {"source_id": 11},
        {"entitled": False},
        {"broad": True},
    ],
)
def test_refresh_rechecks_original_evidence_even_with_a_family_and_scope(evaluate, monkeypatch, lost):
    """Reevaluate the exact review-only mapping and send the resulting JWT through the verifier."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(mcp_auth, "_get_signing_key", lambda *_: Obj(key=key.public_key()))

    def exchange(grant, client="shared", sub="original", **state):
        claims = evaluate(grant, family="same-family", **state)
        claims.update(
            iss=svc.ISSUER,
            aud=svc.RESOURCE,
            sub=sub,
            azp=client,
            exp=int(time.time()) + 300,
            scope="plexintel.read offline_access plexintel.self.v1",
        )
        signed = jwt.encode(claims, key, "RS256")
        actor = mcp_auth.validate_oauth_identity(signed, svc.OAUTH).context
        return actor.end_user_key(authorized_client_id="shared")

    original = exchange("authorization_code")
    assert original == (svc.ISSUER, "original")
    assert exchange("refresh_token") == original
    assert exchange("refresh_token", client="different") is None
    assert exchange("refresh_token", sub="replacement") != original
    assert exchange("refresh_token", **lost) is None
    # A new interactive authorization for an unchanged subject preserves its binding key.
    assert exchange("authorization_code") == original
