"""Current Plex evidence for administrator labels, independent of playback ingestion."""
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import re
from xml.etree import ElementTree

import httpx
import psycopg2

from api.db.connection import get_database_url, check_login, destination
from api.services.plex_service import _build_plex_headers
from api.services.tracearr_client import private_text


def connect(settings, *, writer=False):
    # Use the configured database address, never its application login as a fallback.
    role = 'plexintel_viewer_writer' if writer else 'plexintel_viewer_reader'
    password = private_text(settings.key_file.with_name(role + '.key'), 256)
    if not password:
        raise ValueError('Missing viewer credentials')
    dsn = get_database_url() or ''
    params = psycopg2.extensions.parse_dsn(dsn)
    for name in ('password', 'passfile'):
        params.pop(name, None)
    params['user'] = role
    dsn = psycopg2.extensions.make_dsn(**params)
    tls = destination(dsn, role).get('sslmode')
    conn = psycopg2.connect(
        dsn, user=role, password=password, connect_timeout=3,
        sslmode=tls if tls in ('verify-ca', 'verify-full') else 'require',
        options='-c search_path=pg_catalog,pg_temp -c statement_timeout=5000 -c lock_timeout=1500'
                + ('' if writer else ' -c default_transaction_read_only=on'),
    )
    if conn.info.user != role or conn.info.parameter_status('is_superuser') != 'off':
        conn.close()
        raise ValueError('Unexpected viewer login')
    return check_login(conn, role)


def read(settings, query, args=()):
    with closing(connect(settings)) as conn, conn.cursor() as cur:
        cur.execute(query, args)
        return cur.fetchall()


def label_proof(username, label):
    return 'plex_directory:' + sha256((username + '\0' + (label or '')).encode()).hexdigest()


def _get(client, path, tag):
    response = client.get('https://plex.tv/' + path)
    if response.status_code != 200 or len(response.content) > 2_000_000:
        raise ValueError('Plex directory unavailable')
    root = ElementTree.fromstring(response.content)
    if root.tag != tag:
        raise ValueError('Unexpected Plex response')
    return root


def sharing(machine, owner, token):
    return live_shares(machine, _build_plex_headers(token), owner)[1]


def live_shares(machine, headers, expected_owner=None):
    """Verify the exact owned machine before reading accepted server shares."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', machine):
        raise ValueError('Invalid Plex machine')
    with httpx.Client(headers=headers, timeout=6, trust_env=False,
                      follow_redirects=False) as client:
        account = _get(client, 'users/account', 'user')
        owner = (account.get('id'), account.get('username'))
        if expected_owner is not None and owner != (str(expected_owner['user_id']), expected_owner['username']):
            raise ValueError('Plex owner mismatch')
        resources = _get(client, 'api/resources', 'MediaContainer')
        if sum(d.get('clientIdentifier') == machine and d.get('owned') == '1'
               and 'server' in d.get('provides', '').split(',') for d in resources) != 1:
            raise ValueError('Plex server mismatch')
        directory = _get(client, 'api/servers/' + machine + '/shared_servers', 'MediaContainer')
        if int(directory.get('size', '-1')) != len(directory) or any(
                d.tag != 'SharedServer' or not d.get('userID', '').isdecimal() for d in directory):
            raise ValueError('Incomplete Plex shares')
        if expected_owner is None and any(
                d.get('acceptedAt') and not re.fullmatch(r'[1-9][0-9]*', d.get('acceptedAt')) for d in directory):
            raise ValueError('Unverified share acceptance')
        # Never retain share tokens, addresses, email or the raw XML.
        return owner, [(d.get('userID'), d.get('username')) for d in directory if d.get('acceptedAt')]


def corroborate(roster, local, owner, shares):
    """Stable source IDs prove membership. The local row is only a synchronized label reference."""
    names = defaultdict(list)
    for key, name in shares:
        names[key].append(name)
    names[str(owner['user_id'])].append(owner['username'])
    by_name = Counter(t['username'] for t in roster)
    keys = defaultdict(list)
    checked = []
    for source in roster:
        row = {k: source[k] for k in ('user_id', 'username', 'friendly_name', 'is_admin',
                                      'is_archived', 'is_active')}
        key, name = str(row['user_id']), row['username']
        if not names[key]:
            row['_conflict'] = ('inactive', 'no_current_plex_share')
        elif not name or names[key] != [name] or by_name[name] != 1:
            row['_conflict'] = ('ambiguous', 'plex_directory_conflict')
        else:
            keys[(name, row.get('friendly_name'))].append(key)
            row['_proof'] = label_proof(name, row.get('friendly_name'))
        checked.append(row)
    return checked, [(uid, name, label, keys[(name, label)]) for uid, name, label in local]
