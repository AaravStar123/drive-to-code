"""A fake SPIKE hub that speaks LEGO's documented BLE protocol byte-for-byte.

It plugs in where BleTransport would, so RealRobot/HubConnection run their
real code: framing, packet splitting, upload with CRC checks, program start,
TunnelMessage. Behind it, the uploaded program (receiver.py) really runs in
the simulator runtime. Only the radio and the real firmware are missing.

Program execution and the radio link are modelled independently (B093):
* a program that returns or crashes ends like on HubOS: `running` clears and
  a ProgramFlowNotification(STOP) is sent;
* `close()`/`drop_radio()` is a radio loss: the program keeps running (its
  watchdog must stop the motors) and nothing more reaches the app;
* `power_off()` ends everything (tests use it for cleanup).
"""
import struct
import threading

from app import lego_protocol as L
from app.spike_sim_runtime import RealClock, RobotPhysics, SimStop, SpikeRuntime


class FakeHubTransport:
    MAX_PACKET = 20          # small on purpose: forces message splitting
    MAX_CHUNK = 64

    def __init__(self, loop):
        self.loop = loop
        self.on_data = lambda b: None
        self.on_disconnect = lambda: None
        self.packet_size = 20
        self.name = "FakeHub"
        self.asm = L.FrameAssembler()
        self.slots = {}
        self.upload = None
        self.running = None
        self.log = []
        self.connected = False
        self.raw_writes = []
        self._reply_lock = threading.Lock()
        self._program_lock = threading.RLock()
        self._cleanup_timer = None
        self.radio_drops = 0

    async def open(self):
        self.connected = True

    async def close(self):
        self.drop_radio(notify=False)

    def drop_radio(self, notify=True):
        """Radio loss: the hub program keeps running, the app hears nothing more."""
        was_connected = self.connected
        self.connected = False
        if was_connected:
            self.radio_drops += 1
            if notify:
                self.loop.call_soon_threadsafe(self.on_disconnect)
        if self.running and self._cleanup_timer is None:
            # Test-process hygiene only: an orphaned program is powered off later.
            self._cleanup_timer = threading.Timer(3.0, self.power_off)
            self._cleanup_timer.daemon = True
            self._cleanup_timer.start()

    def power_off(self):
        self.connected = False
        self._stop_program()

    async def write(self, data: bytes):
        if not self.connected:
            from app.robot_connection import HubError
            raise HubError("not connected")
        assert len(data) <= self.packet_size, "app wrote a packet bigger than max_packet_size"
        self.raw_writes.append(bytes(data))
        for msg in self.asm.feed(data):
            self._handle(msg)

    # --- hub -> app ---------------------------------------------------------
    def _reply(self, payload: bytes):
        if not self.connected:
            return  # nothing reaches the app over a dropped radio link
        frame = L.pack(payload)
        # A real hub sends one notification stream; the lock keeps the packets of
        # one frame together when the program thread and the protocol both reply.
        with self._reply_lock:
            for i in range(0, len(frame), self.MAX_PACKET):   # notifications are split too
                chunk = frame[i:i + self.MAX_PACKET]
                self.loop.call_soon_threadsafe(self.on_data, chunk)

    def _handle(self, msg: bytes):
        kind = msg[0]
        self.log.append(kind)
        if kind == L.INFO_REQUEST:
            self._reply(struct.pack("<BBBHBBHHHHH", 1, 1, 0, 0, 1, 8, 149,
                                    self.MAX_PACKET, 2048, self.MAX_CHUNK, 0))
        elif kind == L.GET_HUB_NAME_REQUEST:
            self._reply(bytes([L.GET_HUB_NAME_RESPONSE]) + b"Test Hub\x00".ljust(30, b"\x00"))
        elif kind == L.DEVICE_NOTIFICATION_REQUEST:
            self._reply(bytes([L.DEVICE_NOTIFICATION_RESPONSE, 0]))
        elif kind == L.CLEAR_SLOT_REQUEST:
            self.slots.pop(msg[1], None)
            self._reply(bytes([L.CLEAR_SLOT_RESPONSE, 0]))
        elif kind == L.START_FILE_UPLOAD_REQUEST:
            name_end = msg.index(b"\x00", 1)
            name = msg[1:name_end].decode()
            slot, file_crc = struct.unpack("<BI", msg[name_end + 1:name_end + 6])
            ok = name == "program.py" and self.running is None
            self.upload = {"slot": slot, "crc": file_crc, "data": b"", "running": 0} if ok else None
            self._reply(bytes([L.START_FILE_UPLOAD_RESPONSE, 0 if ok else 1]))
        elif kind == L.TRANSFER_CHUNK_REQUEST:
            running, size = struct.unpack("<IH", msg[1:7])
            chunk = msg[7:7 + size]
            up = self.upload
            ok = up is not None and size <= self.MAX_CHUNK and L.crc(chunk, up["running"]) == running
            if ok:
                up["data"] += chunk
                up["running"] = running
                if L.crc(up["data"]) == up["crc"]:     # complete file with matching CRC
                    self.slots[up["slot"]] = up["data"]
            self._reply(bytes([L.TRANSFER_CHUNK_RESPONSE, 0 if ok else 1]))
        elif kind == L.PROGRAM_FLOW_REQUEST:
            action, slot = msg[1], msg[2]
            if action == L.PROGRAM_ACTION_STOP:
                self._stop_program()
                ok = True
            else:
                ok = slot in self.slots
                if ok:
                    self._stop_program()
                    self._start_program(self.slots[slot].decode())
            self._reply(bytes([L.PROGRAM_FLOW_RESPONSE, 0 if ok else 1]))
        elif kind == L.TUNNEL_MESSAGE:
            if self.running:
                self.running["rt"].tunnel.deliver(L.parse_tunnel(msg))

    def _start_program(self, source):
        ph = RobotPhysics()
        ph.trace_every = 1e9
        clock = RealClock()
        rt = SpikeRuntime(ph, clock, on_tunnel_send=lambda b: self._reply(L.tunnel_message(b)))

        entry = {}

        def run():
            try:
                rt.run_source(source)
            except SimStop:
                pass
            except Exception as error:   # a crashing program also ends
                entry["error"] = error
            finally:
                self._program_ended(entry)

        th = threading.Thread(target=run, daemon=True)
        entry.update({"rt": rt, "clock": clock, "thread": th, "physics": ph})
        with self._program_lock:
            self.running = entry
        th.start()

    def _program_ended(self, entry):
        with self._program_lock:
            if self.running is not entry:
                return   # stopped explicitly; that path notified already
            self.running = None
        self._reply(bytes([L.PROGRAM_FLOW_NOTIFICATION, L.PROGRAM_ACTION_STOP]))

    def _stop_program(self):
        with self._program_lock:
            entry, self.running = self.running, None
        if entry:
            entry["clock"].stopped = True
            if entry["thread"] is not threading.current_thread():
                entry["thread"].join(timeout=1)
            self._reply(bytes([L.PROGRAM_FLOW_NOTIFICATION, L.PROGRAM_ACTION_STOP]))
