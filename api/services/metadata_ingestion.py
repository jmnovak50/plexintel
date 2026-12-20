"""Normalized metadata acceptance and explicit repairs. No import-time IO.

All writes use caller-owned transactions; remote retrieval belongs to adapters.
Predictive metadata/serializers and their independent lifecycle are untouched.
"""
from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
from collections import defaultdict
import json
import math
from uuid import uuid4, UUID

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, execute_values
from api.predictive.contracts import clean
from api.predictive.recovery import stable_identity, IdentityError

CONTRACT = 'plexintel.metadata-ingestion/1'
CATALOG_REFRESH_SOURCE = 'verified-plex-catalog-refresh/1'
LOCK = (184727, 73)
KINDS = {'movie', 'show', 'season', 'episode'}
FIELDS = ('title','year','duration','media_type','summary','rating','added_at',
          'season_number','episode_number','parent_rating_key','show_rating_key',
          'show_title','episode_title','episode_summary','thumb_path',
          'parent_thumb_path','grandparent_thumb_path','plex_guid')
RELATIONS = {'actors': ('media_actors','actors','actor_id'),
             'directors': ('media_directors','directors','director_id'),
             'genres': ('media_genres','genres','genre_id')}
TV_LINEAGE = {
    'season': {'parent_rating_key': 'parent_rating_key', 'show_rating_key': 'parent_rating_key',
               'season_number': 'media_index'},
    'episode': {'parent_rating_key': 'parent_rating_key', 'show_rating_key': 'grandparent_rating_key',
                'season_number': 'parent_media_index', 'episode_number': 'media_index'},
}
MATURATION_FIELDS = ('title', 'summary', 'year', 'thumb_path', 'parent_thumb_path',
                     'grandparent_thumb_path')
EPISODE_MATURATION_FIELDS = ('duration', 'episode_title', 'episode_summary')


class MetadataError(ValueError):
    pass


class IncompleteMetadata(MetadataError):
    """A requested title lacks source data; never an accepted metadata record."""
    def __init__(self, reason, *, rating_key, field):
        super().__init__(reason)
        self.rating_key, self.field = rating_key, field


class Conflict(MetadataError):
    pass


class Busy(MetadataError):
    pass


class CommitUncertain(MetadataError):
    def __init__(self, key, operation_id, resolved):
        super().__init__('commit_connection_lost')
        self.rating_key, self.operation_id, self.resolved = key, str(operation_id), resolved


def commit_metadata(conn, key, operation_id):
    """A lost acknowledgement is not evidence of rollback. Never retry writes."""
    try:
        conn.commit()
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        resolved='unknown'
        try:
            check=psycopg2.connect(conn.dsn)
            try:
                check.set_session(readonly=True)
                with check.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout='5s'")
                    # Same lock as the original write; if acquired, its commit
                    # has completed. A busy lock cannot prove absence.
                    writer_lock(cur)
                    cur.execute("SELECT 1 FROM public.metadata_ingestion_events WHERE operation_id=%s AND rating_key=%s AND outcome='applied'", (str(operation_id),key))
                    resolved='applied' if cur.fetchone() else 'not_applied'
            finally: check.rollback(); check.close()
        except Exception:
            pass
        print(json.dumps(dict(event='metadata_commit_resolution',rating_key=key,
                              operation_id=str(operation_id),status=resolved)),flush=True)
        raise CommitUncertain(key,operation_id,resolved) from None


def error_code(exc):
    value = str(exc) if isinstance(exc, MetadataError) else type(exc).__name__
    return value[:100] if value.replace('_','').isalnum() else type(exc).__name__


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                             default=lambda x: x.isoformat() if isinstance(x, datetime) else str(x),
                             allow_nan=False).encode()).hexdigest()


def json_value(value):
    return json.loads(json.dumps(value,default=lambda x:x.isoformat() if isinstance(x,datetime) else str(x),allow_nan=False))


def integer(value, *, required=False):
    if value is None or value == '':
        if required: raise MetadataError('missing_integer')
        return None
    if isinstance(value,(int,float)) and not isinstance(value,bool):
        if math.isfinite(value) and int(value)==value: return int(value)
        raise MetadataError('invalid_integer')
    if isinstance(value, bool) or not str(value).lstrip('-').isdigit():
        raise MetadataError('invalid_integer')
    return int(value)


def identity(kind, guid):
    try: return stable_identity(kind, guid)
    except (IdentityError, TypeError) as exc: raise MetadataError('unresolved_identity') from exc


def guid_state(kind, key, guid):
    if guid is None or isinstance(guid, str) and not guid.strip():
        return 'missing'
    if guid == f'local://{key}':
        return 'provisional'
    try:
        identity(kind, guid)
    except MetadataError:
        return 'invalid'
    return 'canonical'


def _collection(raw, name):
    # Tautulli's optional descriptive collections can be omitted/unavailable.
    # Preserve that limitation instead of silently claiming an observed empty set.
    value = raw.get(name)
    if value is None: return [], 'unavailable'
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise MetadataError('malformed_' + name)
    return value, 'present' if value else 'empty'


