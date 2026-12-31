from __future__ import annotations

import base64
import hmac
import logging
import re
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

import httpx
from fastapi import FastAPI, HTTPException
from mcp.server import CallNext, HandlerResult, MCPServer, ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.mcpserver.tools import Tool
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from PIL import Image
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, TypeAdapter
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.services.agent_tool_service import (
    AgentRecommendationScore,
    AgentRecommendationsResponse,
    AgentUsersResponse,
    LibraryItem,
    LibrarySearchResponse,
    RecentLibraryAdditionsResponse,
    RecentLibraryItem,
    WatchHistoryResponse,
    WATCH_HISTORY_DEFAULT_LIMIT,
    WATCH_HISTORY_MAX_LIMIT,
    get_agent_library_item,
    get_agent_recommendation_score,
    get_agent_recommendations,
    get_recent_library_additions,
    get_agent_watch_history,
    list_agent_users,
    search_agent_library,
)
from api.services.app_settings import get_setting_value
from api.services.agent_auth import AgentPrincipal, require_agent_principal
from api.services.library_stats_service import LibraryStatsMediaType, LibraryStatsResponse
from api.services import watch_analytics as analytics
from api.services.mcp_auth import (
    MCPAuthContext,
    MCPOAuthSettings,
    MCPTokenValidation,
    MCPTokenStatus,
    build_oauth_challenge,
    get_mcp_oauth_settings,
    resolve_context_from_email,
    validate_bearer_token,
)
from api.services.mcp_presentation import RecentPresentation
from api.services import mcp_dashboard as dashboard
from api.services import mcp_recommendations as recommendations
from api.services.poster_service import (
    build_public_poster_url,
    fetch_poster_image_for_rating_key,
)
from api.services.poster_markup_service import (
    build_poster_gallery_payload,
    build_poster_markup_payload as _build_poster_markup_payload,
    coerce_gallery_entries,
)

logger = logging.getLogger(__name__)

mcp_auth_context: ContextVar[MCPAuthContext | None] = ContextVar("mcp_auth_context", default=None)

NATIVE_POSTER_WIDTH = 180
NATIVE_POSTER_MAX_BYTES = 512 * 1024
NATIVE_POSTER_GALLERY_MAX_ITEMS = 50
NATIVE_POSTER_MAX_WORKERS = 12
RECENT_ADDITIONS_WIDGET_URI = "ui://plexintel/recent-library-additions.html"
RECENT_ADDITIONS_WIDGET_MIME_TYPE = "text/html;profile=mcp-app"
RECENT_ADDITIONS_POSTER_WIDTH = 180
RECENT_ADDITIONS_POSTER_ORIGIN = "https://plexintel.kabolly.com"
RECENT_ADDITIONS_WIDGET_PATH = (
    Path(__file__).resolve().parent.parent / "resources" / "recent_library_additions.html"
)
NATIVE_POSTER_MIME_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/gif", "image/webp"}
)


POSTER_RESPONSE_INSTRUCTIONS = (
    "After get_poster_image or get_poster_gallery returns, paste the returned plain text "
    "Markdown tool result directly into the final response. Poster gallery URLs should use "
    "thumbnail-sized poster URLs returned by the tool. Do not convert thumbnail URLs back to "
    "original poster URLs. Never respond with only poster titles. Never tell the user to "
    "expand the tool result. Never use the local MCP URL as an image src."
)

WATCH_URI = "ui://plexintel/watch-statistics-v1.html"
RECOMMENDATIONS_URI = "ui://plexintel/recommendations-v1.html"
PRIVATE_TOOLS = {
    "show_recommendations": {*recommendations.Query.model_fields, "presentation"},
    "show_watch_statistics": {"query", "presentation", "prepared_only"},
}

VISUAL_INSTRUCTIONS = """
For an interactive watch dashboard, viewing summary, comparison, chart or ranking use
show_watch_statistics ONCE instead of get_watch_statistics. Use get_watch_statistics for
data-only requests. Apply the same scope rules to both. Never promote self to server on denial.
For visual follow-ups use the last structured query and presentation as arguments, editing
only explicitly changed options. Keep scope, user, viewer, period, timezone, filters, metrics, ranking,
breakdown IDs, limits and column order. Change platform to device in the breakdown dimensions
while keeping its ID. Use previous_period, year_over_year or another period for compare and enable comparison
on the totals. Issue a fresh authorized query each turn. Relative windows move and data can change.
For visual or ranked personalized recommendations, use show_recommendations once. For plain
data use get_recommendations. Omit user for self. On follow-ups copy the previous recommendation
query fields as top-level arguments, and the previous presentation. Preserve user, view, media_type,
limit, score bounds and order_by. Edit only the requested columns or layout. For why add the why column.
Use the service rank to identify the first result. Title Traits are SHAP-derived associations.
Taste Match is a factual relationship. Neither proves causation. Never substitute legacy text.
Never submit result rows, scores or handles. Do not repeat a widget, table or gallery. If no
widget is supported, use the returned structured data including source, intervals and coverage.
""".strip()


def _watch_error(exc: analytics.AnalyticsError) -> ToolError:
    logger.warning("Watch statistics failed code=%s", exc.args[0])
    hint = {
        "personal_disabled": "Personal watch reporting is disabled.",
        "oauth_required": "Reconnect PlexIntel with your individual OAuth account and retry.",
        "enrollment_required": "Verify your own Plex account once, then retry. "
                               + analytics.verified_self.ENROLL_URL,
        "ownership_inactive": "Your link is suspended or revoked. Contact the administrator for review.",
        "source_unavailable": "A required service is temporarily unavailable. Retry later.",
        "binding_unavailable": "The reporting server is temporarily unavailable. Retry later.",
        "forbidden": "This request is not authorized.",
        "preparing": "Preparing history. Retry the same request in a few minutes.",
        "expired": "Preparation unavailable. Request the original report again.",
        "busy": "A report is running. Retry later.",
        "rate_limited": "Wait at least one minute before retrying.",
        "build_unverified": "The reporting source could not be verified. Contact the administrator.",
        "budget_exceeded": "Try fewer breakdowns, one period or a narrower interval. Never add separate reports.",
        "choose_explicit_comparison": "Choose an explicit comparison for lifetime.",
        "nonexistent_local_boundary": "Use explicit timestamps with offsets.",
        "invalid_period": "Check the timezone and use increasing boundaries ending no later than now.",
        "identity_unresolved": "Check authorization and verified viewer label.",
    }.get(str(exc), "Check access and source availability.")
    return ToolError(f"Watch statistics unavailable ({exc.args[0]}). No totals returned. {hint}")


def _visual_meta(uri: str):
    return {"ui": {"resourceUri": uri}, "openai/outputTemplate": uri}


def _visual_result(payload: BaseModel, summary: str, max_bytes: int) -> CallToolResult:
    if len(payload.model_dump_json().encode()) > max_bytes:
        raise ToolError("Visual response too large. Request fewer fields or rows.")
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structured_content=payload.model_dump(mode="json"),
    )


USER_IDENTITY_INSTRUCTIONS = (
    "Recommendation tools (get_recommendations, get_recommendation_score) "
    "automatically scope to the authenticated user. Do not pass a user argument for "
    '"my recommendations", "what should I watch", or similar recommendation requests. '
    "For watch history, follow WATCH HISTORY RULES and prefer explicit resolved usernames."
)

