# Acorn dependency rollout and reversal

**Future procedure only. Explicit deployment authorization is required.** The [qualification](acorn-native-dependency-qualification.md) left the incumbent running. Use a single interactive Bash shell as `jmnovak` on Acorn. Do not run these steps on Birch. The staged checkout has no production settings or scheduler. Do not run its development server.

## 1. Recheck before the authorized window

The reviewed source transition is exactly `fb1e3f0` → `3dc7eb1` → `4bce24c`. Stop and requalify if production has advanced. Confirm the current execution lock, daily slot and any scheduled retries, manual runs, labeling, discovery, digest and administrative activity. Choose an idle interval outside them and hold manual launches until verification finishes. Do not disable the scheduler or change the timezone.

Deploy exactly `4bce24c0daf0bbbf26ae8088ad21f15210b7f827` from the pinned bundle. The subsequent Birch documentation commit is outside the deployment. Do not pull the branch tip, replace the whole working directory, clean untracked files or touch either sibling MCP service. They share the checkout and have independent Python installations.

The operator confirmed that the authenticated sudo policy listing permits the exact restart as `jmnovak`. Prior journal entries show successful authorization. The readiness SSH session had no authenticated sudo timestamp. Validate current permission in the deployment terminal before switching anything. The `-l` command below lists permission without performing a restart. Stop on a denied check or an authentication failure. Preserve the existing unit, environment file, proxy, API paths, frontend and log directories.

```bash
set -euo pipefail
umask 077
cd /opt/plexintel
export REVIEW=/home/jmnovak/plexintel-qualification-4bce24c
export BASE=fb1e3f0029947f13a1915b80e1507dbff6e2eaff
export NEXT=4bce24c0daf0bbbf26ae8088ad21f15210b7f827
export PAIR=/opt/plexintel/.migration/dependency-4bce24c
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$BASE"
test -z "$(git status --porcelain --untracked-files=no)"
test -d plexenv
test ! -L plexenv
test ! -e "$PAIR"
test ! -L "$PAIR"
test -d .migration
test -w .migration
systemctl is-active --quiet plexintel-backend.service
systemctl show plexintel-backend.service -p MainPID -p ExecMainStartTimestamp -p WorkingDirectory -p MemoryMax
sudo -v
sudo -n -N -v
sudo -n -l /usr/bin/systemctl restart plexintel-backend.service
printf '%s  %s\n' efaa0cac4dca1634328bbe76a089ad2f6e4f72d1eda8d50ab8ba461ed91d970d "$REVIEW/approved.bundle" | sha256sum -c -
git bundle verify "$REVIEW/approved.bundle"
(
    cd "$REVIEW"
    sha256sum --quiet -c - <<'HASHES'
c542d94c732e4894a6138771b8a322f69b9ad54187881d5823e7a8c0fbe667f5  wheels.sha256
24b85fd3b81767d23daaa4fc371b362234d61c22865f0df6191118d074fe2024  installed.txt
fae06bfb90a79faad2f6d104314e3ec04c1dc4a66bb3fd7a3229fc311c590217  frontend.sha256
f90976f37406c5faa4022995875c4ea6fd92de6594ff68f93249c2a049e356ad  stage.sha256
3892415c3c93e41805c0a7e94b2a6978698df95cd5dc879a1fa8ea3f03596ecc  source.sha256
HASHES
    sha256sum --quiet -c stage.sha256
    sha256sum --quiet -c wheels.sha256
    test "$(find wheels -mindepth 1 | wc -l)" -eq 119
    cd source
    sha256sum --quiet -c ../source.sha256
)
sha256sum --quiet -c "$REVIEW/frontend.sha256"
git fetch --no-tags "$REVIEW/approved.bundle" HEAD
test "$(git rev-parse FETCH_HEAD)" = "$NEXT"
test "$(git rev-parse "$NEXT~2")" = "$BASE"
git diff --stat "$BASE" "$NEXT"
git diff --exit-code "$BASE" "$NEXT" -- immich-mcp mealie-mcp frontend scripts api/main.py api/services/pipeline_service.py api/services/pipeline_scheduler.py run_daily_pipeline.sh
systemctl is-active --quiet immich-mcp.service
systemctl is-active --quiet mealie-mcp.service
while IFS= read -r file; do
    test ! -e "$file" && test ! -L "$file" || exit 1
done < <(git diff --diff-filter=A --name-only "$BASE" "$NEXT")
```

Review the diff before continuing. The reviewed pair changes only two application Python files, manifests, documentation and tests. No new database migration, service configuration or frontend change belongs in this release. Confirm current database recovery coverage and the active model/configuration plus the matching last-good archive. Preserve those files under their existing protections. If the active model has changed since qualification, repeat the load and paired frozen comparison against that artifact before promotion. Never substitute the November fixture model.

