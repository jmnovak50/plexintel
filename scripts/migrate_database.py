#!/usr/bin/env python3
"""Operator-only upgrade. No dotenv, fallback application login or implicit target."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import stat
import sys

import psycopg2
from psycopg2.extensions import parse_dsn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if __name__ == "__main__":
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
from api.db.connection import destination
from api.db.schema import SCHEMA_VERSION, apply_dimension_schema, apply_schema_updates

SECURITY = ROOT / "api/db/migrations/optional/security"


def migrate(path, *, rollback=False, dimensions=False, only=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid()):
        raise ValueError("Expected an operator-owned private DSN file")
    dsn = path.read_text().strip()
    user = parse_dsn(dsn).get("user")
    if not user or user.startswith("plexintel_") and user != "plexintel_maintenance":
        raise ValueError("Use a separate authorized operator")
    params = destination(dsn, user)
    if params.get('password'):
        raise ValueError("Use peer authentication or a private passfile")
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn, conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout='8s'")
        cur.execute("SET LOCAL search_path=pg_catalog,pg_temp")
        cur.execute("SELECT pg_advisory_xact_lock(184725,0)")
        cur.execute("SET LOCAL ROLE plexintel_schema_owner")
        cur.execute("""
            SELECT count(*)=3 AND bool_and(
                NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication)
                AND (rolname <> current_user OR NOT rolcanlogin)
                AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
                AND (rolname=current_user OR NOT (
                    has_schema_privilege(oid,'public','CREATE')
                    OR has_database_privilege(oid,current_database(),'CREATE'))))
            FROM pg_roles r WHERE rolname IN (current_user,'plexintel_jobs','plexintel_runtime')
        """)
        if cur.fetchone() != (True,):
            raise ValueError("Unexpected owner or workload privileges")
        cur.execute("SET LOCAL search_path=public,pg_catalog,pg_temp")
        cur.execute("SELECT to_regclass('public.plexintel_schema_version')")
        version = None
        if cur.fetchone()[0]:
            cur.execute("SELECT revision FROM public.plexintel_schema_version WHERE singleton")
            version = cur.fetchone()
        if version not in (None, (SCHEMA_VERSION,)) or (rollback and not version):
            raise ValueError("Unexpected schema revision")
        if dimensions:
            apply_dimension_schema(conn, only=only)
            return
        if rollback:
            cur.execute((SECURITY / "rollback.sql").read_text())
            return
        apply_schema_updates(conn, commit=False)
        for filename in ("locks.sql", "001_runtime.sql", "002_user_lookup.sql"):
            cur.execute((SECURITY / filename).read_text())


def main(dimensions=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn-file", type=Path, required=True)
    if dimensions:
        parser.add_argument("--only", metavar="MIGRATION.sql")
    else:
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--apply", action="store_true")
        action.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    try:
        migrate(args.dsn_file, rollback=getattr(args, "rollback", False),
                dimensions=dimensions, only=getattr(args, "only", None))
    except Exception as exc:
        parser.exit(1, f"Maintenance failed ({type(exc).__name__}, SQLSTATE "
                       f"{getattr(exc, 'pgcode', None)}). Verify target, owner, locks and schema.\n")
    print("Maintenance transaction committed.")


if __name__ == "__main__":
    main()
