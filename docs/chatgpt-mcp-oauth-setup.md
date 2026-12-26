# ChatGPT MCP OAuth Setup

PlexIntel is the OAuth resource server; Authentik remains the authorization server. PlexIntel does not provide login, consent, client registration, authorization, or token endpoints.

## Public endpoints

- Canonical MCP Streamable HTTP: `https://plexintel.kabolly.com/mcp`
- Protected-resource metadata: `https://plexintel.kabolly.com/.well-known/oauth-protected-resource`
- Compatibility metadata: `https://plexintel.kabolly.com/.well-known/oauth-protected-resource/mcp`

Both metadata URLs return the same resource, authorization-server issuer, and scopes.

## PlexIntel settings

Enter these in the PlexIntel admin settings interface:

```text
mcp.enabled = true
mcp.auth_mode = jwt_or_static
mcp.oauth.resource_url = https://plexintel.kabolly.com/mcp
mcp.oauth.audience = https://plexintel.kabolly.com/mcp
mcp.oauth.required_scopes = plexintel.read
mcp.oauth.issuer_url = https://auth.kabolly.com/application/o/plexintel-chatgpt/
mcp.oauth.email_claim = email
```

Keep the existing `mcp.api_key` and `mcp.trusted_user_email_header = X-OpenWebUI-User-Email` for OpenWebUI. The issuer must exactly match the access token's `iss`, including its trailing slash. The slashless audience/resource must appear in `aud`; and `scope` (or `scp`) must contain `plexintel.read`. The canonical MCP HTTP endpoint is also slashless; `/mcp/` remains accepted for backward compatibility without redirecting.

## Authentik work outside this repository

Create a dedicated OAuth/OIDC provider and application for ChatGPT. It must:

- expose OAuth or OIDC discovery and JWKS below the configured issuer;
- support authorization code with PKCE (`S256`);
- allow the exact ChatGPT callback shown on the ChatGPT app-management page—copy it there rather than guessing it;
- grant `plexintel.read` separately from identity scopes such as `openid`, `email`, and `profile`;
- put the user's email in the configured email claim;
- accept ChatGPT's `resource=https://plexintel.kabolly.com/mcp` on authorization and token requests;
- copy that resource into the JWT access token's `aud` claim;
- support a ChatGPT-compatible client registration/identification option (preconfigured client, CIMD, or DCR) and advertise compatible token endpoint authentication methods.

The last two items must be verified against the Authentik version in production. PlexIntel cannot make Authentik copy the OAuth `resource` parameter into `aud`.

## Connect from ChatGPT Developer Mode

1. In ChatGPT on the web, enable Developer mode under **Settings → Security and login**.
2. Open app/plugin management, create a developer-mode app, and enter `https://plexintel.kabolly.com/mcp` as the remote MCP URL.
3. Select **Mixed Authentication** and the client-identification method configured in Authentik.
4. Copy ChatGPT's displayed callback URL into Authentik's redirect-URI allowlist.
5. Invoke a protected tool, complete Authentik login/consent when prompted, then refresh the app's tools.
6. Confirm all advertised tools appear as read-only and request `plexintel.read`. The [watch statistics build](tracearr-watch-statistics.md) adds a fifteenth tool. Personal statistics require separately reviewed account mappings.

PlexIntel intentionally permits unauthenticated MCP `initialize`, the required initialized notification, and `tools/list`. These responses contain only server capabilities, instructions, and tool names, descriptions, schemas, annotations, and OAuth metadata—never PlexIntel user or library data. Every listed data tool advertises OAuth with `plexintel.read`, and authentication is enforced before its handler can access PlexIntel services or the database.

ChatGPT may therefore finish initial plugin creation without opening Authentik. OAuth linking can begin when ChatGPT first invokes a protected tool and receives its tool-level `mcp/www_authenticate` challenge. Keep ChatGPT's callback registered in Authentik using **Strict** redirect-URI matching.

## Verify discovery and challenges

```bash
curl -i https://plexintel.kabolly.com/.well-known/oauth-protected-resource
curl -i https://plexintel.kabolly.com/.well-known/oauth-protected-resource/mcp
curl -i -X POST https://plexintel.kabolly.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

The metadata responses must be JSON, never SPA HTML. The canonical `/mcp` request and backward-compatible `/mcp/` request must both reach the same MCP transport without redirecting. Use a stateful MCP client for the discovery sequence so it sends `initialize`, `notifications/initialized`, and `tools/list` according to the negotiated protocol. Those discovery operations must succeed without authentication.

An unauthenticated `tools/call` must return an MCP tool error whose `_meta["mcp/www_authenticate"]` contains a challenge resembling:

```text
Bearer resource_metadata="https://plexintel.kabolly.com/.well-known/oauth-protected-resource", scope="plexintel.read", error="insufficient_scope", error_description="Sign in to PlexIntel to continue"
```

With a short-lived test access token (do not save or paste it into documentation):

```bash
curl -i -X POST https://plexintel.kabolly.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H "Authorization: Bearer $PLEXINTEL_TEST_ACCESS_TOKEN" \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

