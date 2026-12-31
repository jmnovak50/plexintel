"""Offline probe for the reviewed Authentik 2026.11.1 grant implementation.

Run in a fresh interpreter with a directory of the three reviewed Python
files (see docs/pre-phase-e.md). Executes selected hash-pinned method bodies
against synthetic collaborators. Never imports the deployment or calls a service.
"""

import argparse
import ast
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sys
from textwrap import indent
from types import SimpleNamespace as Obj
from uuid import uuid4

HASHES = {
    "token.py": "30dae74a8a07bc13a698dc6c2c610e17caf8eab687da420d426986ac8164702a",
    "refresh_token.py": "6e767a746fa76d1cdc4c6dda985f055d0e6cd94a96ffec3ac6650466c96b04df",
    "id_token.py": "0038754c3950c606605bca348671a163ff3a9ce05b36b4643c43b4b3427ef3b8",
}


def load_methods(root, filename, name, methods, base, env):
    source = (root / filename).read_bytes()
    if sha256(source).hexdigest() != HASHES[filename]:
        raise ValueError(f"Review required for changed source in {filename}")
    cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == name)
    cls.body = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in methods]
    assert {n.name for n in cls.body} == set(methods)
    cls.decorator_list = []
    cls.bases = [ast.Name(id="Base", ctx=ast.Load())]
    for method in cls.body:
        method.decorator_list = []  # Skip tracing and Django instrumentation.
    module = ast.parse("from __future__ import annotations")
    module.body.append(cls)
    env["Base"] = base
    exec(compile(ast.fix_missing_locations(module), filename, "exec"), env)


def noop(*args, **kwargs):
    pass


class TokenError(Exception):
    pass


class Grant(Obj):
    revoked = False
    is_expired = False
    token = "fixture"
    at_hash = "fixture"
    start_family = save = refresh_from_db = noop
    lock_family = staticmethod(noop)
    token_query = staticmethod(lambda raw: raw)
    DoesNotExist = LookupError

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.user_id = self.user.pk
        self.provider_id = self.provider.pk
        self.session_id = bool(self.session)
        self.actor_id = None

    def consume(self, now):
        self.revoked = True
        return True


class ID:
    def __init__(self, provider, token):
        self.token = token

    def to_jwt(self, *args, **kwargs):
        return self  # Inspect the computed claims before signing.


class Params(Obj):
    def parse(self, request):
        # Confidential client authentication is assumed at this boundary.
        self.scope = set(request.POST.get("scope", "").split())


