from __future__ import annotations

from api.services.viewing_connections import attach as attach_viewing_connections
import logging
import os
import psycopg2
from datetime import datetime, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from psycopg2.extras import RealDictCursor

from api.db.connection import connect_db, restricted_connection
from api.services.recommendation_query_service import (
    _build_recommendations_query,
    is_media_type_view_alias,
    resolve_recommendation_view,
)

logger = logging.getLogger(__name__)

WATCH_HISTORY_DEFAULT_LIMIT = 50
WATCH_HISTORY_MAX_LIMIT = 200


class AgentRecommendation(BaseModel):
    rating_key: int
    title: str
    media_type: str
    score: float

    show_title: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    year: Optional[int] = None
    genres: Optional[str] = None
    actors: Optional[str] = None
    directors: Optional[str] = None
    explanation: Optional[str] = Field(default=None, description="Legacy semantic payload retained for compatibility; do not present as Taste Match.")
    title_traits: list[str] = Field(default_factory=list, description="Existing media-side labels for Title Traits presentation.")
    viewing_history_connection: Optional[dict] = Field(default=None, description="Viewer-private factual Taste Match; render display_text when present, otherwise omit. Does not explain the predictive score.")
    summary: Optional[str] = None
    duration: Optional[int] = None
    rating: float | None = None
    added_at: Optional[datetime] = None
    scored_at: Optional[datetime] = None
    score_band: Optional[str] = None
    show_rating_key: Optional[int] = None
    parent_rating_key: Optional[int] = None
    descendant_episode_count: Optional[int] = None
    visible_recommendation_episode_count: Optional[int] = None
    visible_recommendation_season_count: Optional[int] = None


class AgentRecommendationsResponse(BaseModel):
    user: str
    count: int
    items: List[AgentRecommendation]


class AgentRecommendationScore(BaseModel):
    user: str
    rating_key: int
    title: str
    media_type: str
    score: float
    scored_at: Optional[datetime] = None
    model_name: Optional[str] = None


class LibraryItem(BaseModel):
    rating_key: int
    title: str
    media_type: str

    show_title: Optional[str] = None
    summary: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    rating: Optional[float] = None
    year: Optional[int] = None
    duration: Optional[int] = None
    genres: Optional[str] = None
    actors: Optional[str] = None
    directors: Optional[str] = None


class LibrarySearchResponse(BaseModel):
    query: str
    count: int
    items: List[LibraryItem]


class RecentLibraryItem(BaseModel):
    rating_key: int
    title: str
    media_type: str

    show_title: Optional[str] = None
    summary: Optional[str] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    rating: Optional[float] = None
    year: Optional[int] = None
    duration: Optional[int] = None
    duration_formatted: Optional[str] = None
    genres: Optional[str] = None
    actors: Optional[str] = None
    directors: Optional[str] = None
    added_at: Optional[datetime] = None
    changed_at: Optional[datetime] = None


class RecentLibraryAdditionsResponse(BaseModel):
    media_type: Optional[str]
    days: Optional[int]
    count: int
    items: List[RecentLibraryItem]


class AgentUser(BaseModel):
    username: str
    friendly_name: Optional[str]


class AgentUsersResponse(BaseModel):
    count: int
    items: List[AgentUser]
    next_offset: Optional[int] = None


class CompactWatchHistoryItem(BaseModel):
    watch_id: int
    username: str
    friendly_name: Optional[str]
    rating_key: int
    watched_at: Optional[datetime]
    played_duration: Optional[int]
    media_duration: Optional[int]
    percent_complete: Optional[float]
    engaged: Optional[bool]
    media_type: Optional[str]
    show_title: Optional[str]
    title: Optional[str]
    season_number: Optional[int]
    episode_number: Optional[int]

    player: Optional[str] = None
    platform: Optional[str] = None
    product: Optional[str] = None
    device: Optional[str] = None
    platform_version: Optional[str] = None
    product_version: Optional[str] = None

    @field_validator("watched_at")
    @classmethod
    def use_utc_for_stored_timestamps(cls, value: Optional[datetime]) -> Optional[datetime]:
        # Tautulli ingestion stores UTC in a timestamp-without-time-zone column.
        return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


class WatchHistoryItem(CompactWatchHistoryItem):
    summary: Optional[str]
    rating: float | None = None
    year: Optional[int]
    genres: Optional[str]
    actors: Optional[str]
    directors: Optional[str]


class WatchHistoryResponse(BaseModel):
    user: Optional[str]
    engaged_only: bool
    count: int
    results: list[WatchHistoryItem | CompactWatchHistoryItem]
    next_offset: Optional[int] = None


