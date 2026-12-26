"""Synthetic public API data only. Never connect to a real server."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import anyio
import httpx
import pytest
from pydantic import ValidationError

from api.services import tracearr_client as tc


def uid(n):
    return str(UUID(int=n))


START = datetime(2026, 1, 1, tzinfo=UTC)
END = START + timedelta(hours=72)
SERVER = uid(1)
LINK = {
    "identity_id": uid(2),
    "account_id": uid(3),
    "external_id": "123",
    "label": "Test viewer",
    "approved": True,
    "local_id": 1,
}
ADMIN = {
    "auth_method": "jwt",
    "email": "test@example.invalid",
    "plex_username": "test",
    "user_id": 1,
    "is_admin": True,
}


def config(tmp_path, **kwargs):
    key = tmp_path / "test-key"
    key.write_text("trr_pub_" + "x" * 43)
    key.chmod(0o600)
    return tc.Settings(origin="https://fixture.invalid", key_file=key, server_id=SERVER, **kwargs)


def event(n=4, **kwargs):
    return dict(
        {
            "id": uid(n),
            "media_id": uid(500 + n),
            "media_type": "movie",
            "duration_ms": 150000,
            "segment_count": 1,
            "state": "stopped",
            "watched": False,
            "media_title": "Synthetic",
            "server_id": SERVER,
            "rating_key": str(n),
            "year": 2026,
            "started_at": tc.instant(START),
            "user": {"id": uid(2), "server_user_id": uid(3)},
        },
        **kwargs,
    )


def response(rows, size=100, cursor=None):
    return httpx.Response(200, json={"data": rows, "meta": {"pageSize": size, "nextCursor": cursor}})


def mock(settings, handler):
    return tc.Tracearr(settings, transport=httpx.MockTransport(handler), budget=tc.MinuteBudget())


def run_history(settings, handler, subject=None):
    async def run():
        async with mock(settings, handler) as client:
            return await client.history(START, END, subject)

    return anyio.run(run)


def metadata(request):
    path = request.url.path
    prefix = "/api/v2/public/"
    if path == prefix + "docs":
        paths = {prefix + k: {"get": {}} for k in ("users", "users/{id}", "servers", "history")}
        paths[prefix + "history"]["get"]["parameters"] = [
            {"name": k} for k in ("since", "until", "user_id", "server_id", "cursor", "pageSize")
        ]
        return httpx.Response(200, json={"paths": paths})
    if path == prefix + "servers":
        return httpx.Response(
            200,
            json={
                "tracearr_version": "v3.4.0",
                "data": [{"server_id": SERVER, "server_type": "plex", "historical": False, "status": "up"}],
            },
        )
    if path == prefix + "users":
        person = metadata(httpx.Request("GET", "https://fixture.invalid" + prefix + "users/" + uid(2)))
        return response([person.json()])
    if path == prefix + "users/" + uid(2):
        return httpx.Response(
            200,
            json={
                "id": uid(2),
                "email": None,
                "accounts": [
                    {
                        "server_id": SERVER,
                        "server_type": "plex",
                        "server_user_id": uid(3),
                        "external_user_id": "123",
                        "username": "renamed",
                        "removed_at": None,
                    }
                ],
            },
        )
    raise AssertionError("Unexpected route")


def test_private_config_permissions_and_ambiguous_links(tmp_path, monkeypatch):
    cfg = config(tmp_path, reviewed=[LINK])
    file = tmp_path / "config"
    file.write_text(cfg.model_dump_json())
    monkeypatch.setenv("PLEXINTEL_TRACEARR_CONFIG", str(file))
    file.chmod(0o644)
    with pytest.raises(tc.AnalyticsError):
        tc.Settings.load()
    file.chmod(0o600)
    assert tc.Settings.load() == cfg
    with pytest.raises(ValidationError):
        config(tmp_path, reviewed=[LINK, dict(LINK, local_id=2)])
    with pytest.raises(ValidationError):
        tc.Settings.model_validate({**cfg.model_dump(), "origin": "http://remote.invalid"})
    cfg.key_file.chmod(0o644)
    with pytest.raises(tc.AnalyticsError):
        run_history(cfg, lambda _: pytest.fail("credential leaked"))


def test_exact_filters_last_full_page_and_keyset_ties(tmp_path):
    requests = []
    batches = [
        response([event(8), event(7)], 2, "page2"),
        response([event(6), event(5)], 2, "last"),
        response([], 2),
    ]

    def handle(req):
        requests.append(req)
        return batches.pop(0)

    cfg = config(tmp_path, page_size=2, reviewed=[LINK])
    history = run_history(cfg, handle, cfg.reviewed[0])
    assert [str(p.id) for p in history] == [uid(i) for i in (8, 7, 6, 5)]
    assert len(requests) == 3
    for req, cursor in zip(requests, [None, "page2", "last"]):
        assert req.method == "GET" and req.url.path == "/api/v2/public/history"
        assert req.headers["Authorization"].startswith("Bearer ")
        assert req.url.params["server_id"] == SERVER and req.url.params["user_id"] == uid(2)
        assert req.url.params["since"] == "2026-01-01T00:00:00.000Z"
        assert req.url.params["until"] == "2026-01-03T23:59:59.999Z"
        assert req.url.params.get("cursor") == cursor


@pytest.mark.parametrize(
    "row",
    [
        event(server_id=uid(9)),
        event(user={"id": uid(7), "server_user_id": uid(3)}),
        event(user={"id": uid(2), "server_user_id": uid(8)}),
        event(started_at=tc.instant(END)),
        event(started_at=tc.instant(START - timedelta(milliseconds=1))),
    ],
)
def test_out_of_scope_response_aborts(tmp_path, row):
    cfg = config(tmp_path, reviewed=[LINK])
    with pytest.raises(tc.AnalyticsError, match="incomplete"):
        run_history(cfg, lambda _: response([row]), cfg.reviewed[0])


@pytest.mark.parametrize(
    "pages",
    [
        [response([event(4)], 1, "a"), response([event(4)], 1)],
        [response([event(4)], 1, "a"), response([event(3)], 1, "a")],
        [response([event(4)], 1, "a"), response([event(5)], 1)],
        [response([], 1, "a")],
        [response([], 2)],
    ],
)
def test_incomplete_is_never_success(tmp_path, pages):
    with pytest.raises(tc.AnalyticsError, match="incomplete"):
        run_history(config(tmp_path, page_size=1), lambda _: pages.pop(0))


@pytest.mark.parametrize(
    "bad",
    [
        {"duration_ms": None},
        {"duration_ms": 1.5},
        {"watched": 1},
        {"user": {}},
        {"id": "bad"},
        {"started_at": "2026-01-01"},
        {"segment_count": 0},
        {"media_type": "surprise"},
    ],
)
def test_malformed_plays(tmp_path, bad):
    with pytest.raises(ValidationError):
        run_history(config(tmp_path), lambda _: response([event(**bad)]))


@pytest.mark.parametrize(
    "status, attempts, code",
    [
        (401, 1, "source_unauthorized"),
        (403, 1, "source_unauthorized"),
        (404, 1, "unsupported"),
        (302, 1, "unsupported"),
        (429, 2, "rate_limited"),
        (503, 2, "source_unavailable"),
    ],
)
def test_failure_budget_and_redaction(tmp_path, status, attempts, code):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(
            status, headers={"Retry-After": "0", "Location": "https://private.invalid"}, text="sensitive-body"
        )

    with pytest.raises(tc.AnalyticsError, match=code) as exc:
        run_history(config(tmp_path), handle)
    assert len(calls) == attempts and "sensitive" not in str(exc.value)


def test_retry_and_minute_budget(tmp_path):
    responses = [httpx.Response(429, headers={"Retry-After": "0"}), response([event()])]
    assert len(run_history(config(tmp_path), lambda _: responses.pop(0))) == 1
    with pytest.raises(tc.AnalyticsError, match="rate_limited"):
        run_history(
            config(tmp_path, requests_per_minute=1),
            lambda _: httpx.Response(503, headers={"Retry-After": "0"}),
        )
    with pytest.raises(tc.AnalyticsError, match="rate_limited"):
        run_history(config(tmp_path), lambda _: httpx.Response(429, headers={"Retry-After": "90"}))


def test_request_and_byte_limits(tmp_path):
    requests = []

    def handler(req):
        requests.append(req)
        return response([event(100 - len(requests))], 1, str(len(requests)))

    with pytest.raises(tc.AnalyticsError, match="budget_exceeded"):
        run_history(config(tmp_path, page_size=1), handler)
    assert len(requests) == 25
    with pytest.raises(tc.AnalyticsError, match="budget_exceeded"):
        run_history(config(tmp_path), lambda _: httpx.Response(200, json={"long": "z" * (4 * 1024**2)}))


@pytest.mark.parametrize("fault", ["version", "server", "missing_filter", "removed", "external", "merged"])
def test_capability_and_mapping_fail_closed(tmp_path, fault):
    def handle(req):
        data = metadata(req).json()
        if "paths" in data and fault == "missing_filter":
            data["paths"]["/api/v2/public/history"]["get"]["parameters"].clear()
        if "data" in data:
            if fault == "version":
                data["tracearr_version"] = "v1.0.0"
            if fault == "server":
                data["data"][0]["server_id"] = uid(8)
        if "accounts" in data:
            if fault == "removed":
                data["accounts"][0]["removed_at"] = tc.instant(START)
            if fault == "external":
                data["accounts"][0]["external_user_id"] = "999"
            if fault == "merged":
                data["accounts"] *= 2
        return httpx.Response(200, json=data)

    async def run():
        async with mock(config(tmp_path, reviewed=[LINK]), handle) as client:
            await client.verify()
            await client.confirm(client.settings.reviewed[0])

    with pytest.raises(tc.AnalyticsError):
        anyio.run(run)


def test_malformed_json_and_transport_timeout(tmp_path):
    with pytest.raises(ValidationError):
        run_history(
            config(tmp_path),
            lambda _: httpx.Response(200, content=b"{", headers={"content-type": "application/json"}),
        )

    def timeout(request):
        raise httpx.ReadTimeout("private error message", request=request)

    with pytest.raises(tc.AnalyticsError, match="source_unavailable"):
        run_history(config(tmp_path), timeout)
