# Authentik review for personal reporting

Birch, 30 December 2026. This is an assessment and change proposal. No configuration,
membership, sessions or grants were changed. No live OAuth client was exercised.
Phase C's [candidate mapping](authentik-enrollment.mapping) remains unapplied.

## What survives logout

The existing provider can continue an offline grant after browser logout.
**The current mapping proposal cannot positively classify that refresh.** The installed
provider lacks a documented mapping input that attests to the original interactive
grant after the session disappears. A family identifier alone is insufficient.

Read-only evidence came from the installed Authentik OAuth code on Birch and
aggregate queries in read-only transactions. The installed build was identified
in [Phase C](verified-enrollment.md) as 2026.11.1. No raw token, ID token, secret
or session value was queried.

| Evidence | Consequence |
| --- | --- |
| Provider row | Hashed subject, claims enabled, access lifetime five minutes, refresh lifetime 30 days, rotation threshold one hour, family revocation on reuse off. Code, implicit, hybrid, refresh, client credentials, password and device grants are allowed. |
| Current refresh rows for this provider | Three unexpired and unrevoked grants, three families, zero session references, zero actor references. They cannot be retroactively classified. A missing actor alone proves nothing. |
| `views/authorize.py` lines 421–437 and 497–507, `policies/views.py` | Authorization checks application policy. Its context includes grant, scopes, redirect, challenge and response type. Code creation takes the effective request user, session and login time, with a current-time fallback. The timestamp alone is insufficient. |
| `views/token.py` lines 124–184, 190–279 | Code exchange with offline access creates a family. Refresh checks scopes, claims the grant under a family lock and reissues with the previous user, scopes, authentication time, nullable session and family. A missing session is permitted. Device flow can also mint a family. |
| `models.py` lines 781–796, 980–989 and `events/signals.py` lines 63–74 | Refresh sessions explicitly become null on deletion. The login event lookup reads session storage. A serialized ID-token snapshot exists internally. Its presence does not automatically carry earlier claims to the next token. |
| `id_token.py` lines 96–131, 173–182 and `views/userinfo.py` lines 68–86 | New claims are computed for each issued object. Scope expressions receive the new token, provider, token user and request. The access encoder sets the authorized party. Refresh rotation copies the old nonce, without inheriting the original human classification. |
| `token/refresh_token.py`, `models.py` lines 941–977 and `views/token_revoke.py` | Refresh checks provider, expiry, revocation and active user. The refresh path examined does not repeat application authorization. Revoking a refresh token through the endpoint deletes its family. Revoking an access token alone does not terminate that family. |

