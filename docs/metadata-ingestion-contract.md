# Normalized metadata acceptance

The existing library row and its relationship tables own current PlexIntel
metadata. Ordinary collection discovers absent titles and accepts them once.
The daily predictor refreshes verified catalog fields when Plex revisions change.
Incremental GUID repair also
handles missing GUIDs and verified provisional TV identities as scoped edits.
Predictive source validation, cache reuse, eligibility and publication remain
owned by the predictor.

## Acceptance and evidence

`api/services/metadata_ingestion.py` validates the requested/returned key, media
kind, existing canonical identity rules, parent/series relationships, and usable
movie/episode runtime. Zero season/episode indexes are retained. Optional
descriptive fields can be empty or unavailable; malformed collections and
operationally incomplete required identity/runtime cannot be accepted. Tautulli
optional descriptive fields omitted/null are recorded as unavailable, **not** as
an observed empty set. Cast/genre fallback retains its series scope. No director
is required for a show/season, and no provider person ID is required.

The title, dictionaries/relationships and successful receipt commit together.
Relationship helpers never commit or swallow errors. Writers use the short
transaction advisory mutex `(184727, 73)`, fetch remotely before acquiring it,
and use insert-on-conflict-skip for new titles. A competing insert never appends
relationships to the winner. Failed attempts leave no partial accepted title.
Receipt insertion failure also rolls back acceptance. A connection lost during
commit is checked against receipts through a fresh read-only connection; the
job reports the resolved/unknown outcome and stops rather than guessing or
retrying writes. Reapply a correction plan to resolve its operation ID safely.

`metadata_collection.py` collects and checks discovery pages before accepting
new titles, preserving the existing library scope. Users/history retain separate
transactions and visible outcomes. A partial metadata/discovery failure produces
a nonzero collection exit even if other work committed, preserving the
predictor's existing source-failure behavior and last published results.
The narrow incomplete-new-title deferrals described below are reported
separately from those failures.

Tautulli library listings are paginated; its `get_children_metadata` endpoint
returns one complete `children_list` with `children_count`. Validate that raw
count before removing the known untyped "All episodes" navigation row from a
season listing. That row has no rating key, GUID, type or hierarchy indexes and
is not an ingestible title. All real children still require valid unique keys;
truncated/count-mismatched responses fail coverage. Larger child lists must not
be treated as 50-row pages or truncated to that size. A malformed real child
reports its endpoint, parent key, row index and field without logging payloads.

Initial ingestion uses a bounded cache of up to 128 validated candidates. GUID
repair shares source parent responses for the duration of its pass. Both paths
use metadata fields and identity anchors without loading vectors. Ordinary
skips create no receipts.

## Incomplete new titles

A new title with genuinely missing required source data is **deferred**, not
accepted as an incomplete immutable snapshot. Missing/blank GUIDs, the exact
`local://<requested key>` placeholder, empty titles, missing/zero
runtime, absent TV numbering and absent hierarchy keys can be incomplete source
data. The normal validators still reject these candidates. The collector may
continue for other titles only after dependency checks and an audited deferral.
Negative or malformed values, wrong returned keys/kinds, conflicting GUIDs,
unsupported nonlocal GUID formats and malformed collections remain errors.

A deferral writes no library row, relationships, vectors or successful acceptance
receipt. It reuses `metadata_ingestion_events`: `operation='ingest'`,
`outcome='failed'` (acceptance did not happen), the precise reason, and
`evidence.disposition='deferred'`, source key, field and observation time.
This preserves the existing schema and audit meaning; **no migration is needed**.
The operator status reports `deferred_initial` while that remains the latest
initial attempt; successful later acceptance reports `accepted` and retains all
prior receipts. Ordinary ingestion retries absent titles naturally. There is
no additional scheduler. The daily predictor handles refresh of accepted metadata.

Before deferring, the collector checks for a concurrent accepted row and protects
previous applied receipts, existing descendants, media/watch vectors, published
recommendations, training rows and feedback. A concurrent valid acceptance is
an ordinary skip. Unsafe existing dependencies or unknown dependency coverage
stay fatal. Newly deferred parents also defer their new dependent children,
without inventing parent identities or repeatedly refetching the same parent.

