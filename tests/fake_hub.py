"""A fake SPIKE hub that speaks LEGO's documented BLE protocol byte-for-byte.

It plugs in where BleTransport would, so RealRobot/HubConnection run their
real code: framing, packet splitting, upload with CRC checks, program start,
TunnelMessage. Behind it, the uploaded program (receiver.py) really runs in
the simulator runtime. Only the radio and the real firmware are missing.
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

    async def open(self):
        self.connected = True

    async def close(self):
        self.connected = False
        self._stop_program()

    async def write(self, data: bytes):
        assert len(data) <= self.packet_size, "app wrote a packet bigger than max_packet_size"
        self.raw_writes.append(bytes(data))
        for msg in self.asm.feed(data):
            self._handle(msg)

    # --- hub -> app ---------------------------------------------------------
    def _reply(self, payload: bytes):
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

        def run():
            try:
                rt.run_source(source)
            except SimStop:
                pass

        th = threading.Thread(target=run, daemon=True)
        self.running = {"rt": rt, "clock": clock, "thread": th, "physics": ph}
        th.start()

    def _stop_program(self):
        if self.running:
            self.running["clock"].stopped = True
            self.running["thread"].join(timeout=1)
            self.running = None
            self._reply(bytes([L.PROGRAM_FLOW_NOTIFICATION, L.PROGRAM_ACTION_STOP]))
