# Phase D review · Verified personal watch statistics

Birch development, 30 December 2026. Personal reporting and enrollment remain
off in production. No operational change is part of this review. See the
[separate Authentik findings and proposed changes](personal-authentik-review.md),
[ownership foundation](personal-ownership.md), [enrollment](verified-enrollment.md)
and [administrator reporting](historical-analytics.md).

## Authorization and revocation

Both MCP tools call the same statistics service. It admits at most two direct
requests per process and uses the existing 12-second reporting deadline.
Every personal request starts from the current validated bearer.

1. Verify the signature and registered claims at MCP ingress. Retain only
   the existing immutable principal and evidence of a single validated
   audience in the request context. Check the exact Phase C issuer, opaque
   case-sensitive subject, sole MCP resource audience, pinned authorized
   client, positive signed end-user classification, expiry, configured
   scopes and `plexintel.read`. Static credentials, forwarded headers,
   delegated and service identities cannot qualify. A valid JWT without
   a mapped email may reach the watch tools. Only self can proceed without
   a mapped administrator. The REST claims contract is unchanged.
2. Read the exact issuer and subject binding with a dedicated login. Match
   the client, server and machine against the Phase C pins. Require one
   active ownership row and a corresponding audit revision. A revoked
   predecessor does not invalidate an independently verified replacement.
   Require the original local user, current name proof, one audited viewer,
   successful refresh and verification within 36 hours. Deleted local IDs
   remain revoked even after recreation. Names only veto conflicts.
3. With the protected owner credential, fetch the current Plex account,
   owned resources and accepted shares for the exact machine. Match the
   numeric account ID. Only the pinned, independently confirmed owner
   can use external alias 1, with the matching global Plex ID.
4. Verify Tracearr capabilities and bound live server. Check the complete
   directory including removed accounts, then the specific identity endpoint.
   Compare identity, server account, external and global identifiers and
   the Plex name digest against the database proof. Ambiguous or removed
   accounts fail. No stored personal Plex token or browser credential is used.
5. Fetch each exact window through the existing direct cursor reader, sending
   the server UUID and verified identity UUID. Validate every row before
   applying any filter, including the server, identity and server-user pair,
   time bounds, uniqueness and order. Use the existing grouping, coverage,
   runtime matching, comparison and ranking code. Only validated catalog
   matches contribute to engagement. User breakdowns say `Self`.
6. After aggregation and size validation repeat the Plex and Tracearr checks
   with no saved authorization result. Close the provider, read a new database
   snapshot and compare binding ID, revision, local ID, live evidence and viewer
   audit change ID. Recheck feature configuration and current principal
   eligibility including expiration. Discard the whole report on failure.

Keep the second live check. A share can be removed during pagination while the
local binding and daily viewer reconciliation remain unchanged. The synthetic
mid-report removal test fails closed because of that second check. There is
no distributed transaction across Plex, Tracearr, PostgreSQL and the client.
Revocation after the final observation, source replication delays and already
delivered data remain outside this guarantee. A locally verified access JWT
can outlive issuer revocation until expiry. For urgent denial suspend or
revoke the binding as well as revoking the grant.

## MCP contract and dashboard

`get_watch_statistics` takes the query directly. `show_watch_statistics`
takes the same object under `query` plus optional presentation. A self query
can be as small as the following.

```json
{"scope":"self","period":{"last":7,"unit":"days"},"metrics":["watch_time_ms","playback_count"]}
```

The default is self. Neither caller can choose a personal subject. User,
viewer and arbitrary account selectors are rejected. An administrator asking
for self follows this same route. Explicit server and verified viewer reports
keep their existing administrator checks. The old manually reviewed local
mapping no longer grants self access even if the legacy switch is on.

Success uses `watch-statistics/1` with `scope=self`, `strategy=direct`, no
named subject or viewer, exact observed windows and coverage. The visual
envelope is `watch-dashboard/1`. It validates the same report against the
query and presentation. The packaged widget labels personal, server-wide
and selected-viewer results. It shares charts and responsive layout, checks
scope, direct strategy, measurement fields and selectors, and clears private
content on replacement, failure, cancellation and teardown. Server preparation
cannot supply a personal result. Self never checks the prepared cache, creates
a report handle or starts background work. Each follow-up requires a fresh
authorized call. The client host must isolate conversations and tool output.
A widget cannot authenticate an embedding host or recall a previously shared
transcript.

Failures return MCP errors without totals or structured reports.

