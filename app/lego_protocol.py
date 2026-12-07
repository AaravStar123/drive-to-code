"""LEGO SPIKE Prime (SPIKE App 3 / HubOS 3) BLE protocol: framing and messages.

Source of truth: the official LEGO protocol documentation
https://lego.github.io/spike-prime-docs  (repo LEGO/spike-prime-docs,
commit 446549146df626f5d7f332b0ea3cd0205ce23711).

The COBS encode/decode and pack/unpack functions are adapted from the
official examples in that repository (examples/python/cobs.py, crc.py,
messages.py), Copyright 2024 The LEGO Group, licensed under the Apache
License 2.0 with a modified trademark section. See THIRD_PARTY_NOTICES.md.

Everything in this file is documented by LEGO. Nothing here is guessed.
"""
from __future__ import annotations

import struct
from binascii import crc32 as _crc32
from dataclasses import dataclass, field

# --- BLE GATT (official, docs/source/connect.rst) ---------------------------
SERVICE_UUID = "0000fd02-0000-1000-8000-00805f9b34fb"
RX_CHAR_UUID = "0000fd02-0001-1000-8000-00805f9b34fb"  # hub receives (we write)
TX_CHAR_UUID = "0000fd02-0002-1000-8000-00805f9b34fb"  # hub transmits (we get notified)

# --- Message type IDs (official, docs/source/messages.rst) ------------------
INFO_REQUEST = 0x00
INFO_RESPONSE = 0x01
START_FILE_UPLOAD_REQUEST = 0x0C
START_FILE_UPLOAD_RESPONSE = 0x0D
TRANSFER_CHUNK_REQUEST = 0x10
TRANSFER_CHUNK_RESPONSE = 0x11
GET_HUB_NAME_REQUEST = 0x18
GET_HUB_NAME_RESPONSE = 0x19
PROGRAM_FLOW_REQUEST = 0x1E
PROGRAM_FLOW_RESPONSE = 0x1F
PROGRAM_FLOW_NOTIFICATION = 0x20
CONSOLE_NOTIFICATION = 0x21
DEVICE_NOTIFICATION_REQUEST = 0x28
DEVICE_NOTIFICATION_RESPONSE = 0x29
TUNNEL_MESSAGE = 0x32
DEVICE_NOTIFICATION = 0x3C
CLEAR_SLOT_REQUEST = 0x46
CLEAR_SLOT_RESPONSE = 0x47

PROGRAM_ACTION_START = 0x00
PROGRAM_ACTION_STOP = 0x01

# --- COBS (official algorithm) ----------------------------------------------
DELIMITER = 0x02
NO_DELIMITER = 0xFF
COBS_CODE_OFFSET = DELIMITER
MAX_BLOCK_SIZE = 84
XOR = 3


def cobs_encode(data: bytes) -> bytearray:
    buffer = bytearray()
    code_index = 0
    block = 0

    def begin_block():
        nonlocal code_index, block
        code_index = len(buffer)
        buffer.append(NO_DELIMITER)
        block = 1

    begin_block()
    for byte in data:
        if byte > DELIMITER:
            buffer.append(byte)
            block += 1
        if byte <= DELIMITER or block > MAX_BLOCK_SIZE:
            if byte <= DELIMITER:
                delimiter_base = byte * MAX_BLOCK_SIZE
                block_offset = block + COBS_CODE_OFFSET
                buffer[code_index] = delimiter_base + block_offset
            begin_block()
    buffer[code_index] = block + COBS_CODE_OFFSET
    return buffer


class FrameError(ValueError):
    """A frame that is not a valid encoding of any message (sync error)."""


def _unescape(code: int):
    """Strict inverse of the encoder's code byte: (delimiter value, block size)."""
    if code == NO_DELIMITER:
        return None, MAX_BLOCK_SIZE + 1
    # Encoder codes are 3..254: delimiter value 0..2 times 84 plus 1..84, offset 2.
    if not COBS_CODE_OFFSET < code < NO_DELIMITER:
        raise FrameError(f"invalid COBS code byte 0x{code:02X}")
    value, block = divmod(code - COBS_CODE_OFFSET, MAX_BLOCK_SIZE)
    if block == 0:
        block = MAX_BLOCK_SIZE
        value -= 1
    if not 0 <= value <= DELIMITER:
        raise FrameError(f"invalid COBS delimiter value in code 0x{code:02X}")
    return value, block