def normalize_metadata(requested_key, raw, *, show=None):
    """Tautulli adapter; presence evidence is retained before legacy fallback."""
    if not isinstance(raw, dict): raise MetadataError('invalid_metadata_envelope')
    key = integer(requested_key, required=True)
    if key <= 0 or integer(raw.get('rating_key'), required=True) != key:
        raise MetadataError('requested_key_mismatch')
    kind = raw.get('media_type')
    if kind not in KINDS: raise MetadataError('unsupported_media_kind')
    missing = []
    if raw.get('title') is None or isinstance(raw.get('title'), str) and not raw['title'].strip():
        missing.append(('missing_title','title'))
    elif not isinstance(raw.get('title'), str): raise MetadataError('missing_title')
    state = guid_state(kind, key, raw.get('guid'))
    if state == 'invalid':
        raise MetadataError('unresolved_identity')
    if state != 'canonical':
        missing.append(('unresolved_identity','guid'))
    def required_number(field):
        if raw.get(field) in (None, ''):
            missing.append(('missing_integer',field)); return None
        return integer(raw[field], required=True)
    item = dict(rating_key=key, title=raw.get('title'), media_type=kind,
                plex_guid=raw.get('guid'), summary=raw.get('summary'), rating=raw.get('rating'),
                year=integer(raw.get('year')) if raw.get('year') else None,
                duration=integer(raw.get('duration')) or None,
                added_at=integer(raw.get('added_at')), parent_rating_key=integer(raw.get('parent_rating_key')),
                grandparent_title=raw.get('grandparent_title'), parent_title=raw.get('parent_title'),
                thumb_path=raw.get('thumb'), parent_thumb_path=raw.get('parent_thumb'),
                grandparent_thumb_path=raw.get('grandparent_thumb'),
                season_number=None, episode_number=None, show_rating_key=None)
    for field in ('summary','thumb_path','parent_thumb_path','grandparent_thumb_path'):
        if item[field] is not None and not isinstance(item[field], str):
            raise MetadataError('invalid_' + field)
    if kind in ('movie','episode') and item['duration'] in (None, 0):
        missing.append(('missing_runtime','duration'))
    elif kind in ('movie','episode') and item['duration'] < 0:
        raise MetadataError('missing_runtime')
    if kind == 'episode':
        item.update(season_number=required_number('parent_media_index'),
                    episode_number=required_number('media_index'),
                    show_rating_key=required_number('grandparent_rating_key'))
    elif kind == 'season':
        item.update(season_number=required_number('media_index'),
                    show_rating_key=item['parent_rating_key'])
    elif kind == 'show': item['show_rating_key'] = key
    if kind in ('season','episode'):
        for field in ('parent_rating_key', 'show_rating_key'):
            if item[field] is None:
                missing.append(('missing_parent',field))
            elif item[field] <= 0: raise MetadataError('missing_parent')
            elif item[field] == key: raise MetadataError('cyclic_parent')
        if (item['season_number'] is not None and item['season_number'] < 0) or (kind == 'episode' and item['episode_number'] is not None and item['episode_number'] < 0):
            raise MetadataError('invalid_episode_number')
    evidence = dict(adapter_contract=CONTRACT, requested_key=key, media_type=kind, plex_guid=raw.get('guid'),
                    observed_at=datetime.now(timezone.utc).isoformat(), presence={}, scopes={})
    for field in ('summary','year','duration','rating','added_at','thumb'):
        v = raw.get(field)
        if field in ('year','duration') and item[field] is None: v=None
        evidence['presence'][field] = 'unavailable' if v is None else ('empty' if v == '' else 'present')
    for name in RELATIONS:
        values, presence = _collection(raw, name)
        evidence['presence'][name] = presence
        evidence['scopes'][name] = dict(scope='direct', source_key=key)
        if name in ('actors','genres') and not values and kind in ('season','episode') and show:
            if show.get('media_type') != 'show' or int(show['rating_key']) != item['show_rating_key']:
                raise MetadataError('series_identity_mismatch')
            values = show.get(name) or []
            evidence['scopes'][name] = dict(scope='series', source_key=item['show_rating_key'])
        item[name] = values
    if show: evidence['show_guid'] = show.get('plex_guid')
    if missing:
        # Missing data must never hide a conflicting/malformed supplied field.
        reason,field = missing[0]
        raise IncompleteMetadata(reason,rating_key=key,field=field)
    item['_ingestion_evidence'] = evidence
    return item


def row_dict(cur, row):
    if row is None: return None
    return dict(row) if isinstance(row, Mapping) else dict(zip((x.name for x in cur.description), row))


def validate_core(item):
    key = integer(item.get('rating_key'), required=True)
    if key <= 0 or not isinstance(item.get('title'), str) or not item['title'].strip():
        raise MetadataError('missing_title')
    identity(item.get('media_type'), item.get('plex_guid'))
    if item['media_type'] in ('movie','episode') and (integer(item.get('duration')) or 0) <= 0:
        raise MetadataError('missing_runtime')
    if item['media_type'] in ('season','episode'):
        for field in ('parent_rating_key','show_rating_key'):
            if integer(item.get(field), required=True) <= 0: raise MetadataError('missing_parent')
        if integer(item.get('season_number'), required=True) < 0: raise MetadataError('invalid_episode_number')
        if item['media_type']=='episode' and integer(item.get('episode_number'), required=True) < 0:
            raise MetadataError('invalid_episode_number')


def validate_candidate(item):
    validate_core(item)
    key=integer(item['rating_key'],required=True)
    evidence = item.get('_ingestion_evidence') or {}
    if evidence.get('adapter_contract') != CONTRACT or evidence.get('requested_key') != key or evidence.get('media_type') != item['media_type'] or evidence.get('plex_guid') != item['plex_guid']:
        raise MetadataError('unvalidated_candidate')
    if not set(RELATIONS) <= set(evidence.get('presence', {})) or not set(RELATIONS) <= set(evidence.get('scopes', {})):
        raise MetadataError('missing_source_presence')
    for name in RELATIONS: _collection(item, name)


def require_schema(cur):
    cur.execute("SELECT to_regclass('public.metadata_ingestion_events') AS relation")
    if row_dict(cur, cur.fetchone())['relation'] is None:
        raise MetadataError('metadata_contract_migration_required')


def writer_lock(cur):
    # Bound waits on non-cooperating row/dictionary writers without relaxing a
    # caller's stricter limit. This is a transaction-local lock guard, not an SLO.
    cur.execute("""SELECT set_config('lock_timeout',
        CASE WHEN current_setting('lock_timeout')::interval=interval '0'
               OR current_setting('lock_timeout')::interval>interval '5 seconds'
        THEN '5s' ELSE current_setting('lock_timeout') END,true)""")
    cur.execute('SELECT pg_try_advisory_xact_lock(%s,%s) AS acquired', LOCK)
    if not row_dict(cur, cur.fetchone())['acquired']: raise Busy('metadata_writer_busy')


def snapshots(cur, rating_keys, *, lock=False):
    credits = []
    for name, (links, dictionary, fk) in RELATIONS.items():
        order = ", 'cast_order', m.cast_order" if name == 'actors' else ''
        credits.append(sql.SQL("""COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id,'name',d.name{})
                      ORDER BY d.id) FROM public.{} m JOIN public.{} d ON d.id=m.{}
                      WHERE m.media_id=l.rating_key),'[]'::jsonb) AS {}""").format(
            sql.SQL(order), sql.Identifier(links), sql.Identifier(dictionary), sql.Identifier(fk), sql.Identifier(name)))
    cur.execute(sql.SQL('SELECT l.*, {} FROM public.library l WHERE l.rating_key=ANY(%s) ORDER BY l.rating_key {}').format(
        sql.SQL(', ').join(credits), sql.SQL('FOR UPDATE OF l' if lock else '')), (list(rating_keys),))
    return {row['rating_key']: row for row in (row_dict(cur, value) for value in cur.fetchall())}