def main(root):
    if not __debug__:
        raise RuntimeError("Run without -O so assertions are enabled")
    now = datetime(2026, 12, 30, tzinfo=UTC)
    user = Obj(
        pk=7, uid="original", username="test", email="a@example.invalid", type="internal", is_active=True
    )
    login = Obj(
        action="login",
        created=now,
        user={"pk": 7},
        context={"source": {"pk": 9, "app": "authentik_sources_oauth", "model_name": "oauthsource"}},
    )
    session = Obj(
        user_id=7, is_current=True, session=Obj(is_expired=False, session_key="test"), login=login
    )
    state = Obj(member=True, refresh=None)
    groups = [
        Obj(
            group_id=i,
            group=Obj(is_member=lambda u: state.member),
            policy_id=None,
            user_id=None,
            negate=False,
            dry_run=False,
            expiring=False,
        )
        for i in (1, 2)
    ]
    app = Obj(
        slug="plexintel-chatgpt", policy_engine_mode="any", bindings=Obj(filter=lambda **kw: groups)
    )
    provider = Obj(
        pk=12,
        application=app,
        client_id="shared",
        sub_mode="hashed_user_id",
        grant_types=["authorization_code", "refresh_token"],
        include_claims_in_id_token=True,
        access_token_validity=timedelta(minutes=5),
        refresh_token_validity=timedelta(days=30),
        refresh_token_threshold=timedelta(hours=1),
        refresh_token_revoke_family_on_reuse=False,
        get_issuer=lambda request: "https://issuer.invalid/",
    )

    # Simulate the model manager and capture issuance, never a real token.
    class Refresh(Grant):
        objects = Obj(
            filter=lambda raw, provider: Obj(
                first=lambda: (
                    state.refresh
                    if state.refresh and state.refresh.provider is provider and raw == "fixture"
                    else None
                )
            )
        )

        def save(self):
            state.refresh = self

    env = dict(
        AccessToken=Grant,
        RefreshToken=Refresh,
        TokenError=TokenError,
        SCOPE_OFFLINE_ACCESS="offline_access",
        TOKEN_TYPE="Bearer",
        uuid4=uuid4,
        timezone=Obj(now=lambda: now),
        timedelta_from_string=lambda v: v,
        transaction=Obj(atomic=nullcontext),
        OAuth2SessionLogin=Obj(record=noop),
        UserActivity=Obj(objects=Obj(record=noop)),
        generate_id=lambda: "synthetic",
        hash_session_key=lambda _: "fixture",
        SubModes=Obj(HASHED_USER_ID="hashed_user_id"),
        PLAN_CONTEXT_METHOD="method",
        PLAN_CONTEXT_METHOD_ARGS="args",
        get_login_event=lambda s: s.login if s else None,
        EventAction=Obj(SUSPICIOUS_REQUEST="reuse"),
        Event=Obj(new=lambda **kw: Obj(from_http=noop)),
    )
    load_methods(root, "id_token.py", "IDToken", ["new", "_resolve_sub"], ID, env)
    load_methods(
        root,
        "token.py",
        "TokenView",
        ["create_code_response", "create_refresh_response", "_issue_refresh_response"],
        object,
        env,
    )
    load_methods(
        root,
        "refresh_token.py",
        "RefreshTokenTokenRequest",
        ["parse", "claim", "claim_reuse_grace", "reject_reuse"],
        Params,
        env,
    )
    mapping = (Path(__file__).resolve().parents[1] / "docs/authentik-enrollment.mapping").read_text()
    exec("def mapping(user,request,http_request,provider,token):\n" + indent(mapping, "    "), env)

    class UserInfo:
        def get_claims(self, p, t):
            return env["mapping"](t.user, Obj(user=t.user), self.request, p, t)

    sys.modules["authentik.providers.oauth2.views.userinfo"] = Obj(UserInfoView=UserInfo)
    sys.modules["authentik.events.signals"] = Obj(get_login_event=env["get_login_event"])
    sys.modules["authentik.core.models"] = Obj(
        Source=Obj(
            objects=Obj(
                filter=lambda **kw: Obj(exists=lambda: kw == dict(pk=9, enabled=True, slug="google"))
            )
        )
    )
    view = env["TokenView"]()
    view.provider = provider
    view.request = Obj(
        method="POST", path="/application/o/token/", POST={"grant_type": "authorization_code"}
    )
    view._add_cnf_to_id_token = view._get_id_token_jwt_type = noop
    view.params = Obj(
        authorization_code=Obj(
            user=user,
            scope={"plexintel.read", "offline_access"},
            auth_time=now,
            session=session,
            nonce="fixture",
            dpop_jkt=None,
            delete=noop,
        )
    )

    def refresh(scope=""):
        view.request.POST = dict(grant_type="refresh_token", refresh_token="fixture", scope=scope)
        view.params = env["RefreshTokenTokenRequest"](
            logger=Obj(info=noop, warning=noop), provider=view.provider
        )
        view.params.parse(view.request)
        return view.create_refresh_response()

    def denied(reason, scope=""):
        try:
            refresh(scope)
        except TokenError as exc:
            assert str(exc) == reason
        else:
            raise AssertionError("unexpected issuance")

    marker = "plexintel_principal_type"
    code = view.create_code_response()
    assert code["id_token"].claims[marker] == "end_user" and code["expires_in"] == 300
    first = state.refresh
    assert first.family and first.id_token.claims[marker] == "end_user"
    user.email = "changed@example.invalid"
    ordinary = refresh()
    assert ordinary["id_token"].sub == "original" and ordinary["id_token"].claims[marker] == "end_user"
    assert "refresh_token" not in ordinary
    denied("invalid_scope", "offline_access plexintel.self.v1")
    user.is_active = False
    denied("invalid_grant")
    user.is_active = True
    view.provider = Obj(pk=13)
    denied("invalid_grant")
    view.provider = provider
    state.member = False
    assert marker not in refresh()["id_token"].claims
    state.member = True
    assert refresh()["id_token"].claims[marker] == "end_user"  # Removal alone is reversible.
    first.session = None  # Model the installed SET_DEFAULT after session deletion.
    assert marker not in refresh()["id_token"].claims
    first.expires = now + timedelta(minutes=30)
    rotated = refresh()
    successor = state.refresh
    assert "refresh_token" in rotated and first.revoked and successor is not first
    assert successor.family == first.family and successor.auth_time == first.auth_time
    assert successor.session is None and successor.user is user and successor.scope == first.scope
    assert marker not in successor.id_token.claims and marker not in rotated["id_token"].claims
    assert marker not in refresh()["id_token"].claims
    state.refresh = first
    denied("invalid_grant")
    state.refresh = None  # Family removed at revocation.
    denied("invalid_grant")
    print(
        "PASS: issuance, scope, client, deactivation, entitlement, session loss, rotation and revocation"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_directory", type=Path)
    main(parser.parse_args().source_directory)
