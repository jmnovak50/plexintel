"""Exercise the live source adapter with synthetic HTTP and a restricted worker."""
from contextlib import closing
import os
from unittest.mock import Mock, patch

import pytest

from api.db import connection as db
from api.predictive import source
from api.predictive.contracts import ContractError
from api.services.pipeline_service import build_pipeline_environment


@pytest.fixture
def credential(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".config/plexintel/predictive-plex.token"
    path.parent.mkdir(parents=True, mode=0o700)
    path.touch(mode=0o600)
    path.write_text("synthetic-plex-token\n")
    return path


@pytest.mark.skipif(os.getenv("LOCAL_REGRESSION_GUARDS_READY") != "1",
                    reason="requires the disposable restricted PostgreSQL fixture")
def test_scheduled_worker_reads_plex_metadata_without_user_tokens(credential, tmp_path, monkeypatch):
    calls = []

    def request(self, method, url, **kwargs):
        assert method == "GET" and kwargs["allow_redirects"] is False
        calls.append(url)
        if url == "https://tautulli.invalid/api":
            assert kwargs["params"]["cmd"] == "get_server_info"
            assert "X-Plex-Token" not in kwargs.get("headers", {})
            data = {"response": {"result": "success", "data": {"pms_url": "https://plex.invalid"}}}
        else:
            assert url == "https://plex.invalid/library/metadata/42"
            assert kwargs["headers"]["X-Plex-Token"] == "synthetic-plex-token"
            data = {"MediaContainer": {"Metadata": [{"ratingKey": "42"}]}}
        response = Mock(status_code=200)
        response.json.return_value = data
        return response

    monkeypatch.setattr(source.requests.Session, "request", request)
    env = build_pipeline_environment()
    assert "synthetic-plex-token" not in env.values()
    # Preserve the socket guard's fixture identity inside the simulated child.
    env.update({k: v for k, v in os.environ.items() if k.startswith("LOCAL_REGRESSION_")})
    with patch.dict(os.environ, env, clear=True):
        db.select_jobs()
        with closing(db.connect_db()) as conn, conn.cursor() as cur:
            cur.execute("""SELECT current_user,
                has_column_privilege(current_user, 'public.users', 'plex_token', 'SELECT'),
                has_column_privilege(current_user, 'public.users', 'is_admin', 'SELECT')""")
            assert cur.fetchone() == ("plexintel_jobs", False, False)
        config = {"tautulli.api_url": "https://tautulli.invalid/api", "tautulli.api_key": "fixture"}
        client = source.plex(config, tmp_path / "cache")
        assert client.metadata(42)["ratingKey"] == "42"
    assert calls == ["https://tautulli.invalid/api", "https://plex.invalid/library/metadata/42"]


@pytest.mark.parametrize("case", ["missing", "public", "symlink", "empty", "multiline", "oversized"])
def test_bad_credential_fails_before_network_or_user_lookup(case, credential, tmp_path, monkeypatch):
    if case == "missing":
        credential.unlink()
    elif case == "public":
        credential.chmod(0o644)
    elif case == "symlink":
        target = credential.rename(tmp_path / "target")
        credential.symlink_to(target)
    elif case == "empty":
        credential.write_text("")
    elif case == "multiline":
        credential.write_text("synthetic-plex-token\nmore")
    else:
        credential.write_text("synthetic-plex-token" * 300)
    monkeypatch.setattr(source, "connect_db", Mock(side_effect=AssertionError("user lookup")))
    monkeypatch.setattr(source, "tautulli", Mock(side_effect=AssertionError("unexpected request")))
    with pytest.raises(ContractError, match="predictive-plex.token") as exc:
        source.plex({}, tmp_path / "cache")
    assert "synthetic-plex-token" not in str(exc.value)