def snapshot(cur, rating_key, *, lock=False):
    return snapshots(cur, [rating_key], lock=lock).get(rating_key)


def parent_metadata(cur, rating_key):
    item = snapshot(cur, rating_key)
    if item:
        for name in RELATIONS: item[name] = [x['name'] for x in item[name]]
    return item


def ingestion_status(cur, rating_key):
    cur.execute('SELECT EXISTS(SELECT 1 FROM public.library WHERE rating_key=%s) AS present', (rating_key,))
    present=row_dict(cur,cur.fetchone())['present']
    cur.execute("SELECT to_regclass('public.metadata_ingestion_events') AS relation")
    if row_dict(cur,cur.fetchone())['relation'] is None:
        return {'status':'historical_unknown' if present else 'absent','accepted':False,'last_change':None}
    cur.execute("""SELECT bool_or(operation='ingest' AND outcome='applied') AS accepted,
        max(event_id) FILTER(WHERE operation IN('complete','correct') AND outcome='applied') AS last_change,
        bool_or(operation='ingest' AND outcome='failed') AS failed
        FROM public.metadata_ingestion_events WHERE rating_key=%s""", (rating_key,))
    row=row_dict(cur,cur.fetchone())
    status=('corrected' if row['last_change'] else 'accepted') if present and row['accepted'] else 'historical_unknown' if present else 'failed_initial' if row['failed'] else 'absent'
    if status == 'failed_initial':
        cur.execute("""SELECT evidence->>'disposition' AS disposition FROM public.metadata_ingestion_events
            WHERE rating_key=%s AND operation='ingest' AND outcome='failed' ORDER BY event_id DESC LIMIT 1""", (rating_key,))
        latest = row_dict(cur, cur.fetchone())
        if latest and latest['disposition'] == 'deferred': status = 'deferred_initial'
    return {'status':status,'accepted':bool(row['accepted'] and present),'last_change':row['last_change']}


def _check_parents(cur, item, *, lock=True, lineage=None, previewed_parent_guids=None):
    kind = item['media_type']
    if kind not in ('season','episode'): return
    parent_key=integer(item.get('parent_rating_key'), required=True)
    show_key=integer(item.get('show_rating_key'), required=True)
    cur.execute('''SELECT rating_key,media_type,plex_guid,parent_rating_key,show_rating_key,season_number
        FROM public.library WHERE rating_key=ANY(%s) ORDER BY rating_key''' + (' FOR SHARE' if lock else ''),
        ([parent_key, show_key],))
    parents = {x['rating_key']: x for x in (row_dict(cur, r) for r in cur.fetchall())}
    if previewed_parent_guids:
        for key, parent in parents.items():
            preview = previewed_parent_guids.get(key)
            if preview and parent['plex_guid'] == preview[0]:
                parent['plex_guid'] = preview[1]
    parent, show = parents.get(parent_key), parents.get(show_key)
    if not parent or not show or show['media_type'] != 'show' or parent['media_type'] != ('season' if kind == 'episode' else 'show'):
        raise MetadataError('unaccepted_parent')
    identity('show', show['plex_guid'])
    if kind == 'episode' and parent['show_rating_key'] != show_key:
        raise MetadataError('wrong_series_parent')
    expected = item.get('_ingestion_evidence', {}).get('show_guid')
    if expected and expected != show['plex_guid']: raise Conflict('series_changed')
    if lineage is None:
        return
    if lineage.get('show_guid') != show['plex_guid']:
        raise Conflict('series_changed')
    if kind == 'episode':
        if parent['parent_rating_key'] != show_key or parent['season_number'] != item['season_number']:
            raise Conflict('season_lineage_mismatch')
        parent_guid = parent['plex_guid']
        if guid_state('season', parent_key, parent_guid) in ('missing', 'provisional'):
            raise IncompleteMetadata('unresolved_season_identity', rating_key=parent_key, field='parent')
        identity('season', parent_guid)
        if lineage.get('season_guid') != parent_guid:
            raise Conflict('season_changed')


EVENT_INSERT = '''INSERT INTO public.metadata_ingestion_events
    (operation_id,rating_key,operation,outcome,contract_version,source_observed_at,
     operator,reason,before_hash,after_hash,evidence,changes)'''


def _event_values(key, operation_id, operation, outcome, *, operator, reason,
                  evidence=None, before=None, after=None, changes=None):
    evidence = evidence or {}
    return (str(operation_id), key, operation, outcome, CONTRACT, evidence.get('observed_at'),
            operator, reason, fingerprint(before) if before else None,
            fingerprint(after) if after else None, Json(evidence), Json(json_value(changes or {})))


def _event(cur, key, operation_id, operation, outcome, **kwargs):
    cur.execute(EVENT_INSERT + ' VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING event_id',
                _event_values(key, operation_id, operation, outcome, **kwargs))
    return row_dict(cur, cur.fetchone())['event_id']


def _replay(cur, key, plan):
    cur.execute("SELECT evidence FROM public.metadata_ingestion_events WHERE operation_id=%s AND rating_key=%s AND outcome='applied'", (str(plan['operation_id']), key))
    row=row_dict(cur,cur.fetchone())
    if row and row['evidence'].get('plan_hash') != fingerprint(plan):
        raise Conflict('operation_id_reused')
    return row is not None


def _write_relationships(cur, key, name, values, *, overwrite_order=False):
    links, dictionary, fk = RELATIONS[name]
    for n, value in enumerate(values):
        if isinstance(value, str): value = dict(name=value, cast_order=n)
        person = value['name'].strip() if name == 'actors' else value['name']
        cur.execute(sql.SQL('INSERT INTO public.{}(name) VALUES(%s) ON CONFLICT(name) DO NOTHING').format(sql.Identifier(dictionary)), (person,))
        columns = ('media_id', fk, 'cast_order') if name == 'actors' else ('media_id', fk)
        placeholders = '%s,id,%s' if name == 'actors' else '%s,id'
        params = (key, value.get('cast_order', n), person) if name == 'actors' else (key, person)
        conflict = 'ON CONFLICT(media_id,actor_id) DO UPDATE SET cast_order=EXCLUDED.cast_order' if name=='actors' and overwrite_order else 'ON CONFLICT DO NOTHING'
        cur.execute(sql.SQL('INSERT INTO public.{}({}) SELECT {} FROM public.{} WHERE name=%s {}').format(
            sql.Identifier(links), sql.SQL(',').join(map(sql.Identifier, columns)),
            sql.SQL(placeholders), sql.Identifier(dictionary),sql.SQL(conflict)), params)


