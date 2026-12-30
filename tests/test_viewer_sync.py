"""Synthetic post-sync integration tests. Require the isolated socket fixture for SQL."""
import asyncio
from contextlib import closing
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import anyio
import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn
import pytest

from api.services import pipeline_scheduler, viewer_identity as vi, viewer_sync as sync
from tests.test_viewer_identity import ROSTER, person
from tests.test_tracearr_client import SERVER

MIGRATIONS = Path('api/db/migrations/optional/historical')
SETTINGS = SimpleNamespace(server_id=SERVER, identity_machine_id='machine', catalog_verified=True,
                           personal_enabled=False)


@pytest.fixture
def database():
    dsn = os.environ.get('PLEXINTEL_STATS_TEST_DSN')
    if not dsn:
        pytest.skip('Requires disposable PostgreSQL fixture')
    params = parse_dsn(dsn)
    host = params['host']
    # macOS resolves /tmp to /private/tmp; retain the same private-root boundary.
    fixture_root = os.path.realpath('/tmp')
    resolved_host = os.path.realpath(host)
    assert host.startswith('/tmp/plexintel-stats-pg')
    assert resolved_host != fixture_root
    assert os.path.commonpath([resolved_host, fixture_root]) == fixture_root
    assert params['dbname'] == 'stats' and not params.get('hostaddr')
    name = 'test_viewers_' + uuid4().hex
    with closing(psycopg2.connect(dsn)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
            try:
                yield lambda: psycopg2.connect(**dict(params, dbname=name))
            finally:
                cur.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))


