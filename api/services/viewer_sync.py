"""Post-sync maintenance for administrator labels. No predictive or history writes."""
from collections import Counter
from contextlib import closing
import logging

import anyio
from psycopg2.extras import Json

from api.services import viewer_directory as source
from api.services.app_settings import get_setting_value
from api.services.tautulli_api import tautulli_request
from api.services.tracearr_client import Settings, Tracearr
from api.services.viewer_identity import reconcile
from api.services.watch_analytics import read_local

log = logging.getLogger(__name__)


async def directory(settings):
    with anyio.fail_after(12):
        async with Tracearr(settings) as client:
            await client.verify()
            return await client.directory()


def collect(settings):
    machine = get_setting_value("plex.server_identifier")
    if (not machine or settings.identity_machine_id != machine or not settings.catalog_verified
            or tautulli_request("get_server_info", timeout=6).get("pms_identifier") != machine):
        raise ValueError("Server binding required")
    roster = tautulli_request("get_users", timeout=10)
    if not isinstance(roster, list):
        raise ValueError("Unexpected directory")
    owner, = [r for r in roster if r.get('is_admin') in (True, 1, '1')]
    # Existing application credential lookup. Neither analytics login can read Plex tokens.
    (token,), = read_local("SELECT plex_token FROM public.users WHERE username=%s AND plex_token IS NOT NULL",
                           (owner['username'],))
    shares = source.sharing(machine, owner, token)
    people = anyio.run(directory, settings)
    local = source.read(settings, "SELECT user_id,username,friendly_name FROM public.users")
    checked, members = source.corroborate(roster, local, owner, shares)
    return settings.server_id, machine, people, checked, members


def run_refresh(settings, *, manual=False):
    """Serialize discovery through commit. Closing the connection releases the session lock."""
    server = str(settings.server_id)
    if not settings.identity_machine_id or not settings.catalog_verified or settings.personal_enabled:
        raise ValueError("Viewer resolution requires a verified binding with personal reporting disabled")
    with closing(source.connect(settings, writer=True)) as conn, conn.cursor() as cur:
        cur.execute("SET statement_timeout='5s'")
        cur.execute("SET lock_timeout='1500ms'")
        cur.execute("SELECT pg_try_advisory_lock(hashtext('plexintel.viewer_sync'),hashtext(%s))", (server,))
        if not cur.fetchone()[0]:
            return {"status": "busy"}
        cur.execute("""SELECT run_id FROM public.pipeline_runs
                       WHERE status='success' AND delivery_type='scheduled'
                       AND schedule_key LIKE 'daily:%' AND completed_at > now() - interval '36 hours'
                       ORDER BY run_id DESC LIMIT 1""")
        latest = cur.fetchone()
        if not latest and not manual:
            return {"status": "no_recent_sync"}
        run_id = latest[0] if latest else 0
        cur.execute("""SELECT run_id,state,attempts,attempted_at > now() - interval '15 minutes'
                       FROM plexintel_analytics.viewer_refresh WHERE server_id=%s""", (server,))
        prior = cur.fetchone()
        attempts = prior[2] if prior and prior[0] == run_id else 0
        if attempts and not manual:
            if prior[1] == "success":
                return {"status": "current"}
            if attempts >= 3:
                return {"status": "manual_retry_required"}
            if prior[3]:
                return {"status": "backoff"}
        cur.execute("""INSERT INTO plexintel_analytics.viewer_refresh
                     (server_id, run_id, state, attempts, attempted_at)
                     VALUES (%s,%s,'running',%s,now())
                     ON CONFLICT(server_id) DO UPDATE SET
                       run_id=excluded.run_id, state='running', attempts=excluded.attempts,
                       attempted_at=excluded.attempted_at, counts=NULL""", (server, run_id, attempts + 1))
        # No open transaction during network reads. Interrupted work can be retried.
        conn.commit()
        try:
            evidence = collect(settings)
            rows = reconcile(conn, *evidence)
            counts = dict(Counter(row.status for row in rows.values()))
            cur.execute("""UPDATE plexintel_analytics.viewer_refresh
                           SET state='success', succeeded_at=now(), counts=%s WHERE server_id=%s""",
                        (Json(counts), server))
            conn.commit()
        except Exception:
            conn.rollback()
            cur.execute("UPDATE plexintel_analytics.viewer_refresh SET state='failed' WHERE server_id=%s",
                        (server,))
            conn.commit()
            log.warning("Viewer refresh failed run=%s attempt=%s", run_id, attempts + 1)
            raise RuntimeError("Viewer reconciliation failed") from None
        log.info("Viewer refresh complete run=%s attempt=%s counts=%s", run_id, attempts + 1, counts)
        return {"status": "success", "counts": counts}


def run_after_sync():
    return run_refresh(Settings.load())
