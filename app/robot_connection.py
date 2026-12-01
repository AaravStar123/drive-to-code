"""Connection to the real SPIKE Prime hub (and the shared receiver client).

Layers:
  Transport        BLE (bleak) or USB serial (experimental) bytes in/out
  HubConnection    LEGO's official protocol: handshake, upload, start/stop,
                   console output, TunnelMessage
  ReceiverClient   our text protocol with hub/receiver.py (shared with the
                   simulator, so both modes behave the same)
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Callable

from hub import protocol as P
from . import lego_protocol as L

log = logging.getLogger("robot")
ROOT = Path(__file__).resolve().parent.parent
RECEIVER_PATH = ROOT / "hub" / "receiver.py"


class HubError(Exception):
    pass


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------
class BleTransport:
    def __init__(self, address: str):
        self.address = address
        self.client = None
        self.on_data: Callable[[bytes], None] = lambda b: None
        self.on_disconnect: Callable[[], None] = lambda: None
        self.packet_size = 20
        self.name = address

    @staticmethod
    async def scan(timeout: float = 5.0) -> list[dict]:
        from bleak import BleakScanner
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
        hubs = []
        for dev, adv in found.values():
            if L.SERVICE_UUID in [u.lower() for u in adv.service_uuids]:
                hubs.append({"address": dev.address, "name": adv.local_name or dev.name or "SPIKE hub",
                             "rssi": adv.rssi})
        hubs.sort(key=lambda h: -(h["rssi"] or -999))
        return hubs

    async def open(self):
        from bleak import BleakClient
        self.client = BleakClient(self.address, disconnected_callback=lambda c: self.on_disconnect(),
                                  timeout=15.0)
        await self.client.connect()
        await self.client.start_notify(L.TX_CHAR_UUID, lambda ch, data: self.on_data(bytes(data)))

    async def write(self, data: bytes):
        """Write ONE packet (HubConnection splits frames to max_packet_size)."""
        if not self.client or not self.client.is_connected:
            raise HubError("not connected")
        await self.client.write_gatt_char(L.RX_CHAR_UUID, data, response=False)

    async def close(self):
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.is_connected)


class SerialTransport:
    """USB serial. EXPERIMENTAL: LEGO documents BLE only. Community tools report
    the same framing over the hub's USB serial port; untested here."""

    def __init__(self, port: str):
        self.port = port
        self.ser = None
        self.on_data: Callable[[bytes], None] = lambda b: None
        self.on_disconnect: Callable[[], None] = lambda: None
        self.packet_size = 512
        self.name = port
        self._task = None

    async def open(self):
        import serial
        self.ser = serial.Serial(self.port, 115200, timeout=0)
        self._task = asyncio.create_task(self._reader())

    async def _reader(self):
        try:
            while self.ser and self.ser.is_open:
                data = self.ser.read(1024)
                if data:
                    self.on_data(data)
                else:
                    await asyncio.sleep(0.005)
        except Exception:
            self.on_disconnect()

    async def write(self, data: bytes):
        self.ser.write(data)

    async def close(self):
        if self._task:
            self._task.cancel()
        if self.ser:
            self.ser.close()

    @property
    def connected(self) -> bool:
        return bool(self.ser and self.ser.is_open)


