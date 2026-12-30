import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import anyio
import httpx
import pytest
from pydantic import ValidationError

from api.services import tracearr_client as tc
from api.services import watch_analytics as wa
from api.services.mcp_auth import MCPAuthContext
from scripts.review_tracearr_accounts import reconcile
from tests.test_tracearr_client import (
    ADMIN,
    END,
    LINK,
    SERVER,
    START,
    config,
    event,
    metadata,
    mock,
    response,
    uid,
)


def query(**options):
    return wa.Query(
        **{"period": {"start": tc.instant(START), "end": tc.instant(END)}, "scope": "server", **options}
    )


@pytest.mark.parametrize("day,hours", [("2026-03-08", 23), ("2026-11-01", 25), ("2026-12-25", 24)])
def test_dst_calendar(day, hours):
    q = query(period={"calendar": "day", "on": day}, timezone="America/Chicago", compare="previous_period")
    zone, ((start, end), (previous, boundary)) = wa.windows(q, datetime(2027, 1, 1, tzinfo=UTC), 31)
    assert start == boundary and end - start == timedelta(hours=hours)
    assert start.astimezone(zone).hour == end.astimezone(zone).hour == 0
    assert previous < start


def test_rolling_and_local_month_bounds():
    now = datetime(2026, 11, 2, 6, 0, 0, 123456, tzinfo=UTC)
    q = query(period={"last": 72, "unit": "hours"}, timezone="America/Chicago", compare="previous_period")
    _, ((start, end), (prior, previous_end)) = wa.windows(q, now, 31)
    assert end.microsecond == 123000 and end - start == start - prior == timedelta(hours=72)
    assert previous_end == start
    _, ((start, end),) = wa.windows(query(period={"calendar": "month", "on": "2024-02-21"}), now, 31)
    assert end - start == timedelta(days=29)
    assert len(wa.windows(query(period={"calendar": "year", "on": "2024-01-01"}), now, 31)[1]) == 1
    assert len(wa.windows(query(period={"calendar": "year", "on": "2024-01-01"}), now, 366)[1]) == 1


@pytest.mark.parametrize(
    "options",
    [
        {"period": {"start": "2026-01-01", "end": tc.instant(END)}},
        {"period": {"start": "2026-01-01T00:00:00.0001Z", "end": tc.instant(END)}},
        {"scope": "user"},
        {"scope": "self", "user": "name"},
        {"metrics": ["completed"]},
        {"metrics": ["active_users", "active_users"]},
        {"breakdowns": [{"id": "x", "dimensions": ["user", "user"]}]},
        {"breakdowns": [{"id": "x", "dimensions": ["geo_region"]}]},
        {"breakdowns": [{"id": "x", "dimensions": ["user"], "sort": {"metric": "repeat_plays"}}]},
        {"filters": {"server_id": SERVER}},
    ],
)
def test_contract_validation(options):
    with pytest.raises(ValidationError):
        query(**options)


def test_metrics_denominators_and_unknowns():
    plays = [
        tc.Play.model_validate(e)
        for e in [
            event(5, media_id=uid(99), segment_count=3, duration_ms=150000, watched=False),
            event(4, media_id=uid(99), duration_ms=600000, watched=True),
            event(3, media_id=uid(98), media_type="episode", show_media_id=uid(50), duration_ms=200000),
        ]
    ]
    runtimes = {plays[0].id: 300000, plays[1].id: 300000}
    result = wa.measures(plays, wa.DEFINITIONS, runtimes)
    assert result.eligible_runtimes == 2 and result.plays == 3
    assert result.values == {
        "playback_count": 3,
        "watch_time_ms": 950000,
        "active_users": 1,
        "unique_items": 2,
        "unique_series": 1,
        "movie_plays": 2,
        "episode_plays": 1,
        "average_duration_ms": 316666.667,
        "source_watched_count": 1,
        "engaged_count": 2,
        "average_engagement": 0.75,
        "repeat_plays": 1,
    }
    plays.append(tc.Play.model_validate(event(6, media_id=None)))
    result = wa.measures(plays, wa.DEFINITIONS, {})
    assert result.missing_item_ids == 1 and result.values["unique_items"] is None
    assert result.values["average_engagement"] is None and result.values["engaged_count"] is None
    empty = wa.measures([], wa.DEFINITIONS, {})
    assert empty.values["playback_count"] == 0 and empty.values["average_duration_ms"] is None
    assert (
        wa.changes(wa.Report.model_construct(totals=result), wa.Report.model_construct(totals=empty))[
            "active_users"
        ].percent
        is None
    )


