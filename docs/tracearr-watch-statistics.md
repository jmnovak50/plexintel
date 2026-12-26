# Watch statistics through PlexIntel MCP

Phases 2 and 3 add `get_watch_statistics` to the existing MCP server. The [assessment](tracearr-analytics-assessment.md) explains the source selection. This implementation reads Tracearr public v2 history on demand. There is no background sync, schema migration, replacement of Tautulli or change to training. The original `get_watch_history` still returns individual legacy records with the same IDs, filters, offsets and 50% engagement rule.

## How to use it

For a server report, an OAuth administrator can send one `tools/call`. All example data in this guide is synthetic.

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "get_watch_statistics",
    "arguments": {
      "scope": "server",
      "period": {"last": 72, "unit": "hours"},
      "timezone": "America/Chicago",
      "metrics": ["playback_count", "watch_time_ms", "active_users", "unique_items", "movie_plays", "episode_plays"],
      "breakdowns": [
        {"id": "viewers", "dimensions": ["user"]},
        {"id": "types", "dimensions": ["media_type"]},
        {"id": "timeline", "dimensions": ["day"]},
        {"id": "clients", "dimensions": ["platform"]},
        {"id": "popular", "dimensions": ["item"], "limit": 10, "sort": {"metric": "playback_count", "direction": "desc"}}
      ]
    }
  }
}
```

An illustrative excerpt from `result.structuredContent` follows. Check `isError` and read `coverage` before presenting a result.

```json
{
  "version": "watch-statistics/1",
  "source": "Tracearr public v2 history",
  "scope": "server",
  "timezone": "America/Chicago",
  "current": {
    "start": "2026-02-01T12:00:00.000Z",
    "end_exclusive": "2026-02-04T12:00:00.000Z",
    "page_traversal_complete": true,
    "open_plays": 0,
    "totals": {
      "values": {
        "playback_count": 5, "watch_time_ms": 9000000, "active_users": 2,
        "unique_items": 4, "movie_plays": 2, "episode_plays": 3
      },
      "plays": 5, "eligible_runtimes": null, "missing_item_ids": 0, "missing_series_ids": 0
    }
  }
}
```

For one reviewed subject, an admin can pass these arguments. `user` is the exact operator-approved label. The user's own requests omit both `scope` and `user`.

```json
{
  "scope": "user",
  "user": "Example viewer",
  "period": {"calendar": "month", "on": "2026-02-12"},
  "timezone": "America/Chicago",
  "compare": "previous_period",
  "filters": {"media_types": ["movie"]},
  "metrics": ["source_watched_count", "average_duration_ms", "engaged_count", "average_engagement"],
  "breakdowns": [{"id": "times", "dimensions": ["week", "platform"]}]
}
```

An unavailable request returns a tool error without statistics. For example, a self request before identity activation produces `Watch statistics unavailable (personal_disabled). No totals returned.` Never infer inactivity from such a response. Never fall back to enumerating histories.

## Contract and semantics

- The tool accepts one `period`. Use `last` with `hours` or `days` for elapsed time, `start` and `end` for RFC 3339 timestamps with explicit offsets and at most millisecond precision, or `calendar` with `day`, `week`, `month` or `year` and an optional local `on` date. Weeks start Monday. Default timezone is UTC. Resolve each local midnight independently for DST. Current calendar periods stop at the observation time. Future end times, invalid ranges and periods over the configured limit fail.
- `compare=previous_period` retrieves a second exact window with one shared execution budget. Relative and absolute periods use the preceding elapsed duration. Full calendar periods use the prior calendar unit. A partial calendar period compares the elapsed part of the preceding unit, capped at its end. Inspect both boundaries. Changes are absolute and percentage changes of totals. A zero or missing baseline has no percentage change.
- Filters support `media_types` (movies and episodes by default), Plex `rating_key` or `show_rating_key` on the configured server, `source_watched` and normalized `platform`. Each breakdown has a unique ID, one or two dimensions, optional sort on a selected metric and up to 100 groups. Choose up to five breakdowns. Use explicit descending sort for rankings. Stable private IDs break ties. `group_count` and `truncated` describe display limits. Totals use every selected play. Group dimensions are user, media type, item (movie or episode), series, season, hour with offset, day, ISO week, month, year, platform, device or engagement band. Filter to episodes for TV-only series or season rankings.
- [Tracearr history](https://github.com/connorgallopo/Tracearr/blob/4f872ca0a4bedbf0d82dd5c2589c7fb5add04ab2/apps/server/src/routes/publicV2/history.ts) takes inclusive bounds. The adapter sends the exclusive end minus one millisecond. Segment starts determine inclusion. Each qualifying resume chain contributes one play per query window. At least one matching segment must have lasted two minutes or have the source watched flag. The server sums all matching segment durations including shorter ones. A time span across pauses, progress position and exact seconds physically watched within the time range are different measures. Requery each window independently. A resumed play can count in both. Do not trim a wider result or sum daily queries.
- Time and device categories use the first matching segment. Unknown categories remain explicit. Device breakdowns are coarse heuristics. Raw labels, geography, emails, source IDs and OAuth credentials are excluded from results. `active_users` counts source identities and `unique_items` counts canonical titles at item grain. `unique_series` counts distinct shows. Missing required canonical IDs make affected exact metrics null. Repeat plays count plays beyond the first per viewer/item inside the evaluated group. Distinct values and averages are recomputed for each group.
- `source_watched_count` reports the source flag. It cannot establish verified completion. `average_duration_ms` divides recorded time by plays. `average_engagement` averages per-play recorded time divided by validated catalog runtime capped at one. `engaged_count` counts eligible ratios of at least 0.50. Both are null without eligible observations. Compare `eligible_runtimes` to `plays`. When requested, one read-only catalog lookup validates positive runtime, bound rating key, media type and movie title/year or show/season/episode. Missing canonical identity and conflicting items on the same key are excluded from engagement. Unmatched plays remain in the other measures. Existing predictive thresholds are independent.
- `page_traversal_complete` covers this source query. History is mutable. Imports, original collection coverage and snapshot isolation are unverified. Open or subsequently stopped segments can change duration after a reporting boundary. `observed_at` is the report anchor, not an upstream ingestion watermark.
- No existing native rollup is equivalent to the supported all-chain-duration report. V2 user stats span accounts and fixed UTC windows. Media and top-media rollups use counted-segment duration and can exclude unresolved media. Top media can answer a separately defined ranking over up to 365 UTC dates. V1 activity uses rolling presets with a different population. None substitutes for a local calendar year with the current measures. Keep the 31-day default until a separately measured larger traversal or a semantically equivalent source is available. Raising the range alone does not raise execution budgets.

## Operator controls

The tool is discoverable with the existing read-only annotation and OAuth scopes. Reads require a mapped OAuth principal and a unique, current PlexIntel actor/role match. Existing static and trusted-header compatibility remains available for legacy tools. A static bearer cannot grant access to this new tool. Server and named-user scopes require a mapped admin. Analytics does not change Authentik discovery, JWT validation or database roles. MCP access logs record authentication type instead of caller addresses or names.

No default production configuration is installed. In an approved environment, set `PLEXINTEL_TRACEARR_CONFIG` to an absolute path outside Git. The settings file and separate key file must be regular files owned by the runtime user, private mode 0600 or 0400, with no symlink or hard-link aliases. Store them under a protected directory. The key file contains only the existing public API key. Never place it in MCP arguments or shell history. Remote origins must use HTTPS. Loopback HTTP is permitted for local validation. Do not deploy the Birch loopback origin to Acorn.

Minimal example using illustrative values only.

```json
{
  "origin": "https://tracearr.example.invalid",
  "key_file": "/private/tracearr-owner.key",
  "server_id": "00000000-0000-4000-8000-000000000001",
  "personal_enabled": false,
  "catalog_verified": false,
  "reviewed": [],
  "max_days": 31,
  "page_size": 100,
  "requests_per_minute": 90
}
```

Bind the reviewed Tracearr Plex server UUID explicitly. Every report checks the v2 public schema, v3 server version family, Plex type, non-historical status and reachability. Verify the corresponding PlexIntel catalog independently before setting `catalog_verified`. The backend has no key generation, browser settings access, redirects, public API mutation path or direct Tracearr database access.

### Identity review before personal access

1. With the protected configuration and existing PlexIntel database environment available to the operator, run `plexenv/bin/python -B -m scripts.review_tracearr_accounts /private/new-review.json`. The private output must be a new file. The script reads only PlexIntel user ID, username and email and the public account directory. It omits raw emails from the output. It never installs a mapping.
2. Check each candidate against the actual Plex external account ID, the PlexIntel user and the specified server. Email and username matches are hints only. Resolve removed, reassigned, duplicate, ambiguous and unmatched accounts manually. Keep unresolved accounts out of the approved list.
3. Only after explicit review, add individually approved entries to `reviewed` using `local_id`, `identity_id`, `account_id` (server-user UUID), `external_id` (string), `label` and `approved=true`. Keep labels unique and safe to disclose to admins. Entries must be one-to-one. Names in server reports are shown only for reviewed and revalidated accounts. Other viewers have report-local numbered labels.
4. Keep `personal_enabled=false` until separate approval. It blocks self and named-user reports. When enabled, each report checks the exact active account against the approved link and validates every returned account and server. An identity mapped across servers cannot broaden a query. Revoke links immediately when account ownership changes.

### Limits and diagnostics

The adapter uses a request-scoped pooled HTTPX transport, one connection, 2-second connect/pool and 4-second read/write timeouts. Two concurrent reports per backend process are allowed. The request budget is 12 seconds, 25 GETs including retries, 16 MiB total, 4 MiB per response, 2,000 history records before filtering and 128 KiB of serialized structured results. Directory lookups have a separate 2,000-identity cap. Groups are capped at 5,000 per period. The minute budget is per process. Allocate headroom across workers and other clients using the same key. A transient transport failure, 429 or selected gateway/server errors may retry once with a bounded delay. Longer Retry-After values fail immediately.

`forbidden`, `personal_disabled` and `identity_unresolved` require authorization or mapping review. `configuration_error`, `source_unauthorized`, `binding_unavailable` and `unsupported` require operator verification. `invalid_period` and `period_too_long` require different bounds. `rate_limited`, `busy` and `source_unavailable` permit a later retry. For `budget_exceeded` reduce range or detail. `invalid_response` and `incomplete` require checking provider compatibility or cursor consistency. Errors return no partial ranking. Logs exclude provider response bodies and private query strings.

## Validation and release

Use isolated Birch fixtures for regression testing. New tests cover transport behavior, permissions, private identity review, drift, malformed payloads, DST, grouped resume boundaries, limits, native JSON-RPC discovery and both endpoint paths. Keep live counts, server UUIDs, review files and raw records out of source control. The live check used authenticated Tracearr reads and an in-process MCP server with a synthetic OAuth issuer and actor. Real host selection and real Authentik session behavior remain separate validation.

**Presentation** can consume `current.totals.values` for KPIs, `breakdowns[id].rows` for tables and charts, and `previous` and `changes` for comparisons. Preserve mandatory coverage, units and bounds. Use an authorized server-produced result or a short-lived result handle bound to principal, query, scope and policy. Never replay assistant-supplied private rows into the existing catalog renderer. No new widget resource is registered.

**Later work** can add a verified, admin-only live snapshot with cache-health checks. Self-scoped live results require a stable upstream viewer ID. A separate operational-history contract would use the same authorization and exact windows with actor-bound expiring continuations. Keep legacy offsets and numeric watch IDs intact.

**Proposed release only**

1. Review the private mapping report and decide which subjects and catalog binding to authorize. Confirm network reachability and TLS from the production runtime separately. Stop if infrastructure changes are necessary.
2. Review the exact diff, separating existing widget changes in the two shared files. Obtain explicit publication approval. Publish the reviewed revision to GitHub and verify its SHA there **before** any Acorn deployment. Obtain independent production approval.
3. Preserve the prior backend files, protected configuration and revision. Confirm scheduler ownership, idle state and the [guarded restart procedure](pipeline-log-recovery.md). Stage only approved code and configuration. Keep personal reporting disabled. Perform the guarded restart without starting jobs.
4. Check health, both MCP endpoints, OAuth challenge, discovery, positive and negative scope tests, a bounded direct comparison, legacy history, posters and recommendations. Verify unchanged scheduler and processing state. Fail closed on differences.
5. For rollback, disable analytics configuration, restore preserved backend files and prior configuration, repeat the guarded restart and verify the prior tool inventory and health. No schema, history, predictive or frontend rollback is required for this enhancement.
