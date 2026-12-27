# Historical reports and verified viewer labels

Birch development guide. See the [decision record](historical-analytics-adr.md),
[operational definitions](tracearr-watch-statistics.md) and [widget contract](mcp-apps.md).
The tools retain the existing OAuth scope, 17-tool inventory and three resources.
No new backend, scheduled ingestion, database server or historical ledger is needed.

## Request contract

Use `get_watch_statistics` for structured data. Supply those arguments under
`query` for `show_watch_statistics`. Use the latter once for an interactive
request. Keep the last query and presentation for follow-ups and change only
the requested fields. Each call checks the mapped OAuth actor and role again.
Do not send result rows, identities from an external lookup or source keys as
labels. Display one widget if supported. Otherwise present the structured
totals, requested and effective intervals, freshness, missing coverage and any
group limits. Never print a second leaderboard alongside the widget.

A top-viewers report can use this input.

```json
{
  "query": {
    "scope": "server",
    "period": {"last": 7, "unit": "days"},
    "timezone": "America/Chicago",
    "metrics": ["watch_time_ms", "playback_count", "movie_plays", "unique_items"],
    "breakdowns": [
      {"id": "leaders", "dimensions": ["user"], "sort": {"metric": "watch_time_ms"}, "limit": 10}
    ]
  },
  "presentation": {
    "duration_format": "human",
    "sections": [
      {"type": "ranked", "breakdown": "leaders", "metric": "watch_time_ms"},
      {"type": "table", "breakdown": "leaders", "metrics": ["playback_count", "movie_plays", "unique_items"]}
    ]
  }
}
```

Use `bar` with horizontal orientation for a bar leaderboard. Select and sort by
`episode_plays`, `average_engagement` or `engaged_count` for other rankings.
Unknown values follow known values. Ranks compare numeric server values before
display formatting. Unit conversion affects only the presentation, including
hover and keyboard readings. Human and days formats show whole minutes,
`hms` shows whole seconds and `exact` preserves the service value. Use
`decimal_hours` or `minutes` for localized decimals. A section can override
the dashboard format. A group limit affects display only. Check `truncated`,
`group_count` and each row's eligible runtime count before interpreting a rank.

| Admin request | Query choices |
|---|---|
| Show lifetime viewing statistics | `period: {"named":"lifetime"}` |
| One verified viewer's available history | Same period, explicit `scope:"server"` and `viewer:"Example"` |
| Compare 2026 with 2025 | `period: {"calendar":"year","on":"2026-01-01"}` and `compare: {"calendar":"year","on":"2025-01-01"}` |
| Year-to-date watch time by viewer | `{"named":"ytd"}` with the leaders breakdown above |
| Monthly trends since the earliest record | Lifetime, unsorted `month` breakdown, `time_series` |
| Who watched the most movies ever? | Lifetime, filter media types to movie, rank user by `movie_plays` |
| Apple TV and Roku across three years | `{"last":3,"unit":"years"}`, group by `product`. Keep Other and Unknown explicit |
| Two dates including all of May 1–2 in Chicago | `{"start":"2026-05-01T00:00:00-05:00","end":"2026-05-03T00:00:00-05:00"}` |

These are administrator examples. Default scope remains self. Personal reports
are disabled. Never upgrade an individual request after a denial. For explicit
administrator viewer filtering use the unique verified friendly label. No
personal access follows from appearance in a leaderboard.

## Time and coverage

Use IANA zones, UTC by default. Intervals are half open with millisecond
precision. A rolling day is 24 elapsed hours and a rolling week is seven such
days. Months and years shift the local wall clock with last-day clamping.
Calendar days, Monday weeks, months, quarters and years start at local
midnight. Current calendar periods stop at the observation time. Named
`today`, `yesterday`, `mtd`, `qtd` and `ytd` follow those same boundaries.
Repeated local hours retain their offset. Nonexistent boundaries require
explicit offset times. Invalid dates, reversed intervals and future ends fail.