def test_runtime_requires_positive_catalog_and_matching_metadata():
    events = [
        tc.Play.model_validate(e)
        for e in [
            event(5),
            event(6),
            event(7, media_type="episode", show_title="Show", season_number=1, episode_number=3),
            event(8, media_id=None),
        ]
    ]
    rows = [
        (5, "movie", "Synthetic", 2026, None, None, None, 50000),
        (6, "movie", "Synthetic", 2012, None, None, None, 60000),
        (7, "episode", "Episode", 2025, "Show", 1, 3, 70000),
    ]
    with patch.object(wa, "read_local", return_value=rows):
        assert wa.runtime_map(events) == {events[0].id: 50000, events[2].id: 70000}


@pytest.mark.parametrize(
    "actor,options,code",
    [
        (None, {}, "forbidden"),
        (dict(ADMIN, auth_method="static"), {}, "forbidden"),
        (dict(ADMIN, user_id=None), {}, "forbidden"),
        (dict(ADMIN, is_admin=False), {}, "forbidden"),
        (dict(ADMIN, is_admin=False), {"scope": "user", "user": "Test viewer"}, "forbidden"),
        (ADMIN, {"scope": "self"}, "personal_disabled"),
    ],
)
def test_denials_no_upstream(tmp_path, actor, options, code):
    with (
        patch.object(tc.Settings, "load", return_value=config(tmp_path)),
        patch.object(wa, "Tracearr") as client,
    ):
        with pytest.raises(wa.AnalyticsError, match=code):
            anyio.run(wa.statistics, MCPAuthContext(**actor) if actor else None, query(**options))
        client.assert_not_called()


def test_missing_link_or_ambiguous_actor(tmp_path):
    with (
        patch.object(tc.Settings, "load", return_value=config(tmp_path, personal_enabled=True)),
        patch.object(wa, "Tracearr") as client,
        patch.object(wa, "read_local", return_value=[(1, "test", True)] * 2),
    ):
        for scope, code in (("self", "personal_disabled"), ("server", "identity_unresolved")):
            with pytest.raises(wa.AnalyticsError, match=code):
                anyio.run(wa.statistics, MCPAuthContext(**ADMIN), query(scope=scope))
        client.assert_not_called()


def execute(settings, q, handler, actor=ADMIN):
    with (
        patch.object(tc.Settings, "load", return_value=settings),
        patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, handler)),
        patch.object(wa, "read_local", return_value=[(1, "test", actor["is_admin"])]),
    ):
        return anyio.run(wa.statistics, MCPAuthContext(**actor), q)


