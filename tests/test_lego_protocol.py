"""The official LEGO framing and messages (docs: lego.github.io/spike-prime-docs)."""
import os
import random
import struct

from app import lego_protocol as L


def test_uuids_match_official_docs():
    assert L.SERVICE_UUID == "0000fd02-0000-1000-8000-00805f9b34fb"
    assert L.RX_CHAR_UUID == "0000fd02-0001-1000-8000-00805f9b34fb"
    assert L.TX_CHAR_UUID == "0000fd02-0002-1000-8000-00805f9b34fb"


def test_cobs_roundtrip_random_including_delimiters():
    rnd = random.Random(1)
    for n in [0, 1, 2, 3, 83, 84, 85, 86, 200, 1000]:
        for _ in range(20):
            data = bytes(rnd.choice([0, 1, 2, 3, rnd.randrange(256)]) for _ in range(n))
            framed = L.pack(data)
            assert framed[-1] == 0x02
            # after COBS + XOR 3 the body never contains 0x01, 0x02 (delimiters) or 0x03
            assert not {1, 2, 3} & set(framed[:-1])
            assert L.unpack(framed) == data


def test_frame_assembler_handles_split_and_joined_notifications():
    a, b = L.pack(b"\x01hello\x00"), L.pack(b"\x21world\x02")
    asm = L.FrameAssembler()
    stream = a + b
    got = []
    for i in range(0, len(stream), 3):          # tiny BLE packets
        got += asm.feed(stream[i:i + 3])
    assert got == [b"\x01hello\x00", b"\x21world\x02"]


def test_frame_assembler_high_priority_interrupts_low():
    low, high = L.pack(b"LOWMSG"), L.pack(b"HIGH")
    asm = L.FrameAssembler()
    out = asm.feed(low[:3]) + asm.feed(b"\x01" + high) + asm.feed(low[3:])
    assert out == [b"HIGH", b"LOWMSG"]


def test_message_bytes():
    assert L.info_request() == b"\x00"
    assert L.program_flow_request(False, 19) == bytes([0x1E, 0x00, 19])
    assert L.program_flow_request(True, 3) == bytes([0x1E, 0x01, 3])
    assert L.device_notification_request(250) == bytes([0x28]) + struct.pack("<H", 250)
    assert L.clear_slot_request(5) == bytes([0x46, 5])
    m = L.start_file_upload_request("program.py", 2, 0x12345678)
    assert m == bytes([0x0C]) + b"program.py\x00" + bytes([2]) + struct.pack("<I", 0x12345678)
    t = L.tunnel_message(b"S 1\n")
    assert t == bytes([0x32]) + struct.pack("<H", 4) + b"S 1\n"
    assert L.parse_tunnel(t) == b"S 1\n"


def test_slot_range_checked():
    import pytest
    with pytest.raises(ValueError):
        L.program_flow_request(False, 20)


def test_crc_pads_to_4_bytes():
    from binascii import crc32
    assert L.crc(b"abc") == crc32(b"abc\x00")
    assert L.crc(b"abcd") == crc32(b"abcd")


def test_info_response_parse():
    raw = struct.pack("<BBBHBBHHHHH", 1, 1, 0, 7, 1, 8, 149, 509, 16000, 448, 0)
    info = L.parse_info_response(raw)
    assert info.max_packet_size == 509 and info.max_chunk_size == 448
    assert info.firmware == "1.8.149"


def test_device_notification_parse():
    payload = struct.pack("<BB", 0, 87) + struct.pack("<BBBhhbi", 0x0A, 5, 0x31, -10, 2500, 30, -1234)
    msg = struct.pack("<BH", 0x3C, len(payload)) + payload
    st = L.parse_device_notification(msg)
    assert st.battery == 87
    assert st.motors["F"]["position"] == -1234
