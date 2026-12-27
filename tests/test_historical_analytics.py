"""Synthetic window, execution, privacy and exact aggregation checks."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import anyio
import httpx
import pytest
from pydantic import ValidationError

from api.services import historical_windows as history, watch_analytics as wa
from api.services.mcp_auth import MCPAuthContext
from tests.test_tracearr_client import ADMIN, START, END, config, event, metadata, mock, response, tc, uid

NOW = datetime(2026, 12, 26, 18, tzinfo=UTC)
ACTOR = MCPAuthContext(**ADMIN)


def query(period=None, **kw):
    return wa.Query(scope="server", period=period or {"named": "lifetime"}, **kw)


def bounds(period, compare=None, now=NOW):
    return wa.windows(query(period, compare=compare, timezone="America/Chicago"), now, 31)[1]


@pytest.mark.parametrize("name,first", [
    ("today", "2026-12-26"), ("yesterday", "2026-12-25"), ("mtd", "2026-12-01"),
    ("qtd", "2026-10-01"), ("ytd", "2026-01-01"),
])
def test_named(name, first):
    (start, end), (prior, stop) = bounds({"named": name}, "previous_period")
    assert start.isoformat() == first + ("T05:00:00+00:00" if name == "qtd" else "T06:00:00+00:00")
    assert end == (NOW.replace(hour=6) if name == "yesterday" else NOW)
    assert prior < stop <= start


def test_lifetime_calendar_and_clamped_dates():
    assert bounds({"named": "lifetime"}) == [(None, NOW)]
    assert bounds({"last": 4, "unit": "weeks"}) == [(NOW - timedelta(weeks=4), NOW)]
    (a, b), (c, d) = bounds({"calendar": "quarter", "on": "2024-03-18"}, "year_over_year")
    assert (a.month, b.month, c.year, d.month) == (1, 4, 2023, 4)
    assert b.hour == 5 and a.hour == 6
    (a, b), (c, d) = bounds({"calendar": "year", "on": "2026-01-01"},
                            {"calendar": "year", "on": "2025-12-31"})
    assert b == NOW and d == a and d - c == timedelta(days=365)
    (a, b), (c, d) = bounds({"last": 1, "unit": "months"}, "previous_period", NOW.replace(month=3, day=31))
    assert (a.day, c.day) == (28, 31) and d == a
    assert bounds({"last": 20, "unit": "years"})[0][0].year == 2006
    for day in ("2024-02-28", "2024-02-29"):
        _, (c, d) = bounds({"calendar": "day", "on": day}, "year_over_year")
        assert d - c == timedelta(days=1) and c.day == 28


def test_invalid_windows_and_dst_gap():
    with pytest.raises(tc.AnalyticsError, match="nonexistent_local_boundary"):
        bounds({"last": 1, "unit": "months"}, now=datetime(2026, 4, 8, 7, 30, tzinfo=UTC))
    with pytest.raises(tc.AnalyticsError, match="invalid_period"):
        bounds({"last": 10**30, "unit": "years"})
    with pytest.raises(tc.AnalyticsError, match="choose_explicit"):
        bounds({"named": "lifetime"}, "year_over_year")
    with pytest.raises(ValidationError):
        wa.Query(period={"named": "today"}, viewer="Example")
    with pytest.raises(ValidationError):
        query(viewer="someone@example.com")
    with pytest.raises(ValidationError):
        query({"last": True, "unit": "years"})


def test_overlapping_windows_and_repeated_chains():
    compare = {"start": tc.instant(START + timedelta(hours=1)), "end": tc.instant(END)}
    period = {"start": tc.instant(START), "end": tc.instant(END)}
    assert bounds(period, compare) == [(START, END), (START + timedelta(hours=1), END)]
    rows = [
        event(5, media_id=uid(501), duration_ms=1_000_000, segment_count=4),
        event(6, media_id=uid(501), duration_ms=150000),
        event(7, duration_ms=200000, user={"id": uid(12), "server_user_id": uid(13)}),
    ]
    plays = [tc.Play.model_validate(row) for row in rows]
    runtime = {p.id: 500000 for p in plays}
    metrics = list(wa.DEFINITIONS)
    for metric in ["watch_time_ms", "playback_count", "movie_plays", "episode_plays", "unique_items",
                   "average_engagement", "engaged_count"]:
        q = query(period, metrics=metrics, breakdowns=[
            dict(id="rank", dimensions=["user"], sort={"metric": metric})])
        report = wa.aggregate(q, (START, END), plays, UTC,
                              {p.user.id: str(i) for i, p in enumerate(plays)}, runtime)
        totals = report.totals.values
        assert totals["unique_items"] == 2 and totals["repeat_plays"] == 1
        assert totals["average_duration_ms"] == 450000
        assert totals["average_engagement"] == round(1.7 / 3, 6)
        a, b = report.breakdowns["rank"].rows
        assert a.values[metric] >= b.values[metric]


def test_planner_limits(tmp_path):
    cfg = config(tmp_path)
    assert history.prepare_needed([(None, END)], cfg)
    assert not history.prepare_needed([(END - timedelta(days=90), END)], cfg)
    assert history.prepare_needed([(END - timedelta(days=90), END)] * 2, cfg)
    assert history.prepare_needed([(START, END)], cfg.model_copy(update={"page_size": 1}))


def test_busy_expiry_and_failed_preparations(monkeypatch):
    monkeypatch.setattr(history, "PROMPT_SECONDS", .01)

    async def run():
        cache = history.WindowCache()
        ready = asyncio.Event()

        async def fetch():
            await ready.wait()
            return 42

        for key, code in [("a", "preparing"), ("a", "preparing"), ("b", "busy")]:
            with pytest.raises(tc.AnalyticsError, match=code):
                await cache.get(key, fetch)
        ready.set()
        await cache.pending[1]
        assert await cache.get("a", fetch) == 42
        stamp = cache.entries["a"][0]
        cache.expire("a", stamp - 1)
        assert "a" in cache.entries
        cache.expire("a", stamp)
        assert not cache.entries

        async def fail():
            raise tc.AnalyticsError("incomplete")

        with pytest.raises(tc.AnalyticsError, match="incomplete"):
            await cache.get("a", fail)
        assert not cache.entries
        for i in range(3):
            assert await cache.get(i, fetch) == 42
        assert len(cache.entries) == 2 and 0 not in cache.entries

    anyio.run(run)


def test_cancel_before_delivery():
    async def run():
        started = asyncio.Event()
        cache = history.WindowCache()

        async def block():
            started.set()
            await asyncio.sleep(5)

        call = asyncio.create_task(cache.get("a", block))
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await asyncio.sleep(0)
        assert cache.pending is None and not cache.entries

    anyio.run(run)


@pytest.mark.parametrize("cap", ["record_limit", "byte_limit", "request_limit"])
def test_background_limits(tmp_path, cap):
    async def run():
        client = history.PreparedSource(config(tmp_path), transport=httpx.MockTransport(
            lambda req: response([event()])), budget=tc.MinuteBudget())
        setattr(client, cap, 0)
        async with client:
            with pytest.raises(tc.AnalyticsError, match="budget_exceeded"):
                await client.history(None, END, None)
    anyio.run(run)


def test_requery_reauthorizes_refreshes_directory_and_handles_corrections(tmp_path):
    cfg = config(tmp_path, identity_machine_id="test", catalog_verified=True)
    versions = iter([[event()], [event(duration_ms=300000), event(3)], []])
    starts = []
    directory = [(uid(2), uid(3), "123", None, "test", "Example", "new",
                  wa.viewer_directory.label_proof("new", "Example"))]
    actor = [(1, "test", True)]

    def handle(req):
        if req.url.path.endswith("/history"):
            starts.append(req.url.params.get("since"))
            return response(next(versions))
        return metadata(req)

    def read(sql, *args):
        return directory if "viewer_link" in sql else actor

    async def run():
        q = query(viewer="Example", breakdowns=[dict(id="viewers", dimensions=["user"])])
        original = await wa.statistics(ACTOR, q)
        assert original.strategy == "prepared" and original.current.start is None
        assert original.current.totals.plays == 1 and original.current.history_complete == "unknown"
        assert "Example" in original.model_dump_json() and uid(2) not in original.model_dump_json()
        assert (await wa.statistics(ACTOR, q)).current == original.current
        directory.clear()
        with pytest.raises(tc.AnalyticsError, match="identity_unresolved"):
            await wa.statistics(ACTOR, q)
        unfiltered = q.model_copy(update={"viewer": None})
        assert "Unmapped viewer 1" in (await wa.statistics(ACTOR, unfiltered)).model_dump_json()
        actor.clear()
        with pytest.raises(tc.AnalyticsError, match="identity_unresolved"):
            await wa.statistics(ACTOR, unfiltered)
        actor.append((1, "test", True))
        for count, duration in [(2, 450000), (0, 0)]:
            history.cache.entries.clear()
            result = await wa.statistics(ACTOR, unfiltered)
            assert result.current.totals.plays == count
            assert result.current.totals.values["watch_time_ms"] == duration
        assert result.current.first_record is None and "inactivity" in str(result.coverage)
        assert starts == [None, None, None]

    def source(settings):
        return mock(settings, handle)

    with (patch.object(history, "cache", history.WindowCache()), patch.object(wa, "read_local", read),
          patch.object(wa.viewer_directory, "read", lambda settings, *args: read(*args)),
          patch.object(wa, "Tracearr", source), patch.object(history, "PreparedSource", source),
          patch.object(tc.Settings, "load", return_value=cfg)):
        anyio.run(run)


def test_ttl_is_completion_based_and_not_sliding(monkeypatch):
    async def run():
        cache = history.WindowCache()
        now = [100.]
        async def fetch():
            now[0] += 250.
            return 17

        with patch.object(history, 'time') as timer:
            timer.monotonic.side_effect = lambda: now[0]
            assert await cache.get(1, fetch) == 17
            now[0] = 949.999
            assert await cache.get(1, fetch, prepared_only=True) == 17
            now[0] = 950.
            with pytest.raises(tc.AnalyticsError, match='expired'):
                await cache.get(1, fetch, prepared_only=True)
            assert not cache.entries and not cache.unclaimed
    anyio.run(run)


def test_capacity_protects_unclaimed_batches_and_shutdown(monkeypatch):
    async def run():
        cache = history.WindowCache()
        async def fetch():
            return 17
        for key in ['a','b']:
            await cache.run(key, fetch)
        with pytest.raises(tc.AnalyticsError, match='busy'):
            await cache.get('c', fetch)
        assert await cache.get('b', fetch, prepared_only=True) == 17
        assert await cache.get('c', fetch) == 17
        assert set(cache.entries) == {'a', 'c'}
        with pytest.raises(tc.AnalyticsError, match='preparing'):
            await cache.get('d', lambda: asyncio.sleep(5))
        task = cache.pending[1]
        await cache.close()
        assert task.cancelled() and cache.pending is None and not cache.entries
    monkeypatch.setattr(history, 'PROMPT_SECONDS', .01)
    anyio.run(run)


def test_rate_window_reserves_foreground_capacity_and_caps_retries(tmp_path, monkeypatch):
    now = [0.]
    starts = []
    async def sleep(seconds):
        now[0] += seconds + .00001

    async def run():
        limit = 90
        budget = tc.MinuteBudget()
        provider = history.PreparedSource(config(tmp_path), budget=budget)
        for _ in range(210):
            await provider.reserve()
            starts.append(now[0])
            now[0] += .12
            if len(starts) == 80:
                for _ in range(10):
                    budget.take(limit)
                with pytest.raises(tc.AnalyticsError, match='rate_limited'):
                    budget.take(limit)
        assert all(b - a >= .3999 for a, b in zip(starts, starts[1:]))
        assert max(sum(t - 60 < x <= t for x in starts) for t in starts) <= 80
        assert starts[80] >= 60

    monkeypatch.setattr(history.anyio, "sleep", sleep)
    with patch.object(tc, "time") as timer:
        timer.monotonic.side_effect = lambda: now[0]
        anyio.run(run)


def test_principal_server_and_worker_isolation(tmp_path):
    from dataclasses import replace
    cfg = config(tmp_path)
    q = query()
    reads = []
    def handle(req):
        reads.append(req.url.path)
        return response([event()]) if req.url.path.endswith("/history") else metadata(req)
    def source(settings):
        return mock(settings, handle)
    async def run():
        primary = history.cache
        assert (await wa.statistics(ACTOR, q)).current.totals.plays == 1
        before = len(reads)
        second = replace(ACTOR, user_id=8, email="other@example.com")
        with patch.object(wa, 'read_local', return_value=[(8, "test", True)]):
            with pytest.raises(tc.AnalyticsError, match='expired'):
                await wa.statistics(second, q, prepared_only=True)
        with patch.object(wa.Settings, 'load', return_value=cfg.model_copy(update={'server_id':uid(55)})):
            with pytest.raises(tc.AnalyticsError, match='expired'):
                await wa.statistics(ACTOR, q, prepared_only=True)
        with patch.object(history, "cache", history.WindowCache()):
            with pytest.raises(tc.AnalyticsError, match='expired'):
                await wa.statistics(ACTOR, q, prepared_only=True)
        with patch.object(wa, 'read_local', return_value=[(1, "test", False)]):
            with pytest.raises(tc.AnalyticsError, match='identity_unresolved'):
                await wa.statistics(ACTOR, q, prepared_only=True)
        assert before == len(reads)
        assert (await wa.statistics(ACTOR, q, prepared_only=True)).current.totals.plays == 1
        assert sum(k.endswith('/history') for k in reads) == 1
        await primary.close()
        with pytest.raises(tc.AnalyticsError, match='expired'):
            await wa.statistics(ACTOR, q, prepared_only=True)

    with (patch.object(history, "cache", history.WindowCache()), patch.object(wa, "Tracearr", source),
          patch.object(history, "PreparedSource", source), patch.object(wa.Settings, "load", return_value=cfg),
          patch.object(wa, "read_local", return_value=[(1, "test", True)])):
        anyio.run(run)


def test_abandoned_prep_failure_and_recovery(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    async def run():
        cache = history.WindowCache()
        gate = asyncio.Event()
        async def await_history(*args):
            await gate.wait()
            return []
        async def revoked():
            if gate.is_set():
                raise tc.AnalyticsError('identity_unresolved')
        async def prep():
            return await history.prepare(cfg, [(None, END)], revoked)
        with patch.object(tc.Tracearr, 'history', await_history):
            with pytest.raises(tc.AnalyticsError, match='preparing'):
                await cache.get('a', prep)
            gate.set()
            await cache.pending[1]
            with pytest.raises(tc.AnalyticsError, match='identity_unresolved'):
                await cache.get('a', prep, prepared_only=True)
            assert not cache.entries
            gate.clear()
            monkeypatch.setattr(history, 'PREPARE_SECONDS', .03)
            with pytest.raises(tc.AnalyticsError, match='preparing'):
                await cache.get('a', prep)
            await cache.pending[1]
            assert not cache.unclaimed
            with pytest.raises(tc.AnalyticsError, match='budget_exceeded'):
                await cache.get('a', prep, prepared_only=True)
            assert not cache.entries and cache.pending is None
            assert await cache.get('a', lambda: asyncio.sleep(0, result=7)) == 7
    monkeypatch.setattr(history, 'PROMPT_SECONDS', .01)
    with patch.object(history, 'PreparedSource', lambda s: mock(s, metadata)):
        anyio.run(run)