Choose any second period, including overlapping windows. `previous_period`
uses the preceding duration for elapsed and explicit intervals. Rolling
months and years step back from the original anchor. A completed calendar
unit compares the preceding full unit. A partial calendar unit compares
elapsed time capped at the previous end. `year_over_year` shifts bounds back
12 local months. A full leap day compares February 28. Use explicit periods
for alternative leap-day policies or when clamping would collapse a window.
A comparison between two calendar years can differ from year-to-date versus
the same elapsed portion of the previous year. The dashboard compares totals.
Both sets of breakdown rows are available in structured results.

The service retrieves each complete source window independently, even where
two windows overlap. The same chain may qualify twice. Never sum separately
queried months or average their means. The operational measures retain
existing playback, completion, runtime, distinct-count and repeat definitions.
No change to predictor training, SHAP or recommendations follows from these
metrics. Product is a safe allowlist, device is a coarse category and platform
is a different classification.

`requested_period` and `requested_comparison` identify user intent. Report
`start` and `end_exclusive` are the effective source query bounds. Lifetime
omits the source lower bound and returns a null start. It includes all
available recorded qualifying plays for this scope up to the end. The first
and last matching starts after filters describe observations only.
`page_traversal_complete` means every cursor was consumed. The source offers
no atomic snapshot, import completeness certification or ingestion watermark.
`history_complete` stays unknown. No rows means no qualifying records found.
It cannot establish inactivity. Empty buckets are never filled with zero.
`observed_at` is the request anchor and `fetched_at` is the local source
traversal completion time. See open plays, missing item and series IDs and
eligible runtimes for additional coverage.

## Execution and recovery

There is no fixed calendar horizon. Execution capacity remains finite.
The legacy `max_days` field is accepted for old configuration files.
Estimate 16 records per elapsed day across both
intervals before applying filters. Prepare lifetime and estimates above the
smaller of 1,800 rows and 20 pages, or above 14 MiB
at 3,000 bytes per row. This estimate chooses a path. Actual limits always
apply. Dense short intervals can exhaust a direct budget and very large or
slow traversals can exhaust preparation.

| Per backend process | Direct / interactive | Prepared traversal |
|---|---|---|
| Concurrency | Two calls | One job, shared retries for that actor and window |
| Deadline | 12 seconds | 360 seconds |
| History records before filters | 2,000 | 24,000 |
| GETs including retries | 25 | 260 |
| Total bytes | 16 MiB | 72 MiB |
| Page | 100 rows maximum, 4 MiB | Same |
| Structured result | 128 KiB | 128 KiB |
| Completed cache | None | Two entries shared by the process |
| Upstream pacing | Shared minute budget | 400 ms minimum between starts and reserved foreground capacity |

Each call checks the current mapped actor. Each delivered report revalidates
the source. A pending status check makes no Tracearr request. At 90 requests
per minute, the preparation waits when 80 starts are already in the rolling
minute. Ten slots remain available for foreground work. At other settings,
reserve the smaller of ten or a quarter of the configured limit rounded down. A cold prepared query
can consume a separate interactive verification budget. Allow headroom for
other clients. Use one persistent asyncio backend process for reliable
retries. Multiple workers have independent limits and caches. Two-second
read-only statement timeouts protect application lookups. At most five
breakdowns and 5,000 distinct group keys across them per interval precede
the display limits. Results exceeding 128 KiB fail with no partial totals.

The three-second prompt wait overlaps traversal. For longer reads,
`get_watch_statistics` returns the existing `preparing` error and retry text.
The visual tool returns `watch-preparing/1` with the validated query,
presentation and a null report. Supported hosts can retrieve the completed
`watch-dashboard/1` through the same tool. A different job receives `busy`.
Cancellation during the initiating call's initial wait cancels preparation.
Once deferred, preparation is independent of the conversation and bounded
by its deadline. No API for
cancelling detached jobs is exposed. Failure never publishes partial data.
On rate limits wait and retry. On budget errors reduce breakdown cardinality
or ask separately for a smaller period and identify that change. Never
recombine partial reports. Treat an unresolved viewer as a failed filter.

