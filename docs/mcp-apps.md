# PlexIntel MCP Apps

## Choosing a private visual query

Use a single visual call for a dashboard, chart, ranked list or interactive recommendation page.
The two original get tools remain available to clients that need data or plain text.
The server still exposes both MCP mount paths. The 17 tools include three with UI resources.

| Tool | Static resource | Data contract |
|---|---|---|
| `show_watch_statistics` | `ui://plexintel/watch-statistics-v1.html` | `watch-dashboard/1` contains the query, validated presentation and the service's `watch-statistics/1` report |
| `show_recommendations` | `ui://plexintel/recommendations-v1.html` | `recommendations/1` contains query options, presentation, source, count and projected recommendations |
| `render_recent_library_additions` | `ui://plexintel/recent-library-additions.html` | Existing items, count, optional days and presentation |

Each private tool calls the existing authenticated service. A short text block accompanies
`structuredContent`. Clients without Apps support can display those values directly. A client
that discards structured results gets only the short summary. Do not automatically query
again, call a separate poster tool or repeat a rendered report in the assistant reply.

### Analytics

Pass an existing `get_watch_statistics` input object under `query`. Only explicit server
requests use server scope. Server authorization checks the mapped JWT user and current
administrator status before contacting Tracearr. Only an administrator can use a verified
`viewer` filter. [Verified self reports](verified-personal-reports.md) require individual OAuth,
one-time linking and the separate enablement gate. They remain off in production. Never retry a
denial as a server request or rebuild totals from legacy history.

```json
{
  "query": {
    "scope": "server",
    "period": {"last": 72, "unit": "hours"},
    "timezone": "America/Chicago",
    "compare": "previous_period",
    "metrics": ["playback_count", "watch_time_ms", "active_users", "average_engagement"],
    "breakdowns": [
      {"id": "days", "dimensions": ["day"]},
      {"id": "clients", "dimensions": ["platform"]},
      {"id": "viewers", "dimensions": ["user"], "sort": {"metric": "watch_time_ms"}}
    ]
  },
  "presentation": {
    "sections": [
      {"type": "kpi", "metrics": ["playback_count", "watch_time_ms", "active_users"]},
      {"type": "time_series", "breakdown": "days", "metric": "watch_time_ms"},
      {"type": "distribution", "breakdown": "clients", "metric": "playback_count", "orientation": "vertical"},
      {"type": "ranked", "breakdown": "viewers", "metric": "watch_time_ms"},
      {"type": "table", "breakdown": "clients", "metrics": ["active_users", "average_engagement"]}
    ]
  }
}
```

* Omit presentation for totals plus a view of each requested group. Otherwise specify
  1–8 ordered sections. KPI cards and tables accept ordered `metrics`. Only totals support
  comparisons. Set `comparison` to false to hide them. Enable `query.compare` before
  requesting them. A breakdown table includes the selected dimensions in query order.
* Bar and distribution charts use the returned measure for each group. Choose `bar`
  or `distribution` with horizontal (default) or vertical orientation. A `time_series`
  requires one unsorted time dimension. Gaps never count as zero. Focus a point to
  read its value or expand the data table. Ranking requires a service sort on that
  metric before limiting. A combined movie and show report can request two ranked
  groups with dimensions `["media_type","item"]` and `["media_type","series"]` and
  the corresponding section `category` of `movies` and `series`. These display subsets
  of the returned groups. A truncated list may omit entries even within a category.
* Set `source_position` to `header` or `footer`. Use `expand_definitions` and
  `expand_coverage` to open those disclosures by default. The exact window and
  runtime coverage remain visible.
* Use the reporting timezone for bucket boundaries. Section precision accepts 0–6
  decimal places. Durations represent recorded milliseconds. Average engagement is a
  fraction. Its difference displays in percentage points and the service supplies the
  relative change in percent units. Missing data, undefined changes, unknown runtime
  coverage and open plays retain distinct indicators. Only verified friendly names
  appear for authorized admins. Never equate unmapped numbers across reports.
* The dashboard and each section accept `duration_format`. The default `human`
  displays 13h 23m. Other choices are `hms`, `minutes`, `decimal_hours`, `days`
  and `exact` (milliseconds). The service sorts numerically before display rounding.