def test_sync_lifecycle_and_rollback(database, monkeypatch, caplog):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE public.users(user_id int PRIMARY KEY, username text, friendly_name text);
            INSERT INTO public.users VALUES (16,'new','Example');
            CREATE TABLE public.watch_history(watch_id int PRIMARY KEY,username text);
            INSERT INTO public.watch_history VALUES (1,'new'), (2,'another');
            CREATE TABLE public.watch_sessions(source_event_id bigint PRIMARY KEY,username text,source_user_id bigint);
            INSERT INTO public.watch_sessions VALUES (4,'new',88),(5,'new',99),(6,'new',101);
            CREATE TABLE public.watch_session_memberships(watch_id int,source_event_id bigint);
            INSERT INTO public.watch_session_memberships VALUES (1,4),(2,5);
            CREATE TABLE public.pipeline_runs(run_id bigint,delivery_type text,status text,schedule_key text,
                completed_at timestamptz);
            INSERT INTO public.pipeline_runs VALUES
                (1,'scheduled','failed','daily:2026-10-12',now()),
                (2,'manual','success',null,now()),(3,'scheduled','success','weekly:1',now());
        """)
        for _ in range(2):
            cur.execute((MIGRATIONS/'001_viewers.sql').read_text())
        conn.commit()

        def read(query, args=()):
            cur.execute(query, args)
            return cur.fetchall()

        def daily(n):
            cur.execute("INSERT INTO public.pipeline_runs VALUES (%s,'scheduled','success','daily:today',now())",(n,))
            conn.commit()

        calls = []
        def collect(settings):
            calls.append(1)
            assert sync.run_refresh(settings) == {'status': 'busy'}
            members = read(vi.MEMBERS)
            assert members == [(16, 'new', 'Example', [88])]
            return SERVER, 'machine', [person()], [dict(ROSTER[0], _proof=vi.label_proof('new','Example'))], members

        monkeypatch.setattr(sync.source, 'connect', lambda settings, writer: database())
        monkeypatch.setattr(sync, 'collect', collect)
        assert sync.run_refresh(SETTINGS)['status'] == 'no_recent_sync'
        daily(4)
        assert sync.run_refresh(SETTINGS)['counts'] == {'verified': 1}
        assert sync.run_refresh(SETTINGS)['status'] == 'current'
        assert len(calls) == 1
        daily(5)
        assert sync.run_refresh(SETTINGS)['counts'] == {'verified': 1}
        assert read('SELECT count(*) FROM plexintel_analytics.viewer_change') == [(1,)]
        conn.commit()  # Match the separate resolver transaction and its current time.
        assert vi.load_labels(SETTINGS, [person()], read)
        cur.execute("UPDATE plexintel_analytics.viewer_link SET verified_at=now()-interval '37 hours'")
        assert not vi.load_labels(SETTINGS, [person()], read)
        conn.rollback()
        for operation in ('UPDATE plexintel_analytics.viewer_change SET after_state=NULL',
                          'DELETE FROM plexintel_analytics.viewer_change',
                          'TRUNCATE plexintel_analytics.viewer_change'):
            with pytest.raises(psycopg2.errors.RaiseException, match='append-only'):
                cur.execute(operation)
            conn.rollback()
        assert read("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                       CROSS JOIN LATERAL aclexplode(c.relacl) a
                       WHERE n.nspname='plexintel_analytics' AND a.grantee=0""") == [(0,)]
        assert read("""SELECT count(*) FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a
                       WHERE n.nspname='plexintel_analytics' AND a.grantee=0""") == [(0,)]
        daily(6)
        def broken(writer, *args):
            writer.cursor().execute("UPDATE plexintel_analytics.viewer_link SET status='revoked'")
            raise RuntimeError('confidential failure details')
        with patch.object(sync, 'reconcile', broken):
            for attempt in range(1, 4):
                with pytest.raises(RuntimeError, match='Viewer reconciliation failed'):
                    sync.run_refresh(SETTINGS)
                assert read('SELECT state,attempts FROM plexintel_analytics.viewer_refresh') == [('failed',attempt)]
                assert read('SELECT status FROM plexintel_analytics.viewer_link') == [('verified',)]
                assert sync.run_refresh(SETTINGS)['status'] == ('backoff' if attempt < 3 else 'manual_retry_required')
                cur.execute("UPDATE plexintel_analytics.viewer_refresh SET attempted_at=now()-interval '16 minutes'")
                conn.commit()
        assert 'confidential' not in caplog.text
        assert sync.run_refresh(SETTINGS, manual=True)['status'] == 'success'
        assert read('SELECT status FROM public.pipeline_runs WHERE run_id=6') == [('success',)]
        assert read('SELECT count(*) FROM plexintel_analytics.viewer_change') == [(1,)]
        cur.execute((MIGRATIONS/'rollback.sql').read_text())
        conn.commit()
        for name in ['viewer_link','viewer_change','viewer_refresh']:
            assert read('SELECT to_regclass(%s)', ('plexintel_analytics.' + name,)) == [(None,)]
            assert read('SELECT count(*) FROM plexintel_analytics.' + name + '_retired') == [(1,)]


@pytest.mark.parametrize('enabled,status,expected', [
    ('false','success',0), ('true','success',1), ('true','failed',0),
    ('true','already_ran',1), ('true','already_running',0),
])
def test_scheduler_gate_and_error_isolation(enabled, status, expected, monkeypatch, capsys):
    monkeypatch.setenv('PLEXINTEL_VIEWER_SYNC_ENABLED', enabled)
    monkeypatch.setattr(pipeline_scheduler, '_refresh_task', None)
    async def stop(seconds):
        if pipeline_scheduler._refresh_task:
            await pipeline_scheduler._refresh_task
        raise asyncio.CancelledError()
    with (patch.object(pipeline_scheduler, 'run_scheduled_pipeline', return_value={'status':status}) as pipeline,
          patch('api.services.discovery_workflow.run_scheduled_discovery') as discovery,
          patch.object(sync, 'run_after_sync', side_effect=RuntimeError('private failure')) as refresh,
          patch.object(pipeline_scheduler.asyncio, 'sleep', stop)):
        with pytest.raises(asyncio.CancelledError):
            anyio.run(pipeline_scheduler._scheduler_loop, 60)
        pipeline.assert_called_once_with(triggered_by='app-scheduler')
        discovery.assert_called_once()
        assert refresh.call_count == expected
    assert 'private failure' not in capsys.readouterr().out
