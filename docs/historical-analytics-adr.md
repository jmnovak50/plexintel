# Historical reporting and viewer resolution

Decision for Birch development, 2026-12-26. This supersedes the 31-day presentation
policy in [the original assessment](tracearr-analytics-assessment.md). Deployment
and activation require separate approvals.

## Evidence and choices

The starting revision is da74bae with 17 tools, three resources and a clean tree.
The isolated baseline passed 256 targeted tests and 71 subtests. The published
widget suite had 55 passes. The existing service uses the bound Plex server on
Tracearr 3.4.0, v2 public GETs and verified transport. The last approved receipt
uses the private origin, catalog verification, no personal reports, no mappings,
100 rows per page and 90 requests per minute. The final review included a
read-only check of Acorn routing. PlexIntel uses PostgreSQL 18.7. TimescaleDB is not installed
in this application database. Tracearr storage is outside this design.

* Retain the integer primary key in users and the existing login, Tautulli sync,
  scheduler and prediction joins. The username-based import discards external
  IDs. One new column cannot represent several servers, removed accounts, merges
  or disputed links. Use an optional, audited relationship table keyed by
  server and account. Reconcile separately after ordinary user synchronization.
  A failed identity refresh must never fail a predictive run.
* Tracearr public v2 filters segment starts before it groups qualifying resume
  chains. A wider query can have an earlier start, different qualifying status,
  duration and client. Neither a chain mirror clipped to a date nor sums of
  independent slices preserve these facts. Tautulli history and ungrouped
  sessions have other keys, collection spans and definitions. Native top media
  counts a different duration, v1 activity has preset populations, and user
  rollups cross servers. No measured native endpoint replaces the existing
  metric contract. A continuous aggregate cannot reconstruct missing segments.
* Fetch each exact interval with every cursor, independently for comparisons.
  Omit the lower bound for lifetime. Count distinct entities, repeats and
  eligible means across the selected population before ranking. Reuse the
  operational reducers. Never send these measurements to prediction code.
* Birch probes found a single 100-row page took about 40 ms at 30 days,
  150 ms at 365 days and 390 ms at lifetime. A synchronous unrestricted loop
  would exceed the existing interactive budgets. Use bounded foreground reads
  and one asynchronous preparation per backend process with short-lived,
  bounded memory for exact window results. Recheck authorization, directory,
  catalog and server binding on retrieval. Show the actual observation time.
  Discard failed, stale or interrupted work. An operator can restart from an
  empty cache without a migration or a historical ingestion job. There is no
  background tracking of every viewer, persistent play replica, periodic full
  sweep or additional service. Reconsider a durable ledger only if the source
  exposes stable segments, correction and deletion semantics.
* Prior validation of a fixed 72-hour interval changed by one qualifying play
  on reread. Cursor exhaustion only establishes execution completeness.
  Earliest visible dates, freshness and catalog coverage cannot establish
  historical import completeness. Missing observations convey no proof of
  inactivity. See [the operating guide](tracearr-watch-statistics.md).

## Final review amendment

The latency jump was dominated by entering the preparation path and sleeping
one second before each additional background GET. The threshold depends on
estimated raw work across both intervals. At 100 rows per page a single
90-day interval estimates 1,440 rows, below the 1,800-row cutoff. A 365-day
interval estimates 5,840. Lifetime always requires preparation. The
three-second foreground wait overlaps the work. Retain the resource
budgets, but pace starts through a shared monotonic rolling window. At the
current 90 per minute setting, background admission requires fewer than
80 prior starts in the last minute and a minimum 400 ms gap. Every retry
uses a slot. Direct requests may use the reserved capacity up to the same
90 ceiling. This limits bursts without adding an entire second after the
upstream has already spent time processing the page. Keep the upstream
429 handling, bounded retries and deadline. Separate processes cannot
coordinate this local limit.

Calendar periods have no fixed age limit. Execution remains bounded. One
preparation shares 24,000 history records, 260 GETs including retries,
360 seconds and 72 MiB of upstream responses across both intervals. The
structured result must fit in 128 KiB. One process admits two foreground
calls, one preparation and two completed cache entries. A full lifetime
report can eventually exceed these budgets. Track growth in unfiltered
plays, cold completion time, response sizes and budget failures using the
[capacity checks](historical-analytics.md#capacity-checks). Keep the
limits and exact source traversal. Do not replicate history or sum slices.

A prepared batch is server-scope data bound to a verified local actor and
server. Only identical source windows coalesce. Labels and downstream filters
are evaluated for each authorized result. The ten-minute clock begins after
successful completion. An unclaimed batch is protected from eviction during
that window while the worker lives. Reject further work if both slots are
reserved. A claimed batch can later be evicted for capacity. Access never
extends the deadline. Retain no public identifier or bearer token. Cancel
work at shutdown and purge local rows. A process crash loses the batch.

The inspected Acorn service had one Uvicorn process and one listener. The
inspected NPM route had one explicit upstream. Keep this topology for the
release. A second worker or process replacement has no prepared state.
A status-only call must report expiration there without launching a new
traversal. If scaling becomes necessary, first route MCP traffic to one
persistent server process and allot its quota explicitly. Revisit shared
storage only under separate architectural review. Verify routing and
restart recovery before activating any multi-worker deployment.

Return a successful preparation envelope for the visual tool. A tool error
alone cannot reliably mount a widget. Use the existing SDK and the same
authorized visual tool for retrieval. The app gets no backend URL, secret,
raw source records or general query executor. Show status without estimating
percent complete. The supported data-only tool retains its existing explicit
manual retry error. Do not add a public polling path or tool.
Cancellation during the initiating wait cancels the job. Once it detaches,
Stop checking ends widget polling while preparation can continue until
completion, timeout or backend shutdown. Firefox fixtures demonstrated
automatic retrieval with negotiated tools and manual fallback without
them. Live ChatGPT and OpenWebUI behavior remains unverified for this release.

Use the successful daily sync as a trigger for a separately gated maintenance
task, outside the predictive pipeline. Database checkpoints suppress duplicate
refreshes and bound retry attempts. The independent playback timer is not
installed on the inspected Acorn host. It is not a reliable trigger here.
Corroborate new accounts through the owned Plex machine and accepted
sharing directory, active Tautulli account and Tracearr server account.
The synchronized local row supplies a label only after independent ID
agreement. Playback membership backfill is unnecessary. The owner alias
requires separate global ID verification. An independently verified
server account grants no personal or authentication rights.
The PlexIntel operator owns membership freshness checks and recovery.
After a failed refresh, retry on eligible ticks at least 15 minutes apart,
up to three attempts per run. Then inspect the checkpoint, correct the
cause and preview an authorized manual retry. Verified labels expire after
36 hours and require current directory and server-account agreement on
each delivery. Missing or conflicting evidence yields a report-local
pseudonym. A specific unresolved viewer filter fails closed. Never widen
the query or change an account's permissions to recover a report.
See the [operating guide](historical-analytics.md) for activation, recovery
and host acceptance criteria. This amendment does not authorize activation.
