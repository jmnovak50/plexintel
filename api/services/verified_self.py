"""Request-only authorization for direct personal reports. No reusable grants."""

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path

import anyio
from psycopg2.extensions import make_dsn
from pydantic import ValidationError

from api.db.connection import restricted_connection
from api.services import personal_identity as identity
from api.services.mcp_auth import MCPAuthContext
from api.services.tracearr_client import (
    AnalyticsError,
    ReviewedAccount,
    Settings,
    Tracearr,
    private_text,
)

ROLE = "plexintel_self_reader"
ENROLL_URL = identity.ORIGIN + identity.PATH


def configuration(settings: Settings) -> identity.DirectoryConfig:
    path = os.getenv("PLEXINTEL_SELF_REPORT_CONFIG")
    if not settings.verified_self_enabled or not path:
        raise AnalyticsError("personal_disabled")
    try:
        cfg = identity.DirectoryConfig.model_validate_json(private_text(Path(path), 16384))
    except (ValueError, OSError):
        raise AnalyticsError("configuration_error") from None
    if (
        cfg.server != settings.server_id
        or cfg.machine != settings.identity_machine_id
        or settings.personal_enabled
        or not settings.catalog_verified
        or not cfg.db_ca.is_absolute()
    ):
        raise AnalyticsError("configuration_error")
    return cfg


def principal(actor: MCPAuthContext, cfg: identity.DirectoryConfig) -> tuple[str, str]:
    key = actor.end_user_key(authorized_client_id=cfg.client_id)
    if (
        not key
        or key[0] != identity.ISSUER
        or not key[1]
        or actor.validated_audience != identity.RESOURCE
        or not set(identity.OAUTH.required_scopes).issubset(actor.principal.scopes)
    ):
        raise AnalyticsError("oauth_required")
    return key


def _connect(cfg):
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
        connect_timeout=2,
        options="-c search_path=pg_catalog,pg_temp -c default_transaction_read_only=on "
        "-c statement_timeout=2000 -c lock_timeout=1000",
    )


def read(cfg, sql, args):
    with closing(_connect(cfg)) as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


@dataclass(frozen=True, repr=False)
class Binding:
    binding: int
    revision: int
    local: int
    evidence: identity.Evidence
    change: int

    def viewer(self):
        e = self.evidence
        return ReviewedAccount(
            local_id=self.local,
            identity_id=e.identity,
            account_id=e.account,
            external_id=e.external,
            label="Self",
            approved=True,
        )


def resolve(cfg, key) -> Binding:
    rows = read(
        cfg,
        "SELECT * FROM plexintel_ownership.resolve_self(%s,%s,%s,%s,%s)",
        (*key, cfg.client_id, str(cfg.server), cfg.machine),
    )
    if len(rows) != 1:
        raise AnalyticsError("identity_unresolved")
    state, binding, revision, local, plex, external, global_id, account, identity_id, digest, change = (
        rows[0]
    )
    if state == "missing":
        raise AnalyticsError("enrollment_required")
    if state in ("suspended", "revoked"):
        raise AnalyticsError("ownership_inactive")
    if state != "active":
        raise AnalyticsError("identity_unresolved")
    evidence = identity.Evidence(plex, external, global_id, account, identity_id, digest)
    return Binding(binding, revision, local, evidence, change)


@dataclass(frozen=True, repr=False)
class Authorization:
    actor: MCPAuthContext
    cfg: identity.DirectoryConfig
    binding: Binding

    @classmethod
    async def start(cls, actor, settings):
        cfg = configuration(settings)
        key = principal(actor, cfg)
        binding = await anyio.to_thread.run_sync(resolve, cfg, key, abandon_on_cancel=True)
        return cls(actor, cfg, binding)

    async def verify(self, provider: Tracearr):
        """Use the report's own Tracearr client, request counter and byte budget."""
        principal(self.actor, self.cfg)
        e = self.binding.evidence
        try:
            name = await anyio.to_thread.run_sync(
                identity.member_name, self.cfg, e.plex, abandon_on_cancel=True
            )
            people = await provider.personal_directory(self.binding.viewer())
            if identity.match_evidence(self.cfg, e.plex, name, people) != e:
                raise AnalyticsError("identity_unresolved")
        except identity.Denied:
            raise AnalyticsError("identity_unresolved") from None
        except ValidationError:
            raise AnalyticsError("invalid_response") from None
        principal(self.actor, self.cfg)

    async def finish(self, original: Settings):
        key = principal(self.actor, self.cfg)
        current = await anyio.to_thread.run_sync(resolve, self.cfg, key, abandon_on_cancel=True)
        if current != self.binding:
            raise AnalyticsError("identity_unresolved")
        settings = Settings.load()
        if configuration(settings) != self.cfg or settings != original:
            raise AnalyticsError("configuration_error")
        principal(self.actor, self.cfg)
