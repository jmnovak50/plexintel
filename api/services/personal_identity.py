"""Shared, read-only authority pins and live directory checks for enrollment and reporting."""

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from api.services import mcp_auth, plex_service, viewer_directory, viewer_identity

ORIGIN = "https://plexintel.kabolly.com"
AUTH = "https://auth.kabolly.com"
ISSUER = AUTH + "/application/o/plexintel-chatgpt/"
RESOURCE = ORIGIN + "/mcp"
PATH = "/api/enrollment"
CALLBACK = ORIGIN + PATH + "/callback"
OAUTH = mcp_auth.MCPOAuthSettings(ISSUER, RESOURCE, "email", RESOURCE)


class Denied(Exception):
    """Never include upstream errors or request values in a response."""


class DirectoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    client_id: str = Field(pattern=r"^[!-~]{1,255}$")
    db_host: str = Field(pattern=r"^[a-zA-Z0-9.-]+$")
    db_name: str = Field(pattern=r"^[a-zA-Z0-9_]+$")
    db_password: SecretStr = Field(min_length=32)
    db_ca: Path
    machine: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    server: UUID
    owner_id: int = Field(strict=True, gt=1)
    owner_token: SecretStr = Field(min_length=8)


@dataclass(frozen=True)
class Evidence:
    plex: int
    external: str
    global_id: str | None
    account: str
    identity: str
    # Veto a stale local label. This digest alone never selects a record.
    name_digest: str = field(repr=False)


def member_name(cfg: DirectoryConfig, plex: int) -> str:
    owner, shares = viewer_directory.live_shares(
        cfg.machine,
        plex_service.enrollment_headers("PlexIntel-directory", cfg.owner_token.get_secret_value()),
    )
    if owner[0] != str(cfg.owner_id) or any(
        i == owner[0] or i == "1" or not re.fullmatch("[1-9][0-9]{0,18}", i) for i, _ in shares
    ):
        raise Denied
    key = str(plex)
    names = [name for i, name in [owner, *shares] if i == key]
    if len(names) != 1 or not names[0]:
        raise Denied
    return names[0]


def match_evidence(cfg: DirectoryConfig, plex: int, name: str, people) -> Evidence:
    key = str(plex)
    is_owner = plex == cfg.owner_id
    external = "1" if is_owner else key
    entries = list(viewer_identity.directory(cfg.server, people))
    matches = [
        (p, a)
        for p, a in entries
        if a.external_user_id in (external, key) or str(p.plex_account_id) == key
    ]
    if len(matches) != 1:
        raise Denied
    person, account = matches[0]
    global_id = None if person.plex_account_id is None else str(person.plex_account_id)
    if (
        account.removed_at is not None
        or account.external_user_id != external
        or global_id not in (None, key)
        or (is_owner and global_id != key)
        or sum(p.id == person.id or a.server_user_id == account.server_user_id for p, a in entries) != 1
    ):
        raise Denied
    return Evidence(
        plex,
        external,
        global_id,
        str(account.server_user_id),
        str(person.id),
        sha256(name.encode()).hexdigest(),
    )
