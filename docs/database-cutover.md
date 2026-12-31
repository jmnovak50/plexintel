# PlexIntel security release · single-operator cutover

Scope is the existing PlexIntel database on Birch and the backend on Acorn.
Use the approved security tree only. Keep self statistics, enrollment, Tracearr
history changes and raw ingestion off. Preserve administrator reports, viewer
credentials, the existing schedule and Acorn as sole scheduler. The shared OS
account can use multiple restricted credentials. This is an accepted risk.
Keep operator credentials on Birch. HBA administration is separate.

## Existing revision 1 installations

For the [user lookup correction](../api/db/migrations/optional/security/002_user_lookup.sql),
check the effective permissions below first. If revision 1 already has the
exact grant, the database is current. No marker change, service restart,
credential rotation or pipeline run is needed.

If the grant is missing, use the published checkout and the private operator
DSN described in step 1. During a quiet window with a verified backup, run
the ordinary operator command on Birch. Skip initial role creation and
ownership transfer. This command reapplies the additive migrations as well
as the grant manifest in one transaction, so allow for DDL locks.

```bash
plexenv/bin/python -B scripts/migrate_database.py --dsn-file "$OP" --apply
```

Check the result in `psql -X -v ON_ERROR_STOP=1 -d plexintel` as the operator.

```sql
SELECT revision FROM public.plexintel_schema_version WHERE singleton;
SELECT attname,
       has_column_privilege('plexintel_runtime',attrelid,attnum,'SELECT') AS web,
       has_column_privilege('plexintel_jobs',attrelid,attnum,'SELECT') AS jobs
FROM pg_attribute
WHERE attrelid = 'public.users_full_v'::regclass AND attnum > 0 AND NOT attisdropped
ORDER BY attnum;
```

Expect revision 1 and web access only to `user_id`, `username`, `friendly_name`,
`created_at`, `last_login` and `modified_at`. Jobs must have no access to this
view. Existing definitions remain intact, including any `plex_token` and
`plex_email` columns, which must both be denied on the view. A fresh schema
without the view receives only the six lookup columns. Stop on any mismatch.
Verify the signed-in browser checks in step 4.

## 1. Stage before the outage

* After publication approval, publish the reviewed patch alone. After separate
  deployment approval, freshly verify the exact approved commit on GitHub
  `main` and compare its tree and file hashes with the release manifest.
  Stage the listed runtime files for `/opt/plexintel` and an operator-controlled
  copy of that same revision with its Python environment on Birch.
* Use a quiet window outside scheduled runs. Verify local operator access,
  a recoverable backup and a private recovery directory `$B`. Save the current
  application, service configuration, active model/config pair and pending
  inference artifacts together. Preserve credential files privately.
* On Birch, use an existing local operator authorized to transfer ownership and
  set the owner role. Point `$OP` to an operator-owned mode 0600 file containing
  e.g. `host=/var/run/postgresql port=5432 dbname=plexintel user=postgres`
  for local peer. Use the same endpoint and identity for psql and pg_dump.
  Confirm the three names below are unused. Check for existing clients that
  rely on PUBLIC privileges and preserve their required access explicitly.
* In `psql -X -v ON_ERROR_STOP=1 -d plexintel`, stage the approved roles.
  Use separate generated passwords via the interactive prompts.

```sql
BEGIN;
CREATE ROLE plexintel_schema_owner NOLOGIN NOINHERIT;
CREATE ROLE plexintel_runtime NOLOGIN NOINHERIT;
CREATE ROLE plexintel_jobs NOLOGIN NOINHERIT;
GRANT USAGE,CREATE ON SCHEMA public TO plexintel_schema_owner;
GRANT USAGE ON SCHEMA public TO plexintel_runtime,plexintel_jobs;
GRANT CONNECT ON DATABASE plexintel TO plexintel_runtime,plexintel_jobs;
GRANT TEMPORARY ON DATABASE plexintel TO plexintel_jobs;
COMMIT;
SET password_encryption='scram-sha-256';
\password plexintel_runtime
\password plexintel_jobs
```

Stage these values in the protected Acorn configuration using the certificate
hostname, trusted CA and two mode 0600 passfiles with matching host, port,
database and role entries. Retain the existing viewer reader and writer keys.

```text
DATABASE_URL='host=<birch-cert-name> port=5432 dbname=plexintel user=plexintel_runtime sslmode=verify-full sslrootcert=<ca> passfile=<web-passfile>'
PLEXINTEL_JOBS_DATABASE_URL='host=<birch-cert-name> port=5432 dbname=plexintel user=plexintel_jobs sslmode=verify-full sslrootcert=<ca> passfile=<jobs-passfile>'
```

For live predictive metadata reads, provision `~/.config/plexintel/predictive-plex.token`
in the worker account's home on Acorn. Use a private directory (0700) and a
regular file (0600 or 0400) containing only the Plex token on one line. Use
a credential with read access to all configured movie and TV libraries on
the Plex server returned by Tautulli. Keep the value out of Git, command
arguments, environment variables and logs. Replace the file when rotating
the credential. Each new worker reads it directly. Missing or invalid files
stop live source sync. Keep `plexintel_jobs` access to `users.plex_token` and
`users.is_admin` denied.

Before the next scheduled run, use the worker environment and
`select_jobs()` to verify `source.plex(source.settings(), private_cache)`
and a single `metadata(known_rating_key)` read against the configured server.
Confirm the returned rating key matches without logging metadata or headers.
Frozen replay bypasses this credential check. No pipeline run is required.