# --------------------------------------------------------------------------
# Official LEGO protocol
# --------------------------------------------------------------------------
class HubConnection:
    def __init__(self, transport):
        self.t = transport
        self.assembler = L.FrameAssembler()
        self.info: L.InfoResponse | None = None
        self.hub_name = ""
        self.battery: int | None = None
        self._waiters: dict[int, list[asyncio.Future]] = {}
        self.on_tunnel: Callable[[bytes], None] = lambda b: None
        self.on_console: Callable[[str], None] = lambda s: None
        self.on_program_stopped: Callable[[], None] = lambda: None
        self.on_disconnect: Callable[[], None] = lambda: None
        self.t.on_data = self._on_data
        self.t.on_disconnect = self._disconnected
        self.loop = None
        self._write_lock = asyncio.Lock()   # keep split packets of one frame together

    def _disconnected(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.on_disconnect)

    def _on_data(self, data: bytes):
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self._handle, data)

    def _handle(self, data: bytes):
        for msg in self.assembler.feed(data):
            if not msg:
                continue
            kind = msg[0]
            if kind == L.TUNNEL_MESSAGE:
                self.on_tunnel(L.parse_tunnel(msg))
            elif kind == L.CONSOLE_NOTIFICATION:
                self.on_console(L.parse_string(msg))
            elif kind == L.DEVICE_NOTIFICATION:
                st = L.parse_device_notification(msg)
                if st.battery is not None:
                    self.battery = st.battery
            elif kind == L.PROGRAM_FLOW_NOTIFICATION:
                if L.parse_program_flow_notification(msg):
                    self.on_program_stopped()
            waiters = self._waiters.get(kind)
            if waiters:
                fut = waiters.pop(0)
                if not fut.done():
                    fut.set_result(msg)

    async def send(self, payload: bytes):
        """Frame a message and write it in packets of at most max_packet_size (official example)."""
        frame = L.pack(payload)
        size = self.t.packet_size
        async with self._write_lock:
            for i in range(0, len(frame), size):
                await self.t.write(frame[i:i + size])

    async def request(self, payload: bytes, response_id: int, timeout: float = 5.0) -> bytes:
        fut = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(response_id, []).append(fut)
        await self.send(payload)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise HubError(f"hub did not answer message 0x{payload[0]:02X}") from None

    async def connect(self, battery_interval_ms: int = 2000):
        self.loop = asyncio.get_running_loop()
        await self.t.open()
        self.info = L.parse_info_response(await self.request(L.info_request(), L.INFO_RESPONSE))
        self.t.packet_size = max(20, self.info.max_packet_size)
        try:
            self.hub_name = L.parse_string(await self.request(L.get_hub_name_request(), L.GET_HUB_NAME_RESPONSE))
        except HubError:
            self.hub_name = getattr(self.t, "name", "SPIKE hub")
        if battery_interval_ms:
            await self.request(L.device_notification_request(battery_interval_ms), L.DEVICE_NOTIFICATION_RESPONSE)

    async def upload(self, source: bytes, slot: int, progress: Callable[[float], None] = lambda f: None):
        """Upload a program into a slot. Uses the official upload sequence."""
        try:
            await self.request(L.clear_slot_request(slot), L.CLEAR_SLOT_RESPONSE)
        except HubError:
            pass  # the hub may not answer for an empty slot
        ok = L.parse_status(await self.request(
            L.start_file_upload_request("program.py", slot, L.crc(source)), L.START_FILE_UPLOAD_RESPONSE))
        if not ok:
            raise HubError("hub refused the upload (is a program running?)")
        chunk = self.info.max_chunk_size
        running = 0
        for i in range(0, len(source), chunk):
            part = source[i:i + chunk]
            running = L.crc(part, running)
            ok = L.parse_status(await self.request(L.transfer_chunk_request(running, part),
                                                   L.TRANSFER_CHUNK_RESPONSE))
            if not ok:
                raise HubError(f"hub rejected upload chunk at byte {i}")
            progress(min(1.0, (i + len(part)) / len(source)))

    async def start_program(self, slot: int):
        if not L.parse_status(await self.request(L.program_flow_request(False, slot), L.PROGRAM_FLOW_RESPONSE)):
            raise HubError(f"hub could not start slot {slot}")

    async def stop_program(self, slot: int):
        try:
            await self.request(L.program_flow_request(True, slot), L.PROGRAM_FLOW_RESPONSE, timeout=3)
        except HubError:
            pass

    async def send_tunnel(self, data: bytes):
        await self.send(L.tunnel_message(data))

    async def close(self):
        await self.t.close()


def receiver_source(settings) -> bytes:
    """hub/receiver.py with your configured drive ports filled in."""
    hub_cfg = settings.section("hub")
    lines = []
    for line in RECEIVER_PATH.read_text(encoding="utf8").split("\n"):
        if "# @left_port" in line:
            line = f"LEFT = port.{hub_cfg['left_port']}    # @left_port"
        elif "# @right_port" in line:
            line = f"RIGHT = port.{hub_cfg['right_port']}   # @right_port"
        elif "# @att_ports" in line:
            att = settings.section("attachments")
            line = f"ATT = [port.{att['att1_port']}, port.{att['att2_port']}]   # @att_ports"
        lines.append(line)
    return "\n".join(lines).encode("utf8")


