"""Existing importer orchestration with explicit coverage and transaction outcomes."""
from contextlib import contextmanager
from functools import cache
import json
from time import monotonic
import psycopg2
from uuid import uuid4
from . import metadata_ingestion as metadata


class DiscoveryError(metadata.MetadataError):
    pass


def pages(fetch, endpoint, params, collection, page_size):
    result, seen, total = [], set(), None
    for _ in range(10000):
        payload = fetch(endpoint, {**params, 'start':len(result), 'length':page_size})
        if not isinstance(payload, dict) or not isinstance(payload.get(collection), list):
            raise DiscoveryError('discovery_page_failed')
        rows = payload[collection]
        count = payload.get('recordsFiltered', payload.get('recordsTotal', payload.get('total_count', payload.get('total_size'))))
        if count is not None:
            count = metadata.integer(count, required=True)
            if count < 0 or (total is not None and total != count): raise DiscoveryError('discovery_total_changed')
            total = count
        if len(rows) > page_size: raise DiscoveryError('oversized_discovery_page')
        for row in rows:
            if not isinstance(row, dict): raise DiscoveryError('invalid_discovery_row')
            key = metadata.integer(row.get('rating_key'), required=True)
            if key <= 0 or key in seen: raise DiscoveryError('duplicate_discovery_key')
            seen.add(key)
        result.extend(rows)
        if total is not None:
            if len(result) > total or (len(rows) < page_size and len(result) < total):
                raise DiscoveryError('truncated_discovery')
            if len(result) == total: return result
        elif len(rows) < page_size: return result
    raise DiscoveryError('discovery_page_limit')


def children(fetch, parent_rating_key):
    """Tautulli returns a complete children envelope, not start/length pages.

    Plex may include an untyped 'All episodes' navigation Directory among seasons.
    Count the raw envelope before excluding that known non-media entry; malformed
    real children must still fail discovery rather than disappear from coverage.
    """
    parent = metadata.integer(parent_rating_key, required=True)
    if parent <= 0: raise DiscoveryError('invalid_children_parent')
    payload = fetch('get_children_metadata', {'rating_key': parent})
    if not isinstance(payload, dict) or not isinstance(payload.get('children_list'), list):
        raise DiscoveryError('invalid_children_envelope')
    try:
        total = metadata.integer(payload.get('children_count'), required=True)
    except metadata.MetadataError as exc:
        raise DiscoveryError('invalid_children_count') from exc
    rows = payload['children_list']
    if total < 0 or total != len(rows): raise DiscoveryError('children_count_mismatch')
    result, seen = [], set()
    identity_fields = ('rating_key','media_type','parent_rating_key','grandparent_rating_key',
                       'guid','media_index','parent_media_index')
    for index, row in enumerate(rows):
        if not isinstance(row, dict): raise DiscoveryError('invalid_child_row')
        if (payload.get('children_type') == 'season' and row.get('title') == 'All episodes'
                and all(row.get(field) in (None, '') for field in identity_fields)):
            continue
        try:
            key = metadata.integer(row.get('rating_key'), required=True)
            if key <= 0: raise metadata.MetadataError('invalid_integer')
        except metadata.MetadataError as exc:
            error = DiscoveryError('invalid_child_rating_key')
            error.context = dict(endpoint='get_children_metadata',parent_rating_key=parent,row_index=index,field='rating_key')
            raise error from exc
        if key in seen: raise DiscoveryError('duplicate_discovery_key')
        seen.add(key); result.append(row)
    return result


def discover(adapter):
    """The existing two sections, with all hierarchy keys collected before writes."""
    inventory = {}
    def add(row, kind):
        key = metadata.integer(row.get('rating_key'), required=True)
        actual = row.get('media_type')
        if actual is not None and actual != kind: raise DiscoveryError('discovery_kind_mismatch')
        if key in inventory and inventory[key] != kind: raise DiscoveryError('discovery_identity_conflict')
        inventory[key] = kind
    for row in adapter.get_library_media_info(section_id=1): add(row, 'movie')
    for show in adapter.get_library_media_info(section_id=2):
        add(show, 'show')
        for season in adapter.get_children_metadata(show['rating_key']):
            add(season, 'season')
            for episode in adapter.get_children_metadata(season['rating_key']): add(episode, 'episode')
    return list(inventory.items())


