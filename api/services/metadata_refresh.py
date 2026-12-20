"""Compare verified Plex observations with the existing catalog correction scope."""
import re

from api.predictive.contracts import ContractError, clean, names, number
from api.predictive.recovery import IdentityError, stable_identity
from . import metadata_ingestion as ingestion

REFRESH_SOURCE = ingestion.CATALOG_REFRESH_SOURCE
# Sub-second differences are eligible for routine sync. A larger difference can
# represent a different edition, even when Plex keeps the same work GUID.
RUNTIME_PRECISION_MS = 1000
CREDIT_FIELDS = {'actors': 'Role', 'directors': 'Director', 'genres': 'Genre'}


def observed_integer(value):
    try:
        return ingestion.integer(value)
    except ingestion.MetadataError:
        return None


def exact_component(row, raw, origin):
    if not row or not raw or not origin or origin.get('source') != 'plex-current':
        return False
    key = str(row['rating_key'])
    try:
        stable_identity(row['media_type'], row['plex_guid'])
    except IdentityError:
        return False
    return (str(raw.get('ratingKey')) == origin.get('original_key') == origin.get('resolved_key') == key
            and raw.get('guid') == row['plex_guid'] == origin.get('verified_guid')
            and raw.get('type') == row['media_type'])


def verified_item(row, raw, origins, raws, catalog):
    """Require exact identity and checked coordinates at each local parent."""
    if not exact_component(row, raw, origins.get('media')):
        return False
    kind = row['media_type']
    if kind in ('season', 'episode'):
        show = catalog.get(str(row['show_rating_key']))
        if not exact_component(show, raws.get('show'), origins.get('show')):
            return False
        if kind == 'season':
            return (row['parent_rating_key'] == row['show_rating_key']
                    and str(raw.get('parentRatingKey')) == str(row['show_rating_key'])
                    and row['season_number'] is not None and observed_integer(raw.get('index')) == row['season_number'])
        season = catalog.get(str(row['parent_rating_key']))
        season_raw = raws.get('season')
        return (exact_component(season, season_raw, origins.get('season'))
                and season['show_rating_key'] == row['show_rating_key']
                and season['parent_rating_key'] == row['show_rating_key']
                and season['season_number'] == row['season_number']
                and str(season_raw.get('parentRatingKey')) == str(row['show_rating_key'])
                and observed_integer(season_raw.get('index')) == row['season_number']
                and str(raw.get('parentRatingKey')) == str(row['parent_rating_key'])
                and str(raw.get('grandparentRatingKey')) == str(row['show_rating_key'])
                and row['season_number'] is not None and observed_integer(raw.get('parentIndex')) == row['season_number']
                and row['episode_number'] is not None and observed_integer(raw.get('index')) == row['episode_number'])
    return True


def audit_context(cur, keys):
    """Find prior manual ownership and distinguish direct from inherited credits."""
    cur.execute('''SELECT rating_key,operation,evidence,changes FROM public.metadata_ingestion_events
        WHERE rating_key=ANY(%s) AND outcome='applied' ORDER BY event_id''', (list(keys),))
    return receipt_context(ingestion.row_dict(cur, result) for result in cur.fetchall())


def receipt_context(receipts):
    contexts = {}
    for row in receipts:
        ctx = contexts.setdefault(row['rating_key'], {'manual': set(), 'direct': set(), 'inherited': {}})
        evidence = row['evidence'] or {}
        if row['operation'] == 'ingest':
            ctx['accepted'] = True
            ctx['direct'].update(k for k, value in evidence.get('scopes', {}).items()
                                 if value.get('scope') == 'direct')
            ctx['inherited'].update((k, value['source_key']) for k, value in evidence.get('scopes', {}).items()
                                    if value.get('scope') == 'series' and value.get('source_key') is not None)
        elif evidence.get('catalog_refresh') == REFRESH_SOURCE:
            ctx['direct'].update(evidence.get('direct_relationships', ()))
        else:
            ctx['manual'].update((row['changes'] or {}).get('after', {}))
    return contexts


def credit_names(raw, field):
    values = raw.get(field)
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        return None
    if any(not clean(value.get('tag', value.get('name'))) for value in values):
        return None
    if field == 'Role':
        # The same ordering as contracts.metadata(), without the encoder's limit.
        values = [value for _, value in sorted(enumerate(values), key=lambda pair: (
            pair[1].get('order') is None,
            number(pair[1]['order']) if pair[1].get('order') is not None else pair[0], pair[0]))]
    return names(values, ordered=field == 'Role')