def accept(cur, item, *, operation_id, operator='ingestion'):
    require_schema(cur); writer_lock(cur)
    key = integer(item.get('rating_key'), required=True)
    if snapshot(cur, key, lock=True): return 'skipped_existing'
    evidence = item.get('_ingestion_evidence') or {}
    if evidence.get('requested_key') != key or evidence.get('plex_guid') != item.get('plex_guid') or evidence.get('media_type') != item.get('media_type'):
        raise MetadataError('unvalidated_candidate')
    validate_candidate(item)
    identity(item['media_type'], item['plex_guid'])
    _check_parents(cur, item)
    kind = item['media_type']
    values = dict(item)
    values.update(show_title=item.get('grandparent_title') if kind == 'episode' else
                  (item.get('parent_title') or item.get('grandparent_title')) if kind == 'season' else
                  item['title'] if kind == 'show' else None,
                  episode_title=item['title'] if kind == 'episode' else None,
                  episode_summary=item.get('summary') if kind == 'episode' else None)
    columns = ('rating_key',) + FIELDS
    expressions = [sql.SQL('TO_TIMESTAMP(%s)') if x == 'added_at' else sql.SQL('%s') for x in columns]
    cur.execute(sql.SQL('INSERT INTO public.library({}) VALUES({}) ON CONFLICT(rating_key) DO NOTHING RETURNING rating_key').format(
        sql.SQL(',').join(map(sql.Identifier, columns)), sql.SQL(',').join(expressions)), tuple(values.get(x) for x in columns))
    if cur.fetchone() is None: return 'skipped_existing'
    for name in RELATIONS: _write_relationships(cur, key, name, item[name],overwrite_order=True)
    _event(cur, key, operation_id, 'ingest', 'applied', operator=operator, reason='initial_acceptance',
           evidence=evidence, after=snapshot(cur, key))
    return 'accepted'


def record_failure(cur, key, operation_id, exc, *, operation='ingest', operator='ingestion'):
    require_schema(cur)
    # Never persist arbitrary exception strings (URLs, parameters or credentials).
    diag=getattr(exc,'diag',None)
    evidence={k:v for k,v in {
        'sqlstate':getattr(exc,'pgcode',None),
        'column':getattr(diag,'column_name',None),
        'constraint':getattr(diag,'constraint_name',None),
    }.items() if v}
    _event(cur, key, operation_id, operation, 'failed', operator=operator,
           reason=error_code(exc), evidence=evidence)


def guard_deferral(cur, key):
    """Only a new, safely omitted target may be deferred; reads also support preview."""
    cur.execute('SELECT 1 FROM public.library WHERE rating_key=%s', (key,))
    if cur.fetchone(): return False  # An ordinary concurrent acceptance owns this key.
    cur.execute('SELECT 1 FROM public.library WHERE parent_rating_key=%s OR show_rating_key=%s LIMIT 1', (key,key))
    if cur.fetchone(): raise MetadataError('unsafe_deferral_existing_descendants')
    # Fresh installs/tests need not have optional predictive tables. If a table
    # exists, its errors propagate: unknown dependency coverage is never safe.
    for table in ('metadata_ingestion_events','media_embeddings','recommendations','training_data','user_feedback'):
        cur.execute('SELECT to_regclass(%s) AS relation', ('public.'+table,))
        if row_dict(cur,cur.fetchone())['relation'] is None: continue
        condition = " AND outcome='applied'" if table == 'metadata_ingestion_events' else ''
        cur.execute(sql.SQL('SELECT 1 FROM public.{} WHERE rating_key=%s'+condition+' LIMIT 1').format(sql.Identifier(table)), (key,))
        if cur.fetchone(): raise MetadataError('unsafe_deferral_existing_dependency')
    cur.execute("SELECT to_regclass('public.watch_embeddings') AS vectors,to_regclass('public.watch_history') AS history")
    relations = row_dict(cur,cur.fetchone())
    if relations['vectors'] and not relations['history']:
        raise MetadataError('unsafe_deferral_unknown_watch_coverage')
    if all(relations.values()):
        cur.execute('''SELECT 1 FROM public.watch_embeddings v JOIN public.watch_history h USING(watch_id)
            WHERE h.rating_key=%s LIMIT 1''', (key,))
        if cur.fetchone(): raise MetadataError('unsafe_deferral_existing_watch_vector')
    return True


def record_deferral(cur, key, operation_id, exc):
    require_schema(cur); writer_lock(cur)
    if not isinstance(exc, IncompleteMetadata): raise MetadataError('invalid_deferral')
    if not guard_deferral(cur,key): return 'skipped_existing'
    _event(cur, key, operation_id, 'ingest', 'failed', operator='ingestion', reason=error_code(exc),
           evidence=dict(disposition='deferred', field=exc.field, source_rating_key=exc.rating_key,
                         observed_at=datetime.now(timezone.utc).isoformat()))
    return 'deferred'


def make_plan(cur, key, *, fields=None, relationships=None, operator, reason, mode='correct',
              operation_id=None, evidence=None, before=None, previewed_parent_guids=None, accepted=None):
    if not operator.strip() or not reason.strip() or mode not in ('complete','correct'):
        raise MetadataError('correction_identity_and_reason_required')
    before = snapshot(cur, key) if before is None else before
    if before is None: raise MetadataError('title_not_found')
    fields, relationships = fields or {}, relationships or {}
    if set(fields) - set(FIELDS) or set(relationships) - set(RELATIONS):
        raise MetadataError('unauthorized_field')
    plan = dict(plan_version=CONTRACT, operation_id=str(operation_id or uuid4()), rating_key=key,
                mode=mode, operator=operator, reason=reason, before_hash=fingerprint(before),
                expected_identity={x: before.get(x) for x in ('rating_key','media_type','plex_guid','parent_rating_key','show_rating_key')},
                fields=fields, relationships=relationships,
                preview_before=json_value({x:before.get(x) for x in (*fields,*relationships)}))
    if evidence:
        plan['evidence'] = evidence
    _validate_existing_plan(cur, plan, before, previewed_parent_guids=previewed_parent_guids, accepted=accepted)
    return plan