| Condition | User action |
| --- | --- |
| Missing or invalid bearer, or `oauth_required` | Reconnect with individual OAuth. The server sends the authentication challenge. Persistent missing classification requires issuer review. |
| `personal_disabled` | Personal access is off. Do not escalate to server scope. |
| `enrollment_required` | Only a classified eligible subject with no ownership record receives the fixed HTTPS link `https://plexintel.kabolly.com/api/enrollment`. Verify once through the Phase C flow and retry. No identifier or secret is in the URL. |
| `ownership_inactive` | A suspended or revoked link needs administrator review. Self-service cannot transfer or restore it. |
| `identity_unresolved`, `forbidden` or configuration failure | Stop. Check the caller's eligibility, server reconciliation and configuration without disclosing another viewer. |
| Upstream unavailable, busy or rate limited | Retry later. No stale grant or partial data is returned. |
| `budget_exceeded` | Request a smaller interval or fewer breakdowns. Do not combine separate calls to evade limits. |

## Database boundary and operator requirements

No startup migration. Under separate approval only, verify existing Phase B,
Phase C, pgcrypto, viewer migrations, operator backup and rollback. Provision
a fresh `plexintel_self_reader` LOGIN NOINHERIT with private SCRAM credentials,
no elevated attributes, memberships, object ownership or unrelated grants.
Run [003_reporting.sql](../api/db/migrations/optional/ownership/003_reporting.sql)
in one operator transaction. Check effective privileges, including PUBLIC,
default grants and unrelated security-definer functions before commit.

The isolated NOLOGIN owner owns the fixed-search-path, stable, security-definer
function `plexintel_ownership.resolve_self(text,text,text,uuid,text)`. The
reader receives schema usage, execute on this function and SELECT on eight
library columns for validated engagement. It has no direct ownership, key,
viewer, user or audit access, enrollment execution or recovery privileges.
No new table or scheduled process is required. Roll back by disabling the
flag, draining requests and running [rollback_reporting.sql](../api/db/migrations/optional/ownership/rollback_reporting.sql)
in one transaction before the Phase C and B rollback procedures. Disable
the reader login separately. The rollback preserves ownership and audit rows.

The private Tracearr file must retain `personal_enabled=false` and an exact
machine, server and verified catalog. `verified_self_enabled` is independently
false by default. A separate `PLEXINTEL_SELF_REPORT_CONFIG` file must be
absolute, private to the process owner, and contain only these fields.

| Fields | Meaning |
| --- | --- |
| `client_id`, `server`, `machine`, `owner_id` | Exact provider client, Tracearr UUID, Plex machine and stable numeric owner ID |
| `owner_token` | Sensitive credential for live Plex directory checks |
| `db_host`, `db_name`, `db_password`, `db_ca` | Dedicated reader login on port 5432, absolute trusted CA path and TLS verify-full |

The report reader does not load the enrollment verification key, OAuth secret
or enrollment database password. A trusted application must supply the signed
principal to the SQL function. A compromised reader could probe exact keys
and read catalog columns. Database ACLs do not authenticate OAuth.

The general MCP authenticator still performs the legacy email lookup for
mapped tools through `api/db/users.py`. The self decision ignores its result,
including admin status. This lookup can still fail before dispatch. The
application's general connection also supports broader operations and startup
DDL. A privileged login or code execution in the shared process could bypass
logical boundaries, read other credentials or use upstream tokens directly.
No live application ACLs were inspected in this disposable-only exercise.
Inventory runtime grants and inherited roles, isolate startup DDL, remove
superuser and ownership rights from routine logins, and review process
credential separation before live use. A separate login limits the reporting
code path, without containing a fully compromised application.

## Performance and failure behavior

Birch synthetic measurements used a signed RSA JWT, an in-memory verification
key, stubbed legacy mapping, PostgreSQL 18 over a private socket, real XML/JSON
parsing and synthetic HTTP transports. The directory fit on one page. Values
are medians of three runs per case. Authorization measures token validation,
two binding queries and two directory checks. Report times include aggregation,
engagement lookup and final checks. These are local samples, not a live SLA.

| Workload | Authorization | Total | Plex calls | Tracearr calls |
| --- | ---: | ---: | ---: | ---: |
| Direct service, 25 plays | 22.74 ms | 33.14 ms | 6 | 9 |
| Direct service, two 500-play windows | 23.56 ms | 162.23 ms | 6 | 18 |
| JSON-RPC get, 25 plays | 488.8 ms | 524.6 ms | 6 | 9 |
| JSON-RPC show, 25 plays | 490.2 ms | 525.8 ms | 6 | 9 |
| JSON-RPC get, two 500-play windows | 488.5 ms | 824.3 ms | 6 | 18 |
| JSON-RPC show, two 500-play windows | 488.2 ms | 833.1 ms | 6 | 18 |

The JSON-RPC cases added 50 ms per Plex response and 20 ms per Tracearr
response. Cold key discovery, real network, TLS and host rendering were
excluded. Each success uses two read snapshots plus one catalog query if
engagement requires it. A stalled history response hit the default deadline
in 12.07 seconds and a subsequent report succeeded. Simultaneous requests for
two users kept separate results. A third request received busy. Plex timeout
and Tracearr connection loss denied repeat requests even after a success.
Synchronous requests abandoned on deadline can finish in worker threads.

