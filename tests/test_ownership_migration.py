"""Ownership DDL only in the existing disposable, private socket fixture."""
from contextlib import closing, contextmanager
from pathlib import Path

import psycopg2
from psycopg2 import errors, sql
import pytest

from tests.test_viewer_sync import database  # noqa: F401


MIGRATIONS = Path("api/db/migrations/optional/ownership")
INSTALL = (MIGRATIONS / "001_ownership.sql").read_text()
RETIRE = (MIGRATIONS / "rollback.sql").read_text()
OWNER = "SET LOCAL ROLE plexintel_ownership_owner"
INSERT = """INSERT INTO plexintel_ownership.personal_ownership
    (issuer, subject, local_id, plex_account_id, verification_method, provenance)
    VALUES (%s, %s, %s, %s, 'plex_pin', 'plex.tv/users/account') RETURNING binding_id"""
FIRST = ("https://issuer.invalid/", "Subject", 1, 9001)


@contextmanager
def rejected(cur, error=psycopg2.Error):
    cur.execute("SAVEPOINT rejected")
    with pytest.raises(error):
        yield
    cur.execute("ROLLBACK TO rejected")


@pytest.fixture
def installed(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE public.users(user_id int PRIMARY KEY, username text);
            INSERT INTO public.users VALUES (1,'first'),(2,'second');
            CREATE ROLE plexintel_ownership_owner NOLOGIN;
        """)
        db = sql.Identifier(conn.info.dbname)
        cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO plexintel_ownership_owner").format(db))
        cur.execute("GRANT REFERENCES(user_id) ON public.users TO plexintel_ownership_owner")
        with rejected(cur, errors.RaiseException):
            cur.execute(INSTALL)
        cur.execute(OWNER)
        cur.execute(INSTALL)
        cur.execute("RESET ROLE; REVOKE REFERENCES(user_id) ON public.users FROM plexintel_ownership_owner")
        cur.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM plexintel_ownership_owner").format(db))
        cur.execute(OWNER)
        cur.execute("SELECT count(*) FROM plexintel_ownership.personal_ownership")
        assert cur.fetchone() == (0,)
        yield cur
        conn.rollback()


def test_conflicts_immutable_proof_and_revision(installed):
    cur = installed
    cur.execute(INSERT, FIRST)
    binding = cur.fetchone()[0]
    for assignment in [
        "issuer='https://new.invalid/'", "subject='subject'", "local_id=2", "local_id=NULL",
        "plex_account_id=9002", "verified_at=now()", "provenance='untrusted'",
        "verification_method='email'", "revoked_at=now()",
    ]:
        with rejected(cur, errors.RaiseException):
            cur.execute(f"""UPDATE plexintel_ownership.personal_ownership
                SET status='suspended',revision=2,{assignment}""")
    for status in ("active", "suspended"):
        if status == "suspended":
            cur.execute("UPDATE plexintel_ownership.personal_ownership SET status='suspended', revision=2")
        for conflict in [
            (FIRST[0], FIRST[1], 2, 9002),
            ("https://other.invalid/", "other", 1, 9002),
            (FIRST[0], "other", 2, 9001),
        ]:
            with rejected(cur, errors.UniqueViolation):
                cur.execute(INSERT, conflict)
    for statement in ("status='revoked',revision=2", "status='active',revision=3"):
        with rejected(cur, errors.RaiseException):
            cur.execute(f"UPDATE plexintel_ownership.personal_ownership SET {statement}")
    cur.execute("""UPDATE plexintel_ownership.personal_ownership SET status='revoked',revision=3
                    WHERE binding_id=%s AND revision=2 RETURNING revoked_at""", (binding,))
    assert cur.fetchone()[0] is not None
    with rejected(cur, errors.RaiseException):
        cur.execute("UPDATE plexintel_ownership.personal_ownership SET status='active',revision=4")
    cur.execute(INSERT, FIRST)
    assert cur.fetchone()[0] != binding
    cur.execute("SELECT event FROM plexintel_ownership.ownership_change WHERE binding_id=%s ORDER BY revision",
                (binding,))
    assert cur.fetchall() == [("verified",), ("suspended",), ("revoked",)]


def test_local_deletion_and_recreation_never_inherit(installed):
    cur = installed
    cur.execute(INSERT, FIRST)
    cur.execute("""
        RESET ROLE;
        CREATE ROLE fixture_account_manager NOLOGIN;
        GRANT SELECT(user_id), DELETE, INSERT ON public.users TO fixture_account_manager;
        SET LOCAL ROLE fixture_account_manager;
    """)
    with rejected(cur, errors.InsufficientPrivilege):
        cur.execute("SELECT * FROM plexintel_ownership.personal_ownership")
    cur.execute("DELETE FROM public.users WHERE user_id=1; INSERT INTO public.users VALUES (1,'first')")
    cur.execute("RESET ROLE")
    cur.execute(OWNER)
    cur.execute("SELECT local_id, status, revision, revoked_at FROM plexintel_ownership.personal_ownership")
    detached = cur.fetchone()
    assert detached[:3] == (None, "revoked", 2) and detached[3]
    cur.execute("SELECT local_id, event FROM plexintel_ownership.ownership_change ORDER BY revision")
    assert cur.fetchall() == [(1, "verified"), (1, "local_removed")]
    with rejected(cur, errors.RaiseException):
        cur.execute("UPDATE plexintel_ownership.personal_ownership SET local_id=1,revision=3,status='active'")
    cur.execute(INSERT, FIRST)
    cur.execute("UPDATE plexintel_ownership.personal_ownership SET status='revoked',revision=2 WHERE local_id=1")
    cur.execute("RESET ROLE; DELETE FROM public.users WHERE user_id=1")
    cur.execute("SELECT count(*) FROM plexintel_ownership.personal_ownership WHERE local_id IS NULL")
    assert cur.fetchone() == (2,)


def test_append_only_access_and_retirement(installed):
    cur = installed
    with rejected(cur):
        cur.execute(INSTALL)
    for args in [(FIRST[0], " ", 1, 1), ("", "s", 1, 2), (*FIRST[:3], 0), (*FIRST[:2], 99, 4)]:
        with rejected(cur, psycopg2.IntegrityError):
            cur.execute(INSERT, args)
    cur.execute(INSERT, FIRST)
    for statement in (
        "DELETE FROM plexintel_ownership.personal_ownership",
        "TRUNCATE plexintel_ownership.personal_ownership CASCADE",
        "INSERT INTO plexintel_ownership.ownership_change SELECT * FROM plexintel_ownership.ownership_change",
        "UPDATE plexintel_ownership.ownership_change SET status='revoked'",
        "DELETE FROM plexintel_ownership.ownership_change",
        "TRUNCATE plexintel_ownership.ownership_change",
    ):
        with rejected(cur, errors.RaiseException):
            cur.execute(statement)
    cur.execute("SELECT * FROM plexintel_ownership.ownership_change")
    assert {d.name for d in cur.description} == {
        "binding_id", "revision", "changed_at", "changed_by", "local_id", "previous_status", "status", "event"
    }
    cur.execute("RESET ROLE; CREATE ROLE fixture_viewer NOLOGIN; SET LOCAL ROLE fixture_viewer")
    for statement in ("SELECT * FROM plexintel_ownership.personal_ownership",
                      "SELECT * FROM plexintel_ownership.ownership_change",
                      "DELETE FROM plexintel_ownership.personal_ownership"):
        with rejected(cur, errors.InsufficientPrivilege):
            cur.execute(statement)
    cur.execute("RESET ROLE")
    db = sql.Identifier(cur.connection.info.dbname)
    cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO plexintel_ownership_owner").format(db))
    cur.execute(OWNER)
    cur.execute(RETIRE)
    cur.execute("SELECT to_regnamespace('plexintel_ownership')")
    assert cur.fetchone() == (None,)
    cur.execute("SELECT event FROM plexintel_ownership_retired.ownership_change ORDER BY revision")
    assert cur.fetchall() == [("verified",), ("revoked",)]
    with rejected(cur, errors.RaiseException):
        cur.execute(INSTALL)
    cur.execute("RESET ROLE; DELETE FROM public.users")


def test_parallel_writers_cannot_share_or_overwrite(installed, database):
    cur = installed
    conn = cur.connection
    conn.commit()
    try:
        with closing(database()) as other, other.cursor() as contender:
            cur.execute(OWNER)
            cur.execute(INSERT, FIRST)
            contender.execute(OWNER)
            contender.execute("SET LOCAL lock_timeout='150ms'")
            with rejected(contender, errors.LockNotAvailable):
                contender.execute(INSERT, FIRST)
            conn.commit()
            with rejected(contender, errors.UniqueViolation):
                contender.execute(INSERT, FIRST)
            update = """UPDATE plexintel_ownership.personal_ownership SET status=%s, revision=2
                        WHERE local_id=1 AND revision=1"""
            cur.execute(OWNER)
            cur.execute(update, ("suspended",))
            with rejected(contender, errors.LockNotAvailable):
                contender.execute(update, ("revoked",))
            conn.commit()
            contender.execute(update, ("revoked",))
            assert contender.rowcount == 0
            contender.execute("SELECT count(*) FROM plexintel_ownership.ownership_change")
            assert contender.fetchone() == (2,)
    finally:
        # This test alone commits the fixture's role for cross-connection visibility.
        conn.rollback()
        cur.execute("DROP SCHEMA plexintel_ownership CASCADE; DROP ROLE plexintel_ownership_owner")
        conn.commit()
