# Pre-activation decision · 30 December 2026

**Keep live Phase E on hold.** Birch isolated acceptance supports the
session-backed reconnect contract. The production runtime still has database
superuser access. An earlier trust rule admits that login from Acorn before
the database-specific password rule. The proposed restricted roles need code
changes and a separate cutover. No production changes were made.

The [database assessment and cutover runbook](database-cutover.md) and
[reproduction notes](../scripts/acceptance/README.md) form part of this decision.
This review updates [the earlier checkpoint](pre-phase-e.md). The earlier
configuration-only Tracearr attestation is superseded.

## What the isolated issuer proved

Ran the cached Authentik 2026.11.1 image, platform image ID
`sha256:28776a92febe186d2fa20d31eef0feab6c4de66217dbd162d9e32ee7e99dd3ea`.
The disposable instance had no network, no production database, no shared
client secrets or signing material and a private PG18 Unix socket. The
[issuer exercise](../scripts/acceptance/issuer.py) used the installed Django
application, session store, authorize, token and revocation endpoints, ORM,
policy bindings, [candidate read mapping](authentik-enrollment.mapping) and
real RSA signatures. All hostnames in those requests were in-process test
values. No external requests were sent.

The fixture established a synthetic authenticated browser session, populated
the source fields of its login event, and used a test authorization flow.
It tested S256 code issuance from that session. It did **not** exercise Google
login, production event serialization at the source, MFA, explicit consent UI,
a live flow-policy rollout, or either host's user interface. The rotation
threshold and expiration were exercised by advancing stored fixture expiries.
The simulated delegated login and user switch used explicit event markers.
Unsupported client credentials, password and token exchange were also sent
to the actual token endpoint.

| Scenario | Observed |
|---|---|
| Eligible code exchange and ordinary refresh | Same hashed subject, registered client, issuer, audience and signed end-user claim. Access lifetime approximately 300 seconds. The refresh request used a separate client without a browser cookie. |
| Wrong client or disabled grant | Rejected. A switched login, delegated event, disabled source or service account did not receive personal classification. |
| Original session expires, then gets deleted | Both refreshes could issue an OAuth access token. Neither retained the human marker. The verifier denied personal access. |
| Rotation near the one-hour threshold | New refresh token, same family and subject, predecessor marked revoked. The original contract does not guarantee family revocation on reuse. |
| Effective membership removed and re-added | Marker disappeared, then returned on the same family while session evidence remained valid. |
| Explicit revocation | Endpoint deleted the old family, subsequent refresh failed, independent new family still refreshed. Deactivation prevented further use. |
| Reconnect and retry | [Bridge test](../scripts/acceptance/reconnection.py) sent the issuer's signed test tokens through PlexIntel. A synthetic verified Plex link resolved before and after ordinary refresh. A sessionless token was denied. A new authorization resolved the identical binding and revision with exactly one ownership audit event. |

The bridge uses a disposable enrollment fixture and the generated public key.
It models the sequence of a client retry. The hosts still have to demonstrate
a fresh interactive connection and one retry without a loop or cross-account
conversation leakage. Never retry as administrator, consult a personal
prepared report or accept a shared bearer or forwarded identity. Retain the
five-minute local JWT window. When access ends, remove effective membership
from both paths, revoke all affected families, terminate relevant sessions
and verify denial. Suspend the local binding for immediate personal denial.
Re-admission requires fresh authorization. A changed subject or client may
not inherit the old binding.

### Reconnection cost

All three deployed login stages inspected had zero duration and zero remember
offset. In the installed `stages/user_login/stage.py` this selects
`set_expiry(0)`. In `root/settings.py` the browser cookie expires on close,
and the default server expiry fallback is one day (`sessions.unauthenticated_age`,
no environment override observed). Session saves, other login activity,
termination and policy can change that expiry. Closing a browser does not
itself prove immediate server deletion. The snapshot contained no authenticated
sessions, so there is no measured distribution to justify a precise reconnect
rate. Earlier observation of three sessionless grant families makes this a
practical usability issue.

* For an eight-hour workday with an intact session, expect zero forced
  reconnections after the initial grant. At one call every ten minutes,
  48 lookups can require 48 refresh attempts without requiring 48 logins.
