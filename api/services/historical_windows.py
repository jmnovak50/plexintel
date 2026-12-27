"""Short-lived whole-window preparation for one asyncio MCP backend process."""
import asyncio
import contextvars
from dataclasses import dataclass
from datetime import UTC, datetime
import time

import anyio

from api.services.tracearr_client import AnalyticsError, Play, Tracearr

PREPARE_SECONDS = 360
CACHE_SECONDS = 600
PROMPT_SECONDS = 3
MAX_ENTRIES = 2
MIN_START_INTERVAL = 0.4
FOREGROUND_RESERVE = 10


def prepare_needed(bounds, settings):
    # Estimate raw traversal cost before applying local movie, viewer or device filters.
    # 16 rows/day is a planning estimate. Actual byte/record/request budgets always win.
    if any(start is None for start, _ in bounds):
        return True
    days = sum((end - start).total_seconds() for start, end in bounds) / 86400
    expected = days * 16
    return expected > min(1800, 20 * settings.page_size) or expected * 3000 > 14 * 1024**2


class PreparedSource(Tracearr):
    # Per preparation, shared between both comparison periods. Per-page and shared
    # worker minute budgets, verification, cursor and response checks are inherited.
    request_limit = 260
    record_limit = 24000
    byte_limit = 72 * 1024**2

    async def reserve(self):
        # The foreground uses the same atomic window. Bound bursts and count retries.
        limit = self.settings.requests_per_minute
        headroom = min(FOREGROUND_RESERVE, limit // 4)
        while delay := self.budget.acquire(limit - headroom, spacing=MIN_START_INTERVAL):
            await anyio.sleep(delay)


@dataclass(frozen=True)
class Batch:
    bounds: list
    samples: list[list[Play]]
    fetched: datetime
    requests: int
    size: int


async def prepare(settings, bounds, recheck):
    samples = []
    with anyio.fail_after(PREPARE_SECONDS):
        async with PreparedSource(settings) as provider:
            await provider.verify()
            for start, end in bounds:
                await recheck()
                samples.append(await provider.history(start, end, None))
            await recheck()
            return Batch(bounds, samples, datetime.now(UTC), provider.requests, provider.bytes)


class WindowCache:
    """One in-flight job. No bearer, cursor, result handle, friendly labels or database writes."""

    def __init__(self):
        self.pending = None
        self.entries = {}
        self.unclaimed = set()

    async def close(self):
        """On graceful backend shutdown, leave no task or private rows behind."""
        if self.pending:
            task = self.pending[1]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.pending = None
        self.entries.clear()
        self.unclaimed.clear()

    def expire(self, key, stamp):
        if key in self.entries and self.entries[key][0] == stamp:
            del self.entries[key]
            self.unclaimed.discard(key)

    def finished(self, task):
        # Also runs when a task is cancelled before its coroutine starts.
        if self.pending and self.pending[1] is task:
            self.pending = None

    async def run(self, key, fetch):
        try:
            result = await fetch()
        except AnalyticsError as exc:
            result = str(exc)
        except TimeoutError:
            result = 'budget_exceeded'
        except Exception:
            result = 'source_unavailable'
        if len(self.entries) >= MAX_ENTRIES:
            # Keep a full retrieval window for a completed but unclaimed result.
            evict = next(k for k in self.entries if k not in self.unclaimed)
            del self.entries[evict]
        stamp = time.monotonic()
        self.entries[key] = (stamp, result)
        if not isinstance(result, str):
            self.unclaimed.add(key)
        asyncio.get_running_loop().call_later(CACHE_SECONDS, self.expire, key, stamp)

    def check(self, key, *, prepared_only=False):
        """A status check must never start work, disclose another job or extend its TTL."""

        # No await between inspecting and registering a single-flight preparation.
        for entry, (stamp, _) in list(self.entries.items()):
            if time.monotonic() - stamp >= CACHE_SECONDS:
                self.expire(entry, stamp)
        if key in self.entries:
            return
        if self.pending is not None and self.pending[0] == key:
            raise AnalyticsError('preparing')
        if prepared_only:
            raise AnalyticsError('expired')
        if self.pending is not None or len(self.unclaimed) >= MAX_ENTRIES:
            raise AnalyticsError('busy')

    async def get(self, key, fetch, *, prepared_only=False):
        self.check(key, prepared_only=prepared_only)
        if key not in self.entries:
            task = asyncio.create_task(self.run(key, fetch), context=contextvars.Context())
            self.pending = (key, task)
            task.add_done_callback(self.finished)
            try:
                done, _ = await asyncio.wait({task}, timeout=PROMPT_SECONDS)
            except asyncio.CancelledError:
                task.cancel()
                raise
            if not done:
                raise AnalyticsError('preparing')
            if task.cancelled() or key not in self.entries:
                raise AnalyticsError('source_unavailable')
        _, result = self.entries[key]
        if isinstance(result, str):
            del self.entries[key]
            raise AnalyticsError(result)
        self.unclaimed.discard(key)
        return result


cache = WindowCache()
