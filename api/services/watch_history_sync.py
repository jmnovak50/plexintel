"""Playback acquisition and persistence only; no model or embedding operations."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

PLAYBACK_FIELDS = (
    "ip_address", "player", "platform", "product", "device",
    "platform_version", "product_version", "session_id",
)
COLUMNS = (
    "rating_key", "watched_at", "played_duration", "percent_complete", "watch_id",
    "media_type", "username", "title", "episode_title", "season_number",
    "episode_number", "friendly_name", "show_rating_key",
) + PLAYBACK_FIELDS
GROUP_UPDATES = ("played_duration", "percent_complete", "watched_at", "show_rating_key")


def integer(value):
    if isinstance(value, bool):
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError, OverflowError):
        return None


def text(value):
    if not isinstance(value, str) or "\x00" in value:
        return None
    return value.strip() or None


def utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def map_history(row):
    if not isinstance(row, dict):
        return None
    # Current Tautulli emits id and row_id; watch_id supports normalized callers.
    event_id = next((row[k] for k in ("id", "row_id", "watch_id") if row.get(k) is not None), None)
    watch_id, rating_key = integer(event_id), integer(row.get("rating_key"))
    if watch_id is None or watch_id <= 0 or rating_key is None or rating_key <= 0:
        return None  # Excludes active sessions with no durable history id.
    values = dict.fromkeys(COLUMNS)
    values.update(watch_id=watch_id, rating_key=rating_key)
    timestamp = integer(row.get("date"))
    try:
        values["watched_at"] = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None) if timestamp is not None else None
    except (OverflowError, OSError, ValueError):
        pass
    values["played_duration"] = integer(row.get("play_duration"))
    try:
        percent = float(row.get("percent_complete"))
        values["percent_complete"] = percent if math.isfinite(percent) else None
    except (ValueError, TypeError, OverflowError):
        pass
    media_type = text(row.get("media_type"))
    values.update(
        media_type=media_type, username=text(row.get("user")),
        friendly_name=text(row.get("friendly_name")),
        title=text(row.get("grandparent_title") if media_type == "episode" else row.get("title")),
        episode_title=text(row.get("title")) if media_type == "episode" else None,
        season_number=integer(row.get("parent_media_index")),
        episode_number=integer(row.get("media_index")),
        show_rating_key=integer(row.get("grandparent_rating_key")),
    )
    if media_type == "season":
        values["show_rating_key"] = integer(row.get("parent_rating_key"))
    elif media_type in ("show", "series"):
        values["show_rating_key"] = rating_key
    supplied = set()
    for field in PLAYBACK_FIELDS:
        if field not in row:
            continue
        raw = row[field]
        # An explicit JSON null clears optional playback context. Empty or malformed
        # values mean unknown and preserve existing evidence.
        if raw is None:
            supplied.add(field)
            continue
        value = text(raw)
        if field == "session_id" and isinstance(raw, int) and not isinstance(raw, bool):
            value = str(raw)
        if field == "ip_address" and value:
            try:
                if "/" in value or "%" in value:
                    value = None  # host addresses only, no CIDRs or interface scopes
                else:
                    value = str(ip_address(value))
            except ValueError:
                value = None
        if value is not None:
            values[field] = value
            supplied.add(field)
    return values, supplied


def persist_grouped_history(conn, cursor, rows, *, source_grouping, raise_on_error=True):
    """Legacy model projection only. Raw callers have no access to this writer."""
    if source_grouping != 1:
        raise ValueError("Model-facing history requires grouping=1")
    columns = COLUMNS[:13]
    # Exactly the four fields updated by the pre-enhancement implementation.
    mutable = GROUP_UPDATES
    stats = dict(inserted=0, updated=0, unchanged=0, skipped=0, failed=0)
    for row in rows:
        mapped = map_history(row)
        if mapped is None:
            stats["skipped"] += 1
            continue
        members = group_members(row)
        if members is None:
            raise ValueError("Grouped history requires complete source group_ids/group_count")
        values, _ = mapped
        expressions = {c: f"EXCLUDED.{c}" for c in mutable}
        updates = ", ".join(f"{c} = {v}" for c, v in expressions.items())
        changes = " OR ".join(f"watch_history.{c} IS DISTINCT FROM {v}" for c, v in expressions.items())
        cursor.execute("SAVEPOINT grouped_history_record")
        try:
            cursor.execute(
                "INSERT INTO public.watch_history (" + ", ".join(columns) + ") VALUES (" +
                ", ".join(["%s"] * len(columns)) + ") ON CONFLICT (watch_id) DO UPDATE SET " +
                updates + " WHERE watch_history.rating_key = EXCLUDED.rating_key AND "
                "watch_history.username IS NOT DISTINCT FROM EXCLUDED.username AND (" + changes +
                ") RETURNING (xmax = 0)", tuple(values[c] for c in columns),
            )
            result = cursor.fetchone()
            if result is None:
                cursor.execute("SELECT rating_key, username FROM public.watch_history WHERE watch_id = %s", (values["watch_id"],))
                old = cursor.fetchone()
                outcome = "unchanged" if old == (values["rating_key"], values["username"]) else "skipped"
            else:
                outcome = "inserted" if result[0] else "updated"
            cursor.execute("RELEASE SAVEPOINT grouped_history_record")
            stats[outcome] += 1
        except Exception:
            cursor.execute("ROLLBACK TO SAVEPOINT grouped_history_record")
            cursor.execute("RELEASE SAVEPOINT grouped_history_record")
            stats["failed"] += 1
            if raise_on_error:
                raise RuntimeError("Grouped history database write failed") from None
    return stats


def group_members(row):
    """Explicit upstream membership only; reference_id is not a watch_id."""
    if not isinstance(row, dict) or not isinstance(row.get("group_ids"), str):
        return None
    parts = row["group_ids"].split(",")
    members = [integer(part.strip()) for part in parts]
    count = integer(row.get("group_count"))
    if (not members or any(m is None or m <= 0 for m in members)
            or len(set(members)) != len(members) or count != len(members)):
        return None
    source_id = next((integer(row[k]) for k in ("id", "row_id", "watch_id") if row.get(k) is not None), None)
    return members if source_id in members else None


class HistoryPaginationError(RuntimeError):
    """A non-snapshot history page changed or was incomplete; safe to retry by date."""


def iter_history_pages(fetch, *, grouping, after=None, before=None, page_size=1000, reference_id=None):
    if grouping not in (0, 1):
        raise ValueError("Explicit source grouping 0 or 1 is required")
    if not 1 <= page_size <= 1000:
        raise ValueError("page_size must be between 1 and 1000")
    start, total, seen = 0, None, set()
    while True:
        params = dict(start=start, length=page_size, order_column="date", order_dir="asc",
                      grouping=grouping, include_activity=0)
        if reference_id is not None:
            params["reference_id"] = reference_id
        if after is not None:
            params["after"] = after
        if before is not None:
            params["before"] = before
        response = fetch("get_history", params)
        if not isinstance(response, dict) or not isinstance(response.get("data"), list):
            raise HistoryPaginationError("History page missing a list 'data' payload")
        rows = response["data"]
        count = integer(response.get("recordsFiltered", response.get("recordsTotal")))
        if count is None or count < 0 or (total is not None and count != total):
            raise HistoryPaginationError("Invalid or changing history count; repeat this date window")
        total = count
        for row in rows:
            mapped = map_history(row)
            if mapped:
                event_id = mapped[0]["watch_id"]
                if event_id in seen:
                    raise HistoryPaginationError("History shifted during pagination; repeat this date window")
                seen.add(event_id)
        if len(rows) > page_size or start + len(rows) > total:
            raise HistoryPaginationError("History exceeded reported count")
        if not rows and start < total:
            raise HistoryPaginationError(f"Incomplete history: got {start} of {total}")
        if rows:
            yield rows
        start += len(rows)
        if start == total:
            return
        # Servers can cap page size below the requested size.


def complete_group_pages(fetch, references):
    """Read full resume groups. Applying a calendar bound here would discard members."""
    references = sorted(set(references))
    for index in range(0, len(references), 50):
        batch = ','.join(map(str, references[index:index + 50]))
        yield from iter_history_pages(fetch, grouping=1, reference_id=batch, page_size=1000)


class UnresolvedGroup(ValueError):
    """Only fixed reason codes may be emitted into collector metrics."""


def _group_identity(row, mapped):
    ref = integer(row.get("reference_id")) if mapped else None
    members = group_members(row)
    if not ref or ref < 0 or not members or not mapped[0]["username"]:
        raise UnresolvedGroup("invalid_group")
    values = mapped[0]
    if any(integer(row[k]) != values["watch_id"] for k in ("id", "row_id", "watch_id")
           if row.get(k) is not None):
        raise UnresolvedGroup("ambiguous_watch_id")
    identity = (values["watch_id"], values["rating_key"], values["username"])
    return ref, identity, set(members), values


def reconcile_groups(cursor, discovery, fetch, metrics):
    """Window values can avoid a write, but only an unbounded group can supply one."""
    candidates = {}
    seen_members = set()
    for row in discovery:
        mapped = map_history(row)
        if not mapped:
            metrics["discovery_skipped"] += 1
            continue
        ref, identity, members, values = _group_identity(row, mapped)
        if ref in candidates or seen_members.intersection(members):
            raise UnresolvedGroup("ambiguous_discovery")
        seen_members.update(members)
        candidates[ref] = (identity, members, values)
    if not candidates:
        return []

    cursor.execute(
        "SELECT watch_id, rating_key, username, played_duration, percent_complete, watched_at, "
        "show_rating_key FROM public.watch_history WHERE watch_id = ANY(%s)",
        (sorted(seen_members),),
    )
    stored = {row[0]: row for row in cursor.fetchall()}
    needed = {}
    for ref, (identity, members, values) in candidates.items():
        existing = stored.get(identity[0])
        if existing and existing[:3] != identity:
            raise UnresolvedGroup("stored_identity_conflict")
        # A missing starting segment can conceal a correction even when the
        # window values happen to match a previously truncated record.
        if (ref in members and not any(m != identity[0] and m in stored for m in members)
                and existing == identity + tuple(values[k] for k in GROUP_UPDATES)):
            metrics["discovery_unchanged"] += 1
            continue
        needed[ref] = (identity, members)

    metrics["groups_requested"] = len(needed)
    verified = {}
    for page in complete_group_pages(fetch, needed):
        for row in page:
            ref, identity, members, values = _group_identity(row, map_history(row))
            if ref not in needed or ref in verified or needed[ref][0] != identity:
                raise UnresolvedGroup("group_identity_conflict")
            if (ref not in members or not members.issuperset(needed[ref][1])
                    or seen_members.intersection(members) != needed[ref][1]):
                raise UnresolvedGroup("group_membership_conflict")
            if (values["watched_at"] is None or values["played_duration"] is None
                    or values["played_duration"] < 0 or values["percent_complete"] is None
                    or isinstance(row.get("percent_complete"), bool)
                    or not 0 <= values["percent_complete"] <= 100):
                raise UnresolvedGroup("invalid_playback")
            seen_members.update(members)
            verified[ref] = row
    if verified.keys() != needed.keys():
        raise UnresolvedGroup("missing_group")
    return [verified[ref] for ref in needed]



ARCHIVE = Path(__file__).resolve().parents[2] / '.secrets' / 'watch-history-archive'


def _archive_replacements(cursor, retired, owners, groups):
    """Write immutable before-images before any destructive SQL. A file alone never means commit."""
    cursor.execute('''SELECT to_jsonb(h), to_jsonb(v),
        ARRAY(SELECT source_event_id FROM public.watch_session_memberships m
              WHERE m.watch_id=h.watch_id ORDER BY source_event_id)
        FROM public.watch_history h LEFT JOIN public.watch_embeddings v USING(watch_id)
        WHERE h.watch_id=ANY(%s) ORDER BY h.watch_id''', (sorted(retired),))
    images = cursor.fetchall()
    if {h['watch_id'] for h, _, _ in images} != retired:
        raise UnresolvedGroup('archive_population_changed')
    targets = {}
    for h, _, _ in images:
        target = owners[h['watch_id']]
        ref, _, members, values = groups[target]
        targets[target] = dict(reference=ref, members=sorted(members),
                               seconds=values['played_duration'], percent=values['percent_complete'])
    data = json.dumps(dict(before=images, replacements=targets), sort_keys=True,
                      allow_nan=False, separators=(',', ':')).encode()
    name = hashlib.sha256(data).hexdigest() + '.json'
    ARCHIVE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ARCHIVE.is_symlink() or ARCHIVE.stat().st_mode & 0o077 or ARCHIVE.stat().st_uid != os.getuid():
        raise UnresolvedGroup('unsafe_archive_directory')
    with tempfile.NamedTemporaryFile(dir=ARCHIVE) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        try:
            os.link(f.name, ARCHIVE / name)
        except FileExistsError:
            pass
    for directory in (ARCHIVE, ARCHIVE.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if (ARCHIVE / name).read_bytes() != data:
        raise UnresolvedGroup('archive_verification_failed')
    return {h['watch_id'] for h, vector, _ in images if vector is not None}


def _verify_segments(fetch, groups, selected):
    """Independently verify the complete raw partition for possible replacements."""
    refs = sorted(groups[i][0] for i in selected)
    expected = {m: i for i in selected for m in groups[i][2]}
    seconds = {i: 0 for i in selected}
    for offset in range(0, len(refs), 50):
        batch = refs[offset:offset + 50]
        for page in iter_history_pages(fetch, grouping=0, reference_id=','.join(map(str, batch))):
            for row in page:
                ref, (segment, key, user), members, values = _group_identity(row, map_history(row))
                target = expected.pop(segment, None)
                if (target is None or members != {segment} or ref not in batch
                        or groups[target][0] != ref or groups[target][1][1:] != (key, user)
                        or values['played_duration'] is None or values['played_duration'] < 0):
                    raise UnresolvedGroup('raw_membership_conflict')
                seconds[target] += values['played_duration']
    if expected or any(seconds[i] != groups[i][3]['played_duration'] for i in selected):
        raise UnresolvedGroup('incomplete_raw_membership')


def apply_current_groups(conn, cursor, rows, fetch):
    """Apply complete grouped evidence and its local links in the caller's transaction."""
    rows = list(rows)
    groups, owners, refs = {}, {}, set()
    for row in rows:
        mapped = map_history(row)
        if not mapped:
            continue
        group = _group_identity(row, mapped)
        ref, (watch, _, _), members, values = group
        if (ref in refs or ref not in members or members.intersection(owners)
                or values['watched_at'] is None or values['played_duration'] is None
                or values['played_duration'] < 0 or values['percent_complete'] is None
                or not 0 <= values['percent_complete'] <= 100):
            raise UnresolvedGroup('invalid_complete_partition')
        groups[watch] = group
        refs.add(ref)
        owners.update(dict.fromkeys(members, watch))
    if not groups:
        return persist_grouped_history(conn, cursor, rows, source_grouping=1)

    if conn.autocommit:
        raise UnresolvedGroup('transaction_required')
    # Serialize with raw ingestion and other grouped writers. Never wait behind publication.
    from api.db.connection import is_jobs
    if is_jobs(conn):
        cursor.execute('SELECT public.lock_grouped_history()')
    else:
        cursor.execute('''LOCK TABLE public.watch_history, public.watch_sessions,
                      public.watch_session_memberships, public.watch_embeddings
                      IN SHARE ROW EXCLUSIVE MODE NOWAIT''')
    cursor.execute('''SELECT watch_id,rating_key,username FROM public.watch_history
                      WHERE rating_key=ANY(%s) OR watch_id=ANY(%s)''',
                   (sorted({g[1][1] for g in groups.values()}), sorted(owners)))
    existing = {i: (key, user) for i, key, user in cursor.fetchall()}
    pairs = set(existing.values())
    matched = existing.keys() & owners.keys()
    if any(groups[owners[i]][1][1:] != existing[i] for i in matched):
        raise UnresolvedGroup('stored_member_conflict')
    retired = matched - groups.keys()
    # A matching viewer/title only triggers an extra completeness check. It grants no ownership.
    check = {owners[i] for i in retired}
    check.update(i for i, g in groups.items() if i not in existing and g[1][1:] in pairs)
    _verify_segments(fetch, groups, check)
    cursor.execute('''SELECT s.source_event_id,s.rating_key,s.username,s.source_reference_id,m.watch_id
        FROM public.watch_sessions s LEFT JOIN public.watch_session_memberships m USING(source_event_id)
        WHERE s.source_event_id=ANY(%s) OR m.watch_id=ANY(%s)''',
                   (sorted(owners), sorted(retired | groups.keys())))
    moves = []
    for segment, key, user, ref, previous in cursor.fetchall():
        target = owners.get(segment)
        if (target is None or groups[target][1][1:] != (key, user)
                or ref is not None and ref != groups[target][0]
                or previous is not None and owners.get(previous) != target):
            raise UnresolvedGroup('local_membership_conflict')
        if previous != target:
            moves.append((target, segment))
    vectors = _archive_replacements(cursor, retired, owners, groups) if retired else set()
    stats = persist_grouped_history(conn, cursor, rows, source_grouping=1)
    if moves:
        from psycopg2.extras import execute_values
        execute_values(cursor, '''INSERT INTO public.watch_session_memberships(watch_id,source_event_id)
            VALUES %s ON CONFLICT(source_event_id) DO UPDATE SET watch_id=EXCLUDED.watch_id''', moves)
    if retired:
        cursor.execute('SELECT 1 FROM public.watch_session_memberships WHERE watch_id=ANY(%s) LIMIT 1',
                       (sorted(retired),))
        if cursor.fetchone():
            raise UnresolvedGroup('remaining_memberships')
        for table, ids in (('watch_embeddings', vectors), ('watch_history', retired)):
            cursor.execute(f'DELETE FROM public.{table} WHERE watch_id=ANY(%s) RETURNING watch_id',
                           (sorted(ids),))
            if {i for i, in cursor.fetchall()} != ids:
                raise UnresolvedGroup('retirement_population_changed')
    return dict(stats, retired=len(retired), retired_vectors=len(vectors), relinked=len(moves))
