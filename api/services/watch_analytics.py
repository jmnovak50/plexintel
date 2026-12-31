"""Private, request-scoped operational reporting. No writes or predictive inputs."""

from __future__ import annotations

from functools import partial
from hashlib import sha256
import logging
import re
import time
from calendar import monthrange
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from threading import BoundedSemaphore
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_serializer,
    field_validator,
    model_validator,
)

from api.db.connection import connect_db
from api.services import historical_windows as history
from api.services import verified_self, viewer_directory
from api.services.viewer_identity import load_labels
from api.services.mcp_auth import MCPAuthContext
from api.services.tracearr_client import (
    AnalyticsError,
    Play,
    Settings,
    Tracearr,
    instant,
)

log = logging.getLogger(__name__)
_slots = BoundedSemaphore(2)
MAX_SECONDS = 12
Scope = Literal["self", "server", "user"]
Metric = Literal[
    "playback_count",
    "watch_time_ms",
    "active_users",
    "unique_items",
    "unique_series",
    "movie_plays",
    "episode_plays",
    "average_duration_ms",
    "source_watched_count",
    "average_engagement",
    "engaged_count",
    "repeat_plays",
]
Dimension = Literal[
    "user",
    "media_type",
    "item",
    "series",
    "season",
    "hour",
    "day",
    "week",
    "month",
    "year",
    "platform",
    "device",
    "product",
    "engagement_band",
]
DEFINITIONS = {
    "playback_count": "Distinct qualifying playback chains (plays)",
    "watch_time_ms": "Recorded duration of all matching segments in qualifying chains (ms)",
    "active_users": "Distinct source identities with qualifying plays (viewers)",
    "unique_items": "Distinct canonical movies and episodes (items), null if IDs missing",
    "unique_series": "Distinct canonical shows (series), null if episode show IDs missing",
    "movie_plays": "Movie chains (plays)",
    "episode_plays": "Episode chains (plays)",
    "average_duration_ms": "Recorded duration divided by playback count (ms per play)",
    "source_watched_count": "Chains flagged watched by source (plays), completion unverified",
    "average_engagement": "Mean min(1, recorded duration / validated runtime) among eligible plays (fraction)",
    "engaged_count": "Eligible plays with recorded duration at least half of validated runtime (plays)",
    "repeat_plays": "Additional plays of a resolved item by the same viewer in this group, null if IDs missing",
}
DEFAULT_METRICS = (
    "playback_count",
    "watch_time_ms",
    "active_users",
    "unique_items",
    "movie_plays",
    "episode_plays",
    "average_duration_ms",
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Relative(Input):
    last: StrictInt = Field(gt=0)
    unit: Literal["hours", "days", "weeks", "months", "years"]


class Absolute(Input):
    start: AwareDatetime
    end: AwareDatetime

    @field_serializer("start", "end", when_used="json")
    def wire_time(self, value: datetime) -> str:
        # All echoed bounds must pass the same millisecond-only input contract.
        return instant(value)

    @field_validator("start", "end", mode="before")
    @classmethod
    def exact_iso(cls, value):
        if isinstance(value, datetime) and not value.microsecond % 1000:
            return value
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,3})?)?(?:Z|[+-]\d\d:\d\d)", value
        ):
            raise ValueError("Use ISO timestamps with offsets and at most millisecond precision")
        return value


class Calendar(Input):
    calendar: Literal["day", "week", "month", "quarter", "year"]
    on: date | None = Field(None, description="Local date in the requested period. Current periods end now.")


class Named(Input):
    named: Literal["today", "yesterday", "mtd", "qtd", "ytd", "lifetime"]


Period = Relative | Absolute | Calendar | Named
Comparison = Literal["previous_period", "year_over_year"] | Period
ViewerLabel = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w .’'-]+$")]


class Order(Input):
    metric: Metric
    direction: Literal["asc", "desc"] = "desc"


class Breakdown(Input):
    id: str = Field(pattern="^[a-zA-Z][a-zA-Z0-9_]{0,39}$")
    dimensions: list[Dimension] = Field(min_length=1, max_length=2)
    sort: Order | None = None
    limit: StrictInt = Field(default=100, ge=1, le=100)


