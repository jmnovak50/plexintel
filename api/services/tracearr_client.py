"""GET-only Tracearr public v2 boundary. One pooled transport per bounded report."""

from __future__ import annotations

import hashlib
import os
import secrets
import random
import re
import stat
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import anyio
import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    field_validator,
    model_validator,
)


class AnalyticsError(Exception):
    """Only fixed application codes may cross the service boundary."""


def private_text(path: Path, limit: int) -> str:
    if not path.is_absolute():
        raise AnalyticsError("configuration_error")
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise AnalyticsError("configuration_error")
        data = file.read(limit + 1)
        if len(data) > limit:
            raise AnalyticsError("configuration_error")
        return data.decode().strip()


class ReviewedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    local_id: StrictInt = Field(gt=0)
    identity_id: UUID
    account_id: UUID
    external_id: str = Field(min_length=1, max_length=128)
    label: str = Field(pattern=r"^[\w .'-]{1,64}$")
    approved: StrictBool

    @model_validator(mode="after")
    def explicit(self):
        if (
            not self.approved
            or not self.external_id.strip()
            or not self.label.strip()
            or self.label.casefold().startswith("unmapped viewer ")
        ):
            raise ValueError("An approved and uniquely labelled account is required")
        return self


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    origin: str
    server_id: UUID
    key_file: Path
    identity_machine_id: str | None = Field(default=None, min_length=1, max_length=128)
    personal_enabled: StrictBool = False
    # Independent opt-in. Reviewed administrator labels never authorize self.
    verified_self_enabled: StrictBool = False
    # Both the reviewed revision and a trusted deployment public key are required.
    verified_self_tracearr_build: Literal["59f2db012c8e7b0e97b9602b8b1baaa96dbe5f46"] | None = None
    verified_self_attestor: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    catalog_verified: StrictBool = False
    reviewed: tuple[ReviewedAccount, ...] = ()
    max_days: StrictInt = Field(default=31, ge=1, le=366)
    page_size: StrictInt = Field(default=100, ge=1, le=100)
    requests_per_minute: StrictInt = Field(default=90, ge=1, le=240)

    @field_validator("origin")
    @classmethod
    def trusted_origin(cls, value):
        url = urlsplit(value)
        if (
            not url.hostname
            or url.username is not None
            or url.path
            or url.query
            or url.fragment
            or url.scheme not in ("http", "https")
            or "\\" in value
            or (url.scheme == "http" and url.hostname not in {"127.0.0.1", "::1"})
        ):
            raise ValueError("Expected a trusted HTTPS origin or loopback")
        return value

    @model_validator(mode="after")
    def one_to_one(self):
        if self.identity_machine_id and self.personal_enabled:
            raise ValueError("Viewer resolution cannot enable personal analytics")
        if self.identity_machine_id and not self.catalog_verified:
            raise ValueError("Viewer resolution requires a verified server binding")
        for name in ("identity_id", "local_id", "account_id", "external_id", "label"):
            if len({str(getattr(x, name)).strip().casefold() for x in self.reviewed}) != len(self.reviewed):
                raise ValueError("Ambiguous mapping")
        return self

    @classmethod
    def load(cls):
        try:
            return cls.model_validate_json(
                private_text(Path(os.environ["PLEXINTEL_TRACEARR_CONFIG"]), 262144)
            )
        except (OSError, KeyError, ValueError):
            raise AnalyticsError("configuration_error") from None