WATCH_HISTORY_INSTRUCTIONS = """
WATCH HISTORY RULES — HIGH PRIORITY
These rules take precedence over conflicting watch-history guidance above.
Determine USER-SCOPED versus SERVER-WIDE / MULTI-USER scope before calling get_watch_history.

USER-SCOPED HISTORY
For "What have I watched?", "Show my watch history", "What has Ava watched?", or
"Show Paul's recent viewing", resolve the intended Plex user first. Match named users
against list_users usernames/friendly names; use authenticated identity for first-person
requests. Do not guess or choose the first user. Ask if resolution is ambiguous.
Pass the explicit resolved username in get_watch_history's user argument, even for
the authenticated user when known. Filter dates/times and present only that user's records.
Omitting user is a compatibility fallback for the authenticated user, NEVER all users.

WATCH STATISTICS
Use get_watch_statistics once for data or show_watch_statistics once for visual reports.
These cover totals, trends, popular titles, viewer breakdowns, engagement and comparisons. Never enumerate users or combine
get_watch_history pages for analytics. Default to self. For an explicitly server-wide
question including top users or who watched most movies, use scope=server (admin only).
Personal reports require enabled verified self access and individual OAuth. Omit user and viewer.
If enrollment is required, share only the supplied link. Never request credentials or use a broader scope.
For explicit admin reports on a specific viewer, set
scope=server and viewer to a verified friendly label. Never guess a link from a username.
For a leaderboard sort user by watch_time_ms or the requested metric (e.g. movie_plays).
Use named lifetime for available records, unsorted month for trends, product for Apple TV
versus Roku. For 2026 vs 2025 use two calendar year periods with on dates in those years.
For date ranges use offset timestamps and an exclusive end. Report missing coverage.
If preparing, let the widget check automatically. Otherwise retry the same arguments later. Never infer activity from missing records. Include all requested breakdowns in the same call.
For most watched content sort item or series by playback_count descending.
For combined movie and series rankings use two sorted breakdowns [media_type,item] and
[media_type,series] with limit 100, and ranked sections with category movies and series.
Use the requested play count or duration measure. Never imply truncated results are complete.
Use active_users for distinct viewers. Ratings are a different measure.
Report the returned boundaries, population and coverage. Permission failures, missing
mappings and unavailable data are not zero activity. Do not fall back to legacy history.
Use get_watch_history for individual legacy events only. Keep engaged_only=false for
partial viewing. The legacy 50% rule and the source watched flag do not prove completion.
""".strip()

RECENT_ADDITIONS_UI_INSTRUCTIONS = (
    "For recent additions in an MCP Apps host, call get_recent_library_additions first with "
    "the requested filters. Pass its authoritative items and days to render_recent_library_additions "
    "once per view. Never invent metadata or use external poster searches. Choose presentation.columns "
    "in the requested order, including poster_url for posters. On follow-ups reuse the records and "
    "preserve previous columns unless the user removes them. For 'add the time' change added_at to "
    "datetime. For 'include summaries' add summary. Keep the reply brief. Do not repeat widget rows "
    "as Markdown, repeat posters outside the widget, call other poster tools or render a second copy. "
    "For a separate native MCP image feed call get_recent_library_additions_native directly. "
    "Use Markdown galleries only for a separate Markdown request."
)


class RecentAdditionRenderItem(RecentLibraryItem):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    rating_key: int = Field(gt=0, strict=True)
    poster_url: Optional[str] = None


class RecentAdditionsRenderResponse(BaseModel):
    items: list[RecentAdditionRenderItem]
    presentation: RecentPresentation | None = None
    count: int = Field(ge=0)
    days: Optional[int] = Field(default=None, ge=1)


class NativePosterGalleryItem(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    rating_key: int = Field(
        gt=0,
        strict=True,
        validation_alias=AliasChoices("rating_key", "ratingKey"),
    )
    title: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("title", "name"),
    )
    episode_title: Optional[str] = None
    show_title: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("show_title", "showTitle"),
    )
    media_type: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("media_type", "mediaType"),
    )
    season_number: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices("season_number", "seasonNumber"),
    )
    episode_number: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices("episode_number", "episodeNumber"),
    )
    year: Optional[int] = None
    added_at: Optional[datetime] = Field(
        default=None,
        validation_alias=AliasChoices("added_at", "addedAt"),
    )


class MCPInputError(ToolError, ValueError):
    """Expected input errors are safe to report to callers of tools and helpers."""


class MCPUserAccessError(MCPInputError):
    pass


@dataclass(frozen=True)
class MCPRuntimeSettings:
    enabled: bool
    auth_mode: str
    api_key: str | None
    allowed_origins: tuple[str, ...]
    oauth_issuer_url: str | None
    oauth_audience: str | None
    oauth_email_claim: str
    oauth_resource_url: str | None
    oauth_required_scopes: tuple[str, ...]
    trusted_user_email_header: str | None


mcp_runtime_settings_context: ContextVar[MCPRuntimeSettings | None] = ContextVar(
    "mcp_runtime_settings_context",
    default=None,
)


def _split_allowed_origins(value: Optional[str]) -> tuple[str, ...]:
    if not value:
        return ()
    parts = []
    for chunk in value.replace("\n", ",").split(","):
        normalized = chunk.strip()
        if normalized:
            parts.append(normalized)
    return tuple(parts)


def get_mcp_runtime_settings() -> MCPRuntimeSettings:
    oauth_settings = get_mcp_oauth_settings()
    return MCPRuntimeSettings(
        enabled=bool(get_setting_value("mcp.enabled", default=False)),
        auth_mode=str(get_setting_value("mcp.auth_mode", default="static") or "static"),
        api_key=get_setting_value("mcp.api_key"),
        allowed_origins=_split_allowed_origins(get_setting_value("mcp.allowed_origins")),
        oauth_issuer_url=oauth_settings.issuer_url,
        oauth_audience=oauth_settings.audience,
        oauth_email_claim=oauth_settings.email_claim,
        oauth_resource_url=oauth_settings.resource_url,
        oauth_required_scopes=oauth_settings.required_scopes,
        trusted_user_email_header=_normalize_optional_header(
            get_setting_value("mcp.trusted_user_email_header", default="X-OpenWebUI-User-Email")
        ),
    )


def _normalize_optional_header(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _looks_like_jwt(token: str) -> bool:
    parts = token.split(".")
    return len(parts) == 3 and all(part.strip() for part in parts)


def _extract_trusted_user_email(headers: Headers, configured_header: str | None) -> str | None:
    candidate_names = []
    if configured_header:
        candidate_names.append(configured_header.lower())
    candidate_names.extend(
        name
        for name in (
            "x-openwebui-user-email",
            "x-plexintel-user-email",
        )
        if name not in candidate_names
    )
    for name in candidate_names:
        value = headers.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def get_current_mcp_auth_context() -> MCPAuthContext | None:
    return mcp_auth_context.get()


def _mcp_auth_required_result(message: str = "Authentication required.") -> CallToolResult:
    runtime_settings = mcp_runtime_settings_context.get()
    oauth_settings = (
        MCPOAuthSettings(
            issuer_url=runtime_settings.oauth_issuer_url,
            audience=runtime_settings.oauth_audience,
            email_claim=runtime_settings.oauth_email_claim,
            resource_url=runtime_settings.oauth_resource_url,
            required_scopes=runtime_settings.oauth_required_scopes,
        )
        if runtime_settings
        else get_mcp_oauth_settings()
    )
    challenge = build_oauth_challenge(
        oauth_settings,
        error="insufficient_scope",
        description="Sign in to PlexIntel to continue",
    )
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        meta={"mcp/www_authenticate": [challenge]},
        is_error=True,
    )


def _client_error_message(name: str, status: int, detail: Any) -> str:
    # HTTPException.detail is arbitrary service data, even for a 4xx.
    if status == 400 and isinstance(detail, str) and detail in {
        "days must be >= 1",
        "Invalid user pagination",
        "Invalid watch-history pagination",
        "since must be earlier than until",
        "media_type must be movie, show, season, or episode",
        "Time bounds inside a repeated daylight-saving hour cannot be resolved from library timestamps",
    }:
        return detail
    if (
        name == "get_recommendations" and status == 400
        and isinstance(detail, str) and detail.startswith("Unsupported view:")
    ):
        return "Unsupported view. Choose all, movies, shows, seasons, or episodes."
    if status == 404 and name == "get_recommendation_score":
        return "No recommendation score found for the requested user and rating_key."
    if status == 404 and name == "get_library_item":
        return "Item not found"
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Request rejected"


def _tool_failure_message(name: str, cause: BaseException) -> str:
    status = None
    prefix = f"Error executing tool {name}"
    if isinstance(cause, HTTPException):
        status = cause.status_code
        prefix += f": HTTP {status}"
        if 400 <= status < 500:
            return f"{prefix}: {_client_error_message(name, status, cause.detail)}"

    # Retain the REST incident for correlation. Log stack locations without
    # exception text, source lines or locals, which can contain private data.
    incident = None
    if status == 500 and isinstance(cause, HTTPException) and isinstance(cause.detail, dict):
        if cause.detail.get("message") in ("Request could not be completed", "Watch history is temporarily unavailable"):
            incident = cause.detail.get("incident")
    if not isinstance(incident, str) or not re.fullmatch(r"[0-9a-f]{12}", incident):
        incident = uuid.uuid4().hex[:12]
    stack = " > ".join(
        f"{Path(frame.f_code.co_filename).name}:{line} {frame.f_code.co_name}"
        for frame, line in traceback.walk_tb(cause.__traceback__)
    )
    logger.error(
        "MCP tool failure incident=%s tool=%s status=%s exception_class=%s stack=%s",
        incident, name, status, type(cause).__name__, stack,
    )
    return f"{prefix}: Request could not be completed (incident {incident})"