def _validate_plan(plan, before):
    UUID(plan['operation_id'])
    if plan.get('plan_version') != CONTRACT or plan.get('mode') not in ('complete','correct'):
        raise MetadataError('invalid_plan')
    if not isinstance(plan.get('operator'), str) or not plan['operator'].strip() or not isinstance(plan.get('reason'), str) or not plan['reason'].strip():
        raise MetadataError('correction_identity_and_reason_required')
    fields, relationships = plan['fields'], plan['relationships']
    if not isinstance(fields, dict) or not isinstance(relationships, dict) or set(fields)-set(FIELDS) or set(relationships)-set(RELATIONS):
        raise MetadataError('unauthorized_field')
    evidence = plan.get('evidence', {})
    if not isinstance(evidence, dict):
        raise MetadataError('invalid_plan_evidence')
    guid_evidence = {'guid_lineage', 'inverse_guid_event_id'} & evidence.keys()
    if len(guid_evidence) > 1 or (guid_evidence and 'plex_guid' not in fields):
        raise MetadataError('invalid_plan_evidence')
    for field, value in fields.items():
        missing = before.get(field) in (None, '') or (
            field == 'plex_guid' and guid_state(before['media_type'], before['rating_key'], before[field]) == 'missing')
        if plan['mode'] == 'complete' and not missing and before[field] != value:
            raise Conflict('completion_would_overwrite')
        if field in ('year','duration','season_number','episode_number','parent_rating_key','show_rating_key'):
            integer(value)
            if field in ('season_number','episode_number') and value is not None and int(value) < 0:
                raise MetadataError('invalid_episode_number')
            if field in ('parent_rating_key','show_rating_key') and value is not None and int(value) <= 0:
                raise MetadataError('invalid_parent')
        elif field not in ('rating','added_at') and value is not None and not isinstance(value, str):
            raise MetadataError('invalid_field_type')
    after = {**before, **fields}
    restoring_provisional = ('plex_guid' in fields and
                             guid_state(after['media_type'], before['rating_key'], after['plex_guid']) == 'provisional')
    if set(fields) & {'plex_guid','media_type'}:
        if not restoring_provisional and (after['plex_guid'] or 'media_type' in fields):
            identity(after['media_type'], after['plex_guid'])
    if not restoring_provisional:
        if 'duration' in fields and after['media_type'] in ('movie','episode') and (after['duration'] is None or int(after['duration']) <= 0):
            raise MetadataError('missing_runtime')
        if 'title' in fields and (not isinstance(after['title'], str) or not after['title'].strip()):
            raise MetadataError('missing_title')
    for name, spec in relationships.items():
        if not isinstance(spec,dict) or set(spec) != {'action','values'}:
            raise MetadataError('invalid_relationship_operation')
        action, values = spec.get('action'), spec.get('values')
        if action not in ('add','remove','replace','orders') or not isinstance(values, list):
            raise MetadataError('invalid_relationship_operation')
        if action == 'orders':
            if name != 'actors': raise MetadataError('invalid_order_scope')
            existing = {x['id']: x for x in before['actors']}
            seen = set()
            for v in values:
                if not isinstance(v, dict) or set(v) != {'id','cast_order'}: raise MetadataError('invalid_order')
                ident = integer(v['id'], required=True); order = integer(v['cast_order'],required=plan['mode']=='complete')
                if ident not in existing or ident in seen or (order is not None and order < 0): raise Conflict('order_membership_mismatch')
                if plan['mode'] == 'complete' and existing[ident]['cast_order'] is not None and existing[ident]['cast_order'] != order:
                    raise Conflict('completion_would_reorder')
                seen.add(ident)
        else:
            if plan['mode'] == 'complete': raise MetadataError('membership_requires_correction')
            for v in values:
                if action == 'remove':
                    ident=integer(v, required=True)
                    if ident not in {x['id'] for x in before[name]}: raise Conflict('removal_membership_mismatch')
                elif isinstance(v, str):
                    if not v.strip(): raise MetadataError('blank_credit')
                elif not isinstance(v, dict) or not isinstance(v.get('name'), str) or not v['name'].strip() or set(v)-{'name','cast_order'}:
                    raise MetadataError('invalid_credit')
                elif name == 'actors' and v.get('cast_order') is not None and integer(v['cast_order'], required=True) < 0:
                    raise MetadataError('invalid_order')


def _validate_existing_plan(cur, plan, before, *, lock_parents=False, previewed_parent_guids=None, accepted=None):
    _validate_plan(plan, before)
    if 'plex_guid' in plan['fields']:
        _validate_guid_edit(cur, plan, before, lock_parents=lock_parents, previewed_parent_guids=previewed_parent_guids)
    if accepted is None:
        accepted = ingestion_status(cur, before['rating_key'])['accepted']
    if accepted:
        validate_core({**before, **plan['fields']})


def validate_preview(cur, plan, *, before=None, lock_parents=False, accepted=None):
    key=integer(plan['rating_key'],required=True)
    before=snapshot(cur,key) if before is None else before
    if before is None or fingerprint(before) != plan['before_hash']:
        raise Conflict('stale_preview')
    if plan.get('expected_identity') != {x: before.get(x) for x in ('rating_key','media_type','plex_guid','parent_rating_key','show_rating_key')}:
        raise Conflict('identity_changed')
    if plan.get('preview_before') != json_value({x:before.get(x) for x in (*plan['fields'],*plan['relationships'])}):
        raise Conflict('preview_values_changed')
    _validate_existing_plan(cur, plan, before, lock_parents=lock_parents, accepted=accepted)
    return before


def apply_plan(cur, plan):
    require_schema(cur); writer_lock(cur)
    key = integer(plan['rating_key'], required=True)
    if _replay(cur, key, plan): return 'replayed'
    maturing = 'guid_lineage' in plan.get('evidence', {})
    if maturing:
        # Take the UPDATE's table lock before reading the retained anchor.
        # Predictive publication locks the source before updating embeddings.
        cur.execute('LOCK TABLE public.library IN ROW EXCLUSIVE MODE')
    before = validate_preview(cur, plan, before=snapshot(cur,key,lock=True), lock_parents=True)
    fields=plan['fields']
    if not maturing and set(fields) & {'parent_rating_key','show_rating_key','media_type','plex_guid'}:
        _check_parents(cur, {**before, **fields})
    if fields:
        cur.execute(sql.SQL('UPDATE public.library SET {} WHERE rating_key=%s').format(sql.SQL(',').join(
            sql.SQL('{}=%s').format(sql.Identifier(x)) for x in fields)), (*fields.values(), key))
    for name, spec in plan['relationships'].items():
        links, _, fk = RELATIONS[name]; action, values = spec['action'], spec['values']
        if action == 'orders':
            for v in values:
                cur.execute('UPDATE public.media_actors SET cast_order=%s WHERE media_id=%s AND actor_id=%s', (v['cast_order'], key, v['id']))
        else:
            if action == 'replace': cur.execute(sql.SQL('DELETE FROM public.{} WHERE media_id=%s').format(sql.Identifier(links)), (key,))
            elif action == 'remove':
                cur.execute(sql.SQL('DELETE FROM public.{} WHERE media_id=%s AND {}=ANY(%s)').format(sql.Identifier(links), sql.Identifier(fk)), (key, values))
            if action in ('add','replace'): _write_relationships(cur, key, name, values,overwrite_order=action=='replace')
    after = snapshot(cur, key)
    if before == after: return 'unchanged'
    _event(cur, key, plan['operation_id'], plan['mode'], 'applied', **_correction_evidence(plan, before, after))
    return 'applied'


