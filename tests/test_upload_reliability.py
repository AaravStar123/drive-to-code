"""Upload deadlines, compact receiver semantics and byte-identical file transfer."""
import ast
import asyncio
import io
import tokenize

import pytest

from app import lego_protocol as L
from app import robot_connection as rc
from tests.test_connection_startup import RestrictedUploadHub


@pytest.mark.parametrize("remap", [False, True])
def test_receiver_compaction_preserves_program_and_reduces_transfer_size(settings, remap):
    if remap:
        settings.validated_update({"hub": {"left_port": "A", "right_port": "B", "left_inverted": True},
                                   "attachments": {"att1_port": "E", "att2_port": "F", "att1_inverted": False}})
    raw = rc.receiver_source(settings, compact=False)
    compact = rc.receiver_source(settings)
    assert ast.dump(ast.parse(compact)) == ast.dump(ast.parse(raw))
    assert len(compact) < 38000 and len(compact) < len(raw) * .8
    compile(compact, "receiver.py", "exec")


def test_compaction_preserves_multiline_strings_comments_inside_strings_and_continuations():
    source = '''# discard this comment
def example():
    text = """first # string content

    indented string content
"""
    result = (1 +  # inline comment
              2)
    if result:
        return text + "# literal", result
'''
    compact = rc.compact_receiver_source(source)
    strings = lambda value: [t.string for t in tokenize.generate_tokens(io.StringIO(value).readline)
                             if t.type == tokenize.STRING]
    assert strings(compact) == strings(source)
    assert ast.dump(ast.parse(compact)) == ast.dump(ast.parse(source))
    assert rc.compact_receiver_source(compact) == compact


async def test_upload_response_budget_starts_after_frame_transmission():
    class SlowTransport:
        packet_size = 20

        async def write(self, data):
            await asyncio.sleep(.08)
            asyncio.get_running_loop().call_later(.08, hub._handle, L.pack(bytes([L.TRANSFER_CHUNK_RESPONSE, 0])))

    hub = rc.HubConnection(SlowTransport())
    reply = await hub.request(L.transfer_chunk_request(0, b"x"), L.TRANSFER_CHUNK_RESPONSE,
                              timeout=.12, response_timeout=.2)
    assert reply == bytes([L.TRANSFER_CHUNK_RESPONSE, 0])
    assert not hub._waiters and not hub._poisoned


async def test_long_ack_budget_does_not_make_stalled_write_unbounded():
    class StalledTransport:
        packet_size = 20

        async def write(self, data):
            await asyncio.Event().wait()

    hub = rc.HubConnection(StalledTransport())
    with pytest.raises(rc.HubError, match="transmitting the frame"):
        await asyncio.wait_for(hub.request(L.info_request(), L.INFO_RESPONSE,
                                          timeout=.02, response_timeout=30), .5)
    assert not hub._active and not hub._waiters


class DelayedFinalAckHub(RestrictedUploadHub):
    def __init__(self, loop, source):
        super().__init__(loop, 448, 16000)
        self.source = source
        self.final_seen = asyncio.Event()
        self.held_ack = None

    def _reply(self, payload):
        if payload[0] == L.TRANSFER_CHUNK_RESPONSE and self.upload["data"] == self.source:
            self.held_ack = payload
            self.final_seen.set()
        else:
            super()._reply(payload)

    def release(self):
        super()._reply(self.held_ack)


async def test_upload_waits_for_final_ack_and_keeps_custom_source_unchanged():
    source = b"# preserve user comments\nprint('exact bytes')\n" * 20 + b"# end"
    fake = DelayedFinalAckHub(asyncio.get_running_loop(), source)
    hub = rc.HubConnection(fake)
    progress = []
    await hub.connect()
    task = asyncio.create_task(hub.upload(source, 19, progress.append))
    try:
        await asyncio.wait_for(fake.final_seen.wait(), 2)
        assert not task.done() and all(value < 1 for value in progress)
        assert fake.slots[19] == source
        transfers = [m for m in fake.messages if m[0] == L.TRANSFER_CHUNK_REQUEST]
        assert all(len(m) - 7 <= rc.UPLOAD_CHUNK_BYTES for m in transfers)
        assert b"".join(m[7:] for m in transfers) == source
        fake.release()
        await asyncio.wait_for(task, 1)
        assert progress[-1] == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await hub.close()


async def test_missing_final_ack_reports_exact_offset_without_retransmitting(monkeypatch):
    monkeypatch.setattr(rc, "UPLOAD_FINAL_ACK_TIMEOUT", .02)
    source = b"x" * (rc.UPLOAD_CHUNK_BYTES + 1)
    fake = DelayedFinalAckHub(asyncio.get_running_loop(), source)
    hub = rc.HubConnection(fake)
    await hub.connect()
    try:
        with pytest.raises(rc.HubError, match=r"chunk 2/2 at byte 128/129 \(final chunk\).*waiting for response 0x11"):
            await hub.upload(source, 19)
        assert fake.log.count(L.TRANSFER_CHUNK_REQUEST) == 2
        assert hub._poisoned[L.TRANSFER_CHUNK_RESPONSE] == 1
        assert not hub._waiters
    finally:
        await hub.close()