The two-entry, ten-minute process cache holds reduced play fields including
private source keys and titles. It holds no OAuth token or friendly name.
It is scoped by mapped actor, principal fingerprint, auth method, server
scope, origin, server UUID, machine binding, timezone and requested windows.
A repeated call cannot change the owner's scope. The ten-minute clock begins
at completed preparation and does not slide. Until first retrieval, capacity
pressure cannot evict a completed batch. After retrieval, capacity may evict
it sooner. Restart, cancellation or eviction requires a fresh authorized call.
There is no report ID. A poll carries the query and presentation with
`prepared_only:true` and cannot create work. Unknown and expired windows
require a new original request. The cache is disposable and process-local.
Rolling retries preserve the first request's exact bounds within the reuse
period. Fresh reads outside the cache reconcile late records, deletions,
imports and corrected durations through full traversal of that request only.
Each retrieval reapplies current filters, labels and catalog validation.
A source merge can change active-viewer counts after refresh. Suppress a
name on any account disagreement. Restart discards all preparations.
Widget clearing cannot remove reports already retained by a host.
There is no scheduled historical backfill, incremental play synchronization
or recovery cursor to administer.

### Capacity checks

For comparable cold reports, record only aggregate measurements in protected
operator evidence. Track time to completion, serialized result size and
unfiltered play counts across both intervals. At 100 rows per page,
24,000 records can consume 240 history GETs before verification, retries
and page rounding. Each comparison window consumes its own pages. Local
filters and smaller leaderboards cannot reduce the upstream traversal.

Use an authorized, instrumented read on Birch for exact upstream bytes,
GETs and pre-filter counts when growth warrants it. The ordinary completion
log measures the foreground call. A retrieval log omits the detached scan.
Poll counts, post-filter totals and a warm cache hit cannot measure remaining
capacity. Increasing cold latency or totals near the limits warrant review.
Check repeated `budget_exceeded` errors against source volume, duration,
group count and result size. Investigate `busy` as concurrency or cache
pressure and `rate_limited` as request pressure. A smaller output may help
with response size. For a traversal limit, request a clearly identified
shorter interval. Never present partial results as lifetime totals.

### Worker routing

Preparation and retrieval require the same persistent MCP process. Verify
the proxy upstream, worker count and absence of automatic reload before
activation. A restart or replacement discards all jobs and completed
entries. A poll routed to a different worker returns `expired` without
starting work. Reissue the authorized original request. Before enabling
multiple workers, validate routing for both MCP paths, concurrency,
replacement and the total request allowance across processes.

### Host behavior

