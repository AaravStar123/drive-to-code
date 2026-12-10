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
import contextlib
import logging
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from hub import protocol as P

from . import lego_protocol as L

log = logging.getLogger("robot")
ROOT = Path(__file__).resolve().parent.parent
RECEIVER_PATH = ROOT / "hub" / "receiver.py"
UPLOAD_CHUNK_BYTES = 128
UPLOAD_ACK_TIMEOUT = 15.0
UPLOAD_FINAL_ACK_TIMEOUT = 30.0


class HubError(Exception):
    pass


class ProgramStopRejected(HubError):
    """A complete, explicit NACK—not a timeout or a malformed STOP reply."""

    def __init__(self):
        super().__init__("hub rejected program STOP (status 0x01)")


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------
BLE_CONNECT_ATTEMPTS = 3
BLE_RETRY_DELAYS = (0.4, 1.0)

_NOT_FOUND_HINT = ("Make sure the hub is on, its Bluetooth light is blinking (press the Bluetooth button), "
                   "it is within a few metres, and the LEGO SPIKE App is closed.")


def explain_ble_error(error: BaseException, address: str = "") -> str:
    """A short, actionable message for a Bluetooth failure (bleak exception names
    are matched by name so the transport works without importing bleak.exc)."""
    name = type(error).__name__
    text = str(error).strip()
    lowered = text.lower()
    where = f" {address}" if address else ""
    if name == "BleakBluetoothNotAvailableError" or "bluetooth is turned off" in lowered \
            or "powered off" in lowered or "no bluetooth adapter" in lowered or "adapter" in lowered and "not" in lowered:
        return "Bluetooth is off or unavailable on this computer. Turn Bluetooth on and try again."
    if "not authorized" in lowered or "unauthorized" in lowered or "permission" in lowered:
        return ("This app is not allowed to use Bluetooth. Allow Bluetooth access for the launcher "
                "(macOS: System Settings > Privacy & Security > Bluetooth) and try again.")
    if name == "BleakDeviceNotFoundError" or "not found" in lowered or "was not found" in lowered:
        return f"Hub{where} was not found. {_NOT_FOUND_HINT}"
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)) or "timeout" in lowered or "timed out" in lowered:
        return f"Timed out connecting to the hub{where}. {_NOT_FOUND_HINT}"
    return f"Bluetooth connection to the hub{where} failed ({name}{': ' + text if text else ''}). {_NOT_FOUND_HINT}"


def _retryable_ble_error(error: BaseException) -> bool:
    if isinstance(error, (HubError, asyncio.CancelledError)) or not isinstance(error, Exception):
        return False
    lowered = str(error).lower()
    # Missing adapters/permissions do not fix themselves within a second.
    return not (type(error).__name__ == "BleakBluetoothNotAvailableError" or "not authorized" in lowered or
                "powered off" in lowered or "turned off" in lowered or "permission" in lowered)