# --------------------------------------------------------------------------
# Receiver client (shared by real hub and simulator)
# --------------------------------------------------------------------------
class ReceiverClient:
    is_simulated = False

    def __init__(self):
        self.lines = P.LineBuffer()
        self.seq = 0
        self.ready = asyncio.Event()
        self.telemetry: P.Telemetry | None = None
        self.last_rx = 0.0
        self.on_telemetry: Callable[[P.Telemetry], None] = lambda t: None
        self.on_event: Callable[[str], None] = lambda s: None
        self._acks: dict[tuple, asyncio.Future] = {}
        self.connected = False
        self.hub_name = ""
        self.battery = None

    async def _send_text(self, text: str):
        raise NotImplementedError

    def _next(self) -> int:
        self.seq = (self.seq + 1) % 100000
        return self.seq

    def feed(self, data: bytes):
        for line in self.lines.feed(data):
            self.last_rx = time.monotonic()
            msg = P.parse_line(line)
            if isinstance(msg, P.Telemetry):
                self.telemetry = msg
                self.on_telemetry(msg)
            elif isinstance(msg, P.Ready):
                self.ready.set()
                self.on_event(f"Receiver ready (protocol {msg.proto})")
            elif isinstance(msg, P.Ack):
                fut = self._acks.pop((msg.seq, msg.cmd), None)
                if fut and not fut.done():
                    fut.set_result(True)
            elif isinstance(msg, P.HubError):
                self.on_event(f"Hub: {msg.text}")

    async def _send_wait(self, text: str, seq: int, cmd: str, timeout: float) -> bool:
        fut = asyncio.get_running_loop().create_future()
        self._acks[(seq, cmd)] = fut
        await self._send_text(text)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._acks.pop((seq, cmd), None)
            return False

    async def configure(self, max_dps: int, watchdog_ms: int, telemetry_ms: int) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_config(s, max_dps, watchdog_ms, telemetry_ms), s, "C", 2.0)

    async def drive(self, left: int, right: int, accel: int):
        await self._send_text(P.cmd_drive(self._next(), left, right, accel))

    async def stop(self, wait: bool = False) -> bool:
        s = self._next()
        if wait:
            return await self._send_wait(P.cmd_stop(s), s, "S", 1.0)
        await self._send_text(P.cmd_stop(s))
        return True

    async def attachment(self, index: int, dps: int):
        await self._send_text(P.cmd_attachment(self._next(), index, dps))

    async def reset_attachments(self) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_reset_attachments(s), s, "Y", 2.0)

    async def heartbeat(self):
        await self._send_text(P.cmd_heartbeat(self._next()))

    async def reset_gyro(self) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_reset_gyro(s, 0), s, "Z", 3.0)

    def telemetry_age(self) -> float:
        return time.monotonic() - self.last_rx if self.last_rx else 1e9


class RealRobot(ReceiverClient):
    """The physical hub over BLE (or experimental USB serial)."""

    def __init__(self, settings, transport):
        super().__init__()
        self.settings = settings
        self.hub = HubConnection(transport)
        self.hub.on_tunnel = self.feed
        self.hub.on_console = lambda s: self.on_event(f"Hub console: {s.strip()}")
        self.hub.on_disconnect = self._lost
        self.hub.on_program_stopped = lambda: self.on_event("Hub program stopped")
        self.on_disconnect: Callable[[], None] = lambda: None

    def _lost(self):
        self.connected = False
        self.on_event("Bluetooth connection lost. The hub watchdog stops the motors.")
        self.on_disconnect()

    async def _send_text(self, text: str):
        if not self.connected:
            raise HubError("robot not connected")
        await self.hub.send_tunnel(text.encode("ascii"))

    async def connect(self, progress=lambda msg: None):
        hub_cfg = self.settings.section("hub")
        progress("Connecting over Bluetooth...")
        await self.hub.connect(hub_cfg["battery_interval_ms"])
        self.hub_name = self.hub.hub_name
        progress(f"Connected to {self.hub_name} (firmware {self.hub.info.firmware})")
        self.connected = True
        slot = int(hub_cfg["receiver_slot"])
        if hub_cfg["upload_receiver_on_connect"]:
            progress(f"Uploading receiver to slot {slot}...")
            await self.hub.stop_program(slot)
            await self.hub.upload(receiver_source(self.settings), slot)
        progress(f"Starting receiver in slot {slot}...")
        self.ready.clear()
        await self.hub.start_program(slot)
        try:
            await asyncio.wait_for(self.ready.wait(), 6.0)
        except asyncio.TimeoutError:
            raise HubError("receiver did not report READY. Check the hub screen/console; "
                           "the tunnel API may be unavailable on this firmware.") from None
        cal = self.settings.cal
        max_dps = self.settings.pct_to_dps(cal["MAX_DRIVE_PCT"])
        if not await self.configure(max_dps, hub_cfg["watchdog_ms"], hub_cfg["telemetry_ms"]):
            raise HubError("receiver did not confirm its safety settings")
        progress("Receiver running. Controls enabled.")

    @property
    def battery_level(self):
        return self.hub.battery

    async def run_program(self, source: bytes, slot: int):
        """Explicit 'run on robot': stop receiver, upload, start. Never automatic."""
        recv_slot = int(self.settings.section("hub")["receiver_slot"])
        try:
            await self.stop(wait=True)
        except HubError:
            pass
        await self.hub.stop_program(recv_slot)
        self.ready.clear()
        await self.hub.upload(source, slot)
        await self.hub.start_program(slot)

    async def stop_program(self, slot: int):
        await self.hub.stop_program(slot)

    async def restart_receiver(self):
        slot = int(self.settings.section("hub")["receiver_slot"])
        self.ready.clear()
        await self.hub.start_program(slot)
        await asyncio.wait_for(self.ready.wait(), 6.0)
        hub_cfg = self.settings.section("hub")
        await self.configure(self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"]),
                             hub_cfg["watchdog_ms"], hub_cfg["telemetry_ms"])

    async def close(self):
        if self.connected:
            try:
                await self.stop()
                await asyncio.sleep(0.05)
                await self.stop()
            except Exception:
                pass
        self.connected = False
        await self.hub.close()
