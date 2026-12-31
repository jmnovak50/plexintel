"""Offline handoff from the disposable Authentik issuer to the real MCP ASGI app."""

from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import anyio
from cryptography.hazmat.primitives.serialization import load_pem_public_key
import httpx
import pytest

from api.services import enrollment, mcp_auth, mcp_server, verified_self
from tests.test_enrollment import cfg, sources, store  # noqa: F401
from tests.test_verified_self import personal_mcp, setup  # noqa: F401
from tests.test_viewer_sync import database  # noqa: F401


@pytest.fixture
def packet(monkeypatch):
    data = json.loads(Path(__file__).with_name("test.json").read_text())
    public = load_pem_public_key(data["public"].encode())
    monkeypatch.setattr(mcp_auth, "_get_signing_key", lambda *_: SimpleNamespace(key=public))
    monkeypatch.setattr(mcp_auth, "get_user_by_email", lambda *_: None)
    return data


@pytest.fixture
def linked_subjects(packet, cfg, monkeypatch):  # noqa: F811
    # The issuer already consumed the code. Replay only the signed fixture
    # response through the browser exchange validator before enrollment.
    def post(url, data):
        assert url == enrollment.AUTH + "/application/o/token/"
        assert data["redirect_uri"] == enrollment.CALLBACK
        return httpx.Response(
            200, request=httpx.Request("POST", url),
            json={"token_type": "Bearer", "access_token": packet["enrollment"]},
        )

    with monkeypatch.context() as patch:
        patch.setattr(httpx, "Client", lambda **kw: nullcontext(SimpleNamespace(post=post)))
        subject = enrollment.exchange(cfg, "fixture", "v" * 64)
    return [(subject, 88)]


def test_reconnect(packet, cfg, linked_subjects, setup, personal_mcp):  # noqa: F811
    key = linked_subjects[0][0].key
    binding = verified_self.resolve(cfg, key)
    initial, ordinary, absent, replacement = packet["tokens"]

    async def run():
        async with (
            mcp_server.mcp_runtime.lifespan(),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=personal_mcp), base_url="http://testserver"
            ) as client,
        ):
            for index, (value, grant) in enumerate([
                (initial, "authorization_code"), (ordinary, "refresh_token"),
                (absent, None), (replacement, "authorization_code"),
            ]):
                actor = mcp_auth.validate_oauth_identity(value, enrollment.OAUTH).context
                assert actor.principal.grant_type == grant
                before = len(setup.history)
                response = await client.post(
                    "/mcp",
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": "Bearer " + value,
                        "MCP-Protocol-Version": "2025-11-25",
                    },
                    json={
                        "jsonrpc": "2.0", "id": index + 1, "method": "tools/call",
                        "params": {
                            "name": "get_watch_statistics",
                            "arguments": {"period": {"last": 7, "unit": "days"},
                                          "metrics": ["watch_time_ms"]},
                        },
                    },
                )
                result = response.json()["result"]
                if grant is None:
                    assert result["isError"] and result["_meta"]["mcp/www_authenticate"]
                    assert "structuredContent" not in result and len(setup.history) == before
                    continue
                assert verified_self.principal(actor, cfg) == key
                assert verified_self.resolve(cfg, key) == binding
                report = result["structuredContent"]
                assert report["scope"] == "self" and report["strategy"] == "direct"
                assert report["current"]["totals"]["values"]["watch_time_ms"] == 150000
                assert setup.history[before:] == [binding.evidence.identity]

    anyio.run(run)
    setup.cursor.execute("SELECT count(*) FROM plexintel_ownership.ownership_change")
    assert setup.cursor.fetchone() == (1,)
