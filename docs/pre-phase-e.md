# Personal analytics decision before Phase E

Birch · 30 December 2026 · Development changes and read-only observations

**No-go for live acceptance.** Keep personal reporting and enrollment disabled.
The supported evidence examined in Authentik 2026.11.1 does not establish
durable human authorization after loss of the issuer session. Recommend
session-backed refresh with bounded interactive reconnection for isolated
acceptance. The production application also has database superuser access.
The historical report fix fits one 2,000-play window under specific conditions.

This decision supersedes the proposed scope experiment in the
[Phase D issuer assessment](personal-authentik-review.md) and updates the
[Phase D budget measurements](verified-personal-reports.md). No live issuance,
enrollment, user playback queries, service changes or privilege changes were made.

## 1. Refresh contract

Use the existing confidential registration. A refresh request does not need a
cookie or an open browser. **The server-side session and its original login
event must still be available, valid and consistent.** When either fails, withhold
the signed marker even if OAuth refresh succeeds. A client that needs uninterrupted
personal access after session deletion is unsupported under this decision.

### Evidence and alternatives

Read-only inspection covered Birch's installed `ghcr.io/goauthentik/server:2026.11.1`,
the provider configuration and aggregate metadata. The three currently unexpired,
unrevoked families had zero session references and zero actor references. Do not
grandfather any of them. Paths below are relative to Authentik's
`providers/oauth2` unless qualified.

| Evidence in the installed build | Security consequence |
|---|---|
| `token/base.py:74–98`, `token/authorization_code.py:20–57`, `views/authorize.py:281–302,389–437,497–507` | The provider restricts grant types and authenticates the confidential client. Codes bind provider, effective user, session and login time with a time fallback. PKCE is checked when present and plain is possible. Code-only admission still needs proof of the real user, login, client, challenge and absence of impersonation. |
| `views/token.py:124–279,318`, `token/refresh_token.py` | Offline code exchange creates a family. Device flow can also create one. Refresh checks provider, active user, expiry, revocation and scope expansion. The rotation path locks the family and carries forward user, scopes, authentication time, family and nullable session. It does not repeat application authorization. A subset request does not strip the original grant's scopes in the issuance path inspected. |
| `models.py:781–795,955–989`, `authentik/events/signals.py:63–74`, `id_token.py:94–149,174–182`, `views/userinfo.py:68–86` | Deleting the session clears the reference. Login evidence comes from session storage. Claims are computed again for the new token. A saved internal ID-token snapshot and the previous nonce do not supply a supported, validated admission record to the scope mapping. |
| `authentik/core/models.py` user UID, `id_token.py` subject resolution and authorized party | Hashed subject depends on the internal user key and installation identity. Profile edits do not change it. Pin exact issuer, case-sensitive subject, sole audience and authorized client. A new account, changed issuer, installation identity or client requires review and fresh verification. Never transfer by email, login name or token UID. |
| `signals.py:89–132`, `views/token_revoke.py`, `token/refresh_token.py` | Ordinary deactivation cleans up grants and refresh independently checks active status. Cleanup can be inhibited. Logout can leave offline grants. Revoking a refresh token through the endpoint deletes its family. Revoking an access token alone leaves refresh possible. |