def missing_headers(cur):
    cur.execute('''SELECT DISTINCT l.parent_rating_key AS rating_key,
            CASE WHEN l.media_type='episode' THEN 'season' ELSE 'show' END AS kind
        FROM public.library l LEFT JOIN public.library p ON p.rating_key=l.parent_rating_key
        WHERE l.media_type IN('episode','season') AND l.parent_rating_key IS NOT NULL AND p.rating_key IS NULL
        UNION SELECT DISTINCT l.show_rating_key,'show' FROM public.library l
        LEFT JOIN public.library p ON p.rating_key=l.show_rating_key
        WHERE l.media_type IN('episode','season') AND l.show_rating_key IS NOT NULL AND p.rating_key IS NULL''')
    return [(x['rating_key'], x['kind']) for x in (metadata.row_dict(cur, row) for row in cur.fetchall())]


def _stats():
    return dict(accepted=0, skipped_existing=0, previewed=0, deferred=0, failed=0, receipt_failed=0)


def _failure(conn, key, operation, exc, stats):
    conn.rollback(); stats['failed'] += 1
    try:
        with conn.cursor() as cur: metadata.record_failure(cur, key, operation, exc)
        conn.commit()
    except Exception:
        conn.rollback(); stats['receipt_failed'] += 1
    code = metadata.error_code(exc)
    print(json.dumps(dict(event='metadata_acceptance', rating_key=key, operation_id=str(operation),
                         status='failed', reason=code, receipt_failed=bool(stats['receipt_failed']))), flush=True)


def _incomplete(conn, key, operation, exc, stats, *, dry_run=False):
    conn.rollback()
    try:
        with conn.cursor() as cur:
            if dry_run:
                outcome = 'deferred' if metadata.guard_deferral(cur,key) else 'skipped_existing'
            else:
                outcome = metadata.record_deferral(cur,key,operation,exc)
        if dry_run: conn.rollback()
        else:
            try: conn.commit()
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                # A deferral is safe only with a confirmed audit receipt. Never
                # retry an uncertain receipt write or label it accepted.
                raise metadata.CommitUncertain(key,operation,'unknown') from None
        stats[outcome] += 1
        print(json.dumps(dict(event='metadata_preview' if dry_run else 'metadata_acceptance',
            rating_key=key,operation_id=str(operation),status=outcome,
            reason=metadata.error_code(exc),field=exc.field,source_rating_key=exc.rating_key)),flush=True)
        return outcome
    except metadata.CommitUncertain: raise
    except Exception as failure:
        if dry_run:
            conn.rollback();stats['failed'] += 1
            print(json.dumps(dict(event='metadata_preview',rating_key=key,status='failed',reason=metadata.error_code(failure))),flush=True)
        else: _failure(conn,key,operation,failure,stats)
        return 'failed'


def store_candidates(conn, items, *, dry_run=False, operation_id=None):
    stats = _stats(); operation = operation_id or uuid4()
    if dry_run:
        for item in items: metadata.validate_candidate(item); stats['previewed'] += 1
        return stats
    for item in items:
        key = metadata.integer(item.get('rating_key'), required=True)
        try:
            with conn.cursor() as cur: outcome = metadata.accept(cur, item, operation_id=operation)
            metadata.commit_metadata(conn,key,operation); stats[outcome] += 1
            print(json.dumps(dict(event='metadata_acceptance',rating_key=key,operation_id=str(operation),status=outcome)), flush=True)
        except metadata.CommitUncertain: raise
        except Exception as exc: _failure(conn, key, operation, exc, stats)
    return stats


def ingest_keys(adapter, conn, inventory, *, dry_run=False):
    stats = _stats(); preview = {}; deferred = set(); operation = uuid4()
    with conn.cursor() as cur:
        if not dry_run: metadata.require_schema(cur)
        cur.execute('SELECT rating_key FROM public.library')
        existing = {metadata.row_dict(cur, x)['rating_key'] for x in cur.fetchall()}
    conn.rollback()
    def lookup(key):
        if key in deferred:
            raise metadata.IncompleteMetadata('deferred_parent',rating_key=key,field='parent')
        if key in preview: return preview[key]
        with conn.cursor() as cur: item = metadata.parent_metadata(cur, key)
        conn.rollback()
        return item
    unique = {}
    for key, kind in inventory:
        if key in unique and unique[key] != kind: raise DiscoveryError('discovery_identity_conflict')
        unique[key] = kind
    inventory = unique
    for key, kind in sorted(inventory.items(), key=lambda kv: ({'show':0,'season':1,'movie':2,'episode':3}[kv[1]],kv[0])):
        if key in existing: stats['skipped_existing'] += 1; continue
        try:
            item = adapter.get_metadata(key, parent_lookup=lookup, expected_type=kind)
            metadata.validate_candidate(item)
            if item['media_type'] != kind: raise metadata.MetadataError('discovered_kind_mismatch')
            for field in ('parent_rating_key','show_rating_key'):
                if item.get(field) in deferred:
                    raise metadata.IncompleteMetadata('deferred_parent',rating_key=item[field],field=field)
            if dry_run:
                if kind in ('episode','season'):
                    parent, show = lookup(item['parent_rating_key']), lookup(item['show_rating_key'])
                    if not parent or not show or show['media_type'] != 'show' or parent['media_type'] != ('season' if kind=='episode' else 'show'):
                        raise metadata.MetadataError('unaccepted_parent')
                    if kind=='episode' and parent['show_rating_key'] != item['show_rating_key']:
                        raise metadata.MetadataError('wrong_series_parent')
                if kind in ('show','season'): preview[key]=item
                stats['previewed'] += 1
                print(json.dumps(dict(event='metadata_preview',rating_key=key,status='would_accept')))
            else:
                result = store_candidates(conn, [item], operation_id=operation)
                for name in stats: stats[name] += result[name]
        except metadata.CommitUncertain: raise
        except metadata.IncompleteMetadata as exc:
            if _incomplete(conn,key,operation,exc,stats,dry_run=dry_run) == 'deferred': deferred.add(key)
        except Exception as exc:
            if dry_run:
                stats['failed'] += 1
                print(json.dumps(dict(event='metadata_preview',rating_key=key,status='failed',reason=type(exc).__name__)))
            else: _failure(conn, key, operation, exc, stats)
    return stats


