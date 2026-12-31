"""Exercise the private schema-only restore with synthetic records and real restricted logins."""

from contextlib import closing
import os
from pathlib import Path
import secrets
import sys
import subprocess

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn

root = Path(sys.argv[1]).resolve(strict=True)
if (
    root.parent != Path("/tmp")
    or not root.name.startswith("plexintel-accept-")
    or root.stat().st_mode & 0o077
):
    raise RuntimeError("Expected a private acceptance directory")
base = dict(host=str(root / "socket"), port=5432, dbname="fixture", connect_timeout=2)
admin = psycopg2.connect(**base, user="testowner")
admin.autocommit = True
c = admin.cursor()
c.execute(
    "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_database()"
)
if c.fetchone() != (str(root / "data"), "", "fixture"):
    raise RuntimeError("Expected isolated fixture")
roles = (
    "runtime",
    "jobs",
    "viewer_reader",
    "viewer_writer",
    "session_ingest",
    "enrollment",
    "self_reader",
)
passwords = {role: secrets.token_urlsafe(32) for role in roles}
for role, password in passwords.items():
    c.execute(
        sql.SQL("ALTER ROLE {} PASSWORD %s").format(
            sql.Identifier("plexintel_" + role)
        ),
        (password,),
    )


def dsn(role, db="fixture"):
    return make_dsn(
        **{
            **base,
            "user": "plexintel_" + role,
            "password": passwords[role],
            "dbname": db,
        }
    )


def exercise(role, queries):
    with closing(psycopg2.connect(dsn(role))) as conn:
        with conn, conn.cursor() as q:
            q.execute(
                "SELECT current_user,session_user,rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=current_user"
            )
            assert q.fetchone() == ("plexintel_" + role, "plexintel_" + role, False)
            for statement in queries:
                q.execute(statement)
                if statement.startswith("SELECT has_function_privilege"):
                    assert q.fetchone() == (True,)
        print("PASS", role, len(queries))


def deny(role, statement):
    with closing(psycopg2.connect(dsn(role))) as conn:
        try:
            with conn.cursor() as q:
                q.execute(statement)
        except psycopg2.errors.InsufficientPrivilege:
            return
        raise AssertionError((role, statement))


migration = [sys.executable, '-B', 'scripts/migrate_database.py', '--dsn-file', str(root/'operator')]


def check_identity_grants():
    exercise("runtime", [
        "SELECT user_id, username, friendly_name, created_at, last_login, modified_at "
        "FROM public.users_full_v LIMIT 0"
    ])
    c.execute("""
        SELECT attname,
               has_column_privilege('plexintel_runtime', attrelid, attnum, 'SELECT'),
               has_column_privilege('plexintel_jobs', attrelid, attnum, 'SELECT')
          FROM pg_attribute
         WHERE attrelid = 'public.users_full_v'::regclass AND attnum > 0 AND NOT attisdropped
    """)
    columns = c.fetchall()
    assert {name for name, web, _ in columns if web} == {
        "user_id", "username", "friendly_name", "created_at", "last_login", "modified_at",
    }
    assert not any(jobs for _, _, jobs in columns)
    for column in ("plex_token", "plex_email"):
        if any(name == column for name, _, _ in columns):
            deny("runtime", f"SELECT {column} FROM public.users_full_v LIMIT 0")


# Exercise initial install and repair an already-recorded revision 1
# with the original missing grant.
check_identity_grants()
c.execute("REVOKE ALL ON public.users_full_v FROM plexintel_runtime")
deny("runtime", "SELECT username FROM public.users_full_v LIMIT 0")
c.execute("SELECT revision, pg_get_viewdef('public.users_full_v'::regclass) "
          "FROM public.plexintel_schema_version WHERE singleton")
before = c.fetchone()
assert before[0] == 1
subprocess.run(migration + ["--apply"], check=True)
c.execute("SELECT revision, pg_get_viewdef('public.users_full_v'::regclass) "
          "FROM public.plexintel_schema_version WHERE singleton")
