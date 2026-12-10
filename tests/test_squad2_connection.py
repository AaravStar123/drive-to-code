"""Robot Link: faster, more reliable connect with clear errors."""
import asyncio
import struct
import sys
import time
from types import SimpleNamespace

import pytest

from app import lego_protocol as L
from app import robot_connection as rc
from app.robot_connection import BleTransport, HubConnection, HubError, RealRobot
from hub import protocol as P


class BleakDeviceNotFoundError(Exception):
    pass


class BleakBluetoothNotAvailableError(Exception):
    pass


@pytest.fixture
def bleak(monkeypatch):
    monkeypatch.setattr(rc, "BLE_RETRY_DELAYS", (0.0, 0.0))

    class Client:
        failures: list = []
        clients: list = []

        def __init__(self, address, disconnected_callback, timeout):
            self.cb = disconnected_callback
            self.is_connected = False
            self.disconnects = 0
            self.asm = L.FrameAssembler()
            self.services = SimpleNamespace(
                get_characteristic=lambda uuid: SimpleNamespace(max_write_without_response_size=20))
            Client.clients.append(self)

        async def connect(self):
            if Client.failures:
                raise Client.failures.pop(0)
            self.is_connected = True

        async def start_notify(self, uuid, callback):
            self.notify = callback

        async def write_gatt_char(self, uuid, data, response):
            for m in self.asm.feed(data):
                if m[0] == L.INFO_REQUEST:
                    reply = struct.pack("<BBBHBBHHHHH", 1, 1, 0, 0, 1, 8, 149, 509, 2048, 64, 0)
                else:
                    reply = bytes([L.GET_HUB_NAME_RESPONSE]) + b"Hub\x00"
                self.notify(None, bytearray(L.pack(reply)))

        async def disconnect(self):
            self.disconnects += 1
            self.is_connected = False

    class Scanner:
        adverts: list = []   # (delay_s, address, name, rssi)

        def __init__(self, detection_callback=None, **kw):
            self.cb = detection_callback
            self.tasks = []

        async def __aenter__(self):
            async def emit(delay, address, name, rssi):
                await asyncio.sleep(delay)
                self.cb(SimpleNamespace(address=address, name=name),
                        SimpleNamespace(service_uuids=[L.SERVICE_UUID.upper()], local_name=name, rssi=rssi))
            self.tasks = [asyncio.create_task(emit(*a)) for a in Scanner.adverts]
            return self

        async def __aexit__(self, *exc):
            for t in self.tasks:
                t.cancel()

    Client.failures, Client.clients, Scanner.adverts = [], [], []
    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakClient=Client, BleakScanner=Scanner))
    return SimpleNamespace(Client=Client, Scanner=Scanner)


async def test_transient_ble_failures_are_retried(bleak):
    bleak.Client.failures = [OSError("le-connection-abort-by-local"), TimeoutError()]
    hub = HubConnection(BleTransport("AA:BB"))
    await asyncio.wait_for(hub.connect(battery_interval_ms=0), 3)
    try:
        assert hub.hub_name == "Hub" and len(bleak.Client.clients) == 3
        # Every failed attempt released its radio resources.
        assert all(c.disconnects == 1 for c in bleak.Client.clients[:2])
    finally:
        await hub.close()


async def test_persistent_not_found_gives_actionable_message(bleak):
    bleak.Client.failures = [BleakDeviceNotFoundError("Device with address AA:BB was not found")] * 3
    hub = HubConnection(BleTransport("AA:BB"))
    with pytest.raises(HubError, match="was not found.*Bluetooth light is blinking"):
        await asyncio.wait_for(hub.connect(battery_interval_ms=0), 3)
    assert len(bleak.Client.clients) == 3 and not hub._active


async def test_bluetooth_off_is_not_retried(bleak):
    bleak.Client.failures = [BleakBluetoothNotAvailableError("Bluetooth is turned off")]
    hub = HubConnection(BleTransport("AA:BB"))
    with pytest.raises(HubError, match="Bluetooth is off"):
        await asyncio.wait_for(hub.connect(battery_interval_ms=0), 3)
    assert len(bleak.Client.clients) == 1


async def test_scan_returns_soon_after_first_hub(bleak):
    bleak.Scanner.adverts = [(0.05, "A1", "Far", -80), (0.1, "B2", "Near", -40)]
    start = time.monotonic()
    hubs = await BleTransport.scan(5.0, settle=0.3)
    assert time.monotonic() - start < 1.5
    assert [h["name"] for h in hubs] == ["Near", "Far"]


async def test_scan_stops_as_soon_as_named_hub_appears(bleak):
    bleak.Scanner.adverts = [(0.05, "A1", "AURA", -60), (2.0, "B2", "Other", -40)]
    start = time.monotonic()
    hubs = await BleTransport.scan(5.0, settle=3.0, name="AURA")
    assert time.monotonic() - start < 1.0 and [h["name"] for h in hubs] == ["AURA"]