def repair_guids(adapter, conn, *, dry_run=False, inventory=None):
    result = dict(applied=0, unchanged=0, previewed=0, deferred=0, failed=0)
    with conn.cursor() as cur:
        # All supported identifiers have a scheme. The final check handles
        # Unicode blanks consistently without depending on the database locale.
        cur.execute("""SELECT rating_key, media_type, plex_guid FROM public.library
            WHERE plex_guid IS NULL OR plex_guid NOT LIKE '%://%'
               OR (media_type IN ('season', 'episode') AND plex_guid = 'local://' || rating_key::text)
            ORDER BY CASE media_type WHEN 'show' THEN 0 WHEN 'season' THEN 1 WHEN 'episode' THEN 3 ELSE 2 END,
                     rating_key""")
        candidates = [metadata.row_dict(cur, row) for row in cur.fetchall()]
    conn.rollback()
    discovered = None if inventory is None else {key for key, _ in inventory}
    previewed_parent_guids = {}

    def fetch(key):
        return adapter.fetch_tautulli_data('get_metadata', {'rating_key': key})

    # Shares detailed parent responses with their own repair and all siblings.
    fetch_parent = cache(fetch)
    for row in candidates:
        key, kind = row['rating_key'], row['media_type']
        state = metadata.guid_state(kind, key, row['plex_guid'])
        if state not in ('missing', 'provisional'):
            continue
        provisional = state == 'provisional'
        if provisional and discovered is not None and key not in discovered:
            result['deferred'] += 1
            continue
        try:
            raw = fetch_parent(key) if kind in ('show', 'season') else fetch(key)
            with conn.cursor() as cur:
                plan = metadata.guid_plan(cur, key, raw, fetch_parent=fetch_parent,
                                          previewed_parent_guids=previewed_parent_guids)
            conn.rollback()
            if plan is None:
                if provisional and metadata.guid_state(kind, key, raw.get('guid')) in ('missing', 'provisional'):
                    result['deferred'] += 1
                    print(json.dumps(dict(event='metadata_guid_completion', rating_key=key,
                                          status='deferred', reason='unresolved_identity')))
                else:
                    result['unchanged'] += 1
                continue
            if dry_run:
                if kind in ('show', 'season'):
                    previewed_parent_guids[key] = (plan['expected_identity']['plex_guid'], plan['fields']['plex_guid'])
                result['previewed'] += 1
                print(json.dumps(dict(event='metadata_guid_completion', rating_key=key,
                                      status='would_apply', reason=plan['reason'], fields=sorted(plan['fields']))))
                continue
            with conn.cursor() as cur: outcome = metadata.apply_plan(cur, plan)
            metadata.commit_metadata(conn, key, plan['operation_id'])
            result['applied' if outcome in ('applied','replayed') else 'unchanged'] += 1
            print(json.dumps(dict(event='metadata_guid_completion', rating_key=key, status=outcome,
                                  reason=plan['reason'], operation_id=plan['operation_id'])))
        except metadata.CommitUncertain: raise
        except metadata.IncompleteMetadata as exc:
            conn.rollback()
            result['deferred'] += 1
            print(json.dumps(dict(event='metadata_guid_completion', rating_key=key, status='deferred',
                                  reason=metadata.error_code(exc), field=exc.field)))
        except Exception as exc:
            conn.rollback(); result['failed'] += 1
            print(json.dumps(dict(event='metadata_guid_completion',rating_key=key,status='failed',reason=metadata.error_code(exc))))
    return result