assert c.fetchone() == before
check_identity_grants()
print("PASS initial and existing revision 1 identity grants, preserved view and restricted columns")


for role in roles:
    try:
        psycopg2.connect(dsn(role), password=secrets.token_hex(12)).close()
    except psycopg2.OperationalError as err:
        assert "password authentication failed" in str(err)
    else:
        raise AssertionError("Fixture login admitted an incorrect password")
    try:
        psycopg2.connect(dsn(role, "postgres")).close()
    except psycopg2.OperationalError as err:
        assert "reject" in str(err)
    else:
        raise AssertionError("Unexpected cross-database access")
    for stmt in (
        "CREATE SCHEMA unintended",
        "CREATE TABLE public.unintended(i int)",
        "CREATE ROLE unintended",
        "UPDATE public.users SET is_admin=true",
        "SELECT * FROM plexintel_ownership.personal_ownership",
        "DELETE FROM plexintel_ownership.ownership_change",
        "DELETE FROM plexintel_analytics.viewer_change",
        "SET ROLE plexintel_schema_owner",
    ):
        deny(role, stmt)
print("PASS 7 wrong-password, 7 cross-database and 56 protected action denials")
os.environ.update(DATABASE_URL=dsn("runtime"), PYTHON_DOTENV_DISABLED="1")
from api.db.users import get_or_create_user, get_user_by_email
from api.db.schema import ensure_app_schema
from api.predictive.publication import (
    install_staging,
    writer_lock,
    source_signature,
    PUBLISHED,
    SOURCE,
)
from api.services.watch_session_sync import require_session_writer

from api.db.connection import connect_db, restricted_connection, job_environment
from api.services import app_settings, pipeline_service

ensure_app_schema()
passfile = root / "jobs.pass"
passfile.write_text(f"*:5432:fixture:plexintel_jobs:{passwords['jobs']}\n")
passfile.chmod(0o600)
os.environ.update(PLEXINTEL_JOBS_DATABASE_URL=make_dsn(**base, user="plexintel_jobs", passfile=str(passfile)),
                  PIPELINE_LOCK_PATH=str(root / "pipeline.lock"), PIPELINE_LOG_PATH=str(root / "pipeline.log"))
with closing(connect_db()) as runtime:
    assert runtime.info.user == "plexintel_runtime"
for role in roles:
    with closing(restricted_connection(dsn(role), "plexintel_" + role)):
        pass
child = pipeline_service.build_pipeline_environment()
assert not {"PGPASSWORD", "PLEXINTEL_JOBS_DATABASE_URL", "DB_PASSWORD"} & child.keys()
subprocess.run([sys.executable, "-B", "-c",
    "from api.db.connection import select_jobs,connect_db;"
    "from api.db.schema import ensure_app_schema;"
    "select_jobs(); ensure_app_schema(); "
    "assert connect_db().info.user=='plexintel_jobs'"], check=True, env=child)