## 2. Prepare the persistent replacement without changing the live path

The review directory is on the container filesystem. Keep production on the persistent mount. Rebuild from the exact checked wheels in the intended final physical directory to preserve absolute interpreter paths in console scripts. The stable service path remains `/opt/plexintel/plexenv`. Do not move the home-directory venv, mix NCCL versions or install into the running environment.

```bash
mkdir -m 700 "$PAIR"
function plexintel_preserved_state() {
    for unit in plexintel-backend.service immich-mcp.service mealie-mcp.service; do
        systemctl cat "$unit" | sha256sum
        systemctl show "$unit" -p UnitFileState -p WorkingDirectory -p User -p MemoryMax -p StandardOutput -p StandardError
    done
    systemctl show immich-mcp.service mealie-mcp.service -p Id -p MainPID -p ActiveState -p ExecMainStartTimestamp
    sha256sum .env immich-mcp/.env mealie-mcp/.env
    for venv in immich-mcp/.venv mealie-mcp/.venv; do
        stat -c '%d:%i %a %u %g' "$venv" "$venv/bin/python"
        sha256sum "$venv/bin/uvicorn" "$venv/pyvenv.cfg"
    done
    stat -c '%d:%i %a %u %g' logs logs/pipeline.log logs/daily-pipeline.lock
}
plexintel_preserved_state > "$PAIR/preserved.before"
git rev-parse HEAD > "$PAIR/incumbent.commit"
plexenv/bin/python -B -m pip freeze --all > "$PAIR/incumbent.freeze"
sha256sum .secrets/predictor/latest-evaluation.json .secrets/predictor/last-good.tar .secrets/predictor/*.joblib > "$PAIR/incumbent.sha256"
git show "$NEXT:requirements.txt" | grep -v '^--find-links ' > "$PAIR/offline.txt"
/usr/bin/python3.13 -m venv "$PAIR/runtime"
"$PAIR/runtime/bin/python" -m pip --isolated install --no-index --find-links "$REVIEW/wheels" pip==26.3.1
"$PAIR/runtime/bin/python" -m pip --isolated install --no-index --find-links "$REVIEW/wheels" --only-binary=:all: -r "$PAIR/offline.txt"
"$PAIR/runtime/bin/python" -B -m pip check
"$PAIR/runtime/bin/python" -B -m pip freeze --all > "$PAIR/candidate.freeze"
diff -u "$REVIEW/installed.txt" "$PAIR/candidate.freeze"
test "$(head -n 1 "$PAIR/runtime/bin/uvicorn")" = "#!$PAIR/runtime/bin/python"
test "$(head -n 1 "$PAIR/runtime/bin/pip")" = "#!$PAIR/runtime/bin/python"
"$PAIR/runtime/bin/uvicorn" --version
"$PAIR/runtime/bin/python" -IB - <<'PY'
import hashlib, sys
from pathlib import Path
from importlib.metadata import distributions
import torch, xgboost, shap, sklearn, mcp
packages = {d.name.lower().replace('_','-'): d for d in distributions()}
assert len(packages) == 119 and 'nvidia-nccl-cu12' not in packages
assert torch.__version__ == '2.16.0+cpu' and torch.version.cuda is None
owners = [(n, f.locate()) for n,d in packages.items() for f in d.files or [] if f.name == 'libnccl.so.2']
assert len(owners) == 1 and owners[0][0] == 'nvidia-nccl-cu13'
with owners[0][1].open('rb') as handle:
    assert hashlib.file_digest(handle,'sha256').hexdigest() == 'bea5508ef8a61ce4df029ec9a8adf9516f79dffc1dbaad13b69a43de8792d679'
PY
ln -s "$PAIR/runtime" "$PAIR/other"
mkdir "$PAIR/rehearsal"
mv --exchange --no-copy -T "$PAIR/other" "$PAIR/rehearsal"
mv --exchange --no-copy -T "$PAIR/other" "$PAIR/rehearsal"
test "$(readlink "$PAIR/other")" = "$PAIR/runtime"
test "$(stat -c %d plexenv)" = "$(stat -c %d "$PAIR")"
```

The populated-directory exchange and reversal passed on Acorn's persistent ZFS mount with disposable paths. Repeat the short check above to detect mount changes since qualification. If unsupported, leave the installation unchanged. Keep the physical runtime path fixed for the life of the release. The second entry holds the inactive rollback environment. Its console scripts contain absolute paths to the canonical location. While it is parked, invoke its interpreter directly if needed. Only use the old console scripts after restoring the directory.

## 3. Record a read-only receipt and switch

Use the following helper from the application root before the switch and again after restart. It performs only reads, never imports the ASGI lifespan and does not print credentials or personal data.

