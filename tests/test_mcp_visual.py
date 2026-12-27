"""Offline wire checks. Only synthetic accounts and HTTP fixtures."""
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import patch

import anyio
import httpx
import pytest
from fastapi import FastAPI

from api.services import mcp_server as m, watch_analytics as wa
from api.services.mcp_auth import MCPAuthContext, MCPTokenStatus, MCPTokenValidation
from tests.test_tracearr_client import ADMIN, START, END, config, event, metadata, mock, response, tc

QUERY = {
    "scope": "server", "period": {"start": tc.instant(START), "end": tc.instant(END + timedelta(milliseconds=123))},
    "metrics": list(wa.DEFINITIONS), "compare": "previous_period",
    "breakdowns": [
        {"id": "daily", "dimensions": ["day"]},
        {"id": "players", "dimensions": ["platform"]},
        {"id": "viewers", "dimensions": ["user"], "sort": {"metric": "watch_time_ms"}},
    ],
}
LAYOUT = {"sections": [
    {"type": "kpi", "metrics": ["watch_time_ms", "average_engagement"]},
    {"type": "bar", "breakdown": "players", "metric": "playback_count", "orientation": "vertical"},
    {"type": "distribution", "breakdown": "players", "metric": "watch_time_ms"},
    {"type": "ranked", "breakdown": "viewers", "metric": "watch_time_ms"},
    {"type": "time_series", "breakdown": "daily", "metric": "playback_count"},
    {"type": "table", "breakdown": "daily", "metrics": ["active_users", "unique_series"]},
]}


@asynccontextmanager
async def wire():
    app = FastAPI()
    app.add_middleware(m.MCPPathCompatibilityMiddleware)
    app.mount("/mcp", m.mcp_mount_app)
    issuer = "https://fixture.invalid"
    runtime = m.MCPRuntimeSettings(True, "jwt", None, (), issuer, issuer, "email", issuer, ("plexintel.read",), None)
    with (
        patch.object(m, "get_setting_value", side_effect=lambda k, default=None: default),
        patch.object(m, "get_mcp_runtime_settings", return_value=runtime),
        patch.object(m, "get_mcp_oauth_settings", return_value=m.MCPOAuthSettings(issuer, issuer, "email")),
    ):
        async with (
            m.mcp_runtime.lifespan(),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer fixture.jwt.token",
                         "MCP-Protocol-Version": "2025-11-25"}) as client,
        ):
            async def rpc(name, args, actor=ADMIN, path="/mcp"):
                token = MCPTokenValidation(MCPTokenStatus.VALID, MCPAuthContext(**actor))
                with patch.object(m, "validate_bearer_token", return_value=token):
                    method, params = (name, args) if "/" in name else ("tools/call", {"name": name, "arguments": args})
                    r = await client.post(path, json={"id": 1, "jsonrpc": "2.0", "method": method, "params": params})
                    return r.json()["result"]
            yield rpc


