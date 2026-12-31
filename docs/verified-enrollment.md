# Phase C · Verified Plex enrollment

See [Phase D reporting](verified-personal-reports.md) for the subsequent MCP integration,
reader rollback order and separate Authentik review.

Birch development review, December 30, 2026. The standalone page is off by
default. There is no tool integration or statistics grant. The Phase B
[ownership foundation](personal-ownership.md) remains the identity and audit
contract. Never use a Plex login cookie, stored personal token, viewer label,
forwarded email, client-supplied ID or watch history as proof.

## Authentik evidence and limits

Read-only inspection covered the installed 2026.11.1 sources on Birch,
provider settings and aggregate database metadata. No grants were issued,
refreshed, rotated or revoked. No provider, client or scope setting was edited.
The following paths are relative to the installed Authentik package.

| Evidence | Finding |
|---|---|
| `providers/oauth2/views/authorize.py` | Authorization code creation records the effective request user, login time and authenticated session. The fulfillment stage supports a form POST containing code and state. Hybrid and implicit authorization are separate choices. |
| `providers/oauth2/token/base.py`, `token/router.py`, `views/token.py` | Authentik validates the requested grant against the provider and authenticates the confidential client. Authorization-code exchange copies the original session, user and authentication time. Password and client credentials share a different path. Device and exchange are separate paths. |
| `providers/oauth2/id_token.py`, `views/userinfo.py`, `core/expression/evaluator.py` | The scope mapping receives the issued token, provider, token user and HTTP request. IDToken.new reevaluates scope claims on issuance. Access-token encoding adds the authorized client and signs the result. The request wrapper's user is the token user. |
| `events/signals.py`, `core/middleware.py`, `core/models.py` | Login evidence is attached to the authenticated session. An impersonated request can have a different effective user. The session owner, current-session state and login event must agree. Internal and external user types are distinct from both service-account types. |
| `providers/oauth2/token/refresh_token.py`, `views/token.py`, `models.py` | Refresh checks provider, expiry, active user and revocation, then reissues with the old grant's user, session, authentication time and family. Logout can clear the session reference while leaving offline refresh usable. Refresh alone does not establish the original grant type. |
| `providers/oauth2/signals.py`, `views/token_revoke.py` | Normal deactivation deletes grants. Logout and individual access-token revocation differ from revoking a refresh family. Locally validated signed tokens may still be accepted until expiration. |
| `policies/models.py`, `core/models.py` | The current application uses two enabled positive group bindings in any mode. The installed group membership method accounts for inherited membership. |

The current confidential provider uses per-provider issuer mode, hashed user
subjects, a signing key, a five-minute access lifetime and 30-day refresh
lifetime. Only this provider uses the custom `plexintel.read` mapping. It sets
audience, email and preferred username. No assigned scope emits the proposed
principal marker. No user profile supplies the marker.

All 19 matched authorization events in the last 60 days referenced code flow,
S256 and the read scope. Sixteen matched ChatGPT and three matched OpenWebUI.
Four included offline access. This is evidence of the browser flows, not an
exhaustive inventory of background clients. All three unexpired, unrevoked
refresh rows had **no session reference**. They cannot establish positive
end-user classification under this proposal.

All 48 retained login events in that window identified the enabled Google
OAuth source by primary key. This is installation-wide evidence. It does
not prove how each future client session will authenticate. The proposed
initial policy accepts only that source. A different legitimate login method
would need its own approval and tests.

Four of the five active direct application group members also held direct
membership in a superuser group. No explicit model or object grants for
changing these mapping/provider types were found in the two role permission
tables checked. This does not limit superusers. Ordinary profile edits cannot
set a positive assertion. Administrators controlling the issuer, login
source, provider, signing keys, account type, mappings or group membership
are inside the trust boundary. Review those privileges and the existing
Google email-link and account recovery policies before activation.

## Proposed Authentik change for approval only

Keep the shared confidential registration, current client credentials, signing
key, groups, explicit consent, token lifetimes and hashed subject mode. Pin the
following values exactly.

