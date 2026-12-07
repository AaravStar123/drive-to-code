"""Robot Link: strict LEGO framing/parsing regressions (BUG_REPORT B008-B012)."""
import random
import struct

import pytest

from app import lego_protocol as L


def test_b008_unterminated_noise_is_bounded_and_next_frame_survives():
    asm = L.FrameAssembler(max_frame=256)
    assert asm.feed(b"\x05" * 100_000) == []
    assert len(asm.low) <= 256 and asm.sync_errors == 1
    # The overlong frame is discarded through its own delimiter, not by
    # truncation that would turn its tail into a new "frame".
    good = L.pack(b"\x1f\x00")
    assert asm.feed(b"\x05\x02" + good) == [b"\x1f\x00"]


def test_b008_high_priority_buffer_is_bounded_too():
    asm = L.FrameAssembler(max_frame=64)
    asm.feed(b"\x01" + b"\x07" * 10_000)
    assert len(asm.high) <= 64
    assert asm.feed(b"\x02" + L.pack(b"OK")) == [b"OK"]


def test_b009_invalid_cobs_wire_bytes_are_a_sync_error():
    asm = L.FrameAssembler()
    assert asm.feed(bytes.fromhex("070efc02")) == []
    assert asm.sync_errors == 1


@pytest.mark.parametrize("body", [
    bytes([0x00 ^ 3]),            # code 0: impossible
    bytes([0x05 ^ 3, 0x41 ^ 3]),  # block claims 2 data bytes, carries 1 ... then ends
    bytes([0xFF ^ 3, 0x41 ^ 3]),  # 0xFF block truncated
    bytes([0x05 ^ 3, 0x00 ^ 3, 0x41 ^ 3]),  # delimiter-domain literal inside a block
])
def test_b009_strict_decoder_rejects_impossible_encodings(body):
    with pytest.raises(L.FrameError):
        L.unpack(body + b"\x02")


def test_strict_decoder_still_roundtrips_every_shape():
    rnd = random.Random(7)
    for n in list(range(0, 260)) + [500, 1000, 4000]:
        data = bytes(rnd.choice([0, 1, 2, 3, 0xFF, rnd.randrange(256)]) for _ in range(n))
        assert L.unpack(L.pack(data)) == data


def test_random_noise_never_raises_and_valid_frames_still_decode():
    rnd = random.Random(3)
    asm = L.FrameAssembler(max_frame=512)
    for _ in range(200):
        asm.feed(bytes(rnd.randrange(256) for _ in range(rnd.randrange(1, 64))))
    # After a delimiter flushes whatever noise is buffered, real frames decode.
    asm.feed(b"\x02")
    msgs = [L.tunnel_message(b"T 1 2 3\n"), bytes([L.PROGRAM_FLOW_RESPONSE, 0])]
    out = asm.feed(b"".join(L.pack(m) for m in msgs))
    assert out == msgs


def test_b010_declared_lengths_must_match_exactly():
    with pytest.raises(ValueError):
        L.parse_tunnel(bytes([0x32, 0xFF, 0xFF, 1, 2]))
    with pytest.raises(ValueError):
        L.parse_tunnel(bytes([0x32, 0x01]))          # short header
    with pytest.raises(ValueError):
        L.parse_tunnel(bytes([0x32, 1, 0, 65, 66]))  # trailing garbage
    with pytest.raises(ValueError):
        L.parse_device_notification(bytes([0x3C, 0xFF, 0x00, 0x00, 50]))
    with pytest.raises(ValueError):
        L.parse_info_response(b"\x01\x01")
    assert L.parse_tunnel(L.tunnel_message(b"")) == b""


def test_b010_short_header_does_not_drop_following_frame():
    """One bad frame in a BLE callback must not discard the next valid frame."""
    from app.robot_connection import HubConnection

    class T:
        packet_size = 20
        on_data = on_disconnect = None

    hub = HubConnection(T())
    got = []
    hub.on_tunnel = got.append
    hub._handle(L.pack(bytes([0x32, 0x01])) + L.pack(L.tunnel_message(b"A 1 S\n")))
    assert got == [b"A 1 S\n"]


def test_b012_nul_in_upload_filename_is_rejected():
    with pytest.raises(ValueError):
        L.start_file_upload_request("prog\x00ram.py", 1, 0)
    with pytest.raises(ValueError):
        L.start_file_upload_request("", 1, 0)
    msg = L.start_file_upload_request("program.py", 2, 0xDEADBEEF)
    name_end = msg.index(b"\x00", 1)
    assert struct.unpack("<BI", msg[name_end + 1:]) == (2, 0xDEADBEEF)


def test_b011_line_buffer_keeps_every_short_line_and_never_invents_one():
    from hub.protocol import LineBuffer
    assert len(LineBuffer().feed(b"A 1 S\n" * 1000)) == 1000
    lb = LineBuffer(limit=20)
    assert lb.feed(b"x" * 30 + b"A 1 S\n") == []
    assert lb.feed(b"A 2 S\n") == ["A 2 S"]