def cobs_decode(data: bytes) -> bytearray:
    """Decode one COBS block sequence, rejecting anything the encoder cannot emit.

    The official example decoder is permissive: truncated blocks, impossible
    code bytes, and literal bytes in the delimiter domain all decode to some
    payload. A noisy radio must produce a sync error instead of a different,
    plausible message (for example a fake "upload accepted" response).
    """
    buffer = bytearray()
    if not data:
        return buffer
    value, block = _unescape(data[0])
    for byte in data[1:]:
        block -= 1
        if block > 0:
            if byte <= DELIMITER:
                raise FrameError("delimiter-domain byte inside a COBS block")
            buffer.append(byte)
            continue
        if value is not None:
            buffer.append(value)
        value, block = _unescape(byte)
    # The final block must be complete, and only a delimiter-free terminator
    # (value 0, never a full 0xFF block) can end a frame.
    if block != 1 or value != 0:
        raise FrameError("truncated or unterminated COBS frame")
    return buffer


def pack(data: bytes) -> bytes:
    """COBS encode, XOR with 0x03, append the 0x02 end delimiter."""
    buffer = cobs_encode(data)
    for i in range(len(buffer)):
        buffer[i] ^= XOR
    buffer.append(DELIMITER)
    return bytes(buffer)


def unpack(frame: bytes) -> bytes:
    """Remove framing, undo XOR, COBS decode. Raises FrameError on invalid input."""
    start = 1 if frame and frame[0] == 0x01 else 0
    end = len(frame) - 1 if frame and frame[-1] == DELIMITER else len(frame)
    unframed = bytes(b ^ XOR for b in frame[start:end])
    if not unframed:
        raise FrameError("empty frame")
    return bytes(cobs_decode(unframed))


# Largest encoded frame we buffer. The hub negotiates far smaller messages
# (max_message_size is a few KiB); anything longer is noise or a lost delimiter.
MAX_FRAME_BYTES = 16384


class FrameAssembler:
    """Buffers raw notification bytes into complete messages.

    Follows the deframing table in docs/source/encoding.rst: 0x01 starts a
    high-priority message (pausing any low-priority one), 0x02 ends the
    message in progress. Each buffer is bounded; an overlong frame is dropped
    through its own end delimiter, so the next frame is decoded intact.
    """

    def __init__(self, max_frame: int = MAX_FRAME_BYTES):
        self.low = bytearray()
        self.high: bytearray | None = None
        self.max_frame = max_frame
        self.sync_errors = 0
        self._discard_low = False
        self._discard_high = False

    def feed(self, data: bytes) -> list[bytes]:
        messages: list[bytes] = []
        for byte in data:
            if byte == 0x01:
                if self.high is not None:  # illegal state per docs: resync
                    self.sync_errors += 1
                    self.low = bytearray()
                    self._discard_low = False
                self.high = bytearray()
                self._discard_high = False
            elif byte == 0x02:
                high = self.high is not None
                target = self.high if high else self.low
                discarding = self._discard_high if high else self._discard_low
                if target and not discarding:
                    try:
                        messages.append(unpack(bytes(target) + b"\x02"))
                    except Exception:
                        self.sync_errors += 1
                if high:
                    self.high = None
                    self._discard_high = False
                else:
                    self.low = bytearray()
                    self._discard_low = False
            elif self.high is not None:
                if not self._discard_high:
                    self.high.append(byte)
                    if len(self.high) > self.max_frame:
                        self.high = bytearray()
                        self._discard_high = True
                        self.sync_errors += 1
            elif not self._discard_low:
                self.low.append(byte)
                if len(self.low) > self.max_frame:
                    self.low = bytearray()
                    self._discard_low = True
                    self.sync_errors += 1
        return messages


def crc(data: bytes, seed: int = 0, align: int = 4) -> int:
    """CRC32 over data padded with zeros to a multiple of 4 bytes (official)."""
    remainder = len(data) % align
    if remainder:
        data = bytes(data) + b"\x00" * (align - remainder)
    return _crc32(data, seed)


# --- Message builders -------------------------------------------------------
def info_request() -> bytes:
    return bytes([INFO_REQUEST])


def get_hub_name_request() -> bytes:
    return bytes([GET_HUB_NAME_REQUEST])


def clear_slot_request(slot: int) -> bytes:
    _check_slot(slot)
    return struct.pack("<BB", CLEAR_SLOT_REQUEST, slot)


def start_file_upload_request(file_name: str, slot: int, file_crc: int) -> bytes:
    _check_slot(slot)
    if not isinstance(file_name, str) or not file_name or "\x00" in file_name:
        raise ValueError("file name must be a non-empty string without NUL characters")
    encoded = file_name.encode("utf8")
    if len(encoded) > 31:
        raise ValueError("file name too long (max 31 bytes)")
    return struct.pack(f"<B{len(encoded) + 1}sBI", START_FILE_UPLOAD_REQUEST, encoded, slot, file_crc)


