# Pipeline log retention and interrupted workers

Manual run 327 was interrupted by a backend deployment on November 9, 2026 at
07:33:21 Central. The worker is part of the backend service's systemd control
group. Its last heartbeat was one second earlier; training preparation had begun,
and no new production publication occurred. Durable item checkpoints remain
available to the existing manual resume path. No pipeline is automatically resumed
by this observability fix.

Worker stdout/stderr previously lived in anonymous temporary files and were only
copied to the combined log on worker exit. A backend termination lost those files
and left the run recorded as started. Structured stage events retained counts,
but did not retain the per-item title output.

Workers now write to mode-0600 files named `logs/pipeline-run-RUNID-*.stdout.log`
and `*.stderr.log`. The parent reads bounded tails with `os.pread`, preserving the
child's write offset, and updates the original worker row while execution runs.
Credential values are redacted from UI tails. Complete files survive a backend
termination; their exact paths appear in `logs/pipeline.log` at worker launch.
They follow the existing local pipeline-log retention policy and are Git-ignored.

The pipeline page shows up to 200 distinct successfully inferred media titles per
run, with the complete total. This comes from exact UUID-correlated request and
item checkpoints, including interrupted runs whose original worker log was lost.
Reused vectors, watch IDs, owners, prompts and vectors are excluded. These counts
describe completed inference, not proof that a run published its staged results.
New media-text output also includes catalog title/show names.

Status reconciliation marks a run failed only when its heartbeat is older than
30 seconds, its registered worker no longer exists, and the shared execution lock
is free (a controller may still be finalizing after its child exits). Live workers and independent
discovery jobs are preserved. A conditional update protects concurrent heartbeats.
Completed stages remain intact; active/unreached stages become failed/skipped.
The reconciliation timestamp is explicitly not presented as a known worker-exit
time. Production-run checkpoints and their resumability are unchanged.

On Acorn, use the guarded deployment command, which holds the shared execution lock
through the existing service restart and refuses active pipeline/labeling jobs:

```bash
cd /opt/plexintel
plexenv/bin/python scripts/restart_backend_safely.py --check-only
plexenv/bin/python scripts/restart_backend_safely.py --restart
```

Continue the normal deployed-code receipt verification after restarting. This
guard changes neither systemd settings nor pipeline scheduling. Inspect live
output from an existing run without starting another one:

```bash
tail -f logs/pipeline-run-RUNID-*.stdout.log
```

Actual run 327 predates retained files; its completed titles are recovered from
durable checkpoints on the pipeline page. Resuming through the existing manual
Run pipeline action reuses completed stages and proceeds through the existing
training, scoring, quality and publication gates.

## Grouped playback recovery

A daily collector may replace a grouped ID when Tautulli resumes a chain.
Confirm against both complete grouped and ungrouped history with activity
excluded. Compare explicit member sets, viewer and media keys, summed seconds,
playhead, timestamps, links and vector coverage. A bounded discovery response
cannot prove supersession or supply a replacement duration. Leave uncertain
timestamps unknown. See [the collector contract](watch-history-playback.md#resume-groups-and-recovery).

1. Before a coordinated historical correction, hold the shared pipeline lock,
   verify the scheduled slot, active processes and run records, quiesce readers
   and independent writers, then take the predictive writer and session-ingest
   advisory locks. Keep existing schedule settings. Do not launch a separate
   lock-taking wrapper inside its own lock.
2. Preserve a private full database dump, role/grant inventory, active model
   file and configuration, pending results and a separate pre-repair predictor
   backup. Hash and test the dump in a clean matching PostgreSQL cluster with
   the same extensions. Compare ordered table fingerprints, membership and
   vector lineage. Run the predictor verifier with the isolated model file.
   Never let a test restore follow a live model path.
3. Rehearse the precise write set, rollback and replay. Refresh the entire
   source and verify preimages again under the execution guards. Commit the
   validated history, membership and corresponding vector retirements together.
   Never remove raw sessions or rely on a cascading membership delete.
4. Pass the file lock to the normal manual pipeline controller. Release the
   maintenance writer lock before its child acquires that lock. Keep consumers
   isolated until source parity, incumbent replacement, stage status, model,
   feature, recommendation and SHAP checks pass. Record the run ID. Review
   statistical warnings independently of source integrity. Check normal
   scheduled operation and API/MCP health on release.
5. If interrupted, verify the actual commit outcome first. An uncommitted
   transaction rolls back. For a committed replacement inspect the owner-only
   archive and recompute its filename digest. Its `before` entries are triples
   of grouped row, optional vector row and prior segment link keys. In a
   disposable restore, decode the first two with `jsonb_populate_record` against
   the respective table types. Compare keys, lineage and all prior references
   before any approved inverse. Restore parents before links. Preserve later
   independent activity and isolate any conflict for review.
6. For coordinated rollback, restore the verified full preimage and matching
   checksum-addressed model to a fresh protected target. Reconcile intervening
   activity, restore grants and verify all fingerprints and application checks
   before controlled cutover. The ordinary rolling predictor archive excludes
   source history and pending results and may already reflect a retirement.
   Never use it alone to undo source changes. For a committed publication with
   incomplete verification, run read-only verification first. Do not refit
   automatically or change acceptance policies.
