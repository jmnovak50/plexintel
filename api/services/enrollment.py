"""Server-side evidence for one-time enrollment. No legacy login or analytics grants."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlencode

import anyio
import httpx
from psycopg2.extensions import make_dsn
from pydantic import Field, SecretStr, StrictBool

from api.db.connection import restricted_connection
from api.services import mcp_auth, viewer_sync
from api.services.personal_identity import (
    AUTH,
    CALLBACK,
    ISSUER,
    OAUTH,
    ORIGIN as ORIGIN,
    PATH as PATH,
    RESOURCE,
    Denied,
    DirectoryConfig,
    Evidence,
    match_evidence,
    member_name,
)
from api.services.tracearr_client import Settings, private_text

ROLE = "plexintel_enrollment"


class Config(DirectoryConfig):
    enabled: StrictBool = False
    client_secret: SecretStr = Field(min_length=32)
    evidence_key: SecretStr

    @classmethod
    def load(cls):
        path = os.getenv("PLEXINTEL_ENROLLMENT_CONFIG")
        if not path:
            raise Denied
        config = cls.model_validate_json(private_text(Path(path), 16384))
        if (
            not config.enabled
            or not config.db_ca.is_absolute()
            or not re.fullmatch("[0-9a-f]{64}", config.evidence_key.get_secret_value())
        ):
            raise Denied
        return config


@dataclass(frozen=True)
class Subject:
    key: tuple[str, str] = field(repr=False)
    client: str
    expires: int
    display: str = field(repr=False)


def authorize_url(cfg: Config, state: str, verifier: str) -> str:
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    return (
        AUTH
        + "/application/o/authorize/?"
        + urlencode(
            {
                "response_type": "code",
                "response_mode": "form_post",
                "client_id": cfg.client_id,
                "redirect_uri": CALLBACK,
                "scope": "plexintel.read",
                "resource": RESOURCE,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )


def exchange(cfg: Config, code: str, verifier: str) -> Subject:
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
        response = client.post(
            AUTH + "/application/o/token/",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": cfg.client_id,
                "client_secret": cfg.client_secret.get_secret_value(),
                "redirect_uri": CALLBACK,
            },
        )
        response.raise_for_status()
        body = response.json()
    if body.get("token_type", "").lower() != "bearer" or "refresh_token" in body:
        raise Denied
    actor = mcp_auth.validate_oauth_identity(body["access_token"], OAUTH).context
    key = actor and actor.end_user_key(authorized_client_id=cfg.client_id)
    if (
        not key or actor.validated_audience != RESOURCE
        or actor.principal.grant_type != "authorization_code"
        or actor.principal.scopes != {"plexintel.read"}
    ):
        raise Denied
    return Subject(
        key, cfg.client_id, int(actor.principal.expires_at), actor.email or "your signed-in account"
    )


def resolve(cfg: Config, plex: int) -> Evidence:
    """Read the owner directory and the complete Tracearr directory, never history."""
    settings = Settings.load()
    if (
        settings.identity_machine_id != cfg.machine
        or settings.server_id != cfg.server
        or not settings.catalog_verified
        or settings.personal_enabled
        or plex <= 1
    ):
        raise Denied
    name = member_name(cfg, plex)
    return match_evidence(cfg, plex, name, anyio.run(viewer_sync.directory, settings))


def _connect(cfg: Config):
    dsn = make_dsn(
        dbname=cfg.db_name,
        host=cfg.db_host,
        port=5432,
        user=ROLE,
        password=cfg.db_password.get_secret_value(),
        sslmode="verify-full",
        sslrootcert=str(cfg.db_ca),
    )
    return restricted_connection(
        dsn, ROLE,
        connect_timeout=4,
        options="-c search_path=pg_catalog,pg_temp -c statement_timeout=4000 -c lock_timeout=1000",
    )


def submit(
    cfg: Config,
    subject: Subject,
    operation: str,
    evidence: Evidence | None = None,
    snapshot: str | None = None,
) -> str:
    """Attest a server-derived decision for this DB transaction only."""
    if subject.key[0] != ISSUER or subject.client != cfg.client_id or time.time() >= subject.expires:
        raise Denied
    with closing(_connect(cfg)) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT current_user,session_user,current_setting('is_superuser'),pg_current_xact_id()::text"
        )
        role, login, elevated, tx = cur.fetchone()
        if role != ROLE or login != ROLE or elevated != "off":
            raise Denied
        message = dict(
            tx=tx,
            iss=ISSUER,
            sub=subject.key[1],
            client=cfg.client_id,
            op=operation,
            expires=min(subject.expires, int(time.time()) + 10),
        )
        if evidence:
            message.update(
                plex=evidence.plex,
                external=evidence.external,
                account=evidence.account,
                identity=evidence.identity,
                server=str(cfg.server),
                machine=cfg.machine,
                snapshot=snapshot,
                name_digest=evidence.name_digest,
                global_id=evidence.global_id,
            )
        payload = json.dumps(message, sort_keys=True, separators=(",", ":"))
        key = bytes.fromhex(cfg.evidence_key.get_secret_value())
        mac = hmac.digest(key, payload.encode(), "sha256")
        cur.execute("SELECT plexintel_ownership.submit_enrollment(%s,%s)", (payload, mac))
        (result,) = cur.fetchone()
        if result == "denied" or time.time() >= subject.expires:
            raise Denied
        conn.commit()
        return result
