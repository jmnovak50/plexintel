"""Explicit local ASGI startup smoke; run through run_local_regressions.py."""
from unittest.mock import patch, AsyncMock
from contextlib import ExitStack
from fastapi.testclient import TestClient

def test_real_startup_and_catalog():
    from api.db.connection import connect_db
    from api import main
    with connect_db() as conn, conn.cursor() as cursor:
        cursor.execute("INSERT INTO library(rating_key,title,media_type,duration) "
                       "VALUES(900001,'Aster Synthetic Movie','movie',6000000)")
    # Only scheduler activation is substituted; application schema startup is real.
    with ExitStack() as stack:
        for name in ('digest_scheduler','pipeline_scheduler','dimension_review_worker'):
            stack.enter_context(patch.object(main,'start_'+name))
            stack.enter_context(patch.object(main,'stop_'+name,new_callable=AsyncMock))
        with TestClient(main.app) as client:
            assert client.get('/api/library/health').json()=={'ok':True,'service':'library-catalog'}
            result=client.get('/api/library/by_id/900001')
            assert result.status_code==200
            assert result.json()['title']=='Aster Synthetic Movie'
            assert client.get('/api/library/by_id/900002').status_code==404
            result=client.get('/api/library/search',params={'title':'Aster Synthetic'})
            assert result.status_code==200 and 'Aster Synthetic Movie' in result.text
            assert client.get('/api/library/search',params={'media_type':'invalid'}).status_code==422
