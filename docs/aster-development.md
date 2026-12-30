# Aster development and migration closeout

Aster is the accepted primary development host. Source is at
`~/projects/plexintel`, physically
`/Volumes/MacData/Users/jmnovak/Projects/plexintel`. Acorn remains the production
application, worker and sole predictive scheduler owner. Birch retains production
PostgreSQL/infrastructure and its inactive rollback application. Habanero retains
inference and storage. Do not run resource-intensive development on Birch.

## Python selection

All four native environments use Python 3.13.5. Keep their packages separate:

| Environment | Purpose/selection | Qualified MCP SDK |
|---|---|---|
| `plexenv` | PlexIntel application, regression runner, predictive experiments | 2.4.1 |
| root `.venv` | Historical environment retained; purpose remains unresolved | 1.27.0 |
| `immich-mcp/.venv` | Immich MCP only | 2.1.1 |
| `mealie-mcp/.venv` | Mealie MCP only | 2.2.0 |

Use explicit `bin/python` paths rather than relying on shell activation. Preserve
root `.venv` until its historical purpose is established and retirement is
separately authorized. The authoritative migration package inventories live at
`~/projects/plexintel-migration`; rebuild each environment from its own captured
inventory with the existing pyenv Python 3.13.5. Do not consolidate environments
or use one service's manifest to rebuild another. The primary macOS inventory is
`requirements.macos.txt` there: native Torch `2.16.0` replaces Linux
`2.16.0+cpu`; the existing platform marker excludes Linux NCCL. Linux production
requirements and CPU execution remain unchanged. Do not select Metal for the
predictive pipeline merely because the native tensor smoke test supports it.

## Reusable regression commands

The tracked launcher extends the existing pytest/fixture architecture (including
the contracts used by `scripts/run_eligibility_tests.py`); it adds no
testing framework. It does not depend on migrated scripts or configuration under
`/tmp`. New disposable data and evidence are generated there by default.

From the repository root:

```sh
# Complete suites, each using its own environment:
./plexenv/bin/python scripts/run_local_regressions.py core
./plexenv/bin/python scripts/run_local_regressions.py immich-mcp
./plexenv/bin/python scripts/run_local_regressions.py mealie-mcp

# Real startup/API smoke, with scheduler activation mocked:
./plexenv/bin/python scripts/run_local_regressions.py core -- scripts/local_regression/startup_check.py

# A focused example:
./plexenv/bin/python scripts/run_local_regressions.py core -- tests/test_viewer_sync.py

# Optional new, private evidence destination (must not exist):
./plexenv/bin/python scripts/run_local_regressions.py core --output .migration/my-regression -- tests/test_dimension_explorer.py
```

PostgreSQL defaults to `/opt/homebrew/opt/postgresql@18/bin` on Aster and otherwise
uses `pg_config --bindir`; override with `--pg-bin /path/to/postgresql/bin`.
Required system permissions include local Unix sockets and PostgreSQL shared
memory. A sandbox denial requires permission to run the same guarded command
outside that restriction, not removal of guards or interpretation as a pass.