Automatic checks require standard delivery after a successful MCP Apps
handshake and a negotiated `serverTools` host capability. The
[MCP Apps SDK](https://apps.extensions.modelcontextprotocol.io/api/classes/app.App.html)
uses `callServerTool` with a 125-second timeout inside the overall deadline.
[Open WebUI 0.14.3](https://github.com/open-webui/open-webui/blob/v0.14.3/src/lib/components/chat/Messages/MCPApp.svelte)
asks for approval for each call with a 120-second cap. Its
[app RPC](https://github.com/open-webui/open-webui/blob/v0.14.3/backend/open_webui/routers/tools.py)
requires the signed-in session, valid binding and visible tool, with a
60-second RPC cap. Keep the iframe open. Check now advances the next
check within the same budget. Only confirm a matching query with
`prepared_only=true`. Declining stops checks. The descriptor permits both
model and app visibility and advertises
[OpenAI widget access](https://developers.openai.com/plugins/reference).
These flags cannot establish host support. Checks never overlap. Wait five seconds
for the first two and ten thereafter, up to 40 checks or 390 seconds including
any wait for host approval. A suspended tab checks the deadline on waking. Display
completed check counts only. A repeated pending notification cannot reset
the same active check. Replacement, cancellation, teardown, page exit, a
denial or Stop checking ends the local loop. A failure clears prior private
values. Stopping checks after detachment leaves the bounded backend task
to finish or time out. No cross-caller cancellation endpoint exists.

For legacy output, an absent capability, host refusal or timeout, use the
manual prompt in the widget or its short text fallback. Repeat the original
request without `prepared_only`. Hosts control whether tool calls receive
approval, whether the iframe stays alive and whether a result is also
shown in the conversation. Verify real ChatGPT and OpenWebUI behavior
separately. Simulated Firefox hosts passed automatic completion, replay
suppression, cancellation and manual fallback. Actual ChatGPT and OpenWebUI
acceptance is pending for this release. Record each host's negotiated
capabilities, approval prompts and behavior using the
[live acceptance steps](mcp-apps.md#live-acceptance-and-release).

## Identity operations

Keep `personal_enabled=false` and `reviewed=[]`. A protected optional
`identity_machine_id` setting identifies the verified Plex machine, separate
from Tracearr's bound server UUID. Require `catalog_verified=true`. Omit
the machine setting to run pseudonymously with the existing configuration.
A missing table with resolution explicitly enabled causes a closed failure.

The owner alias 1 is valid only on the bound server with a corroborated
global account and administrator record. Other accounts require the exact
external Plex ID in Tautulli, a current accepted Plex share for the
same machine and a matching Tracearr account. The owner token must
independently confirm its global ID and ownership of the configured
machine. Only retain the synchronized local row as a display reference
when username and friendly label both agree with that exact roster entry.
A digest of the two fields in protected provenance suppresses intervening
changes until the next verified refresh. Emails and names alone cannot create a link. A rename with continuity
of the same local key and stable evidence keeps the relationship. New local
keys, competing claims, removal, reassignment, merges and conflicting global
IDs require quarantine or review. A second server has a distinct namespace.
Unresolved accounts can gain evidence on a later pass. Never infer a local
ID from a Plex ID. An event without a consistent server account cannot be
given a verified name.

The optional tables retain current status and private transition evidence.
A nonblocking session advisory lock protects source discovery through
commit per server. A transaction lock protects the actual relationship
writes. A trigger rejects updates, deletion and truncation of audit history.
The application owner and database administrators remain privileged. Keep
their access and backups private. The migration requires the intended schema
owner, revokes PUBLIC access and uses a restricted search path. The audit records
before and after values only on change. Refresh updates observation and last
successful verification timestamps. Labels expire after 36 hours. Live
directory revalidation, current safe friendly names and uniqueness are
required at request time. Unresolved viewers receive report-local numbers.
No inferred relationship changes login, roles, recommendation ownership or
personal reporting.

### Restricted installation

In a private database operator session, verify a restorable backup and
the target first. Use one transaction with short lock and statement
timeouts. Provision a dedicated NOLOGIN `plexintel_viewer_owner` and
separate `plexintel_viewer_reader` and `plexintel_viewer_writer` LOGIN
roles without memberships, role administration, database creation,
replication, RLS bypass or superuser. Generate private SCRAM credentials
without printing them. Use protected owner-only files named after the
two logins with a `.key` suffix next to the configured Tracearr key.
Use TLS for remote database connections.

Grant the owner CREATE on the target database and REFERENCES(user_id)
on public.users only inside the transaction. SET LOCAL ROLE to that owner
for `001_viewers.sql`, reset the role, revoke both temporary grants and
apply `002_access.sql`. Verify effective permissions including inherited
and PUBLIC access before committing. Never grant membership to the app.
Only the reader can resolve local label references. The writer reads
daily checkpoint fields, maintains links and refresh state and appends
transitions. Verify that neither login can alter audit rows. Retire by
disabling refresh and resolution, disabling the two dedicated logins,
retaining backups and running rollback.sql as the restricted owner.
Retirement preserves data. Do not reapply over a retired schema.

Existing application access to configuration, Plex owner credentials
and actor authorization is separate. A superuser connection can defeat
any table ACL or trigger. Protect that process and its backups accordingly.
A separate future migration should inventory actual runtime SQL, separate
startup DDL from routine operations, test non-owner roles per workload,
verify grants and rollback, then rotate and remove privileged app access.

Preview and manual recovery in the protected application environment
after the ordinary user sync use these commands.

```sh
plexenv/bin/python -B -m scripts.reconcile_viewers
# Apply independently only after reviewing the preview.
plexenv/bin/python -B -m scripts.reconcile_viewers --apply
```

Keep `PLEXINTEL_VIEWER_SYNC_ENABLED` unset or false until a successful
independent refresh, label, authorization and recovery checks.

When explicitly enabled, the existing scheduler launches an independent
task following a successful or already-completed slot. It selects only the
latest successful scheduled daily run completed within 36 hours. It never
starts a pipeline or changes its outcome. The refresh task checks its
checkpoint before fetching directories. Reconciliation reads current
accounts, accepted Plex shares and synchronized labels. It never scans
playback sessions or Tracearr history.

Check the protected operational checkpoint in the application database.

```sql
SELECT run_id, state, attempts, attempted_at, succeeded_at, counts
FROM plexintel_analytics.viewer_refresh;
```

The last success timestamp survives a failed attempt. Success skips that
run on subsequent ticks. Interrupted or failed attempts wait 15 minutes
before another eligible tick, at most three attempts per run. A missing
configuration, migration or unavailable database can fail before a
checkpoint exists. Inspect the sanitized service log. Fix the cause, run
the preview and use the authorized manual apply command to retry. A busy
manual operation exits 75. Do not relaunch predictive processing for this.

The PlexIntel operator monitors the last successful checkpoint, age,
unresolved counts and authorization changes. Check that the owner
account credential remains valid and ordinary user synchronization ran.
A failed daily sync cannot renew verification. Investigate before the
36-hour limit and preview independently after correcting any issue.

After a failed refresh, the last committed links remain subject to all
current directory checks and the original 36-hour verification window.
Expired or conflicting links receive report-local pseudonyms. An explicit
unresolved viewer filter fails without returning a broader report. An
unavailable required directory or missing enabled schema fails the affected
request. Correct the cause before retrying.

Process one complete verified directory, never a partial export.
Back up private tables before changes. On a disputed link, disable resolution,
inspect private transition evidence and obtain independent corroboration.
There is no automatic reapproval of changed links. Recovery or reapproval
requires a reviewed operator change with audit preservation.

## Release and recovery

1. Review the diff, private coverage, identity refresh ownership and resource
   budgets. Obtain publication approval. Publish to GitHub main, then freshly
   verify the commit, tree, runtime hashes and reproducible HTML.
2. Obtain separate production and identity migration approval. Verify health,
   scheduler identity and idle state. Preserve prior runtime files, protected
   configuration, revision, checksums and any existing identity tables.
3. Stage the exact approved files and retain the private HTTPS origin and
   existing certificate validation. If authorized, apply the optional migration
   first and run the preview and reconciliation before exposing labels.
   Keep personal access off. Do not alter jobs or scheduling.
4. Use the [guarded restart](pipeline-log-recovery.md). Check health, both
   MCP paths, OAuth challenges and role denials, tool and resource discovery,
   checksums, small reports, long retry, identities, posters, recommendation
   order, old history and unchanged scheduler state. Complete real host tests.
5. On a critical failure restore the prior files and configuration, remove
   only newly introduced runtime modules, and repeat the guarded restart and
   checks. Stop reconciliation and wait for any current refresh to finish. With resolution disabled, use
   `psql -X -v ON_ERROR_STOP=1 -1 -f api/db/migrations/optional/historical/rollback.sql`
   once to retire the optional tables without dropping evidence. Check first
   for conflicting retired names. To recover, restore viewer_link, viewer_change and viewer_refresh from their retired names in one
   transaction before re-enabling resolution and refresh evidence. If tables
   predated the rollout, restore the approved backup instead. No history
   replica, model or prediction rollback is involved.