def compare(row, raw, origins, raws, catalog, context=None, *, show_title=None, normalized=None, show_relationships=None):
    """Return a correction delta and reasons using the writer's existing fields."""
    fields, relationships, deferred = {}, {}, {}
    inherited = {}
    result = dict(fields=fields, relationships=relationships, deferred=deferred, equivalent=0, inherited=inherited)
    if not verified_item(row, raw, origins, raws, catalog):
        deferred['identity'] = 'identity_or_lineage_not_verified'
        return result
    context = context or {}
    manual, direct = context.get('manual', set()), context.get('direct', set())
    kind = row['media_type']
    normalized = normalized or {}

    def compare_fields(keys, value, *, text=False, reason=None):
        different = [key for key in keys if (clean(row[key]) if text else row[key]) != value]
        result['equivalent'] += len(keys) - len(different)
        if not different:
            return
        if reason or value is None or manual.intersection(keys):
            for key in different:
                deferred[key] = reason or ('source_unavailable' if value is None else 'manual_correction')
        else:
            fields.update({key: value for key in different})

    title = normalized['title'] if 'title' in normalized else clean(raw.get('title'))
    summary = normalized['synopsis'] if 'synopsis' in normalized else clean(raw.get('summary'))
    compare_fields(('title', 'episode_title') if kind == 'episode' else ('title', 'show_title') if kind == 'show' else ('title',),
                   title, text=True)
    compare_fields(('summary', 'episode_summary') if kind == 'episode' else ('summary',), summary, text=True)
    if kind in ('episode', 'season'):
        compare_fields(('show_title',), clean(show_title), text=True)
    year = observed_integer(raw.get('year'))
    compare_fields(('year',), year if year and year > 0 else None)
    runtime = observed_integer(raw.get('duration'))
    old = row['duration']
    runtime_reason = None
    if runtime is None or runtime <= 0:
        runtime = None
    elif runtime != old:
        if kind not in ('episode', 'movie'):
            runtime_reason = 'nonplayable_runtime_scope'
        elif old and abs(runtime - old) >= RUNTIME_PRECISION_MS:
            runtime_reason = 'runtime_edition_review'
    compare_fields(('duration',), runtime, reason=runtime_reason)
    # Plex thumbnail version suffixes can change during descriptive refreshes.
    # Keep the established poster route/cache identity for the same asset.
    thumb = raw.get('thumb')
    if isinstance(thumb, str) and thumb and thumb != row['thumb_path']:
        asset = rf'/library/metadata/{row["rating_key"]}/thumb(?:/\d+)?'
        if re.fullmatch(asset, thumb) and re.fullmatch(asset, row['thumb_path'] or ''):
            result['equivalent'] += 1
        else:
            deferred['thumb_path'] = 'artwork_scope_review'

    for rel, source_field in CREDIT_FIELDS.items():
        existing = row[rel]
        if rel == 'actors':
            existing = sorted(existing, key=lambda credit: (credit['cast_order'] is None,
                              credit['cast_order'] or 0, credit['name']))
        before = names([credit['name'] for credit in existing], ordered=rel == 'actors')
        try:
            after = credit_names(raw, source_field)
        except (ContractError, TypeError, ValueError, OverflowError):
            after = None
        inherited_key = context.get('inherited', {}).get(rel)
        show_change = (show_relationships or {}).get(rel)
        use_parent = (kind in ('episode', 'season') and rel in ('actors', 'genres') and
                      inherited_key == row['show_rating_key'] and after is None and show_change is not None)
        if use_parent:
            after = show_change['values']
        if after == before or (after is None and not before):
            result['equivalent'] += 1
        elif rel in manual:
            deferred[rel] = 'manual_correction'
        elif kind in ('episode', 'season') and rel in ('actors', 'genres') and before and rel not in direct and not use_parent:
            deferred[rel] = 'direct_vs_inherited_scope_unknown'
        elif after is None:
            deferred[rel] = 'credit_collection_unavailable'
        elif not after:
            deferred[rel] = 'credit_clear_requires_review'
        else:
            relationships[rel] = {'action': 'replace', 'values': after}
            if use_parent:
                inherited[rel] = inherited_key
    return result


def parent_anchors(row, catalog):
    if row['media_type'] not in ('season', 'episode'):
        return {}
    keys = {str(row['parent_rating_key']), str(row['show_rating_key'])}
    fields = ('media_type', 'plex_guid', 'parent_rating_key', 'show_rating_key', 'season_number')
    return {key: {field: catalog[key][field] for field in fields} for key in sorted(keys, key=int)}


def make_plan(cur, row, change, *, observed_at, raw_hash, parents, accepted=False):
    return ingestion.make_plan(cur, row['rating_key'], before=row, fields=change['fields'],
        relationships=change['relationships'], operator='predictive-metadata-refresh',
        reason='Verified Plex catalog metadata refresh', accepted=accepted, evidence={
            'catalog_refresh': REFRESH_SOURCE, 'verified_guid': row['plex_guid'],
            'observed_at': observed_at, 'raw_inputs_hash': raw_hash,
            'verified_parents': parents,
            'direct_relationships': sorted(change['relationships'].keys() - change['inherited'].keys()),
            'inherited_relationships': change['inherited'],
        })
