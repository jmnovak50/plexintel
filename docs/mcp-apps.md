# PlexIntel MCP Apps

## Choosing a poster presentation

For a recent-additions table or cards, call `get_recent_library_additions`, then
`render_recent_library_additions` once with the selected items and days. Only
the render tool references `ui://plexintel/recent-library-additions.html`.
It returns a text summary and structured rows. It does not emit Markdown images
or native image blocks. By default its first cell contains the image and title together,
and rows become cards at 660 CSS pixels and below.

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

## Configuring a view

The previous renderer accepted only identity, title, episode details, year,
addition time and artwork. It always drew four cells and showed the date only.
The existing Python SDK 2.4.1 registration, Apps SDK 2.2.0 bridge, legacy OpenAI
listeners, CSS themes and poster proxy remain in use. The renderer now accepts
every field from the recent library query.

### Example calls

These examples use the JavaScript MCP client method to show the actual argument
objects. Only the objects are sent as tool arguments. Keep the full records from
the first call. Apply filters and limits at retrieval time. For example, remove
`media_type` to include TV, or omit `presentation` for the original display.

```js
const result = await client.callTool({
  name: "get_recent_library_additions",
  arguments: { media_type: "movie", days: 7, limit: 10 }
})
if (result.isError || !result.structuredContent) throw Error("Retrieval failed")
const { items, days } = result.structuredContent
const render = presentation => client.callTool({
  name: "render_recent_library_additions",
  arguments: { items, days, presentation }
})

const selection = {
  title: "New movies",
  subtitle: "Most recently added first",
  layout: "table",
  columns: [
    { field: "poster_url", size: "small" },
    { field: "title", format: "title_year" },
    { field: "rating", precision: 1, align: "right" },
    { field: "duration", label: "Runtime" },
    { field: "added_at", format: "date" }
  ],
  sort: { field: "added_at", direction: "desc" }
}
await render(selection)
```

On a later turn, “Add the summary and the time in Chicago” can reuse those
records and update the selection in one call.

```js
await render({
  ...selection,
  timezone: "America/Chicago",
  columns: [
    ...selection.columns.slice(0, -1),
    { field: "summary", size: "large", wrap: true },
    { field: "added_at", format: "datetime", label: "Date & time added" }
  ]
})
```

A separate request for compact episode cards can use the following presentation
with episode records. The widget renders the supplied order unchanged.

```json
{
  "layout": "cards",
  "columns": [
    {"field": "poster_url"},
    {"field": "title", "format": "series_title"},
    {"field": "episode_number", "format": "episode"},
    {"field": "summary", "truncate": 180},
    {"field": "added_at", "format": "time"}
  ]
}
```

The assistant should carry forward the user's choices. If the records are no
longer available, retrieve them again with the same filters. Avoid extra tables,
poster tools, external searches and invented values. Keep the reply brief.
The render tool performs no library query. It validates the supplied values
and cannot attest that an assistant copied every value faithfully. A host may
open a new iframe for a later call. The bridge handles updates within one
frame but cannot replace older conversation turns.

### Wire contract

`get_recent_library_additions` still accepts optional `media_type`, `days` and
`limit` and returns `media_type`, `days`, `count` and `items`.
`render_recent_library_additions` requires `items` and accepts optional positive
`days` and optional `presentation`. Its structured result includes the rows,
count and days, plus the validated presentation when supplied. Its only content
block is a short text summary. Column visibility is a display choice. Fields
omitted from the view are still in the tool result.

| Field | Wire value | Supported formats in default-first order |
| --- | --- | --- |
| `rating_key` | Required positive integer for rendering | integer |
| `title` | Required string | text, title_year, series_title |
| `media_type` | Required string | text |
| `poster_url` | Optional canonical URL generated by the renderer | image |
| `show_title` | Nullable string | text |
| `season_number`, `episode_number` | Nullable integers | integer, episode |
| `year` | Nullable integer | integer |
| `summary` | Nullable string | long_text, text |
| `rating` | Nullable number | decimal, percent |
| `duration` | Nullable integer milliseconds | duration, integer |
| `duration_formatted` | Nullable string | text |
| `genres`, `actors`, `directors` | Nullable comma-separated strings | list, text |
| `added_at`, `changed_at` | Nullable ISO 8601 timestamps | date, time, datetime |

* Omit `columns` for the combined poster/title with episode details, media type,
  year and date. Otherwise provide 1–24 ordered objects with a required `field`.
  Include `poster_url` explicitly to display artwork. Duplicate field/format
  pairs are invalid. Different formats may show date and time separately.
* Optional `title` and column `label` take 1–100 characters. `subtitle` allows
  up to 240. The default `layout` is `table`. Choose `cards` for all widths.
  Default `responsive` is `cards` at 660 CSS pixels and below. Choose `scroll`
  to retain the table on narrow screens. Wide tables scroll inside the widget.
* `show_posters: false` hides default artwork and conflicts with an explicit
  poster column. `poster_size` defaults to `medium`. Column `size` overrides the
  image size or sets a text width preference. Both accept `small`, `medium` and
  `large`. `align` accepts `left`, `center` or `right`. `wrap` defaults to true.
  `truncate` limits text to 1–2000 characters before an ellipsis.
