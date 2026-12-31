"""Synthetic Authentik, browser, Plex, Tracearr and disposable PostgreSQL enrollment."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import hmac
import json
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import jwt
import psycopg2
from psycopg2 import sql
import pytest
from starlette.middleware.cors import CORSMiddleware

from api.routes import enrollment as web
from api.services import enrollment as svc, mcp_auth, viewer_directory, viewer_identity
from tests.test_tracearr_client import SERVER, config
from tests.test_viewer_identity import person
from tests.test_viewer_sync import database, MIGRATIONS  # noqa: F401


OWN = MIGRATIONS.parent / "ownership"
SUB = svc.Subject((svc.ISSUER, "first"), "shared", 2**31, "same@example.invalid")
KEY = "a6" * 32
P = svc.PATH


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    value = svc.Config(
        enabled=True,
        client_id="shared",
        client_secret="x" * 40,
        machine="machine",
        server=UUID(SERVER),
        evidence_key=KEY,
        owner_id=77,
        owner_token="owner-secret",
        db_host="db.invalid",
        db_name="fixture",
        db_password="f" * 40,
        db_ca=tmp_path / "ca",
    )
    monkeypatch.setattr(svc.Config, "load", lambda: value)
    settings = config(tmp_path, identity_machine_id="machine", catalog_verified=True)
    monkeypatch.setattr(svc.Settings, "load", lambda: settings)
    return value


@pytest.fixture
def sources(monkeypatch, cfg):
    info = SimpleNamespace(
        owner=("77", "owner"),
        shares=[("88", "one"), ("99", "two")],
        people=[person(), person(5, 10, "99"), person(6, 11, "1", plex_account_id="77")],
    )

    async def directory(settings):
        return info.people

    monkeypatch.setattr(svc.viewer_sync, "directory", directory)
    monkeypatch.setattr(viewer_directory, "live_shares", lambda *_: (info.owner, info.shares))
    return info


@pytest.fixture
def store(database, cfg, sources, monkeypatch):  # noqa: F811
    with closing(database()) as admin, admin.cursor() as cur:
        cur.execute("""CREATE EXTENSION pgcrypto;
            CREATE TABLE public.users(user_id integer PRIMARY KEY, username text, friendly_name text);
            INSERT INTO public.users VALUES(1,'one','A'),(2,'two','B'),(3,'owner','C');
            CREATE ROLE plexintel_ownership_owner NOLOGIN;
            CREATE ROLE plexintel_enrollment LOGIN NOINHERIT;""")
        cur.execute((MIGRATIONS / "001_viewers.sql").read_text())
        cur.execute("GRANT REFERENCES(user_id) ON public.users TO plexintel_ownership_owner")
        db = sql.Identifier(admin.info.dbname)
        cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO plexintel_ownership_owner").format(db))
        cur.execute("SET LOCAL ROLE plexintel_ownership_owner")
        cur.execute((OWN / "001_ownership.sql").read_text())
        cur.execute(
            "RESET ROLE; REVOKE REFERENCES(user_id) ON public.users FROM plexintel_ownership_owner"
        )
        cur.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM plexintel_ownership_owner").format(db))
        cur.execute((OWN / "002_enrollment.sql").read_text())
        cur.execute(
            """INSERT INTO plexintel_ownership.enrollment_config
                     (verification_key,issuer,client_id,server_id,machine_id)
                     VALUES (%s,%s,%s,%s,'machine')""",
            (bytes.fromhex(KEY), svc.ISSUER, cfg.client_id, SERVER),
        )
        roster, members = [], []
        for local, name, friendly, plex in [
            (1, "one", "A", 88),
            (2, "two", "B", 99),
            (3, "owner", "C", 77),
        ]:
            roster.append(
                dict(
                    username=name,
                    user_id=plex,
                    is_active=1,
                    is_archived=0,
                    is_admin=local == 3,
                    _proof=viewer_directory.label_proof(name, friendly),
                )
            )
            members.append((local, name, friendly, [plex]))
        viewer_identity.reconcile(admin, UUID(SERVER), cfg.machine, sources.people, roster, members)
        cur.execute(
            """INSERT INTO plexintel_analytics.viewer_refresh
          (server_id,run_id,state,attempts,attempted_at,succeeded_at)
          VALUES (%s,1,'success',1,now(),clock_timestamp())""",
            (SERVER,),
        )
        admin.commit()

        def connect(_):
            conn = database()
            with conn.cursor() as login:
                login.execute("SET SESSION AUTHORIZATION plexintel_enrollment")
            return conn

        monkeypatch.setattr(svc, "_connect", connect)
        try:
            yield cur
        finally:
            admin.rollback()
            cur.execute(
                "DROP OWNED BY plexintel_ownership_owner CASCADE; DROP ROLE plexintel_ownership_owner;"
                "DROP ROLE plexintel_enrollment"
            )
            admin.commit()


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def browser(cfg, sources, key, monkeypatch):
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"])
    app.include_router(web.router)
    monkeypatch.setattr(web, "_steps", web.BrowserSteps())
    monkeypatch.setattr(mcp_auth, "_get_signing_key", lambda *_: SimpleNamespace(key=key.public_key()))
    monkeypatch.setattr(mcp_auth, "get_user_by_email", lambda *_: pytest.fail("legacy email query"))
    data = SimpleNamespace(
        app=app, overrides={}, plex=88, pending=False, pins=0, auth_codes={}, fail=None, switched=False
    )
    original_client = httpx.Client

    def send(request):
        url = str(request.url)
        assert "temporary-secret" not in url and "synthetic-code" not in url
        if url == svc.AUTH + "/application/o/token/":
            body = parse_qs(request.content.decode())
            assert body["redirect_uri"] == [svc.CALLBACK]
            assert body["grant_type"] == ["authorization_code"]
            challenge = svc.urlsafe_b64encode(hashlib.sha256(body["code_verifier"][0].encode()).digest())
            if data.auth_codes.pop(body["code"][0], "") != challenge.decode().rstrip("="):
                return httpx.Response(400)
            claims = {
                "iss": svc.ISSUER,
                "aud": svc.RESOURCE,
                "azp": "shared",
                "sub": "first",
                "scope": "plexintel.read",
                "exp": int(time.time()) + 300,
                "email": SUB.display,
                "plexintel_principal_type": "end_user",
                "grant_type": "authorization_code",
                **data.overrides,
            }
            return httpx.Response(
                200, json={"token_type": "Bearer", "access_token": jwt.encode(claims, key, "RS256")}
            )
        if data.fail == "plex":
            raise httpx.ConnectError("temporary-secret")
        client = request.headers["X-Plex-Client-Identifier"]
        if url == "https://plex.tv/users/account":
            assert request.headers["X-Plex-Token"] == "temporary-secret"
            return httpx.Response(200, json={"user": {"username": "<fixture>", "id": data.plex}})
        assert url in ("https://plex.tv/api/v2/pins", "https://plex.tv/api/v2/pins/123")
        if request.method == "POST":
            data.pins += 1
        token = 'authToken="temporary-secret"' if request.method == "GET" and not data.pending else ""
        pin_id = 456 if data.switched and request.method == "GET" else 123
        return httpx.Response(
            200, text=f'<pin id="{pin_id}" code="ABCD" clientIdentifier="{client}" {token}/>'
        )

    def client(**kwargs):
        return original_client(transport=httpx.MockTransport(send), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    return data


def post(client, action, data, origin=svc.ORIGIN):
    return client.post(P + "/" + action, data=data, headers={"Origin": origin}, follow_redirects=False)


def click(client, page, action):
    csrf = re.search('name="csrf" value="([^"]+)"', page.text)[1]
    return post(client, action, {"csrf": csrf})


def start(client, browser):
    page = client.get(P)
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert "HttpOnly" in page.headers["set-cookie"] and "Secure" in page.headers["set-cookie"]
    redirect = click(client, page, "start")
    assert redirect.status_code == 303
    params = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert params["response_mode"] == ["form_post"] and params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["plexintel.read"] and params["redirect_uri"] == [svc.CALLBACK]
    code = "synthetic-code-" + web._nonce()
    browser.auth_codes[code] = params["code_challenge"][0]
    return {"state": params["state"][0], "code": code}


def login(client, browser):
    return post(client, "callback", start(client, browser), svc.AUTH)


def preview(client, browser):
    page = click(client, login(client, browser), "plex")
    assert "ABCD" in page.text
    return click(client, page, "check")


def test_two_users_same_email_and_owner(browser, store, caplog):
    for i, (subject, plex) in enumerate([("first", 88), ("second", 99), ("third", 77)], 1):
        browser.overrides["sub"] = subject
        browser.plex = plex
        with TestClient(browser.app, base_url=svc.ORIGIN) as client:
            page = preview(client, browser)
            assert page.status_code == 200 and "&lt;fixture&gt;" in page.text and str(plex) in page.text
            assert "temporary-secret" not in page.text and KEY not in page.text
            cookie = client.cookies.get(web.COOKIE)
            confirmed = click(client, page, "confirm")
            assert confirmed.status_code == 200 and "Accounts linked" in confirmed.text
            assert "still disabled" not in confirmed.text
            assert "Already linked" in login(client, browser).text and browser.pins == i
            client.cookies.set(web.COOKIE, cookie)
            assert click(client, page, "confirm").status_code == 403
    store.execute(
        "SELECT subject,plex_account_id,local_id FROM plexintel_ownership.personal_ownership ORDER BY local_id"
    )
    assert store.fetchall() == [("first", 88, 1), ("second", 99, 2), ("third", 77, 3)]
    store.execute("SELECT * FROM plexintel_ownership.ownership_change")
    events = store.fetchall()
    assert len(events) == 3 and all(x[-1] == "verified" and x[3] == svc.ROLE for x in events)
    for secret in ("temporary-secret", "owner-secret", "synthetic-code", KEY, SUB.display):
        assert secret not in str(events) + caplog.text


@pytest.mark.parametrize(
    "overrides",
    [
        {"azp": "other"},
        {"aud": [svc.RESOURCE, "https://another.invalid"]},
        {"grant_type": "refresh_token"},
        {"grant_type": None},
        {"gty": "client_credentials"},
        {"is_service_account": True},
        {"act": {"sub": "delegate"}},
        {"plexintel_principal_type": "unknown"},
        {"plexintel_principal_type": None},
        {"scope": "plexintel.read offline_access"},
        {"exp": 1},
        {"sub": ""},
        {"iss": svc.ISSUER[:-1]},
    ],
)
def test_rejects_ineligible_grants(browser, overrides, monkeypatch):
    browser.overrides = overrides
    monkeypatch.setattr(svc, "submit", lambda *_: pytest.fail("ineligible principal"))
    with TestClient(browser.app, base_url=svc.ORIGIN) as client:
        assert login(client, browser).status_code == 403 and browser.pins == 0


def test_state_pkce_csrf_expiry_and_session_substitution(browser, monkeypatch):
    monkeypatch.setattr(svc, "submit", lambda *_: "available")
    with (
        TestClient(browser.app, base_url=svc.ORIGIN) as a,
        TestClient(browser.app, base_url=svc.ORIGIN) as b,
    ):
        first, second = start(a, browser), start(b, browser)
        assert post(b, "callback", first, svc.AUTH).status_code == 403
        assert post(a, "callback", dict(first, code=second["code"]), svc.AUTH).status_code == 403
        assert post(a, "callback", start(a, browser), "https://other.invalid").status_code == 403
        assert a.get(P + "?user=anything").status_code == 404
        assert a.get(P, headers={"Origin": "https://other.invalid"}).status_code == 404
        assert a.get(P, headers={"Authorization": "Bearer fixture"}).status_code == 404
        assert a.get(P + "/callback").status_code == 405
        page = login(a, browser)
        assert click(b, page, "plex").status_code == 403
        assert post(a, "plex", {"csrf": "incorrect"}).status_code == 403
        current = start(a, browser)
        session = a.cookies.get(web.COOKIE)
        web._steps.items[session] = replace(web._steps.items[session], deadline=time.time() - 1)
        assert post(a, "callback", current, svc.AUTH).status_code == 403


def test_concurrent_step_consumption():
    step = web.Step("confirm", time.time() + 10)
    store = web.BrowserSteps()
    store.items["cookie"] = step

    def consume(_):
        try:
            return store.consume("cookie", "confirm", step.nonce) is step
        except svc.Denied:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(consume, range(6))) == 1


@pytest.mark.parametrize(
    "failure", ["pending", "switched", "plex", "tracearr", "removed", "identity", "fields", "expired"]
)
def test_aborted_or_changed_confirmation(browser, sources, monkeypatch, failure):
    calls = []

    def submit(cfg, subject, op, *args):
        calls.append(op)
        return "available" if op == "status" else "f" * 64

    monkeypatch.setattr(svc, "submit", submit)
    with TestClient(browser.app, base_url=svc.ORIGIN) as client:
        pin = click(client, login(client, browser), "plex")
        if failure == "pending":
            browser.pending = True
            assert "ABCD" in click(client, pin, "check").text
            return
        browser.switched = failure == "switched"
        browser.fail = failure
        page = click(client, pin, "check")
        if failure in ("switched", "plex"):
            assert page.status_code == 403 and "temporary-secret" not in page.text
            return
        assert page.status_code == 200
        if failure == "tracearr":

            async def fail(_):
                raise TimeoutError

            monkeypatch.setattr(svc.viewer_sync, "directory", fail)
        if failure == "removed":
            sources.shares = []
        if failure == "identity":
            sources.people = [person(identity=23)]
        if failure == "expired":
            session = client.cookies.get(web.COOKIE)
            web._steps.items[session] = replace(web._steps.items[session], deadline=0)
        if failure == "fields":
            csrf = re.search('name="csrf" value="([^"]+)"', page.text)[1]
            response = post(client, "confirm", {"csrf": csrf, "plex": "99"})
        else:
            response = click(client, page, "confirm")
        assert response.status_code == 403 and "confirm" not in calls


def test_reject_wrong_server_ambiguous_owner_and_duplicates(sources, cfg):
    with pytest.raises(svc.Denied):
        svc.resolve(cfg.model_copy(update={"machine": "other"}), 88)
    sources.people = [person(external="1")]
    with pytest.raises(svc.Denied):
        svc.resolve(cfg, 77)
    sources.people = [person(external="1", plex_account_id="99")]
    with pytest.raises(svc.Denied):
        svc.resolve(cfg, 77)
    sources.people = [person(), person(9, 10, "88")]
    with pytest.raises(svc.Denied):
        svc.resolve(cfg, 88)
    sources.people = [person()]
    sources.shares.append(("88", "duplicate"))
    with pytest.raises(svc.Denied):
        svc.resolve(cfg, 88)


def test_restricted_interface_and_rollback(store, cfg):
    with closing(svc._connect(cfg)) as conn, conn.cursor() as cur:
        for statement in [
            "SELECT * FROM plexintel_ownership.enrollment_config",
            "UPDATE plexintel_ownership.personal_ownership SET status='active'",
            "DELETE FROM plexintel_ownership.ownership_change",
            "INSERT INTO plexintel_ownership.personal_ownership DEFAULT VALUES",
            "UPDATE plexintel_analytics.viewer_link SET status='verified'",
            "SELECT * FROM public.users",
            "CREATE ROLE unrelated",
        ]:
            cur.execute("SAVEPOINT denied")
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(statement)
            cur.execute("ROLLBACK TO denied")
        cur.execute("SELECT pg_current_xact_id()::text")
        payload = json.dumps(
            dict(
                sub="first",
                iss=svc.ISSUER,
                client="shared",
                expires=int(time.time()) + 5,
                tx=cur.fetchone()[0],
                op="status",
            )
        )
        signature = hmac.digest(bytes.fromhex(KEY), payload.encode(), "sha256")
        query = "SELECT plexintel_ownership.submit_enrollment(%s,%s)"
        cur.execute(query, (payload, b"wrong"))
        assert cur.fetchone() == ("denied",)
        cur.execute(query, (payload, signature))
        assert cur.fetchone() == ("available",)
        conn.commit()
        cur.execute(query, (payload, signature))
        assert cur.fetchone() == ("denied",)
    store.execute((OWN / "rollback_enrollment.sql").read_text())
    store.execute("SELECT count(*) FROM plexintel_ownership.personal_ownership")
    assert store.fetchone() == (0,)
    store.execute("SELECT to_regclass('plexintel_ownership.enrollment_config')")
    assert store.fetchone() == (None,)


def test_enrollment_disabled_without_private_config(monkeypatch):
    monkeypatch.delenv("PLEXINTEL_ENROLLMENT_CONFIG", raising=False)
    app = FastAPI()
    app.include_router(web.router)
    with TestClient(app, base_url=svc.ORIGIN) as client:
        assert client.get(P).status_code == 404
        assert post(client, "start", {"csrf": "fake"}).status_code == 404
        assert not client.cookies and P not in app.openapi()["paths"]


def test_phase_c_retirement_preserves_existing_ownership_and_history(store, cfg):
    evidence = svc.resolve(cfg, 88)
    snapshot = svc.submit(cfg, SUB, "preview", evidence)
    assert svc.submit(cfg, SUB, "confirm", evidence, snapshot) == "created"
    store.execute((OWN / "rollback_enrollment.sql").read_text())
    store.execute("""SELECT o.status,c.event FROM plexintel_ownership.personal_ownership o
        JOIN plexintel_ownership.ownership_change c USING (binding_id,revision)""")
    assert store.fetchall() == [("active", "verified")]
    store.execute("SELECT to_regprocedure('plexintel_ownership.submit_enrollment(text,bytea)')")
    assert store.fetchone() == (None,)


def test_reconciliation_in_progress_or_disputed_audit_deny(store, cfg):
    evidence = svc.resolve(cfg, 88)
    snapshot = svc.submit(cfg, SUB, "preview", evidence)
    store.execute(
        "SELECT pg_advisory_xact_lock(hashtext('plexintel.viewer_sync'),hashtext(%s))", (SERVER,)
    )
    with pytest.raises(svc.Denied):
        svc.submit(cfg, SUB, "confirm", evidence, snapshot)
    store.execute(
        """INSERT INTO plexintel_analytics.viewer_change(server_id,account_id,after_state)
                     VALUES (%s,%s,'{"status":"changed"}')""",
        (SERVER, evidence.account),
    )
    store.connection.commit()
    with pytest.raises(svc.Denied):
        svc.submit(cfg, SUB, "confirm", evidence, snapshot)
    store.execute("SELECT count(*) FROM plexintel_ownership.personal_ownership")
    assert store.fetchone() == (0,)


def test_concurrent_ownership_recovery_and_reservations(store, cfg):
    evidence = svc.resolve(cfg, 88)
    snapshot = svc.submit(cfg, SUB, "preview", evidence)
    other = replace(SUB, key=(svc.ISSUER, "other"))
    second = svc.submit(cfg, other, "preview", evidence)
    with pytest.raises(svc.Denied):
        svc.submit(cfg, other, "confirm", evidence, snapshot)

    def confirm(actor):
        try:
            return svc.submit(cfg, actor, "confirm", evidence, snapshot if actor == SUB else second)
        except svc.Denied:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(confirm, [SUB, other]))
    assert sorted(outcomes) == ["created", "denied"]
    winner = (SUB, other)[outcomes.index("created")]
    assert svc.submit(cfg, winner, "status") == "linked"
    for revision, state in [(2, "suspended"), (3, "revoked")]:
        store.execute(
            "UPDATE plexintel_ownership.personal_ownership SET status=%s,revision=%s", (state, revision)
        )
        store.connection.commit()
        for actor in [SUB, other]:
            with pytest.raises(svc.Denied):
                svc.submit(cfg, actor, "preview", evidence)
        with pytest.raises(svc.Denied):
            svc.submit(cfg, winner, "status")
    store.execute("SELECT event FROM plexintel_ownership.ownership_change ORDER BY revision")
    assert store.fetchall() == [("verified",), ("suspended",), ("revoked",)]


def test_stale_or_inconsistent_evidence_and_local_recreation(store, cfg):
    evidence = svc.resolve(cfg, 88)
    snapshot = svc.submit(cfg, SUB, "preview", evidence)
    with pytest.raises(svc.Denied):
        svc.submit(cfg, SUB, "confirm", evidence, "0" * 64)
    for command in [
        "UPDATE plexintel_analytics.viewer_refresh SET state='failed'",
        "UPDATE plexintel_analytics.viewer_link SET verified_at=now()-interval '37 hours'",
        "UPDATE plexintel_analytics.viewer_link SET identity_id=gen_random_uuid()",
        "UPDATE public.users SET username='changed'",
        "DELETE FROM public.users WHERE user_id=1; INSERT INTO public.users VALUES(1,'one','A')",
    ]:
        store.execute("BEGIN")
        store.execute(command)
        store.connection.commit()
        with pytest.raises(svc.Denied):
            svc.submit(cfg, SUB, "confirm", evidence, snapshot)
        if command.startswith("DELETE"):
            break
        store.execute("UPDATE plexintel_analytics.viewer_refresh SET state='success'")
        store.execute("""UPDATE plexintel_analytics.viewer_link SET verified_at=observed_at,
                          identity_id=(SELECT (after_state->>'identity_id')::uuid
                            FROM plexintel_analytics.viewer_change v
                            WHERE v.account_id=viewer_link.account_id)""")
        store.execute(
            "UPDATE public.users SET username=CASE user_id WHEN 1 THEN 'one' WHEN 2 THEN 'two' ELSE 'owner' END"
        )
        store.connection.commit()
        assert svc.submit(cfg, SUB, "preview", evidence) == snapshot
