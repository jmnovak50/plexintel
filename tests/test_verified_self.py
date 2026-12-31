"""Real signed JWTs, disposable Phase B/C/D database and synthetic HTTPS transports."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import json
import time
from types import SimpleNamespace

import anyio
from fastapi import FastAPI
import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg2
import pytest

from api.services import enrollment as enroll, mcp_auth, mcp_server as mcp
from api.services import viewer_directory, verified_self as access, watch_analytics as wa
from tests.test_enrollment import OWN, SUB, cfg, sources, store  # noqa: F401
from tests.test_principal_foundation import key  # noqa: F401
from tests.test_tracearr_client import SERVER, START, event, metadata, mock, response, tc, uid
from tests.test_viewer_identity import person
from tests.test_viewer_sync import database  # noqa: F401
from tests.test_watch_analytics import query


def report(**changes):
    return query(
        scope="self",
        metrics=[
            "playback_count",
            "watch_time_ms",
            "movie_plays",
            "episode_plays",
            "average_engagement",
            "active_users",
        ],
        breakdowns=[
            {"id": "who", "dimensions": ["user"]},
            {"id": "trend", "dimensions": ["day"]},
            {"id": "clients", "dimensions": ["platform", "device"]},
            {"id": "titles", "dimensions": ["item"], "sort": {"metric": "playback_count"}, "limit": 5},
        ],
        **changes,
    )


@pytest.fixture
def token(key, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mcp_auth, "_get_signing_key", lambda *_: SimpleNamespace(key=key.public_key()))
    # Deliberately misleading legacy administrator mapping for both subjects.
    monkeypatch.setattr(
        mcp_auth, "get_user_by_email", lambda _: dict(user_id=3, username="owner", is_admin=True)
    )

    def issue(sub="first", **changes):
        claims = dict(
            iss=enroll.ISSUER,
            aud=enroll.RESOURCE,
            exp=int(time.time()) + 300,
            azp="shared",
            scope="plexintel.read",
            plexintel_principal_type="end_user",
            grant_type="authorization_code",
            email=SUB.display,
            sub=sub,
        )
        return jwt.encode({**claims, **changes}, key, "RS256")

    return issue


def validate(bearer):
    return mcp_auth.validate_bearer_token(bearer, enroll.OAUTH).context


@pytest.fixture
def linked_subjects():
    return [
        (replace(SUB, key=(enroll.ISSUER, sub)), plex)
        for sub, plex in [("first", 88), ("second", 99), ("owner", 77)]
    ]


@pytest.fixture
def setup(store, cfg, sources, database, tmp_path, monkeypatch, linked_subjects):  # noqa: F811
    store.execute("""CREATE ROLE plexintel_self_reader LOGIN NOINHERIT;
       CREATE TABLE public.library(rating_key integer, media_type text, title text, year integer,
          show_title text, season_number integer, episode_number integer, duration bigint, private text);
       INSERT INTO public.library VALUES (4,'movie','Synthetic',2026,NULL,NULL,NULL,300000,NULL);""")
    store.execute((OWN / "003_reporting.sql").read_text())
    store.connection.commit()

    def connect(_):
        conn = database()
        with conn.cursor() as login:
            login.execute("SET SESSION AUTHORIZATION plexintel_self_reader")
            login.execute("SET TRANSACTION READ ONLY")
        return conn

    monkeypatch.setattr(access, "_connect", connect)
    for subject, plex in linked_subjects:
        evidence = enroll.resolve(cfg, plex)
        snapshot = enroll.submit(cfg, subject, "preview", evidence)
        assert enroll.submit(cfg, subject, "confirm", evidence, snapshot) == "created"
    config = tmp_path / "self.json"
    values = cfg.model_dump(mode="json", include=set(enroll.DirectoryConfig.model_fields))
    values.update(db_password="y" * 40, owner_token="synthetic-owner")
    config.write_text(json.dumps(values))
    config.chmod(0o600)
    monkeypatch.setenv("PLEXINTEL_SELF_REPORT_CONFIG", str(config))
    signer = Ed25519PrivateKey.generate()
    state = SimpleNamespace(
        attestation=None,
        people=sources.people,
        shares=sources.shares,
        owner=sources.owner,
        cursor=store,
        trace=[],
        plex=[],
        history=[],
        rows=1,
        version="v3.5.0",
        status="up",
        change=lambda: None,
        fault=None,
        wait=None,
        settings=tc.Settings.load().model_copy(
            update={
                "verified_self_enabled": True,
                "verified_self_attestor": signer.public_key().public_bytes_raw().hex(),
                "verified_self_tracearr_build": "59f2db012c8e7b0e97b9602b8b1baaa96dbe5f46",
            }
        ),
    )
    monkeypatch.setattr(tc.Settings, "load", lambda: state.settings)
    monkeypatch.setattr(wa, "read_local", lambda *_: pytest.fail("general database"))
    for method in ("check", "get"):
        monkeypatch.setattr(wa.history.cache, method, lambda *_a, **_k: pytest.fail("server cache"))

    real_client = httpx.Client

    def plex(req):
        state.plex.append(req.url.path)
        assert req.headers["X-Plex-Token"] == "synthetic-owner"
        assert req.url.host == "plex.tv" and not req.url.query
        if state.fault == "plex":
            raise httpx.ReadTimeout("secret")
        if req.url.path == "/users/account":
            return httpx.Response(200, text='<user id="%s" username="%s"/>' % state.owner)
        if req.url.path == "/api/resources":
            return httpx.Response(
                200,
                text='<MediaContainer><Device clientIdentifier="machine" owned="1" provides="server"/></MediaContainer>',
            )
        assert req.url.path == "/api/servers/machine/shared_servers"
        shares = "".join(
            '<SharedServer userID="%s" username="%s" acceptedAt="1"/>' % pair for pair in state.shares
        )
        return httpx.Response(
            200, text=f'<MediaContainer size="{len(state.shares)}">{shares}</MediaContainer>'
        )

    # Restore the actual directory reader replaced by the enrollment fixture.
    monkeypatch.setattr(viewer_directory, "live_shares", LIVE_SHARES)
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(plex), **kwargs)
    )

    async def send(req):
        result = await serve(req)
        nonce = req.headers.get("X-PlexIntel-Challenge")
        if nonce and state.attestation != "absent":
            image = "sha256:changed" if state.attestation == "upgrade" else tc.REVIEWED_IMAGE
            message = "\n".join((
                "plexintel.tracearr/1", state.settings.verified_self_tracearr_build,
                tc.REVIEWED_MANIFEST, image, str(state.settings.server_id),
                "old" if state.attestation == "replay" else nonce,
                "GET", str(req.url), hashlib.sha256(result.content).hexdigest(),
            )).encode()
            result.headers["X-PlexIntel-Attestation"] = signer.sign(message).hex()
        return result

    async def serve(req):
        path = req.url.path.split("/public/")[1]
        state.trace.append(path)
        if state.fault == "retry_once":
            state.fault = None
            raise httpx.ConnectError("transient")
        if state.fault == "trace":
            raise httpx.ConnectError("secret")
        if path == "servers":
            data = metadata(req).json()
            data["tracearr_version"] = state.version
            data["data"][0]["status"] = state.status
            return httpx.Response(200, json=data)
        if path == "users":
            assert req.url.params["include_removed"] == "true"
            offset = int(req.url.params.get("cursor", "0"))
            people = state.people[offset : offset + 100]
            return response(
                [p.model_dump(mode="json") for p in people],
                cursor=str(offset + 100) if len(people) == 100 else None,
            )
        if path.startswith("users/"):
            user = next(p for p in state.people if str(p.id) == path.split("/")[1])
            return httpx.Response(200, json=user.model_dump(mode="json"))
        if path != "history":
            return metadata(req)
        args = req.url.params
        assert args["server_id"] == SERVER
        identity = args["user_id"]
        state.history.append(identity)
        if state.wait:
            await state.wait()
        member = {uid(9): 4, uid(10): 5, uid(11): 6}[identity]
        start = datetime.fromisoformat(args["since"]) if "since" in args else START
        offset = int(args.get("cursor", "0"))
        n = min(state.rows - offset, 100)
        items = [
            event(
                4 + state.rows - 1 - i,
                started_at=tc.instant(start + timedelta(milliseconds=state.rows - i)),
                platform="ios",
                device="Private iPhone",
                duration_ms=member * 37500,
                user={"id": identity, "server_user_id": uid(member)},
            )
            for i in range(offset, offset + n)
        ]
        if state.fault == "alien":
            items[-1]["user"]["id"] = uid(10)
        if state.fault == "alias":
            items[-1]["user"]["server_user_id"] = uid(1)
        if state.fault == "server":
            items[-1]["server_id"] = uid(50)
        state.change()
        # Tracearr v3.5.0 emits a cursor on every full page, including the last.
        return response(items, cursor=str(offset + n) if n == 100 else None)

    monkeypatch.setattr(wa, "Tracearr", lambda settings: mock(settings, send))
    try:
        yield state
    finally:
        store.connection.rollback()
        store.execute("DROP OWNED BY plexintel_self_reader; DROP ROLE plexintel_self_reader")
        store.connection.commit()


LIVE_SHARES = viewer_directory.live_shares


def test_same_email_distinct_bindings_and_admin_self(setup, token):
    for sub, viewer, ms in [("first", 9, 150000), ("second", 10, 187500), ("owner", 11, 225000)]:
        actor = validate(token(sub))
        assert actor.is_admin and actor.user_id == 3
        result = anyio.run(wa.statistics, actor, report(compare="previous_period"))
        assert result.strategy == "direct" and result.scope == "self"
        assert result.current.totals.values["watch_time_ms"] == ms
        assert result.current.totals.values["average_engagement"] == ms / 300000
        assert result.previous.totals.plays == 1
        assert result.current.breakdowns["who"].rows[0].dimensions == {"user": "Self"}
        assert setup.history[-2:] == [uid(viewer)] * 2
        assert all(
            x not in result.model_dump_json()
            for x in (uid(viewer), SUB.display, "Private", "synthetic-owner")
        )
    assert len(setup.plex) == 18 and len(setup.trace) == 18


def mutate(state, sql):
    state.cursor.execute(sql)
    state.cursor.connection.commit()


@pytest.mark.parametrize(
    "sql,code",
    [
        (
            "UPDATE plexintel_ownership.personal_ownership SET status='suspended', revision=revision+1 WHERE local_id=1",
            "ownership_inactive",
        ),
        (
            "UPDATE plexintel_ownership.personal_ownership SET status='revoked', revision=revision+1 WHERE local_id=1",
            "ownership_inactive",
        ),
        (
            "DELETE FROM public.users WHERE user_id=1; INSERT INTO public.users VALUES(1,'one','A')",
            "ownership_inactive",
        ),
        ("UPDATE public.users SET friendly_name='Changed' WHERE user_id=1", "identity_unresolved"),
        ("UPDATE plexintel_analytics.viewer_refresh SET state='failed'", "identity_unresolved"),
        (
            "UPDATE plexintel_analytics.viewer_link SET verified_at=now()-interval '37 hours'",
            "identity_unresolved",
        ),
        (
            "UPDATE plexintel_analytics.viewer_link SET external_id='123' WHERE local_id=1",
            "identity_unresolved",
        ),
        (
            "UPDATE plexintel_analytics.viewer_link SET local_id=1 WHERE local_id=2",
            "identity_unresolved",
        ),
    ],
)
def test_invalid_binding_before_history(setup, token, sql, code):
    mutate(setup, sql)
    with pytest.raises(wa.AnalyticsError, match=code):
        anyio.run(wa.statistics, validate(token()), report())
    assert not setup.trace and not setup.plex


@pytest.mark.parametrize(
    "fault,code",
    [
        ("alien", "incomplete"),
        ("alias", "incomplete"),
        ("server", "incomplete"),
        ("plex", "source_unavailable"),
        ("trace", "source_unavailable"),
    ],
)
def test_failures_never_reuse_previous_success(setup, token, fault, code):
    actor = validate(token())
    assert anyio.run(wa.statistics, actor, report()).current.totals.plays == 1
    setup.fault = fault
    with pytest.raises(wa.AnalyticsError, match=code):
        anyio.run(wa.statistics, actor, report())


@pytest.mark.parametrize(
    "change", ["share", "owner", "trace", "revoked", "audit", "expired", "outage", "disabled"]
)
def test_recheck_during_delivery(setup, token, change, monkeypatch):
    actor = validate(token("owner" if change == "owner" else "first"))

    def invalidate():
        if change == "share":
            setup.shares = []
        elif change == "owner":
            setup.people[2].plex_account_id = None
        elif change == "trace":
            setup.people[0].accounts[0].external_user_id = "99"
        elif change == "revoked":
            mutate(
                setup,
                "UPDATE plexintel_ownership.personal_ownership SET status='revoked', revision=revision+1 WHERE local_id=1",
            )
        elif change == "audit":
            mutate(
                setup,
                """INSERT INTO plexintel_analytics.viewer_change(server_id,account_id,after_state)
                SELECT server_id,account_id,after_state FROM plexintel_analytics.viewer_change
                WHERE after_state->>'local_id'='1'""",
            )
        elif change == "expired":
            monkeypatch.setattr(
                mcp_auth, "time", SimpleNamespace(time=lambda: actor.principal.expires_at)
            )
        elif change == "outage":
            setup.fault = "plex"
        else:
            setup.settings = setup.settings.model_copy(update={"verified_self_enabled": False})

    setup.change = invalidate
    with pytest.raises(
        wa.AnalyticsError,
        match={
            "expired": "oauth_required",
            "disabled": "personal_disabled",
            "revoked": "ownership_inactive",
            "outage": "source_unavailable",
        }.get(change, "identity_unresolved"),
    ):
        anyio.run(wa.statistics, actor, report())
    assert len(setup.history) == 1


def test_reader_isolated_and_rollback(setup):
    for sql in [
        "SELECT * FROM plexintel_ownership.personal_ownership",
        "SELECT * FROM public.users",
        "SELECT private FROM public.library",
        "SELECT * FROM plexintel_analytics.viewer_link",
        "SELECT * FROM plexintel_ownership.enrollment_config",
        "SELECT plexintel_ownership.submit_enrollment('',NULL)",
        "DELETE FROM plexintel_ownership.ownership_change",
        "UPDATE plexintel_ownership.personal_ownership SET status='revoked'",
        "SET ROLE plexintel_enrollment",
        "SET ROLE plexintel_ownership_owner",
    ]:
        with closing(access._connect(None)) as conn, conn.cursor() as cur:
            conn.commit()
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(sql)
    mutate(setup, (OWN / "rollback_reporting.sql").read_text())
    setup.cursor.execute("SELECT count(*) FROM plexintel_ownership.ownership_change")
    assert setup.cursor.fetchone() == (3,)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        access.resolve(access.configuration(setup.settings), SUB.key)
    mutate(setup, "GRANT SELECT ON public.users TO plexintel_self_reader")
    with pytest.raises(psycopg2.Error, match="Unexpected reporting privileges"):
        setup.cursor.execute((OWN / "003_reporting.sql").read_text())


def test_disabled_and_ineligible(setup, token, monkeypatch):
    for kwargs in [
        {"azp": "other"},
        {"act": {}},
        {"plexintel_principal_type": "service"},
        {"plexintel_principal_type": None},
        {"grant_type": "client_credentials"},
        {"aud": [enroll.RESOURCE, "other"]},
    ]:
        with pytest.raises(wa.AnalyticsError, match="oauth_required"):
            anyio.run(wa.statistics, validate(token(**kwargs)), report())
    for kwargs in [{"scope": "other"}, {"exp": 1}, {"sub": ""}, {"aud": "other"}, {"iss": "another"}]:
        assert validate(token(**kwargs)) is None
    actor = validate(token())
    with pytest.raises(wa.AnalyticsError, match="expired"):
        anyio.run(lambda: wa.statistics(actor, report(), prepared_only=True))
    monkeypatch.delenv("PLEXINTEL_SELF_REPORT_CONFIG")
    with pytest.raises(wa.AnalyticsError, match="personal_disabled"):
        anyio.run(wa.statistics, actor, report())
    assert not setup.plex and not setup.trace


def test_concurrency_timeout_and_release(setup, token, monkeypatch):
    async def run():
        first, second = validate(token()), validate(token("second"))
        gate = anyio.Event()
        waiting = anyio.Event()
        results = []

        async def wait():
            if len(setup.history) == 2:
                waiting.set()
            await gate.wait()

        setup.wait = wait

        async def run_one(actor):
            result = await wa.statistics(actor, report())
            results.append(result.current.totals.values["watch_time_ms"])

        async with anyio.create_task_group() as tg:
            tg.start_soon(run_one, first)
            tg.start_soon(run_one, second)
            with anyio.fail_after(6):
                await waiting.wait()
            with pytest.raises(wa.AnalyticsError, match="busy"):
                await wa.statistics(first, report())
            gate.set()
        assert sorted(results) == [150000, 187500]
        setup.wait = anyio.sleep_forever
        with monkeypatch.context() as mp:
            mp.setattr(wa, "MAX_SECONDS", 0.3)
            with pytest.raises(wa.AnalyticsError, match="budget_exceeded"):
                await wa.statistics(first, report())
        setup.wait = None
        await run_one(first)

    anyio.run(run)


@pytest.fixture
def personal_mcp(setup, monkeypatch):
    # Exercise the release configuration, including both full directory checks.
    setup.settings = setup.settings.model_copy(update={
        "verified_self_attestor": None, "verified_self_tracearr_build": None,
    })
    app = FastAPI()
    app.add_middleware(mcp.MCPPathCompatibilityMiddleware)
    app.mount("/mcp", mcp.mcp_mount_app)
    runtime = mcp.MCPRuntimeSettings(
        True,
        "jwt",
        None,
        (),
        enroll.ISSUER,
        enroll.RESOURCE,
        "email",
        enroll.RESOURCE,
        ("plexintel.read",),
        None,
    )
    monkeypatch.setattr(mcp, "get_setting_value", lambda k, default=None: default)
    monkeypatch.setattr(mcp, "get_mcp_runtime_settings", lambda: runtime)
    monkeypatch.setattr(mcp, "get_mcp_oauth_settings", lambda: enroll.OAUTH)
    return app


def test_signed_mcp_personal_wire(setup, token, personal_mcp, caplog):
    app = personal_mcp

    async def run():
        async with (
            mcp.mcp_runtime.lifespan(),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client,
        ):

            async def call(name, bearer, q, extra=None):
                args = {"query": q} if name.startswith("show") else q
                r = await client.post(
                    "/mcp",
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": "Bearer " + bearer,
                        "MCP-Protocol-Version": "2025-11-25",
                        "X-OpenWebUI-User-Email": "other@example.invalid",
                    },
                    json={
                        "id": 1,
                        "jsonrpc": "2.0",
                        "method": "tools/call",
                        "params": {"name": name, "arguments": {**args, **(extra or {})}},
                    },
                )
                return r.json()["result"]

            q = report().model_dump(mode="json", exclude_none=True)
            del q["scope"]  # Both tools default to self without identity selectors.
            for name in ("get_watch_statistics", "show_watch_statistics"):
                for sub, ms in [("first", 150000), ("second", 187500)]:
                    data = (await call(name, token(sub, email=None, grant_type="refresh_token"), q))[
                        "structuredContent"
                    ]
                    result = data.get("report", data)
                    assert (
                        result["scope"] == "self"
                        and result["current"]["totals"]["values"]["watch_time_ms"] == ms
                    )
                missing = await call(name, token("missing"), q)
                assert missing["isError"] and access.ENROLL_URL in str(missing)
                for selector in (
                    {"viewer": "owner"},
                    {"user": "one"},
                    {"user_id": 1},
                    {"email": SUB.display},
                ):
                    denied = await call(name, token(), {**q, **selector})
                    assert denied["isError"] and "structuredContent" not in denied
                for overrides, expected in [
                    ({"azp": "wrong"}, "oauth_required"),
                    ({"grant_type": None}, "oauth_required"),
                    ({"gty": "refresh_token"}, "oauth_required"),
                    ({"exp": 1}, "Authentication required"),
                ]:
                    denied = await call(name, token(**overrides), q)
                    assert denied["isError"] and expected in str(denied)
                    assert denied["_meta"]["mcp/www_authenticate"]
                denied = await call(name, token(email=None), dict(q, scope="server"))
                assert denied["isError"]
            mutate(
                setup,
                "UPDATE plexintel_ownership.personal_ownership SET status='suspended', revision=revision+1 WHERE local_id=1",
            )
            inactive = await call("show_watch_statistics", token(), q)
            assert "ownership_inactive" in str(inactive) and access.ENROLL_URL not in str(inactive)
            assert setup.history == [uid(9), uid(10)] * 2

    anyio.run(run)
    assert "synthetic-owner" not in caplog.text and SUB.display not in caplog.text


def test_direct_workloads(setup, token, monkeypatch):
    """Measure signed validation, both live checks and restricted reads separately from aggregation."""
    timing = []
    original_verify = access.Authorization.verify
    original_resolve = access.resolve

    def measured(function, *args):
        begin = time.perf_counter()
        result = function(*args)
        timing.append(time.perf_counter() - begin)
        return result

    async def verify(*args):
        begin = time.perf_counter()
        await original_verify(*args)
        timing.append(time.perf_counter() - begin)

    monkeypatch.setattr(access.Authorization, "verify", verify)
    monkeypatch.setattr(access, "resolve", lambda *args: measured(original_resolve, *args))

    async def run():
        for rows, comparison in [(25, None), (500, "previous_period"), (2000, None)]:
            setup.rows = rows
            for _ in range(3):
                setup.plex.clear()
                setup.trace.clear()
                timing.clear()
                bearer = token()
                q = report(compare=comparison)
                begin = time.perf_counter()
                actor = measured(validate, bearer)
                result = await wa.statistics(actor, q)
                assert result.current.totals.plays == rows and len(timing) == 5
                pages = (rows // 100 + 1) * (2 if comparison else 1)
                assert len(setup.plex) == 6
                assert setup.trace == ["servers", "users"] + ["history"] * pages + ["servers", "users"]
                print(
                    "personal_fixture",
                    rows,
                    comparison,
                    "authorization_ms",
                    round(sum(timing) * 1000, 2),
                    "total_ms",
                    round((time.perf_counter() - begin) * 1000, 2),
                    "plex",
                    len(setup.plex),
                    "tracearr",
                    len(setup.trace),
                )

    anyio.run(run)


def test_initial_membership_absent_and_ambiguous(setup, token):
    actor = validate(token())
    shares = setup.shares
    for invalid in [[], shares + [shares[0]], shares + [("1", "owner")]]:
        setup.shares = invalid
        with pytest.raises(wa.AnalyticsError, match="identity_unresolved"):
            anyio.run(wa.statistics, actor, report())
    setup.shares = shares
    setup.people[1].plex_account_id = "88"
    with pytest.raises(wa.AnalyticsError, match="identity_unresolved"):
        anyio.run(wa.statistics, actor, report())
    assert not setup.history


def test_no_direct_cache_for_lifetime(setup, token):
    lifetime = report(period={"named": "lifetime"})
    for sub in ["first", "second"]:
        result = anyio.run(wa.statistics, validate(token(sub)), lifetime)
        assert result.strategy == "direct"
    assert setup.history == [uid(9), uid(10)]


@pytest.mark.parametrize(
    "period,rows,pages",
    [
        ({"last": 7, "unit": "days"}, 28, 1),
        ({"last": 31, "unit": "days"}, 124, 2),
        ({"last": 1, "unit": "years"}, 1460, 15),
        ({"named": "lifetime"}, 1999, 20),
        ({"named": "lifetime"}, 2000, 21),
    ],
)
def test_personal_windows_use_complete_cursors(setup, token, period, rows, pages):
    setup.rows = rows
    result = anyio.run(wa.statistics, validate(token()), report(period=period))
    assert result.current.totals.plays == rows and result.strategy == "direct"
    assert setup.history == [uid(9)] * pages
    assert setup.trace == ["servers", "users"] + ["history"] * pages + ["servers", "users"]
    assert len(setup.plex) == 6


@pytest.mark.parametrize("case", ["too_many", "two_windows", "directory", "unpinned", "retry"])
def test_budget_is_shared_with_final_authorization(setup, token, case):
    setup.rows = 2000
    q = report(period={"named": "lifetime"})
    if case == "too_many":
        setup.rows += 1
    elif case == "two_windows":
        setup.rows = 1000
        q = report(compare="previous_period")
    elif case == "directory":
        setup.people.extend(person(100 + i, 300 + i, str(1000 + i)) for i in range(97))
    elif case == "unpinned":
        setup.settings = setup.settings.model_copy(update={"verified_self_tracearr_build": None})
    elif case == "retry":
        setup.fault = "retry_once"
    with pytest.raises(wa.AnalyticsError, match="budget_exceeded"):
        anyio.run(wa.statistics, validate(token()), q)
    assert len(setup.trace) <= 25
    if case == "unpinned":
        assert setup.trace[:4] == ["servers", "docs", "users", "users/" + uid(9)]
    if case == "two_windows":
        assert setup.history == [uid(9)] * 22


@pytest.mark.parametrize(
    "change,code",
    [
        ("version", "binding_unavailable"),
        ("offline", "binding_unavailable"),
        ("removed", "identity_unresolved"),
        ("duplicate", "identity_unresolved"),
        ("final_outage", "source_unavailable"),
    ],
)
def test_last_page_cannot_bypass_final_directory(setup, token, change, code):
    setup.rows = 2000

    def invalidate():
        if len(setup.history) != 21:
            return
        if change == "version":
            setup.version = "v3.5.1"
        elif change == "offline":
            setup.status = "down"
        elif change == "removed":
            setup.people[0].accounts[0].removed_at = START
        elif change == "duplicate":
            setup.people.append(person(62, 63, "88"))
        else:
            setup.fault = "trace"

    setup.change = invalidate
    with pytest.raises(wa.AnalyticsError, match=code):
        anyio.run(wa.statistics, validate(token()), report())
    assert len(setup.history) == 21 and len(setup.plex) == 6


def test_pinned_build_rejects_version_mismatch(setup, token):
    setup.version = "v3.4.0"
    with pytest.raises(wa.AnalyticsError, match="unsupported"):
        anyio.run(wa.statistics, validate(token()), report())
    assert setup.trace == ["servers"]


def test_dedicated_connectors_ignore_general_database_credentials(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DATABASE_URL", "postgresql://general:fixture@localhost/app")
    monkeypatch.setenv("PGUSER", "general")
    attempts = []

    def connect(dsn, **kwargs):
        attempts.append(psycopg2.extensions.parse_dsn(dsn) | kwargs)
        raise psycopg2.OperationalError("unavailable")

    monkeypatch.setattr(psycopg2, "connect", connect)
    reader = enroll.DirectoryConfig(**{k: getattr(cfg, k) for k in enroll.DirectoryConfig.model_fields})
    for module, config in [(access, reader), (enroll, cfg)]:
        with pytest.raises(psycopg2.OperationalError):
            module._connect(config)
    assert [c["user"] for c in attempts] == ["plexintel_self_reader", "plexintel_enrollment"]
    assert all(
        c["sslmode"] == "verify-full" and c["host"] == cfg.db_host and c["dbname"] == cfg.db_name
        for c in attempts
    )
    assert "default_transaction_read_only=on" in attempts[0]["options"]


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGOPTIONS", "PGSERVICE"])
def test_personal_connectors_reject_environment_overrides(cfg, monkeypatch, variable):
    from api.db.connection import DatabaseConfigurationError

    monkeypatch.setenv(variable, "untrusted")
    monkeypatch.setattr(psycopg2, "connect", lambda *_a, **_kw: pytest.fail("unexpected connection"))
    for module in (access, enroll):
        with pytest.raises(DatabaseConfigurationError):
            module._connect(cfg)


@pytest.mark.parametrize("failure", ["absent", "upgrade", "replay", "no_key", "final", "history"])
def test_attestation_is_mandatory_throughout_report(setup, token, failure):
    if failure == "no_key":
        setup.settings = setup.settings.model_copy(update={"verified_self_attestor": None})
    elif failure == "final":
        def invalidate():
            setup.attestation = "absent"
        setup.change = invalidate
    elif failure == "history":
        async def change_build():
            setup.attestation = "upgrade"
        setup.wait = change_build
    else:
        setup.attestation = failure
    with pytest.raises(wa.AnalyticsError, match="build_unverified"):
        anyio.run(wa.statistics, validate(token()), report())
    assert len(setup.trace) <= 4