* Numeric `precision` accepts 0–6 decimal places. Decimals default to one place
  and percentages to zero. Percent is for ratios where 1 means 100%. Use decimal
  for ordinary Plex ratings. The widget never guesses a rating scale.
  Duration displays HH:MM:SS. Display rounding leaves the underlying data intact.
  Missing values use an em dash. A missing poster gets an accessible placeholder.
* Optional `sort` takes a registered `field` and `direction` of `asc` (default)
  or `desc`. Sorting affects only the returned page, keeps nulls last in both
  directions and preserves input order for ties. Without it, query order stands.
  Row identity uses the rating key, so episodes from a series stay distinct.

### Timestamp semantics

`api/services/metadata_ingestion.py` writes epoch seconds using `TO_TIMESTAMP`.
The `library.added_at` column in `create.sql` stores a timestamp without a time
zone. PostgreSQL casts it to the ingestion session's wall clock. The current
`library_catalog_v` aliases this same column as `changed_at`, so it cannot
establish an independent edit time.

The MCP retrieval path reads `current_setting('TimeZone')` in the same query,
following the library statistics convention. It attaches the corresponding
offset to unambiguous local values and preserves microseconds. This assumes
ingestion and retrieval used the same session timezone. Historical zone changes
cannot be reconstructed from this column. REST and the native feed retain their
existing serialization.

The default display uses the supplied calendar and clock with `en-US` formatting.
Set `timezone` to an IANA identifier and `locale` to a language with optional
script and region. A timestamp column can override the view's timezone. Any
column can override locale. For example, `2026-12-26T01:40:00Z` with
`America/Chicago` renders as Dec 25, 2026, 7:40 PM. Browser Intl data determines
localized punctuation and zone support.

During a repeated fall-back hour two instants can produce the same stored
wall time. For those values, nonexistent local times, unsupported storage zones
and legacy values without offsets, retain the wall time. When conversion was
requested, show “local, offset unknown”. Compare wall clocks if a timestamp
sort includes any such value. Otherwise compare instants down to microseconds.
The shared SPA parser assumes UTC for some other columns, so only its zone
validator is reused here.

### Extension and security boundaries

The reusable Python models live in `api/services/mcp_presentation.py`.
`RecentAdditionRenderItem` extends `RecentLibraryItem` with a strict key and
poster validation. `api/resources/recent_addition_fields.json` supplies the
discovery enum, labels and permitted formats to both Python and the bundled
widget. The browser validates presentation again with Zod. It builds elements
with text nodes and uses predefined sizing rules. No arbitrary style, expression,
URL, template or executable option is accepted. The only images allowed are
canonical HTTPS poster URLs for each record, with the existing width and CSP.

Future datasets can bind their own field registry to `Presentation`, supply a
row schema, stable key function, image policy, predefined composites and default
columns to `presentation.ts` and `table.ts`, then connect through `bridge.ts`.
Each dataset remains responsible for authorization and data minimization.
No other tool is migrated by this change.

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

On an authorized endpoint, refresh discovery in ChatGPT and OpenWebUI. Record
the host version and test each host independently on desktop and mobile.

1. Sign in and ask “Show the past seven days of Plex additions with posters.”
   Verify a retrieval and one render, with the default combined title cell.
   Check for initialization, acknowledgment and tool result in a standard
   host. Record legacy globals separately if used. Check for no timeout.
2. Ask “Show only movies with poster, title, rating, runtime and date added
   in that order.” Check the filter, one row per film, real decoded poster
   images from the approved origin, accessible missing artwork and no external
   gallery. Inspect message methods without recording private payloads.
3. Ask “Add the time in America/Chicago and include summaries.” Check the
   existing fields remain, compare the time with an offset-bearing result
   and confirm long summaries wrap. Check that the assistant avoids a second
   table. Try an explicit sort, alternate labels, mobile cards and a wide
   scrollable table in both themes.
4. Test empty results, multiple episodes, a separate native poster feed and
   a client that omits presentation. A simulated host cannot certify a live host.

Publish the approved release to GitHub first. Verify the exact commit on
GitHub's `main` with a fresh remote check. Rebuild and compare the widget
from that commit on Birch. After deployment approval, check Acorn for revision
and file drift, including the previously deployed two-file overlay. Preserve
the original contents, permissions and absence of each of these runtime paths.

* `api/services/agent_tool_service.py`
* `api/services/mcp_server.py`
* `api/services/mcp_presentation.py`
* `api/resources/recent_addition_fields.json`
* `api/resources/recent_library_additions.html`

Stage the matching files and checksums. Verify scheduler state, idle jobs,
database and predictive state, then install this set using the existing lock
and [guarded backend restart](pipeline-log-recovery.md). Verify health, OAuth
discovery and denial, authenticated retrieval and rendering, all tool schemas,
resource bytes, CSP, native images and preserved state. Refresh host caches.

On failure restore the saved set, removing only newly introduced files that
were absent and still match this release. Repeat the guarded restart, verify
the original resource and metadata and repeat health, authentication, native
poster and state checks. No schema change, SPA deployment, new runtime dependency
or infrastructure update is needed.