Each core invocation creates a fresh private TCP-disabled PostgreSQL cluster and
separate databases matching all existing opt-in contracts. pgvector is installed
in the fixture databases. Explorer and legacy temporary-table publication tests
require `create.sql`, uniqueness on `users.user_id`, and the existing application
schema updater; publication also requires
`api/db/migrations/optional/simple_predictor/001_public_provenance.sql`.
The launcher performs those steps before pytest. Details of each fixture's
reset/create/drop behavior are in [the qualification report](aster-application-qualification.md#isolation-and-fixture-contracts).
No TimescaleDB or VectorChord extension is needed for these synthetic tests.

The launcher provides a clean environment with dummy authentication settings,
disabled discovery writes/scheduling and no inherited database/provider
credentials. Task-local empty `PGPASSFILE` prevents home credential discovery.
Tracked `scripts/local_regression/sitecustomize.py` is inherited by Python
subprocesses: real IP connections and non-fixture psycopg2 targets are rejected;
private/archive configuration paths are denied; only synthetic task-local dotenv
files and explicit streams are parsed. The guarded pytest entrypoint refuses to
run without guard installation. Mock HTTP/ASGI transports remain usable. These
are accidental-access safeguards, not a security boundary against malicious
code running as the same user. They do not change production configuration
contracts or separately controlled administration workflows.

Services are exercised with in-process ASGI clients by default. Any manually
started development listener must bind `127.0.0.1`. Do not execute
`run_daily_pipeline.sh` as a development startup check. The launcher stops its
cluster on normal or exceptional completion and retains newly generated fixture
data for inspection. It never prunes existing data, branches or worktrees.
Interrupting initialization or forcibly killing a launcher may require manually
stopping that task's cluster using its printed data-directory path. The sibling
suites need no PostgreSQL cluster: Immich uses private SQLite fixtures and
Mealie uses existing in-memory SQLite fixtures.

## Playwright Firefox extraction workaround

The pinned Firefox revision **1511** archive passed native `unzip` integrity
validation but Playwright stalled in the Node event loop during extraction.
Native macOS `ditto` extracted the same archive in about 0.3 seconds. The exact
revision was placed in Playwright's expected cache, its executable verified as
native ARM64, and all 32 browser tests passed. The installation completion marker
was created only after successful validation. These were migration infrastructure
results, not newly rerun during application closeout.

If reproducing that demonstrated stall, preserve the pinned archive and expected
revision/cache layout. Validate the archive, extract with `ditto -x -k ARCHIVE
DESTINATION`, verify the executable architecture and browser tests, then create
the expected completion marker. Do not invent a cache revision or substitute a
browser version. No Node compatibility root cause was proven: do not attribute
the extraction stall to Node 26.15.1 or change Node/Playwright to remove this
workaround without separate evidence and authorization.

## macOS pipeline locking

`run_daily_pipeline.sh` opens descriptor 9 and uses `flock -n 9`; its existing
contention exit status is 75. Homebrew flock was tested using isolated synthetic
commands, not the predictive pipeline. Independent processes each opened the
same temporary lock file on FD 9: one acquired and held it, another failed its
nonblocking attempt, and a bounded wait succeeded after release. An invalid
unopened descriptor produced an explicit bad-descriptor failure. The corrected
synthetic test passed; an earlier test omitted the second process's open and
was not treated as contention evidence. Production Linux descriptor locking and
the database advisory writer lock are unchanged. Never use the real production
predictive pipeline to test file locking.

## Evidence and non-blocking follow-up

Accepted results and hashes are retained locally in the ignored, owner-only
`.migration/aster-qualification-20261230/evidence/` directory (under 500 KiB).
`manifest.json` binds the source revision, counts and checksums. The four final
JUnit files and short logs, inventory, guard-probe output and fixture patch are
retained; database directories, environment files, credentials, failed-run logs
and large generated artifacts are excluded. This is routine local qualification
evidence, not persistent private runtime data, so it does not belong in
`.secrets/`. Keep or relocate this evidence deliberately; `/tmp` is not its
retention location. The Git report records the accepted counts; generated
evidence itself is not committed.

Non-blocking follow-up, outside this accepted migration:

* Optional Immich/OpenWebUI integration: one test needs an explicitly supplied
  patched `OPENWEBUI_CHECKOUT`. It is not a database or live-service requirement.
* Existing FastAPI `ORJSONResponse` deprecation warning; no behavior change or
  dependency upgrade was made to suppress it.
* Migration npm installation reported **24 vulnerabilities: 3 low, 5 moderate,
  14 high and 2 critical**. This is the recorded installation finding, not a fresh
  audit or a claim about production exploitability. Separately inspect current
  audit advisories, distinguish production/runtime from build/test dependencies,
  assess applicability and propose reviewed remediation. No `npm audit fix` or
  dependency modernization is part of closeout.
* Historical root `.venv` purpose remains unresolved. Preserve the environment
  and its distinct inventory pending source/history review; no retirement or
  consolidation is authorized by migration acceptance.

GitHub publication and Acorn deployment remain separate authorized steps. Verify
the approved release commit on GitHub main before any deployment, deploy only
that approved commit's files, preserve Acorn's schedule, and use the existing
[guarded restart procedure](pipeline-log-recovery.md). This local closeout does
not authorize publication or production changes.
