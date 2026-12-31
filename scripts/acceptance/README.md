# Isolated acceptance probes

Run from the PlexIntel root on Birch in a clean shell. Use a fresh private
directory per probe. These programs create roles, generate synthetic data
and rotate **fixture-only** passwords. Never point them at an existing
cluster. The SQL is a test manifest. The
[cutover runbook](../../docs/database-cutover.md) covers production separately.

## Schema and workload rehearsal

Prerequisites are PostgreSQL 18 with vector, vchord and pgcrypto available
and a reviewed public-schema-only plain SQL file outside Git. The reviewed
export was created with pg_dump 18 using `--schema-only --no-owner
--no-privileges --no-comments --no-security-labels --no-publications
--no-subscriptions --no-tablespaces -n public`. Use an authorized, private,
inspected export. It must contain no data, external actions, executable
client commands or untrusted DDL. Set PUBLIC_DDL to its absolute filename.

Run once with PROBE=database and repeat on a new cluster with PROBE=predictive.
Only the test operator can use socket trust in this single-user directory.
The application roles use SCRAM. Never enable TCP on these fixtures.

```bash
set -euo pipefail
umask 077
export PATH=/usr/lib/postgresql/18/bin:/usr/bin:/bin
case "$PROBE" in database|predictive) ;; *) exit 2 ;; esac
root=$(mktemp -d /tmp/plexintel-accept-XXXXXXXX)
mkdir "$root/socket"
export PGHOST="$root/socket" PGPORT=5432 PGUSER=testowner PGDATABASE=postgres
unset PGHOSTADDR PGSERVICE PGPASSWORD PGOPTIONS
initdb -D "$root/data" -U testowner --auth-local=trust --auth-host=reject --no-sync
printf '%s\n' 'local all testowner trust' 'local fixture all scram-sha-256' \
  'local all all reject' 'host all all all reject' > "$root/data/pg_hba.conf"
pg_ctl -D "$root/data" -l "$root/server.log" -w start \
  -o "-k $PGHOST -p 5432 -c listen_addresses='' -c shared_preload_libraries=vchord"
trap 'pg_ctl -D "$root/data" -m fast -w stop' EXIT
createdb fixture
psql -X -v ON_ERROR_STOP=1 -d fixture -c '
 CREATE EXTENSION vector;
 CREATE EXTENSION vchord;
 CREATE EXTENSION pgcrypto;
 CREATE ROLE plexintel_schema_owner NOLOGIN;
 GRANT USAGE,CREATE ON SCHEMA public TO plexintel_schema_owner;'
( echo 'SET ROLE plexintel_schema_owner;'
  sed '/^CREATE SCHEMA public;$/d' "$PUBLIC_DDL"
) | psql -X -d fixture -v ON_ERROR_STOP=1 >"$root/restore.log"
psql -X -d fixture -v ON_ERROR_STOP=1 -f scripts/acceptance/privileges.sql
printf 'host=%s port=5432 dbname=fixture user=testowner\n' "$PGHOST" >"$root/operator"
env -i PATH="$PATH" HOME="$root" PYTHON_DOTENV_DISABLED=1 plexenv/bin/python -B \
  scripts/migrate_database.py --dsn-file "$root/operator" --apply
env -i PATH="$PATH" PYTHONPATH="$PWD" HOME="$root" PYTHON_DOTENV_DISABLED=1 \
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 plexenv/bin/python -B \
  "scripts/acceptance/$PROBE.py" "$root" >"$root/probe.log" 2>&1
grep -E '^(PASS|EXPECTED|recommendations|training_data|shap_impact)' "$root/probe.log"
```

`database.py` exercises connectors, SQL privileges and migrations, with
actual startup, locks, schedulers, private key files, server reports,
enrollment and reporting SQL. Only synthetic provider inputs are used. The
standard port is exclusively on the private Unix socket for the two pinned
connectors. No host listener is created. The script cancels a blocked query,
terminates a fixture backend and checks recovery, then rolls back and reapplies
the ordinary migration. `predictive.py` uses the synthetic encoder and
catalog from the existing tests with real training, scoring, backup and restore.
The passfile, model, database files and test logs are disposable. Verify the server stopped
before deleting only this run's private fixtures.

## Issuer and reconnection