class BleTransport:
    def __init__(self, address: str):
        self.address = address
        self.client = None
        self.on_data: Callable[[bytes], None] = lambda b: None
        self.on_disconnect: Callable[[], None] = lambda: None
        self.packet_size = 20
        self.max_write_size = 20
        self.name = address

    @staticmethod
    async def scan(timeout: float = 5.0, *, settle: float = 1.5, name: str | None = None) -> list[dict]:
        """Find advertising SPIKE hubs, strongest signal first.

        Returns `settle` seconds after the first hub appears (or immediately when
        the hub called `name` appears) instead of always waiting `timeout`.
        """
        from bleak import BleakScanner
        hubs: dict[str, dict] = {}
        first_seen = asyncio.Event()
        wanted = asyncio.Event()

        def seen(device, adv):
            if L.SERVICE_UUID not in [u.lower() for u in (adv.service_uuids or [])]:
                return
            hub_name = adv.local_name or device.name or "SPIKE hub"
            hubs[device.address] = {"address": device.address, "name": hub_name, "rssi": adv.rssi}
            first_seen.set()
            if name is not None and hub_name == name:
                wanted.set()

        try:
            scanner = BleakScanner(detection_callback=seen)
        except Exception as error:
            raise HubError(explain_ble_error(error)) from error
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        try:
            async with scanner:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(first_seen.wait(), max(0.0, deadline - loop.time()))
                if first_seen.is_set() and not wanted.is_set():
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(wanted.wait(),
                                               max(0.0, min(deadline, loop.time() + settle) - loop.time()))
        except HubError:
            raise
        except Exception as error:
            raise HubError(explain_ble_error(error)) from error
        return sorted(hubs.values(), key=lambda h: -(h["rssi"] if h["rssi"] is not None else -999))

    async def open(self):
        """Connect, retrying transient radio failures with a short backoff."""
        for attempt in range(BLE_CONNECT_ATTEMPTS):
            try:
                await self._open_once()
                return
            except BaseException as error:
                if attempt + 1 >= BLE_CONNECT_ATTEMPTS or not _retryable_ble_error(error):
                    if isinstance(error, Exception) and not isinstance(error, HubError):
                        raise HubError(explain_ble_error(error, self.address)) from error
                    raise
                log.info("BLE connect attempt %d failed (%r); retrying", attempt + 1, error)
                await asyncio.sleep(BLE_RETRY_DELAYS[min(attempt, len(BLE_RETRY_DELAYS) - 1)])

    async def _open_once(self):
        from bleak import BleakClient
        # These handlers carry HubConnection's generation; never resolve them on a later open.
        on_data, on_disconnect = self.on_data, self.on_disconnect
        # A failed attempt's late disconnect callback must not tear down the
        # retry that follows it on the same connection generation.
        live = [True]
        client = BleakClient(self.address, disconnected_callback=lambda c: on_disconnect() if live[0] else None,
                             timeout=15.0)
        self.client = client
        try:
            await client.connect()
            characteristic = client.services.get_characteristic(L.RX_CHAR_UUID)
            if characteristic is None:
                raise HubError("SPIKE command characteristic was not found")
            self.max_write_size = max(1, int(characteristic.max_write_without_response_size))
            self.packet_size = min(self.packet_size, self.max_write_size)
            await client.start_notify(L.TX_CHAR_UUID, lambda ch, data: on_data(bytes(data)))
        except BaseException:
            live[0] = False
            try:
                await asyncio.wait_for(client.disconnect(), 3.0)
            except Exception:
                log.debug("BLE setup cleanup failed", exc_info=True)
            finally:
                if self.client is client:
                    self.client = None
            raise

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
        self.ser = await asyncio.to_thread(serial.Serial, self.port, 115200, timeout=0, write_timeout=1.0)
        self._task = asyncio.create_task(self._reader())

    async def _reader(self):
        try:
            while self.ser and self.ser.is_open:
                data = self.ser.read(1024)
                if data:
                    self.on_data(data)
                await asyncio.sleep(0.005)
        except Exception:
            self.on_disconnect()

    async def write(self, data: bytes):
        if self.ser is None or not self.ser.is_open:
            raise HubError("not connected")
        count = await asyncio.to_thread(self.ser.write, data)
        if count != len(data):
            raise HubError("incomplete USB write")

    async def close(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.ser:
            await asyncio.to_thread(self.ser.close)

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
        self.motors: dict = {}
        self.device_received_at = 0.0
        self.motor_received_at: dict = {}
        self.battery_received_at = 0.0
        self._waiters: dict[int, list[asyncio.Future]] = {}
        self.on_tunnel: Callable[[bytes], None] = lambda b: None
        self.on_console: Callable[[str], None] = lambda s: None
        self.on_program_stopped: Callable[[], None] = lambda: None
        self.on_disconnect: Callable[[], None] = lambda: None
        self.t.on_data = self._on_data
        self.t.on_disconnect = self._disconnected
        self.loop = None
        self._write_lock = asyncio.Lock()   # keep split packets of one frame together
        self._upload_lock = asyncio.Lock()
        self._response_locks = {}
        self._start_guard: ContextVar[Callable[[], None] | None] = ContextVar("program_start_guard", default=None)
        # Response id -> replies still owed by the hub for timed-out/unawaited requests.
        self._poisoned: dict[int, int] = {}
        self._generation = 0
        self._active = True

    def _invalidate(self, reason="hub disconnected"):
        self._generation += 1
        self._active = False
        self.assembler = L.FrameAssembler()
        self.motors.clear()
        self.motor_received_at.clear()
        self.device_received_at = 0.0
        self.battery_received_at = 0.0
        self.battery = None
        for waiters in self._waiters.values():
            for fut in waiters:
                if not fut.done():
                    fut.set_exception(HubError(reason))
        self._waiters.clear()

    def _disconnected(self, generation=None):
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._finish_disconnect,
                                           self._generation if generation is None else generation)

    def _finish_disconnect(self, generation):
        if generation != self._generation or not self._active:
            return
        self._invalidate()
        self.on_disconnect()

    def _on_data(self, data: bytes, generation=None):
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self._handle, data,
                                           self._generation if generation is None else generation)

    def _handle(self, data: bytes, generation=None):
        if not self._active or (generation is not None and generation != self._generation):
            return
        for msg in self.assembler.feed(data):
            if not msg:
                continue
            kind = msg[0]
            waiters = self._waiters.get(kind)
            consumed = False
            while waiters:
                fut = waiters.pop(0)
                if not fut.done():
                    fut.set_result(msg)
                    consumed = True
                    break
            if not consumed and kind in self._poisoned:
                # Requests of a poisoned kind are refused, so the owed replies
                # are counted exactly. Once every late reply has arrived the
                # stream is back in step and requests proceed without reconnect.
                self._poisoned[kind] -= 1
                if self._poisoned[kind] <= 0:
                    del self._poisoned[kind]
                    log.info("late hub reply 0x%02X resynchronized the request stream", kind)
            try:
                if kind == L.TUNNEL_MESSAGE:
                    if len(msg) < 3 or int.from_bytes(msg[1:3], "little") != len(msg) - 3:
                        raise ValueError("invalid tunnel length")
                    self.on_tunnel(L.parse_tunnel(msg))
                elif kind == L.CONSOLE_NOTIFICATION:
                    self.on_console(L.parse_string(msg))
                elif kind == L.DEVICE_NOTIFICATION:
                    if len(msg) < 3 or int.from_bytes(msg[1:3], "little") != len(msg) - 3:
                        raise ValueError("invalid device notification length")
                    st = L.parse_device_notification(msg)
                    received = time.monotonic()
                    if st.battery is not None:
                        self.battery = st.battery
                        self.battery_received_at = received
                    self.motors.update(st.motors)
                    for port in st.motors:
                        self.motor_received_at[port] = received
                    if st.battery is not None or st.motors or st.imu is not None:
                        self.device_received_at = received
                elif kind == L.PROGRAM_FLOW_NOTIFICATION and L.parse_program_flow_notification(msg):
                    self.on_program_stopped()
            except Exception:
                log.exception("hub notification failed (0x%02X)", kind)

    async def send(self, payload: bytes, *, guard: Callable[[], None] | None = None):
        """Frame a message and write it in packets of at most max_packet_size (official example)."""
        if self.info is not None and len(payload) > self.info.max_message_size:
            raise HubError("command exceeds the hub's negotiated message size")
        frame = L.pack(payload)
        size = self.t.packet_size
        async with self._write_lock:
            if not self._active:
                raise HubError("hub disconnected; reconnect before sending")
            if guard is not None:
                guard()  # A rejected, not-yet-written frame must not invalidate the link.
            try:
                async with asyncio.timeout(5.0):
                    for i in range(0, len(frame), size):
                        if i and guard is not None:
                            guard()  # Aborting a partially written frame requires reconnect.
                        await self.t.write(frame[i:i + size])
            except BaseException:
                # A cancelled partial frame cannot safely precede another frame.
                self._invalidate("transport write interrupted; reconnect")
                self.on_disconnect()
                raise

    def _owe_reply(self, response_id: int):
        self._poisoned[response_id] = self._poisoned.get(response_id, 0) + 1

    async def request(self, payload: bytes, response_id: int, timeout: float = 5.0,
                      *, guard: Callable[[], None] | None = None,
                      response_timeout: float | None = None) -> bytes:
        fut = None
        sent = False
        frame_complete = False
        try:
            async with asyncio.timeout(timeout) as deadline:
                lock = self._response_locks.setdefault(response_id, asyncio.Lock())
                async with lock:
                    if guard is not None:
                        guard()
                    if response_id in self._poisoned:
                        raise HubError("ambiguous earlier hub reply still outstanding; "
                                       "retry in a moment or reconnect")
                    fut = asyncio.get_running_loop().create_future()
                    self._waiters.setdefault(response_id, []).append(fut)
                    sent = True
                    await self.send(payload, guard=guard)
                    frame_complete = True
                    if response_timeout is not None:
                        # Upload writes can consume most of the ordinary request
                        # budget. Give the ACK its own bounded wait after the frame
                        # is complete, retaining the same waiter and response lock.
                        deadline.reschedule(asyncio.get_running_loop().time() + response_timeout)
                    return await fut
        except asyncio.TimeoutError:
            if sent and not (fut is not None and fut.done() and not fut.cancelled()):
                self._owe_reply(response_id)
            phase = (f"waiting for response 0x{response_id:02X}" if frame_complete else
                     "transmitting the frame" if sent else "waiting for the request channel")
            raise HubError(f"hub did not answer message 0x{payload[0]:02X} ({phase})") from None
        except asyncio.CancelledError:
            if sent and not (fut is not None and fut.done() and not fut.cancelled()):
                self._owe_reply(response_id)
            raise
        finally:
            if fut is not None:
                waiters = self._waiters.get(response_id, [])
                if fut in waiters:
                    waiters.remove(fut)
                if not waiters:
                    self._waiters.pop(response_id, None)
                if not fut.done():
                    fut.cancel()
                elif not fut.cancelled():
                    fut.exception()

    async def connect(self, battery_interval_ms: int = 2000):
        self.loop = asyncio.get_running_loop()
        self._generation += 1
        generation = self._generation
        self.t.on_data = lambda data: self._on_data(data, generation)
        self.t.on_disconnect = lambda: self._disconnected(generation)
        self._active = True
        self._poisoned.clear()
        self.assembler = L.FrameAssembler()
        try:
            await self.t.open()
        except BaseException:
            if generation == self._generation:
                self._invalidate("hub connection setup failed")
            raise
        try:
            self.info = L.parse_info_response(await self.request(L.info_request(), L.INFO_RESPONSE))
        except ValueError as error:
            raise HubError(f"hub sent an invalid info response ({error}); "
                           "is this a SPIKE Prime hub with SPIKE App 3 firmware?") from None
        if self.info.max_packet_size < 1 or self.info.max_message_size < 2:
            raise HubError("hub advertised invalid packet/message limits")
        self.t.packet_size = min(self.info.max_packet_size,
                                 getattr(self.t, "max_write_size", self.info.max_packet_size))
        try:
            self.hub_name = L.parse_string(await self.request(L.get_hub_name_request(), L.GET_HUB_NAME_RESPONSE))
        except HubError:
            self.hub_name = getattr(self.t, "name", "SPIKE hub")
        if battery_interval_ms:
            await self.request(L.device_notification_request(battery_interval_ms), L.DEVICE_NOTIFICATION_RESPONSE)

    async def upload(self, source: bytes, slot: int, progress: Callable[[float], None] = lambda f: None):
        """Upload a program into a slot. Uses the official upload sequence."""
        async with self._upload_lock:
            await self._upload(source, slot, progress)

    async def _upload(self, source, slot, progress):
        if not self.info or not source or self.info.max_chunk_size <= 0:
            raise HubError("invalid upload or hub chunk size")
        chunk = min(UPLOAD_CHUNK_BYTES, self.info.max_chunk_size, self.info.max_message_size - 7)
        if len(source) > chunk:
            chunk -= chunk % 4  # Only the last CRC block may contain padding.
        if chunk < 1 or self.info.max_message_size < len(L.start_file_upload_request("program.py", slot, L.crc(source))):
            raise HubError("hub upload limits are too small for a CRC-aligned transfer")
        cleared = await self.request(L.clear_slot_request(slot), L.CLEAR_SLOT_RESPONSE)
        if cleared == bytes([L.CLEAR_SLOT_RESPONSE, 1]):
            # Firmware can reject clearing an empty slot. The following upload
            # request is authoritative; a NACK here is not reported as success.
            log.info("Slot %s clear was not acknowledged; checking file-upload acceptance", slot)
        elif cleared != bytes([L.CLEAR_SLOT_RESPONSE, 0]):
            raise HubError(f"invalid clear-slot response: {cleared.hex(' ')}")
        ok = L.parse_status(await self.request(
            L.start_file_upload_request("program.py", slot, L.crc(source)), L.START_FILE_UPLOAD_RESPONSE))
        if not ok:
            raise HubError("hub refused the upload (is a program running?)")
        running = 0
        total_chunks = (len(source) + chunk - 1) // chunk
        for i in range(0, len(source), chunk):
            part = source[i:i + chunk]
            running = L.crc(part, running)
            final = i + len(part) == len(source)
            log.info("Upload slot %s: chunk %s/%s, bytes %s..%s/%s, BLE packet %s bytes",
                     slot, i // chunk + 1, total_chunks, i, i + len(part), len(source), self.t.packet_size)
            try:
                reply = await self.request(L.transfer_chunk_request(running, part), L.TRANSFER_CHUNK_RESPONSE,
                                           response_timeout=UPLOAD_FINAL_ACK_TIMEOUT if final else UPLOAD_ACK_TIMEOUT)
            except HubError as error:
                raise HubError(f"Upload chunk {i // chunk + 1}/{total_chunks} at byte {i}/{len(source)} "
                               f"{'(final chunk) ' if final else ''}failed: {error}") from error
            ok = L.parse_status(reply)
            if not ok:
                raise HubError(f"hub rejected upload chunk at byte {i}")
            progress(min(1.0, (i + len(part)) / len(source)))

    async def start_program(self, slot: int):
        if not L.parse_status(await self.request(L.program_flow_request(False, slot), L.PROGRAM_FLOW_RESPONSE,
                                                guard=self._start_guard.get())):
            raise HubError(f"hub could not start slot {slot}")

    async def stop_program(self, slot: int):
        payload = L.program_flow_request(True, slot)
        if L.PROGRAM_FLOW_RESPONSE in self._poisoned:
            await self.send(payload)  # best effort STOP, without claiming a late ACK confirms it
            self._owe_reply(L.PROGRAM_FLOW_RESPONSE)
            raise HubError("program stop unconfirmed: an earlier hub reply is still outstanding; "
                           "retry in a moment or reconnect")
        response = await self.request(payload, L.PROGRAM_FLOW_RESPONSE, timeout=3)
        if len(response) != 2 or response[0] != L.PROGRAM_FLOW_RESPONSE or response[1] not in (0, 1):
            raise HubError(f"invalid program STOP response: {response.hex(' ')}")
        if response[1] == 1:
            raise ProgramStopRejected()
        return True

    async def send_tunnel(self, data: bytes):
        await self.send(L.tunnel_message(data))

    async def close(self):
        self._invalidate()
        await asyncio.wait_for(self.t.close(), 3.0)


def compact_receiver_source(source: str) -> str:
    """Reduce the generated receiver's transfer/parser load without rewriting strings."""
    import io
    import tokenize

    tokens = []
    depth = 0
    line_has_code = False
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, value = token.type, token.string
        if kind == tokenize.COMMENT:
            continue
        if kind == tokenize.INDENT:
            depth += 1
            value = " " * depth
        elif kind == tokenize.DEDENT:
            depth -= 1
        elif kind == tokenize.NL and not line_has_code:
            continue
        elif kind in (tokenize.NEWLINE, tokenize.NL):
            line_has_code = False
        elif kind != tokenize.ENDMARKER:
            line_has_code = True
        tokens.append((kind, value))
    return tokenize.untokenize(tokens)


def receiver_source(settings, *, compact=True) -> bytes:
    """hub/receiver.py with your configured drive ports filled in."""
    hub_cfg = settings.section("hub")
    source = RECEIVER_PATH.read_text(encoding="utf8")
    version = re.search(r"^PROTO\s*=\s*(\d+)", source, re.M)
    if version is None or int(version.group(1)) != P.PROTOCOL_VERSION:
        raise HubError("The app files were updated while this desktop server was running. Restart the desktop app, or use the latest hosted app, before reconnecting.")
    lines = []
    for line in source.split("\n"):
        if "# @left_port" in line:
            line = f"LEFT = port.{hub_cfg['left_port']}    # @left_port"
        elif "# @right_port" in line:
            line = f"RIGHT = port.{hub_cfg['right_port']}   # @right_port"
        elif "# @att_ports" in line:
            att = settings.section("attachments")
            line = f"ATT = [port.{att['att1_port']}, port.{att['att2_port']}]   # @att_ports"
        elif "# @left_sign" in line:
            line = f"LEFT_SIGN = {-1 if hub_cfg.get('left_inverted', False) else 1}    # @left_sign"
        elif "# @right_sign" in line:
            line = f"RIGHT_SIGN = {-1 if hub_cfg.get('right_inverted', False) else 1}   # @right_sign"
        elif "# @att_signs" in line:
            att = settings.section("attachments")
            signs = [-1 if att.get(f'att{i}_inverted', False) else 1 for i in (1, 2)]
            line = f"ATT_SIGN = {signs}   # @att_signs"
        elif "# @runtime_embedded" in line:
            line = "RUNTIME_EMBEDDED = True  # @runtime_embedded"
        lines.append(line)
    from .code_generator import _MOTION, _STARTUP, _configured_ports, _robot_block
    runtime = _robot_block(settings, _configured_ports(settings)) + _MOTION + _STARTUP
    source = runtime + "\n" + "\n".join(lines)
    return (compact_receiver_source(source) if compact else source).encode("utf8")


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
        self.last_telemetry = 0.0
        self.telemetry_received = asyncio.Event()
        self.ready_error = ""
        self.on_telemetry: Callable[[P.Telemetry], None] = lambda t: None
        self.on_event: Callable[[str], None] = lambda s: None
        self.on_run_state: Callable[[P.RunState], None] = lambda s: None
        self.route_active = False
        self.run_id = 0
        self._route_generation = 0
        self._route_error = ""
        self._route_guard = ContextVar("route_write_guard", default=None)
        self._acks: dict[tuple, asyncio.Future] = {}
        self._telemetry_waiters: dict[asyncio.Future, int] = {}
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
            msg = P.parse_line(line)
            if msg is not None:
                self.last_rx = time.monotonic()
            if isinstance(msg, P.Telemetry):
                self.last_telemetry = time.monotonic()
                self.telemetry = msg
                self.telemetry_received.set()
                for fut, requested_seq in tuple(self._telemetry_waiters.items()):
                    # A periodic packet already in flight can arrive after G was
                    # queued. Only an applied command at/after this request proves
                    # the snapshot crossed its reset/stop boundary (including wrap).
                    if not fut.done() and 0 <= msg.seq < 100000 and (msg.seq - requested_seq) % 100000 < 50000:
                        fut.set_result(msg)
                self._notify(self.on_telemetry, msg)
            elif isinstance(msg, P.Ready):
                self.ready_proto = msg.proto
                self.ready_error = "" if msg.proto == P.PROTOCOL_VERSION else "incompatible receiver protocol"
                self.ready.set()
                self._notify(self.on_event, f"Receiver ready (protocol {msg.proto})")
            elif isinstance(msg, P.Ack):
                fut = self._acks.pop((msg.seq, msg.cmd), None)
                if fut and not fut.done():
                    fut.set_result(True)
            elif isinstance(msg, P.HubError):
                self._notify(self.on_event, f"Hub: {msg.text}")
            elif isinstance(msg, P.RunState) and msg.run_id == self.run_id:
                self.route_active = msg.phase in ("loading", "reset", "running", "returning")
                if msg.phase in ("error", "stopped"):
                    self._route_error = msg.message or f"Replay {msg.phase}"
                    for (_, command), future in tuple(self._acks.items()):
                        if command in ("B", "Q", "R") and not future.done():
                            future.set_exception(HubError(self._route_error))
                self._notify(self.on_run_state, msg)

    @staticmethod
    def _notify(callback, value):
        try:
            callback(value)
        except Exception:
            log.exception("receiver observer failed")

    def _reset_receiver_state(self, reason="receiver stopped"):
        self.route_active = False
        self._route_error = ""
        self._route_generation += 1
        self.ready.clear()
        self.ready_error = ""
        self.telemetry_received.clear()
        self.telemetry = None
        self.last_rx = self.last_telemetry = 0.0
        self.lines = P.LineBuffer()
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(HubError(reason))
        self._acks.clear()
        for fut in self._telemetry_waiters:
            if not fut.done():
                fut.set_exception(HubError(reason))
        self._telemetry_waiters.clear()

    async def _send_wait(self, text: str, seq: int, cmd: str, timeout: float) -> bool:
        fut = asyncio.get_running_loop().create_future()
        self._acks[(seq, cmd)] = fut
        try:
            async with asyncio.timeout(timeout):
                await self._send_text(text)
                return await fut
        except asyncio.TimeoutError:
            return False
        finally:
            self._acks.pop((seq, cmd), None)
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                fut.exception()

    async def configure(self, max_dps: int, watchdog_ms: int, telemetry_ms: int) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_config(s, max_dps, watchdog_ms, telemetry_ms), s, "C", 2.0)

    async def drive(self, left: int, right: int, accel: int):
        await self._send_text(P.cmd_drive(self._next(), left, right, accel))

    async def stop(self, wait: bool = False) -> bool:
        self._route_generation += 1
        s = self._next()
        if wait:
            return await self._send_wait(P.cmd_stop(s), s, "S", 1.0)
        await self._send_text(P.cmd_stop(s))
        return True

    async def attachment(self, index: int, dps: int):
        await self._send_text(P.cmd_attachment(self._next(), index, dps))

    async def align_attachment(self, index: int, position: int, dps: int, timeout: float) -> bool:
        """Run one attachment to a logical position; True once the hub reports it there."""
        s = self._next()
        return await self._send_wait(P.cmd_align_attachment(s, index, position, dps), s, "P", timeout)

    async def reset_attachments(self) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_reset_attachments(s), s, "Y", 2.0)

    async def reset_attachment(self, index: int) -> bool:
        if type(index) is not int or index not in (0, 1):
            raise ValueError("attachment index must be 0 or 1")
        s = self._next()
        return await self._send_wait(P.cmd_reset_attachments(s, index), s, "Y", 2.0)

    async def request_telemetry(self, timeout: float = 1.5) -> P.Telemetry:
        fut = asyncio.get_running_loop().create_future()
        sequence = self._next()
        self._telemetry_waiters[fut] = sequence
        try:
            async with asyncio.timeout(timeout):
                await self._send_text(P.cmd_get_telemetry(sequence))
                return await fut
        except asyncio.TimeoutError:
            raise HubError("fresh telemetry was not received") from None
        finally:
            self._telemetry_waiters.pop(fut, None)
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                fut.exception()

    async def heartbeat(self):
        await self._send_text(P.cmd_heartbeat(self._next()))

    async def reset_gyro(self) -> bool:
        s = self._next()
        return await self._send_wait(P.cmd_reset_gyro(s, 0), s, "Z", 3.0)

    def telemetry_age(self) -> float:
        return time.monotonic() - self.last_telemetry if self.last_telemetry else 1e9

    def invalidate_pending_program(self):
        self._route_generation += 1

    async def run_route(self, commands):
        if not self.connected or not getattr(self, "receiver_active", True):
            raise HubError("receiver is not ready")
        generation = self._route_generation
        self.run_id = self.run_id % 1000000000 + 1
        run_id = self.run_id
        self._route_error = ""

        def guard():
            if generation != self._route_generation or not self.connected or run_id != self.run_id:
                raise HubError("route start cancelled by stop or disconnect")
            if self._route_error:
                raise HubError(self._route_error)

        token = self._route_guard.set(guard)
        try:
            guard()
            self.route_active = True
            seq = self._next()
            if not await self._send_wait(f"B {seq} {run_id} {len(commands)}\n", seq, "B", 2):
                raise HubError("receiver did not accept the route")
            limit = min(960, getattr(getattr(getattr(self, "hub", None), "info", None), "max_message_size", 963) - 3)
            index = 0
            while index < len(commands):
                guard()
                lines = []
                while index < len(commands) and len(lines) < 8:
                    seq = self._next()
                    values = " ".join(str(int(v)) if float(v).is_integer() else repr(float(v)) for v in commands[index])
                    line = f"Q {seq} {run_id} {index} {values}\n"
                    if len(line.encode()) > min(256, limit):
                        raise HubError("replay command exceeds the receiver line limit")
                    if lines and len("".join(lines)) + len(line) > limit:
                        break
                    lines.append(line); index += 1
                # The last ACK proves every preceding row in this ordered batch
                # was validated and stored. No program slot or BLE link changes.
                last_seq = int(lines[-1].split()[1])
                if not await self._send_wait("".join(lines), last_seq, "Q", 2):
                    raise HubError("receiver did not confirm the replay data")
            guard()
            seq = self._next()
            if not await self._send_wait(f"R {seq} {run_id}\n", seq, "R", 2):
                raise HubError("receiver did not confirm route start")
            return run_id
        except BaseException:
            if run_id == self.run_id:
                self.route_active = False
            raise
        finally:
            self._route_guard.reset(token)


