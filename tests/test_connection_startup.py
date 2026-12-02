# Python 3.11+; tests/test_connection_startup.py; offline HubOS startup responses.
import asyncio
import struct

import pytest

from app import lego_protocol as L
from app.robot_connection import HubConnection, HubError, ProgramStopRejected, RealRobot, receiver_source
from tests.fake_hub import FakeHubTransport


class IdleStopNackHub(FakeHubTransport):
    """Unlike the old fake, an idle hub does not acknowledge every STOP."""

    def _handle(self, message):
        if (message[0] == L.PROGRAM_FLOW_REQUEST and message[1] == L.PROGRAM_ACTION_STOP
                and self.running is None):
            self.log.append(message[0])
            self._reply(bytes([L.PROGRAM_FLOW_RESPONSE, 1]))
            return
        super()._handle(message)


async def test_idle_stop_nack_does_not_abort_receiver_installation(settings):
    fake = IdleStopNackHub(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    progress = []
    try:
        await robot.connect(progress.append)
        assert fake.slots[19] == receiver_source(settings)
        assert robot.receiver_active and robot.telemetry is not None
        assert not robot.ready_error
        assert robot.telemetry.left_dps == robot.telemetry.right_dps == 0
        assert any("Preparatory STOP" in message for message in progress)
    finally:
        await robot.close()


async def test_explicit_stop_nack_still_fails_after_connection(settings):
    fake = IdleStopNackHub(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    await robot.connect()
    fake._stop_program()
    try:
        with pytest.raises(ProgramStopRejected):
            await robot.hub.stop_program(19)
    finally:
        robot.connected = False
        await robot.close()


async def test_empty_slot_clear_nack_requires_successful_upload_and_handshake(settings):
    fake = IdleStopNackHub(asyncio.get_running_loop())
    original = fake._handle

    def empty_clear(message):
        if message[0] == L.CLEAR_SLOT_REQUEST and message[1] not in fake.slots:
            fake._reply(bytes([L.CLEAR_SLOT_RESPONSE, 1]))
        else:
            original(message)

    fake._handle = empty_clear
    robot = RealRobot(settings, fake)
    try:
        await robot.connect()
        assert fake.slots[19] == receiver_source(settings)
        assert robot.receiver_active and robot.telemetry is not None
        assert robot.telemetry.left_dps == robot.telemetry.right_dps == 0
    finally:
        await robot.close()


@pytest.mark.parametrize("reply", [bytes([L.PROGRAM_FLOW_RESPONSE]), bytes([L.PROGRAM_FLOW_RESPONSE, 7])])
async def test_malformed_preparatory_stop_is_not_treated_as_idle(settings, reply):
    fake = FakeHubTransport(asyncio.get_running_loop())
    original = fake._handle

    def bad_stop(message):
        if message[0] == L.PROGRAM_FLOW_REQUEST and message[1] == L.PROGRAM_ACTION_STOP:
            fake._reply(reply)
        else:
            original(message)

    fake._handle = bad_stop
    robot = RealRobot(settings, fake)
    with pytest.raises(HubError, match="invalid program STOP"):
        await robot.connect()
    assert L.START_FILE_UPLOAD_REQUEST not in fake.log
    assert not robot.connected and not robot.receiver_active


async def test_upload_refusal_after_idle_stop_still_fails_connection(settings):
    fake = IdleStopNackHub(asyncio.get_running_loop())
    original = fake._handle

    def refused_upload(message):
        if message[0] == L.START_FILE_UPLOAD_REQUEST:
            fake._reply(bytes([L.START_FILE_UPLOAD_RESPONSE, 1]))
        else:
            original(message)

    fake._handle = refused_upload
    robot = RealRobot(settings, fake)
    with pytest.raises(HubError, match="refused the upload"):
        await robot.connect()
    assert fake.running is None and not robot.connected and not robot.receiver_active


async def test_name_guard_identifies_target_before_program_changes(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    robot.expected_hub_name = "AURA"
    with pytest.raises(HubError, match="no program was changed"):
        await robot.connect()
    assert L.PROGRAM_FLOW_REQUEST not in fake.log
    assert L.CLEAR_SLOT_REQUEST not in fake.log and not fake.slots


class RestrictedUploadHub(FakeHubTransport):
    def __init__(self, loop, maximum_chunk, maximum_message):
        super().__init__(loop)
        self.MAX_CHUNK = maximum_chunk
        self.maximum_message = maximum_message
        self.max_write_size = 20
        self.messages = []

    def _handle(self, message):
        self.messages.append(message)
        if message[0] == L.INFO_REQUEST:
            self._reply(struct.pack("<BBBHBBHHHHH", 1, 1, 0, 0, 1, 8, 149,
                                    509, self.maximum_message, self.MAX_CHUNK, 0))
        else:
            assert len(message) <= self.maximum_message
            super()._handle(message)


@pytest.mark.parametrize("chunk,message_size", [(5, 2048), (448, 128)])
async def test_upload_respects_local_packet_message_and_crc_alignment(chunk, message_size):
    fake = RestrictedUploadHub(asyncio.get_running_loop(), chunk, message_size)
    hub = HubConnection(fake)
    await hub.connect()
    source = bytes(range(251)) * 2 + b"end"
    try:
        await hub.upload(source, 19)
        assert fake.slots[19] == source
        assert fake.packet_size == 20
        assert all(len(packet) <= 20 for packet in fake.raw_writes)
        transfers = [message for message in fake.messages if message[0] == L.TRANSFER_CHUNK_REQUEST]
        assert all((len(message) - 7) % 4 == 0 for message in transfers[:-1])
        assert all(len(message) <= message_size for message in transfers)
    finally:
        await hub.close()