class Filters(Input):
    media_types: list[Literal["movie", "episode"]] = Field(
        default_factory=lambda: ["movie", "episode"], min_length=1, max_length=2
    )
    rating_key: StrictInt | None = Field(None, ge=1, le=2147483647)
    show_rating_key: StrictInt | None = Field(None, ge=1, le=2147483647)
    source_watched: StrictBool | None = None
    platform: (
        Literal["Android", "iOS", "Windows", "macOS", "Linux", "Roku", "Web", "TV", "Other", "Unknown"] | None
    ) = None


class Query(Input):
    period: Period
    timezone: str = Field(default="UTC", max_length=80)
    scope: Scope = "self"
    user: str | None = Field(default=None, min_length=1, max_length=64)
    metrics: list[Metric] = Field(default_factory=lambda: list(DEFAULT_METRICS), min_length=1, max_length=12)
    filters: Filters = Field(default_factory=Filters)
    breakdowns: list[Breakdown] = Field(default_factory=list, max_length=5)
    compare: Comparison | None = None
    viewer: ViewerLabel | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.viewer is not None and self.scope != "server":
            raise ValueError("Viewer labels require server scope")
        if (self.scope == "user") != (self.user is not None):
            raise ValueError("Only scope=user requires a reviewed user label")
        if len(set(self.metrics)) != len(self.metrics) or len({b.id for b in self.breakdowns}) != len(
            self.breakdowns
        ):
            raise ValueError("Duplicate metrics or breakdown IDs")
        if len(set(self.filters.media_types)) != len(self.filters.media_types):
            raise ValueError("Duplicate media types")
        for b in self.breakdowns:
            if len(set(b.dimensions)) != len(b.dimensions) or (b.sort and b.sort.metric not in self.metrics):
                raise ValueError("Use unique dimensions and sort by a selected metric")
        return self


def midnight(day, zone):
    local = datetime.combine(day, datetime.min.time(), zone)
    utc = local.astimezone(UTC)
    if utc.astimezone(zone) != local:
        raise AnalyticsError("invalid_period")
    return utc