| Item | Value |
|---|---|
| Application | `plexintel-chatgpt` |
| Issuer | `https://auth.kabolly.com/application/o/plexintel-chatgpt/` |
| Resource and audience | `https://plexintel.kabolly.com/mcp` |
| Additional strict redirect | `https://plexintel.kabolly.com/api/enrollment/callback` |
| Allowed provider grants | `authorization_code`, `refresh_token` |
| Enrollment request | `response_type=code`, `response_mode=form_post`, S256 PKCE, only `plexintel.read` |
| Positive signed discriminator | `plexintel_principal_type=end_user` plus the validated `grant_type` |

1. Back up the provider, exact redirect list, mapping and policy bindings
   privately. Identify other consumers, review issuer administration, warn
   users of reconnects and get explicit authorization for grant retirement.
2. Retain the two existing strict callbacks. Add the strict POST callback
   above. Disable implicit, hybrid, password, client credentials and device
   code. Leave token exchange disabled. No new provider or OpenWebUI setting
   is necessary for the observed flows. Any unobserved use of those grants
   will stop. Require a compatibility check before rollout.
3. Keep enrollment disabled. Invalidate old authorization codes and
   outstanding device challenges, retire old access and refresh families for
   this provider and allow already signed access tokens to expire. Confirm
   that no earlier grant can be refreshed into the new classification. This
   matters because older grant records do not prove code-flow ancestry.
4. Replace only the dedicated read-scope expression with the
   [exact proposed mapping](authentik-enrollment.mapping). Do not change
   shared default scopes. The expression checks the server's token endpoint
   and grant, provider allowlist, application, active human account, absence
   of actor delegation, matching current session, original login event and
   Google source, and live group entitlement. It checks refresh family
   presence on refresh. Request parameters alone cannot establish eligibility.
   A changed policy shape, missing login evidence or unknown method supplies
   no positive marker. Preserve ordinary MCP claims on denial. Recheck group
   removal and revoke grants explicitly even though the marker is withheld.
5. In separately authorized acceptance, verify two users and both clients,
   including refresh, reconnection after logout, removal from groups, inactive
   users, impersonation, unsupported grants, code callback origin and PKCE.
   Confirm that the installed expression evaluator can access the login
   event and Source model and that its serialized times and source fields
   agree. Synthetic execution of the expression is not live acceptance.
   Review the source restriction after upgrades. Do not weaken the check
   if event evidence is unavailable.

To roll back, disable enrollment, restore the exact former mapping, remove
only the added strict redirect and restore the recorded grant list. Revoke
newly eligible token families and allow outstanding access tokens to expire.
Deleted grants cannot be restored. Existing MCP users may need to reconnect.
A shared client ID identifies the registration. It cannot distinguish which
of the two applications originated a token.