def _correction_evidence(plan, before, after):
    keys = (*plan['fields'], *plan['relationships'])
    return dict(operator=plan['operator'], reason=plan['reason'], before=before, after=after,
        evidence={**plan.get('evidence', {}), 'plan_hash': fingerprint(plan)},
        changes=dict(before={key: before.get(key) for key in keys}, after={key: after.get(key) for key in keys}))


REFRESH_FIELDS = frozenset(('title','episode_title','show_title','summary','episode_summary','year','duration'))


def _refresh_fields(cur, plans):
    groups = defaultdict(list)
    for plan in plans:
        fields = tuple(sorted(plan['fields']))
        if fields:
            groups[fields].append((plan['rating_key'], *(plan['fields'][name] for name in fields)))
    for fields, values in groups.items():
        assignments = sql.SQL(', ').join(sql.SQL('{}=v.{}::{}').format(
            sql.Identifier(name), sql.Identifier(name), sql.SQL('integer' if name in ('year', 'duration') else 'text'))
            for name in fields)
        statement = sql.SQL('''UPDATE public.library l SET {} FROM (VALUES %s) v(rating_key,{})
                              WHERE l.rating_key=v.rating_key''').format(
                                  assignments, sql.SQL(', ').join(map(sql.Identifier, fields)))
        execute_values(cur, statement, values, page_size=len(values))


def _refresh_relationships(cur, plans):
    for name, (links, dictionary, fk) in RELATIONS.items():
        scoped = {p['rating_key']: p['relationships'][name]['values'] for p in plans if name in p['relationships']}
        if not scoped:
            continue
        keys, names, ranks = [], [], []
        for key, values in scoped.items():
            for order, person in enumerate(values):
                keys.append(key)
                names.append(person)
                ranks.append(order)
        cur.execute(sql.SQL("""INSERT INTO public.{}(name)
                    SELECT DISTINCT label FROM unnest(%s::text[]) t(label) ORDER BY label
                    ON CONFLICT(name) DO NOTHING""").format(sql.Identifier(dictionary)), (names,))
        params = (keys, names, ranks)
        observed = sql.SQL('unnest(%s::integer[],%s::text[],%s::integer[]) AS s(media_id,name,cast_order)')
        table, people, foreign_key = map(sql.Identifier, (links, dictionary, fk))
        cur.execute(sql.SQL('''DELETE FROM public.{} l USING public.{} d
            WHERE l.media_id=ANY(%s) AND l.{}=d.id
            AND NOT EXISTS (SELECT 1 FROM {} WHERE s.media_id=l.media_id AND s.name=d.name)''').format(
                table, people, foreign_key, observed), (list(scoped), *params))
        order_column = sql.SQL(',cast_order') if name == 'actors' else sql.SQL('')
        order_value = sql.SQL(',s.cast_order') if name == 'actors' else sql.SQL('')
        conflict = sql.SQL('''DO UPDATE SET cast_order=EXCLUDED.cast_order
                              WHERE links.cast_order IS DISTINCT FROM EXCLUDED.cast_order''') if name == 'actors' else sql.SQL('DO NOTHING')
        cur.execute(sql.SQL('''INSERT INTO public.{} AS links(media_id,{}{}) SELECT s.media_id,d.id{}
            FROM {} JOIN public.{} d ON d.name=s.name ORDER BY s.media_id,d.id
            ON CONFLICT(media_id,{}) {}''').format(
                table, foreign_key, order_column, order_value, observed, people, foreign_key, conflict), params)


def validate_refresh_plans(cur, plans, *, lock=False):
    """Validate a verified batch and recheck lineage without making any edits."""
    if not plans:
        return [], {}
    require_schema(cur)
    if lock:
        writer_lock(cur)
    keys = [p['rating_key'] for p in plans]
    if len(set(keys)) != len(keys) or any(
        p['mode'] != 'correct' or p.get('evidence', {}).get('catalog_refresh') != CATALOG_REFRESH_SOURCE
        or not set(p['fields']) <= REFRESH_FIELDS
        or any(r['action'] != 'replace' or not all(isinstance(v, str) for v in r['values'])
               for r in p['relationships'].values()) for p in plans
    ):
        raise MetadataError('invalid_catalog_refresh_scope')
    cur.execute('''SELECT rating_key,operation_id::text,evidence->>'plan_hash' AS plan_hash
        FROM public.metadata_ingestion_events WHERE rating_key=ANY(%s) AND outcome='applied'
        AND operation_id=ANY(%s::uuid[])''', (keys, [p['operation_id'] for p in plans]))
    saved = {(row['rating_key'], row['operation_id']): row['plan_hash']
             for row in (row_dict(cur, result) for result in cur.fetchall())}
    todo = []
    for plan in plans:
        identity = (plan['rating_key'], plan['operation_id'])
        if identity not in saved:
            todo.append(plan)
        elif saved[identity] != fingerprint(plan):
            raise Conflict('operation_id_reused')
    if not todo:
        return [], {}
    keys = [p['rating_key'] for p in todo]
    cur.execute('''SELECT DISTINCT rating_key FROM public.metadata_ingestion_events
                   WHERE rating_key=ANY(%s) AND operation='ingest' AND outcome='applied' ''', (keys,))
    accepted = {row_dict(cur, row)['rating_key'] for row in cur.fetchall()}
    parent_keys = {int(key) for p in todo for key in p['evidence'].get('verified_parents', {})}
    parents = {}
    parent_titles = {}
    if parent_keys:
        cur.execute('''SELECT rating_key,title,media_type,plex_guid,parent_rating_key,show_rating_key,season_number
            FROM public.library WHERE rating_key=ANY(%s) ORDER BY rating_key''' + (' FOR SHARE' if lock else ''),
                    (sorted(parent_keys),))
        for result in cur.fetchall():
            row = row_dict(cur, result)
            key = row.pop('rating_key')
            parent_titles[key] = row.pop('title')
            parents[str(key)] = row
    before = snapshots(cur, keys, lock=lock)
    proposed = {plan['rating_key']: plan for plan in todo}
    for plan in todo:
        key = plan['rating_key']
        if key not in before:
            raise Conflict('stale_preview')
        validate_preview(cur, plan, before=before[key], accepted=key in accepted)
        if plan['evidence']['verified_guid'] != before[key]['plex_guid']:
            raise Conflict('identity_changed')
        anchors = plan['evidence'].get('verified_parents', {})
        expected_keys = {str(before[key][field]) for field in ('parent_rating_key','show_rating_key')} \
                        if before[key]['media_type'] in ('episode','season') else set()
        if anchors.keys() != expected_keys or any(parents.get(k) != value for k,value in anchors.items()):
            raise Conflict('parent_lineage_changed')
        if expected_keys:
            show_key = before[key]['show_rating_key']
            show_plan = proposed.get(show_key, {})
            if 'show_title' in plan['fields']:
                title = show_plan.get('fields', {}).get('title', parent_titles[show_key])
                if clean(title) != plan['fields']['show_title']:
                    raise Conflict('parent_title_changed')
            for name, inherited_key in plan['evidence'].get('inherited_relationships', {}).items():
                if (inherited_key != show_key or name not in plan['relationships']
                        or show_plan.get('relationships', {}).get(name) != plan['relationships'][name]):
                    raise Conflict('inherited_relationship_scope_changed')
    return todo, before