def normalize_float(value):
    if value in (None, "", " "):
        return None
    try:
        return float(value)
    except Exception:
        return None


def _get_conn():
    return connect_db(cursor_factory=RealDictCursor)


def get_agent_recommendations(
    *,
    user: str,
    media_type: Optional[str] = None,
    view: Optional[str] = None,
    limit: int = 100,
    min_score: Optional[float] = None,
    max_score: Optional[float] = None,
    sort: list[str] | None = None,
) -> AgentRecommendationsResponse:
    view_key = resolve_recommendation_view(view=view, media_type=media_type)
    view_was_supplied = isinstance(view, str) and bool(view.strip())
    media_type_filter = (
        media_type
        if media_type and not view_was_supplied and not is_media_type_view_alias(media_type)
        else None
    )
    sql, params = _build_recommendations_query(
        username=user,
        view=view_key,
        show_rating_key=None,
        season_rating_key=None,
        search=None,
        sort=sort,
        display_threshold=0.0,
        score_min=min_score,
        score_max=max_score,
        media_type_filter=media_type_filter,
    )
    sql += " LIMIT %s"
    params.append(limit)

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    attach_viewing_connections(rows, user)
    items = [
        AgentRecommendation(
            rating_key=row["rating_key"],
            title=row["title"],
            media_type=row["media_type"],
            score=float(row["predicted_probability"]),
            show_title=row.get("show_title"),
            season_number=row.get("season_number"),
            episode_number=row.get("episode_number"),
            year=row.get("year"),
            genres=row.get("genres"),
            actors=row.get("actors"),
            directors=row.get("directors"),
            summary=row.get("summary"),
            duration=row.get("duration"),
            rating=normalize_float(row.get("rating")),
            added_at=row.get("added_at"),
            scored_at=row.get("scored_at"),
            score_band=row.get("score_band"),
            show_rating_key=row.get("show_rating_key"),
            parent_rating_key=row.get("parent_rating_key"),
            descendant_episode_count=row.get("descendant_episode_count"),
            visible_recommendation_episode_count=row.get("visible_recommendation_episode_count"),
            visible_recommendation_season_count=row.get("visible_recommendation_season_count"),
            explanation=row.get("semantic_themes"),
            title_traits=row.get("title_traits") or [],
            viewing_history_connection=row.get("viewing_history_connection"),
        )
        for row in rows
    ]

    return AgentRecommendationsResponse(user=user, count=len(items), items=items)


def get_agent_recommendation_score(
    *,
    user: str,
    rating_key: int,
) -> AgentRecommendationScore:
    sql = """
        SELECT
            r.username,
            r.rating_key,
            l.title,
            l.media_type,
            r.predicted_probability,
            r.scored_at,
            r.model_name
        FROM public.recommendations r
        JOIN public.library l ON l.rating_key = r.rating_key
        WHERE r.username = %s
          AND r.rating_key = %s
        ORDER BY r.scored_at DESC NULLS LAST, r.id DESC
        LIMIT 1
    """

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (user, rating_key))
            row = cur.fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"No recommendation score found for user '{user}' and rating_key {rating_key}",
        )

    return AgentRecommendationScore(
        user=row["username"],
        rating_key=row["rating_key"],
        title=row["title"],
        media_type=row["media_type"],
        score=float(row["predicted_probability"]),
        scored_at=row.get("scored_at"),
        model_name=row.get("model_name"),
    )


def search_agent_library(
    *,
    q: str,
    media_type: Optional[str] = None,
    sort_by: str = "title",
    sort_dir: str = "asc",
    limit: int = 20,
) -> LibrarySearchResponse:
    pattern = f"%{q}%"
    sql = """
        SELECT
            rating_key,
            media_type,
            show_title,
            title,
            summary,
            season_number,
            episode_number,
            rating,
            year,
            duration,
            genres,
            actors,
            directors
        FROM media_enriched_v
        WHERE (
            title ILIKE %s
            OR show_title ILIKE %s
            OR summary ILIKE %s
            OR genres ILIKE %s
            OR actors ILIKE %s
            OR directors ILIKE %s
        )
    """

    params: List[object] = [pattern, pattern, pattern, pattern, pattern, pattern]

    if media_type:
        sql += " AND media_type = %s"
        params.append(media_type)

    order_col = sort_by if sort_by in {"year", "rating"} else "title"
    order_dir = "ASC" if sort_dir == "asc" else "DESC"
    nulls = " NULLS LAST" if order_col == "rating" else ""
    sql += f" ORDER BY {order_col} {order_dir}{nulls}, title ASC LIMIT %s"
    params.append(limit)

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    items = [
        LibraryItem(
            rating_key=row["rating_key"],
            title=row["title"],
            media_type=row["media_type"],
            show_title=row.get("show_title"),
            summary=row.get("summary"),
            season_number=row.get("season_number"),
            episode_number=row.get("episode_number"),
            rating=normalize_float(row.get("rating")),
            year=row.get("year"),
            duration=row.get("duration"),
            genres=row.get("genres"),
            actors=row.get("actors"),
            directors=row.get("directors"),
        )
        for row in rows
    ]

    return LibrarySearchResponse(query=q, count=len(items), items=items)