def run(adapter, *, mode, dry_run=False):
    """No schema/bootstrap/model calls. Existing history keeps its own outcome."""
    adapter._METADATA_CACHE.clear(); adapter._METADATA_DRY_RUN = dry_run
    conn=None
    result = dict(mode=mode,dry_run=dry_run,coverage='incomplete',metadata=_stats(),users='not_run',history='not_run')
    started = monotonic()
    timings = result['timings_seconds'] = {}

    @contextmanager
    def timed(operation):
        print(f'Collector operation started: {operation}', flush=True)
        start = monotonic()
        try:
            yield
        finally:
            seconds = timings[operation] = round(monotonic() - start, 3)
            print(f'Collector operation elapsed: {operation} {seconds:.3f}s', flush=True)

    try:
        with timed('database_setup'):
            if hasattr(adapter, 'connect_to_db'):
                conn, initial_cursor = adapter.connect_to_db()
                if initial_cursor is not None: initial_cursor.close()
                if conn is None: raise RuntimeError('Source database connection unavailable')
            else:
                conn = adapter.connect_db()
            # Finish the connection's initial vector type lookup transaction before
            # selecting preview mode.
            conn.rollback()
            conn.set_session(readonly=dry_run)
            with conn.cursor() as cur:
                if not dry_run: metadata.require_schema(cur)
            conn.rollback()
        if not dry_run and mode == 'incremental':
            with timed('cache_refresh'):
                adapter.clear_tautulli_cache()
        try:
            with timed('inventory_discovery'):
                inventory = discover(adapter)
                with conn.cursor() as cur: inventory += missing_headers(cur)
                conn.rollback(); result['coverage']='complete'
            with timed('metadata_acceptance'):
                result['metadata'] = ingest_keys(adapter, conn, inventory, dry_run=dry_run)
            if mode == 'incremental':
                with timed('guid_completion'):
                    result['guid_completion'] = repair_guids(adapter, conn, dry_run=dry_run, inventory=inventory)
        except metadata.CommitUncertain as exc:
            try: conn.rollback()
            except Exception: pass
            result['metadata']['failed'] += 1
            result['commit_resolution']=dict(rating_key=exc.rating_key,operation_id=exc.operation_id,status=exc.resolved)
            conn.close(); conn=adapter.connect_db()
        except Exception as exc:
            conn.rollback(); result['metadata']['failed'] += 1
            result['error']=metadata.error_code(exc)
            if isinstance(exc, DiscoveryError) and hasattr(exc, 'context'):
                result['discovery_error']=exc.context
        if not dry_run and mode != 'recover':
            try:
                with timed('user_sync'):
                    with conn.cursor() as cur: adapter.sync_users_from_tautulli(conn,cur)
                    conn.commit(); result['users']='committed'
            except Exception:
                conn.rollback(); result['users']='failed'
            try:
                with timed('watch_history'):
                    if mode=='full':
                        rows=adapter.get_watch_history()
                        with conn.cursor() as cur: adapter.store_watch_history(conn,cur,rows,source_grouping=1)
                        conn.commit();ok=True
                    else:
                        with conn.cursor() as cur: ok=adapter.sync_new_watch_history(conn,cur)
                    result['history']='committed' if ok else 'failed'
            except Exception:
                conn.rollback(); result['history']='failed'
        result['ok'] = result['coverage']=='complete' and result['metadata']['failed']==0 and result.get('guid_completion',{}).get('failed',0)==0 and result['users']!='failed' and result['history']!='failed'
        result['metadata_coverage'] = 'incomplete' if result['metadata']['failed'] else 'partial' if result['metadata']['deferred'] else 'complete'
        deferrals = result['metadata']['deferred'] + result.get('guid_completion', {}).get('deferred', 0)
        result['status'] = 'failed' if not result['ok'] else 'completed_with_deferrals' if deferrals else 'complete'
        if result['metadata']['deferred']:
            print(f"⚠️ {result['metadata']['deferred']} new title(s) deferred for incomplete source metadata; "
                  'left unaccepted for retry during normal ingestion. See metadata_acceptance events for keys and reasons.',flush=True)
        timings['total'] = round(monotonic() - started, 3)
        print('Metadata ingestion metrics: ' + json.dumps(result,sort_keys=True),flush=True)
        if not result['ok']: raise metadata.MetadataError('metadata_collection_incomplete')
        return result
    finally:
        if conn:
            try: conn.rollback()
            except Exception: pass
            conn.close()
        adapter._METADATA_DRY_RUN=False
