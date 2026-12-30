# Aster application qualification — 30 December 2026

This report supersedes the earlier claim that 46 passing tests established full
application parity. Aster's infrastructure qualification and designation as the
primary development host were already accepted. This follow-up qualifies the
application against synthetic local fixtures; it does not measure production
recommendation accuracy or production-sized performance.

## Source and baseline

Source revision: `70ca0d261730c859dac39be25f45e3702a504263` on local `main`.
All work was performed in `/Volumes/MacData/Users/jmnovak/Projects/plexintel`
(logical path `~/projects/plexintel`).

The latest comprehensive successful baseline located in tracked documentation is
[the 23 December native qualification](acorn-native-dependency-qualification.md):
2,158 tests and 134 subtests passed, zero skips. The corresponding
[Python qualification](python-dependency-qualification.md#regression-testing)
already documents the Explorer and publication database prerequisites. This is a
historical baseline at an older revision, not an identical source/platform run.
The current inventory contains 106 PlexIntel test modules with 1,387 test
function definitions, 15 Immich MCP modules with 141 definitions, and 12 Mealie
MCP modules with 54 definitions. Parameterization expands collection counts.

## Isolation and fixture contracts

Qualification used a private task directory (0700):
`/tmp/plexintel-aster-qualification-20261230/`. It contains runner scripts, logs,
JUnit XML, synthetic environment settings and an empty owner-only password file.
It contains no production data or credentials. These are temporary evidence,
not retained secrets; they were not placed in `.secrets/` or Git.

Each test process received an explicit environment built without inherited
application settings. Before application imports, guards rejected real IPv4 and
IPv6 socket connections, restricted psycopg2 connections to the fixture socket
allowlist, blocked private configuration/archive paths, and disabled checkout or
ancestor dotenv discovery. Explicit synthetic dotenv files under the canonical
temporary directory remained available to tests of credential parsing. Parsing
already-read synthetic streams was preserved. The final guard was inherited by
Python subprocesses through task-local `sitecustomize.py` and `PYTHONPATH`.
`PGPASSFILE` points to an empty private fixture file. No archived credentials,
historical worktree credentials or production configuration were read.

PostgreSQL 18.7 ran with `listen_addresses=''`, a private Unix socket and port
55439. Socket aliases preserve the existing required fixture prefixes; they all
resolve to the same disposable cluster. Separate databases preserve destructive
fixture boundaries:

| Opt-in | Database and requirements |
|---|---|
| `SEERR_DISCOVERY_TEST_DSN` | `plexintel_seerr_fixture`, `/tmp/plexintel-seerr-fixture.*`; tests verify data directory and TCP-disabled operation, then reset discovery tables |
| `PLEXINTEL_STATS_TEST_DSN` | `stats`, `/tmp/plexintel-stats-pg-*`; some tests create and drop their own databases |
| `PLEXINTEL_METADATA_TEST_DSN` | `metadata`, `/tmp/plexintel-metadata-pg-*`; each fixture creates its own database |
| `PLEXINTEL_RESTORATION_TEST_DSN` | `restoration`, `/tmp/plexintel-restoration-pg-*`; each fixture creates its own public-only database and vector extension |
| `PLEXINTEL_LABELING_TEST_DATABASE_URL` | `labeling`; tests create isolated schemas |
| `WATCH_HISTORY_TEST_DATABASE_URL` | `plexintel_watch_fixture`; tests reset its public schema |
| `EXPLORER_TEST_DATABASE_URL` | `plexintel_explorer_fixture`; vector, `create.sql`, user-ID uniqueness and existing application schema updater required |
| `DATABASE_URL` and `PLEXINTEL_TEST_TEMP_DB=1` | `temporary`; vector, `create.sql`, user-ID uniqueness, application schema updater and `optional/simple_predictor/001_public_provenance.sql` required; legacy publication tests clone public table definitions into connection-private temporary tables |

The originally reported 59 discovery and 46 unified-discovery skips were caused
by missing `SEERR_DISCOVERY_TEST_DSN`. They are disposable PostgreSQL tests, not
live-API tests. No TimescaleDB, VectorChord, persistent database service, VM or
container was needed. Existing database and HTTP fixture mocking was retained.

## Corrections

* `tests/test_viewer_sync.py`: canonicalize the temporary-root boundary on both
  sides. macOS maps `/tmp` to `/private/tmp`; the previous string check rejected
  valid private fixtures. The required host prefix, database name and rejection
  of `hostaddr` remain intact.
* `tests/test_metadata_ingestion.py`: bring the synthetic importer fixture up to
  the current grouped-history contract: install the existing durable session
  migration, supply a private watch-embedding table and an explicit upstream
  reference ID. The real CLI and writer still run; assertions were not weakened.
* Fixture initialization now follows the already documented public-schema and
  provenance prerequisites. No application or production migration was changed.
* Qualification harness corrections preserved synthetic stream dotenv parsing
  and prevented pytest from re-entering during multiprocessing spawn. Initial
  harness failures and sandbox socket denials were not treated as passes.

## Results

**Application qualification passed against isolated synthetic fixtures.**

| Component | Collected | Passed | Failed/errors | Skipped | Deselected | Xfail/Xpass | Passed subtests |
|---|---:|---:|---:|---:|---:|---:|---:|
| PlexIntel (`plexenv`) | 2,319 | 2,319 | 0 | 0 | 0 | 0/0 | 157 |
| Immich MCP (own `.venv`) | 292 | 291 | 0 | 1 | 0 | 0/0 | 0 |
| Mealie MCP (own `.venv`) | 89 | 89 | 0 | 0 | 0 | 0/0 | 0 |
| Separate real startup/API smoke | 1 | 1 | 0 | 0 | 0 | 0/0 | 0 |

PlexIntel completed in 120.17 seconds, Immich in 14.42 seconds, and Mealie in
2.56 seconds. PlexIntel emitted one existing FastAPI `ORJSONResponse`
deprecation warning. The sibling suites and startup check emitted no warnings.
JUnit includes subtests as additional testcases (2,476 for PlexIntel); pytest's
collected item counts exclude those subtests. No tests were deselected and no
expected failures were recorded.

Both previously skipped discovery modules are now completely green: **79/79**
and **68/68**, including all 105 previously skipped database cases. Predictive
publication passed all 17 tests; pipeline visibility passed 22, log-format
checks passed six, and item-logging checks passed eight. Metadata ingestion
passed 93 and viewer synchronization passed six. These are subsets of the
PlexIntel total, not additional passes.

Relative to the located 23 December baseline, the current source has 161 more
collected passing tests and 23 more passed subtests. Both runs have zero
PlexIntel skips. Source history has advanced, so these differences are coverage
counts rather than a claim of identical test or model-output populations.

The sole remaining skip is Immich's optional
`test_native_wire_to_vision_storage_and_final_attachment`: it requires an
explicit `OPENWEBUI_CHECKOUT` containing the patched external OpenWebUI content
helper. No such checkout was supplied. This is an external source integration
limitation, not a PostgreSQL omission or a request for live-service access.
Immich's ordinary MCP/HTTP/image tests still execute.
Earlier unsuccessful complete runs in the original scratch directory are named
`core-first-complete.*`
(2,298 passed, 19 failed, 2 errors) and `core-second-complete.*` (2,312 passed,
7 failed). They exposed fixture prerequisites and harness restrictions described
above. An initial sandbox attempt failed local socket access and is retained in
`core-sandbox.log`; it is not an application acceptance run.

## Functional evidence

`startup.xml` records a separate real application startup test against the
synthetic `smoke` database. It runs actual application schema initialization and
ASGI lifespan, with scheduler starts/stops mocked. Health returns the expected
library-catalog object, a synthetic title lookup and title search succeed, a
missing ID returns 404, and an invalid media filter returns 422. This is in-process
ASGI startup/API acceptance, not a public listener or production proxy test.

The complete suite also exercises MCP lifespan restart and tool enumeration,
authentication, authorization and API behavior. Predictive publication tests
exercise genuine synthetic XGBoost fits, repeat/reuse, atomic publication,
rollback, changed source/encoder inputs, connection loss and last-good recovery.
Pipeline visibility tests exercise real synthetic subprocess output, ten-stage
progress, elapsed-time aggregation, private SQL execution statistics,
cancellation, redaction and failure states. No production daily pipeline,
production model or real inference provider was used.

## Reproduction and boundaries

Reusable commands, fixture initialization and inherited safeguards now live in
tracked source, with instructions in [Aster development](aster-development.md).
They create fresh disposable fixtures and do not depend on any old `/tmp` files:

```sh
./plexenv/bin/python scripts/run_local_regressions.py core
./plexenv/bin/python scripts/run_local_regressions.py immich-mcp
./plexenv/bin/python scripts/run_local_regressions.py mealie-mcp
./plexenv/bin/python scripts/run_local_regressions.py core -- scripts/local_regression/startup_check.py
```

Compact accepted evidence has been copied to the ignored, owner-only local
`.migration/aster-qualification-20261230/evidence/` directory, with a checksum
manifest. PostgreSQL data, credentials and unnecessary logs are excluded.
Original task scratch files are historical context only and are not required
for future execution.

Use each component's original virtual environment; the task dispatcher selects
`plexenv`, `immich-mcp/.venv` and `mealie-mcp/.venv` respectively. Dependencies
and production pins were preserved. Existing accepted frontend/infrastructure
results are not counted as new results in this follow-up.

Aster remains primary development; Acorn remains the production application,
worker and sole scheduler owner; Birch remains production PostgreSQL and
infrastructure; Habanero remains inference and storage. No remote host was used
for this work. No production service, configuration, schedule or data was
changed. Qualification itself made no commit, GitHub push or deployment. The accepted
migration changes are committed locally during closeout; no push or deployment
is authorized. Historical data,
branches and worktree registrations were preserved.

## Completion and review status

The disposable cluster was stopped successfully with `pg_ctl -m fast stop`.
Its task-owned data and logs remain available for review; no existing historical
data was deleted. The misleading earlier `/tmp/qualification_summary.md` now
points to this corrected report. `guard-probes.log` records successful refusal
of IP and non-fixture database access before connections were attempted.

Closeout also adds the reusable pytest launcher, inherited guards, startup
check and development instructions alongside the two fixture corrections and
workspace documentation. No production
application code or dependency versions changed. `git diff --check` passed.
The approved migration changes are committed locally at closeout; nothing is
pushed or deployed. See [closeout instructions and follow-ups](aster-development.md).

The remaining acceptance limits are the optional patched OpenWebUI checkout
integration, real-provider behavior, production-sized performance and
production-data recommendation quality. Those were not exercised or inferred
from synthetic results. Existing dependency-security follow-up remains separate
from this application qualification; no audit fix or dependency upgrade was run.

## Architectural acceptance and closeout

The owner accepted the application qualification and formally approved Aster as
primary development host. Closeout preserves reusable commands in tracked source
and compact evidence locally. It does not rerun comprehensive qualification.
The durable launcher passed a focused **171-test** regression covering both
complete discovery modules, viewer synchronization, the real importer, Explorer,
private publication/rollback and multiprocessing worker behavior. The temporary
cluster stopped successfully. The fixture changes preserve Linux behavior:
Linux still resolves `/tmp` to itself, both platforms enforce the same canonical
private-root boundary, and the metadata fixture supplies the existing writer's
real table/reference requirements without changing assertions or production code.

Additional launcher checks passed 87 Immich discovery tests, five Mealie
configuration tests and the durable startup/API smoke. These focused checks
verify closeout packaging; they do not replace or repeat the accepted complete
regression counts above. Compact closeout results are retained with the accepted
evidence. All closeout fixture clusters were stopped.

A final six-test viewer rerun passed after explicitly retaining the original
exclusion of the temporary root itself in the canonical-path guard.
