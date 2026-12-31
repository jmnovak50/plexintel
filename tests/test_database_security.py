"""Credential routing and schema compatibility without operator configuration."""
from contextlib import closing
import os
from unittest.mock import Mock

import pytest

from api.db import connection as db, schema


@pytest.mark.skipif(os.getenv("LOCAL_REGRESSION_GUARDS_READY") != "1",
                    reason="requires the guarded create.sql installation")
def test_fresh_runtime_user_lookup():
    with closing(db.connect_db()) as conn, conn.cursor() as cur:
        cur.execute("SELECT session_user, current_user, revision FROM public.plexintel_schema_version")
        assert cur.fetchone() == ("plexintel_runtime", "plexintel_runtime", 1)
        cur.execute("""
            SELECT attname FROM pg_attribute
            WHERE attrelid = 'public.users_full_v'::regclass AND attnum > 0 AND NOT attisdropped
              AND has_column_privilege(current_user, attrelid, attnum, 'SELECT')
        """)
        assert {name for name, in cur.fetchall()} == {
            "user_id", "username", "friendly_name", "created_at", "last_login", "modified_at",
        }
    from api.routes.admin_routes import _load_user_record
    assert _load_user_record("absent-runtime-probe") is None


@pytest.mark.parametrize("dsn", [
    None, "", "user=postgres dbname=db host=/tmp",
    "user=plexintel_runtime dbname=db host=db.invalid sslmode=require",
    "service=other user=plexintel_runtime dbname=db host=/tmp",
    "user=plexintel_jobs dbname=db host=/tmp",
])
def test_fail_before_authentication(dsn, monkeypatch):
    monkeypatch.delenv("PLEXINTEL_DB_WORKLOAD", raising=False)
    monkeypatch.setattr(db, "get_database_url", lambda: dsn)
    connect = Mock()
    monkeypatch.setattr(db.psycopg2, "connect", connect)
    with pytest.raises(db.DatabaseConfigurationError):
        db.connect_db()
    with pytest.raises(db.DatabaseConfigurationError):
        db.restricted_connection("host=/tmp dbname=db user=plexintel_runtime", db.RUNTIME, user="postgres")
    connect.assert_not_called()


def test_worker_never_inherits_other_destinations(monkeypatch):
    for name in ("DB_USER", "PGPASSWORD", "DATABASE_URL", "WATCH_HISTORY_DATABASE_URL",
                 "PLEXINTEL_ENROLLMENT_CONFIG", "PGPASSFILE", "UNEXPECTED_SECRET"):
        monkeypatch.setenv(name, "private-value")
    monkeypatch.delenv("PLEXINTEL_DB_WORKLOAD", raising=False)
    monkeypatch.delenv(db.JOBS_URL, raising=False)
    assert "DATABASE_URL" not in db.job_environment()
    with pytest.raises(db.DatabaseConfigurationError):
        db.select_jobs()
    dsn = "host=/tmp dbname=fixture user=plexintel_jobs"
    monkeypatch.setenv(db.JOBS_URL, dsn + " password=unexpected")
    with pytest.raises(db.DatabaseConfigurationError):
        db.job_environment()
    monkeypatch.setenv(db.JOBS_URL, dsn + " passfile=/tmp/example")
    env = db.job_environment()
    assert "private-value" not in env.values()
    assert env["DATABASE_URL"] == dsn + " passfile=/tmp/example"
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    monkeypatch.setattr(db, "restricted_connection", lambda dsn, role, **kw: role)
    assert db.background_job(db.connect_db)() == db.JOBS
    assert db.connect_db() == db.RUNTIME


@pytest.mark.parametrize("version", [None, (2, True), (1, False)])
def test_incompatible_revision_stops_before_workers(version, monkeypatch):
    from unittest.mock import MagicMock
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value = version
    monkeypatch.setattr(schema, "connect_db", lambda: conn)
    with pytest.raises(RuntimeError, match="migrate_database"):
        schema.ensure_app_schema()
    conn.close.assert_called_once()
    conn.commit.assert_not_called()
    assert cur.execute.call_count == 1