* One session loss during the day can trigger one interactive reconnect
  at the next refresh. For daily use over seven days with session loss
  between visits, expect six reconnects after the initial login. If each
  new grant immediately loses proof, every attempt may require interaction.
  Stop after one challenge and one retry per user action.
* [OpenWebUI v0.14.3](https://github.com/open-webui/open-webui/blob/v0.14.3/backend/open_webui/utils/oauth.py#L1141-L1171)
  checks a five-minute near-expiration window. A newly issued five-minute
  token can already qualify. Measure refresh traffic, concurrency, successor
  persistence and reconnect prompts on the actual host. That source version
  does not establish the version deployed. Keep per-user OAuth.
* Test [ChatGPT's OAuth challenge](https://developers.openai.com/plugins/build/auth)
  with a valid but unclassified token. A host that will only silently refresh
  an ineligible family must keep personal access off. The shared client ID
  cannot distinguish hosts.

### Approval boundary for the issuer

No live change was needed for this isolated exercise. Before a host trial
approve the [exact provider pins, flow restrictions, retirement and rollback](pre-phase-e.md#exact-proposed-changes-all-subject-to-separate-approval).
Use only authorization code and refresh, retain the two existing strict
callbacks, add only the strict enrollment callback, preserve the two-group
OR and require a separate mandatory PlexIntel-specific S256 admission gate.
Keep the original provider, signing key, subject mode and client. Preserve
`plexintel.read`, require live session and login evidence and use the
candidate expression only after validating real source fields. No scope or
family alone qualifies. Verify missing/plain PKCE, silent consent, mixed
clients, direct delegation and issuer policy errors. The exercise sent S256,
it did not install a universal PKCE enforcement policy. Before live testing
also require an explicit allowed grant on the application side. The current
parser can accept a signed positive marker if grant fields are entirely absent.
Prove read-login and effective-role checks on the reporting connector.
No application authentication changes were made in this review.

Quiesce issuance, retire outstanding legacy codes, challenges and families
and drain access tokens for five minutes. On rollback disable both features,
revoke pilot families and restore the private snapshot of the provider,
redirects, mappings, grants, bindings and flow assignment. Wait out outstanding
JWTs. Deleted grants need reconnection. Superuser governance remains a separate
decision. No membership changes were assessed for execution here.

## Tracearr build verification

The [client](../api/services/tracearr_client.py) now requires authenticated
evidence on **each successful upstream response** in the optimized personal
path. The existing version label alone cannot activate it. The inspected
Birch image and source identify this exact compatibility set.

| Pin | Reviewed value |
|---|---|
| Tracearr revision | `59f2db012c8e7b0e97b9602b8b1baaa96dbe5f46` |
| Registry manifest digest | `sha256:6af09827a7b955f0da1592e610f2a906a248fbec7dbef3414d3c39f8bb0e1df9` |
| Platform image ID | `sha256:b25655d78fc50cc1fe43db071e71a690ba79683c39f7fab99416742ae342bac4` |
| API version | `v3.5.0` |

[Image digests](https://docs.docker.com/dhi/core-concepts/digests/) identify
content. The installed tag can move. Require the deployment authority to
verify the registry digest, running platform image, build file, endpoint and
absence of executable overrides. An independently controlled deployment
key must be bound to that measured instance and withdrawn before replacement.
It must never be held by PlexIntel or handed to an unverified replacement.
A static proxy header or a signer blindly repeating configuration cannot
provide this assurance.

The existing private settings file accepts `verified_self_tracearr_build`
and `verified_self_attestor` (64 lowercase hex characters encoding an Ed25519
public key). Pin the public key independently of upstream responses. Require
HTTPS. For each attempt the client sends a random 32-byte hex
`X-PlexIntel-Challenge`. The responding deployment must return
`X-PlexIntel-Attestation` as a 128-character lowercase hex signature over the
following UTF-8 fields joined by LF, with no trailing LF.

1. Literal `plexintel.tracearr/1`
2. Reviewed source revision, manifest digest and platform image ID on separate lines
3. Canonical server UUID
4. Request challenge
5. Literal `GET`
6. Exact absolute HTTPX request URL, including encoded query
7. Lowercase SHA-256 hex digest of the exact uncompressed response body

Verify before parsing each successful body, including history, retries and both
directory passes. Do not log signed inputs, queries or response bodies. Rotate
the key on instance replacement, remove both settings before upgrades and
require a new build review, pins and negative tests. Mismatches fail the
entire request. Changing version during retrieval also fails.

**No production signer was installed or verified.** This is a tested verifier
contract with a synthetic signer. It does not measure a remote process on its
own. If the existing deployment cannot enforce this binding, leave both
settings absent indefinitely. Do not introduce a signing service as part
of this release. A configured pin without proof fails closed. With no pin
the conservative OpenAPI and detail checks stay in place. Administrator paths
remain unchanged.

The optimized one-page-directory case still fits 2,000 plays in 25 calls
including the terminal cursor and both authorizations. Without proof the
one-window ceiling is 1,699 at page size 100 with no retries. Extra pages,
retries or comparisons can lower either limit. Six added cases reject absent
proof, changed image with unchanged version, replay, missing key, final
verification loss and a history-page change. The 12-second deadline, per-row
checks, live Plex checks, exact server/viewer selectors and all original
budgets remain. The tool requests a narrower interval on exhaustion and
reports unverifiable deployment evidence separately. Larger workloads stay
deferred.

## Release review

Local HEAD was `70ca0d2`, one commit behind the existing local tracking
reference `ded9f08`. No fetch, integration, staging or commit was performed.
The upstream delta includes workspace guidance, Aster documentation, the
guarded regression launcher and fixture fixes. Preserve it. Confirm the
remote tip afresh at authorized integration time. The uncommitted files span
multiple layers, so stage reviewed hunks rather than whole mixed files.
Proposed order follows.

1. **Principal propagation.** MCP authentication, request context, challenge
   and principal regression tests. Preserve REST isolation.
2. **Ownership foundation.** Optional ownership 001, retirement script,
   audit invariants, migration tests and ownership notes.
3. **Enrollment.** Optional 002 and rollback, common identity, Plex and
   directory helpers, enrollment service/route, guarded main registration,
   proposed mapping, issuer probes, tests and documentation. Keep default off.
4. **Reporting.** Optional 003 and rollback, self authorization, analytics
   and Tracearr integration, MCP schema, error handling and dashboard envelope,
   matching tests. Then commit TypeScript, generated resource and browser
   tests together. Preserve server-wide administrator behavior.
5. **Historical optimization.** Include the reviewed fast path, immutable
   proof checks and guarded fallback together. Never release the earlier
   string-only intermediate state. Include the long-window and negative tests.
6. **Independent privilege remediation.** Review fixture SQL, tests and
   runbook separately. Do not ship acceptance scripts as startup migrations.
   Future production DDL extraction, job credential routing, lock substitutions,
   key isolation and HBA changes require a distinct reviewed release.
7. **Integrated acceptance.** Re-run from the reconciled tree. Require
   database cutover evidence, real host acceptance with two users and an
   administrator, rollback evidence and separately approved governance.
   Keep fast path off until evidence is available. A conservative release
   can be reviewed independently of that optimization.

Exclude env files, private exports, database dumps, synthetic token handoffs,
keys, logs, model artifacts and all scratch directories. Check staged diff,
secret scan, generated-resource parity and unchanged unrelated paths. Publish
only after separate approval. Verify the exact release on GitHub main with
a fresh remote check before any separately authorized Acorn deployment.
No service, configuration, credential, database, REST or production feature
change is included in this checkpoint.

### Test record

Full guarded Python suite on disposable PostgreSQL 18 returned **2,488 passed,
one existing failure, 157 additional subtests passed**, plus the existing
FastAPI deprecation warning. All 2,483 previous test IDs retained their
outcomes. Six new cases passed. The nonzero result remains
`tests/test_metadata_ingestion.py::test_actual_importer_subprocess_history_and_dry_run`
at line 789, `metadata_collection_incomplete`. A separate focused run of
183 tests passed, including the signed bridge and a scratch copy of the
upstream fixture with its root pointed at this workspace. The workspace
fixture was untouched. Browser assets were unchanged and the prior Firefox
run was not repeated here. These results qualify the development contract,
not a live user rollout.
