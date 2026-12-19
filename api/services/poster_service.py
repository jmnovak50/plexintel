from io import BytesIO
from functools import lru_cache
from urllib.parse import quote, urlencode
from typing import Mapping, Optional, Any

from PIL import Image
import requests
from psycopg2.extras import RealDictCursor

from api.db.connection import connect_db
from api.services.app_settings import (
    SETTINGS_TABLE,
    ensure_settings_schema,
    format_raw_value,
    get_setting_definition,
    get_setting_value,
)


DEFAULT_PLEX_WEB_BASE_URL = "https://app.plex.tv/desktop"
AUTO_DISCOVERED_SOURCE = "auto_discovered"
# The standard thumbnail and agent widths bound the number of cached variants.
TAUTULLI_CACHED_POSTER_WIDTHS = frozenset({180, 240})
PLACEHOLDER_PLEX_SERVER_IDENTIFIER_KEYS = {
    "serverid",
    "serveridentifier",
    "plexserverid",
    "plexserveridentifier",
    "machineid",
    "machineidentifier",
    "plexmachineid",
    "plexmachineidentifier",
    "pmsidentifier",
    "yourserverid",
    "yourserveridentifier",
    "yourplexserverid",
    "yourplexserveridentifier",
    "yourmachineid",
    "yourmachineidentifier",
    "yourplexmachineid",
    "yourplexmachineidentifier",
}