print("PASS actual schema preflight, jobs subprocess and seven guarded connections")
uid, _ = get_or_create_user("fixture", "fixture@example.invalid", "fixture")
assert get_user_by_email("fixture@example.invalid")["user_id"] == uid
assert get_or_create_user("fixture", "fixture@example.invalid", "new-fixture") == (
    uid,
    False,
)
print("PASS application login and identity lookup")
exercise(
    "runtime",
    [
        "SELECT * FROM app_settings LIMIT 0",
        "INSERT INTO user_feedback(username,rating_key,feedback) VALUES ('fixture',5,'interested')",
        "INSERT INTO pipeline_runs(delivery_type,status) VALUES('daily','started')",
        "UPDATE pipeline_runs SET status='success',completed_at=now() WHERE status='started'",
        "SELECT pg_try_advisory_xact_lock(100,1)",
    ],
)
exercise(
    "jobs",
    [
        "SELECT source_event_id,rating_key,username,source_reference_id FROM public.watch_sessions",
        "INSERT INTO library(rating_key,title,media_type,duration) VALUES(5,'Fixture','movie',90000)",
        "INSERT INTO watch_history(username,rating_key,watched_at,played_duration) VALUES ('fixture',5,now(),80)",
        "INSERT INTO media_embeddings(rating_key,embedding) VALUES (5,array_fill(0.1::real,ARRAY[768])::vector)",
        "SELECT rating_key FROM media_embeddings ORDER BY embedding <-> array_fill(0.2::real,ARRAY[768])::vector LIMIT 1",
        "INSERT INTO training_data(username,rating_key,label,embedding) VALUES('fixture',5,1,'[1,2,3]')",
        "SELECT * FROM training_data WHERE embedding IS NOT NULL",
        "INSERT INTO recommendations(username,rating_key,predicted_probability) VALUES('fixture',5,0.75)",
    ],
)
with closing(psycopg2.connect(dsn("jobs"))) as job, writer_lock(job):
    install_staging(job)
    assert source_signature(job)
    with job.cursor() as q:
        for table in SOURCE + PUBLISHED:
            if table == "user_feedback":
                deny("jobs", "LOCK TABLE public.user_feedback IN SHARE MODE")
                q.execute("SELECT public.lock_feedback_for_publication()")
                continue
            mode = "SHARE" if table in SOURCE else "SHARE ROW EXCLUSIVE"
            q.execute(f"LOCK TABLE public.{table} IN {mode} MODE")
        for target, helper in [
            ("app_settings", "lock_scoring_settings"),
            ("watch_sessions", "lock_grouped_history"),
        ]:
            q.execute(f"SELECT public.{helper}()")
            q.execute(
                "SELECT mode FROM pg_locks WHERE pid=pg_backend_pid() AND relation=%s::regclass",
                (target,),
            )
            assert (
                "ShareLock" if target == "app_settings" else "ShareRowExclusiveLock",
            ) in q.fetchall()
        q.execute(
            "INSERT INTO prepared_recommendations SELECT * FROM public.recommendations"
        )
        q.execute("DELETE FROM public.recommendations")
        q.execute(
            "INSERT INTO public.recommendations SELECT * FROM prepared_recommendations"
        )
    job.commit()
print(
    "PASS predictive lock, source fingerprint, temp staging and recommendation replacement"
)
exercise(
    "runtime",
    [
        "SELECT * FROM expanded_recs_w_label_v LIMIT 1",
        "SELECT * FROM library_catalog_v LIMIT 1",
        "SELECT * FROM watch_history_playback_v LIMIT 1",
        "SELECT * FROM recommendations WHERE username='fixture'",
    ],
)
with closing(psycopg2.connect(dsn("session_ingest"))) as conn, conn.cursor() as q:
    require_session_writer(q)
    q.execute("SELECT * FROM public.watch_session_policy")
exercise(
    "viewer_writer",
    [
        "SELECT run_id,status FROM pipeline_runs",
        "INSERT INTO plexintel_analytics.viewer_refresh(server_id,run_id,state,attempts,attempted_at) VALUES(gen_random_uuid(),1,'running',1,now())",
        "INSERT INTO plexintel_analytics.viewer_change(server_id,account_id,after_state) VALUES(gen_random_uuid(),gen_random_uuid(),'{}')",
    ],
)
exercise(
    "viewer_reader",
    [
        "SELECT user_id,username,friendly_name FROM users",
        "SELECT * FROM plexintel_analytics.viewer_link",
    ],
)
exercise(
    "self_reader",
    [
        "SELECT title,duration FROM public.library",
        "SELECT * FROM plexintel_ownership.resolve_self('a','b','c',gen_random_uuid(),'d')",
    ],
)
exercise(
    "enrollment",
    [
        "SELECT has_function_privilege(current_user,'plexintel_ownership.submit_enrollment(text,bytea)','EXECUTE')"
    ],
)
for role in ("runtime", "jobs", "self_reader"):
    deny(role, "SELECT plexintel_ownership.submit_enrollment('{}',NULL)")