Raw watch history is retained. Existing predictive history partitioning explicitly
accounts for library-unlinked events without existing vectors as quarantined
history; it can re-admit them once their title is accepted. Existing watch vectors
and unresolved feedback are never silently dropped behind a deferral. Predictive
identity rules, supervision, suppression and vector/publication contracts are
unchanged.

Importer metrics distinguish `metadata.deferred` from `metadata.failed`, complete
inventory discovery from `metadata_coverage='partial'`, and successful collection
with `status='completed_with_deferrals'`. Per-title events and an explicit warning
appear in the existing pipeline output. Thus four valid new titles plus one
incomplete title produce four acceptances and one deferral, with exit status 0
provided all other work succeeds. The pipeline can process eligible accepted
sources; it does not claim full metadata acceptance coverage.

Incomplete inventory discovery, provider/transport failures, missing schema,
transaction/receipt errors, identity conflicts and unsafe dependencies still
produce a nonzero exit and preserve prior published predictions. A deferral
receipt whose commit acknowledgement is lost also stops the run with an unknown
outcome; no write is retried. Preview applies the same dependency checks in a
read-only transaction and writes neither receipts nor sequences.

## The one additive relation

`metadata_ingestion_events` is the application's append-only acceptance and
correction ledger. It stores a contract version, operation ID, outcome, source
presence/scope, observation time and hashes; corrections retain scoped
before/after values. `recorded_at` is receipt creation time, not an inferred
PostgreSQL commit timestamp. Failures can precede successful retry; applied
operation/key pairs are unique. There is no FK to missing titles or prunable
pipeline runs. No legacy records are seeded.

* Row absent: new/rediscoverable title; a failed receipt explains a previous
  incomplete attempt when available.
* Row with successful initial-acceptance receipt: accepted under that version.
* Later successful completion/correction: retains acceptance and records change.
* Row without an initial-acceptance receipt: historical completeness unknown,
  even if a narrow legacy repair has succeeded.

The migration is deliberately outside startup's `migrations/*.sql` glob:
`api/db/migrations/optional/metadata_ingestion/001_contract.sql`. It must be
applied explicitly and transactionally before deploying the new ingestion
writer. Fresh-install DDL is included in `create.sql`. Missing migration fails
new ingestion before writes; optional feedback GUID completion defers while
feedback remains available. Normal read APIs do not require the ledger.

Production migration/deployment, any data repair, and scheduler changes are
separate from isolated implementation approval. No production backfill is
needed or authorized by installing the ledger.

## Operator interfaces

No importer arguments means usage and no writes. Explicit `--mode full` scans
the full configured scope but only accepts absent titles; it never overwrites
existing records. `--mode incremental --no-embeddings` remains the daily runner's
invocation. Recover mode also restores missing parents before children.
Retired numeric modes remain guarded; this change does not reactivate the old
Recently Added launcher or change timers.

`--dry-run` for normalized modes uses a read-only database connection and skips
schema bootstrap, source cache clear, users/history writes and inference.
Preview means no attempted INSERT followed by rollback: sequences stay unchanged.

### Conditional daily refresh and reconciliation preview

After initial acceptance and GUID repair, the daily worker reads the existing
catalog and published metadata revision evidence, without fetching vectors for
catalog comparison. It scans Plex revisions once. One resolver shares exact-key
item details and verified parent details with predictive preparation. An
unchanged signature uses the prior source and skips catalog comparison. A
targeted preview can surface accumulated discrepancies on unchanged keys.
The refresh runs before the final repeatable-read predictive snapshot and source
signature. A changed catalog after that snapshot still fails the existing
publication drift check.

Exact local keys, typed GUIDs, and TV hierarchy and coordinates are required for
catalog correction. Recovered and stored-only sources remain available to the
existing predictive path. Routine changes include title and episode title,
synopsis and episode synopsis, year, materialized show title, sub-second
differences in playables' same-scope runtime, and comparable credits.
The runtime precision window accounts for millisecond deltas below the existing
whole-second reporting granularity. Larger changes need edition evidence.
Nominal show and season runtimes remain a separate scope. Thumbnail versions on
the same Plex item preserve their current poster path and cache behavior.