def _normalize_path(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    normalized = value.strip()
    return normalized or None


def normalize_plex_server_identifier(value: Any) -> Optional[str]:
    if value is None:
        return None

    normalized = str(value).strip()
    if not normalized:
        return None

    placeholder_key = "".join(char for char in normalized.lower() if char.isalnum())
    if placeholder_key in PLACEHOLDER_PLEX_SERVER_IDENTIFIER_KEYS:
        return None

    if any(char.isspace() for char in normalized):
        return None

    return normalized


def resolve_poster_path(
    media_type: Optional[str],
    thumb_path: Optional[str],
    parent_thumb_path: Optional[str],
    grandparent_thumb_path: Optional[str],
) -> Optional[str]:
    media_type_key = (media_type or "").strip().lower()

    thumb = _normalize_path(thumb_path)
    parent_thumb = _normalize_path(parent_thumb_path)
    grandparent_thumb = _normalize_path(grandparent_thumb_path)

    if media_type_key in {"movie", "show", "series"}:
        return thumb

    if media_type_key == "season":
        return thumb or parent_thumb

    if media_type_key == "episode":
        return parent_thumb or grandparent_thumb or thumb

    return thumb or parent_thumb or grandparent_thumb


def resolve_poster_path_from_row(row: Mapping[str, Any]) -> Optional[str]:
    return resolve_poster_path(
        media_type=row.get("media_type"),
        thumb_path=row.get("thumb_path"),
        parent_thumb_path=row.get("parent_thumb_path"),
        grandparent_thumb_path=row.get("grandparent_thumb_path"),
    )


def _append_poster_size_params(url: str, *, width: int | None = None, thumb: bool = False) -> str:
    params: dict[str, Any] = {}
    if width is not None:
        params["w"] = int(width)
    if thumb:
        params["thumb"] = 1
    if not params:
        return url
    return f"{url}?{urlencode(params)}"


def build_poster_url(
    rating_key: Any,
    *,
    width: int | None = None,
    thumb: bool = False,
) -> Optional[str]:
    if rating_key is None:
        return None
    return _append_poster_size_params(f"/api/posters/{rating_key}", width=width, thumb=thumb)


def persist_plex_server_identifier(server_identifier: str) -> None:
    normalized_identifier = normalize_plex_server_identifier(server_identifier)
    if not normalized_identifier:
        return

    try:
        definition = get_setting_definition("plex.server_identifier")
        conn = connect_db()
        try:
            ensure_settings_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {SETTINGS_TABLE} (key, raw_value, source, updated_at, updated_by)
                    VALUES (%s, %s, %s, now(), %s)
                    ON CONFLICT (key) DO UPDATE SET
                        raw_value = EXCLUDED.raw_value,
                        source = EXCLUDED.source,
                        updated_at = EXCLUDED.updated_at,
                        updated_by = EXCLUDED.updated_by
                    WHERE {SETTINGS_TABLE}.raw_value IS DISTINCT FROM EXCLUDED.raw_value
                    """,
                    (
                        definition.key,
                        format_raw_value(definition, normalized_identifier),
                        AUTO_DISCOVERED_SOURCE,
                        "tautulli",
                    ),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        return


@lru_cache(maxsize=1)
def fetch_tautulli_server_identifier() -> Optional[str]:
    tautulli_api_url = get_setting_value("tautulli.api_url")
    tautulli_api_key = get_setting_value("tautulli.api_key")
    if not tautulli_api_url or not tautulli_api_key:
        return None

    try:
        response = requests.get(
            tautulli_api_url,
            params={"apikey": tautulli_api_key, "cmd": "get_server_info"},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
    except (ValueError, requests.RequestException):
        return None

    data = payload.get("response", {}).get("data", {})
    server_identifier = (
        data.get("pms_identifier")
        or data.get("machine_identifier")
        or data.get("server_id")
    )
    if not server_identifier:
        return None
    normalized_identifier = normalize_plex_server_identifier(server_identifier)
    if not normalized_identifier:
        return None
    persist_plex_server_identifier(normalized_identifier)
    return normalized_identifier


def build_plex_item_url(rating_key: Any) -> Optional[str]:
    web_base_url = (
        get_setting_value("plex.web_base_url", default=DEFAULT_PLEX_WEB_BASE_URL)
        or DEFAULT_PLEX_WEB_BASE_URL
    ).rstrip("/")
    configured_server_identifier = normalize_plex_server_identifier(
        get_setting_value("plex.server_identifier")
    )
    server_identifier = configured_server_identifier or fetch_tautulli_server_identifier()

    return build_plex_item_url_from_context(
        rating_key,
        web_base_url=web_base_url,
        server_identifier=server_identifier,
    )


def get_plex_item_url_context() -> dict[str, Optional[str]]:
    web_base_url = (
        get_setting_value("plex.web_base_url", default=DEFAULT_PLEX_WEB_BASE_URL)
        or DEFAULT_PLEX_WEB_BASE_URL
    ).rstrip("/")
    configured_server_identifier = normalize_plex_server_identifier(
        get_setting_value("plex.server_identifier")
    )
    server_identifier = configured_server_identifier or fetch_tautulli_server_identifier()
    return {
        "web_base_url": web_base_url,
        "server_identifier": server_identifier,
    }


def build_plex_item_url_from_context(
    rating_key: Any,
    *,
    web_base_url: str,
    server_identifier: Optional[str],
) -> Optional[str]:
    if rating_key is None:
        return None

    normalized_server_identifier = normalize_plex_server_identifier(server_identifier)
    if not normalized_server_identifier:
        return None

    metadata_key = quote(f"/library/metadata/{rating_key}", safe="")
    server_path = quote(normalized_server_identifier, safe="")
    return f"{web_base_url.rstrip('/')}/#!/server/{server_path}/details?key={metadata_key}"


def get_public_base_url() -> str:
    base_url = get_setting_value("agent.public_base_url")
    if not base_url:
        raise RuntimeError(
            "Agent Public Base URL is not configured. Set agent.public_base_url in Admin Settings "
            "or AGENT_PUBLIC_BASE_URL/PLEXINTEL_PUBLIC_BASE_URL in the container environment."
        )
    return str(base_url).rstrip("/")


def build_public_poster_url(
    rating_key: Any,
    *,
    width: int | None = None,
    thumb: bool = False,
) -> Optional[str]:
    if rating_key is None:
        return None
    return _append_poster_size_params(
        f"{get_public_base_url()}/api/posters/{rating_key}",
        width=width,
        thumb=thumb,
    )


def build_public_agent_poster_url(
    rating_key: Any,
    *,
    width: int | None = None,
    thumb: bool = False,
) -> Optional[str]:
    return build_public_poster_url(rating_key, width=width, thumb=thumb)


def optimize_poster_image(
    content: bytes,
    content_type: str | None = None,
    *,
    max_size: tuple[int, int] = (220, 330),
    quality: int = 58,
) -> dict[str, Any]:
    try:
        with Image.open(BytesIO(content)) as image:
            image.load()
            if image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail(max_size, Image.Resampling.LANCZOS)

            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
            return {"content": buffer.getvalue(), "content_type": "image/jpeg"}
    except Exception:
        return {"content": content, "content_type": content_type or "image/jpeg"}


def resize_poster_image_to_width(
    content: bytes,
    content_type: str | None = None,
    *,
    width: int,
    quality: int = 72,
) -> dict[str, Any]:
    try:
        with Image.open(BytesIO(content)) as image:
            image.load()
            if image.width <= width:
                return {"content": content, "content_type": content_type or "image/jpeg"}

            ratio = width / image.width
            height = max(1, round(image.height * ratio))
            if image.mode != "RGB":
                image = image.convert("RGB")
            image = image.resize((width, height), Image.Resampling.LANCZOS)

            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
            return {"content": buffer.getvalue(), "content_type": "image/jpeg"}
    except Exception:
        return {"content": content, "content_type": content_type or "image/jpeg"}


def _is_image_response(response: requests.Response) -> bool:
    content_type = (response.headers.get("Content-Type") or "").lower()
    return response.status_code == 200 and content_type.startswith("image/")


def _can_prefer_tautulli_api(base_url: str | None, api_url: str | None) -> bool:
    return bool(api_url and (not base_url or api_url.rstrip("/") == f"{base_url.rstrip('/')}/api/v2"))


def fetch_tautulli_image(poster_path: str) -> requests.Response:
    last_error = None
    tautulli_url = get_setting_value("tautulli.base_url")
    tautulli_api_url = get_setting_value("tautulli.api_url")
    tautulli_api_key = get_setting_value("tautulli.api_key")

    params = {"img": poster_path, "apikey": tautulli_api_key}
    proxies = []
    if tautulli_url:
        proxies.append((f"{tautulli_url.rstrip('/')}/pms_image_proxy", params, False))
    if tautulli_api_url:
        proxies.append((tautulli_api_url, {**params, "cmd": "pms_image_proxy"}, True))
    if _can_prefer_tautulli_api(tautulli_url, tautulli_api_url):
        proxies.reverse()

    for url, proxy_params, allow_redirects in proxies:
        try:
            response = requests.get(
                url,
                params=proxy_params,
                allow_redirects=allow_redirects,
                timeout=20,
            )
            if _is_image_response(response):
                return response
        except requests.RequestException as exc:
            last_error = exc

    if last_error:
        raise RuntimeError(f"Unable to fetch poster from Tautulli: {last_error}") from last_error

    raise RuntimeError("Unable to fetch poster from Tautulli.")


def _fetch_cached_tautulli_poster(
    poster_path: str, *, api_url: str, api_key: str, width: int
) -> Optional[dict[str, Any]]:
    try:
        # Leave height at the proxy's default so Plex fits the width without cropping.
        response = requests.get(
            api_url,
            params={
                "cmd": "pms_image_proxy",
                "apikey": api_key,
                "img": poster_path,
                "width": width,
                "img_format": "jpg",
            },
            allow_redirects=False,
            timeout=5,
        )
        if _is_image_response(response):
            with Image.open(BytesIO(response.content), formats=("JPEG",)) as image:
                # A smaller image may already fit, and a height-limited image
                # needs the original path to preserve width-only resizing.
                if image.width == width and image.height < 1000:
                    image.load()
                    return {"content": response.content, "content_type": "image/jpeg"}
    except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError):
        pass
    return None


def fetch_poster_image_for_rating_key(
    rating_key: Any,
    *,
    allow_unconfigured: bool = False,
    width: int | None = None,
) -> Optional[dict[str, Any]]:
    tautulli_url = get_setting_value("tautulli.base_url")
    tautulli_api_url = get_setting_value("tautulli.api_url")
    tautulli_api_key = get_setting_value("tautulli.api_key")

    if not tautulli_api_key or (not tautulli_url and not tautulli_api_url):
        if allow_unconfigured:
            return None
        raise RuntimeError("Poster proxy is not configured.")

    conn = connect_db(cursor_factory=RealDictCursor)
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT media_type, thumb_path, parent_thumb_path, grandparent_thumb_path
                FROM library
                WHERE rating_key = %s
                """,
                (rating_key,),
            )
            row = cur.fetchone()
    finally:
        conn.close()

    if not row:
        return None

    poster_path = resolve_poster_path_from_row(row)
    if not poster_path:
        return None

    if width in TAUTULLI_CACHED_POSTER_WIDTHS and _can_prefer_tautulli_api(tautulli_url, tautulli_api_url):
        cached = _fetch_cached_tautulli_poster(
            poster_path, api_url=tautulli_api_url, api_key=tautulli_api_key, width=width,
        )
        if cached is not None:
            return cached

    response = fetch_tautulli_image(poster_path)
    content_type = response.headers.get("Content-Type", "image/jpeg")
    if width is not None:
        return resize_poster_image_to_width(response.content, content_type, width=width)
    return {"content": response.content, "content_type": content_type}