for role in ("runtime", "jobs", "enrollment"):
    deny(
        role,
        "SELECT * FROM plexintel_ownership.resolve_self('a','b','c',gen_random_uuid(),'d')",
    )
for role in ("runtime", "jobs", "self_reader", "enrollment"):
    deny(role, "SELECT * FROM watch_sessions")
for stmt in (
    "ALTER TABLE public.users ADD COLUMN unintended int",
    "TRUNCATE public.library",
    "DELETE FROM public.watch_history",
    "CREATE EXTENSION hstore",
):
    deny("runtime", stmt)
deny("self_reader", "SELECT plex_token FROM public.users")
deny("jobs", "CREATE TABLE public.recommendations_new (id int)")
c.execute("SET ROLE plexintel_schema_owner")
c.execute("ALTER TABLE public.library ADD COLUMN fixture_migration int")
c.execute("ALTER TABLE public.library DROP COLUMN fixture_migration")
c.execute("ANALYZE public.library")
c.execute("RESET ROLE")
print("PASS migration, maintenance and 16 additional negative cases")
c.execute(Path("scripts/acceptance/locks.sql").read_text())
for fn in [
    "lock_feedback_for_publication",
    "lock_scoring_settings",
    "lock_grouped_history",
]:
    deny("runtime", f"SELECT public.{fn}()")
deny("jobs", "SELECT ip_address FROM public.watch_sessions")
deny("jobs", "SELECT plex_token FROM public.users")
deny("jobs", "SELECT * FROM public.users_full_v")
deny("jobs", "UPDATE public.app_settings SET raw_value=NULL")
deny("jobs", "DELETE FROM public.user_feedback")
print("PASS 8 lock and column boundary denials")
from unittest.mock import patch
from fastapi.testclient import TestClient
from api import main
from api.services import watch_analytics
from types import SimpleNamespace

c.execute("UPDATE users SET is_admin=true WHERE user_id=%s", (uid,))
watch_analytics.verify_actor(
    SimpleNamespace(
        user_id=uid,
        plex_username="fixture",
        email="fixture@example.invalid",
        is_admin=True,
    )
)
app_settings.save_settings(updates={"pipeline.enabled": False}, clear_keys=[], updated_by="fixture")
c.execute("""INSERT INTO embedding_feature_config(config_id, metadata, active)
    VALUES ('synthetic', '{"media_dimensions":768,"user_dimensions":768}', true)""")
from api.services.dimension_review_worker import dispatch_review
dispatch_review()
with TestClient(main.app) as client:
    assert client.get("/api/library/health").status_code == 200
    assert client.get("/api/library/by_id/5").json()["title"] == "Fixture"
    assert client.get("/api/admin/me").status_code == 401
    # Only the Plex login is synthetic. Sessions, user lookups, preference
    # reads and the admin checks use the deployed routes and runtime login.
    for name, is_admin in (("fixture", True), ("ordinary", False)):
        profile = {"username": name, "email": name + "@example.invalid"}
        with patch("api.services.plex_service.poll_plex_pin", return_value="fixture"), \
             patch("api.routes.auth_routes.get_plex_user_info", return_value=profile):
            assert client.get("/api/auth/status/123").json()["authenticated"]
        me = client.get("/api/admin/me")
        assert me.status_code == 200 and me.json()["is_admin"] is is_admin
        assert me.json()["username"] == name
        display = client.get("/api/me/display-preferences")
        email = client.get("/api/me/email-preferences")
        assert display.status_code == 200 and "timezones" in display.json()
        assert email.status_code == 200 and email.json()["username"] == name
        users = client.get("/api/admin/users")
        assert users.status_code == (200 if is_admin else 403)
        if is_admin:
            assert any(row["username"] == name for row in users.json()["users"])
        # No frontend build is needed to test the server-side navigation gate.
        with patch.object(main, "FileResponse", return_value=main.ORJSONResponse({"page": "admin"})):
            page = client.get("/admin", follow_redirects=False)
        assert page.status_code == (200 if is_admin else 307)
        if not is_admin:
            assert page.headers["location"] == "/"