Use the cached image ID from the [decision](../../docs/pre-activation-security.md).
The container runs as UID 1000, matching the Birch test user. On a fresh
private cluster created as above with port 54973 for the issuer probe only, permit local socket access only by
testowner for this run. Give the issuer its own template database.
No network or production volume is required. Use the guarded test launcher shipped with
the security release. Run from the development branch containing the
personal analytics tests.

```bash
createdb issuer2
mkdir "$root/auth" "$root/bridge"
cp scripts/acceptance/issuer.py docs/authentik-enrollment.mapping "$root/auth/"
cp scripts/acceptance/reconnection.py "$root/bridge/"
image=sha256:28776a92febe186d2fa20d31eef0feab6c4de66217dbd162d9e32ee7e99dd3ea
run_fixture_issuer() {
  docker run --rm --pull never --network none --cap-drop ALL \
    --security-opt no-new-privileges \
    --mount "type=bind,src=$root/socket,dst=/pg,readonly" \
    --mount "type=bind,src=$root/auth,dst=/probe,readonly" \
    --mount "type=bind,src=$root/bridge,dst=/bridge" \
    -e AUTHENTIK_POSTGRESQL__HOST=/pg -e AUTHENTIK_POSTGRESQL__PORT=54973 \
    -e AUTHENTIK_POSTGRESQL__USER=testowner -e AUTHENTIK_POSTGRESQL__NAME="$1" \
    -e AUTHENTIK_SECRET_KEY=synthetic-only-discarded-long-string-not-a-real-secret \
    -e AUTHENTIK_ERROR_REPORTING__ENABLED=false -e AUTHENTIK_LOG_LEVEL=warning \
    --entrypoint /bin/sh "$image" -c "$2"
}
run_fixture_issuer issuer2 'python -m lifecycle.migrate && python manage.py migrate --noinput' \
  >"$root/migration.log" 2>&1
createdb -T issuer2 probe_once
run_fixture_issuer probe_once 'python manage.py shell < /probe/issuer.py' \
  >"$root/issuer.log" 2>&1
grep '^PASS' "$root/issuer.log"
plexenv/bin/python -B scripts/run_local_regressions.py core --pg-bin /usr/lib/postgresql/18/bin \
  --output "$root/reconnect" -- "$root/bridge/reconnection.py" --tb=short
```

Run the bridge immediately before the fixture JWTs expire. The handoff
contains a synthetic public key, a read-only enrollment access token and
four client access tokens. Keep it private and remove it after the test.
The issuer uses the real Authentik S256 code flow, including the enrollment
autosubmit challenge. The bridge verifies offline signatures, uses synthetic
Plex and Tracearr responses, and submits selector-free requests to PlexIntel
over ASGI with both historical optimization settings absent. It checks
initial access, refresh, the reconnect challenge without history, and the
original binding after reauthorization. This does not exercise real host UIs.

## Focused regression command

Use an unused output path inside a private temporary directory. The launcher
creates its own databases and applies the ordinary operator migration. No
manual workload grants are necessary. Keep the generated socket fixtures
separate from the schema-only probe above.

```bash
plexenv/bin/python -B scripts/run_local_regressions.py core --pg-bin /usr/lib/postgresql/18/bin \
  --output "$root/focused" -- tests/test_principal_foundation.py tests/test_enrollment_mapping.py \
  tests/test_enrollment.py tests/test_ownership_migration.py tests/test_verified_self.py \
  tests/test_database_security.py tests/test_watch_analytics.py tests/test_viewer_directory.py \
  tests/test_viewer_identity.py tests/test_viewer_sync.py tests/test_mcp_auth.py \
  tests/test_recs_route.py tests/test_recommendation_paging.py tests/test_public_recommendation_routes.py \
  scripts/local_regression/startup_check.py tests/test_mcp_server.py tests/test_mcp_oauth_metadata.py \
  tests/test_tracearr_client.py tests/test_schema_migrations.py tests/test_historical_analytics.py \
  tests/test_historical_workers.py tests/test_mcp_visual.py --tb=short
```

See [personal activation](../../docs/personal-activation.md) for the operator
sequence, real-client checks and rollback. Keep the synthetic probe credentials
and identity fixtures out of that procedure.