@pytest.mark.parametrize("scope", ["self", "user", "server"])
def test_reviewed_only_and_no_sensitive_fields(tmp_path, scope):
    def handler(req):
        if req.url.path.endswith("/history"):
            assert req.url.params.get("user_id") == (None if scope == "server" else uid(2))
            return response(
                [
                    event(
                        device="Private Name's iPhone",
                        platform="private platform",
                        ip="private",
                        player="private",
                        user={"id": uid(2), "server_user_id": uid(3), "username": "private"},
                    )
                ]
            )
        return metadata(req)

    q = query(
        scope=scope,
        user=LINK["label"] if scope == "user" else None,
        breakdowns=[
            {"id": "clients", "dimensions": ["device", "platform"]},
            {"id": "users", "dimensions": ["user"]},
        ],
    )
    if scope == "self":
        # Even an explicitly reviewed local account is not a personal grant.
        with pytest.raises(wa.AnalyticsError, match="personal_disabled"):
            execute(config(tmp_path, reviewed=[LINK], personal_enabled=True), q, handler)
        return
    result = execute(
        config(tmp_path, reviewed=[LINK], personal_enabled=True),
        q,
        handler,
        ADMIN,
    )
    data = result.model_dump_json()
    assert "private" not in data.lower() and "trr_pub_" not in data
    assert not any(uid(i) in data for i in range(1, 5))
    assert LINK["label"] in data
    assert "Phone" in data and "Other" in data


def test_chain_crosses_window_and_comparison_uses_separate_requests(tmp_path):
    calls = []

    def handler(req):
        if not req.url.path.endswith("/history"):
            return metadata(req)
        calls.append(req.url.params)
        if req.url.params["since"] == tc.instant(START):
            return response(
                [
                    event(8, duration_ms=300000, segment_count=2, platform="iOS"),
                    event(7, duration_ms=150000),
                    event(6, media_type="track"),
                ]
            )
        return response([event(8, started_at=tc.instant(START - timedelta(hours=1)), duration_ms=150000)])

    q = query(
        compare="previous_period",
        breakdowns=[
            {"id": "by_platform", "dimensions": ["platform"]},
            {"id": "popular", "dimensions": ["item"], "limit": 1, "sort": {"metric": "watch_time_ms"}},
        ],
    )
    r = execute(config(tmp_path), q, handler)
    assert len(calls) == 2 and calls[1]["until"] == "2025-12-31T23:59:59.999Z"
    assert r.current.totals.plays == 2 and r.previous.totals.plays == 1
    assert r.changes["watch_time_ms"].difference == 300000 and r.changes["watch_time_ms"].percent == 200
    assert r.current.breakdowns["popular"].truncated
    assert r.current.breakdowns["popular"].rows[0].values["watch_time_ms"] == 300000
    assert "Unknown" in r.current.breakdowns["by_platform"].model_dump_json()


def test_no_partial_results_after_failure(tmp_path, caplog):
    def handler(req):
        if req.url.path.endswith("/history"):
            if "cursor" in req.url.params:
                return httpx.Response(403, text="private-detail")
            return response([event()], 1, "secret-cursor")
        return metadata(req)

    with pytest.raises(wa.AnalyticsError, match="source_unauthorized"):
        short = query(period={"start": tc.instant(START), "end": tc.instant(START + timedelta(days=1))})
        execute(config(tmp_path, page_size=1), short, handler)
    assert all(s not in caplog.text for s in ["private-detail", "secret-cursor", "trr_pub_"])


def test_reconciliation_never_approves_duplicate_name_or_email():
    people = [
        tc.Identity(
            id=uid(i),
            email="a@example.invalid",
            accounts=[
                tc.Account(
                    server_id=SERVER,
                    server_type="plex",
                    server_user_id=uid(i + 100),
                    username="name",
                    external_user_id=str(i),
                    removed_at=None,
                )
            ],
        )
        for i in (4, 5)
    ]
    report = reconcile(people[0].accounts[0].server_id, people, [(1, "name", "a@example.invalid")])
    assert report["status_counts"] == {"ambiguous": 2}
    assert all("approved" not in row for row in report["accounts"])
    assert "@example" not in json.dumps(report)


def test_deadline_and_concurrency_shed_load(tmp_path):
    async def slow(*args):
        await anyio.sleep(5)

    async def run():
        errors = []

        async def call():
            try:
                await wa.statistics(MCPAuthContext(**ADMIN), query())
            except wa.AnalyticsError as exc:
                errors.append(str(exc))

        async with anyio.create_task_group() as tasks:
            for _ in range(3):
                tasks.start_soon(call)
        assert sorted(errors) == ["budget_exceeded", "budget_exceeded", "busy"]

    with (
        patch.object(wa, "MAX_SECONDS", 0.05),
        patch.object(wa, "build_report", slow),
        patch.object(tc.Settings, "load", return_value=config(tmp_path)),
    ):
        anyio.run(run)


