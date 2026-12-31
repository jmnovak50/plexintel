# Personal watch statistics ownership foundation

This document describes the Phase B baseline. For the separately gated
Phase C route, proposed provider contract and **required rollback order**,
see [verified enrollment](verified-enrollment.md).

Phase B is inert. No request reads or writes an ownership binding. There is
no enrollment route, backfill, report authorization change or personal cache.
The optional SQL is outside the startup migration glob. Keep both
`personal_enabled` and `verified_self_enabled` false in the private Tracearr
configuration. The latter is an independent strict boolean, defaults to false
and has no authorization consumer. Setting it to true grants nothing.
Machine-bound reconciliation still forbids the legacy personal switch.
See [historical reports](historical-analytics.md) for administrator reporting.

## Identity boundary

After signature, exact issuer, audience, time and scope checks, the MCP
request context carries a frozen projection of the signed token. It holds
the exact issuer and case-sensitive subject, numeric expiration, scopes,
client ID and principal classification. The context also retains the existing
authentication method and legacy mapped profile for current MCP tools.
Only the issuer and subject form the OAuth key. The issuer's trailing slash
is significant. Email, username, display name, a token UID, group membership,
the viewer label and an existing stored Plex token cannot supply this key.

Missing or malformed subjects and missing or nonnumeric expiration now
fail JWT validation, including for ordinary MCP. Signed client identifiers
must be well formed and agree when both `azp` and `client_id` are present.
Existing JWT audience and scope validation, email mapping, administrator
checks, static authentication and header handling remain in place.
An unmapped JWT has no mapped MCP access. Authentication failure and
unmapped identity remain distinct outcomes.

### End-user classification requires positive evidence

The shared Authentik provider accepts several grant types. Its Phase A
configuration does not attest that a token represents an interactive human.
Its current JWTs therefore default to `unclassified` for ownership.
This distinction is deliberate. A signed subject and matching email could
also occur on a service grant.

`MCPAuthContext.end_user_key` is a prerequisite for future enrollment only.
It requires JWT authentication, a current expiration, an exact client ID
pinned by the caller from trusted configuration, and an end-user classification.
Never derive that pin from an incoming token, header or tool argument.
Static, delegated, service, unknown and mismatched-client contexts yield no key.
This helper does not look up a local user, query Plex or authorize reporting.

Phase B reserves the signed claim `plexintel_principal_type=end_user` with
`azp` for a **proposed** positive assertion. Explicit service or delegation
signals override that marker. No provider mapping or client pin was installed.
Before Phase C relies on a positive classification, approve and verify how
the issuer distinguishes real end-user authorization, including refresh,
service grants, impersonation and account entitlement. The assertion must
come from provider-controlled evidence. Never copy a user-editable attribute
or emit a constant assertion for all grants. If the provider cannot prove
the distinction, leave the identity unclassified and review the grant policy.

### Separate REST defect

REST still expects `MCPTokenValidation.claims` to contain expiration and
scopes. The public validator still returns that field empty. The new
projection lives on `context.principal` and does not populate the REST field.
The signed-token regression documents the current mapped-JWT 401 before
any data query. A separate correction must assess whether enabling these
previously denied JWT requests is appropriate for every REST route, including
administrator and cross-user cases. Service and browser REST paths are unchanged.

## Persistence and lifecycle

`plexintel_ownership.personal_ownership` has a generated binding ID, exact
OAuth key, FK to `public.users(user_id)`, positive bigint Plex account ID,
fixed proof method and source, database-stamped verification time, state,
revocation time and revision. The separate schema keeps viewer reader and
writer privileges independent. The future proof method is a one-time Plex
PIN followed by authenticated account retrieval from `plex.tv/users/account`.
The existing account parser exposes `plex_account_id` internally only when
the ID is valid. A missing ID can still support legacy login. It cannot be
accepted for linking. No login, user sync or viewer sync writes this relation.

* Unique indexes reserve the OAuth pair, local ID and Plex ID for active
  and suspended rows. A conflicting insert aborts. Never upsert a new
  identity over an existing binding.
* Allowed transitions are active to suspended or revoked, and suspended
  to revoked. Revocation is terminal. Recovery requires a separately
  verified new row following explicit revocation. No in-place reactivation.
