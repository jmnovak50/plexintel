"""Restricted current predictor on the empty synthetic PlexIntel schema replica."""

from pathlib import Path
import os
import secrets
import sys

import psycopg2
from psycopg2.extensions import make_dsn
from tests.test_predictive_publication import populate
from api.predictive.runner import run, run_score_only

root = Path(sys.argv[1]).resolve(strict=True)
if (
    root.parent != Path("/tmp")
    or not root.name.startswith("plexintel-accept-")
    or root.stat().st_mode & 0o077
):
    raise RuntimeError("Private restore required")
base = dict(host=str(root / "socket"), port=5432, dbname="fixture")
admin = psycopg2.connect(**base, user="testowner")
with admin.cursor() as q:
    q.execute(
        "SELECT current_setting('data_directory'),current_setting('listen_addresses'),current_database()"
    )
    assert q.fetchone() == (str(root / "data"), "", "fixture")
    q.execute("SELECT COUNT(*) FROM library")
    assert q.fetchone() == (0,)
    password = secrets.token_urlsafe(32)
    q.execute("ALTER ROLE plexintel_jobs PASSWORD %s", (password,))
    q.execute(
        "INSERT INTO app_settings(key,raw_value,source) VALUES('scoring.watched_engagement_threshold','0.90','admin_ui') ON CONFLICT(key) DO UPDATE SET raw_value=excluded.raw_value,source=excluded.source"
    )
admin.commit()
snapshot, plex, encoder = populate(admin)
admin.close()


# libpq reads this only inside the private fixture. No password in the DSN:
# psycopg2 redacts it in connection.dsn used by recovery subprocesses.
passfile = root / "pgpass"
with passfile.open("x") as f:
    os.chmod(passfile, 0o600)
    f.write(f"*:5432:fixture:plexintel_jobs:{password}\n")
dsn = make_dsn(**base, user="plexintel_jobs", passfile=str(passfile))
from api.db.connection import select_jobs, connect_db
from api.db.schema import ensure_app_schema
os.environ["PLEXINTEL_JOBS_DATABASE_URL"] = dsn
select_jobs()
ensure_app_schema()
with connect_db() as db:
    run(
        db,
        root / "models",
        frozen_source=snapshot,
        policy=snapshot["_fixture_policy"],
        plex=plex,
        encoder=encoder,
        collect=False,
        label=False,
        output=lambda _: None,
    )
    with db.cursor() as cur:
        for table in ("recommendations", "training_data", "shap_impact"):
            cur.execute(f"SELECT count(*) FROM {table}")
            count = cur.fetchone()[0]
            print(table, count)
            assert count > 0
    print("PASS training, scoring and publication")
    run_score_only(db, root / "models", output=lambda _: None)
    print("PASS score-only")
    from api.predictive.publication import restore_last_good
    def sequence_state():
        with db.cursor() as q:
            q.execute("SELECT last_value,is_called FROM recommendations_id_seq "
                      "UNION ALL SELECT last_value,is_called FROM training_data_id_seq")
            return q.fetchall()
    with db.cursor() as q:
        q.execute("SELECT nextval('recommendations_id_seq'),nextval('training_data_id_seq')")
    previous = sequence_state()
    assert restore_last_good(db, root / "models")["verified"]
    assert sequence_state() == previous
    print("PASS verified backup recovery")