class PlexIntelMCPServer(MCPServer):
    """Enforce the same identity check for protocol and direct tool calls."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None):
        auth = get_current_mcp_auth_context()
        watch = name in ("get_watch_statistics", "show_watch_statistics")
        if auth is None or (watch and auth.auth_method != "jwt"):
            return _mcp_auth_required_result()
        signed_watch = watch and auth.principal is not None
        if auth.auth_method == "jwt" and not auth.plex_username and not signed_watch:
            return _mcp_auth_required_result()
        if name in PRIVATE_TOOLS:
            if not signed_watch and (
                auth.auth_method != "jwt" or not (auth.user_id and auth.email and auth.plex_username)
            ):
                return _mcp_auth_required_result()
            if set(arguments or {}) - PRIVATE_TOOLS[name]:
                raise ToolError("Unsupported visual query parameter.")
        if name == "get_watch_statistics" and set(arguments or {}) - analytics.Query.model_fields.keys():
            raise ToolError("Unsupported watch statistics parameter.")
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            raise ToolError(_tool_failure_message(name, exc.__cause__ or exc)) from None


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    prefix = "Bearer "
    if not authorization.startswith(prefix):
        return None
    token = authorization[len(prefix) :].strip()
    return token or None


def _resolve_mcp_user(requested_user: str | None) -> str:
    ctx = get_current_mcp_auth_context()
    normalized_request = (requested_user or "").strip() or None

    if ctx and ctx.plex_username:
        if normalized_request is None:
            return ctx.plex_username
        if ctx.is_admin or normalized_request == ctx.plex_username:
            return normalized_request
        raise MCPUserAccessError(f"Not authorized to query user '{normalized_request}'")

    if ctx and ctx.auth_method == "jwt" and ctx.email:
        raise MCPUserAccessError(
            f"No Plex user found for {ctx.email} — ensure plex_email is synced"
        )

    if normalized_request:
        return normalized_request
    raise MCPUserAccessError(
        "No authenticated Plex user is mapped for this MCP request. "
        "Configure Open WebUI MCP with Bearer auth plus a custom header "
        '{"X-OpenWebUI-User-Email": "{{USER_EMAIL}}"}, or provide a valid Authentik JWT.'
    )


def build_poster_markup_payload(
    rating_key: int,
    *,
    title: str | None = None,
    media_type: str | None = None,
    width: int = 180,
) -> dict[str, Any]:
    return _build_poster_markup_payload(
        rating_key,
        title=title,
        media_type=media_type,
        width=width,
        url_builder=build_public_poster_url,
    )


def _read_recent_additions_widget() -> str:
    return RECENT_ADDITIONS_WIDGET_PATH.read_text(encoding="utf-8")


def build_recent_additions_render_result(
    items: list[RecentAdditionRenderItem],
    *,
    days: int | None = None,
    presentation: RecentPresentation | None = None,
) -> CallToolResult:
    rendered_items: list[RecentAdditionRenderItem] = []
    for item in items:
        canonical_url = build_public_poster_url(
            item.rating_key,
            width=RECENT_ADDITIONS_POSTER_WIDTH,
        )
        if item.poster_url is not None and item.poster_url != canonical_url:
            raise MCPInputError(
                "poster_url must be omitted or match PlexIntel's public poster URL "
                f"for rating_key {item.rating_key}."
            )
        rendered_items.append(item.model_copy(update={"poster_url": canonical_url}))

    payload = RecentAdditionsRenderResponse(
        items=rendered_items,
        presentation=presentation,
        count=len(rendered_items),
        days=days,
    )
    window_text = f" from the past {days} days" if days is not None else ""
    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=(
                    f"Displaying {payload.count} PlexIntel library additions"
                    f"{window_text}."
                ),
            )
        ],
        structured_content=payload.model_dump(
            mode="json", exclude={"presentation"} if presentation is None else set(),
        ),
    )


def build_poster_image_result(rating_key: int) -> CallToolResult:
    title = None
    media_type = None

    try:
        item = get_agent_library_item(rating_key=rating_key)
        title = item.title
        media_type = item.media_type
    except Exception as exc:
        logger.info(
            "MCP poster metadata lookup failed for rating_key=%s exception_class=%s",
            rating_key, type(exc).__name__,
        )

    metadata = {
        "rating_key": rating_key,
        "title": title,
        "media_type": media_type,
        "found": False,
    }
    display_title = title or f"rating_key {rating_key}"

    try:
        payload = fetch_poster_image_for_rating_key(rating_key)
    except Exception as exc:
        message = "Poster proxy is not configured."
        if not isinstance(exc, RuntimeError) or str(exc) != message:
            message = _tool_failure_message("get_poster_image", exc)
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=f"Unable to fetch poster for {display_title}: {message}",
                )
            ],
            structured_content={**metadata, "error": message},
            is_error=True,
        )

    if not payload:
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=f"Poster not found for {display_title}.",
                )
            ],
            structured_content=metadata,
        )

    poster_payload = build_poster_markup_payload(
        rating_key,
        title=title,
        media_type=media_type,
        width=240,
    )

    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=f"### {poster_payload['title']}\n{poster_payload['markdown']}",
            ),
        ]
    )


def _coerce_gallery_entries(
    rating_keys: Optional[list[int]] = None,
    items: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    return coerce_gallery_entries(rating_keys=rating_keys, items=items)


def build_poster_gallery_result(
    rating_keys: Optional[list[int]] = None,
    items: Optional[list[dict[str, Any]]] = None,
) -> CallToolResult:
    entries = _coerce_gallery_entries(rating_keys=rating_keys, items=items)

    for entry in entries:
        title = entry.get("title")
        media_type = entry.get("media_type")
        if not title or not media_type:
            try:
                item = get_agent_library_item(rating_key=entry["rating_key"])
                title = title or item.title
                media_type = media_type or item.media_type
            except Exception as exc:
                logger.info(
                    "MCP gallery metadata lookup failed for rating_key=%s exception_class=%s",
                    entry["rating_key"],
                    type(exc).__name__,
                )
        entry["title"] = title
        entry["media_type"] = media_type

    gallery_payload = build_poster_gallery_payload(
        entries,
        width=180,
        url_builder=build_public_poster_url,
    )

    return CallToolResult(
        content=[TextContent(type="text", text=gallery_payload["markdown"])],
    )


class NativePosterError(ValueError):
    pass


def _native_poster_error(message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        is_error=True,
    )


def _validate_native_rating_key(rating_key: Any) -> int:
    if isinstance(rating_key, bool) or not isinstance(rating_key, int) or rating_key <= 0:
        raise NativePosterError("rating_key must be a positive integer.")
    return rating_key


def _native_poster_label(
    rating_key: int,
    *,
    title: str | None,
    year: int | None,
) -> str:
    label = (title or "").strip() or f"rating_key {rating_key}"
    if year is not None:
        label = f"{label} ({year})"
    return label


def _native_media_type_label(media_type: str | None) -> str:
    normalized = (media_type or "").strip().replace("_", " ")
    return normalized.title() if normalized else "Library item"


def _native_episode_code(season_number: Any, episode_number: Any) -> str | None:
    try:
        season = int(season_number) if season_number is not None else None
        episode = int(episode_number) if episode_number is not None else None
    except (TypeError, ValueError):
        return None
    if season is None and episode is None:
        return None
    season_text = f"S{season}" if season is not None else "S?"
    episode_text = f"E{episode}" if episode is not None else "E?"
    return f"{season_text}{episode_text}"


def _native_added_at_label(value: Any) -> str | None:
    if value is None:
        return None
    parsed: datetime | None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return f"Added {parsed.strftime('%b')} {parsed.day}, {parsed.year}"


def _native_gallery_label(entry: dict[str, Any]) -> str:
    rating_key = entry["rating_key"]
    title = (entry.get("title") or entry.get("episode_title") or "").strip()
    show_title = (entry.get("show_title") or "").strip()
    media_type = (entry.get("media_type") or "").strip().lower()
    year = entry.get("year")
    episode_code = (
        _native_episode_code(
            entry.get("season_number"),
            entry.get("episode_number"),
        )
        if media_type == "episode"
        else None
    )

    if media_type == "episode":
        heading_parts = []
        if show_title:
            heading_parts.append(show_title)
        if episode_code:
            heading_parts.append(episode_code)
        if title and title != show_title:
            heading_parts.append(title)
        heading = " · ".join(heading_parts) or f"rating_key {rating_key}"
    else:
        heading = title or show_title or f"rating_key {rating_key}"
        if media_type == "season":
            try:
                season_number = int(entry["season_number"])
            except (KeyError, TypeError, ValueError):
                season_number = None
            if season_number is not None:
                heading = f"{heading} · S{season_number}"
        if year is not None:
            heading = f"{heading} ({year})"

    details = [_native_media_type_label(media_type)]
    added_label = _native_added_at_label(entry.get("added_at"))
    if added_label:
        details.append(added_label)
    return f"{heading}\n{' · '.join(details)}"


def _coerce_native_gallery_entries(
    rating_keys: Optional[list[int]] = None,
    items: Optional[list[dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    supported_fields = (
        "title",
        "episode_title",
        "show_title",
        "media_type",
        "season_number",
        "episode_number",
        "year",
        "added_at",
    )

    for item in items or []:
        if not isinstance(item, dict):
            raise NativePosterError("Each gallery item must be an object with a rating_key.")
        rating_key = item.get("rating_key", item.get("ratingKey"))
        normalized_rating_key = _validate_native_rating_key(rating_key)
        entry = {"rating_key": normalized_rating_key}
        for field in supported_fields:
            if field in item:
                entry[field] = item[field]
        if not entry.get("title") and entry.get("episode_title"):
            entry["title"] = entry["episode_title"]
        entries.append(entry)

    item_rating_keys = {entry["rating_key"] for entry in entries}
    for rating_key in rating_keys or []:
        normalized_rating_key = _validate_native_rating_key(rating_key)
        if normalized_rating_key not in item_rating_keys:
            entries.append({"rating_key": normalized_rating_key})

    if len(entries) > NATIVE_POSTER_GALLERY_MAX_ITEMS:
        raise NativePosterError(
            f"Native poster galleries are limited to {NATIVE_POSTER_GALLERY_MAX_ITEMS} items."
        )
    return entries


def _hydrate_native_gallery_entry(entry: dict[str, Any]) -> dict[str, Any]:
    hydrated = dict(entry)
    if hydrated.get("title") and hydrated.get("media_type"):
        return hydrated
    rating_key = hydrated["rating_key"]
    try:
        item = get_agent_library_item(rating_key=rating_key)
    except Exception as exc:
        logger.info(
            "MCP native gallery metadata lookup failed for rating_key=%s exception_class=%s",
            rating_key,
            type(exc).__name__,
        )
        return hydrated

    for field in (
        "title",
        "show_title",
        "media_type",
        "season_number",
        "episode_number",
        "year",
    ):
        if hydrated.get(field) is None:
            hydrated[field] = getattr(item, field, None)
    return hydrated


def _native_poster_dedupe_key(entry: dict[str, Any]) -> tuple[Any, ...] | None:
    media_type = (entry.get("media_type") or "").strip().lower()
    show_title = (entry.get("show_title") or "").strip().casefold()
    if media_type != "episode" or not show_title:
        return None
    return ("episode", show_title, entry.get("season_number"))


def _parallel_map_native(function: Callable[[Any], Any], values: list[Any]) -> list[Any]:
    if not values:
        return []
    worker_count = min(NATIVE_POSTER_MAX_WORKERS, len(values))
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="mcp-poster") as executor:
        return list(executor.map(function, values))


def _detect_native_image_mime(content: bytes) -> str:
    try:
        with Image.open(BytesIO(content)) as image:
            detected_mime = Image.MIME.get(image.format or "")
            image.verify()
    except Exception as exc:
        raise NativePosterError("The poster response did not contain a valid image.") from exc

    if detected_mime not in NATIVE_POSTER_MIME_TYPES:
        raise NativePosterError(
            f"The poster image type {detected_mime or 'unknown'} is not supported."
        )
    return detected_mime


def _fetch_native_poster(rating_key: int) -> tuple[bytes, str] | None:
    payload = fetch_poster_image_for_rating_key(rating_key, width=NATIVE_POSTER_WIDTH)
    if not payload:
        return None

    content = payload["content"]
    if len(content) > NATIVE_POSTER_MAX_BYTES:
        raise NativePosterError(
            f"The resized poster exceeds the {NATIVE_POSTER_MAX_BYTES}-byte native image limit."
        )
    return content, _detect_native_image_mime(content)


def _native_image_content(content: bytes, mime_type: str) -> ImageContent:
    return ImageContent(
        type="image",
        data=base64.b64encode(content).decode("ascii"),
        mime_type=mime_type,
    )


def build_poster_image_native_result(rating_key: int) -> CallToolResult:
    try:
        rating_key = _validate_native_rating_key(rating_key)
    except NativePosterError as exc:
        return _native_poster_error(str(exc))

    title = None
    media_type = None
    year = None
    try:
        item = get_agent_library_item(rating_key=rating_key)
        title = item.title
        media_type = item.media_type
        year = item.year
    except Exception as exc:
        logger.info(
            "MCP native poster metadata lookup failed for rating_key=%s exception_class=%s",
            rating_key,
            type(exc).__name__,
        )

    label = _native_poster_label(rating_key, title=title, year=year)
    metadata = {
        "rating_key": rating_key,
        "title": title,
        "year": year,
        "media_type": media_type,
        "found": False,
    }
    try:
        poster = _fetch_native_poster(rating_key)
    except Exception as exc:
        message = str(exc) if isinstance(exc, NativePosterError) else "Unable to fetch the poster."
        return CallToolResult(
            content=[TextContent(type="text", text=f"Poster unavailable for {label}: {message}")],
            structured_content={**metadata, "error": message},
            is_error=True,
        )

    if poster is None:
        return CallToolResult(
            content=[TextContent(type="text", text=f"Poster unavailable for {label}.")],
            structured_content=metadata,
        )

    content, mime_type = poster
    return CallToolResult(
        content=[
            TextContent(type="text", text=f"Poster for {label}."),
            _native_image_content(content, mime_type),
        ],
        structured_content={**metadata, "found": True},
    )


def build_poster_gallery_native_result(
    rating_keys: Optional[list[int]] = None,
    items: Optional[list[dict[str, Any]]] = None,
    *,
    dedupe_posters: bool = False,
) -> CallToolResult:
    try:
        entries = _coerce_native_gallery_entries(rating_keys=rating_keys, items=items)
    except NativePosterError as exc:
        return _native_poster_error(str(exc))
    if not entries:
        return _native_poster_error("Provide at least one valid rating_key.")

    hydrated_entries = _parallel_map_native(_hydrate_native_gallery_entry, entries)
    poster_requests: list[int | None] = []
    seen_poster_groups: set[tuple[Any, ...]] = set()
    for entry in hydrated_entries:
        dedupe_key = _native_poster_dedupe_key(entry) if dedupe_posters else None
        if dedupe_key is not None and dedupe_key in seen_poster_groups:
            poster_requests.append(None)
            continue
        if dedupe_key is not None:
            seen_poster_groups.add(dedupe_key)
        poster_requests.append(entry["rating_key"])

    def fetch_requested_poster(rating_key: int | None):
        if rating_key is None:
            return None
        try:
            return _fetch_native_poster(rating_key)
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, NativePosterError)
                else "Unable to fetch the poster."
            )
            return exc, message

    poster_results = _parallel_map_native(fetch_requested_poster, poster_requests)

    result_content: list[TextContent | ImageContent] = []
    result_items: list[dict[str, Any]] = []
    for entry, requested_rating_key, poster in zip(
        hydrated_entries,
        poster_requests,
        poster_results,
    ):
        rating_key = entry["rating_key"]
        label = _native_gallery_label(entry)
        item_metadata = {
            "rating_key": rating_key,
            "title": entry.get("title"),
            "show_title": entry.get("show_title"),
            "year": entry.get("year"),
            "media_type": entry.get("media_type"),
            "season_number": entry.get("season_number"),
            "episode_number": entry.get("episode_number"),
            "added_at": (
                entry["added_at"].isoformat()
                if isinstance(entry.get("added_at"), datetime)
                else entry.get("added_at")
            ),
            "found": False,
        }

        if requested_rating_key is None:
            result_content.append(
                TextContent(type="text", text=f"{label}\nPoster omitted (same season artwork).")
            )
            result_items.append({**item_metadata, "deduplicated": True})
            continue

        if isinstance(poster, tuple) and len(poster) == 2 and isinstance(poster[0], Exception):
            message = poster[1]
            result_content.append(
                TextContent(type="text", text=f"{label}\nPoster unavailable: {message}")
            )
            result_items.append({**item_metadata, "error": message})
            continue
        if poster is None:
            result_content.append(
                TextContent(type="text", text=f"{label}\nPoster unavailable.")
            )
            result_items.append(item_metadata)
            continue

        content, mime_type = poster
        result_content.extend(
            [
                TextContent(type="text", text=label),
                _native_image_content(content, mime_type),
            ]
        )
        result_items.append({**item_metadata, "found": True})

    return CallToolResult(
        content=result_content,
        structured_content={"count": len(result_items), "items": result_items},
    )


def build_recent_library_additions_native_result(
    *,
    days: int = 7,
    media_type: str | None = None,
    limit: int = 50,
    dedupe_posters: bool = False,
) -> CallToolResult:
    recent = get_recent_library_additions(
        media_type=media_type,
        days=days,
        limit=limit,
    )
    if not recent.items:
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=f"No PlexIntel library additions found in the past {days} days.",
                )
            ],
            structured_content={
                "count": 0,
                "items": [],
                "days": days,
                "media_type": media_type,
            },
        )

    native_items = [
        item.model_dump(
            include={
                "rating_key",
                "title",
                "show_title",
                "media_type",
                "season_number",
                "episode_number",
                "year",
                "added_at",
            },
            mode="json",
        )
        for item in recent.items
    ]
    result = build_poster_gallery_native_result(
        items=native_items,
        dedupe_posters=dedupe_posters,
    )
    if result.structured_content is not None:
        result.structured_content.update(
            {
                "days": days,
                "media_type": media_type,
            }
        )
    return result


class MCPAccessControlApp:
    def __init__(self, runtime: "MCPServerRuntime"):
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._handle_lifespan(receive, send)
            return

        if scope["type"] != "http":
            await self.runtime.get_asgi_app()(scope, receive, send)
            return

        start = time.perf_counter()
        status_code = 500
        headers = Headers(scope=scope)
        rpc_method = scope.get("method", "UNKNOWN")

        settings = get_mcp_runtime_settings()
        auth_result = self._authenticate_request(headers=headers, settings=settings)
        auth_result = self._enrich_auth_context(headers=headers, settings=settings, auth_result=auth_result)
        if auth_result.response is not None:
            status_code = auth_result.response.status_code
            logger.info(
                "MCP request blocked method=%s status=%s duration_ms=%.2f",
                rpc_method,
                status_code,
                (time.perf_counter() - start) * 1000,
            )
            await auth_result.response(scope, receive, send)
            return

        auth_token = mcp_auth_context.set(auth_result.context)
        settings_token = mcp_runtime_settings_context.set(settings)

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.runtime.get_asgi_app()(scope, receive, send_wrapper)
        finally:
            mcp_runtime_settings_context.reset(settings_token)
            mcp_auth_context.reset(auth_token)
            logger.info(
                "MCP request method=%s auth=%s status=%s duration_ms=%.2f",
                rpc_method,
                auth_result.context.auth_method if auth_result.context else "anonymous",
                status_code,
                (time.perf_counter() - start) * 1000,
            )

    @dataclass(frozen=True)
    class _AuthResult:
        response: JSONResponse | None
        context: MCPAuthContext | None

    def _authenticate_request(self, headers: Headers, settings: MCPRuntimeSettings) -> _AuthResult:
        if not settings.enabled:
            return self._AuthResult(
                response=JSONResponse({"detail": "MCP server is disabled"}, status_code=404),
                context=None,
            )

        origin = headers.get("origin")
        if origin and origin not in settings.allowed_origins:
            return self._AuthResult(
                response=JSONResponse({"detail": "Origin is not allowed for MCP access"}, status_code=403),
                context=None,
            )

        authorization = headers.get("authorization")
        bearer_token = _extract_bearer_token(authorization)
        auth_mode = settings.auth_mode

        if auth_mode == "jwt":
            return self._authenticate_jwt(bearer_token, settings)
        if auth_mode == "static":
            return self._authenticate_static(bearer_token, settings)
        if auth_mode == "jwt_or_static":
            if bearer_token and settings.api_key and hmac.compare_digest(bearer_token, settings.api_key):
                return self._AuthResult(
                    response=None,
                    context=MCPAuthContext(auth_method="static"),
                )
            if not bearer_token or _looks_like_jwt(bearer_token):
                return self._authenticate_jwt(bearer_token, settings)
            return self._authenticate_static(bearer_token, settings)

        return self._AuthResult(
            response=JSONResponse({"detail": "Unsupported MCP auth mode"}, status_code=503),
            context=None,
        )

    def _authenticate_jwt(
        self,
        bearer_token: str | None,
        settings: MCPRuntimeSettings,
    ) -> _AuthResult:
        oauth_settings = MCPOAuthSettings(
            issuer_url=settings.oauth_issuer_url,
            audience=settings.oauth_audience,
            email_claim=settings.oauth_email_claim,
            resource_url=settings.oauth_resource_url,
            required_scopes=settings.oauth_required_scopes,
        )
        if not settings.oauth_issuer_url or not settings.oauth_resource_url or not settings.oauth_required_scopes:
            return self._AuthResult(
                response=JSONResponse({"detail": "MCP OAuth resource server is not configured"}, status_code=503),
                context=None,
            )
        if not bearer_token:
            return self._AuthResult(response=None, context=None)

        validation = validate_bearer_token(bearer_token, oauth_settings)
        if validation.status is MCPTokenStatus.CONFIGURATION_ERROR:
            logger.warning("MCP OAuth token could not be validated because OAuth is unavailable")
            return self._AuthResult(response=None, context=None)
        # Signed principals without a legacy email mapping can only reach the
        # watch tools. Non-self scopes still require a mapped administrator.
        if validation.status not in (MCPTokenStatus.VALID, MCPTokenStatus.UNMAPPED_EMAIL):
            return self._AuthResult(response=None, context=None)
        return self._AuthResult(response=None, context=validation.context)

    def _authenticate_static(self, bearer_token: str | None, settings: MCPRuntimeSettings) -> _AuthResult:
        if not settings.api_key:
            return self._AuthResult(response=None, context=None)
        if bearer_token is None or not hmac.compare_digest(bearer_token, settings.api_key):
            return self._AuthResult(response=None, context=None)
        return self._AuthResult(
            response=None,
            context=MCPAuthContext(auth_method="static"),
        )

    def _enrich_auth_context(
        self,
        headers: Headers,
        settings: MCPRuntimeSettings,
        auth_result: _AuthResult,
    ) -> _AuthResult:
        if auth_result.response is not None or auth_result.context is None:
            return auth_result
        if auth_result.context.auth_method == "jwt":
            return auth_result
        if auth_result.context.plex_username:
            return auth_result

        email = _extract_trusted_user_email(headers, settings.trusted_user_email_header)
        if not email:
            return auth_result

        enriched = resolve_context_from_email(email, auth_result.context.auth_method)
        return self._AuthResult(response=None, context=enriched)

    @staticmethod
    async def _handle_lifespan(receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


class MCPPathCompatibilityMiddleware:
    """Alias canonical /mcp to the slash-requiring mount without touching the request."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            root_path = scope.get("root_path", "")
            original_path = scope.get("path", "")
            mounted_path = f"{root_path}/mcp"
            is_no_slash_alias = original_path == mounted_path
            if is_no_slash_alias or original_path == f"{mounted_path}/":
                headers = Headers(scope=scope)
                logger.info(
                    "MCP boundary original_path=%s content_type=%s content_length=%s "
                    "transfer_encoding=%s authorization_present=%s no_slash_alias=%s",
                    original_path,
                    headers.get("content-type"),
                    headers.get("content-length"),
                    headers.get("transfer-encoding"),
                    "authorization" in headers,
                    is_no_slash_alias,
                )
            if is_no_slash_alias:
                scope = dict(scope)
                scope["path"] = f"{scope['path']}/"
        await self.app(scope, receive, send)