def test_visual_statistics_reconciles_and_reauthorizes(tmp_path, caplog):
    calls = []
    def handle(req):
        if not req.url.path.endswith("/history"):
            return metadata(req)
        calls.append(req)
        return response([event(5, duration_ms=42000), event()] if len(calls) % 2 else [event(
            6, started_at=tc.instant(START - timedelta(hours=1)))])

    async def run():
        async with wire() as rpc:
            for path in ("/mcp", "/mcp/"):
                original = (await rpc("get_watch_statistics", QUERY, path=path))["structuredContent"]
                args = {"query": QUERY, "presentation": LAYOUT}
                result = await rpc("show_watch_statistics", args, path=path)
                assert not result.get("isError"), result
                data = result["structuredContent"]
                assert [c["type"] for c in result["content"]] == ["text"]
                for key in set(original) - {"observed_at", "fetched_at"}:
                    assert data["report"][key] == original[key]
                assert data["report"]["current"]["totals"]["values"]["watch_time_ms"] == 192000
                assert data["report"]["changes"]["playback_count"]["percent"] == 100
                assert data["query"]["period"] == QUERY["period"]
                assert "Unmapped viewer" in str(data) and ADMIN["email"] not in str(data)
                data["query"]["breakdowns"][1]["dimensions"] = ["device"]
                changed = {key: data[key] for key in ("query", "presentation")}
                again = (await rpc("show_watch_statistics", changed, path=path))["structuredContent"]
                assert again["query"] == data["query"]
                assert "device" in again["report"]["current"]["breakdowns"]["players"]["rows"][0]["dimensions"]
                denied = await rpc("show_watch_statistics", changed, dict(ADMIN, is_admin=False), path)
                assert denied["isError"] and "structuredContent" not in denied

    with (
        patch.object(wa, "read_local", return_value=[(1, "test", True)]),
        patch.object(wa, "runtime_map", return_value={}),
        patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, handle)) as provider,
        patch.object(wa.Settings, "load", return_value=config(tmp_path)),
    ):
        anyio.run(run)
        assert provider.call_count == 6 and len(calls) == 12
    assert "fixture.jwt.token" not in caplog.text and ADMIN["email"] not in caplog.text


def test_visual_scope_and_unsupported_specs(tmp_path):
    async def run():
        async with wire() as rpc:
            for extra in [{"rows": []}, {"handle": "expired"}, {"query": {**QUERY, "totals": {}}},
                          {"query": {**QUERY, "period": {"last": 0, "unit": "days"}}},
                          {"query": {**QUERY, "scope": "self"}}, {"query": {**QUERY, "scope": "user", "user": "A"}},
                          {"presentation": {"sections": [{"type": "time_series", "metric": "active_users", "breakdown": "players"}]}},
                          {"presentation": {"sections": [{"type": "table", "metrics": ["not_real"]}]}},
                          {"presentation": {"sections": [{"type": "ranked", "breakdown": "viewers", "metric": "active_users"}]}},
                          {"presentation": {"sections": [{"type": "bar", "breakdown": "absent", "metric": "active_users"}]}}]:
                denied = await rpc("show_watch_statistics", {"query": QUERY, **extra})
                assert denied["isError"] and "structuredContent" not in denied
            with patch.object(wa, "read_local", return_value=[(1, "test", False)]):
                assert (await rpc("show_watch_statistics", {"query": QUERY}))["isError"]
    with patch.object(wa.Settings, "load", return_value=config(tmp_path)), patch.object(wa, "Tracearr") as source:
        anyio.run(run)
        source.assert_not_called()


def test_visual_inventory_and_csp():
    async def run():
        async with wire() as rpc:
            for path in ("/mcp", "/mcp/"):
                tools = {t["name"]: t for t in (await rpc("tools/list", {}, path=path))["tools"]}
                resources = (await rpc("resources/list", {}, path=path))["resources"]
                assert len(resources) == 3 and len(tools) == 17
                for tool, uri, domains in (
                    ("show_watch_statistics", m.WATCH_URI, []),
                    ("show_recommendations", m.RECOMMENDATIONS_URI, ["https://plexintel.kabolly.com"]),
                ):
                    info = tools[tool]["_meta"]
                    assert info["ui"]["resourceUri"] == info["openai/outputTemplate"] == uri
                    assert uri in {r["uri"] for r in resources}
                    item, = (await rpc("resources/read", {"uri": uri}, path=path))["contents"]
                    assert item["mimeType"] == "text/html;profile=mcp-app"
                    meta = item["_meta"]
                    assert meta["ui"]["csp"] == {"resourceDomains": domains, "connectDomains": []}
                    assert meta["openai/widgetCSP"] == {"resource_domains": domains, "connect_domains": []}
                    assert "ui/initialize" in item["text"]
                    assert all(v not in item["text"] for v in ("fixture.jwt.token", ADMIN["email"], "trr_pub_", "tracearr.kabolly"))
    anyio.run(run)


