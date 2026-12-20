"""One Plex revision scan and shared, verified observations for a daily run."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import time

from psycopg2.extras import RealDictCursor

from api.services import metadata_ingestion as ingestion, metadata_refresh as catalog_refresh
from .contracts import ContractError, clean, fingerprint
from .recovery import POLICY, Resolver, context_keys, load_associations
from .source import read_media


class MediaMetadata:
    def __init__(self, plex, sources, associations):
        self.resolver = Resolver(plex, sources, associations)
        self.resolver.catalog = []
        self.revisions = {}
        self.observations = {}
        self.retained = set()
        self.retained_at = {}
        self.reusable = set()
        for row in plex.catalog():
            self.resolver.catalog.append({k: row.get(k) for k in ('ratingKey', 'type', 'guid', 'parentRatingKey', 'index')})
            if row.get('updatedAt') is not None:
                self.revisions[str(row['ratingKey'])] = fingerprint({k: row.get(k) for k in (
                    'updatedAt', 'guid', 'type', 'parentRatingKey', 'grandparentRatingKey')})

    def signature(self, base, keys):
        if keys and all(key in self.revisions for key in keys):
            return fingerprint(dict(source=base, revisions=[(key, self.revisions[key]) for key in keys]))
        return None

    def observe(self, key):
        if key not in self.observations:
            self.observations[key] = self.resolver.payload(self.resolver.sources[key])
        return self.observations[key]

    def source(self, key, base, previous, as_of, allow_stored_history):
        if key not in self.observations:
            if key in self.reusable or (previous.get('_revision') and
                    previous['_revision'] == self.signature(base, previous.get('_revision_keys'))):
                return previous
        value, _, origin = self.observe(key)
        components = origin['components'].values()
        if not allow_stored_history and any(c['source'] == 'stored-library' for c in components):
            raise ContractError('Stored-only descriptive recovery needs explicit --allow-stored-history approval')
        keys = sorted({str(c['resolved_key']) for c in components if c.get('resolved_key')})
        retained = self.retained.intersection(keys)
        recovery = dict(policy=POLICY, reason='Verified live identity recovery; stored history only when explicitly allowed',
                        approved_at=as_of)
        if retained:
            recovery['retained_component_observed_at'] = {k: self.retained_at[k] for k in sorted(retained)}
        return dict(base, metadata=value, metadata_origin=origin, _metadata_recovery=recovery,
                    _revision_keys=keys, _revision=None if retained else self.signature(base, keys))


def _snapshot_candidates(conn, rating_keys):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        records = read_media(cur, revisions=True)
    conn.rollback()
    by_key = {str(row['rating_key']): row for row in records}
    selected = set(str(key) for key in rating_keys) if rating_keys is not None else set(by_key)
    if not selected <= by_key.keys():
        raise ingestion.MetadataError('refresh_rating_key_not_accepted')
    revisions = {key: (row.pop('revision'), row.pop('revision_keys')) for key, row in by_key.items()}
    return by_key, selected, revisions


def _fallback_associations(conn, keys, known_live):
    cache = {}
    keys = set(keys)
    missing = keys - known_live

    def lookup(key):
        if key not in cache:
            batch = (missing if key in missing else keys) - cache.keys()
            batch.add(key)
            try:
                found = load_associations(conn, sorted(batch, key=int))
                cache.update({k: found.get(k, {}) for k in batch})
            finally:
                conn.rollback()
        return cache[key]

    return lookup


def _read_comparison(conn, keys):
    key_numbers = [int(k) for k in keys]
    with conn.cursor() as cur:
        ingestion.require_schema(cur)
        before = ingestion.snapshots(cur, key_numbers)
        context = catalog_refresh.audit_context(cur, key_numbers)
    conn.rollback()
    return before, context


def _retain_components(conn, refresh, before, changes):
    """Keep an exactly attributable prior component when verified values disappear."""
    review = {int(key): change for key, change in changes.items() if
              any(change['deferred'].get(field) == 'source_unavailable' for field in ('summary','year'))
              or any(change['deferred'].get(field) == 'credit_collection_unavailable' for field in catalog_refresh.CREDIT_FIELDS)
              or (before[int(key)]['media_type'] in ('movie','episode') and change['deferred'].get('duration')
                  in ('source_unavailable', 'runtime_edition_review', 'manual_correction'))}
    if not review:
        return
    with conn.cursor() as cur:
        cur.execute("SELECT rating_key,provenance->'source' FROM public.media_embeddings WHERE rating_key=ANY(%s)", (list(review),))
        previous = dict(cur.fetchall())
    conn.rollback()
    for num, change in review.items():
        key = str(num)
        saved = previous.get(int(key)) or {}
        origin = saved.get('metadata_origin', {})
        raws, components = origin.get('raw_inputs', {}), origin.get('components', {})
        raw, component = raws.get('media'), components.get('media')
        row = before[num]
        if (not catalog_refresh.verified_item(row, raw, components, raws, refresh.resolver.sources)
                or origin.get('raw_inputs_hash') != fingerprint(raws)):
            continue
        deferred = change['deferred']
        hold_runtime = (deferred.get('duration') in ('source_unavailable', 'runtime_edition_review', 'manual_correction')
                        and row['media_type'] in ('movie', 'episode') and row['duration'] is not None
                        and row['duration'] == catalog_refresh.observed_integer(raw.get('duration')))
        missing_fields = any(deferred.get(field) == 'source_unavailable' and row[field] is not None
             and (clean(row[field]) if field == 'summary' else row[field])
                 == (clean(raw.get(raw_field)) if field == 'summary' else catalog_refresh.observed_integer(raw.get(raw_field)))
                             for field, raw_field in (('summary', 'summary'), ('year', 'year')))
        missing_credits = any(deferred.get(field) == 'credit_collection_unavailable'
                              and catalog_refresh.credit_names(raw, tag)
                              for field, tag in catalog_refresh.CREDIT_FIELDS.items())
        if hold_runtime or missing_fields or missing_credits:
            refresh.retained.add(key)
            recovery = saved.get('_metadata_recovery', {})
            refresh.retained_at[key] = recovery.get('retained_component_observed_at', {}).get(key, recovery.get('approved_at'))
            refresh.resolver.cache[key] = (raw, component)
    if refresh.retained:
        # A child's projection may depend on a retained parent. All details are
        # already in the resolver cache, including historical fallback results.
        for key, (_, _, origin) in list(refresh.observations.items()):
            if any(c.get('resolved_key') in refresh.retained for c in origin['components'].values()):
                del refresh.observations[key]


def _plan_changes(refresh, keys, before, context):
    changes = {}
    effective_titles = {}
    order = {'show': 0, 'season': 1, 'movie': 1, 'episode': 2}
    for key in sorted(keys, key=lambda key: (order[refresh.resolver.sources[key]['media_type']], int(key))):
        row = before[int(key)]
        normalized, _, origin = refresh.observe(key)
        raws = origin['raw_inputs']
        parent_key = str(row['show_rating_key'])
        show_title = effective_titles.get(parent_key, refresh.resolver.sources.get(parent_key, {}).get('title'))
        change = catalog_refresh.compare(row, raws['media'], origin['components'], raws, refresh.resolver.sources,
                                         context.get(int(key)), show_title=show_title, normalized=normalized,
                                         show_relationships=changes.get(parent_key, {}).get('relationships'))
        if row['media_type'] == 'show':
            effective_titles[key] = change['fields'].get('title', row['title'])
        changes[key] = change
    return changes


def _apply_catalog_changes(conn, plans):
    try:
        with conn.cursor() as cur:
            applied = ingestion.apply_refresh_plans(cur, plans)
        if applied:
            first = applied[0]
            ingestion.commit_metadata(conn, first['rating_key'], first['operation_id'])
        else:
            conn.rollback()
        return applied
    except ingestion.CommitUncertain:
        raise
    except Exception:
        conn.rollback()
        raise


def refresh_catalog(conn, plex, *, apply=False, rating_keys=None, log=None):
    """Preview or apply verified catalog corrections, before the final run snapshot."""
    started = time.monotonic()
    baseline, selected, previous_revisions = _snapshot_candidates(conn, rating_keys)
    refresh = MediaMetadata(plex, baseline, {})
    targets = {key for key in selected if rating_keys is not None or not previous_revisions[key][0]
               or refresh.signature(baseline[key], previous_revisions[key][1]) != previous_revisions[key][0]}
    refresh.reusable = selected - targets
    refresh.resolver.associations = _fallback_associations(
        conn, context_keys(baseline, targets), {str(row['ratingKey']) for row in refresh.resolver.catalog})
    keys = sorted(targets, key=int)
    before, context = _read_comparison(conn, keys) if keys else ({}, {})
    if len(before) != len(keys):
        raise ContractError('Catalog changed during metadata refresh inspection')
    changes = _plan_changes(refresh, keys, before, context)
    _retain_components(conn, refresh, before, changes)
    if refresh.retained:
        for key in refresh.retained:
            change = changes[key]
            for attr in (*change['fields'], *change['relationships']):
                change['deferred'][attr] = 'prior_verified_component_retained'
            change['fields'].clear()
            change['relationships'].clear()
            change['inherited'].clear()
        for key in keys:
            row = before[int(key)]
            if str(row['show_rating_key']) in refresh.retained and key not in refresh.retained:
                if changes[key]['fields'].pop('show_title', None) is not None:
                    changes[key]['deferred']['show_title'] = 'prior_verified_parent_retained'
                for rel in changes[key]['inherited']:
                    changes[key]['relationships'].pop(rel)
                    changes[key]['deferred'][rel] = 'prior_verified_parent_retained'
                changes[key]['inherited'].clear()
            refresh.observe(key)

    plans = []
    details = []
    observed_at = datetime.now(timezone.utc).isoformat()
    with conn.cursor() as cur:
        for key, change in changes.items():
            row = before[int(key)]
            if change['fields'] or change['relationships']:
                _, _, origin = refresh.observe(key)
                plans.append(catalog_refresh.make_plan(cur, row, change, observed_at=observed_at,
                    raw_hash=origin['raw_inputs_hash'], parents=catalog_refresh.parent_anchors(row, baseline),
                    accepted=context.get(int(key), {}).get('accepted', False)))
            details.append(dict(rating_key=int(key), title=row['title'], **change))
    conn.rollback()
    applied_keys = set()
    write_seconds = 0.0
    expected = baseline
    if apply and plans:
        writing = time.monotonic()
        for plan in _apply_catalog_changes(conn, plans):
            key = str(plan['rating_key'])
            applied_keys.add(key)
            expected[key].update({k: v for k, v in plan['fields'].items() if k in expected[key]})
        write_seconds = time.monotonic() - writing
    reason_counts = Counter(reason for change in changes.values() for reason in change['deferred'].values())
    stats = dict(metadata_observed=len(refresh.resolver.cache), metadata_compared=len(changes),
                 metadata_differences=sum(len(c['fields']) + len(c['relationships']) +
                    sum(reason in ('manual_correction', 'runtime_edition_review', 'prior_verified_component_retained',
                                   'prior_verified_parent_retained') for reason in c['deferred'].values()) for c in changes.values()),
                 metadata_corrections=len(applied_keys), metadata_equivalent=sum(c['equivalent'] for c in changes.values()),
                 metadata_deferred=sum(bool(c['deferred']) for c in changes.values()),
                 metadata_conflicts=reason_counts['identity_or_lineage_not_verified'] + reason_counts['direct_vs_inherited_scope_unknown'],
                 metadata_seconds=time.monotonic() - started, metadata_write_seconds=write_seconds,
                 metadata_revision_scans=1, metadata_detail_requests=refresh.resolver.detail_requests)
    if log:
        for detail in details:
            attrs = sorted(set(detail['fields']) | set(detail['relationships']))
            if attrs and str(detail['rating_key']) in applied_keys:
                log('source_sync', 'metadata_corrected', rating_key=detail['rating_key'], title=detail['title'], attributes=attrs)
            if detail['deferred']:
                log('source_sync', 'metadata_deferred', rating_key=detail['rating_key'], title=detail['title'],
                    reasons=detail['deferred'])
        log('source_sync', 'metadata_refresh', **stats, reasons=dict(reason_counts))
    report = dict(metrics=stats, reasons=reason_counts, observations=details, proposed_corrections=len(plans))
    if not apply:
        report['plan_type'] = catalog_refresh.REFRESH_SOURCE
        report['plans'] = plans
    return refresh, expected, report