print("PASS restricted identity, preferences, Persona View and admin navigation allow/deny")
print("PASS restricted FastAPI startup, worker lifecycle, settings, admin actor and catalog")
slot = pipeline_service.get_pipeline_schedule_slot()["schedule_key"]
c.execute("INSERT INTO pipeline_runs(delivery_type,status,schedule_key,completed_at) VALUES('scheduled','success',%s,now())", (slot,))
app_settings.save_settings(updates={"pipeline.enabled": True}, clear_keys=[], updated_by="fixture")
assert pipeline_service.run_scheduled_pipeline()["status"] == "already_ran"
assert pipeline_service.purge_pipeline_runs(keep=1)["deleted_count"] >= 1
app_settings.save_settings(updates={"pipeline.enabled": False}, clear_keys=[], updated_by="fixture")
print("PASS scheduled run deduplication and restricted retention")
from tests.test_tracearr_client import config, mock, event, metadata, response, SERVER, END
from tests.test_watch_analytics import query, MCPAuthContext
from tests.test_viewer_identity import person, ROSTER
from api.services.viewer_identity import reconcile
import anyio

def transport(req):
    if req.url.path.endswith('/history'):
        assert req.url.params['server_id'] == SERVER
        return response([event(5)])
    return metadata(req)

actor = MCPAuthContext(user_id=uid, plex_username="fixture", email="fixture@example.invalid",
                       is_admin=True, auth_method="jwt")
with patch.object(watch_analytics, "Tracearr", side_effect=lambda cfg: mock(cfg, transport)):
    report = anyio.run(watch_analytics.build_report, actor, query(), END, config(root))
    assert report
print("PASS synthetic Tracearr HTTP transport, real server report with restricted local reads")

from api.services.watch_history_sync import apply_current_groups
from api.services.user_sync_service import sync_users_from_tautulli
from api.services import metadata_ingestion
from tests.test_metadata_ingestion import raw
from uuid import uuid4
with closing(restricted_connection(job_environment()["DATABASE_URL"], "plexintel_jobs")) as conn, conn.cursor() as q:
    metadata_ingestion.accept(q, metadata_ingestion.normalize_metadata(9, raw(9)), operation_id=uuid4())
    q.execute("SELECT title FROM public.library WHERE rating_key=9")
    assert q.fetchone() == ("Fixture 9",)
    sync_users_from_tautulli(
        conn, q, fetch_users=lambda: [{"username": "fixture2", "friendly_name": "New"}]
    )
    sync_users_from_tautulli(
        conn,
        q,
        fetch_users=lambda: [{"username": "fixture2", "friendly_name": "Updated"}],
    )
    q.execute("SELECT friendly_name FROM public.users WHERE username='fixture2'")
    assert q.fetchone() == ("Updated",)
    event = dict(
        id=900,
        reference_id=900,
        rating_key=5,
        user="fixture2",
        title="Fixture",
        media_type="movie",
        date=1700000010,
        play_duration=75,
        percent_complete=80,
        group_ids="900",
        group_count=1,
    )
    assert apply_current_groups(conn, q, [event], None)["inserted"] == 1
    assert apply_current_groups(conn, q, [event], None)["unchanged"] == 1
    conn.commit()
print("PASS synchronized users, grouped history insert and replay")
from tests.test_watch_history_playback import event as raw_event, mock_source
from api.services.watch_session_sync import ingest_sessions
row = raw_event(900, rating_key=5, user="fixture2", reference_id=900, user_id=88)
with closing(restricted_connection(dsn("session_ingest"), "plexintel_session_ingest")) as worker:
    result = ingest_sessions(worker, fetch=mock_source([row], [row]))
    assert result["inserted"] == 1 and result["errors"] == result["failed"] == 0
    assert ingest_sessions(worker, fetch=mock_source([row], [row]))["unchanged"] == 1