def transfer_chunk_request(running_crc: int, chunk: bytes) -> bytes:
    return struct.pack(f"<BIH{len(chunk)}s", TRANSFER_CHUNK_REQUEST, running_crc, len(chunk), chunk)


def program_flow_request(stop: bool, slot: int) -> bytes:
    _check_slot(slot)
    action = PROGRAM_ACTION_STOP if stop else PROGRAM_ACTION_START
    return struct.pack("<BBB", PROGRAM_FLOW_REQUEST, action, slot)


def device_notification_request(interval_ms: int) -> bytes:
    return struct.pack("<BH", DEVICE_NOTIFICATION_REQUEST, max(0, min(65535, int(interval_ms))))


def tunnel_message(payload: bytes) -> bytes:
    return struct.pack(f"<BH{len(payload)}s", TUNNEL_MESSAGE, len(payload), payload)


def _check_slot(slot: int):
    if not 0 <= int(slot) <= 19:
        raise ValueError("program slot must be 0..19")


# --- Message parsers --------------------------------------------------------
@dataclass
class InfoResponse:
    rpc_major: int
    rpc_minor: int
    rpc_build: int
    firmware_major: int
    firmware_minor: int
    firmware_build: int
    max_packet_size: int
    max_message_size: int
    max_chunk_size: int
    product_group_device: int

    @property
    def firmware(self) -> str:
        return f"{self.firmware_major}.{self.firmware_minor}.{self.firmware_build}"


INFO_RESPONSE_SIZE = struct.calcsize("<BBBHBBHHHHH")


def parse_info_response(data: bytes) -> InfoResponse:
    if len(data) < INFO_RESPONSE_SIZE or data[0] != INFO_RESPONSE:
        raise ValueError(f"malformed InfoResponse ({len(data)} bytes)")
    values = struct.unpack("<BBBHBBHHHHH", data[:INFO_RESPONSE_SIZE])
    return InfoResponse(*values[1:])


def parse_status(data: bytes) -> bool:
    """Generic response: byte 1 is 0x00 for Acknowledged."""
    return len(data) >= 2 and data[1] == 0x00


def parse_string(data: bytes) -> str:
    return data[1:].split(b"\x00", 1)[0].decode("utf8", errors="replace")


def _sized_payload(data: bytes, kind: int, name: str) -> bytes:
    """Payload of a <id><uint16 size><payload> message whose size must be exact."""
    if len(data) < 3 or data[0] != kind:
        raise ValueError(f"malformed {name} header")
    size = struct.unpack("<H", data[1:3])[0]
    if size != len(data) - 3:
        raise ValueError(f"{name} declares {size} bytes but carries {len(data) - 3}")
    return bytes(data[3:])


def parse_tunnel(data: bytes) -> bytes:
    return _sized_payload(data, TUNNEL_MESSAGE, "TunnelMessage")


def parse_program_flow_notification(data: bytes) -> bool:
    """Returns True if the program stopped."""
    return len(data) >= 2 and data[1] == PROGRAM_ACTION_STOP


# Device message layouts from messages.rst (including the leading id byte)
DEVICE_MESSAGE_FORMATS = {
    0x00: ("battery", "<BB"),
    0x01: ("imu", "<BBBhhhhhhhhh"),
    0x02: ("matrix", "<B25B"),
    0x0A: ("motor", "<BBBhhbi"),
    0x0B: ("force", "<BBBB"),
    0x0C: ("color", "<BBbHHH"),
    0x0D: ("distance", "<BBh"),
    0x0E: ("color_matrix", "<BB9B"),
}
PORT_NAMES = "ABCDEF"


@dataclass
class DeviceState:
    battery: int | None = None
    imu: dict | None = None
    motors: dict = field(default_factory=dict)


def parse_device_notification(data: bytes) -> DeviceState:
    payload = _sized_payload(data, DEVICE_NOTIFICATION, "DeviceNotification")
    state = DeviceState()
    while payload:
        kind = payload[0]
        if kind not in DEVICE_MESSAGE_FORMATS:
            break  # unknown layout: stop rather than mis-parse
        name, fmt = DEVICE_MESSAGE_FORMATS[kind]
        n = struct.calcsize(fmt)
        if len(payload) < n:
            break
        values = struct.unpack(fmt, payload[:n])
        payload = payload[n:]
        if name == "battery":
            state.battery = values[1]
        elif name == "imu":
            state.imu = {"yaw": values[3], "pitch": values[4], "roll": values[5]}
        elif name == "motor" and values[1] < 6:
            state.motors[PORT_NAMES[values[1]]] = {
                "type": values[2], "abs_pos": values[3], "power": values[4],
                "speed": values[5], "position": values[6]}
    return state