* The [historical guide](historical-analytics.md) covers lifetime, comparisons,
  viewer rankings and natural language examples. The same execution protections
  apply to both tools. Five breakdowns and 100 displayed groups per breakdown
  are supported within a 128 KiB structured response. For `watch-preparing/1`, show the
  preparation state and let a capable widget retrieve the report. The SDK
  calls only `show_watch_statistics` with `prepared_only:true` through the
  host. Preserve the query and presentation. Never send rows or a report ID.
  With no negotiated tool support, repeat the original request manually after
  a few minutes. See [host behavior](historical-analytics.md#host-behavior).

### Predictive recommendations

```json
{
  "view": "movies",
  "limit": 25,
  "order_by": {"field": "score", "direction": "desc"},
  "presentation": {
    "layout": "table",
    "columns": [
      {"field": "poster_url"}, {"field": "title"}, {"field": "rank"},
      {"field": "year"}, {"field": "score", "precision": 1}, {"field": "why"}
    ]
  }
}
```

Omit `user` for the authenticated viewer. Only an administrator may request another user.
Supported views are movies, episodes, shows, seasons and all. Compatible media type aliases
and min_score/max_score filters work as in the existing query. The default count is 25,
with a range of 1–250. Global `order_by` accepts score, year, title or media_type before
limiting. Default order is descending score with rating-key tie-breaking. Local sorting
changes the order of the returned selection only. Rank remains the server position.

The shared columns also support `summary`, `genres`, `duration`, `media_type`, `scored_at`,
`title_traits`, `taste_match` and `explanation`. Include `why` for expandable evidence.
The percentage is the original prediction formatted for display. Shows and seasons use
existing eligible episode rollups. Title Traits are selected SHAP-derived media associations.
Taste Match uses only the existing factual display text. Legacy text is labeled separately.
None establishes causality or a contribution percentage. Missing evidence stays unavailable.
The visual query projects optional details only when selected. Its structured response
has a 1 MiB ceiling. Images load lazily. The view adds up to 25 rows per batch from the
same response and changing layout preserves the loaded elements.

### Follow-ups and privacy

A conversational change is a new service request. For watch analytics send the previous
result's `query` and `presentation` fields only. For recommendations spread the query fields
at the top level and include `presentation`. Edit just the requested options. For example,
keep the `clients` breakdown ID while replacing platform with device, add a previous-period
comparison, remove duration from the selected columns, append summary or why, or set
`layout` to `cards`. Preserve limits, filters, scope, ranking, timezone and period.
If prior options are unavailable, ask for the missing constraints. The host supplies this
continuity. The server stores no conversation or result and checks authorization anew.
A rolling period moves with time and the library or predictions can change between calls.

Both private apps accept tool results only through the host. Resource reads contain static
code. No render API accepts private rows, scores or handles. The analytics app requests
no external resources and the recommendation app allows only canonical PlexIntel posters.
Neither app makes data API requests. The host receives the authorized structured data.
A replacement input, failed result, cancellation or teardown clears private content when
the host signals that event. Standard delivery takes priority over later legacy data.
Clearing the current frame cannot erase transcripts, screenshots, cached result payloads
or other frames retained by a host. An embedding host controls its own delivery and display.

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
The two private queries share this bridge and use their own typed result validators.

## Bridge contract

The [MCP Apps lifecycle](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
is separate from Python SDK server initialization. The reusable module in
`frontend/mcp-apps/bridge.ts` binds each view's name, normalizer, renderer and
accessible status handler. Future views must provide their own payload validation
and preserve their own authorization boundaries.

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
  failure are distinct. Recent additions keeps a valid result if another path fails. Stop resize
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

5. On each host, use a signed-in administrator to compare server-wide 72-hour
   totals with the authorized data tool over identical exact boundaries. Check daily
   watch time, viewer ranks, a platform-to-device follow-up and a 32-day query
   within the resource budgets. Verify ordinary users cannot access the same
   report and personal analytics remain disabled.
6. Verify 25 eligible movies, unchanged scores, lazy posters and a single widget.
   Add summaries, switch to cards and expand evidence for the first rank. Check
   mobile wrapping, the visible count and client behavior for a 250-item request.

7. Ask “Show server-wide lifetime watch time by month and a viewer leaderboard.”
   For a cold preparation, record the negotiated host capabilities, status,
   automatic retrieval or manual fallback, and whether host approval is required.
   Check Stop checking and retry. Change to year to date, then use a custom range.
   Confirm no stale rows survive replacement or denial. Compare the exact same
   intervals and record the observation times. Do not capture private payloads.

Follow the [historical release and recovery procedure](historical-analytics.md#release-and-recovery)
for the 17-tool historical release, including the optional viewer migration.

### Earlier rollout from 15 to 17 tools

The following file list and rollback target apply only to the original
dashboard and recommendation rollout. Publish the approved release to GitHub first. Verify the exact commit on
GitHub's `main` with a fresh remote check. Rebuild and compare the widget
from that commit on Birch. After deployment approval, check Acorn for revision
and file drift, including the previously deployed analytics and presentation overlay. Preserve
the original contents, permissions and absence of each of these runtime paths.

* `api/services/agent_tool_service.py`
* `api/services/mcp_server.py`
* `api/services/mcp_dashboard.py`
* `api/services/mcp_recommendations.py`
* `api/resources/recommendation_fields.json`
* `api/resources/watch_statistics.html`
* `api/resources/recommendations.html`
* `api/resources/recent_library_additions.html`

Stage the matching files and checksums. Verify scheduler state, idle jobs,
database and predictive state, then install this set using the existing lock
and [guarded backend restart](pipeline-log-recovery.md). Verify health, OAuth
discovery and denial, authenticated retrieval and rendering, all tool schemas,
resource bytes, CSP, native images and preserved state. Refresh host caches.

On failure restore the saved set, removing only newly introduced files that
were absent and still match this release. Repeat the guarded restart, verify
the original 15 tools, resource and metadata and repeat health, authentication, native
poster and state checks. No schema change, SPA deployment, new runtime dependency
or infrastructure update is needed.
