# Personal watch statistics · activation and rollback

**Controlled pilot.** The preserved branch descends directly from security
release `fa9c9996`. The ordinary schema stays at revision 1. Keep the
restricted web and jobs logins, viewer logins, verified TLS, operator-only
DDL, schedule and single Acorn backend. Earlier notes describing a privileged
application login predate the completed cutover.

## What has been verified

* Public discovery returned the pinned MCP resource, issuer, read scope,
  authorization code, S256 and a JWKS URL. The live confidential provider has
  two strict redirects and a five-minute token lifetime. Its current mappings
  do not emit the required grant or end-user claims. It lacks the enrollment
  callback and permits additional grants. Its authorization flow serves three
  providers.
* In a network-disabled Authentik 2026.11.1 fixture the actual flow executor
  returned the enrollment autosubmit challenge with code and state. The
  separate read-only exchange and client code flow issued the same subject.
  The [issuer probe](../scripts/acceptance/issuer.py) and
  [MCP test](../scripts/acceptance/reconnection.py) used the issuer's actual
  signed fixture tokens, one simulated Plex proof and a disposable binding.
  A selector-free seven-day request succeeded initially, on refresh and on
  reconnect. Loss of session evidence returned a challenge before history
  retrieval. There was one enrollment audit event.
* Browser flow tests used synthetic Plex PINs and accounts. Two signed
  subjects sharing an email received different self totals through both
  watch tools with the optimization off. User, viewer, email and ID overrides
  failed. A conflicting record, changed membership or changed final evidence
  prevents delivery. No personal prepared reports were used.
* The optional SQL ran after revision 1 on a schema-only replica with
  synthetic data, real restricted logins and no TCP listener. The live
  database has neither the optional schema nor its three roles or pgcrypto.
  Acorn has one backend, a verified catalog and a current viewer refresh.
* No production change or real client sign-in was performed. The issuer
  fixture supplies login evidence and tests S256 success. It does not
  establish production login-event shape or mandatory PKCE enforcement.
  Real browser routing, host challenge handling and a real Plex account
  confirmation remain untested. There is no separate connected test endpoint.

## Activation after explicit approval

1. Publish only the reviewed personal feature changes. Before separately
   authorized deployment, verify the exact published SHA on GitHub main.
   Back up the database, provider configuration and private service settings.
   Use the [guarded restart](pipeline-log-recovery.md) outside active work
   when installing the reviewed backend and matching watch resource. Keep
   both personal configuration paths unset, both analytics flags false, and
   preserve the existing server reporting settings. Check ordinary MCP,
   administrator reports and recommendations before admitting users.