c.execute("SELECT watch_id FROM public.watch_session_memberships WHERE source_event_id=900")
assert c.fetchone() == (900,)
print("PASS restricted raw ingestion, membership and replay")

c.execute("SELECT user_id FROM users WHERE username='fixture2'")
local_id = c.fetchone()[0]
from api.services import viewer_directory
settings = config(root)
for role in ("viewer_writer", "viewer_reader"):
    key = root / ("plexintel_" + role + ".key")
    key.write_text(passwords[role])
    key.chmod(0o600)
with closing(viewer_directory.connect(settings, writer=True)) as writer, writer:
    roster = [dict(ROSTER[0], username="fixture2", _proof=viewer_directory.label_proof("fixture2", "Updated"))]
    links = reconcile(writer, SERVER, 'test', [person()], roster, [(local_id, "fixture2", "Updated", [88])])
    assert [link.status for link in links.values()] == ['verified']
assert viewer_directory.read(settings, "SELECT local_id FROM plexintel_analytics.viewer_link") == [(local_id,)]
print("PASS metadata acceptance and viewer reconciliation with dedicated keys")

# Only a private Unix socket on the standard port, so the application uses its
# actual pinned connectors. No OAuth, Plex or Tracearr service is contacted.
from hashlib import sha256
import time
from pydantic import SecretStr
from tests.test_tracearr_client import uid as uuid_text
from api.services import enrollment, verified_self

secret = secrets.token_bytes(32)
c.execute("""INSERT INTO plexintel_analytics.viewer_refresh
 (server_id,run_id,state,attempts,attempted_at,succeeded_at)
 VALUES(%s,2,'success',1,now(),now())""", (SERVER,))
c.execute("""INSERT INTO plexintel_ownership.enrollment_config
 (issuer,client_id,verification_key,server_id,machine_id) VALUES(%s,'fixture',%s,%s,'test')""",
 (enrollment.ISSUER,secret,SERVER))
cfg = SimpleNamespace(client_id='fixture', server=SERVER, machine='test', db_host=base['host'],
                      db_name='fixture', db_password=SecretStr(passwords['enrollment']),
                      db_ca=root/'unused-on-unix', evidence_key=SecretStr(secret.hex()))
subject = enrollment.Subject((enrollment.ISSUER, 'synthetic'), 'fixture', int(time.time())+180, 'example')
evidence = enrollment.Evidence(88, '88', None, uuid_text(4), uuid_text(9), sha256(b'fixture2').hexdigest())
preview = enrollment.submit(cfg, subject, 'preview', evidence)
assert enrollment.submit(cfg, subject, 'confirm', evidence, preview) == 'created'
cfg.db_password = SecretStr(passwords['self_reader'])
assert verified_self.resolve(cfg, subject.key).local == local_id
try:
    verified_self.resolve(cfg, (enrollment.ISSUER, 'other'))
except watch_analytics.AnalyticsError:
    pass
else:
    raise AssertionError("Unexpected access")
c.execute("SELECT count(*) FROM plexintel_ownership.ownership_change")
assert c.fetchone() == (1,)
for role in roles:
    deny(role, "UPDATE plexintel_ownership.ownership_change SET revision=777")
    deny(role, "ALTER ROLE plexintel_schema_owner LOGIN")
    deny(role, "ALTER FUNCTION public.lock_grouped_history() SECURITY INVOKER")
print("PASS synthetic proof, enrollment, personal resolver, cross-subject denial, immutable audit")

from concurrent.futures import ThreadPoolExecutor
from api.predictive.contracts import ContractError

