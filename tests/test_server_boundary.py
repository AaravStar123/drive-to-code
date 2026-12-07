# Python 3.11+; tests/test_server_boundary.py; local HTTP/WebSocket trust boundary.
"""A web page in the user's browser must not be able to read from or drive the robot.

Covers BUG_REPORT B098 (foreign Host/Origin, DNS rebinding), B099 (method
confinement), B100 (structured JSON errors) and the Fetch Metadata / content-type
defenses added on top of them.
"""
import aiohttp
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from app.controller import Controller
from app.ui import APP_ID, QUIT_EVENT_KEY, make_app

MUTATING = ["route_new", "route_open", "connect", "disconnect", "scan",
            "quit", "preview", "run_on_robot", "zero_attachments", "save_drive_prefs",
            "restart_receiver", "refresh_diagnostics", "zero_motor"]
READS = ["route_download", "full_program", "settings", "diagnostics", "health"]


@pytest_asyncio.fixture
async def client(settings):
    controller = Controller(settings)
    controller.autosave_enabled = False
    async with TestClient(TestServer(make_app(controller))) as test_client:
        yield test_client


def allowed(response):
    return {method.strip() for method in response.headers["Allow"].split(",")}


def own_origin(client):
    return f"http://{client.server.host}:{client.server.port}"


@pytest.mark.parametrize("host", [
    "evil.example",                      # DNS rebinding: attacker domain resolving to 127.0.0.1
    "evil.example:8765",
    "127.0.0.1.nip.io",
    "localhost.evil.example",
    "localhost.",                        # trailing-dot alias is a different browser origin
    "0.0.0.0",
    "192.168.1.20",
    "[::ffff:127.0.0.1]",
])
async def test_rebinding_and_foreign_hosts_cannot_read_or_drive(client, host):
    for method, path in (("GET", "/api/settings"), ("GET", "/"), ("POST", "/api/route_new")):
        response = await client.request(method, path, headers={"Host": host}, json={} if method == "POST" else None)
        assert response.status == 403, (method, path, host)
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await client.ws_connect("/ws", headers={"Host": host})
    assert refused.value.status == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "LOCALHOST:8765"])
async def test_loopback_hosts_are_served(client, host):
    response = await client.get("/api/health", headers={"Host": host})
    assert response.status == 200
    assert (await response.json())["app"] == APP_ID


@pytest.mark.parametrize("origin", [
    "https://evil.example", "null", "http://127.0.0.1:1", "http://localhost:3000",
    "https://127.0.0.1", "file://",
])
async def test_foreign_origins_are_refused_for_http_and_websocket(client, origin):
    response = await client.post("/api/route_new", json={}, headers={"Origin": origin})
    assert response.status == 403 and "error" in await response.json()
    read = await client.get("/api/route_download", headers={"Origin": origin})
    assert read.status == 403
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await client.ws_connect("/ws", headers={"Origin": origin})
    assert refused.value.status == 403


async def test_same_origin_browser_requests_are_accepted(client):
    origin = own_origin(client)
    headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
    assert (await client.post("/api/route_new", json={}, headers=headers)).status == 200
    socket = await client.ws_connect("/ws", headers=headers)
    assert (await socket.receive_json())["type"] == "status"
    await socket.close()


@pytest.mark.parametrize("site", ["cross-site", "same-site", "CROSS-SITE"])
async def test_fetch_metadata_marks_foreign_requests_even_without_origin(client, site):
    headers = {"Sec-Fetch-Site": site}
    assert (await client.get("/api/route_download", headers=headers)).status == 403
    assert (await client.post("/api/route_new", json={}, headers=headers)).status == 403
    with pytest.raises(aiohttp.WSServerHandshakeError):
        await client.ws_connect("/ws", headers=headers)


async def test_cross_site_link_to_the_app_page_still_opens(client):
    # A README link to http://127.0.0.1:8765/ is a top-level navigation; only
    # the control endpoints refuse foreign initiators.
    response = await client.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert response.status == 200


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded",
                                          "multipart/form-data; boundary=x"])
