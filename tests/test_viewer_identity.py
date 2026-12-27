"""Synthetic identifiers only. SQL rehearsal runs on an isolated fixture with transaction rollback."""
import os
from contextlib import closing
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extensions import parse_dsn

from api.services import viewer_identity as vi
from api.services.tracearr_client import Identity
from tests.test_tracearr_client import SERVER, uid


def person(account=4, identity=9, external='88', **kwargs):
    return Identity(id=uid(identity), email=None, accounts=[dict(
        server_id=SERVER, server_user_id=uid(account), external_user_id=external, username="Old name",
        server_type="plex", removed_at=None)], **kwargs)


MEMBERS = [(16, "new", "Example", [88])]
ROSTER = [dict(username="new", user_id=88, is_active=1, is_archived=0, is_admin=False)]
KEY = uid(4)


def match(people=None, roster=ROSTER, members=MEMBERS, prior=None):
    return vi.match(SERVER, 'test', people or [person()], roster, members, prior or {})


def test_authority_and_rename():
    old = match()
    assert old[KEY].local_id == 16 and old[KEY].status == 'verified'
    assert match([person(4).model_copy(update={'email': 'other@example.com'})], prior=old) == old
    assert match(members=[(88, 'new', 'name', [])])[KEY].status == 'unresolved'
    assert match(members=[(16, 'new', 'name', [88, 90])])[KEY].status == 'ambiguous'
    assert match(roster=[dict(ROSTER[0], is_active=0)])[KEY].status == 'inactive'
    assert match([person(plex_account_id='89')])[KEY].status == 'ambiguous'
    assert match([person(external='1', plex_account_id='88')], [dict(ROSTER[0], is_admin=True)])[KEY].status == 'verified'
    assert match([person(external='1')])[KEY].status == 'unresolved'


def test_merge_reassignment_and_deletion():
    first = match()
    merged = match([person(), person(5, 9, '89')])
    assert {x.status for x in merged.values()} == {'ambiguous'}
    changed = match([person(identity=10)], prior=first)
    assert changed[KEY].status == 'changed'
    assert match([person(identity=10)], prior=changed) == changed
    gone = match([person(5, 11)], prior=first)
    assert gone[KEY].status == 'revoked' and gone[uid(5)].status == 'changed'
    assert match([person(5, 11)], prior=gone) == gone
    assert match([person(), person(5, 11, '99')], prior=gone)[KEY].status != 'verified'
    p = person()
    p.accounts[0].removed_at = '2026-01-01'
    assert match([p])[KEY].status == 'inactive'


def test_labels_require_current_server_account_and_non_private_display():
    p = person()
    other = person(5, 10, '99').accounts[0]
    other.server_id = uid(22)
    p.accounts.append(other)
    rows = [(uid(9), KEY, '88', None, 'test', 'Example')]
    assert vi.resolve(SERVER, 'test', [p], rows) == {uid(9): (KEY, 'Example')}
    assert not vi.resolve(SERVER, 'another', [p], rows)
    assert not vi.resolve(SERVER, 'test', [person(identity=10)], rows)
    for unsafe in ['a@example.com', '88', 'Unmapped viewer 1', '', '<script>']:
        assert not vi.resolve(SERVER, 'test', [p], [(*rows[0][:-1], unsafe)])
    p.accounts[1].server_id = SERVER
    assert not vi.resolve(SERVER, 'test', [p], rows)


def test_optional_db():
    dsn = os.getenv("PLEXINTEL_STATS_TEST_DSN")
    if not dsn:
        pytest.skip("Requires isolated PostgreSQL")
    assert parse_dsn(dsn)["host"].startswith("/tmp/plexintel-stats-pg")
    migrations = Path("api/db/migrations/optional/historical")
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        cur.execute('CREATE TABLE IF NOT EXISTS public.users(user_id integer PRIMARY KEY)')
        cur.execute('INSERT INTO public.users(user_id) VALUES (16)')
        for _ in range(2):
            cur.execute((migrations/'001_viewers.sql').read_text())
            vi.reconcile(conn, SERVER, 'test', [person()], ROSTER, MEMBERS)
        cur.execute("SELECT count(*) FROM plexintel_analytics.viewer_change")
        assert cur.fetchone() == (1,)
        cur.execute("SAVEPOINT current_identity")
        assert vi.reconcile(conn, SERVER, 'test', [person(identity=11)], ROSTER, MEMBERS)[KEY].status == 'changed'
        cur.execute("ROLLBACK TO SAVEPOINT current_identity")
        cur.execute("SELECT status FROM plexintel_analytics.viewer_link")
        assert cur.fetchone() == ('verified',)
        cur.execute((migrations/'rollback.sql').read_text())
        cur.execute("SELECT to_regclass('plexintel_analytics.viewer_link')")
        assert cur.fetchone() == (None,)
        conn.rollback()


def test_new_evidence_prior_conflicts_and_same_name():
    pending = match(members=[(16, 'new', 'Example', [])])
    assert match(prior=pending)[KEY].status == 'verified'
    disputed = match(members=MEMBERS + [(18, 'other', 'Example', [88])])
    quarantined = match(prior=disputed)
    assert quarantined[KEY].status == 'changed'
    assert match(prior=quarantined) == quarantined
    missing = match(members=[(16, 'new', 'Example', [])], prior=disputed)
    assert match(prior=missing)[KEY].status == 'changed'
    assert match(people=[person(external='0')])[KEY].status == 'unresolved'
    rows = [(uid(9), KEY, '88', None, 'test', 'Example'),
            (uid(10), uid(5), '89', None, 'test', 'example')]
    assert not vi.resolve(SERVER, 'test', [person(), person(5, 10, '89')], rows)


def test_preview_never_opens_writer(monkeypatch, capsys):
    from scripts import reconcile_viewers as cli
    from api.services import viewer_directory as directory
    from types import SimpleNamespace

    monkeypatch.setattr(cli.Settings, 'load', lambda: SimpleNamespace(server_id=SERVER))
    monkeypatch.setattr(cli, 'collect', lambda *_: (SERVER, 'test', [person()], ROSTER, MEMBERS))
    monkeypatch.setattr(cli, 'run_refresh', lambda *_: pytest.fail('Writer opened'))
    monkeypatch.setattr(directory, "read", lambda *_: [])
    monkeypatch.setattr('sys.argv', ['reconcile_viewers'])
    cli.main()
    assert capsys.readouterr().out.strip() == "Preview {'verified': 1}"


def test_binding_mismatch_skips_directory(monkeypatch):
    from api.services import viewer_sync as cli
    from types import SimpleNamespace

    monkeypatch.setattr(cli, 'get_setting_value', lambda *_: 'test')
    monkeypatch.setattr(cli, 'tautulli_request', lambda *_a, **_kw: {'pms_identifier': 'other'})
    monkeypatch.setattr(cli, 'directory', lambda *_: pytest.fail('Wrong machine'))
    with pytest.raises(ValueError, match='binding'):
        cli.collect(SimpleNamespace(identity_machine_id='test', catalog_verified=True))
