# Python 3.11+; tests/test_setup_api.py; offline desktop setup/diagnostics contracts.
import asyncio
import json

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.controller import Controller
from app.diagnostics import motor_snapshot
from app.settings import Settings
from app.ui import CONTROLLER_KEY, SERVER_STATE_KEY, make_app


@pytest_asyncio.fixture
async def client(settings):
    async with TestClient(TestServer(make_app(Controller(settings)))) as connection:
        yield connection


def test_settings_rejected_update_is_atomic_and_keeps_live_references(settings):
    live = settings.section("driving")
    before = settings.to_dict()
    with pytest.raises(ValueError, match="different"):
        settings.validated_update({"driving": {"ui_watchdog_ms": 2000}, "hub": {"left_port": "E"}})
    assert settings.to_dict() == before
    assert settings.section("driving") is live
    assert live["ui_watchdog_ms"] == 400
    settings.validated_update({"driving": {"ui_watchdog_ms": 500}})
    assert live["ui_watchdog_ms"] == 500


@pytest.mark.parametrize("values", [
    {"recording": {"distance_decimals": 1.5}},
    {"hub": {"run_slot": 19}},
    {"simulator": {"track_cm": 0}},
    {"codegen": {"function_name": "class"}},
    {"hub": {"left_inverted": "false"}},
    {"calibration": {"DEG_PER_CM": float("nan")}},
    {"startup": {"att1_mode": "guess"}},
    {"startup": {"att1_position": 360}},
])
def test_settings_domains_reject_without_mutation(settings, values):
    before = settings.to_dict()
    with pytest.raises(ValueError):
        settings.validated_update(values)
    assert settings.to_dict() == before


def test_settings_load_uses_fixed_schema_and_atomic_persistence(settings):
    settings.validated_update({"hub": {"left_port": "A", "left_inverted": True},
                               "startup": {"att1_mode": "absolute", "att1_position": 90}})
    settings.save()
    assert Settings(settings.path).to_dict() == settings.to_dict()
    invalid = settings.to_dict()
    invalid["driving"] = None
    settings.path.write_text(json.dumps(invalid))
    with pytest.raises(ValueError, match="driving must be an object"):
        Settings(settings.path)


def test_old_receiver_cannot_silently_use_new_attachment_reset_semantics():
    from app.robot_connection import ReceiverClient
    from hub.protocol import PROTOCOL_VERSION
    receiver = ReceiverClient()
    receiver.feed(b"READY 1 500 440\n")
    assert receiver.ready_error == "incompatible receiver protocol"
    receiver.feed(f"READY {PROTOCOL_VERSION} 500 440\n".encode())
    assert receiver.ready_error == ""


@pytest.mark.parametrize("name", ["pid_analyze", "pid_infer", "pid_template", "robot_template", "settings_from_pid", "setup"])
async def test_retired_pid_endpoints_are_gone(client, name):
    assert (await client.post(f"/api/{name}", json={})).status == 404
    assert (await client.get(f"/api/{name}")).status == 405


async def test_settings_endpoint_saves_robot_setup_and_ignores_retired_pid_fields(client):
    response = await client.post("/api/settings", json={"values": {
        "hub": {"left_port": "A", "right_port": "B"},
        "attachments": {"att1_port": "C", "att2_port": "D"},
        "calibration": {"DEG_PER_CM": 20}, "startup": {"att1_mode": "absolute", "att1_position": 45},
        "pid": {"source": "x = 1"}, "pid_file": "team.py",
    }})
    result = await response.json()
    assert response.status == 200, result
    assert result["settings"]["hub"]["left_port"] == "A"
    assert "pid" not in result["settings"] and "pid_file" not in result["settings"]
    persisted = Settings(client.server.app[CONTROLLER_KEY].settings.path)
    assert persisted.section("startup")["att1_position"] == 45 and persisted.cal["DEG_PER_CM"] == 20
    controller = client.server.app[CONTROLLER_KEY]
    before = controller.settings.to_dict()
    bad = await client.post("/api/settings", json={"values": {"hub": {"left_port": "C"}}})
    assert bad.status == 400 and controller.settings.to_dict() == before


async def test_full_program_endpoint_returns_self_contained_program(client):
    from app.program_check import check_self_contained
    response = await client.get("/api/full_program")
    assert response.status == 200
    text = (await response.json())["text"]
    assert check_self_contained(text) == [] and "runloop.run(main())" in text


async def test_same_origin_and_http_method_boundaries(client):
    assert (await client.get("/api/quit")).status == 405
    assert (await client.post("/api/route_new", json={}, headers={"Origin": "https://foreign.example"})).status == 403
    assert (await client.get("/api/settings", headers={"Host": "foreign.example"})).status == 403
    bad = await client.post("/api/settings", data="{", headers={"Content-Type": "application/json"})
    assert bad.status == 400
    assert "error" in await bad.json()


async def test_explicit_preference_save_is_persisted(client):
    response = await client.post("/api/save_drive_prefs", json={"arc_ratio": 0.7, "attachment_speed": 55})
    assert response.status == 200
    settings = Settings(client.server.app[CONTROLLER_KEY].settings.path)
    assert settings.section("driving")["arc_inner_ratio"] == 0.7
    assert settings.section("attachments")["speed"] == 55