Manual corrections retain ownership of their fields. A missing or malformed
field never authorizes a catalog clear. Empty credit collections require review
before removing known links. Direct and inherited credits are compared in their
own scope. A parent change updates a child's materialized inherited credits only
when an existing acceptance receipt proves the scope. Where prior verified,
same-identity input can fill an unavailable or ambiguous observation, the
predictor can retain the attributable component and defer catalog edits for that
component. The retained observation time is recorded and the revision remains
eligible for a future retry. Differences with no comparable prior evidence are
reported for review. Writers, studio, countries and content rating remain in
predictive metadata because the primary catalog has no fields for them.

The writer bulk-validates before hashes and expected identities under the
existing metadata mutex, batches equivalent SQL operations and commits actual
edits and correction receipts in one transaction. Relationship deltas preserve
links that already match. Remote fetches finish before the correction transaction.
The existing commit-resolution path checks the atomic batch's first applied
receipt if the connection loses its acknowledgement. The current catalog can
advance before the next predictive publication. A later predictive failure
leaves the preceding published model, scores and historical provenance available.
Score-only retains its incumbent source-value check. A future daily retry uses
the existing published and pending vector checks.

A scoped preview uses the same observation policy and reports candidate
corrections, equivalent values, and deferred fields. It issues read-only Plex
requests and uses a read-only database connection:

```sh
python scripts/correct_metadata.py preview-refresh --rating-key 123 \
  --output /tmp/plexintel-private-refresh-preview.json
python scripts/correct_metadata.py apply --plan /tmp/plexintel-private-refresh-preview.json --dry-run
```

Review ambiguous entries and any manual overrides. The output includes the
exact correction plans. The existing `apply` command accepts the reviewed
batch under the predictive and metadata writer locks. Refresh the preview
near the authorized application window. Apply rechecks catalog before hashes
and parent lineage. Use the existing receipt-backed inverse workflow for catalog rollback.
Predictive last-good recovery covers the published model and derived data.
Retain the scoped catalog before-state separately for a reconciliation window.

Grouped watch history and playhead completion keep their existing policies.
A verified rename can match an older exact recorded title through a contiguous
same-GUID receipt chain. An unverified edit or a GUID transition breaks the
chain. Recorded playback titles remain intact. Catalog invalidation continues
through the existing triggers, with batched writes and receipts committing
together.

### Explicit operations

Explicit correction preparation (examples describe the interface, not authority
to mutate production):

```sh
python scripts/correct_metadata.py status --rating-key 123
python scripts/correct_metadata.py preview --rating-key 123 \
  --changes changes.json --operator operator --reason "Scoped correction" \
  --output private-plan.json
python scripts/correct_metadata.py apply --plan private-plan.json --dry-run
python scripts/correct_metadata.py apply --plan private-plan.json
```

Preview files show existing scoped values alongside the proposed fields/operations
and are exclusively created with mode 0600. A changes file names only
authorized fields and relationships, for example:

```json
{"fields":{"summary":"Corrected synopsis"},
 "relationships":{"actors":{"action":"remove","values":[456]}}}
```

Supported relationship actions are `add`, `remove`, `replace`, and actor `orders`.
`remove` uses existing integer dictionary IDs; `replace: []` is an explicit
authorized clear. Missing/unknown source data never implies deletion. Dictionary
names are not globally renamed. The before-state fingerprint and identity are
rechecked under lock. A stale plan requires a fresh preview; repeated application
of the same operation is a no-op/replay. Changing the content of an already
applied operation ID is rejected.

`preview --completion` fills identified missing scalar fields; it cannot replace
known values or refresh membership. Explicit membership changes use correction
mode. `orders --rating-key ... --operator ... --reason ... --output ...` prepares
NULL-order completion for current members only. `--reorder` explicitly permits
known-order changes while preserving membership. Ambiguous order collisions defer
to reviewed reorder. The importer `backfill_cast_order` alias requires explicit
keys/operator/reason, previews by default, and applies only with `--apply --plan`
using those exact reviewed values; apply never refetches or rebuilds a new plan.

