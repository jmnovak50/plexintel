"""Administrator label evidence only. Nothing here grants access to a report."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from uuid import UUID
import re

from psycopg2.extras import Json

from api.services.tracearr_client import AnalyticsError
from api.services.viewer_directory import label_proof

# Historical assessment only. Daily discovery uses current Plex shares.
MEMBERS = """
 WITH evidence AS (
    SELECT DISTINCT s.username, s.source_user_id
    FROM public.watch_session_memberships m
    JOIN public.watch_sessions s ON s.source_event_id=m.source_event_id
    JOIN LATERAL (
        SELECT 1 FROM public.watch_history h
        WHERE h.watch_id=m.watch_id AND h.username=s.username LIMIT 1
    ) confirmed ON true
    WHERE s.source_user_id IS NOT NULL
 )
 SELECT u.user_id, u.username, u.friendly_name,
        array_remove(array_agg(e.source_user_id),NULL)
 FROM public.users u LEFT JOIN evidence e ON e.username=u.username
 GROUP BY u.user_id
"""


@dataclass(frozen=True)
class Link:
    machine_id: str
    external_id: str
    global_id: str | None
    identity_id: str
    local_id: int | None
    status: str
    provenance: str


def directory(server, people):
    for person in people:
        for account in person.accounts:
            if str(account.server_id) == str(server) and account.server_type == 'plex':
                yield person, account


def match(server, machine, people, roster, members, previous):
    """Compare server-specific IDs to corroborated local source keys. Never join on email."""
    if not machine or not roster or not members:
        raise AnalyticsError('identity_source_incomplete')
    by_source = defaultdict(list)
    history = defaultdict(list)
    for row in roster:
        key = str(row.get('user_id'))
        if key.isdecimal() and int(key) > 0:
            by_source[key].append(row)
    for local, username, _, ids in members:
        for key in ids:
            history[str(key)].append((local, username, len(ids)))
    entries = list(directory(server, people))
    if not entries or len({a.server_user_id for _, a in entries}) != len(entries):
        raise AnalyticsError('identity_source_incomplete')
    counts = Counter(a.external_user_id for _, a in entries)
    owners = Counter(p.id for p, _ in entries)
    result = {}
    for p, a in entries:
        account = str(a.server_user_id)
        external = a.external_user_id
        global_id = str(p.plex_account_id) if p.plex_account_id else None
        # Plex owner alias 1 has meaning only on this machine.
        key = global_id if external == '1' else external
        sources, candidates = by_source[key], history[key]
        local = None
        if a.removed_at:
            status, why = 'inactive', 'tracearr_removed'
        elif not external.isascii() or not external.isdecimal() or int(external) <= 0:
            status, why = 'unresolved', 'missing_plex_identifier'
        elif counts[external] != 1 or owners[p.id] != 1 or len(sources) > 1 or len(candidates) > 1:
            status, why = 'ambiguous', 'multiple_accounts_or_sources'
        elif global_id and external != '1' and global_id != external:
            status, why = 'ambiguous', 'global_account_conflict'
        elif sources and '_conflict' in sources[0]:
            status, why = sources[0]['_conflict']
        elif not sources or not candidates:
            status, why = 'unresolved', 'missing_external_or_local_evidence'
        else:
            row = sources[0]
            candidate, name, n = candidates[0]
            if row.get('is_active') not in (1, True, '1') or row.get('is_archived') not in (0, False, '0'):
                status, why = 'inactive', 'tautulli_inactive'
            elif n != 1 or row.get('username') != name:
                status, why = 'ambiguous', 'local_membership_conflict'
            elif (external == '1') != (row.get('is_admin') in (True, 1, '1')):
                status, why = 'ambiguous', 'owner_conflict'
            else:
                local = candidate
                status = 'verified'
                why = row.get('_proof') or ('owner_global' if external == '1' else 'external') + '_tautulli_membership'
        result[account] = Link(machine, external, global_id, str(p.id), local, status, why)
    locals_used = Counter(v.local_id for v in result.values() if v.local_id is not None)
    for account, link in list(result.items()):
        old = previous.get(account)
        if link.local_id and locals_used[link.local_id] > 1:
            result[account] = replace(link, local_id=None, status='ambiguous', provenance='duplicate_local')
        elif old and old.status == link.status == 'verified' and old == replace(link, provenance=old.provenance):
            # Same local row and stable source IDs. A synchronized label edit is auditable.
            continue
        elif old and old.status == 'changed':
            # Keep the initial reason stable across identical refreshes.
            result[account] = replace(link, status='changed', provenance=old.provenance)
        elif old and old.status == 'ambiguous' and link.status != 'ambiguous':
            result[account] = replace(link, status='changed', provenance='prior_ambiguity')
        elif old and (old.status in ('revoked', 'inactive') or
                      (old.status == 'verified' and link.status != 'inactive' and old != link) or
                      (old.machine_id, old.identity_id, old.external_id) !=
                      (link.machine_id, link.identity_id, link.external_id)):
            # Preserve the former assertion. Repeated imports cannot silently approve a reassignment.
            if old.status != 'inactive' or link.status != 'inactive':
                result[account] = replace(link, status='changed', provenance='requires_review')
        elif link.local_id and any(k != account and (v.local_id == link.local_id or
                                   v.identity_id == link.identity_id or v.external_id == link.external_id)
                                   for k, v in previous.items()):
            result[account] = replace(link, status='changed', provenance='reassigned_account')
    for key, old in previous.items():
        if key not in result:
            result[key] = replace(old, status='revoked', provenance='missing_from_directory')
    return result


PREVIOUS = """SELECT account_id::text,machine_id,external_id,global_id,identity_id::text,
              local_id,status,provenance FROM plexintel_analytics.viewer_link WHERE server_id=%s"""


def previous_links(rows):
    return {key: Link(*values) for key, *values in rows}


def reconcile(conn, server, machine, people, roster, members):
    """Caller owns commit. Serialize a complete snapshot and record only state transitions."""
    server = str(server)
    with conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout='1500ms'")
        cur.execute("SET LOCAL statement_timeout='5s'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('plexintel.viewer_sync'),hashtext(%s))", (server,))
        cur.execute(PREVIOUS + " FOR UPDATE", (server,))
        old = previous_links(cur)
        rows = match(UUID(server), machine, people, roster, members, old)
        for key, row in rows.items():
            prev = old.get(key)
            if row != prev:
                cur.execute("""INSERT INTO plexintel_analytics.viewer_change
                    (server_id,account_id,before_state,after_state) VALUES (%s,%s,%s,%s)""",
                    (server, key, Json(asdict(prev)) if prev else None, Json(asdict(row))))
            cur.execute("""INSERT INTO plexintel_analytics.viewer_link AS current_link
                (server_id,account_id,machine_id,external_id,global_id,identity_id,local_id,status,provenance,verified_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s='verified' THEN transaction_timestamp() END)
                ON CONFLICT(server_id,account_id) DO UPDATE SET
                  machine_id=excluded.machine_id,external_id=excluded.external_id,global_id=excluded.global_id,
                  identity_id=excluded.identity_id,local_id=excluded.local_id,status=excluded.status,
                  provenance=excluded.provenance,observed_at=transaction_timestamp(),
                  verified_at=coalesce(excluded.verified_at,current_link.verified_at)""",
                (server, key, *asdict(row).values(), row.status))
    return rows


def resolve(server, machine, people, rows):
    """Require a current, unambiguous directory match before using any friendly label."""
    entries = list(directory(server, people))
    counts = Counter(p.id for p, _ in entries)
    external = Counter(a.external_user_id for _, a in entries)
    accounts = Counter(a.server_user_id for _, a in entries)
    current = {(str(p.id), str(a.server_user_id), a.external_user_id, str(p.plex_account_id or ''))
               for p, a in entries if not a.removed_at and counts[p.id] == external[a.external_user_id]
               == accounts[a.server_user_id] == 1}
    labels = {}
    for identity, account, key, global_id, bound, label in rows:
        label = ' '.join((label or '').split())
        if (machine and bound == machine and (identity, account, key, global_id or '') in current
                and re.fullmatch(r"[\w .’'-]{1,64}", label) and not label.isdecimal()
                and not label.casefold().startswith('unmapped viewer ') and label not in (key, global_id, account, identity)):
            labels[identity] = (account, label)
    names = Counter(v[1].casefold() for v in labels.values())
    return {k: v for k, v in labels.items() if names[v[1].casefold()] == 1}


def load_labels(settings, people, read):
    rows = read("""SELECT l.identity_id::text,l.account_id::text,l.external_id,l.global_id,l.machine_id,u.friendly_name,
                          u.username,l.provenance
                   FROM plexintel_analytics.viewer_link l JOIN public.users u ON l.local_id=u.user_id
                   WHERE l.server_id=%s AND l.status='verified'
                   AND l.verified_at BETWEEN now() - interval '36 hours' AND now()""",
                (str(settings.server_id),))
    # A local rename or label edit cannot silently change a verified label between refreshes.
    valid = [row[:6] for row in rows if row[6] and row[7] == label_proof(row[6], row[5])]
    return resolve(settings.server_id, settings.identity_machine_id, people, valid)