async def test_diagnostics_disconnected_and_simulator_refresh(client):
    response = await client.get("/api/diagnostics")
    empty = await response.json()
    assert empty["battery_percent"] is None and len(empty["motors"]) == 6
    assert not empty["can_zero"]
    response = await client.post("/api/connect", json={"mode": "sim"})
    assert (await response.json())["ok"]
    response = await client.post("/api/refresh_diagnostics", json={})
    live = await response.json()
    assert response.status == 200, live
    assert live["battery_percent"] == 100 and live["simulated"] and live["fresh"]
    assert {m["role"] for m in live["motors"]} >= {"left_drive", "right_drive", "attachment_1", "attachment_2"}
    response = await client.post("/api/zero_motor", json={"index": 0})
    assert response.status == 200, await response.text()
    response = await client.post("/api/settings", json={"values": {"hub": {"left_port": "A"}}})
    assert response.status == 400
    assert "Disconnect" in (await response.json())["error"]


def test_missing_motor_and_stale_readings_are_not_shown_as_live(settings):
    from types import SimpleNamespace
    controller = Controller(settings)
    controller.status = "connected"
    controller.mode = "real"
    controller.robot = SimpleNamespace(telemetry=SimpleNamespace(pos_left=12, pos_right=-12, att1=-999999, att2=45),
                                       telemetry_age=lambda: 10.0, battery=None)
    result = motor_snapshot(controller)
    assert result["battery_percent"] is None and not result["fresh"] and not result["can_zero"]
    attachment = next(m for m in result["motors"] if m["role"] == "attachment_1")
    assert attachment["present"] is False and attachment["relative_deg"] is None and attachment["stale"]


async def test_websocket_estop_is_not_queued_behind_recording_preparation(client):
    controller = client.server.app[CONTROLLER_KEY]
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_preparation():
        entered.set()
        await release.wait()

    controller.start_recording = blocked_preparation
    socket = await client.ws_connect("/ws")
    await socket.send_json({"type": "record", "on": True})
    await asyncio.wait_for(entered.wait(), 1)
    await socket.send_json({"type": "estop"})
    async with asyncio.timeout(1):
        while True:
            message = await socket.receive_json()
            if message.get("type") == "status" and message.get("estop"):
                break
    assert controller.estop and not release.is_set()
    await socket.close()


async def test_closing_observer_does_not_stop_control_owner(client):
    controller = client.server.app[CONTROLLER_KEY]
    state = client.server.app[SERVER_STATE_KEY]
    owner = await client.ws_connect("/ws")
    observer = await client.ws_connect("/ws")
    stops = []
    controller.stop_now = stops.append
    await observer.close()
    async with asyncio.timeout(1):
        while len(state.sockets) != 1:
            await asyncio.sleep(0)
    assert not stops and state.driver is not None
    await owner.close()


async def test_websocket_broadcast_has_bounded_backpressure(client):
    controller = client.server.app[CONTROLLER_KEY]
    state = client.server.app[SERVER_STATE_KEY]
    socket = await client.ws_connect("/ws")
    await socket.receive_json()
    await socket.receive_json()
    queue = next(iter(state.outboxes.values()))
    for index in range(200):
        controller.emit({"type": "telemetry", "sample": index})
    assert queue.qsize() <= 32
    assert not state.slow_sockets  # A synchronous producer burst is not a slow client.
    assert not socket.closed
    await socket.close()


async def test_failed_initial_snapshot_does_not_strand_control_owner(client, monkeypatch):
    state = client.server.app[SERVER_STATE_KEY]
    original = web.WebSocketResponse.send_str
    failed = []

    async def fail_once(socket, payload, *args, **kwargs):
        if not failed:
            failed.append(socket)
            raise ConnectionResetError("test initial snapshot failure")
        return await original(socket, payload, *args, **kwargs)

    monkeypatch.setattr(web.WebSocketResponse, "send_str", fail_once)
    broken = await client.ws_connect("/ws")
    await asyncio.wait_for(broken.receive(), 1)
    replacement = await client.ws_connect("/ws")
    assert (await replacement.receive_json())["type"] == "status"
    assert state.driver is not failed[0] and len(state.sockets) == 1
    await replacement.close()


async def test_recording_stop_from_another_window_cancels_preparation(client):
    controller = client.server.app[CONTROLLER_KEY]
    entered = asyncio.Event()
    release = asyncio.Event()
    activated = []

    async def preparing():
        entered.set()
        await release.wait()
        activated.append(True)

    controller.start_recording = preparing
    owner = await client.ws_connect("/ws")
    observer = await client.ws_connect("/ws")
    await owner.send_json({"type": "record", "on": True})
    await asyncio.wait_for(entered.wait(), 1)
    await observer.send_json({"type": "record", "on": False})
    task = next(iter(client.server.app[SERVER_STATE_KEY].record_tasks.values()))
    async with asyncio.timeout(1):
        while not task.done():
            await asyncio.sleep(0)
    release.set()
    assert task.cancelled() and not activated
    await observer.close()
    await owner.close()
