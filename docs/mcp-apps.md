# PlexIntel MCP Apps

## Choosing a poster presentation

For a recent-additions table or cards, call `get_recent_library_additions`, then
`render_recent_library_additions` once with the selected items and days. Only
the render tool references `ui://plexintel/recent-library-additions.html`.
It returns a text summary and structured rows. It does not emit Markdown images
or native image blocks. Its first cell contains the image and title together.
At 660 CSS pixels and below, rows become cards.

A separate native feed remains available through `get_recent_library_additions_native`.
Native image blocks carry no HTML table layout instruction. Neither their placement
nor the rendering of assistant-generated Markdown is under the iframe's control.
The missing initialization could stall an embedded widget but cannot explain a
Markdown renderer's choice of image placement. Tool descriptions and
`openai/widgetDescription` discourage additional galleries. Hosts and models
can still select another tool, instantiate another iframe, repeat content in
the assistant reply, or decline to display the app.

[ChatGPT documents the standard bridge and compatibility aliases](https://developers.openai.com/plugins/build/chatgpt-ui).
[Tool metadata influences selection](https://developers.openai.com/plugins/guides/optimize-metadata)
and [resource metadata controls the component's declared permissions](https://developers.openai.com/plugins/reference).
[OpenWebUI's upstream component](https://github.com/open-webui/open-webui/blob/main/src/lib/components/chat/Messages/MCPApp.svelte)
uses the initialized callback to deliver input and results. The served HTML previously
waited passively for those results. HTTP success at the resource endpoint alone
does not establish browser initialization.

## Bridge contract

The [MCP Apps lifecycle](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
is separate from Python SDK server initialization. The reusable module in
`frontend/mcp-apps/bridge.ts` binds each view's name, normalizer, renderer and
accessible status handler. Future views must provide their own payload validation
and preserve their own authorization boundaries. Only recent additions ships here.

* Register standard handlers and the two OpenAI compatibility paths before
  connecting. A valid global result can render immediately, even on a legacy host.
* Use [App.connect](https://apps.extensions.modelcontextprotocol.io/api/classes/app.App.html)
  for the initialization request, response schema, acknowledgment and timeout.
  The SDK's Transport interface lets us check the parent window, JSON-RPC envelope,
  request ID and selected version before acknowledgment. The SDK currently offers
  one Apps version, `2026-01-26`. Review this guard when upgrading the SDK.
* The initiating message contains no tool or user data. The first parent reply
  pins the origin for subsequent messages. Opaque parent proxies require a wildcard
  target origin and remain bound to the same parent window. This cannot authenticate
  a malicious embedding host. Server authentication, identity checks, scope checks
  and HTTP origin restrictions remain independent.
* Render only normalized tool results. Ignore repeated equivalent data within a
  single frame. A valid empty list, invalid result, cancellation and initialization
  failure are distinct. Keep a valid display if the other path fails. Stop resize
  observation and event listeners at teardown.
* Poster URLs must match the item's canonical HTTPS path and width on the existing
  resource origin. The public poster route uses no widget credential. Missing,
  blocked or failed images use the accessible placeholder. Keep the public base URL
  consistent with the resource CSP. An allowlist permits a request but cannot
  ensure DNS, TLS, proxy access, image availability or a host's additional CSP.
  [OpenWebUI derives its image policy from resourceDomains](https://github.com/open-webui/open-webui/blob/main/backend/open_webui/utils/mcp/apps.py).

## Building and testing on Birch

Use Node 22 or newer with npm in `frontend/`. The widget build is independent
of Vite and writes only the standalone HTML served by the existing resource handler.
Edit the template and TypeScript under `frontend/mcp-apps/`. Keep the generated
HTML with its matching sources. No CDN, server-side Node runtime or new browser
network permissions are needed.

```sh
npm ci
npm run build:mcp-apps
npm run check:mcp-apps
npx playwright install firefox
npm run test:mcp-apps
```

Set `PLAYWRIGHT_FIREFOX_EXECUTABLE_PATH` to a matching Playwright Firefox
executable to reuse a provisioned browser. The tests use opaque sandboxed frames,
a restrictive CSP, synthetic data, intercepted HTTPS posters, an official SDK
AppBridge and a simulated JSON-RPC parent. They require no PlexIntel endpoint.
Use isolated settings and disposable databases for the Python suite, including
`tests/test_mcp*.py`. Never run integration fixtures against the production database.

## Live acceptance and release

On a separately authorized test endpoint, refresh tool discovery in each actual
host. Verify OAuth success, rejection without valid authentication, data retrieval,
one render invocation and the HTML resource. Inspect message methods and ordering
without recording payloads. Verify initialization, first-column image requests,
a real decoded poster, missing-art fallback, mobile cards, one copy of each row
and no timeout or second gallery. Request a native feed separately. Record the
host build and result for each check. A simulated bridge cannot certify a host.

Publish the approved release to GitHub first. Verify the release commit is on
GitHub's `main` branch with a fresh remote check. Record its SHA and build or
extract the release files from that commit before staging anything on Acorn.
After deployment approval, back up the current HTML and
`api/services/mcp_server.py` together, verify the staged build and checksums,
and install both through the normal Acorn release procedure. The tool descriptions
and metadata are Python registration changes, so use the
[guarded backend restart](pipeline-log-recovery.md) and preserve the scheduler.
Refresh cached discovery and resources, verify metadata and repeat smoke checks.
For rollback restore both files from the same backup, repeat the guarded restart,
refresh caches and verify the previous resource and tool behavior. No migration,
frontend SPA deployment or changes to the rollback-only Birch installation are needed.