The [provider documentation](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/)
and [property mapping documentation](https://docs.goauthentik.io/add-secure-apps/providers/property-mappings/)
describe refresh, rotation and generation of scope claims. I found no supported
expression contract for reading a validated predecessor's original human login
proof. Looking up private rows by request bearer, trusting a client-supplied
flag, using the user's last login or inferring identity from account type would
leave gaps. Database internals are also version dependent.

## Recommendation requiring approval

Keep the existing provider. Test a **grant admission policy** on an isolated
configuration before proposing live activation. The preferred design makes a
versioned scope evidence of admission to a tightly controlled grant family.
It is a proposal, with no assurance yet that every issuance path can enforce it.

1. Restrict the provider to `authorization_code` and `refresh_token`. Verify all
   background clients first. Keep the two existing strict redirects, signing
   key, issuer, subject mode and client registration. Add only the Phase C
   strict form-post enrollment redirect. Keep token exchange disabled. The
   current authorization flow is shared by three providers. Do not edit it
   globally. Use a PlexIntel-only authorization policy or dedicated flow on
   this provider.
2. Require the existing application entitlement **and** a mandatory check at
   authorization, including final code issuance after consent. Preserve the
   current OR between the two groups. Adding another positive binding under
   the current ANY mode would weaken access. Require S256, the exact client
   and callback, active eligible user, same real and effective session user,
   approved login source and matching login event. Reject impersonation,
   delegation, user changes and missing evidence. Fail on policy errors.
3. For offline personal grants, introduce a provider-local scope such as
   `plexintel.self.v1` only after proving the preceding checks cannot be
   skipped. Require both that scope and `plexintel.read`. The installed
   authorize endpoint can default an empty request to all configured scopes.
   Enforce the gate on **every** code path, including empty scope, ambient
   SSO and consent reuse. A requested scope by itself is never proof. Check
   that both clients can request it before changing discovery or credentials.
   The one-time enrollment flow keeps its existing read-only, online scope
   and current-session proof.
4. At cutover, stop issuance briefly, drain outstanding codes and device
   grants, revoke pre-policy refresh families and wait for access JWTs to
   expire. Require a new interactive authorization. Pin an admission epoch
   and reject old or ambiguous grants. Enforce the new policy on the original
   code and verify scope immutability across refresh and rotation. Only the
   token endpoint's validated grant context may emit the signed end-user
   marker. Check enabled grant list, family for refresh, unchanged provider,
   subject and client, active user, lack of delegation and **current**
   application entitlement every time. Reject configuration drift. Test
   rotation at the threshold, duplicate refresh, logout, entitlement loss
   and removal followed by re-addition. Review reuse detection and retry
   grace separately under [RFC 9700 section 4.14](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14).
5. If the issuer cannot prove admission through all paths, leave personal
   refresh unclassified. Seek a supported Authentik facility for an immutable
   family-bound original authorization record, checked and carried forward
   under the rotation lock. Require provider, subject, client, policy version,
   grant type, approved authentication source, time and absence of delegation.
   Do not implement a private ORM workaround in a scope mapping. Until this
   is proven, the Phase C session-bound rule is suitable only for controlled
   reconnect testing.

Remove entitlement and revoke the entire family together, including on
suspected compromise or account recovery. Prevent automatic revival after
re-adding group membership. Normal deactivation deletes grants and refresh
checks active state. Locally verified JWTs can still work until expiration,
up to five minutes here. Suspend or revoke local ownership for immediate
personal denial. Neither a database grant deletion nor issuer logout alone
invalidates a signed JWT in an offline verifier.

Rollback would first disable personal reporting and enrollment, then restore
the prior mapping, app bindings, flow assignment, scope list, redirects and
allowed grants from an operator snapshot. Revoke pilot families and allow
outstanding JWTs to expire. Deleted grants require reconnection. No change
to OpenWebUI, Authentik or credentials is authorized at this checkpoint.

## Clients

A valid browser session can span multiple refreshes. Once its proof is lost,
the Phase C mapping withholds the marker even when the token endpoint
returns success. The first subsequent refresh can therefore require OAuth
reconnection within five minutes of issuance, possibly earlier. This does
not require another Plex PIN for an unchanged active ownership binding.

* ChatGPT receives existing OAuth tool security metadata and a tool-level
  authentication challenge for missing or invalid credentials. The personal
  path also requests reconnection for missing end-user eligibility. Actual
  prompt timing, recovery from a valid but ineligible JWT and dashboard
  rendering require live acceptance. See [OpenAI authentication guidance](https://developers.openai.com/plugins/build/auth).
* [OpenWebUI v0.14.3's OAuth client manager](https://github.com/open-webui/open-webui/blob/v0.14.3/backend/open_webui/utils/oauth.py#L1141-L1171)
  refreshes when forced, expiry is missing or five minutes remain. A
  five-minute access lifetime can cause refresh on the very next lookup.
  This is a versioned source finding, not proof of the running client's
  version, settings or actual reconnect UI. Use individual OAuth. A static
  OAuth client registration can still obtain per-user tokens. A shared bearer
  and forwarded email cannot qualify. See [OpenWebUI MCP authentication](https://docs.openwebui.com/features/tools/mcp/).
* The shared registration does not distinguish the two hosts by client ID.
  Phase C saw both using code flow. Acceptance requires actual per-user
  issuance, logout, reconnect, refresh, rotation and consent testing on each.

## Separate administrative privilege assessment

The application has two enabled, positive, non-expiring group bindings in
ANY mode, with no user or policy bindings. Neither group is a superuser
group. The counts below use active users only. No names or IDs are included.

| App membership | Direct members | Effective members | Also direct superusers | Inherited only |
| --- | ---: | ---: | ---: | ---: |
| First group | 1 | 1 | 0 | 0 |
| Second group | 4 | 4 | 4 | 0 |
| Distinct total | 5 | 5 | 4 | 0 |

The one superuser group has six active direct members system-wide. The
application's four overlapping users belong to it separately. There were no
group parent edges or group-source connection rows. The recursive check
followed child to parent as in `core/models.py` (`all_groups`, `is_superuser`)
and group policy matching in `policies/engine.py`. See also
[Authentik group management](https://docs.goauthentik.io/users-sources/groups/manage_groups/).
Six retained group update events in the last 60 days lacked a top-level
reason. These events do not establish the rationale for any specific grant.
Direct assignment is established. The human intent and each person's
administrative duties are unknown.

Superuser access is unnecessary for these application bindings. Keep the
two app groups unchanged. Have the system owner identify the required
identity administrators and a tested recovery route. For each other account
review unrelated duties, substitute scoped roles where needed and remove
only its separate superuser membership under a new approval. Test ordinary
application access and denial of provider, mapping, group and key changes
after each step. Audit and revoke privileged sessions or grants as needed.
Keep identity administration separate from PlexIntel reporting administration.