async def test_scan_with_no_hub_waits_full_timeout_only(bleak):
    start = time.monotonic()
    assert await BleTransport.scan(0.2) == []
    assert time.monotonic() - start < 1.0


def test_error_explanations():
    assert "not allowed to use Bluetooth" in rc.explain_ble_error(OSError("Bluetooth not authorized"))
    assert "Timed out" in rc.explain_ble_error(asyncio.TimeoutError(), "AA")


async def test_protocol_mismatch_error_says_how_to_fix(settings):
    robot = RealRobot(settings, SimpleNamespace(on_data=None, on_disconnect=None, packet_size=20))
    robot.connected = True
    robot.feed(b"READY 2 500 440\n")
    with pytest.raises(HubError, match=f"protocol 2, this app needs {P.PROTOCOL_VERSION}.*upload receiver on connect"):
        await robot._receiver_handshake(robot._program_generation)


async def test_missing_telemetry_after_start_is_a_clear_hub_error(settings, monkeypatch):
    robot = RealRobot(settings, SimpleNamespace(on_data=None, on_disconnect=None, packet_size=20))
    robot.connected = True

    async def configure(*a):
        return True

    robot.configure = configure
    robot.feed(f"READY {P.PROTOCOL_VERSION} 500 440\n".encode())
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, min(timeout, 0.05)))
    with pytest.raises(HubError, match="sent no telemetry"):
        await robot._receiver_handshake(robot._program_generation)


async def test_failed_attempt_disconnect_callback_cannot_kill_the_retry(bleak):
    original = bleak.Client.disconnect

    async def noisy_disconnect(self):
        await original(self)
        self.cb(self)   # BlueZ/WinRT may report the aborted attempt as a disconnect

    bleak.Client.disconnect = noisy_disconnect
    bleak.Client.failures = [OSError("abort")]
    hub = HubConnection(BleTransport("AA:BB"))
    lost = []
    hub.on_disconnect = lambda: lost.append(True)
    await asyncio.wait_for(hub.connect(battery_interval_ms=0), 3)
    await asyncio.sleep(0.01)
    try:
        assert hub._active and not lost and hub.hub_name == "Hub"
    finally:
        await hub.close()


class _LateReplyTransport:
    """Answers INFO at once; holds PROGRAM_FLOW replies until released."""
    packet_size = 20

    def __init__(self):
        self.on_data = self.on_disconnect = lambda *a: None
        self.asm = L.FrameAssembler()
        self.held = []
        self.connected = False

    async def open(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def write(self, data):
        for m in self.asm.feed(data):
            if m[0] == L.INFO_REQUEST:
                self.on_data(L.pack(struct.pack("<BBBHBBHHHHH", 1, 1, 0, 0, 1, 8, 149, 20, 2048, 64, 0)))
            elif m[0] == L.GET_HUB_NAME_REQUEST:
                self.on_data(L.pack(bytes([L.GET_HUB_NAME_RESPONSE]) + b"Hub\x00"))
            elif m[0] == L.PROGRAM_FLOW_REQUEST:
                self.held.append(L.pack(bytes([L.PROGRAM_FLOW_RESPONSE, 0])))

    def release(self):
        held, self.held = self.held, []
        for frame in held:
            self.on_data(frame)


async def test_b088_late_reply_resynchronizes_instead_of_requiring_reconnect():
    t = _LateReplyTransport()
    hub = HubConnection(t)
    await hub.connect(battery_interval_ms=0)
    with pytest.raises(HubError, match="did not answer"):
        await hub.request(L.program_flow_request(False, 3), L.PROGRAM_FLOW_RESPONSE, timeout=0.05)
    # While the late reply is owed, a new request could steal it: refused.
    with pytest.raises(HubError, match="ambiguous"):
        await hub.request(L.program_flow_request(False, 3), L.PROGRAM_FLOW_RESPONSE, timeout=0.05)
    # A best-effort STOP while poisoned owes one more reply.
    with pytest.raises(HubError, match="unconfirmed"):
        await hub.stop_program(3)
    assert len(t.held) == 2
    held, t.held = t.held, []
    t.on_data(held[0])
    await asyncio.sleep(0.01)
    assert L.PROGRAM_FLOW_RESPONSE in hub._poisoned   # one reply still owed
    t.on_data(held[1])
    await asyncio.sleep(0.01)
    assert L.PROGRAM_FLOW_RESPONSE not in hub._poisoned
    pending = asyncio.create_task(hub.stop_program(3))
    await asyncio.sleep(0.01)
    t.release()
    assert await asyncio.wait_for(pending, 1) is True
    await hub.close()