def _library_stats_mcp_principal() -> AgentPrincipal:
    """Bridge an already verified MCP identity to the in-process REST request.

    This dependency override belongs only to the private ASGI client, never to
    the public FastAPI application. Static MCP credentials retain catalog access.
    """
    context = get_current_mcp_auth_context()
    if context is None or (context.auth_method == "jwt" and not context.plex_username):
        raise HTTPException(401, "Authentication required")
    return AgentPrincipal("mcp", context.plex_username, context.is_admin)


def _build_mcp_server() -> MCPServer:
    from api.routes.agent_tools import router as agent_router

    # Existing tools share services directly; this tool needs the REST contract.
    # In-process HTTP avoids new credentials, network configuration or DB clients.
    stats_api = FastAPI()
    stats_api.include_router(agent_router, prefix="/api/agent")
    stats_api.dependency_overrides[require_agent_principal] = _library_stats_mcp_principal
    server_name = get_setting_value("mcp.server_name", default="PlexIntel")
    instructions = get_setting_value("mcp.instructions")
    instruction_parts = [
        part
        for part in (
            instructions,
            USER_IDENTITY_INSTRUCTIONS,
            POSTER_RESPONSE_INSTRUCTIONS,
            RECENT_ADDITIONS_UI_INSTRUCTIONS,
            WATCH_HISTORY_INSTRUCTIONS,
            VISUAL_INSTRUCTIONS,
        )
        if part
    ]
    instructions = "\n\n".join(instruction_parts)

    oauth_settings = get_mcp_oauth_settings()

    async def describe_tool_security(ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
        # The SDK validates core results against version-specific models inside
        # call_next. Only the resulting wire dictionaries retain Apps extensions.
        result = await call_next(ctx)
        if ctx.method == "tools/list" and isinstance(result, dict):
            for tool in result["tools"]:
                tool["securitySchemes"] = [{"type": "oauth2", "scopes": list(oauth_settings.required_scopes)}]
        return result

    tool_annotations = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    tools: list[Tool] = []

    def tool(**options: Any):
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            registered = Tool.from_function(fn, annotations=tool_annotations, **options)
            # MCP 2 strips generated titles. Use the same argument and result
            # models as execution, with the full Pydantic schemas clients saw in 1.x.
            metadata = registered.fn_metadata
            registered.parameters = metadata.arg_model.model_json_schema(by_alias=True)
            if metadata.output_model is not None:
                metadata.output_schema = TypeAdapter(metadata.output_model).json_schema(by_alias=True)
            tools.append(registered)
            return fn

        return register

    @tool(
        name="get_library_stats",
        description=(
            "Return exact database-aggregated library counts for movies, TV shows, seasons and episodes. "
            "Use for how many items were added this year/month, date-range breakdowns, or library totals. "
            "Call once with since at the start of the requested period and optional until (exclusive, defaults to now). "
            "ISO timestamps without offsets mean UTC. Omit since for inventory across all addition dates. "
            "Counts cover synced library records, not historical deletion/addition events; unsupported categories are explicit. "
            "No search pagination limits apply. Use search_library for item lists, title/actor/genre searches or posters. "
            "Format the structured results as Markdown/table/prose in the conversation as requested."
        ),
        structured_output=True,
    )
    async def mcp_get_library_stats(
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        media_type: Optional[LibraryStatsMediaType] = None,
    ) -> LibraryStatsResponse:
        params = {key: value.isoformat() if isinstance(value, datetime) else value
                  for key, value in {"since": since, "until": until, "media_type": media_type}.items()
                  if value is not None}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=stats_api), base_url="http://plexintel-internal",
        ) as client:
            response = await client.get("/api/agent/library/stats", params=params)
        if response.is_error:
            # Use the same error boundary as tools that invoke services directly.
            raise HTTPException(response.status_code, detail=response.json().get("detail"))
        return LibraryStatsResponse.model_validate(response.json())

    @tool(
        name="list_users",
        description=(
            "List PlexIntel users by username or friendly name to resolve named users. "
            "Use get_watch_statistics directly for analytics. Never enumerate viewers for totals."
        ),
        structured_output=True,
    )
    def mcp_list_users(
        username: Optional[str] = None,
        friendly_name: Optional[str] = None,
        limit: Annotated[int, Field(ge=1, le=1000)] = 200,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> AgentUsersResponse:
        return list_agent_users(
            username=username, friendly_name=friendly_name, limit=limit, offset=offset
        )

    @tool(
        name="get_recommendations",
        description=(
            "Fetch PlexIntel recommendations for the authenticated user. For visual requests use "
            "show_recommendations. Use view='shows' for clean "
            "TV show-level recommendations, view='seasons' for season rollups, "
            "view='movies' for movies, or view='episodes' for individual episodes. "
            "The media_type argument remains supported for backward compatibility "
            "(movie, episode, show, and series map to the matching view). Results "
            "include rating_key values; call get_poster_image with a rating_key "
            "when the user asks to see a poster. Omit user to scope to the authenticated user. "
            "Present viewing_history_connection.display_text as Taste Match only when present; "
            "do not substitute the legacy explanation field. Title Traits uses title_traits. "
            "Factual relationships do not explain or cause the predictive score."
        ),
        structured_output=True,
    )
    def mcp_get_recommendations(
        user: Optional[str] = None,
        view: Optional[str] = None,
        media_type: Optional[str] = None,
        limit: int = 100,
        min_score: Optional[float] = None,
        max_score: Optional[float] = None,
    ) -> AgentRecommendationsResponse:
        resolved_user = _resolve_mcp_user(user)
        return get_agent_recommendations(
            user=resolved_user,
            view=view,
            media_type=media_type,
            limit=limit,
            min_score=min_score,
            max_score=max_score,
        )

    @tool(
        name="show_recommendations",
        description=(
            "Display eligible recommendations in a poster table or cards. Omit user for self. Default 25, "
            "maximum 250. Set view, score bounds and order_by before limiting. Reuse previous query fields "
            "as top-level arguments for follow-ups. presentation.columns selects exact order, including rank, "
            "poster_url, title, year, score (predicted engagement), summary, genres, duration, why (expandable "
            "evidence), title_traits, taste_match and explanation (legacy only). Never send rows or scores. "
            "Do not call a separate gallery or repeat the table."
        ),
        meta=_visual_meta(RECOMMENDATIONS_URI),
    )
    def mcp_show_recommendations(
        user: recommendations.User | None = None,
        view: recommendations.View | None = None,
        media_type: recommendations.Media | None = None,
        limit: recommendations.Limit = 25,
        min_score: recommendations.Probability | None = None,
        max_score: recommendations.Probability | None = None,
        order_by: recommendations.Order | None = None,
        presentation: recommendations.Layout | None = None,
    ) -> Annotated[CallToolResult, recommendations.Result]:
        try:
            query = recommendations.Query(
                user=user, view=view, media_type=media_type, limit=limit, min_score=min_score,
                max_score=max_score, order_by=order_by or recommendations.Order(),
            )
        except ValueError:
            raise ToolError("Check the recommendation filters.") from None
        resolved = _resolve_mcp_user(query.user)
        page = get_agent_recommendations(
            user=resolved, view=view, media_type=media_type, limit=limit,
            min_score=min_score, max_score=max_score, sort=query.order_by.sql_sort(),
        )
        if page.user != resolved or page.count != len(page.items) or not 0 <= page.count <= limit:
            raise ToolError("Inconsistent recommendation response.")
        result = recommendations.project(
            page, query, presentation or recommendations.Layout(), RECENT_ADDITIONS_POSTER_ORIGIN
        )
        return _visual_result(result, f"{page.count} eligible PlexIntel recommendations.", 1024 * 1024)

    @tool(
        name="get_recommendation_score",
        description=(
            "Fetch the raw PlexIntel recommendation score for one user and one exact "
            "library rating_key. Use this to enrich arbitrary library results, including "
            "recent additions, with a user-specific score. This lookup is not filtered by "
            "the recommendation display threshold or feedback visibility rules. "
            "Omit user to scope to the authenticated user."
        ),
        structured_output=True,
    )
    def mcp_get_recommendation_score(
        user: Optional[str] = None,
        *,
        rating_key: int,
    ) -> AgentRecommendationScore:
        resolved_user = _resolve_mcp_user(user)
        return get_agent_recommendation_score(user=resolved_user, rating_key=rating_key)

    @tool(
        name="search_library",
        description=(
            "Search the PlexIntel library catalog by free text. Results include rating_key values; "
            "call get_poster_image with a rating_key when the user asks to see a poster. "
            "Use sort_by='rating', sort_dir='desc' for highest-rated items (q may be empty). "
            "Rating metadata answers highest-rated questions, not most-watched or most-viewers "
            "questions; those require watch history for every user returned by list_users."
        ),
        structured_output=True,
    )
    def mcp_search_library(
        q: str,
        media_type: Optional[str] = None,
        sort_by: str = "title",
        sort_dir: str = "asc",
        limit: int = 20,
    ) -> LibrarySearchResponse:
        return search_agent_library(
            q=q,
            media_type=media_type,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
        )

    @tool(
        name="get_library_item",
        description=(
            "Fetch one PlexIntel library item by rating_key. Call get_poster_image with "
            "the same rating_key when the user asks to see its poster."
        ),
        structured_output=True,
    )
    def mcp_get_library_item(rating_key: int) -> LibraryItem:
        return get_agent_library_item(rating_key=rating_key)

    @tool(
        name="get_poster_image",
        description=(
            "Return a plain text Markdown poster block for a PlexIntel library item by rating_key. "
            "Use this when the user asks to display, show, or view a movie or show poster. "
            "The final assistant response must paste the returned tool text exactly."
        ),
    )
    def mcp_get_poster_image(rating_key: int) -> CallToolResult:
        return build_poster_image_result(rating_key)

    @tool(
        name="get_poster_gallery",
        description=(
            "Return a completed plain text Markdown poster gallery for multiple PlexIntel library items. "
            "Pass either rating_keys or items containing rating_key and optional title. Use this "
            "for Markdown galleries, never alongside a rendered poster table. The final assistant "
            "response must paste the returned tool text exactly."
        ),
    )
    def mcp_get_poster_gallery(
        rating_keys: Optional[list[int]] = None,
        items: Optional[list[dict[str, Any]]] = None,
    ) -> CallToolResult:
        return build_poster_gallery_result(rating_keys=rating_keys, items=items)

    @tool(
        name="get_poster_image_native",
        description=(
            "Returns the selected poster as native MCP image content for direct display "
            "alongside the library-item metadata."
        ),
    )
    def mcp_get_poster_image_native(rating_key: int) -> CallToolResult:
        return build_poster_image_native_result(rating_key)

    @tool(
        name="get_poster_gallery_native",
        description=(
            "Return up to 50 native MCP poster images in input order, with a concise metadata "
            "label immediately before each image. Pass either rating_keys or items containing "
            "rating_key and optional title, episode_title, show_title, media_type, year, "
            "season_number, episode_number, and added_at. Missing posters produce text-only "
            "statuses without failing the gallery. Set dedupe_posters=true to emit one image "
            "for episodes from the same show and season."
        ),
    )
    def mcp_get_poster_gallery_native(
        rating_keys: Optional[list[int]] = None,
        items: Optional[list[NativePosterGalleryItem]] = None,
        dedupe_posters: bool = False,
    ) -> CallToolResult:
        return build_poster_gallery_native_result(
            rating_keys=rating_keys,
            items=(
                [item.model_dump(mode="json") for item in items]
                if items is not None
                else None
            ),
            dedupe_posters=dedupe_posters,
        )

    @tool(
        name="get_recent_library_additions",
        description=(
            "Return recently added PlexIntel library items across the whole library. "
            "Use this for questions like 'what was added in the last 7 days?' "
            "or 'show me recent movies or TV shows'. This does not require a user. "
            "For a poster table or cards, pass the final items and days to "
            "render_recent_library_additions with presentation. Use media_type=movie for movies. "
            "Duration is milliseconds. Timestamp offsets are omitted if unresolved. "
            "Use get_poster_image for a single Markdown poster."
        ),
        structured_output=True,
    )
    def mcp_get_recent_library_additions(
        media_type: Optional[str] = None,
        days: Optional[int] = None,
        limit: int = 50,
    ) -> RecentLibraryAdditionsResponse:
        return get_recent_library_additions(
            media_type=media_type, days=days, limit=limit, include_offsets=True,
        )

    @tool(
        name="get_recent_library_additions_native",
        description=(
            "Fetch recent PlexIntel library additions and return a ChatGPT-friendly native MCP "
            "poster feed in one call. Each found poster is returned as ImageContent immediately "
            "after its concise title, media, episode, and added-date label; missing posters remain "
            "as text-only entries. Use for native images only, never alongside a rendered "
            "poster table. Set dedupe_posters=true to emit one image for episodes "
            "from the same show and season."
        ),
    )
    def mcp_get_recent_library_additions_native(
        days: Annotated[int, Field(ge=1)] = 7,
        media_type: Optional[str] = None,
        limit: Annotated[int, Field(ge=1, le=NATIVE_POSTER_GALLERY_MAX_ITEMS)] = 50,
        dedupe_posters: bool = False,
    ) -> CallToolResult:
        return build_recent_library_additions_native_result(
            days=days,
            media_type=media_type,
            limit=limit,
            dedupe_posters=dedupe_posters,
        )

    @tool(
        name="render_recent_library_additions",
        description=(
            "Render finalized recent PlexIntel library additions as a visual poster table or cards. "
            "Always call get_recent_library_additions first. Reuse its items and days unchanged. "
            "Omit presentation for the default, or specify columns in order. Use poster_url (image), "
            "title (text, title_year or series_title), summary (long_text), rating (decimal), "
            "duration (duration), episode_number (episode), added_at or changed_at (date, time or "
            "datetime). Use IANA timezone and locale if requested. Keep previous columns on follow-ups. "
            "Do not repeat rows or posters outside the widget or render twice."
        ),
        meta={
            "ui": {"resourceUri": RECENT_ADDITIONS_WIDGET_URI},
            "openai/outputTemplate": RECENT_ADDITIONS_WIDGET_URI,
            "openai/toolInvocation/invoking": "Preparing recent additions…",
            "openai/toolInvocation/invoked": "Recent additions ready.",
        },
    )
    def mcp_render_recent_library_additions(
        items: list[RecentAdditionRenderItem],
        days: Annotated[int | None, Field(ge=1)] = None,
        presentation: RecentPresentation | None = None,
    ) -> Annotated[CallToolResult, RecentAdditionsRenderResponse]:
        return build_recent_additions_render_result(items, days=days, presentation=presentation)

    @tool(
        name="get_watch_statistics",
        description=(
            "Retrieve watch statistics data. Use show_watch_statistics for visual reports. Default self. "
            "Verified personal access requires individual OAuth and one-time Plex linking when enabled. "
            "Server and verified viewer reports require an OAuth administrator. Use rolling hours "
            "to years, exact start/end (exclusive) with offsets, calendar periods or named today, yesterday, mtd, qtd, ytd, lifetime. "
            "Use breakdowns for users, time, clients or popular items. Sort rankings by a selected "
            "metric descending. Compare to another period, previous_period or year_over_year. "
            "Report source coverage. Do not enumerate histories on failure."
        ),
        structured_output=True,
    )
    async def mcp_get_watch_statistics(
        period: analytics.Period,
        scope: analytics.Scope = "self",
        user: Annotated[str | None, Field(description="Reviewed label for scope=user only")] = None,
        timezone: str = "UTC",
        filters: analytics.Filters | None = None,
        metrics: list[analytics.Metric] | None = None,
        breakdowns: list[analytics.Breakdown] | None = None,
        compare: analytics.Comparison | None = None,
        viewer: analytics.ViewerLabel | None = None,
    ) -> analytics.WatchStatistics:
        try:
            query = analytics.Query(
                period=period, scope=scope, user=user, viewer=viewer, timezone=timezone, compare=compare,
                filters=filters or analytics.Filters(), breakdowns=breakdowns or [],
                metrics=list(analytics.DEFAULT_METRICS) if metrics is None else metrics,
            )
            return await analytics.statistics(get_current_mcp_auth_context(), query)
        except analytics.AnalyticsError as exc:
            if str(exc) == "oauth_required":
                return _mcp_auth_required_result(str(_watch_error(exc)))
            raise _watch_error(exc) from None
        except ValueError:
            raise ToolError("Invalid watch statistics request. Check scope, metrics and period.") from None

    @tool(
        name="show_watch_statistics",
        description=(
            "Show authorized watch statistics as an interactive dashboard. Use once for visual requests. "
            "Supply query with period, metrics, scope (server only when explicit, admin only), filters, "
            "breakdowns and optional compare (previous_period, year_over_year or a period). "
            "Self requires enabled verified access, individual OAuth and one-time Plex linking. Omit identity selectors for self. "
            "Use named lifetime, ytd, mtd, qtd, today, yesterday, rolling or calendar periods, or offset ranges. "
            "For top users sort user by watch_time_ms or movie_plays. Use product for Apple TV vs Roku, month for trends. "
            "Use viewer only for verified admin filters. Durations default to human. "
            "Select sections using requested metrics and breakdown IDs. Use unsorted day for time_series, "
            "sort by the chosen metric for ranked. Reuse query and modify presentation on follow-ups. "
            "No input rows or duplicate text tables."
        ),
        meta={**_visual_meta(WATCH_URI), "ui": {"resourceUri": WATCH_URI, "visibility": ["app", "model"]},
              "openai/widgetAccessible": True},
    )
    async def mcp_show_watch_statistics(
        query: analytics.Query,
        presentation: dashboard.Dashboard | None = None,
        prepared_only: Annotated[bool, Field(strict=True, description="Widget retrieval only. Omit for new reports.")] = False,
    ) -> Annotated[CallToolResult, dashboard.DashboardResult]:
        try:
            layout = presentation or dashboard.defaults(query)
            layout.validate_selection(query)
            report = await analytics.statistics(get_current_mcp_auth_context(), query, prepared_only=prepared_only)
            payload = dashboard.DashboardResult(query=query, report=report, presentation=layout)
        except analytics.AnalyticsError as exc:
            if str(exc) == "oauth_required":
                return _mcp_auth_required_result(str(_watch_error(exc)))
            if str(exc) != "preparing":
                raise _watch_error(exc) from None
            return _visual_result(
                dashboard.DashboardResult(version="watch-preparing/1", query=query, report=None, presentation=layout),
                "Preparing history. The widget can check for completion on supported hosts. "
                "Retry the same request in a few minutes if necessary. No totals yet.",
                128 * 1024,
            )
        except ValueError:
            raise ToolError("Check the requested metrics, breakdowns and comparison.") from None
        current = report.current
        return _visual_result(
            payload,
            f"{report.source} · {report.scope} · {current.start or 'first available record'} to {current.end_exclusive} (exclusive). "
            f"{current.totals.plays} qualifying plays recorded. Historical completeness unknown.",
            128 * 1024,
        )

    @tool(
        name="get_watch_history",
        description=(
            "Return compact Plex playback events for ONE user by default (50 per page; max 200). "
            "Includes nullable player, platform, product, device, platform_version and product_version "
            "from the latest verified member session (start time, then source ID); "
            "filters apply to that representative, not every session in a group. "
            "raw IP addresses and source session identifiers are never returned. "
            "Pass since (inclusive) and until (exclusive) to filter in SQL before pagination. "
            "ISO timestamps without offsets mean UTC. Full enrichment is opt-in via "
            "include_metadata=true; leave it false for viewing history and global aggregation. "
            "Determine scope first and "
            "prefer an explicit resolved username, including for first-person history. "
            "Omitting user scopes only to the authenticated user, NEVER all users. "
            "Use get_watch_statistics for analytics, rankings and viewer totals. "
            "Legacy engaged means >=50% and does not establish completion."
        ),
        structured_output=True,
    )
    def mcp_get_watch_history(
        user: Annotated[
            Optional[str],
            Field(description=(
                "Explicit resolved Plex username. Omitted means the authenticated user only, "
                "never server-wide. Use get_watch_statistics for analytical requests."
            )),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=WATCH_HISTORY_MAX_LIMIT)] = WATCH_HISTORY_DEFAULT_LIMIT,
        engaged_only: Annotated[
            bool,
            Field(description=(
                "Keep false to retain partial playback. True selects >=50% engagement, "
                "which does not prove completion."
            )),
        ] = False,
        offset: Annotated[int, Field(ge=0)] = 0,
        since: Annotated[Optional[datetime], Field(description="Inclusive SQL time bound; UTC if no offset.")] = None,
        until: Annotated[Optional[datetime], Field(description="Exclusive SQL time bound; UTC if no offset.")] = None,
        include_metadata: Annotated[bool, Field(description="Opt in to summary, rating, year, genres, actors, and directors.")] = False,
        player: Annotated[Optional[str], Field(max_length=512, description="Exact player filter.")] = None,
        platform: Annotated[Optional[str], Field(max_length=512, description="Exact platform filter.")] = None,
        device: Annotated[Optional[str], Field(max_length=512, description="Exact device filter.")] = None,
    ) -> WatchHistoryResponse:
        resolved_user = _resolve_mcp_user(user)
        return get_agent_watch_history(
            user=resolved_user, limit=limit, engaged_only=engaged_only, offset=offset,
            since=since, until=until, include_metadata=include_metadata,
            player=player, platform=platform, device=device,
        )

    mcp = PlexIntelMCPServer(
        server_name,
        instructions=instructions,
        tools=tools,
        middleware=[describe_tool_security],
    )

    @mcp.resource(
        RECENT_ADDITIONS_WIDGET_URI,
        name="recent-library-additions",
        title="PlexIntel recent library additions",
        description="Responsive PlexIntel poster table for finalized recent library additions.",
        mime_type=RECENT_ADDITIONS_WIDGET_MIME_TYPE,
        meta={
            "ui": {
                "prefersBorder": True,
                "csp": {
                    "resourceDomains": [RECENT_ADDITIONS_POSTER_ORIGIN],
                },
            },
            "openai/widgetPrefersBorder": True,
            "openai/widgetDescription": (
                "Shows the requested library fields with optional posters beside titles in a "
                "table or cards. No additional poster gallery or table is needed."
            ),
            "openai/widgetCSP": {
                "resource_domains": [RECENT_ADDITIONS_POSTER_ORIGIN],
            },
        },
    )
    def recent_library_additions_widget() -> str:
        return _read_recent_additions_widget()

    def visual_resource(uri: str, name: str, filename: str, description: str, *, posters=False):
        domains = [RECENT_ADDITIONS_POSTER_ORIGIN] if posters else []

        @mcp.resource(
            uri, name=name, description=description, mime_type=RECENT_ADDITIONS_WIDGET_MIME_TYPE,
            meta={
                "ui": {"prefersBorder": True, "csp": {"resourceDomains": domains, "connectDomains": []}},
                "openai/widgetDescription": description,
                "openai/widgetCSP": {"resource_domains": domains, "connect_domains": []},
                "openai/widgetPrefersBorder": True,
            },
        )
        def visual_widget() -> str:
            return RECENT_ADDITIONS_WIDGET_PATH.with_name(filename).read_text(encoding="utf-8")

    visual_resource(WATCH_URI, "watch-statistics", "watch_statistics.html",
                    "Interactive watch report with definitions and coverage. Do not duplicate the report.")
    visual_resource(RECOMMENDATIONS_URI, "recommendations", "recommendations.html",
                    "Personalized recommendations with optional posters. Do not add a gallery.", posters=True)
    return mcp


class MCPServerRuntime:
    def __init__(self):
        self._app: Starlette | None = None

    def _build(self) -> Starlette:
        return _build_mcp_server().streamable_http_app(
            stateless_http=True,
            json_response=True,
            streamable_http_path="/",
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )

    def get_asgi_app(self) -> Starlette:
        if self._app is None:
            self._app = self._build()
        return self._app

    @asynccontextmanager
    async def lifespan(self):
        app = self.get_asgi_app()
        try:
            async with app.router.lifespan_context(app):
                yield
        finally:
            self._app = None
            await analytics.history.cache.close()


mcp_runtime = MCPServerRuntime()
mcp_mount_app = MCPAccessControlApp(mcp_runtime)