References include [Authentik's OAuth provider documentation](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/),
[OAuth security guidance](https://www.rfc-editor.org/rfc/rfc9700.html) and
[Form Post Response Mode](https://openid.net/specs/oauth-v2-form-post-response-mode-1_0.html).
The source findings above refer to the installed version.

## Browser workflow

The future entry link is the fixed path `/api/enrollment` on the PlexIntel
HTTPS origin. It carries no user, authorization code or secret. Phase D
could return that link with a short explanation when a verified end user
has no binding. No statistics tool issues it in Phase C.

```mermaid
sequenceDiagram
    actor U as User
    participant B as Browser
    participant A as PlexIntel
    participant I as Authentik
    participant P as Plex
    participant T as Tracearr
    participant D as PostgreSQL
    U->>B: Open enrollment and choose Sign in
    B->>A: POST one-use step and browser cookie
    A-->>B: Redirect with state and S256 challenge
    B->>I: Authorize read access
    I-->>B: Submit code and state by form POST
    B->>A: Callback bound to original browser
    A->>I: Exchange code with verifier and confidential client
    I-->>A: Signed access token
    A->>D: Check authenticated subject status
    alt Active binding exists
        A-->>B: Already linked
    else No previous binding
        U->>A: Choose Get a Plex code
        A->>P: Create fresh browser-specific PIN
        A-->>B: Display short code
        U->>P: Sign in and enter code at Plex Link
        B->>A: Check verification
        A->>P: Poll bound PIN and retrieve account ID
        Note over A: Discard temporary Plex credential
        A->>P: Validate machine owner and accepted shares
        A->>T: Verify server and unique viewer directory entry
        A->>D: Check audited local relationship and capture snapshot
        A-->>B: Display both accounts for explicit confirmation
        U->>A: Confirm with one-use browser step
        A->>P: Recheck current machine and membership
        A->>T: Recheck current viewer identity
        A->>D: Recheck snapshot and insert binding with audit atomically
        A-->>B: Accounts linked
    end
```

Conflicts, suspension, historical revocation and deleted local identifiers
require reviewed recovery. An unavailable or changed source ends the attempt.
No report is generated. A current binding lets the user revisit the page
without starting another Plex PIN. This status check never authorizes access
to personal data.

### Browser and evidence controls

* The app uses a dedicated Secure, HttpOnly, host-only cookie with SameSite
  Lax, strict HTTPS host checks, exact POST origins, single-use CSRF values,
  PKCE and one-use state. The two origins are same-site. Verify that the
  proxy supplies the correct scheme and that the browser emits the expected
  Authentik Origin on form POST. Reject a null origin. Request fields cannot
  select the subject, PIN, Plex ID, local account or viewer.
* Steps rotate on use under a process lock. Each pre-authorization step
  expires in four minutes. The linking transaction ends at the earlier of
  four minutes from authorization and access-token expiration. PIN polling
  does not extend it. A missing cookie, restart, replay or wrong worker
  invalidates the attempt. The in-memory store holds at most 256 pending
  steps per process. Use one worker or sticky routing and edge rate limits
  before any rollout. Expired records are pruned on the next issue.
* The [Plex Link workflow](https://support.plex.tv/articles/203395277-connect-app-to-your-plex-account/)
  shows the one-time Plex code and account information to the browser.
  Never enter a code another person supplied. The backend verifies the PIN
  ID, code and client identifier. The new temporary personal Plex token is
  used only for the direct account call. Discarding it locally does not
  revoke the corresponding Plex device authorization. Check the provider's
  device-retention behavior during acceptance.
* The separately pinned server-owner credential serves only directory
  verification. Machine ownership and accepted shares must match numeric
  IDs. Alias 1 is meaningful only with the verified global owner ID on this
  machine. The application requires the reviewed machine and Tracearr server,
  a unique current server account and viewer, and no contradictory global ID.
  The existing directory lookup includes removed accounts to reveal conflicts.
* The database checks a successful reconciliation, a verified link at most
  36 hours old, current local label digest and latest matching viewer audit.
  Username consistency can veto stale evidence. It cannot select the user.
  Browser confirmation is bound to the same subject and viewer snapshot.
  Live checks run a second time on confirmation. External services and the
  database have no distributed lock. Offboarding and future report requests
  must independently check current authorization. Local JWT validation
  alone cannot detect an intervening revocation before expiry.
* Keep form bodies, cookies, headers, short codes, database parameters and
  authentication diagnostics out of access logs, traces and proxy captures.
  Authentik's own error paths may log rejected codes. Review redaction on
  every participating system. The app returns generic failures, sets
  no-store and disallows framing. The status page never echoes secrets.

## Database and deployment review

No new service, database, login job or synchronization schedule is introduced.
The owner and enrollment login must have no role memberships in either
direction. Never use the application's general database login for enrollment.
The Phase B NOLOGIN owner receives only schema usage, selected local user
columns and read access to the three existing viewer relations. It owns the
new private verification configuration and the fixed-search-path,
security-definer function `plexintel_ownership.submit_enrollment(text,bytea)`.

The runtime login receives schema usage and execution of that function.
It has no direct business-table grants, sequence grants, audit controls,
recovery or administrative interface. The application signs its decision
with HMAC-SHA256 using an independent random 32-byte key. The signature
binds the PostgreSQL transaction ID, operation, exact principal, client,
deadline and evidence. A copied message fails in another transaction.
The function verifies it with pgcrypto and checks the pinned configuration,
existing viewer synchronization lock, current viewer and audit rows, local
record and historical reservations. The operations are status, preview
and confirm. The trigger from Phase B appends the verified event in the
same transaction. A conflict or failed insert cannot leave a success event.

The evidence key is a server trust boundary. A database password alone does
not establish ownership. A compromised verifier with the key and database
access, an issuer administrator or a database superuser can defeat relevant
controls. The broader application's existing privileged database access
remains an operational risk. Review runtime isolation and inherited and
PUBLIC rights before activation, including unrelated executable
security-definer routines, login defaults and role ownership.

### Operator procedure after separate approvals

1. Verify the database target, restorable backup and existing Phase B
   and historical viewer migrations. Confirm PostgreSQL 18, trusted
   pgcrypto extension functions in `public` and no untrusted schema CREATE.
   If pgcrypto is absent, its installation requires separate approval.
2. Provision a new `plexintel_enrollment` LOGIN with private SCRAM
   credentials, NOINHERIT, no privileged attributes, no other grants
   or memberships and restricted network access. Verify effective rights.
   Keep the Phase B owner NOLOGIN. Check existing grants before installation
   so rollback can preserve any pre-existing privileges.
3. In one stop-on-error operator transaction run
   [002_enrollment.sql](../api/db/migrations/optional/ownership/002_enrollment.sql).
   The script sets and resets the restricted owner. It installs no live key.
   Confirm that PUBLIC has no access and the login can only use the
   function. Reject unexpected effective privileges before committing.
4. In a separately authorized private provisioning step set the single
   `enrollment_config` row under the owner with `verification_key` (binary),
   `issuer`, `client_id`, `machine_id`, `server_id`. Use bound parameters
   with database and client parameter logging disabled. Keep the key out of
   shell arguments, SQL scripts, reports and backups without encryption.
5. Only following specific approval, point `PLEXINTEL_ENROLLMENT_CONFIG`
   to a regular owner-only absolute JSON file. Absent configuration or
   `enabled=false` leaves the route unavailable. Required fields are
   `enabled`, `client_id`, `client_secret`, `db_host`, `db_name`,
   `db_password`, `db_ca` (absolute CA path), `evidence_key` (64 lowercase
   hex digits), `machine`, `server` (Tracearr UUID), `owner_id` (numeric)
   and `owner_token` (directory use only). The role and port 5432 are fixed.
   TLS uses verify-full. The existing private Tracearr configuration must
   independently match. No credential is included in the repository.
6. Before activation, verify behavior with a separately approved client
   and server, browser routing, PIN response shape, Plex share timestamps,
   local name consistency, callback and grant revocation. Keep both analytics
   switches off. No live enrollment was part of Phase C development.

For rollback, first disable the browser route, drain workers and disable the
dedicated login. Use a stop-on-error operator transaction for
[rollback_enrollment.sql](../api/db/migrations/optional/ownership/rollback_enrollment.sql).
It removes the entry point, private verification row and additional viewer
read privileges. Verify existing Phase B bindings and audit rows remain
intact. Retire the key and login. Complete this step before considering
the separate Phase B retirement. No rollback reactivates a binding.

## Acceptance boundary

The synthetic tests exercise the exact proposed mapping, signed JWTs,
real HTTP handlers using simulated providers, real PostgreSQL 18 with
restricted session authorization, concurrent writers and the existing
analytics denials. Production callbacks, Authentik expression evaluation,
actual login and PIN behavior, refresh across both clients and production
database access have not been activated or certified. Phase D must separately
enforce report-time authorization, live membership and revocation. The
known REST claims issue remains a separate work item.