GUID repair is shared by incremental collection and feedback. Missing GUIDs
use the existing key, type, title, year, parent and retained-GUID checks.
Provisional TV candidates must have the exact `local://<rating_key>` placeholder.
Incremental collection uses its existing discovery results to scope those
candidates, processes seasons before episodes, and shares detailed parent
responses across siblings. Confirmation requires a typed Plex GUID, matching
TV coordinates, and current show and season identities that agree with the
library. An episode can receive its official title even if its prior title was
generic. Missing descriptive values preserve stored data, including the stored
season runtime. A retained GUID must match the original placeholder or the
verified new GUID.

The existing correction receipt records lineage and the changed fields. A
parent's previewed identity can be used for a child's read-only preview.
Application rechecks the stored row, parents and retained anchor under the
existing writer transaction. Still-provisional titles and episodes waiting for
a provisional parent are reported as `guid_completion.deferred`. Conflicting
lineage, malformed identities and conflicting retained GUIDs are failures. In
feedback, an optional repair uses a savepoint in the caller's transaction.

Explicit operator application takes the existing predictor writer lock
nonblockingly and defers if the predictor is active. Normal collection never
tries to acquire that parent-owned lock again.

## Existing data, corrections and recovery

Treat NULL optional fields, populated GUIDs and differences from a newer
predictive snapshot as insufficient evidence for a correction. Confirmed
defects require scoped evidence and a reviewed preview before production
mutation. `inverse --event-id ... --operator ... --reason ... --output ...`
prepares a separate reversal preview and refuses intervening changes. It cannot
delete an initially accepted title. Reversal is an explicit inverse plan with a fresh expected
state; preserve the original receipt. Keep the old `.bk` importer unchanged as
historical evidence and outside supported launchers/deployment. Application
contracts cannot make privileged ad hoc SQL or historical scripts safe.

Future viewing-history connections should use normalized series/movie credits
and honest series wording. No second metadata catalog, age TTL, polling service
or periodic metadata validation is introduced. Successful existing-title change
events provide a future invalidation hook; failed attempts and skipped titles
are not changes. A committed event-count token handles out-of-order commits;
bare global MAX(sequence) is not a safe commit watermark. Selected connection
persistence remains a separate feature.

For rollout, apply the optional migration only when authorized, deploy the
coherent writer change, and observe an already scheduled collection. For rollback,
retain accepted metadata and receipts. Prefer a verified safe writer build; do
not restore broad-upsert behavior as an automatic rollback. If no safe writer is
available, stop normalized writes/keep preview available and preserve published
recommendations. No destructive schema rollback or blanket reimport is needed.

## Acorn qualification for the Season 3 repair

After separate production approval, use the checkout used by
`plexintel-backend.service` on Acorn. Use the configured production environment
and the existing predictor artifact directory. Record the current revision and
verify the incumbent publication. Reserve a window without a competing manual
or scheduled workload. The metadata audit ledger is already installed on Birch.

```bash
cd "$(systemctl show plexintel-backend.service -p WorkingDirectory --value)"
git status --short
prior_revision=$(git rev-parse HEAD)
printf '%s\n' "$prior_revision"
plexenv/bin/python scripts/restart_backend_safely.py --check-only
plexenv/bin/python scripts/predictive_pipeline.py verify
```

With the checkout clean and `reviewed_revision` set to the approved commit,
fast-forward the checkout and restart it under the execution lock. Keep the
prior revision and incumbent model and publication backup available. Use the
same reconciliation log directory for the remaining steps.

```bash
set -e -o pipefail
test -z "$(git status --porcelain)"
git fetch origin
git merge --ff-only "$reviewed_revision"
test "$(git rev-parse HEAD)" = "$reviewed_revision"
plexenv/bin/python scripts/restart_backend_safely.py --restart
umask 077
reconciliation_logs=$(mktemp -d /tmp/plexintel-reconciliation-XXXXXX)
plexenv/bin/python fetch_tautulli_data.py --mode incremental --no-embeddings --dry-run \
  | tee "$reconciliation_logs/preview.log"
```

Review the `metadata_guid_completion` entries. The expected `would_apply` keys
are `37091` followed by `37092`, `37203`, `37297`, `37428`, `37524`, `37566`, and
`37625`. The eight audited Friends episodes should be deferred. Stop if the
scope changes, the season is out of order, or collection reports a failure.
Save the eight library rows with the read-only query below before applying the
repair. Then run the approved incremental collection. This entry point also
performs its regular users and watch history sync.