```bash
function plexintel_release_receipt() {
    "$1" -B - <<'PY'
from contextlib import closing
from pathlib import Path
from dotenv import load_dotenv
import psycopg2
load_dotenv(Path('.env'), override=False)
from api.db.connection import get_database_url
from api.predictive.artifacts import current_config, load_model
from api.predictive.provenance import source_sha256
from api.services.app_settings import resolve_settings
with closing(psycopg2.connect(get_database_url(), connect_timeout=5,
        options='-c default_transaction_read_only=on -c statement_timeout=6000 -c lock_timeout=750')) as conn:
    conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
    config = current_config(conn)
    assert config['source_sha256'] == source_sha256()
    keys = ['pipeline.enabled','pipeline.frequency','pipeline.run_time','pipeline.timezone',
            'pipeline.labeling_enabled','recommendations.display_threshold','scoring.watched_engagement_threshold']
    settings = resolve_settings(keys=keys, require_database=True, conn=conn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM pipeline_runs WHERE status IN ('started','cancel_requested')")
        if cur.fetchone()[0]:
            raise SystemExit('Active run. Stop.')
        cur.execute("SELECT count(*) FROM recommendations")
        recs = cur.fetchone()[0]
        cur.execute("""SELECT count(*),count(*) FILTER (WHERE config_id IS DISTINCT FROM %s
                       OR model_version IS DISTINCT FROM %s) FROM shap_prediction_context""",
                    (config['config_id'],config['model_sha256']))
        contexts, mismatches = cur.fetchone()
        assert mismatches == 0
    conn.rollback()
bundle, vocab = load_model(config)
assert bundle['model'].get_booster().feature_names == vocab.names
print(config['model_sha256'], config['feature_space_id'], len(vocab.names), recs, contexts)
print([(k,settings[k].value) for k in keys])
PY
}
```

```bash
plexintel_release_receipt plexenv/bin/python > "$PAIR/before"
plexintel_release_receipt "$PAIR/runtime/bin/python" > "$PAIR/candidate"
diff -u "$PAIR/before" "$PAIR/candidate"
cat "$PAIR/before"
```

Use the existing [guarded restart](pipeline-log-recovery.md). The one-time shell function below reserves the same lock while switching the source and environment, then releases it before the standard restart guard reacquires it. A preflight alone does not hold the lock. If a competing worker wins the handoff, the guard refuses restart. Keep manual traffic held, inspect that worker and wait for a safe idle point. Never bypass the guard or blindly repeat the exchange.

```bash
function plexintel_switch_pair() {
    local direction="$1"
    local guard_python="${2:-plexenv/bin/python}"
    sudo -v
    sudo -n -N -v
    sudo -n -l /usr/bin/systemctl restart plexintel-backend.service
    "$guard_python" -B scripts/restart_backend_safely.py --check-only
    "$guard_python" -B - "$direction" <<'PY'
import os, subprocess, sys
from pathlib import Path
from scripts.restart_backend_safely import active_workers, try_acquire_pipeline_lock
pair = Path(os.environ['PAIR'])
slot = pair / 'other'
base, new = os.environ['BASE'], os.environ['NEXT']
direction = sys.argv[1]
assert direction in ('promote','revert')
forward = direction == 'promote'
def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()
lock = try_acquire_pipeline_lock(source='guarded-backend-deployment')
if lock is None:
    raise SystemExit('Busy. Stop.')
try:
    if active_workers() or git('status','--porcelain','--untracked-files=no'):
        raise SystemExit('Active worker or changed files. Stop.')
    assert git('rev-parse','HEAD') == (base if forward else new)
    assert git('rev-parse','refs/heads/main') == base
    assert git('branch','--show-current') == ('main' if forward else '')
    link, directory = (slot,Path('plexenv')) if forward else (Path('plexenv'),slot)
    assert link.is_symlink() and link.resolve() == pair / 'runtime'
    assert directory.is_dir() and not directory.is_symlink()
    assert (directory / 'bin/python').is_file()
    exchange = ['mv','--exchange','--no-copy','-T',str(slot),'plexenv']
    subprocess.run(exchange, check=True)
    try:
        subprocess.run(['git','switch','--detach',new] if forward else ['git','switch','main'], check=True)
    except BaseException:
        subprocess.run(exchange, check=True)
        raise
finally:
    lock.release()
PY
    plexenv/bin/python -B scripts/restart_backend_safely.py --restart
}
```

```bash
sha256sum --quiet -c "$PAIR/incumbent.sha256"
plexintel_preserved_state > "$PAIR/preserved.ready"
cmp "$PAIR/preserved.before" "$PAIR/preserved.ready"
sha256sum --quiet -c "$REVIEW/frontend.sha256"
plexintel_switch_pair promote
```