2. **Issuer.** Follow the [provider changes](pre-phase-e.md#exact-proposed-changes-all-subject-to-separate-approval)
   for the existing `plexintel-chatgpt` application only. Retain the current
   confidential client, hashed subject, signing key, strict host redirects,
   two-group ANY entitlement and 300-second lifetime. Require code plus S256,
   allow only authorization code and refresh, and add the strict callback
   `https://plexintel.kabolly.com/api/enrollment/callback`. Enrollment uses
   `form_post` and only `plexintel.read`. Install the
   [dedicated scope mapping](authentik-enrollment.mapping) after verifying the
   actual login source, unchanged bindings and fail-closed behavior. Verify
   missing/plain PKCE and switched or delegated identities cannot qualify.
   Preserve unrelated providers on the shared flow. Quiesce this provider
   during the change, retire earlier codes, challenges and grant families
   under approval, and drain outstanding access tokens for five minutes.
   Require fresh connections. The marker alone and a refresh grant alone
   are each insufficient.
3. **Birch.** Use the existing local database operator and a verified backup.
   From the published checkout root run the following once against
   `plexintel` with `psql -X -v ON_ERROR_STOP=1 -d plexintel`. The
   historical viewer tables must already exist. If any optional object
   exists, reconcile its state before applying the first-install script.

   ```sql
   BEGIN;
   CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;
   CREATE ROLE plexintel_ownership_owner NOLOGIN NOINHERIT;
   CREATE ROLE plexintel_enrollment LOGIN NOINHERIT;
   CREATE ROLE plexintel_self_reader LOGIN NOINHERIT;
   GRANT CONNECT ON DATABASE plexintel TO plexintel_enrollment, plexintel_self_reader;
   GRANT CREATE ON DATABASE plexintel TO plexintel_ownership_owner;
   GRANT REFERENCES(user_id) ON public.users TO plexintel_ownership_owner;
   SET LOCAL ROLE plexintel_ownership_owner;
   \i api/db/migrations/optional/ownership/001_ownership.sql
   RESET ROLE;
   REVOKE CREATE ON DATABASE plexintel FROM plexintel_ownership_owner;
   REVOKE REFERENCES(user_id) ON public.users FROM plexintel_ownership_owner;
   \i api/db/migrations/optional/ownership/002_enrollment.sql
   \i api/db/migrations/optional/ownership/003_reporting.sql
   COMMIT;
   SET password_encryption='scram-sha-256';
   \password plexintel_enrollment
   \password plexintel_self_reader
   ```

   Use distinct private credentials of at least 32 characters. Permit only
   these two additional logins from Acorn using
   `hostssl plexintel plexintel_enrollment,plexintel_self_reader <Acorn-IP>/32 scram-sha-256`.
   Validate and reload, then check both logins with verify-full. Do not
   change the existing rules. Confirm enrollment can execute only its submit
   function in the ownership schema, and the reader only its resolver plus
   the eight granted library columns. Web and jobs must have neither entry
   point. Neither new login may write bindings, audit rows or settings.
4. **Acorn and Birch.** Provision the single private
   `plexintel_ownership.enrollment_config` row under the ownership owner
   using bound parameters for the 32-byte verification key, exact issuer,
   client ID, machine ID and Tracearr server UUID. Keep secrets out of logs.
   Match these pins and the stable Plex owner ID in the two separate
   operator-supplied, mode 0600 files. Use `db_host=<Birch-certificate-IP>`,
   `db_name=plexintel` and the existing public certificate at
   `<service-home>/.config/plexintel/postgresql-fa9c9996/birch.crt`.
   [Enrollment fields](verified-enrollment.md#operator-procedure-after-separate-approvals)
   include the existing client secret and the same verification key in hex.
   [Reader fields](verified-personal-reports.md#database-boundary-and-operator-requirements)
   exclude those secrets. Point `PLEXINTEL_ENROLLMENT_CONFIG` and
   `PLEXINTEL_SELF_REPORT_CONFIG` to their respective absolute paths.
   Confirm one worker handles the browser transaction. Restart under the guard.
5. **Approved user trial.** Opening enrollment permits any eligible account
   with the URL to attempt linking. Neither the URL nor the feature switch
   limits access to a named tester. Agree on the admitted users before
   enabling it. Enable the enrollment file only for the approved window.
   First with reporting off, verify one account at
   `https://plexintel.kabolly.com/api/enrollment`. Sign in interactively,
   enter the PIN on Plex's own page and explicitly confirm the displayed
   account. Verify one active binding and one audit event. Retrying enrollment
   must return the existing link. Do not seed bindings from stored tokens.
6. **Personal access.** Only with explicit activation approval set
   `verified_self_enabled=true` in the private Tracearr configuration.
   Keep `personal_enabled=false` and omit `verified_self_tracearr_build`
   and `verified_self_attestor`. This retains the full server, contract,
   directory and account-detail checks before and after playback retrieval.
   Large requests may fail closed at the existing budget. Do not increase it.

## Real-client acceptance record to collect

Run in separate conversations for each user in ChatGPT and OpenWebUI.
Use individual OAuth for the same registered MCP resource
`https://plexintel.kabolly.com/mcp`. In OpenWebUI choose per-user OAuth with
the existing client registration. A shared bearer and a forwarded email cannot
authorize self access. Each tester signs in directly and retains their own PIN.

* With a second, still-unlinked eligible subject, request personal statistics.
  Require `enrollment_required` and the fixed link with no history. Complete
  the same independent confirmation, then retry once.
* Ask “How much did I watch in the last seven days?” and “Show my watch
  dashboard for the last seven days.” Use these arguments respectively.

  ```json
  {"period":{"last":7,"unit":"days"},"metrics":["playback_count","watch_time_ms"]}
  ```

  ```json
  {"query":{"period":{"last":7,"unit":"days"},"metrics":["playback_count","watch_time_ms"]}}
  ```

* Verify scope self, direct retrieval, correct totals for each corresponding
  account and consistent results for the same subject across clients.
  No viewer or user selector is needed. Reject selectors and non-admin server
  scope without data. Verify service credentials and forged email fail.
* After expiry, check ordinary refresh, original session loss and one
  interactive reconnect. No loop, account change or duplicate enrollment is
  acceptable. Check revocation and entitlement removal with designated test
  access. Confirm administrator server reports and recommendations still work.
  Record host, time, scenario and outcome only. Do not retain tokens, PINs,
  raw requests or viewing records.

## Rollback

1. Set `verified_self_enabled=false`, keep legacy personal access off, disable
   enrollment, drain outstanding requests and verify denial. Remove both
   configuration references and use a guarded restart. Restore the approved
   security-only runtime files if necessary. Verify health, recommendations,
   administrator reporting and the unchanged schedule.
2. Stop pilot issuance, revoke affected grant families, restore the saved
   provider mapping, redirects, grants, bindings and flow assignment. Allow
   five minutes for previously issued access tokens to expire. Reconnect
   clients whose grants were retired.
3. Disable the two optional logins and remove only their added HBA entry.
   For SQL withdrawal run `rollback_reporting.sql` then
   `rollback_enrollment.sql` from `api/db/migrations/optional/ownership/`
   as operator, each with `psql -X -1 -v ON_ERROR_STOP=1 -d plexintel -f FILE`.
   This drops the private verification configuration and retains bindings
   and audit history. Leave 001 in place. Its separate retirement script
   revokes bindings and is outside routine rollback. Preserve pgcrypto and
   revision 1. Never roll back the production security migration for this feature.