```bash
plexenv/bin/python fetch_tautulli_data.py --mode incremental --no-embeddings \
  | tee "$reconciliation_logs/apply.log"
plexenv/bin/python fetch_tautulli_data.py --mode incremental --no-embeddings --dry-run \
  | tee "$reconciliation_logs/repeat-preview.log"
```

Confirm eight applied `provisional_guid_maturation` receipts and zero repeat
changes for those keys. Run this check in a read-only connection to Birch.
Match the operation IDs to `apply.log` and record the event IDs for recovery.
Compare with the current Plex identities, coordinates and official titles, and
check the preserved season duration and repeat Friends deferrals.

```sql
BEGIN READ ONLY;
SELECT rating_key, media_type, title, plex_guid, parent_rating_key, show_rating_key,
       season_number, episode_number, duration
FROM public.library
WHERE rating_key IN (37091,37092,37203,37297,37428,37524,37566,37625)
ORDER BY rating_key;
SELECT event_id, operation_id, rating_key, changes
FROM public.metadata_ingestion_events
WHERE rating_key IN (37091,37092,37203,37297,37428,37524,37566,37625)
  AND reason = 'provisional_guid_maturation' AND outcome = 'applied'
ORDER BY event_id;
ROLLBACK;
```

Run one monitored prediction workload through the existing Acorn launcher.
Record elapsed time and per-stage outcomes through training, scoring,
publication and verification. Sample peak CPU and memory for the Acorn worker
and its subprocesses. Capture Habanero available memory, memory pressure and ZFS
ARC size, target and eviction activity before, during and after the same run.
Check media/watch reuse and inference counts and confirm recommendations are
servable under the verified publication.

```bash
/usr/bin/time -v ./run_daily_pipeline.sh --no-labeling 2>&1 \
  | tee "$reconciliation_logs/pipeline.log"
plexenv/bin/python scripts/predictive_pipeline.py verify \
  | tee "$reconciliation_logs/verify.log"
```

For a code rollback, retain the canonical metadata and its receipts and restore
the recorded Acorn revision. Set `prior_revision` to the recorded commit if
using a new shell.

```bash
plexenv/bin/python scripts/restart_backend_safely.py --check-only
git switch --detach "$prior_revision"
plexenv/bin/python scripts/restart_backend_safely.py --restart
```

A failure before publication preserves the incumbent. If recovery approval
calls for reverting publication, run the existing recovery command against the
verified last-good artifact, then verify it.

```bash
plexenv/bin/python scripts/predictive_pipeline.py restore-last-good --execute
plexenv/bin/python scripts/predictive_pipeline.py verify
```

If a reviewed data reversal is required, keep the patched correction tool
available and keep collection idle. Reverse the episode receipts before the
season receipt. For each applied event ID, prepare, review, validate and then
apply its exact inverse. The tool refuses a changed row or an inverse with
different fields. Restoring provisional GUIDs can reproduce the original
predictive mismatch while Plex serves the canonical records.

```bash
# Set event_id to the applied receipt ID for the individual row being reversed.
plan="$reconciliation_logs/inverse-$event_id.json"
plexenv/bin/python -m dotenv -f .env run --no-override -- \
  plexenv/bin/python scripts/correct_metadata.py inverse --event-id "$event_id" \
  --operator "$USER" --reason 'Approved Season 3 metadata rollback' --output "$plan"
plexenv/bin/python -m dotenv -f .env run --no-override -- \
  plexenv/bin/python scripts/correct_metadata.py apply --plan "$plan" --dry-run
plexenv/bin/python -m dotenv -f .env run --no-override -- \
  plexenv/bin/python scripts/correct_metadata.py apply --plan "$plan"
```

## Validation

`tests/test_metadata_ingestion.py` requires `PLEXINTEL_METADATA_TEST_DSN` pointing
to a deliberately private `/tmp/plexintel-metadata-pg-*` Unix-socket cluster. Each
test creates/drops its own disposable database. It covers actual transactions,
relationship/receipt failure injection, two-connection races, source mismatch,
initial/legacy status, scoped corrections, uncertain commit acknowledgements,
real CLI subprocesses, unchanged history processing, and old/new normalized
replay using the unmodified predictive source signature. Existing predictive
replay/publication and consumer suites remain part of acceptance.