Remove old privileged connection settings and conflicting DB_*/libpq overrides
from the service and job environment. Leave PLEXINTEL_DB_WORKLOAD unset on web.
Confirm required job inputs are available through settings or the worker
allowlist. Keep personal credentials and configuration absent. Enable only the
two staged logins with `ALTER ROLE plexintel_runtime LOGIN;` and
`ALTER ROLE plexintel_jobs LOGIN;` after provisioning. Before downtime verify
fresh authenticated TLS connections from Acorn with the staged credentials to
the intended database as each expected user, including the viewer logins.

## 2. Drain Acorn and stop once

Hold new traffic and manual work. Confirm there is no active pipeline,
labeling, discovery, review or digest work. Use the service environment and
the configured pipeline lock path. A busy lock or failed check means wait.
Run each shell block with error checking and stop on any failure.

```bash
set -euo pipefail
cd /opt/plexintel
plexenv/bin/python scripts/restart_backend_safely.py --check-only
flock -n "${PIPELINE_LOCK_PATH:-$PWD/logs/daily-pipeline.lock}" sudo -n systemctl stop plexintel-backend.service
test "$(systemctl show -p ActiveState --value plexintel-backend.service)" = inactive
```

Verify the old workers and application sessions have exited. Leave unrelated
sessions alone. Keep the Birch application inactive.

## 3. Upgrade on Birch

From the approved release, take the quiescent database backup. Set
`$FROM_ROLE` to the current application object owner. Review both columns
before executing anything. Include ordinary PlexIntel objects only. Exclude
extensions, separate viewer objects and unrelated objects. Never transfer the
database itself. Save the original database and schema ACLs for recovery.

```bash
set -euo pipefail
umask 077
: "${B:?private recovery directory}" "${OP:?operator DSN file}" "${FROM_ROLE:?current owner}"
pg_dump -Fc -C -d plexintel -f "$B/plexintel.dump"
pg_restore --list "$B/plexintel.dump" > "$B/inventory"
psql -X -At -v ON_ERROR_STOP=1 -d plexintel -v from_role="$FROM_ROLE" \
  -v to_role=plexintel_schema_owner -f scripts/plan_database_owners.sql > "$B/owners.pairs"
cut -d '|' -f1 "$B/owners.pairs" > "$B/owners.forward"
cut -d '|' -f2 "$B/owners.pairs" > "$B/owners.reverse"
```

After review, preserve any additional required grants, then apply the local
ACLs and reviewed transfer together. Run the operator migration separately.
It sets the NOLOGIN owner, applies additive upgrades and commits the three
lock functions, [runtime grants](../api/db/migrations/optional/security/001_runtime.sql),
user lookup grant and revision 1 in one transaction. Do not run create.sql on production.

```bash
PGOPTIONS='-c lock_timeout=8s' psql -X -1 -v ON_ERROR_STOP=1 -d plexintel \
  -c 'GRANT CONNECT ON DATABASE plexintel TO plexintel_viewer_reader,plexintel_viewer_writer,plexintel_session_ingest;
      REVOKE CREATE,CONNECT,TEMPORARY ON DATABASE plexintel FROM PUBLIC;
      REVOKE CREATE ON SCHEMA public FROM PUBLIC;' -f "$B/owners.forward"
plexenv/bin/python -B scripts/migrate_database.py --dsn-file "$OP" --apply
```

Confirm the recorded revision, ownership and effective grants. Neither workload
may create persistent objects, write administrator flags or read raw session IPs.
Only jobs among the two may use TEMP and the three owner-defined lock functions.
Run the user lookup permission check above on initial installation too.

## 4. Start and verify on Acorn

Install the approved runtime files and staged configuration. Check file hashes.
Use the actual service environment in a fresh shell. The two preflights below
perform schema checks without running a job. Use the [restart guard](pipeline-log-recovery.md).

```bash
set -euo pipefail
cd /opt/plexintel
plexenv/bin/python -B - <<'PY'
from dotenv import load_dotenv
load_dotenv(".env")
from api.db.connection import select_jobs
from api.db.schema import ensure_app_schema
ensure_app_schema()
select_jobs()
ensure_app_schema()
PY
plexenv/bin/python scripts/restart_backend_safely.py --check-only
plexenv/bin/python scripts/restart_backend_safely.py --restart
systemctl is-active plexintel-backend.service
```

Check `/api/library/health`, a known catalog lookup and authorized administrator
reporting. Open `/recs` signed in. Confirm recommendations and successful responses
from `/api/admin/me`, `/api/me/display-preferences` and `/api/me/email-preferences`.
An administrator must see the navigation and Persona View user list. An ordinary
user must have no admin navigation and receive 403 from `/api/admin/users`.
Confirm self access stays denied, enrollment is absent, the scheduler
is unique and unchanged, and no privileged application sessions returned.
Reopen traffic. Observe the next normal run without triggering an extra cycle.

## If a check fails

Keep traffic drained. Stop a restarted service using step 2. Correct configuration
or grants and repeat the failed check. A failed migration rolls itself back.
If withdrawing a committed revision, use the same Birch operator and
`plexenv/bin/python -B scripts/migrate_database.py --dsn-file "$OP" --rollback`.
This withdraws workload object grants, helpers and the marker while preserving
data. If undoing the separate transfer, apply the reviewed `owners.reverse`
transactionally and restore the saved application ACLs. Disable the two new
logins if withdrawing them. Restore only a compatible restricted build and
configuration, then repeat step 4. If none is available, keep the service stopped
and repair forward. Never reconnect the legacy privileged application login.