Run the function as a standalone command with `set -e` active. The service unit remains enabled. There is no direct systemctl restart, additional listener, timer, migration command, daily job or score-only job in this procedure. Keep main at the original commit during initial verification so reversal can restore it directly.

## 4. Verify and decide

```bash
systemctl is-active --quiet plexintel-backend.service
systemctl show plexintel-backend.service -p MainPID -p ExecMainStartTimestamp -p MemoryMax -p WorkingDirectory
test "$(git rev-parse HEAD)" = "$NEXT"
test "$(readlink -f plexenv)" = "$PAIR/runtime"
test "$(head -n 1 plexenv/bin/uvicorn)" = "#!$PAIR/runtime/bin/python"
plexenv/bin/python -IB -c 'import os, sys, mcp; from pathlib import Path; target = Path(os.environ["PAIR"]) / "runtime"; assert Path(sys.prefix).resolve() == target and Path(mcp.__file__).resolve().is_relative_to(target)'
plexintel_preserved_state > "$PAIR/preserved.after"
cmp "$PAIR/preserved.before" "$PAIR/preserved.after"
curl -fsS --max-time 8 http://127.0.0.1:8489/api/library/health
curl -fsS --max-time 8 https://plexintel.kabolly.com/api/library/health
plexintel_release_receipt plexenv/bin/python > "$PAIR/after"
diff -u "$PAIR/before" "$PAIR/after"
sha256sum --quiet -c "$PAIR/incumbent.sha256"
sha256sum --quiet -c "$REVIEW/frontend.sha256"
```

Allow normal application startup before evaluating health. Verify a new service PID, startup journal, existing authenticated recommendation and explanation reads, both MCP URL forms, discovery, protected-tool challenge and actual authorized OAuth and OpenWebUI clients using the [MCP checks](chatgpt-mcp-oauth-setup.md). Preserve dashboard access, log permissions, stage events and existing schedule. Observe the next authorized normal run for reuse, memory, elapsed time, errors, retained output and published receipt. Do not trigger a second run. Avoid interpreting the aggregate RSS of a test process as the unit's total consumption.

## 5. Roll back or finalize

If an error closed the shell, open a fresh Bash shell. Restore only the options, umask, directory and four exports at the top of step 1, the function definition in step 2 and both function definitions in step 3. Inspect the actual state with `git status -sb --untracked-files=no`, `ls -ld plexenv "$PAIR/other"` and `systemctl status plexintel-backend.service`. Keep the same scheduling and lock precautions. If publication has advanced, verify the newly active model with the old libraries before reverting.

For failed imports, health, auth, active model loading, unexplained score changes or operational problems, preserve the failed startup diagnostics and check which pair is actually selected. If the switch completed, HEAD is detached at NEXT, main is still BASE, and the old environment is at `$PAIR/other`, use the same shell functions at an idle point.

```bash
cd /opt/plexintel
plexintel_switch_pair revert
test "$(git rev-parse HEAD)" = "$BASE"
test ! -L plexenv
test "$(head -n 1 plexenv/bin/uvicorn)" = '#!/opt/plexintel/plexenv/bin/python'
plexintel_preserved_state > "$PAIR/preserved.reverted"
cmp "$PAIR/preserved.before" "$PAIR/preserved.reverted"
sha256sum --quiet -c "$REVIEW/frontend.sha256"
systemctl is-active --quiet plexintel-backend.service
curl -fsS --max-time 8 http://127.0.0.1:8489/api/library/health
plexintel_release_receipt plexenv/bin/python > "$PAIR/reverted"
diff -u "$PAIR/before" "$PAIR/reverted"
```

Recheck the proxy, real client access, model receipt and schedule. If the selected interpreter cannot run the guard and the pair is still fully promoted, use `plexintel_switch_pair revert "$PAIR/other/bin/python"` for reversal. This uses the incumbent for preflight and switching and the restored canonical interpreter for restart. If neither guard can run, stop for operator recovery. If the software switch never completed, inspect HEAD, link targets and service PID before any action. Do not exchange twice or reset a changed worktree.

A software reversal does not restore database state. Escalate any required model/data restore for separate approval and use a verified matching pair. Leave the inactive Birch backend inactive.

Only after acceptance and closure of this rollback window, attach main to the accepted commit without a push. Do this only while still detached at NEXT with main at BASE.

```bash
test "$(git rev-parse HEAD)" = "$NEXT"
test -z "$(git branch --show-current)"
git update-ref refs/heads/main "$NEXT" "$BASE"
git switch main
```

Retire the inactive rollback copy and temporary review area under the agreed retention decision. Keep the physical environment targeted by the live `plexenv` link. No permanent second application or environment is needed.