def test_wire_statistics_registration_and_policy(tmp_path, caplog):
    import logging

    from fastapi import FastAPI

    from api.services import mcp_server as m
    from api.services.mcp_auth import MCPTokenStatus, MCPTokenValidation

    caplog.set_level(logging.INFO)
    app = FastAPI()
    app.add_middleware(m.MCPPathCompatibilityMiddleware)
    app.mount("/mcp", m.mcp_mount_app)
    issuer = "https://fixture.invalid"
    runtime = m.MCPRuntimeSettings(
        True, "jwt", None, (), issuer, issuer, "email", issuer, ("plexintel.read",), None
    )
    history_calls = []

    def handle(req):
        if req.url.path.endswith("/history"):
            history_calls.append(req)
            return response([event()])
        return metadata(req)

    async def run():
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer test.jwt.token",
            "MCP-Protocol-Version": "2025-11-25",
        }
        async with (
            m.mcp_runtime.lifespan(),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=headers
            ) as client,
        ):

            async def rpc(method, params, path="/mcp"):
                packet = {"id": 1, "jsonrpc": "2.0", "method": method, "params": params}
                return (await client.post(path, json=packet)).json()["result"]

            tools = (await rpc("tools/list", {}))["tools"]
            tool = next(t for t in tools if t["name"] == "get_watch_statistics")
            assert tool["securitySchemes"] == [{"type": "oauth2", "scopes": ["plexintel.read"]}]
            assert tool["annotations"]["readOnlyHint"]
            assert tool["inputSchema"]["properties"]["scope"]["default"] == "self"
            assert "outputSchema" in tool and "ui" not in tool.get("_meta", {})
            args = {
                "name": tool["name"],
                "arguments": {"scope": "server", "period": {"last": 72, "unit": "hours"}},
            }
            # Use a frozen period independent of wall time.
            args["arguments"]["period"] = {"start": tc.instant(START), "end": tc.instant(END)}
            for admin in (False, True):
                validation = MCPTokenValidation(
                    MCPTokenStatus.VALID, MCPAuthContext(**dict(ADMIN, is_admin=admin))
                )
                with patch.object(m, "validate_bearer_token", return_value=validation):
                    for path in ("/mcp", "/mcp/"):
                        result = await rpc("tools/call", args, path)
                        if admin:
                            assert not result.get("isError")
                            assert (
                                result["structuredContent"]["current"]["totals"]["values"]["playback_count"]
                                == 1
                            )
                        else:
                            assert result["isError"] and not history_calls
                            assert "structuredContent" not in result
                    invalid = {**args, "arguments": {**args["arguments"], "server_id": "untrusted"}}
                    assert (await rpc("tools/call", invalid))["isError"]

    with (
        patch.object(m, "get_setting_value", side_effect=lambda k, default=None: default),
        patch.object(m, "get_mcp_runtime_settings", return_value=runtime),
        patch.object(m, "get_mcp_oauth_settings", return_value=m.MCPOAuthSettings(issuer, issuer, "email")),
        patch.object(wa, "read_local", return_value=[(1, "test", True)]),
        patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, handle)) as provider,
        patch.object(wa.Settings, "load", return_value=config(tmp_path)),
    ):
        anyio.run(run)
        assert provider.call_count == len(history_calls) == 2
    assert all(s not in caplog.text for s in [ADMIN["email"], "test.jwt.token", "trr_pub_", "untrusted"])