def calendar_start(day, unit):
    if unit == "week":
        return day - timedelta(days=day.weekday())
    if unit == "month":
        return day.replace(day=1)
    if unit == "quarter":
        return day.replace(month=1 + (day.month - 1) // 3 * 3, day=1)
    if unit == "year":
        return day.replace(month=1, day=1)
    return day


def shift_months(local, amount):
    year, month = divmod(local.year * 12 + local.month - 1 + amount, 12)
    return local.replace(year=year, month=month + 1, day=min(local.day, monthrange(year, month + 1)[1]))


def shift_in_zone(instant, amount, zone):
    wall = shift_months(instant.astimezone(zone), amount)
    result = wall.astimezone(UTC)
    if result.astimezone(zone).replace(tzinfo=None) != wall.replace(tzinfo=None):
        raise AnalyticsError("nonexistent_local_boundary")
    return result


def interval(period, now, zone):
    if isinstance(period, Named):
        if period.named == "lifetime":
            return None, now
        today = now.astimezone(zone).date()
        if period.named == "yesterday":
            return midnight(today - timedelta(days=1), zone), midnight(today, zone)
        unit = {"today": "day", "mtd": "month", "qtd": "quarter", "ytd": "year"}[period.named]
        period = Calendar(calendar=unit)
    if isinstance(period, Calendar):
        unit = period.calendar
        first = calendar_start(period.on or now.astimezone(zone).date(), unit)
        following = (first + timedelta(days=1 if unit == "day" else 7)
                     if unit in ("day", "week") else shift_months(first, {"month": 1, "quarter": 3, "year": 12}[unit]))
        return midnight(first, zone), min(midnight(following, zone), now)
    if isinstance(period, Relative):
        if period.unit in ("months", "years"):
            return shift_in_zone(now, -period.last * (12 if period.unit == "years" else 1), zone), now
        return now - timedelta(**{period.unit: period.last}), now
    return period.start.astimezone(UTC), period.end.astimezone(UTC)


def comparison_range(query, start, end, now, zone):
    if not isinstance(query.compare, str):
        return interval(query.compare, now, zone)
    if start is None:
        raise AnalyticsError("choose_explicit_comparison")
    if query.compare == "year_over_year":
        # A complete calendar day surrounding leap day must stay one local day.
        if (isinstance(query.period, Calendar) and query.period.calendar == "day"
                or isinstance(query.period, Named) and query.period.named == "yesterday"):
            day = start.astimezone(zone).date()
            if end == midnight(day + timedelta(days=1), zone):
                prior = shift_months(day, -12)
                return midnight(prior, zone), midnight(prior + timedelta(days=1), zone)
        return shift_in_zone(start, -12, zone), shift_in_zone(end, -12, zone)
    p = query.period
    if isinstance(p, (Calendar, Named)):
        unit = p.calendar if isinstance(p, Calendar) else {
            "yesterday": "day", "today": "day", "mtd": "month", "qtd": "quarter", "ytd": "year"
        }[p.named]
        first = start.astimezone(zone).date()
        prior = midnight(calendar_start(first - timedelta(days=1), unit), zone)
        complete = calendar_start(end.astimezone(zone).date(), unit) != first
        return prior, start if complete else min(start, prior + (end - start))
    if isinstance(p, Relative) and p.unit in ("months", "years"):
        return shift_in_zone(end, -2 * p.last * (12 if p.unit == "years" else 1), zone), start
    return start - (end - start), start


def windows(query: Query, now: datetime, max_days=None):
    # max_days is retained for old callers. It no longer rejects a reporting horizon.
    try:
        zone = ZoneInfo(query.timezone)
        now = now.astimezone(UTC).replace(microsecond=now.microsecond // 1000 * 1000)
        pairs = [interval(query.period, now, zone)]
        if query.compare:
            pairs.append(comparison_range(query, *pairs[0], now, zone))
        if any((a is not None and a >= b) or b > now for a, b in pairs):
            raise AnalyticsError("invalid_period")
        return zone, pairs
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        raise AnalyticsError("invalid_period") from None


def read_local(sql, args=()):
    with (
        closing(
            connect_db(
                connect_timeout=2,
                options="-c default_transaction_read_only=on -c statement_timeout=2000",
            )
        ) as conn,
        conn.cursor() as cursor,
    ):
        cursor.execute(sql, args)
        return cursor.fetchall()


def verify_actor(actor: MCPAuthContext):
    rows = read_local(
        """
        SELECT user_id, username, COALESCE(is_admin, false) FROM public.users
        WHERE lower(btrim(plex_email)) = lower(btrim(%s)) LIMIT 2
    """,
        (actor.email,),
    )
    if rows != [(actor.user_id, actor.plex_username, actor.is_admin)]:
        raise AnalyticsError("identity_unresolved")


def authorize(actor, q, settings):
    if q.scope != "self" and not actor.is_admin:
        raise AnalyticsError("forbidden")
    if q.scope == "server":
        return None
    if q.scope == "self" or not settings.personal_enabled:
        raise AnalyticsError("personal_disabled")
    for link in settings.reviewed:
        if q.scope == "user" and link.label == q.user:
            return link
    raise AnalyticsError("identity_unresolved")


def runtime_map(plays: list[Play], reader=None):
    keys = {
        int(p.rating_key)
        for p in plays
        if p.rating_key and re.fullmatch("[1-9][0-9]{0,9}", p.rating_key) and int(p.rating_key) <= 2147483647
    }
    if not keys:
        return {}
    rows = (reader or read_local)(
        """
        SELECT rating_key, media_type, title, year, show_title, season_number, episode_number, duration
        FROM public.library WHERE rating_key = ANY(%s) AND duration > 0
    """,
        (list(keys),),
    )
    catalog = {str(k): row for k, *row in rows}
    identities = defaultdict(set)
    for play in plays:
        identities[play.rating_key].add(play.media_id)
    result = {}
    for p in plays:
        if not p.media_id or p.rating_key not in catalog or len(identities[p.rating_key]) != 1:
            continue
        kind, title, year, show, season, episode, ms = catalog[p.rating_key]
        if (
            ms
            and ms > 0
            and kind == p.media_type
            and (
                (kind == "movie" and year and p.year == year and title and title == p.media_title)
                or (
                    kind == "episode"
                    and show
                    and show == p.show_title
                    and season is not None
                    and episode is not None
                    and (p.season_number, p.episode_number) == (season, episode)
                )
            )
        ):
            result[p.id] = ms
    return result


def platform(value):
    if not value or not value.strip():
        return "Unknown"
    normalized = value.strip().casefold()
    return {
        "android": "Android",
        "ios": "iOS",
        "ipados": "iOS",
        "windows": "Windows",
        "macos": "macOS",
        "os x": "macOS",
        "linux": "Linux",
        "roku": "Roku",
        "web": "Web",
        "chrome": "Web",
        "firefox": "Web",
        "safari": "Web",
        "tvos": "TV",
        "android tv": "TV",
        "webos": "TV",
        "tizen": "TV",
        "fire tv": "TV",
        "apple tv": "TV",
    }.get(normalized, "Other")


def device(value):
    if not value:
        return "Unknown"
    for word, category in (
        ("tablet", "Tablet"),
        ("ipad", "Tablet"),
        ("phone", "Phone"),
        ("tv", "TV"),
        ("roku", "TV"),
        ("desktop", "Computer"),
        ("laptop", "Computer"),
        ("browser", "Browser"),
    ):
        if word in value.casefold():
            return category
    return "Other"


def product(value):
    # Do not echo arbitrary player/device names into an administrator report.
    return {
        "plex for apple tv": "Apple TV", "plex for tvos": "Apple TV", "plex for roku": "Roku",
        "plex for ios": "iOS", "plex for android": "Android", "plex for android (tv)": "Android TV",
        "plex web": "Web", "plex for windows": "Windows", "plex for mac": "macOS",
        "plex for samsung": "Samsung", "plex for lg": "LG", "plexamp": "Plexamp",
    }.get((value or "").strip().casefold(), "Other" if value else "Unknown")


def selected(p, filters):
    return (
        p.media_type in filters.media_types
        and (not filters.rating_key or p.rating_key == str(filters.rating_key))
        and (not filters.show_rating_key or p.grandparent_rating_key == str(filters.show_rating_key))
        and (filters.source_watched is None or p.watched == filters.source_watched)
        and (not filters.platform or platform(p.platform) == filters.platform)
    )


class Measures(BaseModel):
    values: dict[str, int | float | None]
    plays: int
    eligible_runtimes: int | None
    missing_item_ids: int
    missing_series_ids: int


class Row(Measures):
    dimensions: dict[str, str]


class Groups(BaseModel):
    group_count: int
    truncated: bool
    rows: list[Row]


class Report(BaseModel):
    start: str | None
    first_record: str | None = None
    last_record: str | None = None
    history_complete: Literal["unknown"] = "unknown"
    end_exclusive: str
    page_traversal_complete: bool
    totals: Measures
    open_plays: int
    breakdowns: dict[str, Groups]


class Change(BaseModel):
    difference: float | int | None
    percent: float | None


class WatchStatistics(BaseModel):
    version: Literal["watch-statistics/1"] = "watch-statistics/1"
    source: Literal["Tracearr public v2 history"] = "Tracearr public v2 history"
    scope: Scope
    subject: str | None
    observed_at: str
    requested_period: Period
    requested_comparison: Comparison | None = None
    fetched_at: str | None = None
    strategy: Literal["direct", "prepared"] = "direct"
    viewer: str | None = None
    timezone: str
    filters: Filters
    definitions: dict[str, str]
    coverage: list[str]
    current: Report
    previous: Report | None
    changes: dict[str, Change] | None


def measures(plays, metrics, runtimes):
    n = len(plays)
    duration = sum(p.duration_ms for p in plays)
    missing = sum(p.media_id is None for p in plays)
    episodes = [p for p in plays if p.media_type == "episode"]
    unknown_shows = sum(p.show_media_id is None for p in episodes)
    eligible = [(p.duration_ms, runtimes[p.id]) for p in plays if runtimes and p.id in runtimes]
    values = {
        "playback_count": n,
        "watch_time_ms": duration,
        "active_users": len({p.user.id for p in plays}),
        "unique_items": None if missing else len({p.media_id for p in plays}),
        "unique_series": None if unknown_shows else len({p.show_media_id for p in episodes}),
        "episode_plays": len(episodes),
        "movie_plays": n - len(episodes),
        "source_watched_count": sum(p.watched for p in plays),
        "average_duration_ms": round(duration / n, 3) if n else None,
        "engaged_count": sum(d * 2 >= r for d, r in eligible) if eligible else None,
        "average_engagement": round(sum(min(1, d / r) for d, r in eligible) / len(eligible), 6)
        if eligible
        else None,
        "repeat_plays": None if missing else n - len({(p.user.id, p.media_id) for p in plays}),
    }
    return Measures(
        values={m: values[m] for m in metrics},
        plays=n,
        eligible_runtimes=None if runtimes is None else len(eligible),
        missing_item_ids=missing,
        missing_series_ids=unknown_shows,
    )


def dimension(field, p, zone, labels, runtimes):
    """Return the private grouping key separately from its display label."""
    if field == "user":
        return str(p.user.id), labels[p.user.id]
    if field == "item":
        title = p.media_title or "Unknown"
        if p.media_type == "episode":
            title = f"{p.show_title or 'Unknown'} S{p.season_number if p.season_number is not None else '?'} E{p.episode_number or '?'} · {title}"
        elif p.year:
            title += f" ({p.year})"
        return (str(p.media_id), title[:200]) if p.media_id else ("", "Unknown item")
    if field in ("series", "season"):
        if p.media_type != "episode":
            return "-", "Not applicable"
        if not p.show_media_id:
            return "", "Unknown series"
        key, label = str(p.show_media_id), (p.show_title or "Unknown")[:160]
        if field == "season":
            key += f"/{p.season_number}"
            label += f" · Season {p.season_number if p.season_number is not None else '?'}"
        return key, label
    if field == "media_type":
        value = p.media_type
    elif field == "platform":
        value = platform(p.platform)
    elif field == "product":
        value = product(p.product)
    elif field == "device":
        value = device(p.device)
    elif field == "engagement_band":
        runtime = runtimes.get(p.id)
        value = (
            "Unknown"
            if not runtime
            else "Below 50%"
            if p.duration_ms * 2 < runtime
            else "50% to below 100%"
            if p.duration_ms < runtime
            else "100% or more"
        )
    else:
        local = p.started_at.astimezone(zone)
        value = local.strftime(
            {"hour": "%Y-%m-%dT%H:00%z", "day": "%Y-%m-%d", "week": "%G-W%V", "month": "%Y-%m", "year": "%Y"}[
                field
            ]
        )
    return value, value


def aggregate(q, bounds, plays, zone, labels, runtimes):
    result = {}
    count = 0
    for b in q.breakdowns:
        groups = defaultdict(list)
        names = {}
        for p in plays:
            pairs = [dimension(d, p, zone, labels, runtimes) for d in b.dimensions]
            key = tuple(pair[0] for pair in pairs)
            if key not in names:
                count += 1
                if count > 5000:
                    raise AnalyticsError("budget_exceeded")
                names[key] = {d: pair[1] for d, pair in zip(b.dimensions, pairs)}
            groups[key].append(p)
        rows = [
            Row(dimensions=names[k], **measures(groups[k], q.metrics, runtimes).model_dump())
            for k in sorted(groups)
        ]
        if b.sort:
            sign = -1 if b.sort.direction == "desc" else 1

            def rank(row, metric=b.sort.metric, sign=sign):
                value = row.values[metric]
                return value is None, sign * (value or 0)

            rows.sort(key=rank)
        result[b.id] = Groups(group_count=len(rows), truncated=len(rows) > b.limit, rows=rows[: b.limit])
    return Report(
        start=instant(bounds[0]) if bounds[0] else None,
        first_record=instant(min(p.started_at for p in plays)) if plays else None,
        last_record=instant(max(p.started_at for p in plays)) if plays else None,
        end_exclusive=instant(bounds[1]),
        page_traversal_complete=True,
        totals=measures(plays, q.metrics, runtimes),
        open_plays=sum(p.state != "stopped" for p in plays),
        breakdowns=result,
    )


def changes(current, previous):
    result = {}
    for name, value in current.totals.values.items():
        base = previous.totals.values[name]
        diff = None if base is None or value is None else value - base
        result[name] = Change(
            difference=diff, percent=round(diff / base * 100, 4) if base and diff is not None else None
        )
    return result


async def build_report(actor, query, now, settings, *, prepared_only=False):
    started = time.monotonic()
    access = None
    if query.scope == "self":
        if prepared_only:
            raise AnalyticsError("expired")
        access = await verified_self.Authorization.start(actor, settings)
        subject = access.binding.viewer()
    else:
        subject = authorize(actor, query, settings)
    zone, bounds = windows(query, now)

    async def recheck():
        await anyio.to_thread.run_sync(verify_actor, actor, abandon_on_cancel=True)

    if not access:
        await recheck()
    prepared = query.scope == "server" and history.prepare_needed(bounds, settings)
    if prepared_only and not prepared:
        raise AnalyticsError("expired")
    if prepared:
        # Only raw server rows can be reused. Current filters, labels, metrics and
        # catalog checks run anew. Bind to the mapped principal and the server.
        calendar_keys = tuple(a for (a, _), p in zip(bounds, (query.period, query.compare))
                              if isinstance(p, (Calendar, Named)))
        principal = sha256(f"{actor.email.strip().lower()}\0{actor.plex_username}".encode()).digest()
        key = (settings.origin, settings.server_id, settings.identity_machine_id, query.scope, principal,
               actor.auth_method, actor.user_id, query.timezone, calendar_keys,
               query.model_dump_json(include={"period", "compare"}))
        # Pending status costs one local role check and no upstream requests.
        history.cache.check(key, prepared_only=prepared_only)
    need_labels = bool(query.viewer) or any("user" in b.dimensions for b in query.breakdowns)
    resolved = {}
    async with Tracearr(settings) as provider:
        if access:
            await access.verify(provider)
        else:
            await provider.verify()
            if subject:
                await provider.confirm(subject)
        if need_labels and query.scope == "server" and settings.identity_machine_id:
            directory = await provider.directory()
            resolved = await anyio.to_thread.run_sync(
                load_labels, settings, directory, partial(viewer_directory.read, settings), abandon_on_cancel=True
            )
        if query.viewer:
            matches = [k for k, (_, name) in resolved.items() if name.casefold() == query.viewer.casefold()]
            if len(matches) != 1:
                raise AnalyticsError("identity_unresolved")
            wanted = matches[0]
        if prepared:
            batch = await history.cache.get(key, lambda: history.prepare(settings, bounds, recheck),
                                            prepared_only=prepared_only)
            bounds, raw, fetched = batch.bounds, batch.samples, batch.fetched
        else:
            raw = [await provider.history(a, b, subject) for a, b in bounds]
            fetched = datetime.now(UTC)

        for sample in raw:
            for p in sample:
                uid = str(p.user.id)
                if uid in resolved and str(p.user.server_user_id) != resolved[uid][0]:
                    del resolved[uid]
        if query.viewer and wanted not in resolved:
            raise AnalyticsError("identity_unresolved")
        samples = [
            [p for p in sample if selected(p, query.filters) and (not query.viewer or str(p.user.id) == wanted)]
            for sample in raw
        ]
        plays = [p for sample in samples for p in sample]
        viewers = sorted({p.user.id for p in plays})
        labels = {uid: resolved.get(str(uid), (None, f"Unmapped viewer {i}"))[1]
                  for i, uid in enumerate(viewers, 1)}
        if subject:
            labels[subject.identity_id] = "Self" if query.scope == "self" else subject.label
        elif need_labels and not settings.identity_machine_id:
            # Backward compatibility for explicitly reviewed legacy deployments only.
            links = [link for link in settings.reviewed if link.identity_id in labels]
            if links:
                people = {person.id: person for person in await provider.directory()}
                for link in links:
                    person = people.get(link.identity_id)
                    if person is None or any(
                        p.user.server_user_id != link.account_id
                        for p in plays if p.user.id == link.identity_id
                    ):
                        raise AnalyticsError("identity_unresolved")
                    provider.check_binding(person, link)
                    labels[link.identity_id] = link.label
        result = await summarize(query, now, settings, zone, bounds, samples, plays, labels,
                                 fetched, prepared, access)
        if access:
            await access.verify(provider)
    if access:
        await access.finish(settings)
    else:
        await recheck()
    log.info(
        "Watch statistics complete requests=%d duration_ms=%d",
        provider.requests,
        int((time.monotonic() - started) * 1000),
    )
    return result


async def summarize(query, now, settings, zone, bounds, samples, plays, labels, fetched, prepared, access):
    notes = [
        (
            "One bound Plex server. Exact [start,end) segment starts. At least one matching segment "
            "lasted 120 seconds or was marked watched. Duration includes shorter matching segments."
        ),
        (
            "Full cursor traversal, no snapshot guarantee. Imports and historical completeness unverified. "
            "Open durations may change. Source may count missing segment durations as zero."
        ),
        "First matching segment determines time and client groups. Separate windows can share a chain.",
    ]
    if prepared:
        notes.append("Prepared exact window. Rolling boundaries reflect the initial request. Refreshes after ten minutes.")
    if any(a is None for a, _ in bounds):
        notes.append("Lifetime covers available recorded plays up to the exclusive end. Earlier missing records are unknown.")
    if any(not sample for sample in samples):
        notes.append("An empty window means no qualifying records were returned. It cannot prove inactivity.")
    if query.compare == "previous_period" and isinstance(query.period, (Calendar, Named)):
        notes.append(
            "Previous calendar period. Partial periods compare equal elapsed time capped at its end."
        )
    if not access and any("user" in b.dimensions for b in query.breakdowns):
        notes.append("Only verified viewer labels are named. Unmapped numbers apply to this report only.")
    runtimes = None
    if {"average_engagement", "engaged_count"}.intersection(query.metrics) or any(
        "engagement_band" in b.dimensions for b in query.breakdowns
    ):
        runtimes = {}
        if settings.catalog_verified:
            lookup = partial(runtime_map, reader=partial(verified_self.read, access.cfg)) if access else runtime_map
            runtimes = await anyio.to_thread.run_sync(lookup, plays, abandon_on_cancel=True)
        else:
            notes.append("Catalog binding unverified. Engagement unavailable.")
        notes.append("Engagement excludes plays without validated catalog runtime. See eligible_runtimes.")
    reports = []
    for pair, sample in zip(bounds, samples):
        reports.append(await anyio.to_thread.run_sync(aggregate, query, pair, sample, zone, labels, runtimes))
    current = reports[0]
    previous = reports[1] if query.compare else None
    result = WatchStatistics(
        scope=query.scope,
        subject=query.user,
        timezone=query.timezone,
        filters=query.filters,
        observed_at=instant(now),
        requested_period=query.period,
        requested_comparison=query.compare,
        fetched_at=instant(fetched),
        strategy="prepared" if prepared else "direct",
        viewer=query.viewer,
        definitions={m: DEFINITIONS[m] for m in query.metrics},
        coverage=notes,
        current=current,
        previous=previous,
        changes=changes(current, previous) if previous else None,
    )
    if len(result.model_dump_json().encode()) > 128 * 1024:
        raise AnalyticsError("budget_exceeded")
    return result


async def statistics(actor: MCPAuthContext | None, query: Query, *, prepared_only=False) -> WatchStatistics:
    if (
        not actor
        or actor.auth_method != "jwt"
        or (query.scope != "self" and not (
            actor.is_admin and actor.plex_username and actor.user_id and actor.email
        ))
    ):
        raise AnalyticsError("forbidden")
    if not _slots.acquire(blocking=False):
        raise AnalyticsError("busy")
    start = time.monotonic()
    try:
        with anyio.fail_after(MAX_SECONDS):
            report = await build_report(actor, query, datetime.now(UTC), Settings.load(),
                                        **({"prepared_only": True} if prepared_only else {}))
            if time.monotonic() - start > MAX_SECONDS:
                raise AnalyticsError("budget_exceeded")
            return report
    except AnalyticsError:
        raise
    except TimeoutError:
        raise AnalyticsError("budget_exceeded") from None
    except ValidationError:
        raise AnalyticsError("invalid_response") from None
    except Exception as exc:  # noqa: BLE001 - never forward database or HTTP exception details
        log.error("Watch statistics incident=%s class=%s", uuid4().hex[:12], type(exc).__name__)
        raise AnalyticsError("source_unavailable") from None
    finally:
        _slots.release()
