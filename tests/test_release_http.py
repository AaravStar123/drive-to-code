# Python 3.11+; tests/test_release_http.py; isolated local HTTP error contracts.
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from app.controller import Controller
from app.ui import make_app


@pytest_asyncio.fixture
async def api_client(settings):
    async with TestClient(TestServer(make_app(Controller(settings)))) as client:
        yield client


@pytest.mark.parametrize("host", ["[", "localhost:invalid", "localhost:99999", "user@localhost", "localhost/path"])
async def test_malformed_host_returns_structured_client_error(api_client, host):
    response = await api_client.get("/api/settings", headers={"Host": host})
    assert response.status == 400
    assert response.content_type == "application/json"
    assert "Host" in (await response.json())["error"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert (await api_client.get("/api/settings")).status == 200


async def test_origin_method_and_size_errors_keep_json_envelope(api_client):
    origin = await api_client.post("/api/route_new", json={}, headers={"Origin": "https://foreign.invalid"})
    assert origin.status == 403 and (await origin.json())["error"]
    method = await api_client.get("/api/quit")
    assert method.status == 405 and (await method.json())["error"]
    assert method.headers["Allow"] == "POST"
    oversized = await api_client.post("/api/settings", data=b"x" * (5 * 1024 * 1024 + 1))
    assert oversized.status == 413 and (await oversized.json())["error"]
    assert oversized.headers["Cache-Control"] == "no-store"


async def test_route_replacement_returns_the_versioned_broadcast_snapshot(api_client):
    socket = await api_client.ws_connect("/ws")
    await socket.receive_json()
    initial = await socket.receive_json()
    response = await api_client.post("/api/route_new", json={})
    payload = await response.json()
    assert payload["ok"] and payload["route"]["route_version"] > initial["route_version"]
    broadcast = await socket.receive_json()
    assert broadcast == payload["route"]
    downloaded = await (await api_client.get("/api/route_download")).text()
    reopened = await (await api_client.post("/api/route_open", json={"text": downloaded})).json()
    assert reopened["route"]["route_version"] > payload["route"]["route_version"]
    await socket.close()