The existing direct ceilings remain 25 Tracearr calls, 16 MiB total, 4 MiB
per response, 2,000 plays across all windows, 128 KiB output and the configured
worker minute budget. The two checks consume eight Tracearr calls with a
one-page directory. At 100 rows per page, at most 17 history pages fit without
retries. A 2,000-play fixture hit call 25 during final verification and returned
no report. More directory pages or retries reduce this capacity further.
Keep both checks and avoid membership caching.

## Change inventory

* `api/services/personal_identity.py` extracts common pins and evidence from
  `enrollment.py`. `verified_self.py` owns report authorization and reader access.
* `api/services/mcp_auth.py`, `mcp_server.py`, `mcp_dashboard.py`,
  `watch_analytics.py` and `tracearr_client.py` implement authentication,
  discovery, shared report execution and identity confirmation.
* The two optional SQL files linked above install and retire reader access.
* `frontend/mcp-apps/watch_statistics.ts`, `watch_preparation.ts` and packaged
  `api/resources/watch_statistics.html` update the dashboard.
* `tests/test_verified_self.py`, `tests/test_watch_analytics.py` and
  `frontend/tests/mcpApps.test.mjs` exercise personal isolation, credentials,
  database, lifecycle, budgets and presentation. The pre-existing synthetic
  reviewed-self test now requires denial. Its server and named administrator
  cases remain positive.
* This review, the separate issuer review and cross-links in the enrollment
  and MCP Apps documentation describe the development boundary.

## Phase E acceptance gates

The synthetic implementation is ready for review. Live acceptance remains
blocked pending a separate decision on each of these items.

1. Approve an isolated issuer test for the interactive-grant contract in
   [the Authentik review](personal-authentik-review.md). Demonstrate that
   every grant path without valid admission fails closed. Test session loss,
   refresh and rotation, deactivation, entitlement removal, revocation and
   attempted reuse. Record the approved JWT revocation window.
2. Review Authentik administrator duties separately. Confirm that application
   users cannot change their own authorization context. Review the existing
   identity source, account recovery and administrative impersonation controls.
3. Verify actual worker count and routing. Phase C's process-local
   enrollment transaction must return to its initiating worker. Review
   aggregate rate limits, credential isolation, backups, database role
   grants and the rollback exercise. Confirm the Phase C route is reachable
   before exposing the enrollment link. Approve a limited test environment,
   accounts and migration scope separately.
4. Test each host with two separate individuals and one administrator,
   including the same query, a fresh session, an account switch, a revoked
   link and a share removed mid-request. Require exact data parity between
   tools, no cross-user display, no server fallback, no authorization cache,
   reasonable latency under real upstream budgets and no secrets in logs.
   Confirm direct-query denials and administrator reports. Verify the
   existing REST defect remains isolated.
5. Keep production disabled pending review of those results. This phase
   does not authorize a rollout, live enrollment, grant retirement or a
   database or identity-provider change.

## Verification record

All identities and media were synthetic. The offline launcher denied
non-fixture database connections and network access. Each database run
used an isolated PostgreSQL 18 cluster with TCP disabled. The first full run
was terminated before completion. Its private cluster was stopped, and
the complete run below used a fresh cluster. All test clusters were stopped.

| Run | Result |
| --- | --- |
| Phase C reference | 2,424 collected, 2,423 passed, one failure |
| Phase D complete | 2,453 collected, 2,452 passed, one failure, 157 additional subtests passed, one unrelated FastAPI deprecation warning |
| Final focused tests | 364 passed, 39 additional subtests passed |
| Packaged Firefox suite | 35 passed, including three new personal tests |
| Additional Firefox checks | Three synthetic MCP JSON-RPC result cases rendered through the official AppBridge at 950, 375 and 320 pixels with intercepted requests |
| Static checks | TypeScript strict compilation, packaged artifact verification and Git diff whitespace check passed |

JUnit comparison by class and test name found all 2,424 Phase C IDs present,
2,423 unchanged passes, one unchanged failure and 29 new passes in
`tests/test_verified_self.py`. The only failure was
`tests/test_metadata_ingestion.py::test_actual_importer_subprocess_history_and_dry_run`
with `metadata_collection_incomplete`. A separate scratch run with the
Phase C fixture correction (durable watch-session schema and source
reference ID) passed. That correction was excluded from the counts above
and the workspace metadata fixture was left unchanged.

The negative tests include missing, suspended, revoked, deleted and
recreated accounts, bad viewer state, owner ambiguity, same-email subjects,
outages, history contamination, attempted overrides and changes during
execution. Signed JSON-RPC tests covered both tools, the authentication
challenge, unmapped emails, canonical enrollment discovery and denied
non-self access. The existing administrator, browser enrollment and REST
regressions ran with the focused suite.