def apply_refresh_plans(cur, plans):
    """Apply observed corrections under the normal writer lock and receipt contract."""
    todo, before = validate_refresh_plans(cur, plans, lock=True)
    if not todo:
        return []
    _refresh_fields(cur, todo)
    _refresh_relationships(cur, todo)
    after = snapshots(cur, before)
    applied = [plan for plan in todo if before[plan['rating_key']] != after[plan['rating_key']]]
    if applied:
        receipts = [_event_values(p['rating_key'], p['operation_id'], p['mode'], 'applied',
                    **_correction_evidence(p, before[p['rating_key']], after[p['rating_key']])) for p in applied]
        execute_values(cur, EVENT_INSERT + ' VALUES %s', receipts, page_size=len(receipts))
    return applied


def _check_guid_source(raw, key, kind):
    if not isinstance(raw, dict) or integer(raw.get('rating_key'), required=True) != key or raw.get('media_type') != kind:
        raise Conflict('guid_identity_mismatch')


def _check_retained_guid(cur, key, allowed):
    # Use an existing retained identity anchor if available; never read vectors
    # or change the independently owned predictive source/provenance.
    cur.execute("SELECT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='media_embeddings' AND column_name='provenance') AS available")
    if row_dict(cur,cur.fetchone())['available']:
        cur.execute("SELECT provenance->'source'->>'plex_guid' AS guid FROM public.media_embeddings WHERE rating_key=%s", (key,))
        anchor=row_dict(cur,cur.fetchone())
        if anchor and anchor['guid'] and anchor['guid'] not in allowed:
            raise Conflict('retained_identity_conflict')


def _applied_event(cur, event_id):
    cur.execute("SELECT * FROM public.metadata_ingestion_events WHERE event_id=%s AND outcome='applied'", (event_id,))
    return row_dict(cur, cur.fetchone())


def _validate_guid_edit(cur, plan, before, *, lock_parents, previewed_parent_guids):
    key, kind = before['rating_key'], before['media_type']
    fields, evidence = plan['fields'], plan.get('evidence', {})
    guid = fields['plex_guid']
    if guid_state(kind, key, guid) == 'provisional':
        event_id = evidence.get('inverse_guid_event_id')
        event = _applied_event(cur, event_id) if type(event_id) is int and event_id > 0 else None
        if (not event or event['rating_key'] != key or event['operation'] != 'correct'
                or not event['evidence'].get('guid_lineage') or event['after_hash'] != plan['before_hash']
                or event['changes']['before'] != fields or plan['relationships'] or plan['mode'] != 'correct'
                or event['before_hash'] != fingerprint({**before, **fields})
                or guid_state(kind, key, before['plex_guid']) != 'canonical'):
            raise Conflict('provisional_guid_requires_maturation_inverse')
        return

    lineage = evidence.get('guid_lineage')
    if 'inverse_guid_event_id' in evidence:
        raise Conflict('invalid_maturation_inverse')
    if guid_state(kind, key, before['plex_guid']) != 'provisional':
        if 'guid_lineage' in evidence:
            raise Conflict('expected_provisional_guid')
        return
    allowed = {'plex_guid', *MATURATION_FIELDS}
    if kind == 'episode':
        allowed.update(EPISODE_MATURATION_FIELDS)
    if (kind not in TV_LINEAGE or not isinstance(guid, str) or not guid.startswith(f'plex://{kind}/')
            or not isinstance(lineage, dict) or lineage.get('plex_guid') != guid
            or plan['mode'] != 'correct' or plan['relationships'] or set(fields) - allowed):
        raise Conflict('provisional_guid_requires_verified_lineage')
    for field in TV_LINEAGE[kind]:
        if type(lineage.get(field)) is not int or lineage[field] != before[field]:
            raise Conflict('guid_lineage_mismatch')
    validate_core({**before, **fields})
    _check_parents(cur, before, lock=lock_parents, lineage=lineage, previewed_parent_guids=previewed_parent_guids)
    _check_retained_guid(cur, key, (before['plex_guid'], guid))