class RealRobot(ReceiverClient):
    """The physical hub over BLE (or experimental USB serial)."""

    def __init__(self, settings, transport):
        super().__init__()
        self.settings = settings
        self.hub = HubConnection(transport)
        self.hub.on_tunnel = self.feed
        self.hub.on_console = lambda s: self.on_event(f"Hub console: {s.strip()}")
        self.hub.on_disconnect = self._lost
        self.hub.on_program_stopped = self._program_stopped
        self.on_disconnect: Callable[[], None] = lambda: None
        self.receiver_active = False
        self._program_generation = 0
        self._lifecycle_lock = asyncio.Lock()
        self._program_slot = None
        self.expected_hub_name = None
        self.program_done = asyncio.Event()
        self._external_running = False

    def invalidate_pending_program(self):
        """Synchronous admission barrier, called before scheduling any STOP task."""
        self._program_generation += 1
        super().invalidate_pending_program()

    def _check_program(self, generation):
        if generation != self._program_generation or not self.connected:
            raise HubError("program start cancelled by stop or disconnect")

    async def _start_program(self, slot, generation):
        # Task-local admission survives one-argument start_program hooks and their awaits.
        token = self.hub._start_guard.set(lambda: self._check_program(generation))
        try:
            self._check_program(generation)
            await self.hub.start_program(slot)
        finally:
            self.hub._start_guard.reset(token)

    def _program_stopped(self):
        self.receiver_active = False
        self._reset_receiver_state()
        self._notify(self.on_event, "Hub program stopped")
        if self._external_running:
            self._external_running = False
            self.program_done.set()

    def _lost(self):
        self.connected = False
        self.invalidate_pending_program()
        self.receiver_active = False
        self._reset_receiver_state("connection lost")
        self._notify(self.on_event, "Bluetooth connection lost. The hub watchdog stops the motors.")
        self.on_disconnect()

    async def _send_text(self, text: str):
        if not self.connected:
            raise HubError("robot not connected")
        guard = self._route_guard.get()
        if guard is None:
            await self.hub.send_tunnel(text.encode("ascii"))
        else:
            await self.hub.send(L.tunnel_message(text.encode("ascii")), guard=guard)

    async def connect(self, progress=lambda msg: None):
        try:
            async with self._lifecycle_lock:
                await self._connect(progress)
        except BaseException:
            await self.close()
            raise

    async def _connect(self, progress):
        hub_cfg = self.settings.section("hub")
        prepared_source = receiver_source(self.settings) if hub_cfg["upload_receiver_on_connect"] else None
        progress("Connecting over Bluetooth...")
        await self.hub.connect(hub_cfg["battery_interval_ms"])
        self.hub_name = self.hub.hub_name
        if self.expected_hub_name is not None and self.hub_name != self.expected_hub_name:
            raise HubError(f"Found hub {self.hub_name!r}, expected {self.expected_hub_name!r}; no program was changed")
        progress(f"Connected to {self.hub_name} (firmware {self.hub.info.firmware})")
        self.connected = True
        generation = self._program_generation
        slot = int(hub_cfg["receiver_slot"])
        if hub_cfg["upload_receiver_on_connect"]:
            progress(f"Preparing receiver slot {slot}...")
            try:
                await self.hub.stop_program(slot)
            except ProgramStopRejected:
                # STOP may NACK when no program is active in this slot. This is
                # only preparation: upload, START, READY, config and telemetry
                # must still succeed before the controller enables driving.
                progress("Preparatory STOP was not acknowledged (the hub may already be idle). "
                         "Checking receiver upload/start; controls remain disabled.")
            self._check_program(generation)
            progress(f"Uploading receiver to slot {slot}...")
            reported = -1

            def upload_progress(fraction):
                nonlocal reported
                percent = int(fraction * 100)
                if percent == 100 or percent // 10 > reported:
                    reported = percent // 10
                    progress(f"Receiver upload {percent}% ({round(fraction * len(prepared_source))}/{len(prepared_source)} bytes acknowledged)")

            await self.hub.upload(prepared_source, slot, progress=upload_progress)
            self._check_program(generation)
        progress(f"Starting receiver in slot {slot}...")
        self._reset_receiver_state()
        await self._start_program(slot, generation)
        self._check_program(generation)
        await self._receiver_handshake(generation)
        progress("Receiver running. Controls enabled.")

    async def _receiver_handshake(self, generation):
        hub_cfg = self.settings.section("hub")
        try:
            await asyncio.wait_for(self.ready.wait(), 6.0)
        except asyncio.TimeoutError:
            raise HubError("receiver did not report READY. Check the hub screen/console; "
                            "the tunnel API may be unavailable on this firmware.") from None
        self._check_program(generation)
        if self.ready_error:
            if getattr(self, "ready_proto", 0) > P.PROTOCOL_VERSION:
                raise HubError(f"This app is older than the receiver (hub protocol {self.ready_proto}, app protocol {P.PROTOCOL_VERSION}). Reload the hosted app or restart the desktop app; repeated uploads from the old app cannot fix this mismatch.")
            raise HubError(f"{self.ready_error}: the hub runs receiver protocol {getattr(self, 'ready_proto', '?')}, "
                           f"this app needs {P.PROTOCOL_VERSION}. Enable 'upload receiver on connect' or run "
                           "the upload_receiver script, then reconnect.")
        cal = self.settings.cal
        max_dps = self.settings.pct_to_dps(cal["MAX_DRIVE_PCT"])
        if not await self.configure(max_dps, hub_cfg["watchdog_ms"], hub_cfg["telemetry_ms"]):
            raise HubError("receiver did not confirm its safety settings")
        self._check_program(generation)
        try:
            await asyncio.wait_for(self.telemetry_received.wait(), 2.0)
        except asyncio.TimeoutError:
            raise HubError("receiver started but sent no telemetry; check the motors on the drive ports "
                           "and the hub console, then reconnect") from None
        self._check_program(generation)
        self.receiver_active = True
        self._program_slot = None

    @property
    def battery_level(self):
        return self.hub.battery

    async def run_program(self, source: bytes, slot: int):
        """Explicit 'run on robot': stop receiver, upload, start. Never automatic."""
        try:
            await self._run_program(source, slot)
        except asyncio.CancelledError:
            self.invalidate_pending_program()
            try:
                await self.stop_program(slot)
            except Exception:
                log.exception("cancelled program start STOP was not confirmed")
            raise

    async def _run_program(self, source: bytes, slot: int):
        generation = self._program_generation
        async with self._lifecycle_lock:
            self._check_program(generation)
            if not self.receiver_active:
                raise HubError("restart receiver before running another program")
            self._program_slot = slot
            # A preparation STOP is intentional, not cancellation of this run.
            if not await self.stop(wait=True):
                raise HubError("receiver STOP was not confirmed; program not started")
            self._external_running = False
            self.program_done.clear()
            self._check_program(generation)
            recv_slot = int(self.settings.section("hub")["receiver_slot"])
            await self.hub.stop_program(recv_slot)
            self._check_program(generation)
            self.receiver_active = False
            self._reset_receiver_state()
            await self.hub.upload(source, slot)
            self._check_program(generation)
            self._external_running = True
            await self._start_program(slot, generation)
            if generation != self._program_generation:
                await self.hub.stop_program(slot)
                raise HubError("program start cancelled by stop")

    async def stop_program(self, slot: int):
        self.invalidate_pending_program()
        self.receiver_active = False
        self._reset_receiver_state()
        return await self.hub.stop_program(slot)

    async def stop_all(self, wait=True):
        self.invalidate_pending_program()
        if self._program_slot is not None or not self.receiver_active:
            slot = self._program_slot
            if slot is None:
                slot = int(self.settings.section("hub")["receiver_slot"])
            return await self.stop_program(slot)
        return await self.stop(wait=wait)

    async def restart_receiver(self):
        generation = self._program_generation
        async with self._lifecycle_lock:
            self._check_program(generation)
            self.receiver_active = False
            slot = int(self.settings.section("hub")["receiver_slot"])
            await self.hub.stop_program(self._program_slot if self._program_slot is not None else slot)
            self._check_program(generation)
            self._reset_receiver_state()
            try:
                await self._start_program(slot, generation)
                self._check_program(generation)
                await self._receiver_handshake(generation)
            except BaseException:
                self.receiver_active = False
                self._reset_receiver_state()
                await self.hub.stop_program(slot)
                raise

    async def close(self):
        self.invalidate_pending_program()
        try:
            if self.connected:
                slot = self._program_slot
                if slot is None:
                    slot = int(self.settings.section("hub")["receiver_slot"])
                await self.hub.stop_program(slot)
        except Exception:
            log.exception("program STOP during close was not confirmed")
        finally:
            self.connected = False
            self.receiver_active = False
            self._reset_receiver_state("robot closed")
            await self.hub.close()