async def test_form_style_posts_cannot_trigger_mutations(client, content_type):
    # The bodies an HTML form or no-cors fetch can send without a preflight.
    response = await client.post("/api/quit", data=b'{"x": 1}', headers={"Content-Type": content_type})
    assert response.status == 415 and "json" in (await response.json())["error"]
    assert not client.server.app[QUIT_EVENT_KEY].is_set()


async def test_empty_post_without_body_is_allowed(client):
    response = await client.post("/api/route_new")
    assert response.status == 200


@pytest.mark.parametrize("name", MUTATING)
@pytest.mark.parametrize("method", ["GET", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS"])
async def test_mutations_require_post(client, name, method):
    response = await client.request(method, f"/api/{name}")
    assert response.status == 405, (method, name)
    assert allowed(response) == {"POST"}


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS"])
async def test_reads_only_accept_get_or_post(client, name, method):
    response = await client.request(method, f"/api/{name}")
    assert response.status == 405
    assert allowed(response) == {"GET", "POST"}


async def test_no_cors_or_private_network_grant_is_ever_returned(client):
    preflight = await client.options("/api/route_new", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Private-Network": "true"})
    assert preflight.status in (403, 405)
    for response in (preflight, await client.get("/api/settings"), await client.get("/")):
        assert not any(name.lower().startswith("access-control-allow") for name in response.headers)
        assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


@pytest.mark.parametrize("body", ["{", "[1, 2]", '"text"', "null", "\ud800"])
async def test_malformed_json_returns_structured_400(client, body):
    response = await client.post("/api/settings", data=body.encode("utf8", "surrogatepass"),
                                 headers={"Content-Type": "application/json"})
    assert response.status == 400
    assert response.content_type == "application/json"
    assert (await response.json())["error"]


@pytest.mark.parametrize("path", ["/static/../app/settings.py", "/static/%2e%2e/settings.py",
                                  "/static/..%2fsettings.py"])
async def test_static_files_cannot_escape_the_web_folder(client, path):
    response = await client.get(path)
    assert response.status in (403, 404)
    assert "CONFIG_PATH" not in await response.text()


async def test_health_identifies_the_app_for_the_launcher(client):
    payload = await (await client.get("/api/health")).json()
    assert payload["app"] == APP_ID and isinstance(payload["pid"], int)
    assert payload["status"] == "disconnected"


# Moved from tests/test_release_http.py: structured error envelopes and route snapshots.
@pytest.mark.parametrize("host", ["[", "localhost:invalid", "localhost:99999", "user@localhost", "localhost/path"])
async def test_malformed_host_returns_structured_client_error(client, host):
    response = await client.get("/api/settings", headers={"Host": host})
    assert response.status == 400
    assert response.content_type == "application/json"
    assert "Host" in (await response.json())["error"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert (await client.get("/api/settings")).status == 200


async def test_origin_method_and_size_errors_keep_json_envelope(client):
    origin = await client.post("/api/route_new", json={}, headers={"Origin": "https://foreign.invalid"})
    assert origin.status == 403 and (await origin.json())["error"]
    method = await client.get("/api/quit")
    assert method.status == 405 and (await method.json())["error"]
    assert method.headers["Allow"] == "POST"
    oversized = await client.post("/api/settings", data=b"x" * (5 * 1024 * 1024 + 1),
                                     headers={"Content-Type": "application/json"})
    assert oversized.status == 413 and (await oversized.json())["error"]
    assert oversized.headers["Cache-Control"] == "no-store"


async def test_route_replacement_returns_the_versioned_broadcast_snapshot(client):
    socket = await client.ws_connect("/ws")
    await socket.receive_json()
    initial = await socket.receive_json()
    response = await client.post("/api/route_new", json={})
    payload = await response.json()
    assert payload["ok"] and payload["route"]["route_version"] > initial["route_version"]
    broadcast = await socket.receive_json()
    assert broadcast == payload["route"]
    downloaded = await (await client.get("/api/route_download")).text()
    reopened = await (await client.post("/api/route_open", json={"text": downloaded})).json()
    assert reopened["route"]["route_version"] > payload["route"]["route_version"]
    await socket.close()