def _maturation_plan(cur, before, raw, fetch_parent, *, operator, previewed_parent_guids):
    key, kind = before['rating_key'], before['media_type']
    state = guid_state(kind, key, raw.get('guid'))
    if state == 'invalid':
        raise MetadataError('unresolved_identity')
    if kind not in TV_LINEAGE:
        return None
    coordinates = {field: integer(raw.get(source)) for field, source in TV_LINEAGE[kind].items()}
    if any(value is not None and value != before[field] for field, value in coordinates.items()):
        raise Conflict('guid_lineage_mismatch')
    if state in ('missing', 'provisional'):
        return None
    if not raw['guid'].startswith(f'plex://{kind}/') or fetch_parent is None:
        raise Conflict('provisional_guid_requires_verified_lineage')

    # Only descriptive values can fall back to the stored record. Source
    # coordinates must be supplied and are checked against the locked row.
    payload = dict(raw)
    title = raw.get('title')
    has_title = isinstance(title, str) and bool(title.strip())
    if title is None or isinstance(title, str) and not has_title:
        payload['title'] = before['title']
    if kind == 'episode' and integer(raw.get('duration')) in (None, 0):
        payload['duration'] = before['duration']
    item = normalize_metadata(key, payload)
    validate_candidate(item)

    show_key = item['show_rating_key']
    show = fetch_parent(show_key)
    _check_guid_source(show, show_key, 'show')
    identity('show', show.get('guid'))
    lineage = dict(coordinates, plex_guid=item['plex_guid'], show_guid=show['guid'])
    if kind == 'episode':
        parent_key = item['parent_rating_key']
        season = fetch_parent(parent_key)
        _check_guid_source(season, parent_key, 'season')
        if (integer(season.get('parent_rating_key'), required=True) != show_key
                or integer(season.get('media_index'), required=True) != item['season_number']):
            raise Conflict('season_lineage_mismatch')
        lineage['season_guid'] = season.get('guid')
        if guid_state('season', parent_key, lineage['season_guid']) == 'invalid':
            raise MetadataError('unresolved_season_identity')

    descriptive = {field: item[field] for field in MATURATION_FIELDS}
    if kind == 'episode':
        descriptive.update(duration=item['duration'], episode_title=title if has_title else None,
                           episode_summary=item['summary'])
    if (descriptive['year'] or 0) <= 0:
        descriptive.pop('year')
    fields = {field: value for field, value in descriptive.items()
              if value and (not isinstance(value, str) or value.strip()) and value != before[field]}
    fields['plex_guid'] = item['plex_guid']
    return make_plan(cur, key, fields=fields, operator=operator, reason='provisional_guid_maturation',
                     evidence={'guid_lineage': lineage, 'observed_at': item['_ingestion_evidence']['observed_at']},
                     before=before, previewed_parent_guids=previewed_parent_guids)


def guid_plan(cur, key, raw, *, operator='ingestion', fetch_parent=None, previewed_parent_guids=None):
    before = snapshot(cur, key)
    if before is None: raise MetadataError('title_not_found')
    kind = before['media_type']
    _check_guid_source(raw, key, kind)
    state = guid_state(kind, key, before['plex_guid'])
    if state == 'provisional':
        return _maturation_plan(cur, before, raw, fetch_parent, operator=operator, previewed_parent_guids=previewed_parent_guids)

    identity(kind, raw.get('guid'))
    if raw.get('title') != before['title'] or (before.get('year') and integer(raw.get('year')) != before['year']):
        raise Conflict('ambiguous_key_reuse')
    for source, field in [('parent_rating_key','parent_rating_key'),('grandparent_rating_key','show_rating_key')]:
        if kind in ('season','episode') and (source != 'grandparent_rating_key' or kind == 'episode'):
            if integer(raw.get(source)) != before.get(field): raise Conflict('guid_parent_mismatch')
    if state != 'missing':
        if before['plex_guid'] != raw['guid']: raise Conflict('existing_guid_conflict')
        return None
    _check_retained_guid(cur, key, (raw['guid'],))
    return make_plan(cur, key, fields={'plex_guid':raw['guid']}, operator=operator,
                     reason='missing_guid', mode='complete', before=before)


def cast_order_plan(cur, key, raw, *, operator, reason, reorder=False):
    before = snapshot(cur, key)
    if before is None: raise MetadataError('title_not_found')
    if not isinstance(raw, dict) or integer(raw.get('rating_key'), required=True) != key or raw.get('media_type') != before['media_type'] or raw.get('guid') != before['plex_guid']:
        raise Conflict('cast_identity_mismatch')
    names, _ = _collection(raw, 'actors')
    by_name = {x['name']: x for x in before['actors']}; values=[]; seen=set()
    for n, name in enumerate(names):
        name=name.strip()
        if name in seen: raise Conflict('ambiguous_duplicate_source_actor')
        seen.add(name); row=by_name.get(name)
        if row and (reorder or row['cast_order'] is None): values.append({'id':row['id'],'cast_order':n})
    known = {x['cast_order']:x['id'] for x in before['actors'] if x['cast_order'] is not None}
    if not reorder and any(v['cast_order'] in known and known[v['cast_order']] != v['id'] for v in values):
        raise Conflict('order_collision_requires_explicit_reorder')
    return make_plan(cur, key, relationships={'actors':{'action':'orders','values':values}},
                     operator=operator, reason=reason, mode='correct' if reorder else 'complete')


def inverse_plan(cur, event_id, *, operator, reason):
    """Prepare, never apply, a scoped reversal of an existing-title edit."""
    require_schema(cur)
    event = _applied_event(cur, event_id)
    if event is None or event['operation']=='ingest':
        raise MetadataError('only_existing_title_changes_are_reversible')
    current=snapshot(cur,event['rating_key'])
    if current is None or fingerprint(current)!=event['after_hash']:
        raise Conflict('title_changed_since_correction')
    before=event['changes']['before'];fields={k:v for k,v in before.items() if k in FIELDS};relations={}
    for name in set(before)&set(RELATIONS):
        old,now=before[name],current[name]
        if name=='actors' and {x['id'] for x in old}=={x['id'] for x in now}:
            # Restoring a NULL order is an explicit correction, not completion.
            relations[name]={'action':'orders','values':[{'id':x['id'],'cast_order':x['cast_order']} for x in old]}
        else:
            values=[{k:x[k] for k in ('name','cast_order') if k in x} for x in old]
            relations[name]={'action':'replace','values':values}
    evidence = {'inverse_guid_event_id': event['event_id']} if event['evidence'].get('guid_lineage') else None
    if ('title' in fields and event['evidence'].get('catalog_refresh') == CATALOG_REFRESH_SOURCE
            and event['evidence'].get('verified_guid') == current['plex_guid']):
        evidence = {**(evidence or {}), 'catalog_refresh_inverse': event['event_id'], 'verified_guid': current['plex_guid']}
    return make_plan(cur,event['rating_key'],fields=fields,relationships=relations,
                     operator=operator,reason=reason,mode='correct',evidence=evidence,before=current)
