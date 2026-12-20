"""Conditional catalog updates on the guarded disposable metadata fixture."""
from collections import Counter

import pytest
from psycopg2.extras import Json, RealDictCursor

from api.predictive import source
from api.predictive.contracts import fingerprint, media_text, modality_contract, specification, watch_text
from api.predictive import metadata_refresh
from api.predictive.metadata_refresh import MediaMetadata, refresh_catalog
from api.predictive.profiles import runtime_seconds
from api.predictive.prepare import record, refresh_vector
from api.services import metadata_ingestion as ingestion
from api.services import metadata_refresh as catalog_refresh
from tests.test_metadata_ingestion import db as metadata_db


class PlexFixture:
    def __init__(self, rows):
        self.rows = {str(row['ratingKey']): row for row in rows}
        self.calls = Counter()

    def catalog(self):
        self.calls['catalog'] += 1
        return self.rows.values()

    def metadata(self, key):
        self.calls[str(key)] += 1
        return self.rows[str(key)]


@pytest.fixture
def fixture(metadata_db):
    rows = [dict(ratingKey='1', type='show', guid='plex://show/one', title='Series', updatedAt=1,
                 Role=[dict(tag='First', order=0), dict(tag='Second', order=1)]),
            dict(ratingKey='2', type='season', guid='plex://season/two', title='Specials', updatedAt=1,
                 parentRatingKey='1', index=0),
            dict(ratingKey='3', type='episode', guid='plex://episode/three', title='Spend a Night In', updatedAt=1,
                 summary='Previous summary', duration=2627584, parentRatingKey='2', grandparentRatingKey='1',
                 index=0, parentIndex=0),
            dict(ratingKey='4', type='movie', guid='plex://movie/four', title='The Artifice Girl', updatedAt=1,
                 year=2023, summary='Film synopsis', duration=6000000)]
    conn = metadata_db
    with conn.cursor() as cur:
        cur.execute('CREATE TABLE media_embeddings(rating_key integer PRIMARY KEY,provenance jsonb)')
        for raw,parent,show,sn,en in zip(rows,[None,1,2,None],[1,1,1,None],[None,0,0,None],[None,None,0,None]):
            cur.execute('''INSERT INTO public.library(rating_key,media_type,plex_guid,title,episode_title,summary,episode_summary,
                           duration,year,parent_rating_key,show_rating_key,show_title,season_number,episode_number)
                           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                        (int(raw['ratingKey']),raw['type'],raw['guid'],raw['title'],raw['title'] if en is not None else None,
                         raw.get('summary'),raw.get('summary') if en is not None else None,raw.get('duration'),
                         2022 if raw['type']=='movie' else None,parent,show,'Series' if show else None,sn,en))
    conn.commit()
    return conn, PlexFixture(rows)


def save_snapshot(conn, plex):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        rows = {str(row['rating_key']): row for row in source.read_media(cur)}
    conn.rollback()
    planner = MediaMetadata(plex, rows, {})
    previous = {key: planner.source(key, row, {}, '2026-12-19T00:00:00+00:00', False) for key,row in rows.items()}
    persist_sources(conn, previous)
    plex.calls.clear()
    return previous


def persist_sources(conn, sources):
    with conn.cursor() as cur:
        cur.executemany('INSERT INTO media_embeddings VALUES(%s,%s) ON CONFLICT(rating_key) DO UPDATE SET provenance=EXCLUDED.provenance',
                        [(int(key), Json(dict(source=value))) for key,value in sources.items()])
    conn.commit()


def test_verified_refresh_reuses_details_updates_catalog_and_preserves_encoder_text(fixture):
    conn, plex = fixture
    previous = save_snapshot(conn, plex)
    movie = plex.rows['4']
    movie['updatedAt'] = 2
    movie['studio'] = None  # Same serialized result as the omitted field.
    episode = plex.rows['3']
    episode.update(updatedAt=2, title='New episode title', summary='Fresh synopsis', duration=2627626,
                   Director=[dict(tag='Guy Ferland')])
    show = plex.rows['1']
    show.update(updatedAt=2, title='Renamed Series')
    show['Role'][0]['order'],show['Role'][1]['order'] = 1,0
    conn.set_session(readonly=True)
    _, _, preview = refresh_catalog(conn, plex, rating_keys=[1, 3, 4])
    assert preview['proposed_corrections'] == 3
    with conn.cursor() as cur:
        plans,_=ingestion.validate_refresh_plans(cur,preview['plans'])
        assert len(plans)==3
        cur.execute('SELECT count(*) FROM metadata_ingestion_events')
        assert cur.fetchone()[0]==0
    conn.rollback()
    conn.set_session(readonly=False)
    plex.calls.clear()
    refresh, expected, report = refresh_catalog(conn, plex, apply=True)
    assert report['metrics']['metadata_corrections']==4
    after = {key: refresh.source(key, row, previous[key], '2026-12-20T00:00:00+00:00', False) for key,row in expected.items()}
    assert plex.calls == dict(catalog=1, **{str(k):1 for k in range(1, 5)})
    assert after['4']['year']==after['4']['metadata']['year']==2023
    assert media_text(after['4']['metadata']) == media_text(previous['4']['metadata'])
    assert all(media_text(after[k]['metadata']) != media_text(previous[k]['metadata']) for k in ('1','2','3'))
    assert after['3']['metadata']['show_context']['cast']==['Second','First']
    assert runtime_seconds({'source':after['3']})==2627.626
    assert after['3']['metadata']['runtime_minutes']*60 == pytest.approx(2627.626)
    with conn.cursor() as cur:
        stored=ingestion.snapshot(cur,3)
        assert stored['title']==stored['episode_title']=='New episode title'
        assert stored['summary']==stored['episode_summary']=='Fresh synopsis'
        assert stored['show_title']=='Renamed Series'
        assert [d['name'] for d in stored['directors']]==['Guy Ferland']
        cur.execute('SELECT count(*) FROM metadata_ingestion_events')
        assert cur.fetchone()[0]==4
    conn.rollback()
    persist_sources(conn, after)
    plex.calls.clear()
    _, _, idle=refresh_catalog(conn,plex,apply=True)
    assert idle['proposed_corrections']==0
    assert plex.calls == {'catalog':1}


def test_unobserved_fields_and_material_runtime_retain_attributed_component(fixture):
    conn, plex = fixture
    previous=save_snapshot(conn,plex)
    plex.rows['3'].update(updatedAt=2,duration=2700000,title='Pending edition title')
    plex.rows['3'].pop('summary')
    refresh, expected, report=refresh_catalog(conn,plex,apply=True)
    episode=refresh.source('3',expected['3'],previous['3'],'2026-12-20T00:00:00+00:00',False)
    assert report['metrics']['metadata_corrections']==0
    changes=next(row for row in report['observations'] if row['rating_key']==3)
    assert changes['deferred']['duration']=='runtime_edition_review'
    assert changes['deferred']['summary']=='source_unavailable'
    assert changes['deferred']['title']=='prior_verified_component_retained'
    assert episode['metadata']==previous['3']['metadata']
    assert episode['_revision'] is None
    assert episode['_metadata_recovery']['retained_component_observed_at']=={'3':'2026-12-19T00:00:00+00:00'}


def test_batch_receipts_replay_inverse_and_failure_are_atomic(fixture):
    conn,plex=fixture
    with conn.cursor() as cur:
        before=ingestion.snapshots(cur,[3,4])
        anchors={str(key):value for key,value in ingestion.snapshots(cur,[1,2]).items()}
        identity=dict(catalog_refresh=catalog_refresh.REFRESH_SOURCE)
        plans=[ingestion.make_plan(cur,key,before=before[key],fields={'title':'New '+str(key)},
                 operator='fixture',reason='Verified fixture refresh',evidence={**identity,'verified_guid':before[key]['plex_guid'],
                 'verified_parents':catalog_refresh.parent_anchors(before[key],anchors)})
               for key in (3,4)]
        cur.execute('''ALTER TABLE metadata_ingestion_events ADD CONSTRAINT fixture_block_receipt CHECK (rating_key<>4)''')
    conn.commit()
    with pytest.raises(Exception, match='violates check constraint'), conn.cursor() as cur:
        ingestion.apply_refresh_plans(cur,plans)
    conn.rollback()
    with conn.cursor() as cur:
        assert ingestion.snapshots(cur,[3,4])==before
        cur.execute('ALTER TABLE metadata_ingestion_events DROP CONSTRAINT fixture_block_receipt')
        assert ingestion.apply_refresh_plans(cur,plans)==plans
        assert ingestion.apply_refresh_plans(cur,plans)==[]
        cur.execute('SELECT event_id FROM metadata_ingestion_events WHERE rating_key=3')
        inverse=ingestion.inverse_plan(cur,cur.fetchone()[0],operator='fixture',reason='Undo verified fixture')
        assert ingestion.apply_plan(cur,inverse)=='applied'
        assert ingestion.snapshot(cur,3)==before[3]
    conn.commit()


def test_refresh_rechecks_parent_anchors_and_bulk_loads_fallbacks(fixture, monkeypatch):
    conn, _ = fixture
    with conn.cursor() as cur:
        initial={str(key):value for key,value in ingestion.snapshots(cur,[1,2,3]).items()}
        row=initial['3']
        plan=ingestion.make_plan(cur,3,before=row,fields={'summary':'Observed synopsis'},
            operator='fixture',reason='Verified fixture refresh',evidence={'catalog_refresh':catalog_refresh.REFRESH_SOURCE,
            'verified_guid':row['plex_guid'],'verified_parents':catalog_refresh.parent_anchors(row,initial)})
        cur.execute("UPDATE library SET plex_guid='plex://season/replaced' WHERE rating_key=2")
    conn.commit()
    with pytest.raises(ingestion.Conflict,match='parent_lineage_changed'), conn.cursor() as cur:
        ingestion.apply_refresh_plans(cur,[plan])
    conn.rollback()
    calls=[]
    def load(_conn, keys):
        calls.append(keys)
        return {key:{'genres':['Example']} for key in keys}
    monkeypatch.setattr(metadata_refresh,'load_associations',load)
    lookup=metadata_refresh._fallback_associations(conn,{'1','2','3','4'},{'4'})
    assert lookup('1')==lookup('3')=={'genres':['Example']}
    assert calls==[['1','2','3']]
    assert lookup('4')=={'genres':['Example']}
    assert calls==[['1','2','3'],['4']]


def test_reviewed_child_alias_requires_the_expected_catalog_parent_title(fixture):
    conn, plex=fixture
    plex.rows['1'].update(title='Renamed Series', updatedAt=2)
    _,_,report=refresh_catalog(conn,plex,rating_keys=[1,3])
    child=next(plan for plan in report['plans'] if plan['rating_key']==3)
    with pytest.raises(ingestion.Conflict, match='parent_title_changed'), conn.cursor() as cur:
        ingestion.apply_refresh_plans(cur,[child])
    conn.rollback()
    with conn.cursor() as cur:
        assert len(ingestion.apply_refresh_plans(cur,report['plans']))==2
        assert ingestion.snapshot(cur,3)['show_title']=='Renamed Series'
    conn.commit()


def test_manual_values_and_unknown_child_credit_scope_are_guarded(fixture):
    conn, plex = fixture
    with conn.cursor() as cur:
        cur.execute("INSERT INTO genres(name) VALUES('Inherited') RETURNING id")
        cur.execute('INSERT INTO media_genres VALUES(3,%s)',(cur.fetchone()[0],))
        plan=ingestion.make_plan(cur,3,before=ingestion.snapshot(cur,3),fields={'title':'Manual title'},
                                 operator='fixture',reason='Deliberate title override')
        ingestion.apply_plan(cur,plan)
    conn.commit()
    plex.rows['3'].update(Genre=[dict(tag='Direct')], title='Plex title')
    _, _, report=refresh_catalog(conn,plex,rating_keys=[3])
    row=next(item for item in report['observations'] if item['rating_key']==3)
    assert row['deferred']['title']=='manual_correction'
    assert row['deferred']['episode_title']=='manual_correction'
    assert row['deferred']['genres']=='direct_vs_inherited_scope_unknown'


@pytest.mark.parametrize('field,new_value,expected', [
    ('duration',3300000,{'1'}),
    ('Role',[{'tag':'Second','order':0},{'tag':'First','order':1}],{'1','2','3','watch'}),
])
def test_parent_changes_only_encode_changed_normalized_inputs(fixture, field, new_value, expected):
    conn, plex = fixture
    previous=save_snapshot(conn,plex)
    plex.rows['1'].update(updatedAt=2, **{field:new_value})
    refresh, catalog, _=refresh_catalog(conn,plex)
    after={key:refresh.source(key,row,previous[key],'2026-12-20T00:00:00+00:00',False)
           for key,row in catalog.items()}
    spec=specification({'digest':'a'*64})
    vector=[1.0]+[0.0]*767
    stats=Counter()
    inferred=set()

    class Pending:
        def get(self, *args):
            return None, 'missing'

        def save(self, kind, key, result):
            inferred.add(key)

    class StubEncoder:
        def embed(self, text):
            return vector

    def evaluate(key, kind, source, before, current):
        digest=fingerprint(dict(text=before,contract=modality_contract(spec,kind)))
        prior={key:dict(provenance=record(spec,kind,key,source,vector,digest),embedding=vector)}
        refresh_vector(spec,kind,key,source,current,prior,StubEncoder(),stats,pending=Pending())

    for key,row in after.items():
        evaluate(key,'media_text',row,media_text(previous[key]['metadata']),media_text(row['metadata']))
    event=dict(played_seconds=100,percent_complete=1)
    evaluate('watch','watch',event,watch_text(event,previous['3']['metadata']),watch_text(event,after['3']['metadata']))
    assert inferred==expected and stats['inferred']==len(expected)
    assert plex.calls=={'catalog':1,'1':1,'2':1,'3':1}