def get_agent_library_item(*, rating_key: int) -> LibraryItem:
    sql = """
        SELECT
            rating_key,
            media_type,
            show_title,
            title,
            summary,
            season_number,
            episode_number,
            rating,
            year,
            duration,
            genres,
            actors,
            directors
        FROM media_enriched_v
        WHERE rating_key = %s
    """

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (rating_key,))
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Item not found")

    return LibraryItem(
        rating_key=row["rating_key"],
        title=row["title"],
        media_type=row["media_type"],
        show_title=row.get("show_title"),
        summary=row.get("summary"),
        season_number=row.get("season_number"),
        episode_number=row.get("episode_number"),
        rating=normalize_float(row.get("rating")),
        year=row.get("year"),
        duration=row.get("duration"),
        genres=row.get("genres"),
        actors=row.get("actors"),
        directors=row.get("directors"),
    )


def _library_timestamp(value: datetime | None, zone: ZoneInfo | None) -> datetime | None:
    """Ingestion stores TO_TIMESTAMP(epoch) in a timestamp without time zone."""
    if value is None or value.tzinfo is not None or zone is None:
        return value
    local = value.replace(tzinfo=zone)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        # A repeated or nonexistent wall time cannot identify a unique instant.
        return value
    return local


def get_recent_library_additions(
    *,
    media_type: Optional[str] = None,
    days: Optional[int] = None,
    limit: int = 50,
    include_offsets: bool = False,
) -> RecentLibraryAdditionsResponse:
    if days is not None and days < 1:
        raise HTTPException(status_code=400, detail="days must be >= 1")

    sql = """
        SELECT
            rating_key,
            media_type,
            show_title,
            title,
            summary,
            season_number,
            episode_number,
            rating,
            year,
            duration,
            TO_CHAR(MAKE_INTERVAL(SECS => COALESCE(duration, 0) / 1000), 'HH24:MI:SS') AS duration_formatted,
            genres,
            actors,
            directors,
            added_at,
            changed_at,
            current_setting('TimeZone') AS storage_timezone
        FROM library_catalog_v
        WHERE rating_key IS NOT NULL
    """

    params: list[object] = []

    if media_type:
        sql += " AND media_type ILIKE %s"
        params.append(media_type)
    if days is not None:
        sql += " AND COALESCE(added_at, changed_at) >= NOW() - (%s * INTERVAL '1 day')"
        params.append(days)

    sql += """
        ORDER BY COALESCE(added_at, changed_at) DESC NULLS LAST, rating_key DESC
        LIMIT %s
    """
    params.append(limit)

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    zone = None
    if include_offsets and rows and rows[0].get("storage_timezone"):
        try:
            zone = ZoneInfo(rows[0]["storage_timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            # A custom PostgreSQL zone need not be an IANA identifier.
            pass

    items = [
        RecentLibraryItem(
            rating_key=row["rating_key"],
            title=row["title"],
            media_type=row["media_type"],
            show_title=row.get("show_title"),
            summary=row.get("summary"),
            season_number=row.get("season_number"),
            episode_number=row.get("episode_number"),
            rating=normalize_float(row.get("rating")),
            year=row.get("year"),
            duration=row.get("duration"),
            duration_formatted=row.get("duration_formatted"),
            genres=row.get("genres"),
            actors=row.get("actors"),
            directors=row.get("directors"),
            added_at=_library_timestamp(row.get("added_at"), zone),
            changed_at=_library_timestamp(row.get("changed_at"), zone),
        )
        for row in rows
    ]

    return RecentLibraryAdditionsResponse(
        media_type=media_type,
        days=days,
        count=len(items),
        items=items,
    )


def list_agent_users(
    *,
    username: Optional[str] = None,
    friendly_name: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
) -> AgentUsersResponse:
    if not 1 <= limit <= 1000 or offset < 0:
        raise HTTPException(status_code=400, detail="Invalid user pagination")
    sql = """
        SELECT
            username,
            friendly_name
        FROM users_v
        WHERE username IS NOT NULL
    """
    params: list[object] = []

    if username:
        sql += " AND username ILIKE %s"
        params.append(f"%{username}%")
    if friendly_name:
        sql += " AND friendly_name ILIKE %s"
        params.append(f"%{friendly_name}%")

    sql += " ORDER BY username ASC LIMIT %s OFFSET %s"
    params.extend([limit + 1, offset])

    with _get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    items = [
        AgentUser(
            username=row["username"],
            friendly_name=row.get("friendly_name"),
        )
        for row in rows
    ]
    next_offset = offset + limit if len(items) > limit else None
    items = items[:limit]
    return AgentUsersResponse(count=len(items), items=items, next_offset=next_offset)


def get_agent_watch_history(
    *,
    user: Optional[str] = None,
    limit: int = WATCH_HISTORY_DEFAULT_LIMIT,
    engaged_only: bool = False,
    offset: int = 0,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    include_metadata: bool = False,
    player: Optional[str] = None,
    platform: Optional[str] = None,
    device: Optional[str] = None,
) -> WatchHistoryResponse:
    if not 1 <= limit <= WATCH_HISTORY_MAX_LIMIT or offset < 0:
        raise HTTPException(status_code=400, detail="Invalid watch-history pagination")

    def utc_bound(value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    since, until = utc_bound(since), utc_bound(until)
    if since is not None and until is not None and since >= until:
        raise HTTPException(status_code=400, detail="since must be earlier than until")

    metadata_columns = ", summary, rating, year, genres, actors, directors" if include_metadata else ""
    sql = f"""
        SELECT
            h.watch_id AS watch_id,
            username,
            friendly_name,
            rating_key,
            watched_at,
            played_duration,
            media_duration,
            percent_complete,
            engaged,
            media_type,
            show_title,
            title,
            season_number,
            episode_number,
            p.player, p.platform, p.product, p.device, p.platform_version, p.product_version
            {metadata_columns}
        FROM watch_history_enriched_v h
        LEFT JOIN watch_history_playback_v p ON p.watch_id = h.watch_id
    """

    conditions: list[str] = []
    params: list[object] = []

    if user:
        conditions.append("username = %s")
        params.append(user)
    if engaged_only:
        conditions.append("engaged = TRUE")
    if since is not None:
        conditions.append("watched_at >= %s")
        params.append(since)
    if until is not None:
        conditions.append("watched_at < %s")
        params.append(until)

    for column, value in (("player", player), ("platform", platform), ("device", device)):
        if value is not None:
            conditions.append(f"p.{column} = %s")
            params.append(value)

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)

    sql += " ORDER BY watched_at DESC NULLS LAST, watch_id DESC LIMIT %s OFFSET %s"
    params.extend([limit + 1, offset])

    connection = None
    try:
        dsn = os.getenv("WATCH_HISTORY_DATABASE_URL")
        connection = restricted_connection(dsn, "plexintel_history_login", cursor_factory=RealDictCursor) if dsn else _get_conn()
        if dsn:
            connection.set_session(readonly=True)
        with connection as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
    except Exception as exc:
        import uuid
        incident = uuid.uuid4().hex[:12]
        logger.error("History query failed incident=%s exception_class=%s sqlstate=%s",
                     incident, type(exc).__name__, getattr(exc, "pgcode", None))
        raise HTTPException(
            status_code=500,
            detail={"message": "Watch history is temporarily unavailable", "incident": incident},
        ) from None
    finally:
        if connection is not None and hasattr(connection, "close"):
            connection.close()

    next_offset = offset + limit if len(rows) > limit else None
    rows = rows[:limit]
    if include_metadata:
        items = [WatchHistoryItem(**{**row, "rating": normalize_float(row.get("rating"))}) for row in rows]
    else:
        items = [CompactWatchHistoryItem(**row) for row in rows]
    return WatchHistoryResponse(
        next_offset=next_offset,
        user=user,
        engaged_only=engaged_only,
        count=len(items),
        results=items,
    )


def get_agent_self_user(user, *, username=None, friendly_name=None):
    connection = _get_conn()
    try:
        with connection as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT username, friendly_name FROM users_v WHERE username = %s", (user,))
                rows = cur.fetchall()
    finally:
        if hasattr(connection, "close"):
            connection.close()
    items = [AgentUser(**row) for row in rows if
             (not username or username.casefold() in row['username'].casefold()) and
             (not friendly_name or friendly_name.casefold() in (row.get('friendly_name') or '').casefold())]
    return AgentUsersResponse(count=len(items), items=items, next_offset=None)