## MCP 2.4.1 discovery contract

Inspect the **raw JSON-RPC response** to `tools/list`. Each entry in
`result.tools` must carry the configured OAuth scopes at the top level. For
the configuration above, the expected field is
`"securitySchemes":[{"type":"oauth2","scopes":["plexintel.read"]}]`.
There is no anonymous scheme or duplicate under `_meta`. Widget metadata
stays under `_meta`. The OAuth challenge belongs to the protected tool's
error result.

OpenAI's [authentication guide](https://developers.openai.com/plugins/build/auth)
shows per-tool declarations under `_meta`. Its [reference](https://developers.openai.com/plugins/reference)
describes that location as a compatibility mirror. These examples support
using the mirror but do not establish that removing the existing top-level
field preserves account linking across clients. PlexIntel retains its tested
wire format. The descriptor advertises policy. The access-control middleware,
tool call guard and user resolver enforce it.

The [SDK migration guide](https://py.sdk.modelcontextprotocol.io/v2/migration/)
explains why extra fields disappear on both the server and typed clients.
An extended tool can serialize by itself, but the standard list model uses
the declared tool fields. Even if a custom list preserves the field, the
[2.4.1 server runner](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.1/src/mcp/server/runner.py)
validates core results again against the protocol version. The server's
`describe_tool_security` middleware awaits that validation and adds the
extension to each resulting descriptor before JSON-RPC encoding. It leaves
other methods, protocol envelopes and HTTP bodies alone. This public middleware
API is provisional. Recheck raw discovery after every SDK upgrade.

The SDK generates shorter schemas by default. PlexIntel uses the registered
argument and result models to retain the original Pydantic titles, constraints,
defaults and nested definitions. The widget declares its structured response
through `Annotated[CallToolResult, RecentAdditionsRenderResponse]`. The FastAPI
lifespan enters the SDK's Starlette lifespan once per start, and releases the
app on shutdown. Do not start a second session manager.

### Offline qualification on Birch

On 2026-12-23, Python 3.13.5 with MCP and mcp-types 2.4.1 produced the following
results using synthetic requests through the in-process ASGI mount. The
first row captures the mechanical port with the old discovery logic. The
1.29.0 comparison used the original handler signatures and response models
from `fb1e3f0`. No production traffic was sampled.

| Raw discovery | Tools | Top-level OAuth declarations | Output schemas |
|---|---:|---:|---:|
| 2.4.1 before the discovery fix | 14 | 0 | 9 |
| 2.4.1 with MCP middleware | 14 | 14 | 9 |

The regression tests in `tests/test_mcp_server.py` check both mount paths,
the 2025-11-25 handshake and 2026-07-28 discovery, authenticated and anonymous
metadata, OAuth errors, cross-user denial, widget HTML and native image bytes.
Use the [offline test settings](restoration-defect-closure.md#regression-evidence)
in an isolated environment without a live dotenv file, credentials, network
access or database opt-ins. Run `tests/test_mcp*.py tests/test_library_stats.py`
first, then the complete `tests/` directory. Mock schema initialization,
schedulers and workers when exercising the application lifespan.

The focused run passed 98 tests and 50 subtests with six skips. The full
run passed 1,584 tests and 130 subtests with 572 skips. All skips required
opt-in database fixtures. Both runs had zero failures. The full suite emitted
one existing FastAPI `ORJSONResponse` deprecation warning in the recommendations
route tests.

Before deployment, separately qualify real ChatGPT linking and rendering,
Open WebUI, the proxy and the issuer's JWKS endpoint. [PyJWT 2.15.1](https://pyjwt.readthedocs.io/en/stable/changelog.html)
rejects JWKS redirects.

### Error handling

An HTTP exception from a service can carry arbitrary text or structured data.
The MCP adapter returns known input corrections, fixed lookup guidance or
the standard HTTP reason phrase. For example, an unsupported recommendation
view returns the valid choices without repeating the supplied value.
The internal library statistics route uses the same policy. These tool
failures return HTTP 200 with `result.isError` set to true. Authentication
challenges remain separate.

For unexpected failures, look up the incident ID in the backend error log.
The MCP entry records the tool, status if available, exception class and stack
locations. The adapter omits raw exception messages, source lines and locals.
The statistics route and the MCP adapter share the REST incident ID when
the route has already sanitized an exception. The regression tests inject
private markers into strings, objects and unexpected exceptions and check
both the raw response and captured logs.

### Widget request sizes

The [1.29.0 HTTP handler](https://github.com/modelcontextprotocol/python-sdk/blob/v1.29.0/src/mcp/server/streamable_http.py)
read the body without an equivalent SDK limit. [2.4.1 transport security](https://github.com/modelcontextprotocol/python-sdk/blob/v2.4.1/src/mcp/server/transport_security.py)
rejects requests over 4 MiB before tool dispatch. This applies to inbound
JSON, including unused metadata. It does not bound outgoing image content.
The default remains unchanged.

Synthetic UTF-8 JSON-RPC calls on Birch used episode titles, series and episode
numbers, dates and either a canonical poster URL or expanded catalog metadata.
Expanded rows included a 980-character summary, cast, genre, director, rating,
duration and change time. Successful calls returned the requested item count.

| Items | Widget fields only, bytes | Expanded catalog rows, bytes |
|---:|---:|---:|
| 50 (default fetch) | 15,194 | 75,144 |
| 500 | 151,296 | 750,796 |
| 1,000 | 302,571 | 1,501,571 |
| 2,000 | — | 3,004,121 |
| 3,000 | — | 4,506,671 (413) |
| 10,000 | 3,034,521 | — |
| 15,000 | 4,557,271 (413) | — |

Buffered and streamed requests succeeded at 4,194,304 bytes and returned
HTTP 413 at 4,194,305 bytes on both mount paths. There is ample room for
the default fetch and the 1,000-item examples. There is no fixed safe row
count. For an oversized request, send only the fields in the render tool's
input schema or split the selection. Real client and proxy limits may be lower.

### Dependency resolution at the MCP migration commit

These historical measurements describe `3dc7eb1`. See the subsequent
[Python dependency qualification](python-dependency-qualification.md)
for the current manifests, runtime checks and deployment gates.

On 2026-12-23, pip 26.3.1 dry runs with `--ignore-installed` on Linux aarch64
resolved all explicit pins under the conditions below. No package was installed
into the development environment during these checks.

| Environment | Python | FastAPI | Starlette | Pydantic | Evidence |
|---|---|---|---|---|---|
| Birch `plexenv` | 3.13.5 | 0.168.4 | 1.11.2 | 2.14.4 | Offline regressions and `pip check` |
| `requirements.runtime.txt` | 3.11.2 and 3.13.5 | 0.129.0 | 0.52.1 | 2.12.5 | PyPI wheels, 48 packages |
| `requirements.txt` | 3.13.5 | 0.135.3 | 1.0.0 | 2.12.5 | PyPI plus PyTorch CPU wheels, 123 packages |

All three used MCP 2.4.1 and PyJWT 2.15.1. Only 3 of 14 runtime pins and
30 of 122 full manifest pins matched Birch. The latter included 75 different
versions and 17 packages absent from Birch. PyPI alone cannot supply
`torch==2.11.0+cpu`. The successful full dry run used
`--find-links https://download.pytorch.org/whl/cpu/torch/` and allowed source
metadata for `pip-review==1.3.0`. Birch ran with torch 2.16.0+cpu and
XGBoost 3.5.0. The MCP commit deferred broader dependency qualification.

## Troubleshooting

| Symptom | Check |
|---|---|
| Wrong issuer / `401` | JWT `iss` must exactly match the dedicated provider issuer, including the trailing slash. |
| Wrong audience / `401` | JWT `aud` must contain exactly the configured audience/resource; Authentik must propagate ChatGPT's `resource`. |
| Missing scope / `403` | Grant `plexintel.read`; identity scopes alone are insufficient. |
| Valid token but user tools fail | JWT email is not mapped in `users.plex_email`; sync the Plex email. A trusted header cannot replace JWT identity. |
| Metadata URL returns SPA HTML | Deploy the backend route before the root static mount and ensure the reverse proxy sends `/.well-known/*` to PlexIntel. |
| ChatGPT never opens linking UI | Check protected-resource JSON, each tool's OAuth `securitySchemes`, and tool errors for `_meta["mcp/www_authenticate"]`. |
