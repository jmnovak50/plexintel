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
                for key in set(original) - {"observed_at"}:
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
                          {"query": {**QUERY, "period": {"last": 32, "unit": "days"}}},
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
                assert len(resources) == 2 and len(tools) == 16
                for tool, uri, domains in (
                    ("show_watch_statistics", m.WATCH_URI, []),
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


@pytest.mark.parametrize("duration,metric,groups,kind", [
    ({"last": 72, "unit": "hours"}, "playback_count", [], "kpi"),
    ({"last": 7, "unit": "days"}, "active_users", [], "kpi"),
    ({"last": 30, "unit": "days"}, "watch_time_ms", [{"id": "daily", "dimensions": ["day"]}], "time_series"),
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