The [provider](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/),
[scope mappings](https://docs.goauthentik.io/add-secure-apps/providers/property-mappings/)
and [expression policies](https://docs.goauthentik.io/customize/policies/types/expression/)
support grant restrictions, checks at authorization and claim generation.
I found no supported hook that both seals original human admission at final code
issuance and exposes it with verified ancestry on every successor.

* A protected `plexintel.self.v1` could convey admission only if every path,
  including ambient SSO, reused consent, empty scopes and the final code
  write, enforced the same gate. Empty scope can select all mapped scopes.
  Persistence of a requested scope through rotation proves no such gate.
  Do not add or trust this scope.
* Family UUID, active human account, profile data, last login, absence of an
  actor, grant form fields and a refresh record are individually insufficient.
  Do not query private token snapshots by bearer or infer proof from headers.
* Revisit offline support only with immutable issuer metadata binding original
  approved login, source, time, non-delegation, policy version, original grant,
  provider, client and subject. Validate it and carry it forward atomically
  under the family lock. Still recheck current entitlement and revocation.

### Exact proposed changes, all subject to separate approval

1. Snapshot the provider, redirects, mappings, grants, policy bindings and flow
   assignment privately. Verify both clients and any other grant consumers.
   Keep issuer `https://auth.kabolly.com/application/o/plexintel-chatgpt/`,
   sole audience/resource `https://plexintel.kabolly.com/mcp`, `plexintel.read`,
   current confidential client ID, signing key, hashed subject, claims and consent.
   Keep both strict callbacks. For enrollment add only the strict
   `https://plexintel.kabolly.com/api/enrollment/callback` with code,
   `form_post`, S256 and read scope. Enrollment needs no offline grant.
2. Restrict grants to `authorization_code` and `refresh_token`. Disable implicit,
   hybrid, password, client credentials and device code. Leave exchange off.
   Require S256 and a registered callback for every code, with a mandatory
   PlexIntel-only flow check covering final issuance. The current flow is shared
   by three providers. Leave it intact. Preserve the two positive application
   groups in ANY mode. An extra positive ANY binding would admit another path.
   Deny errors, user switching and impersonation. Prove enforcement on an
   isolated issuer before applying it elsewhere.
3. With issuance quiesced, invalidate all earlier codes, device challenges,
   access and refresh families for this provider. Drain signed tokens for
   their remaining lifetime (currently 300 seconds) and require interactive
   authorization. Prevent overlapping issuance under different policies.
4. Replace only the dedicated read mapping with the
   [Phase C expression](authentik-enrollment.mapping) after testing it in the
   actual evaluator. Require the exact provider and grant context, active
   internal/external user, no actor, matching current unexpired session,
   matching original login user and time, enabled Google source, no switch or
   impersonation, family on refresh and current application membership.
   Verify the intended two group IDs at release and monitor drift. The
   expression checks binding shape and membership, not immutable group IDs.
   Emit `plexintel_principal_type=end_user` and the validated grant only on
   success. Ensure no other mapping can emit or overwrite those claims.
5. Retain application signature, scope, client, principal and ownership checks.
   The current parser rejects conflicting grants but permits the signed marker
   without a grant field. Before a pilot require an explicit allowed
   `grant_type` alongside the marker on personal and enrollment paths and
   update the test tokens. No live policy or authentication code was changed.
   Keep the 300-second access lifetime. The observed refresh lifetime is
   30 days with a one-hour rotation threshold and family revocation on reuse
   disabled. Rotation is conditional. Review reuse protection and concurrent
   retry grace separately against [RFC 9700 §4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14).

**Revocation.** Remove entitlement and revoke all affected families together.
Group removal alone prevented new markers in the probe, but re-adding membership
restored them while the session survived. Terminate relevant sessions, verify
grant removal and require new admission after recovery. Suspend or revoke local
ownership for urgent denial. A locally checked JWT can remain usable for up to
300 seconds after issuer changes. Final report checks cannot recall a delivered
response or detect every issuer change within that interval.

**Rollback.** Disable personal access and enrollment first, drain requests,
stop pilot issuance, revoke pilot grants, restore the snapshot including
provider grants, flow, redirects, bindings and mapping, then drain signed JWTs.
Confirm ordinary MCP and administrator behavior. Revoked grants require reconnect.
No new provider, identity service or durable application token store is proposed.

### Client acceptance boundary

Use per-user OAuth for both clients. A shared confidential registration
identifies the registration only. Host-specific restrictions require separate
registrations. Neither a shared bearer nor an email header may qualify.

* [ChatGPT authentication](https://developers.openai.com/plugins/build/auth)
  uses tool security metadata and the MCP challenge. Exercise the existing
  `oauth_required` and `_meta["mcp/www_authenticate"]` path with a valid
  but unclassified JWT. Confirm that a fresh interactive grant is offered.
* [OpenWebUI v0.14.3 OAuth manager](https://github.com/open-webui/open-webui/blob/v0.14.3/backend/open_webui/utils/oauth.py#L1141-L1171)
  may refresh when five minutes or less remain. A five-minute token may
  therefore refresh immediately. Installed host version, settings, token
  replacement and challenge handling remain unverified. No host settings changed.

Proposed limit per user-initiated request is one interactive challenge and one
retry after successful authorization. Then stop with an eligibility error.
No automatic retry loop, cached answer or fallback to server scope. Loss of
proof may require reconnect on the very next call. An unchanged active subject
keeps its Plex link. Host enforcement is an acceptance gate. If either client
cannot reconnect safely, keep personal access disabled there.

### Reproducible evidence and remaining acceptance tests

From the repository root with a private copy of the reviewed image's Python
source, run the following. The input directory contains only three files.

```bash
umask 077
source_dir=$(mktemp -d /tmp/plexintel-authentik-probe.XXXXXXXX)
for file in views/token.py token/refresh_token.py id_token.py; do
    cp "$AUTHENTIK_SOURCE/authentik/providers/oauth2/$file" "$source_dir/${file##*/}"
done
plexenv/bin/python -IB scripts/check_authentik_refresh_contract.py "$source_dir"
```

The [offline probe](../scripts/check_authentik_refresh_contract.py) passed.
It executes hash-checked installed issuance, refresh, rotation, reuse and
subject methods with synthetic time, session, event, ORM, locks, policy
collaborators and encoding. It uses the proposed mapping. The separate
[signed tests](../tests/test_enrollment_mapping.py) exercise PlexIntel's JWT
verifier, including 13 cases where even a retained family and hypothetical
scope cannot replace missing evidence. Neither test issues real grants.

| Case | Observed offline | Required in isolated issuer and both hosts |
|---|---|---|
| Code and ordinary refresh | Marker and subject retained across email change | Two people, same email, exact issuer, audience and client, distinct results, unchanged subject on renewal |
| Threshold rotation and session deletion | Sessionless refresh succeeds without marker, rotated successor keeps family and lacks marker, consumed predecessor rejected | Exercise real logout, expiry, forced session deletion, rotation with and without proof, concurrent refresh, replay and recovery |
| Deactivation, scope expansion and wrong provider | Rejected | Check actual cleanup, confidential client authentication, wrong redirect, missing or plain PKCE, pre-policy grants and silent consent |
| Group removal and reinstatement | Refresh can succeed unclassified, membership restoration can restore marker | Verify prompt family revocation prevents revival, test both groups and immediate local suspension |
| Revocation | Missing grant rejected | Exercise endpoint family deletion versus access-only revocation, verify residual JWT lifetime and denial at expiry |
| Missing login, substituted user, disabled source, delegated or service identities | No eligible personal principal | Verify expression imports, event serialization, time equality and source identity, fail closed on evaluator errors, prove absence of switch and actor bypass paths |

## 2. Historical analytics budget

Reproduced the original denial three times before editing. Phase D's fixture
ended on a full page. Four initial calls (contract, server, directory and viewer
detail) plus 20 history pages left one of 25 calls. The final contract request
used it. Final authorization could not complete and no report was returned.

The installed Birch Tracearr public v2 implementation reports v3.5.0, build
`59f2db012c8e7b0e97b9602b8b1baaa96dbe5f46` in `/app/.build-info.json`.
Inspection of compiled `routes/publicV2` showed three relevant properties.

* `shared.js:21,310–314` limits pages to 100 and emits a cursor on every full
  page. Exactly 2,000 plays need **21** requests, including the empty terminal
  page. The old design would need 29 total. Stopping at 20 would silently
  truncate larger results. Increasing page size is unavailable.
* `history.js:39–82` applies the server, user and date predicates before
  pagination. Keep this endpoint. The viewer-specific history route cannot
  constrain a single server equivalently. Preserve exact server and identity
  parameters, and validate every row's server, identity, server-user ID,
  timestamp, order and uniqueness before filtering.
* `users.js:22–56,108–134` uses the same account lookup and correlation
  construction for the complete directory and individual detail. The
  directory with removed accounts contains the global and server-specific
  identifiers and exposes competing matches. Detail alone misses conflicts.

### Minimal development change

[Tracearr client](../api/services/tracearr_client.py) and
[personal authorization](../api/services/verified_self.py) keep **two fresh**
server and complete directory reads. Each pass checks server status and
binding, one exact viewer and server account, removal, external and global
IDs, owner alias, conflicting candidates and the enrolled evidence. Both live
Plex checks remain (six calls to verify owner, machine and shares). Re-read
the ownership revision, local account and audited viewer state, configuration
and current principal before delivery. No reusable authorization or personal
prepared-report access. Existing administrator verification is unchanged.

The optional `verified_self_tracearr_build` in `PLEXINTEL_TRACEARR_CONFIG`
accepts only the full reviewed build above. Leave it unset by default.
Setting it is an operator attestation that the endpoint is pinned to that
immutable build. Only then can the reviewed contract replace both OpenAPI
requests and the two directory rows replace redundant detail reads.
`servers.js` reports version only. The application rejects a different
version or a mid-request change but **cannot detect a different binary with
the same version**. Require verified image digest and endpoint control, remove
the attestation before upgrades and re-review the contract. Without that
guarantee retain dynamic contract and detail checks. Removing the optional
setting restores that path. No configuration was applied.

For the inspected cursor behavior, let D1 and D2 be the actual number of
directory pages on the two reads. With attestation the call count is
`2 + D1 + D2 + sum(floor(plays_in_window / page_size) + 1) + retries`.
Add four without attestation. At 100 per page and one directory page per
check, the unpinned path fits up to 1,699 plays in one window without retries.

| Synthetic period | Plays | History requests | Total with attestation | Result |
|---|---:|---:|---:|---|
| 7 days | 28 | 1 | 5 | Pass |
| 31 days | 124 | 2 | 6 | Pass |
| One year | 1,460 | 15 | 19 | Pass |
| Lifetime | 1,999 | 20 | 24 | Pass |
| Lifetime | 2,000 | 21 | 25 | Pass, no spare call |
| Two comparison windows | 1,000 each | 22 | 26 needed | Denied |

Volume determines capacity. These are illustrative inputs, not estimates of
real household activity. A short busy interval can fail. Annual and lifetime
requests run greater risk. A retry, another directory page, or 2,001 plays
at the boundary fails closed. Request a narrower interval. No partial report.
The existing 2,000-play aggregate ceiling, 25 requests, 16 MiB total,
4 MiB per response, 128 KiB output, two direct slots and configured worker
rate (default 90/minute) remain independent constraints.

**Time is another independent limit.** Signed in-process MCP JSON-RPC runs
with synthetic HTTP delays of 20 ms per Tracearr and 50 ms per Plex call
completed all six 2,000-play requests (three per tool) in 1.11–1.24 seconds,
including 406–410 ms of measured authorization work. Adding 600 ms per
history page returned `budget_exceeded` after 12.01 seconds with 19 pages
begun, no structured result and a successful normal retry. The 12-second
deadline includes both live checks and pagination. These timings exclude
production network and host behavior. The focused service fixture with no
injected delays had a 301 ms median at 2,000 plays.

## 3. Acorn and database readiness

Read-only inspection found one active `plexintel-backend` service in
`/opt/plexintel`, one Uvicorn process serving `api.main:app`, no child
workers, reload, worker override or `WEB_CONCURRENCY`. The inspected Birch
Nginx host routes to one Acorn target on port 8489. No enrollment code or
personal report configuration is deployed. **There are zero enrollment-capable
workers today.** The observed shape would provide one if retained. This
snapshot cannot exclude another ingress or future replicas.

The process-local state in [enrollment routes](../api/routes/enrollment.py)
is suitable only while every step returns to the same process. Short-lived
steps (up to 240 seconds, also bounded by principal expiry after authorization)
must restart after process loss. Test callback routing, restarts and rejected
stale steps. No overlapping workers or rolling replicas during a pilot.
Reassess state and aggregate rate control before scaling.

| Path | Evidence and limit |
|---|---|
| Enrollment | `PLEXINTEL_ENROLLMENT_CONFIG` supplies a separate connection as `plexintel_enrollment`. It checks session and effective user and rejects superuser before a transaction-bound signed `submit_enrollment` call. |
| Personal reporting | `PLEXINTEL_SELF_REPORT_CONFIG` supplies `plexintel_self_reader` with read-only defaults, `resolve_self` and eight catalog columns. Add the same post-connect login and privilege assertions before a pilot. |
| Both dedicated paths | Direct psycopg2, fixed role names, TLS verify-full and configured CA. A regression injects competing general settings and connection failure. Neither connector falls back. No shared pool on these paths was found. Neither role has been tested through actual production authentication. |
| General application | The active service's configured login was checked in a read-only transaction. It is **SUPERUSER**, CREATEROLE, CREATEDB and BYPASSRLS with write access to user and viewer data. TLS was active. The general URL does not explicitly require verify-full. The legacy MCP email lookup and startup schema work still use broad application access. |

[PostgreSQL superuser privileges](https://www.postgresql.org/docs/18/role-attributes.html)
bypass ordinary object permissions. Any path executing with this general
credential can bypass ownership protections. Separate connectors reduce
accidental use but cannot contain compromise of a process holding all secrets.
Before live acceptance, separate startup/migration DDL from normal runtime,
replace broad routine access with tested workload grants, isolate secrets
and execution where compromise containment is required, review inherited and
PUBLIC privileges, and verify effective identities on both new paths. Keep
existing workloads and rollback requirements in that separately approved plan.

The target PostgreSQL 18 instance has the existing viewer roles and three
viewer tables, and the inspected user/catalog columns. The ownership schema,
NOLOGIN owner, enrollment and reader roles and installed pgcrypto extension
are absent. pgcrypto is available. No dedicated HBA matches by name were
observed. General rules may match, so actual access remains unproven.
No migrations were applied. Disposable PostgreSQL 18 exercised optional
ownership migrations 001–003, functions, audit and permissions over private
sockets with synthetic data and session authorization. It did not prove
SCRAM, HBA order, CA/hostname verification, process file permissions, real
catalog grants, proxy routing or host behavior. Test these with production-like
restricted credentials in isolation before any live change.

## 4. Separate issuer governance review

Four of five active direct application-group members also belong directly to
the superuser group. Six direct superusers exist overall. The two ordinary
application groups grant eligibility in ANY mode. The inspected group graph
showed no parent links or sync rows and no enabled application explicitly
bound to the superuser group. [Authentik group privileges](https://docs.goauthentik.io/users-sources/groups/manage_groups/)
make all four unrestricted issuer administrators, including control of
policies, clients, mappings, groups and recovery. They can affect the very
evidence relied on for personal access. No separate role grants would preserve
those powers if membership were removed.

Aliases follow ascending internal account key for this snapshot. No personal
identifiers, sessions or tokens are included. Activity covers the preceding
60 days of retained create, update and delete events.

| Account | Current authority and observed dependencies | Review before considering removal |
|---|---|---|
| A | Full issuer admin. 55 changes including six group, one application and one OAuth provider event. All three current PlexIntel refresh families. Active refresh grants across three providers. | Highest observed operational dependency. Identify maintenance jobs and recovery duties, arrange another tested administrator and delegate required tasks before any change. |
| B | Full issuer admin. No observed changes or active refresh providers. | Confirm emergency access and infrequent duties with the owner. Test ordinary application access independently. |
| C | Full issuer admin. One change outside the above sensitive categories, no active refresh providers. | Review the task behind that event and determine the minimum permission needed for it. |
| D | Full issuer admin. No observed changes or active refresh providers. | Independently check recovery, backup administration and occasional application dependencies. |

Each had four other positive application group bindings, no individual policy
bindings, no observed separate direct or group RBAC grants, no active API
tokens or app passwords and no observed impersonation starts. Bindings alone
do not establish effective access. No recorded activity does not establish
lack of duty. Review source email linking, account recovery and break-glass
coverage privately. **Membership changes require separate approval.** No
memberships or policies were altered.

## 5. Regression evidence and decision

| Verification | Result |
|---|---|
| Full applicable offline Python suite on disposable PostgreSQL 18 | 2,482 passed, one existing failure, 157 subtests passed and one FastAPI deprecation warning |
| Phase D JUnit comparison by class and test name | All 2,453 baseline cases retained their outcomes. 2,452 unchanged passes and one unchanged failure. All 30 additions passed, 17 in [personal reports](../tests/test_verified_self.py) and 13 in [issuer mapping](../tests/test_enrollment_mapping.py). |
| Focused authentication, enrollment, ownership, REST, MCP, viewer and analytics suites | 394 passed and 39 subtests passed. Includes administrator reports, same-email subject isolation, final-page changes, denial at limits and cache isolation. |
| Packaged MCP Apps | 35 Firefox tests passed. TypeScript strict checks and packaged resource checks passed. |
| Separate probes | Hash-pinned Authentik source probe, in-process timed MCP cases, Python static checks (F and E9) and Git whitespace check passed. |

The sole failure remains
`tests/test_metadata_ingestion.py::test_actual_importer_subprocess_history_and_dry_run`
at line 789 with `metadata_collection_incomplete`. Phase D identified the
incomplete watch-session fixture and demonstrated a passing scratch correction.
The fixture remains unchanged. The full run therefore exited nonzero with
**no new failures**. The offline launcher blocked non-fixture database and
network access. All test database clusters for this review stopped.

Only the two Python services, two test modules, offline source probe and this
decision report changed in this review. No new database migration. Changes
are local and uncommitted. No Acorn deployment, publication, production
migration, live OAuth test, enrollment, provider change or activation.

**Next decision.** Approve or reject the session-backed reconnect contract
and residual JWT window for an isolated issuer trial. Require the application
checks and restricted credential plan above before live testing. Decide
separately on issuer governance and on enforcing immutable Tracearr deployment
identity for the optional optimization. Validate both hosts with two users
and an administrator, including wrong-account, share removal during pagination,
reconnect, revocation, no prepared data and rollback. Reassess live Phase E
only after those gates have evidence.