* A future lifecycle writer must update by binding ID and expected revision,
  supplying the next revision and checking exactly one returned row. A
  zero-row result, conflict or transaction error requires re-evaluation.
  Use the binding ID as well as revision because a new binding starts at one.
* Local deletion sets the FK to null and atomically revokes the binding.
  Deleting a previously revoked account preserves the first revocation
  instant. The audit retains the original local ID. Recreating even the
  same numeric local ID restores no association.
* Triggers append `ownership_change` events within the same transaction.
  Each records binding ID, revision, old local ID on removal, previous and
  new status, event, time and database session role. Identity and proof
  stay on the retained parent. There is no free-form evidence, claim
  document, token, credential, email or playback payload in the audit.
  A database role identifies the database caller only. A future recovery
  workflow needs its own authenticated operator attribution.

### Operator procedure after separate database approval

Use an isolated operator session with a verified target, restorable backup,
and stop-on-error transactions. Both scripts are under
`api/db/migrations/optional/ownership/`. The files use transaction-local
settings and require a surrounding transaction. Never run them in autocommit.

1. Confirm that `public.users(user_id)` is unique and that neither the
   active nor retired schema exists. Provision a dedicated
   `plexintel_ownership_owner` NOLOGIN role with no elevated privileges,
   memberships, members or additional default grants. Use a database
   operator able to set this role without granting membership to the app.
2. In one transaction grant that owner temporary CREATE on the target
   database and REFERENCES(user_id) on public.users. Ensure USAGE on
   public is available for the FK. Use `SET LOCAL ROLE plexintel_ownership_owner`,
   run [001_ownership.sql](../api/db/migrations/optional/ownership/001_ownership.sql),
   reset the role and revoke temporary privileges. The script deliberately
   refuses repeat installation or adoption of retired data.
3. Confirm zero rows in both tables, enabled triggers and all three unique
   indexes. Check effective schema, relation, sequence and function access,
   including defaults, PUBLIC and memberships. Grant no application,
   reporting or reconciliation role access. Commit only after verification.
   Roll back the transaction on failure. Superusers can bypass these
   controls. No Phase B writer runs under an existing privileged app login.
4. For retirement keep access disabled, verify the backup and confirm no
   retired schema exists. In a new transaction grant temporary database
   CREATE for the schema rename, set the same local owner and run
   [rollback.sql](../api/db/migrations/optional/ownership/rollback.sql).
   Reset role, revoke temporary CREATE and verify the original schema is
   absent and retained rows are revoked before commit. This appends final
   events, removes the live user FK and renames the schema to
   `plexintel_ownership_retired`. Keep the owner and protected evidence.
   Recovery requires review and fresh verification. Renaming the schema
   back cannot safely restore the FK or earlier ownership.

## Future revocation requirements

| Event | Required action before future personal access |
|---|---|
| Authentik deactivation or deletion | Suspend or revoke the binding, terminate application access and revoke grants. Local JWT validation alone can accept an already issued JWT until expiry. |
| Application-group removal | Explicitly remove entitlement, suspend the binding and revoke refresh grants. Group removal alone cannot be assumed to stop refresh. Confirm eligibility again before reenrollment. |
| Refresh-token revocation or logout | Do not assume logout revokes offline grants. Verify grant revocation separately. An unexpired access token still needs binding and entitlement checks. |
| Account recreation, issuer change or subject change | Require fresh proof and reviewed recovery. Prevent underlying Authentik numeric-ID reuse or restore from silently reconnecting an old subject. |
| Name or email changes | Keep the exact key. Quarantine conflicts with current local or Plex identity. Never transfer by profile matching. |
| Plex share removal, owner change or server change | Verify live accepted membership or actual owner on the exact machine. Resolve owner alias 1 only within that machine. Deny on timeout, stale data or ambiguity. |
| Tracearr removal, reassignment or merge | Confirm a unique current server, server-user, external ID and viewer identity before querying. Reject inconsistent history and suspend disputed relationships. |

Retain the five-minute access-token lifetime. Explicitly enforce offboarding
and grant revocation before relying on that expiry window. Future authorization
must revalidate entitlement, principal, binding revision and live server
relationships before release. Require filtered upstream reads and fail closed
on missing evidence. The daily label refresh cannot replace these checks.
