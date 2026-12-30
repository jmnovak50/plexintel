"""Synthetic server sharing, restricted database roles and label binding."""
from contextlib import closing
from unittest.mock import patch

import psycopg2
import pytest
from psycopg2 import sql

from api.services import viewer_directory as directory, viewer_identity as vi
from tests.test_viewer_identity import KEY, ROSTER, match, person
from tests.test_viewer_sync import MIGRATIONS, database  # noqa: F401

OWNER = dict(username='operator', user_id=7, is_active=1, is_archived=0, is_admin=1, friendly_name='Admin')
SOURCE = dict(ROSTER[0], friendly_name='Example')


def resolve(shares=(('88', 'new'),), source=SOURCE, local=None, previous=None, people=None):
    roster, members = directory.corroborate(
        [OWNER, source], local or [(16, 'new', 'Example'), (17, 'operator', 'Admin')], OWNER, shares)
    return match(people, roster, members, previous)[KEY]


def test_no_playback_needed_and_no_name_only_approval():
    first = resolve()
    assert first.status == 'verified' and first.local_id == 16
    assert resolve(shares=[('77', 'new')]).status == 'inactive'
    assert resolve(source=dict(SOURCE, user_id=77)).status == 'unresolved'
    assert resolve(shares=[('88','new'),('88','other')]).status == 'ambiguous'
    assert resolve(local=[(16,'new','unconfirmed')]).status == 'unresolved'
    assert resolve(source=dict(SOURCE,is_archived=True)).status == 'inactive'
    assert resolve(people=[person(external='1',plex_account_id='7')]).local_id == 17
    assert resolve(people=[person(plex_account_id='77')]).status == 'ambiguous'
    assert resolve(people=[person(), person(6,9,'77')]).status == 'ambiguous'
    previous = {KEY: first}
    assert resolve(previous=previous) == first
    assert resolve(previous=previous, local=[(19,'new','Example')]).status == 'changed'
    renamed = resolve(previous=previous, local=[(16,'new','Edited')],
                      source=dict(SOURCE,friendly_name='Edited'))
    assert renamed.status == 'verified' and renamed.provenance != first.provenance
    revoked = resolve(previous=previous, shares=[])
    assert revoked.status == 'inactive' and resolve(previous={KEY: revoked}).status == 'changed'


def test_plex_checks_machine_owner_size_and_acceptance():
    from xml.etree.ElementTree import fromstring
    account = fromstring('<user id="7" username="operator"/>')
    machine = fromstring('<MediaContainer><Device clientIdentifier="abc" owned="1" provides="server"/></MediaContainer>')
    shares = fromstring('<MediaContainer size="2"><SharedServer userID="88" acceptedAt="1" username="new"/>'
                        '<SharedServer userID="89" username="pending"/></MediaContainer>')
    with patch.object(directory, '_build_plex_headers', return_value={}), patch.object(directory, '_get') as get:
        get.side_effect = [account, machine, shares]
        assert directory.sharing('abc', OWNER, 'synthetic') == [('88','new')]
        for target, owner in [('other', OWNER), ('abc',dict(OWNER,user_id=6)), ('abc', OWNER)]:
            shares.set('size','3')
            get.side_effect = [account, machine, shares]
            with pytest.raises(ValueError):
                directory.sharing(target, owner, 'synthetic')


def test_restricted_roles_and_retirement(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('CREATE TABLE public.users(user_id integer PRIMARY KEY,username text,friendly_name text,plex_token text);'
                    'CREATE TABLE public.pipeline_runs(run_id bigint,status text,delivery_type text,schedule_key text,'
                    'completed_at timestamptz); INSERT INTO public.users VALUES(16,\'new\',\'Example\',NULL)')
        cur.execute('CREATE ROLE plexintel_viewer_owner NOLOGIN; CREATE ROLE plexintel_viewer_writer LOGIN;'
                    'CREATE ROLE plexintel_viewer_reader LOGIN;')
        db = sql.Identifier(conn.info.dbname)
        for _ in range(2):
            cur.execute(sql.SQL('GRANT CREATE ON DATABASE {} TO plexintel_viewer_owner').format(db))
            cur.execute('GRANT REFERENCES(user_id) ON public.users TO plexintel_viewer_owner;'
                        'SET LOCAL ROLE plexintel_viewer_owner')
            cur.execute((MIGRATIONS/'001_viewers.sql').read_text())
            cur.execute('RESET ROLE; REVOKE REFERENCES(user_id) ON public.users FROM plexintel_viewer_owner')
            cur.execute(sql.SQL('REVOKE CREATE ON DATABASE {} FROM plexintel_viewer_owner').format(db))
            cur.execute((MIGRATIONS/'002_access.sql').read_text())
        cur.execute('SET LOCAL ROLE plexintel_viewer_writer')
        roster, members = directory.corroborate([SOURCE], [(16,'new','Example')], OWNER, [('88','new')])
        from tests.test_viewer_sync import SETTINGS
        for _ in range(2):
            vi.reconcile(conn, SETTINGS.server_id, 'machine', [person()], roster, members)
        for command in ['DELETE FROM plexintel_analytics.viewer_link','SELECT * FROM plexintel_analytics.viewer_change',
                        'UPDATE plexintel_analytics.viewer_change SET changed_at=now()',
                        'TRUNCATE plexintel_analytics.viewer_change','SELECT plex_token FROM public.users',
                        'UPDATE public.pipeline_runs SET status=NULL','CREATE TABLE plexintel_analytics.test(x int)']:
            cur.execute('SAVEPOINT denied')
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(command)
            cur.execute('ROLLBACK TO denied')
        cur.execute('RESET ROLE; SET LOCAL ROLE plexintel_viewer_reader')

        def read(query, args):
            cur.execute(query, args)
            return cur.fetchall()

        assert vi.load_labels(SETTINGS, [person()], read)
        cur.execute('RESET ROLE; UPDATE public.users SET friendly_name=\'Changed\'; SET LOCAL ROLE plexintel_viewer_reader')
        assert not vi.load_labels(SETTINGS, [person()], read)
        cur.execute('RESET ROLE; SET LOCAL ROLE plexintel_viewer_owner')
        cur.execute((MIGRATIONS/'rollback.sql').read_text())
        cur.execute('SELECT count(*) FROM plexintel_analytics.viewer_change_retired')
        assert cur.fetchone() == (1,)
        conn.rollback()


def test_missing_or_privileged_login_has_no_fallback(tmp_path):
    from types import SimpleNamespace
    settings = SimpleNamespace(key_file=tmp_path/'source.key')
    with patch.object(directory.psycopg2, 'connect') as connect, patch.object(
            directory, 'get_database_url', return_value='host=db.invalid dbname=fixture sslmode=verify-full'):
        with pytest.raises(FileNotFoundError):
            directory.connect(settings)
        connect.assert_not_called()
        key = tmp_path/'plexintel_viewer_reader.key'
        key.write_text('synthetic')
        key.chmod(0o600)
        info = connect.return_value.info
        info.user = 'plexintel_viewer_reader'
        info.parameter_status.return_value = 'on'
        with pytest.raises(ValueError, match='login'):
            directory.connect(settings)
        connect.return_value.close.assert_called_once()
        assert connect.call_args.kwargs['sslmode'] == 'verify-full'
        assert connect.call_args.kwargs['user'] == info.user