def test_recommendation_wire_projection_and_continuity():
    from api.services.agent_tool_service import AgentRecommendation, AgentRecommendationsResponse

    items = [AgentRecommendation(
        rating_key=n, title=f"Fixture {n}", score=1 - n / 1000, media_type="movie", year=2023,
        title_traits=["Existing trait"], explanation="Prior label", summary="Existing synopsis",
        viewing_history_connection={"display_text": "Existing factual match", "private": "omit-this-key"},
    ) for n in range(1, 251)]
    def fetch(user, limit, **kwargs):
        return AgentRecommendationsResponse(user=user, count=limit, items=items[:limit])

    async def run():
        async with wire() as rpc:
            for path in ("/mcp", "/mcp/"):
                args = {"view": "movies", "min_score": .7, "order_by": {"field": "score", "direction": "desc"}}
                original = (await rpc("get_recommendations", {"view": "movies", "min_score": .7, "limit": 25}, path=path))["structuredContent"]
                result = await rpc("show_recommendations", args, path=path)
                assert not result.get("isError"), result
                data = result["structuredContent"]
                assert [c["type"] for c in result["content"]] == ["text"]
                assert data["count"] == 25
                assert [(r["rating_key"], r["score"]) for r in data["items"]] == [
                    (r["rating_key"], r["score"]) for r in original["items"]]
                assert [r["rank"] for r in data["items"]] == list(range(1, 26))
                assert "Existing factual" not in str(data)
                layout = data["presentation"]
                layout["columns"].extend([{"field": "summary"}, {"field": "why"}])
                layout["layout"] = "cards"
                again = await rpc("show_recommendations", {**data["query"], "presentation": layout}, path=path)
                updated = again["structuredContent"]
                assert updated["query"] == data["query"] and updated["presentation"]["layout"] == "cards"
                first = updated["items"][0]
                assert first["score"] == .999 and first["poster_url"].endswith("/api/posters/1?w=180")
                assert first["summary"] == "Existing synopsis" and first["title_traits"] == ["Existing trait"]
                assert first["taste_match"] == "Existing factual match" and first["explanation"] == "Prior label"
                assert "omit-this-key" not in str(updated) and ADMIN["email"] not in str(updated)
                assert source.call_args.kwargs["sort"] == ["predicted_probability:desc"]
                assert source.call_args.kwargs["user"] == "test"
                full = await rpc("show_recommendations", {"limit": 250, "user": "other",
                    "order_by": {"field": "year", "direction": "asc"}}, path=path)
                assert full["structuredContent"]["count"] == 250
                assert source.call_args.kwargs["sort"] == ["year:asc"]
                assert source.call_args.kwargs["user"] == "other"
    with patch.object(m, "get_agent_recommendations", side_effect=fetch) as source:
        anyio.run(run)
        assert source.call_count == 8


@pytest.mark.parametrize("args", [
    {"user": "other"}, {"limit": 251}, {"limit": 0}, {"limit": True}, {"rows": []},
    {"score": .8}, {"handle": "expired"}, {"order_by": {"field": "score;"}}, {"view": "shows", "media_type": "movie"},
    {"presentation": {"columns": [{"field": "score", "format": "text"}]}},
    {"presentation": {"columns": [{"field": "poster_url", "url": "https://invalid.example"}]}},
])
def test_recommendation_rejects_forgery_before_fetch(args):
    async def run():
        async with wire() as rpc:
            result = await rpc("show_recommendations", args, dict(ADMIN, is_admin=False))
            assert result["isError"] and "structuredContent" not in result
    with patch.object(m, "get_agent_recommendations") as source:
        anyio.run(run)
        source.assert_not_called()


