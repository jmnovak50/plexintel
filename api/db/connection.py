"""Application connections. Maintenance credentials never enter this module."""
import os
from contextvars import ContextVar
from functools import wraps

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn, cursor

RUNTIME = "plexintel_runtime"
JOBS = "plexintel_jobs"
JOBS_URL = "PLEXINTEL_JOBS_DATABASE_URL"


class DatabaseConfigurationError(RuntimeError):
    """Safe to report without exposing a DSN."""


def get_database_url() -> str | None:
    """Return only an explicitly configured destination. No implicit libpq login."""
    url = os.getenv("DATABASE_URL")
    if url is not None:
        return url.strip() or None
    if not os.getenv("DB_NAME"):
        return None
    return make_dsn(dbname=os.getenv("DB_NAME"), user=os.getenv("DB_USER"),
                    host=os.getenv("DB_HOST"), port=os.getenv("DB_PORT"),
                    password=os.getenv("DB_PASSWORD"), sslmode=os.getenv("PGSSLMODE"),
                    sslrootcert=os.getenv("PGSSLROOTCERT"), passfile=os.getenv("PGPASSFILE"))


def destination(dsn, role):
    try:
        params = parse_dsn(dsn or "")
    except (TypeError, psycopg2.Error):
        raise DatabaseConfigurationError("Invalid database configuration") from None
    if (params.get("user") != role or not params.get("host") or not params.get("dbname")
            or any(k in params for k in ("service", "options", "hostaddr"))
            or any(os.getenv(k) for k in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
            or "," in params["host"]):
        raise DatabaseConfigurationError(f"Expected an explicit database destination for {role}")
    if not params["host"].startswith("/") and params.get("sslmode") != "verify-full":
        raise DatabaseConfigurationError(f"{role} requires TLS verify-full")
    return params


def check_login(conn, role):
    """Check a newly connected session before exposing it to any caller."""
    try:
        with conn.cursor(cursor_factory=cursor) as cur:
            cur.execute("""
                SELECT session_user = %s AND current_user = session_user
                  AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                  AND NOT has_database_privilege(current_database(), 'CREATE')
                  AND NOT has_schema_privilege('public','CREATE')
                  AND NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members m
                      WHERE m.member=r.oid AND NOT (pg_get_userbyid(m.roleid)=CASE %s
                          WHEN 'plexintel_session_ingest' THEN 'plexintel_session_writer'
                          WHEN 'plexintel_history_login' THEN 'plexintel_history_reader'
                          ELSE '' END AND NOT m.admin_option))
                  AND NOT EXISTS (SELECT FROM pg_catalog.pg_class c
                      WHERE c.relowner=r.oid AND c.relnamespace='public'::regnamespace)
                FROM pg_catalog.pg_roles r WHERE rolname=session_user
            """, (role, role))
            if cur.fetchone() != (True,):
                raise DatabaseConfigurationError(f"Unexpected database privileges for {role}")
        conn.rollback()  # Return an idle connection, including for read-only callers.
        return conn
    except BaseException:
        conn.close()
        raise


def restricted_connection(dsn, role, **kwargs):
    if kwargs.keys() - {"connect_timeout", "cursor_factory", "options"}:
        raise DatabaseConfigurationError("Cannot override database identity or destination")
    destination(dsn, role)
    conn = psycopg2.connect(dsn, **kwargs)
    return check_login(conn, role)


_background = ContextVar("plexintel_background", default=False)


def background_job(func):
    """Scope in-process worker DB access without changing the server environment."""
    @wraps(func)
    def invoke(*args, **kwargs):
        token = _background.set(True)
        try:
            return func(*args, **kwargs)
        finally:
            _background.reset(token)
    return invoke


def connect_db(*, cursor_factory=None, **kwargs):
    role = JOBS if os.getenv("PLEXINTEL_DB_WORKLOAD") == "jobs" else RUNTIME
    if cursor_factory is not None:
        kwargs["cursor_factory"] = cursor_factory
    dsn = get_database_url()
    if _background.get() and role == RUNTIME:
        dsn = job_environment().get("DATABASE_URL")
        role = JOBS
    return restricted_connection(dsn, role, **kwargs)


def is_jobs(conn):
    return getattr(getattr(conn, "info", None), "user", None) == JOBS


def job_environment():
    """Construct a fresh environment for the existing pipeline and review worker."""
    source = os.environ
    keep = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TZ",
            "TMPDIR", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
            "PIPELINE_LOCK_PATH", "PIPELINE_LOG_PATH", "WATCH_HISTORY_RECONCILIATION_DAYS",
            "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"}
    env = {k: v for k, v in source.items() if k in keep}
    # A child of a jobs process keeps the same restricted destination.
    dsn = source.get(JOBS_URL) if source.get("PLEXINTEL_DB_WORKLOAD") != "jobs" else get_database_url()
    if dsn:
        params = destination(dsn, JOBS)
        if params.get("password") or not params.get("passfile"):
            raise DatabaseConfigurationError("Jobs require a password-free DSN with explicit passfile")
        env["DATABASE_URL"] = dsn
    env.update(PLEXINTEL_DB_WORKLOAD="jobs", PYTHON_DOTENV_DISABLED="1")
    return env


def select_jobs():
    """Called only by dedicated worker entry points, never on a web request."""
    env = job_environment()
    if not env.get("DATABASE_URL"):
        raise DatabaseConfigurationError(f"Configure {JOBS_URL} for this worker")
    for key in tuple(os.environ):
        if key.startswith(("DB_", "PG")) or key in (
            "DATABASE_URL", JOBS_URL, "PLEXINTEL_SELF_REPORT_CONFIG",
            "PLEXINTEL_ENROLLMENT_CONFIG", "WATCH_SESSIONS_DATABASE_URL",
            "WATCH_SESSIONS_CREDENTIALS_FILE", "WATCH_HISTORY_DATABASE_URL",
        ):
            del os.environ[key]
    os.environ.update(env)