def test_filters_and_dimension_buckets():
    p = tc.Play.model_validate(
        event(
            6,
            platform="android",
            media_type="episode",
            show_media_id=uid(700),
            show_title="Series",
            season_number=0,
            episode_number=1,
            grandparent_rating_key="700",
            watched=True,
        )
    )
    assert wa.selected(p, wa.Filters(platform="Android", show_rating_key=700, source_watched=True))
    assert not wa.selected(p, wa.Filters(rating_key=99))
    zone = ZoneInfo("America/Chicago")
    assert wa.dimension("season", p, zone, {}, {})[1] == "Series · Season 0"
    assert wa.dimension("week", p, zone, {}, {})[1] == "2026-W01"
    assert wa.dimension("day", p, zone, {}, {})[1] == "2025-12-31"
    starts = ["2026-11-01T06:30:00.000Z", "2026-11-01T07:30:00.000Z"]
    hours = {
        wa.dimension("hour", tc.Play.model_validate(event(started_at=s)), zone, {}, {})[1] for s in starts
    }
    assert len(hours) == 2


def test_record_limit_is_atomic(tmp_path):
    calls = []

    def handle(req):
        if not req.url.path.endswith("/history"):
            return metadata(req)
        offset = len(calls) * 100
        calls.append(req)
        return response([event(3000 - offset - i) for i in range(100)], 100, str(offset))

    with pytest.raises(tc.AnalyticsError, match="budget_exceeded"):
        execute(config(tmp_path), query(), handle)
    assert len(calls) == 21


def test_unsupported_ranges_fail_before_upstream(tmp_path):
    with (
        patch.object(tc.Settings, "load", return_value=config(tmp_path)),
        patch.object(wa, "Tracearr") as provider,
    ):
        for q in (
            query(period={"named": "lifetime"}, compare="previous_period"),
            query(timezone="/invalid"),
            query(period={"start": tc.instant(END), "end": tc.instant(START)}),
        ):
            with pytest.raises(tc.AnalyticsError):
                anyio.run(wa.statistics, MCPAuthContext(**ADMIN), q)
        provider.assert_not_called()


def test_group_budget_and_output_limits(tmp_path):
    q = query(breakdowns=[{"id": f"block{i}", "dimensions": ["item"]} for i in range(5)])
    records = [tc.Play.model_validate(event(i)) for i in range(1, 1002)]
    with pytest.raises(wa.AnalyticsError, match="budget_exceeded"):
        wa.aggregate(q, (START, END), records, ZoneInfo("UTC"), {}, None)

    def handle(req):
        if req.url.path.endswith("/history"):
            rows = [event(n, media_title="long title " * 18) for n in range(103, 3, -1)]
            return response(rows, 100, "final") if "cursor" not in req.url.params else response([])
        return metadata(req)

    with pytest.raises(wa.AnalyticsError, match="budget_exceeded"):
        execute(config(tmp_path), q, handle)


def test_unauthorized_mapped_admin_downgrade_denied_before_source(tmp_path):
    with (
        patch.object(tc.Settings, "load", return_value=config(tmp_path)),
        patch.object(wa, "Tracearr") as provider,
        patch.object(wa, "read_local", return_value=[(1, "test", False)]),
    ):
        with pytest.raises(wa.AnalyticsError, match="identity_unresolved"):
            anyio.run(wa.statistics, MCPAuthContext(**ADMIN), query())
        provider.assert_not_called()


def test_rolling_hours_exact_through_provider(tmp_path):
    async def run():
        def handle(req):
            if req.url.path.endswith("/history"):
                assert req.url.params["since"] == tc.instant(START)
                assert req.url.params["until"] == tc.instant(END - timedelta(milliseconds=1))
                return response([])
            return metadata(req)

        with (
            patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, handle)),
            patch.object(wa, "read_local", return_value=[(1, "test", True)]),
        ):
            result = await wa.build_report(
                MCPAuthContext(**ADMIN), query(period={"last": 72, "unit": "hours"}), END, config(tmp_path)
            )
            assert result.current.totals.plays == 0
            assert result.current.page_traversal_complete

    anyio.run(run)