with closing(psycopg2.connect(dsn("jobs"))) as job, closing(psycopg2.connect(dsn("jobs"))) as other:
    with job.cursor() as q, other.cursor() as contender:
        with writer_lock(job):
            try:
                with writer_lock(other):
                    raise AssertionError("Two predictive writers")
            except ContractError:
                other.rollback()
        with writer_lock(other):
            pass
        for table, fn in [("app_settings","lock_scoring_settings"),("watch_sessions","lock_grouped_history")]:
            c.execute("BEGIN")
            try:
                c.execute(f"LOCK TABLE public.{table} IN ROW EXCLUSIVE MODE")
                try:
                    q.execute(f"SELECT public.{fn}()")
                except psycopg2.errors.LockNotAvailable:
                    job.rollback()
                else:
                    raise AssertionError("NOWAIT failed")
            finally:
                c.execute("ROLLBACK")
            q.execute(f"SELECT public.{fn}()")
            job.rollback()
        with closing(psycopg2.connect(dsn("runtime"))) as web, web.cursor() as w:
            w.execute("UPDATE public.user_feedback SET feedback=feedback")
            with ThreadPoolExecutor(1) as pool:
                q.execute("SET LOCAL statement_timeout='5s'")
                pending = pool.submit(q.execute, "SELECT public.lock_feedback_for_publication()")
                for _ in range(100):
                    c.execute("SELECT cardinality(pg_blocking_pids(%s))", (job.get_backend_pid(),))
                    if c.fetchone()[0]:
                        break
                    time.sleep(.02)
                else:
                    raise AssertionError("Missing feedback wait")
                job.cancel()
                try:
                    pending.result(timeout=3)
                except psycopg2.errors.QueryCanceled:
                    job.rollback()
                else:
                    raise AssertionError("Cancellation was lost")
            web.rollback()
            q.execute("SELECT public.lock_feedback_for_publication()")
            job.commit()
            w.execute("SET LOCAL lock_timeout='1s'")
            w.execute("UPDATE public.user_feedback SET feedback=feedback")
            web.rollback()
        with writer_lock(job):
            q.execute("SELECT public.lock_grouped_history()")
            q.execute("DELETE FROM recommendations")
            c.execute("SELECT pg_terminate_backend(%s,3000)", (job.get_backend_pid(),))
            assert c.fetchone() == (True,)
        with writer_lock(other):
            contender.execute("SELECT public.lock_grouped_history()")
            contender.execute("SELECT count(*) FROM recommendations")
            assert contender.fetchone() == (1,)
print("PASS NOWAIT, blocked writer cancellation, commit, rollback, terminated session and advisory lock recovery")

subprocess.run(migration+['--rollback'], check=True)
try:
    ensure_app_schema()
except RuntimeError as exc:
    assert 'migrate_database' in str(exc)
else:
    raise AssertionError("Retired schema accepted")
deny("jobs", "SELECT user_id FROM public.users")
deny("runtime", "SELECT * FROM public.library")
deny("runtime", "SELECT username FROM public.users_full_v")
assert verified_self.resolve(cfg, subject.key).local == local_id
c.execute("SELECT count(*) FROM plexintel_ownership.ownership_change")
assert c.fetchone() == (1,)
# Fail late in the grant manifest. No partially installed helper can escape.
c.execute("ALTER TABLE public.metadata_ingestion_events RENAME TO missing_fixture_table")
assert subprocess.run(migration+['--apply'], capture_output=True).returncode != 0
c.execute("SELECT to_regprocedure('public.lock_grouped_history()'), count(*) "
          "FROM public.plexintel_schema_version")
assert c.fetchone() == (None, 0)
c.execute("ALTER TABLE public.missing_fixture_table RENAME TO metadata_ingestion_events")
subprocess.run(migration+['--apply'], check=True)
ensure_app_schema()
check_identity_grants()
c.execute("UPDATE public.plexintel_schema_version SET revision=2")
assert subprocess.run(migration+['--apply'], capture_output=True).returncode != 0
try:
    ensure_app_schema()
except RuntimeError as exc:
    assert 'migrate_database' in str(exc)
else:
    raise AssertionError("Future version accepted")
c.execute("UPDATE public.plexintel_schema_version SET revision=1")
ensure_app_schema()
print("PASS rollback, grant withdrawal, retained evidence, reinstall, future revision denial")
