"""Disposable Authentik 2026.11.1 only. Run inside the isolated image, see runbook."""

import base64
import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import jwt
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now

from authentik.core.models import Application, Group
from authentik.core.tests.utils import (
    create_test_cert,
    create_test_flow,
    create_test_user,
)
from authentik.events.signals import SESSION_LOGIN_EVENT
from authentik.policies.models import PolicyBinding
from authentik.providers.oauth2.models import (
    ClientType,
    GrantType,
    OAuth2Provider,
    RedirectURI,
    RedirectURIMatchingMode,
    RefreshToken,
    ScopeMapping,
)
from authentik.sources.oauth.models import OAuthSource

audience = "https://plexintel.kabolly.com/mcp"
redirect = "https://fixture.invalid/callback"
marker = "plexintel_principal_type"
verifier = "v" * 64


def exercise():
    from authentik.brands.models import Brand

    Brand.objects.create(domain="testserver", default=True)
    from authentik.core.apps import Setup

    Setup.set(True)
    os.umask(0o077)
    key = create_test_cert()
    provider = OAuth2Provider.objects.create(
        name="Fixture",
        client_id="shared",
        signing_key=key,
        authorization_flow=create_test_flow(),
        client_type=ClientType.CONFIDENTIAL,
        include_claims_in_id_token=True,
        grant_types=[GrantType.AUTHORIZATION_CODE, GrantType.REFRESH_TOKEN],
        access_token_validity="minutes=5",
        refresh_token_threshold="hours=1",
        refresh_token_revoke_family_on_reuse=False,
        redirect_uris=[RedirectURI(RedirectURIMatchingMode.STRICT, redirect)],
    )
    app = Application.objects.create(
        name="Fixture", slug="plexintel-chatgpt", provider=provider
    )
    mapping = Path("/probe/authentik-enrollment.mapping").read_text()
    for scope in ("openid", "offline_access", "plexintel.read"):
        provider.property_mappings.add(
            ScopeMapping.objects.create(
                name=scope,
                scope_name=scope,
                expression=mapping if scope == "plexintel.read" else "return {}",
            )
        )
    user = create_test_user()
    group = Group.objects.create(name="fixture")
    for i, g in enumerate((group, Group.objects.create(name="other"))):
        PolicyBinding.objects.create(target=app, group=g, order=i)
    user.groups.add(group)
    source = OAuthSource.objects.create(
        name="Fixture", slug="google", provider_type="google"
    )
    service = Client(HTTP_HOST="auth.kabolly.com")

    def post(fields, wrong=False, path="token"):
        credentials = (
            ("wrong" if wrong else provider.client_id) + ":" + provider.client_secret
        )
        return service.post(
            "/application/o/" + path + "/",
            fields,
            secure=True,
            HTTP_AUTHORIZATION="Basic "
            + base64.b64encode(credentials.encode()).decode(),
        )

    def issue(switched=False, delegated=False, enrollment=False):
        browser = Client(HTTP_HOST="auth.kabolly.com")
        browser.force_login(user)
        session = browser.session
        from authentik.core.models import AuthenticatedSession

        active, _ = AuthenticatedSession.objects.get_or_create(
            session_id=session.session_key, defaults={"user": user}
        )
        session["authenticatedsession"] = active
        login = session[SESSION_LOGIN_EVENT]
        login.context["source"] = {
            "app": source._meta.app_label,
            "model_name": source._meta.model_name,
            "pk": str(source.pk),
        }
        login.context["is_user_switch"] = switched
        if delegated:
            login.user = {**login.user, "on_behalf_of": {"pk": -1}}
        session[SESSION_LOGIN_EVENT] = login
        session.save()
        from authentik.root.middleware import SessionMiddleware
        from django.conf import settings

        browser.cookies[settings.SESSION_COOKIE_NAME] = (
            SessionMiddleware.encode_session(session.session_key, user)
        )
        reply = browser.get(
            "/application/o/authorize/",
            dict(
                client_id=provider.client_id,
                redirect_uri=redirect,
                response_type="code",
                scope="plexintel.read" if enrollment else "openid offline_access plexintel.read",
                response_mode="form_post" if enrollment else "query",
                resource=audience,
                state="fixture",
                code_challenge_method="S256",
                code_challenge=base64.urlsafe_b64encode(
                    hashlib.sha256(verifier.encode()).digest()
                )
                .decode()
                .rstrip("="),
            ),
            secure=True,
        )
        if enrollment:
            assert reply.status_code == 302, reply.status_code
            challenge = browser.get(
                reverse("authentik_api:flow-executor", kwargs={"flow_slug": provider.authorization_flow.slug}),
                secure=True,
            ).json()
            assert challenge["component"] == "ak-stage-autosubmit"
            assert challenge["url"] == redirect
            fields = challenge["attrs"]
            assert set(fields) == {"state", "code"} and fields["state"] == "fixture"
            reply = service.post("/application/o/token/", dict(
                client_id=provider.client_id, client_secret=provider.client_secret,
                code=fields["code"], code_verifier=verifier, grant_type="authorization_code",
                redirect_uri=redirect,
            ), secure=True)
            assert reply.status_code == 200, reply.status_code
            assert "refresh_token" not in reply.json()
            return reply.json()
        assert reply.status_code == 302 and reply.url.startswith(redirect + "?code="), reply.status_code
        code = parse_qs(urlparse(reply.url).query)["code"][0]
        reply = post(
            dict(
                code=code,
                code_verifier=verifier,
                grant_type="authorization_code",
                redirect_uri=redirect,
            )
        )
        assert reply.status_code == 200, reply.status_code
        return reply.json()

    def check(token, positive=True):
        claims = jwt.decode(
            token["access_token"],
            key.public_key,
            algorithms=["RS256"],
            audience=audience,
        )
        assert (
            claims["azp"] == provider.client_id
            and claims["iss"]
            == "https://auth.kabolly.com/application/o/plexintel-chatgpt/"
        )
        assert (claims.get(marker) == "end_user") == positive
        assert claims["exp"] - claims["iat"] in (299, 300, 301)
        return claims["sub"]

    original = issue()
    sub = check(original)
    assert sub == user.uid
    enrollment_token = issue(enrollment=True)
    assert check(enrollment_token) == sub
    print("PASS enrollment form_post, read-only scope and same subject")

    def refresh(grant, denied=False, wrong=False):
        reply = post(
            dict(grant_type="refresh_token", refresh_token=grant["refresh_token"]),
            wrong=wrong,
        )
        if denied:
            assert reply.status_code in (400, 401), reply.status_code
            return
        assert reply.status_code == 200, reply.status_code
        return reply.json()

    def row(grant):
        from authentik.providers.oauth2.models import hash_refresh_token

        return RefreshToken.objects.get(
            token_hash=hash_refresh_token(grant["refresh_token"])
        )

    ordinary = refresh(original)
    assert check(ordinary) == sub and "refresh_token" not in ordinary
    refresh(original, wrong=True, denied=True)
    for name in (
        "client_credentials",
        "password",
        "urn:ietf:params:oauth:grant-type:token-exchange",
    ):
        assert post(dict(grant_type=name)).status_code in (400, 401)
    print("PASS code, active refresh, client and forbidden grants")
    first = row(original)
    first.expires = now() + timedelta(minutes=30)
    first.save(update_fields=["expires"])
    rotated = refresh(original)
    assert check(rotated) == sub and row(rotated).family == first.family
    first.refresh_from_db()
    assert first.revoked
    user.groups.remove(group)
    assert check(refresh(rotated), False) == sub
    user.groups.add(group)
    assert check(refresh(rotated)) == sub
    print("PASS rotation, entitlement loss and restoration")
    expired = row(rotated).session.session
    expired.expires = now() - timedelta(seconds=1)
    expired.save(update_fields=["expires"])
    assert check(refresh(rotated), False) == sub
    expired.delete()
    missing = refresh(rotated)
    assert check(missing, False) == sub
    again = issue()
    assert check(again) == sub
    assert (
        post(
            dict(token=rotated["refresh_token"], token_type_hint="refresh_token"),
            path="revoke",
        ).status_code
        == 200
    )
    assert not RefreshToken.objects.filter(family=first.family).exists()
    refresh(rotated, denied=True)
    check(refresh(again))
    print("PASS expiry, deletion, reconnection, family revocation")
    check(issue(switched=True), False)
    check(issue(delegated=True), False)
    source.enabled = False
    source.save(update_fields=["enabled"])
    check(refresh(again), False)
    source.enabled = True
    source.save(update_fields=["enabled"])
    user.type = "service_account"
    user.save(update_fields=["type"])
    check(refresh(again), False)
    user.is_active = False
    user.save(update_fields=["is_active"])
    refresh(again, denied=True)
    print(
        "PASS switch, delegated login, disabled source, service identity and deactivation"
    )
    if Path("/bridge").is_dir():
        from cryptography.hazmat.primitives import serialization

        pem = key.public_key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        Path("/bridge/test.json").write_text(
            json.dumps(
                {
                    "public": pem.decode(),
                    "enrollment": enrollment_token["access_token"],
                    "tokens": [
                        r["access_token"] for r in (original, ordinary, missing, again)
                    ],
                }
            )
        )


if connection.settings_dict["HOST"] != "/pg" or not connection.settings_dict[
    "NAME"
].startswith("probe_"):
    raise RuntimeError("Expected disposable issuer")
exercise()