class SourceModel(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class Account(SourceModel):
    server_id: UUID
    server_type: str
    server_user_id: UUID
    external_user_id: str
    username: str
    removed_at: AwareDatetime | None


class Identity(SourceModel):
    plex_account_id: str | int | None = None
    id: UUID
    email: str | None
    accounts: list[Account]


class Viewer(SourceModel):
    id: UUID
    server_user_id: UUID


class Play(SourceModel):
    id: UUID
    server_id: UUID
    user: Viewer
    started_at: AwareDatetime
    state: Literal["stopped", "playing", "paused"]
    duration_ms: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    segment_count: Annotated[StrictInt, Field(gt=0)]
    watched: StrictBool
    media_type: Literal["movie", "episode", "track", "live", "photo", "trailer", "unknown"]
    media_id: UUID | None
    show_media_id: UUID | None = None
    rating_key: str | None = None
    grandparent_rating_key: str | None = None
    media_title: str | None = None
    show_title: str | None = None
    season_number: StrictInt | None = None
    episode_number: StrictInt | None = None
    year: StrictInt | None = None
    platform: str | None = None
    device: str | None = None
    product: str | None = None

    @field_validator("started_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z", value
        ):
            raise ValueError("Unexpected timestamp precision")
        return value


class Meta(SourceModel):
    nextCursor: str | None = Field(min_length=1, max_length=2048)
    pageSize: StrictInt


class Page(SourceModel):
    meta: Meta
    data: list[dict]


class Server(SourceModel):
    server_id: UUID
    server_type: str
    historical: StrictBool
    status: str


class Servers(SourceModel):
    tracearr_version: str
    data: list[Server]


def instant(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class MinuteBudget:
    def __init__(self):
        self.lock = Lock()
        self.times = deque()

    def acquire(self, limit, *, spacing=0.0):
        """Reserve one start atomically or return a monotonic wait in seconds."""
        with self.lock:
            now = time.monotonic()
            while self.times and self.times[0] <= now - 60:
                self.times.popleft()
            if len(self.times) >= limit:
                return max(.001, self.times[-limit] + 60 - now)
            if spacing and self.times and self.times[-1] + spacing > now:
                return self.times[-1] + spacing - now
            self.times.append(now)
            return 0.

    def take(self, limit):
        if self.acquire(limit):
            raise AnalyticsError("rate_limited")


_worker_budget = MinuteBudget()
_PREFIX = "/api/v2/public/"
_ALLOWED = {"docs", "servers", "users", "history"}


def retry_delay(header: str | None) -> float:
    if header is None:
        return 0.15
    try:
        if header.isdecimal():
            return float(header)
        return max(0, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return float("inf")


# Manifest and platform image reviewed together on Birch. Never accept an
# image identifier supplied by the request, or trust the version label alone.
REVIEWED_IMAGE = "sha256:b25655d78fc50cc1fe43db071e71a690ba79683c39f7fab99416742ae342bac4"
REVIEWED_MANIFEST = "sha256:6af09827a7b955f0da1592e610f2a906a248fbec7dbef3414d3c39f8bb0e1df9"


def verify_build_response(settings, request, response, body):
    """Authenticate this exact response against the independently pinned deployment key."""
    try:
        signature = response.headers["X-PlexIntel-Attestation"]
        if not re.fullmatch("[0-9a-f]{128}", signature):
            raise ValueError
        message = "\n".join((
            "plexintel.tracearr/1", settings.verified_self_tracearr_build,
            REVIEWED_MANIFEST, REVIEWED_IMAGE, str(settings.server_id),
            request.headers["X-PlexIntel-Challenge"], "GET", str(request.url),
            hashlib.sha256(body).hexdigest(),
        )).encode()
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(settings.verified_self_attestor))
        public.verify(bytes.fromhex(signature), message)
    except (ValueError, KeyError, InvalidSignature, TypeError):
        raise AnalyticsError("build_unverified") from None


class Tracearr:
    request_limit = 25
    byte_limit = 16 * 1024**2
    record_limit = 2000

    def __init__(self, settings: Settings, *, transport=None, budget=None):
        self.settings = settings
        self.transport = transport
        self.budget = budget or _worker_budget
        self.requests = 0
        self.bytes = 0
        self.records = 0
        self._require_attestation = False
        self._personal_version: str | None = None

    async def __aenter__(self):
        try:
            self._key = private_text(self.settings.key_file, 512)
        except (OSError, ValueError):
            raise AnalyticsError("configuration_error") from None
        if not re.fullmatch("trr_pub_[a-zA-Z0-9_-]{43}", self._key):
            raise AnalyticsError("configuration_error")
        self.transport = self.transport or httpx.AsyncHTTPTransport(
            trust_env=False, limits=httpx.Limits(max_connections=1, max_keepalive_connections=1)
        )
        return self

    async def __aexit__(self, *args):
        self._key = None
        with anyio.move_on_after(1, shield=True):
            await self.transport.aclose()

    async def reserve(self):
        self.budget.take(self.settings.requests_per_minute)

    async def _get(self, path: str, **params):
        if path not in _ALLOWED and not re.fullmatch(r"users/[a-f0-9-]{36}", path):
            raise AnalyticsError("unsupported")
        for attempt in range(2):
            if self.requests >= self.request_limit:
                raise AnalyticsError("budget_exceeded")
            await self.reserve()
            self.requests += 1
            # Transport directly avoids HTTPX's INFO log of private query strings.
            request = httpx.Request(
                "GET",
                self.settings.origin + _PREFIX + path,
                params=params,
                headers={
                    "Authorization": "Bearer " + self._key,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                extensions={"timeout": httpx.Timeout(4, connect=2, pool=2).as_dict()},
            )
            if self._require_attestation:
                request.headers["X-PlexIntel-Challenge"] = secrets.token_hex(32)
            delay = 0.15
            code = "source_unavailable"
            try:
                response = await self.transport.handle_async_request(request)
                try:
                    status = response.status_code
                    if status == 200:
                        if (
                            response.headers.get("content-type", "").split(";")[0] != "application/json"
                            or response.headers.get("content-encoding", "identity") != "identity"
                        ):
                            raise AnalyticsError("invalid_response")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            self.bytes += len(chunk)
                            if self.bytes > self.byte_limit or len(body) + len(chunk) > 4 * 1024**2:
                                raise AnalyticsError("budget_exceeded")
                            body.extend(chunk)
                        if self._require_attestation:
                            verify_build_response(self.settings, request, response, body)
                        return TypeAdapter(dict).validate_json(body)
                    if status in (401, 403):
                        raise AnalyticsError("source_unauthorized")
                    if status == 429:
                        code = "rate_limited"
                    elif status not in (500, 502, 503, 504):
                        raise AnalyticsError("unsupported")
                    delay = retry_delay(response.headers.get("retry-after"))
                finally:
                    await response.aclose()
            except httpx.TransportError:
                pass
            if attempt or delay > 1:
                raise AnalyticsError(code)
            await anyio.sleep(delay + random.uniform(0, 0.05))

    async def verify(self):
        await self._verify_contract()
        await self._verify_server()

    async def _verify_contract(self):
        doc = await self._get("docs")
        try:
            paths = doc["paths"]
            params = paths[_PREFIX + "history"]["get"]["parameters"]
            names = {p["name"] for p in params}
            if not {"user_id", "server_id", "since", "until", "cursor", "pageSize"} <= names:
                raise AnalyticsError("unsupported")
            if not all("get" in paths[_PREFIX + key] for key in ("servers", "users", "users/{id}")):
                raise AnalyticsError("unsupported")
        except (KeyError, TypeError):
            raise AnalyticsError("unsupported") from None

    async def _verify_server(self) -> str:
        servers = Servers.model_validate(await self._get("servers"))
        bound = [s for s in servers.data if s.server_id == self.settings.server_id]
        if (
            not servers.tracearr_version.startswith("v3.")
            or len(bound) != 1
            or (bound[0].server_type != "plex" or bound[0].historical or bound[0].status != "up")
        ):
            raise AnalyticsError("binding_unavailable")

        return servers.tracearr_version

    async def personal_directory(self, link: ReviewedAccount) -> list[Identity]:
        """One fresh server and full directory check on each side of history."""
        reviewed = self.settings.verified_self_tracearr_build is not None
        if reviewed and (not self.settings.verified_self_attestor or not self.settings.origin.startswith("https://")):
            raise AnalyticsError("build_unverified")
        self._require_attestation = reviewed
        version = await self._verify_server()
        if self._personal_version is not None and version != self._personal_version:
            raise AnalyticsError("binding_unavailable")
        self._personal_version = version
        # Reviewed v3.5.0 (59f2db0): history applies both filters in SQL.
        # /users and /users/:id use the same account query and correlationBlock.
        # Other releases must pass the original dynamic capability and detail checks.
        if reviewed and version != "v3.5.0":
            raise AnalyticsError("unsupported")
        if not reviewed:
            await self._verify_contract()
        people = await self.directory()
        matches = [p for p in people if p.id == link.identity_id]
        if len(matches) != 1:
            raise AnalyticsError("identity_unresolved")
        self.check_binding(matches[0], link)
        if not reviewed:
            detail = await self.confirm(link)
            if detail.plex_account_id != matches[0].plex_account_id:
                raise AnalyticsError("identity_unresolved")
        return people

    async def confirm(self, link: ReviewedAccount):
        person = Identity.model_validate(await self._get(f"users/{link.identity_id}"))
        self.check_binding(person, link)
        return person

    def check_binding(self, person: Identity, link: ReviewedAccount):
        matches = [a for a in person.accounts if a.server_id == self.settings.server_id]
        if (
            person.id != link.identity_id
            or len(matches) != 1
            or (
                matches[0].server_type != "plex"
                or matches[0].removed_at is not None
                or matches[0].server_user_id != link.account_id
                or matches[0].external_user_id != link.external_id
            )
        ):
            raise AnalyticsError("identity_unresolved")

    async def _pages(self, path, **params):
        seen = set()
        size = self.settings.page_size
        while True:
            page = Page.model_validate(await self._get(path, pageSize=size, **params))
            cursor = page.meta.nextCursor
            if (
                page.meta.pageSize != size
                or len(page.data) > size
                or cursor in seen
                or (cursor and len(page.data) != size)
            ):
                raise AnalyticsError("incomplete")
            if path == "history":
                self.records += len(page.data)
            if self.records > self.record_limit:
                raise AnalyticsError("budget_exceeded")
            yield page.data
            if cursor is None:
                break
            seen.add(cursor)
            params["cursor"] = cursor

    async def directory(self):
        people = {}
        async for rows in self._pages("users", include_removed="true"):
            if len(people) + len(rows) > 2000:
                raise AnalyticsError("budget_exceeded")
            for row in rows:
                person = Identity.model_validate(row)
                if person.id in people:
                    raise AnalyticsError("incomplete")
                people[person.id] = person
        return list(people.values())

    async def history(self, start, end, subject: ReviewedAccount | None):
        params = {
            "server_id": str(self.settings.server_id),
            "until": instant(end - timedelta(milliseconds=1)),
        }
        if start is not None:
            params["since"] = instant(start)
        if subject:
            params["user_id"] = str(subject.identity_id)
        plays = []
        seen = set()
        previous = None
        accounts = {}
        async for rows in self._pages("history", **params):
            for row in rows:
                play = Play.model_validate(row)
                key = (play.started_at, play.id)
                if (
                    play.id in seen
                    or (previous and key >= previous)
                    or (start is not None and play.started_at < start)
                    or play.started_at >= end
                    or play.server_id != self.settings.server_id
                    or accounts.setdefault(play.user.server_user_id, play.user.id) != play.user.id
                    or (
                        subject
                        and (
                            play.user.id != subject.identity_id
                            or play.user.server_user_id != subject.account_id
                        )
                    )
                ):
                    raise AnalyticsError("incomplete")
                seen.add(play.id)
                previous = key
                plays.append(play)
        return plays