def test_recommendation_payload_limit_and_owner_check():
    from api.services.agent_tool_service import AgentRecommendation, AgentRecommendationsResponse

    row = AgentRecommendation(rating_key=1, title="Fixture", score=.75, media_type="movie", summary="x" * 5000)
    async def run():
        async with wire() as rpc:
            for owner, count in [("test", 250), ("someone-else", 1)]:
                page = AgentRecommendationsResponse(user=owner, count=count, items=[row] * count)
                with patch.object(m, "get_agent_recommendations", return_value=page):
                    result = await rpc("show_recommendations", {
                        "limit": count, "presentation": {"columns": [{"field": "summary"}]}
                    })
                    assert result["isError"] and "structuredContent" not in result
                    assert "xxxxx" not in str(result) and "someone-else" not in str(result)
    anyio.run(run)


def test_visual_recommendations_postgres_page_parity():
    """Real ordering, suppression, LIMIT, model mapping and wire output on connection-private data."""
    import json
    import os
    import time
    from contextlib import closing
    from statistics import median

    import psycopg2
    from psycopg2.extensions import parse_dsn
    from psycopg2.extras import RealDictCursor

    from api.services import agent_tool_service as svc, recommendation_query_service as queries

    dsn = os.environ.get("PLEXINTEL_STATS_TEST_DSN")
    if not dsn:
        pytest.skip("Requires isolated PostgreSQL")
    assert parse_dsn(dsn)["host"].startswith("/tmp/plexintel-stats-pg")

    def fixture_query(**kwargs):
        sql, values = queries._build_recommendations_query(**kwargs)
        return sql.replace("public.user_feedback", "pg_temp.feedback_fixture"), values

    async def run():
        async with wire() as rpc:
            for n in (25, 50, 100, 250):
                args = {"view": "movies", "limit": n, "min_score": .50}
                layout = {"columns": [{"field": k} for k in
                    ("poster_url", "title", "year", "score", "duration", "genres", "summary", "why")]}
                expected = (await rpc("get_recommendations", args))["structuredContent"]["items"]
                timings = []
                for _ in range(3):
                    start = time.perf_counter()
                    result = await rpc("show_recommendations", {**args, "presentation": layout})
                    timings.append((time.perf_counter() - start) * 1000)
                    data = result["structuredContent"]
                    assert len(data["items"]) == len(expected) == n
                    actual = [(r["rating_key"], r["score"]) for r in data["items"]]
                    assert actual == [(r["rating_key"], r["score"]) for r in expected]
                    assert actual == [(k, 1.0 - (k // 2) / 1000) for k in range(2, n + 2)]
                    assert all(r["taste_match"] is None and r["title_traits"] == ["Existing trait"]
                               for r in data["items"])
                print("visual benchmark", n, "rows", len(json.dumps(data, separators=(",", ":")).encode()),
                      "JSON bytes", round(median(timings), 2), "median ms")
            custom = await rpc("show_recommendations", {"view": "movies", "limit": 1,
                "order_by": {"field": "score", "direction": "asc"}})
            assert custom["structuredContent"]["items"][0]["rating_key"] == 300

    with closing(psycopg2.connect(dsn, cursor_factory=RealDictCursor)) as conn:
        with conn.cursor() as q:
            q.execute("""
                CREATE TEMP TABLE expanded_recs_w_label_v AS
                SELECT i AS rating_key, 'test'::text username, 'Test'::text friendly_name,
                  'Fixture ' || i title, 1.0::float8 - (i / 2) / 1000.0::float8 predicted_probability,
                  'Legacy text'::text semantic_themes, 2023 AS year, 'Drama, Adventure'::text genres,
                  NULL::text show_title, NULL::int season_number, NULL::int episode_number,
                  'movie'::text media_type, now() scored_at, NULL::int show_rating_key, NULL::int parent_rating_key,
                  NULL::text poster_path, NULL::text actors, NULL::text directors,
                  repeat('An invented story about a windswept island. ', 8) summary,
                  6475000 duration, 8.0 rating, now() added_at
                FROM generate_series(1, 300) i;
                CREATE TEMP TABLE feedback_fixture AS
                SELECT 1 rating_key, 'test'::text username, 'never_watch'::text feedback, true suppress,
                    'never_watch'::text reason_code, NULL::text plex_watchlist_status, now() modified_at,
                    now() created_at, 1 id;
            """)
        with (
            patch.object(svc, "_get_conn", return_value=conn),
            patch.object(svc, "_build_recommendations_query", side_effect=fixture_query),
            patch.object(queries, "_positive_label_array_sql", return_value="ARRAY['Existing trait']::text[]"),
            patch.object(svc, "attach_viewing_connections"),
        ):
            anyio.run(run)


@pytest.mark.parametrize("duration,metric,groups,kind", [
    ({"last": 72, "unit": "hours"}, "playback_count", [], "kpi"),
    ({"last": 7, "unit": "days"}, "active_users", [], "kpi"),
    ({"last": 30, "unit": "days"}, "watch_time_ms", [{"id": "daily", "dimensions": ["day"]}], "time_series"),
    ({"last": 90, "unit": "days"}, "watch_time_ms", [], "kpi"),
    ({"last": 31, "unit": "days"}, "playback_count", [{"id": "client", "dimensions": ["platform"]}], "bar"),
])
def test_dashboard_defaults_and_empty_windows(tmp_path, duration, metric, groups, kind):
    args = {"scope": "server", "period": duration, "metrics": [metric], "breakdowns": groups}
    if duration["last"] == 7:
        args["compare"] = "previous_period"
    def handle(req):
        return response([]) if req.url.path.endswith("/history") else metadata(req)

    async def run():
        async with wire() as rpc:
            result = await rpc("show_watch_statistics", {"query": args})
            assert not result.get("isError"), result
            data = result["structuredContent"]
            assert data["presentation"]["sections"][-1]["type"] == kind
            assert data["report"]["current"]["totals"]["values"] == {metric: 0}
            if args.get("compare"):
                assert data["report"]["changes"][metric] == {"difference": 0, "percent": None}
    with (
        patch.object(wa, "read_local", return_value=[(1, "test", True)]),
        patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, handle)),
        patch.object(wa.Settings, "load", return_value=config(tmp_path)),
    ):
        anyio.run(run)


def test_rankings_and_metric_visibility_are_query_bound():
    from pydantic import ValidationError

    query = wa.Query(scope="server", period=QUERY["period"], metrics=["playback_count"], breakdowns=[
        {"id": name, "dimensions": ["media_type", field], "sort": {"metric": "playback_count"}}
        for name, field in [("movies", "item"), ("series", "series")]
    ])
    valid = m.dashboard.Dashboard(sections=[
        {"type": "ranked", "category": name, "breakdown": name, "metric": "playback_count"}
        for name in ["movies", "series"]
    ])
    valid.validate_selection(query)
    for bad in [
        {"type": "ranked", "category": "movies", "breakdown": "series", "metric": "playback_count"},
        {"type": "kpi", "metrics": ["active_users"]},
        {"type": "kpi", "metrics": ["playback_count"], "comparison": True},
        {"type": "table", "breakdown": "movies", "metrics": ["playback_count"], "rows": []},
        {"type": "bar", "breakdown": "series", "metric": "playback_count", "category": "series"},
    ]:
        with pytest.raises((ValidationError, ValueError)):
            m.dashboard.Dashboard(sections=[bad]).validate_selection(query)


def test_lifetime_and_arbitrary_comparison_both_routes(tmp_path):
    from api.services import historical_windows as history
    from tests.test_tracearr_client import uid

    comparison = {"start": tc.instant(START), "end": tc.instant(END + timedelta(milliseconds=123))}
    q = {"scope": "server", "period": {"named": "lifetime"}, "compare": comparison,
         "metrics": ["watch_time_ms"], "viewer": "Example",
         "breakdowns": [dict(id="clients", dimensions=["product"])]}

    def handle(req):
        if req.url.path.endswith("/history"):
            return response([event(product="Plex for Apple TV")])
        return metadata(req)

    def read(sql, *args):
        if "viewer_link" in sql:
            return [(uid(2), uid(3), "123", None, "test", "Example", "new",
                  wa.viewer_directory.label_proof("new", "Example"))]
        return [(1, "test", True)]

    async def run():
        async with wire() as rpc:
            for path in ("/mcp", "/mcp/"):
                original = (await rpc("get_watch_statistics", q, path=path))["structuredContent"]
                args = {"query": q, "presentation": {"duration_format": "days", "sections": [
                    {"type": "bar", "metric": "watch_time_ms", "breakdown": "clients"}]}}
                visual = await rpc("show_watch_statistics", args, path=path)
                data = visual["structuredContent"]
                assert data["query"]["compare"] == comparison
                assert data["report"]["current"] == original["current"]
                assert data["report"]["changes"]["watch_time_ms"]["difference"] == 0
                assert "Apple TV" in str(data) and uid(2) not in str(data)
                denied = await rpc("show_watch_statistics", args, dict(ADMIN, is_admin=False), path)
                assert denied["isError"] and "structuredContent" not in denied

    def source(settings):
        return mock(settings, handle)

    with (patch.object(history, "cache", history.WindowCache()), patch.object(wa, "read_local", read),
          patch.object(wa.viewer_directory, "read", lambda settings, *args: read(*args)),
          patch.object(wa, "Tracearr", source), patch.object(history, "PreparedSource", source),
          patch.object(tc.Settings, "load", return_value=config(tmp_path, identity_machine_id="test", catalog_verified=True))):
        anyio.run(run)


def test_preparation_retry_across_mcp_requests(tmp_path):
    import asyncio
    from api.services import historical_windows as history

    async def run():
        finish = asyncio.Event()
        calls = []

        async def fetch(settings, bounds, check):
            calls.append(bounds)
            await finish.wait()
            await check()
            return history.Batch(bounds, [[tc.Play.model_validate(event())]], END, 1, 2000)

        q = {"scope": "server", "period": {"named": "lifetime"}}
        with patch.object(history, "prepare", fetch), patch.object(history, "PROMPT_SECONDS", .01):
            async with wire() as rpc:
                result = await rpc("show_watch_statistics", {"query": q})
                assert not result.get("isError")
                pending = result["structuredContent"]
                assert pending["version"] == "watch-preparing/1" and pending["report"] is None
                assert "Retry the same request" in str(result)
                poll = {key: pending[key] for key in ("query", "presentation")}
                poll["prepared_only"] = True
                again = await rpc("show_watch_statistics", poll, path="/mcp/")
                assert again["structuredContent"] == pending
                denied = await rpc("show_watch_statistics", poll, dict(ADMIN, is_admin=False))
                assert denied["isError"] and "structuredContent" not in denied
                for extra in ({"report_id": "secret"}, {"report": {}}, {"prepared_only": "false"}):
                    assert (await rpc("show_watch_statistics", {**poll, **extra}))["isError"]
                finish.set()
                await history.cache.pending[1]
                ready = await rpc("show_watch_statistics", poll, path="/mcp/")
                assert ready["structuredContent"]["report"]["current"]["totals"]["plays"] == 1
                result = await rpc("get_watch_statistics", q, path="/mcp/")
                assert result["structuredContent"]["current"]["totals"]["plays"] == 1
                await history.cache.close()
                expired = await rpc("show_watch_statistics", poll)
                assert expired["isError"] and "structuredContent" not in expired
                assert len(calls) == 1

    with (patch.object(history, "cache", history.WindowCache()),
          patch.object(wa, "read_local", return_value=[(1, "test", True)]),
          patch.object(wa, "Tracearr", side_effect=lambda s: mock(s, metadata)),
          patch.object(tc.Settings, "load", return_value=config(tmp_path))):
        anyio.run(run)
