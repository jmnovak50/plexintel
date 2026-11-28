from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import user_preferences_routes as routes
from api.services import user_preferences as service


def test_timezone_validation_happens_before_connecting():
    with patch.object(service, 'connect_db') as connect:
        for invalid in ('Mars/Olympus', '', 'localtime', '../etc/passwd', '+06:00'):
            with pytest.raises(ValueError):
                service.update_display_preferences(7, invalid)
        connect.assert_not_called()
    assert service.validate_timezone(' America/Chicago ') == 'America/Chicago'
    assert service.validate_timezone(None) is None


def test_saved_preference_is_scoped_to_the_authenticated_account():
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value = ('America/Chicago',)
    with patch.object(service, 'connect_db', return_value=conn):
        assert service.update_display_preferences(7, 'America/Chicago') == {'timezone': 'America/Chicago'}
        sql, params = cur.execute.call_args.args
        assert 'WHERE user_id = %s' in sql
        assert params == ('America/Chicago', 7)
        assert service.get_display_preferences(7)['timezone'] == 'America/Chicago'
        assert cur.execute.call_args.args[1] == (7,)
        conn.commit.assert_called_once()
        assert conn.close.call_count == 2


def test_automatic_preference_and_missing_account():
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value = (None,)
    with patch.object(service, 'connect_db', return_value=conn):
        assert service.update_display_preferences(7, None) == {'timezone': None}
        assert cur.execute.call_args.args[1] == (None, 7)
        cur.fetchone.return_value = None
        with pytest.raises(LookupError):
            service.get_display_preferences(8)


def test_preference_routes_require_login_and_never_accept_a_target_user_id():
    app = FastAPI()
    app.include_router(routes.router, prefix='/api')
    # A minimal session scope avoids application startup/schema/scheduler work.
    @app.middleware('http')
    async def session(request, call_next):
        request.scope['session'] = {}
        return await call_next(request)
    with TestClient(app) as client:
        assert client.get('/api/me/display-preferences').status_code == 401
        app.dependency_overrides[routes.get_current_user] = lambda: {'user_id': 7}
        with patch.object(routes, 'update_display_preferences', return_value={'timezone': 'Asia/Tokyo'}) as save:
            assert client.put('/api/me/display-preferences', json={'timezone': 'Asia/Tokyo'}).json() == {'timezone': 'Asia/Tokyo'}
            save.assert_called_once_with(7, 'Asia/Tokyo')
            assert client.put('/api/me/display-preferences', json={'timezone': 'UTC', 'user_id': 9}).status_code == 422
        with patch.object(routes, 'get_display_preferences', return_value={'timezone': None, 'timezones': ['UTC']}) as get:
            assert client.get('/api/me/display-preferences').json()['timezone'] is None
            get.assert_called_once_with(7)
        with patch.object(routes, 'update_display_preferences', side_effect=ValueError('Invalid time zone')):
            assert client.put('/api/me/display-preferences', json={'timezone': 'bad'}).status_code == 422
