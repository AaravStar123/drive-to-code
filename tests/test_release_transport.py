# Python 3.11+; tests/test_release_transport.py; offline transport generation regressions.
import asyncio
import struct
import sys
from types import SimpleNamespace
from typing import ClassVar

import pytest

from app import lego_protocol as L
from app.robot_connection import BleTransport, HubConnection, HubError, RealRobot
from tests.fake_hub import FakeHubTransport


@pytest.fixture
def stub_bleak(monkeypatch):
    class StubBleakClient:
        clients: ClassVar[list] = []
        connect_hook = None
        notify_hook = None
        disconnect_hook = None
        missing_rx = False

        def __init__(self, address, disconnected_callback, timeout):
            self.disconnected_callback = disconnected_callback
            self.is_connected = False
            self.disconnect_calls = 0
            self.assembler = L.FrameAssembler()
            self.stop_sent = asyncio.Event()
            self.services = SimpleNamespace(get_characteristic=lambda uuid: (
                None if type(self).missing_rx else SimpleNamespace(max_write_without_response_size=20)))
            self.clients.append(self)

        async def connect(self):
            if type(self).connect_hook:
                await type(self).connect_hook()
            self.is_connected = True

        async def start_notify(self, uuid, callback):
            self.notify = callback
            if type(self).notify_hook:
                await type(self).notify_hook(self)

        def reply(self, payload):
            # Bleak supplies mutable notification buffers; the transport copies them.
            self.notify(None, bytearray(L.pack(payload)))

        async def write_gatt_char(self, uuid, data, response):
            assert uuid == L.RX_CHAR_UUID and response is False and len(data) <= 20
            for message in self.assembler.feed(data):
                if message[0] == L.INFO_REQUEST:
                    self.reply(struct.pack('<BBBHBBHHHHH', 1, 1, 0, 0, 1, 8, 149,
                                           509, 2048, 64, 0))
                elif message[0] == L.GET_HUB_NAME_REQUEST:
                    self.reply(bytes([L.GET_HUB_NAME_RESPONSE]) + b'Offline\x00')
                elif message[0] == L.PROGRAM_FLOW_REQUEST:
                    assert message[1] == L.PROGRAM_ACTION_STOP
                    self.stop_sent.set()  # Only the test can acknowledge STOP.
                else:
                    raise AssertionError(f'unexpected command {message.hex()}')

        async def disconnect(self):
            self.disconnect_calls += 1
            if type(self).disconnect_hook:
                await type(self).disconnect_hook(self)
            self.is_connected = False
            self.disconnected_callback(self)

    monkeypatch.setitem(sys.modules, 'bleak', SimpleNamespace(BleakClient=StubBleakClient))
    return StubBleakClient


@pytest.mark.parametrize('stale_event', ['ack', 'disconnect'])
async def test_old_bleak_callbacks_cannot_affect_reopened_stop(stub_bleak, stale_event):
    hub = HubConnection(BleTransport('offline-only'))
    disconnected, tunnel = [], []
    hub.on_disconnect = lambda: disconnected.append(True)
    hub.on_tunnel = tunnel.append
    pending = None
    try:
        async with asyncio.timeout(3):
            await hub.connect(battery_interval_ms=0)
            old = stub_bleak.clients[-1]
            await hub.close()
            await hub.connect(battery_interval_ms=0)
            current = stub_bleak.clients[-1]
            assert current is not old and hub.t.packet_size == 20

            pending = asyncio.create_task(hub.stop_program(19))
            await current.stop_sent.wait()
            if stale_event == 'ack':
                old.reply(bytes([L.PROGRAM_FLOW_RESPONSE, 0]))
            else:
                old.disconnected_callback(old)
            old.reply(L.tunnel_message(b'stale receiver'))
            await asyncio.sleep(0)  # Dispatch queued transport callbacks.
            assert hub._active and not disconnected and not tunnel
            assert not pending.done()
            assert not hub._waiters[L.PROGRAM_FLOW_RESPONSE][0].done()

            current.reply(L.tunnel_message(b'current receiver'))
            current.reply(bytes([L.PROGRAM_FLOW_RESPONSE, 0]))
            assert await pending is True
            assert tunnel == [b'current receiver'] and not hub._waiters

            current.stop_sent.clear()
            pending = asyncio.create_task(hub.stop_program(19))
            await current.stop_sent.wait()
            current.disconnected_callback(current)
            with pytest.raises(HubError, match='disconnected'):
                await pending
            assert disconnected == [True] and not hub._active and not hub._waiters
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await asyncio.wait_for(hub.close(), 1)


async def test_old_bleak_callbacks_are_ignored_while_reopening(stub_bleak):
    hub = HubConnection(BleTransport('offline-only'))
    disconnected, tunnel = [], []
    hub.on_disconnect = lambda: disconnected.append(True)
    hub.on_tunnel = tunnel.append
    try:
        async with asyncio.timeout(3):
            await hub.connect(battery_interval_ms=0)
            old = stub_bleak.clients[-1]
            await hub.close()

            async def late_callbacks():
                old.reply(L.tunnel_message(b'stale receiver'))
                old.disconnected_callback(old)
                await asyncio.sleep(0)
                assert hub._active and not disconnected and not tunnel

            stub_bleak.connect_hook = late_callbacks
            await hub.connect(battery_interval_ms=0)
            assert hub.hub_name == 'Offline' and hub.t.connected and not hub._waiters
    finally:
        await asyncio.wait_for(hub.close(), 1)


@pytest.mark.parametrize('failure', ['missing_rx', 'notify', 'cancel'])
async def test_failed_ble_setup_disconnects_and_invalidates(stub_bleak, failure):
    hub = HubConnection(BleTransport('offline-only'))
    entered = asyncio.Event()

    async def failed_notify(client):
        assert client.is_connected
        entered.set()
        if failure == 'cancel':
            await asyncio.Event().wait()
        raise HubError('notification setup failed')

    stub_bleak.missing_rx = failure == 'missing_rx'
    stub_bleak.notify_hook = failed_notify
    pending = asyncio.create_task(hub.connect(battery_interval_ms=0))
    try:
        async with asyncio.timeout(3):
            if failure == 'cancel':
                await entered.wait()
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                message = 'characteristic was not found' if failure == 'missing_rx' else 'notification setup failed'
                with pytest.raises(HubError, match=message):
                    await pending
            failed = stub_bleak.clients[-1]
            assert failed.disconnect_calls == 1 and not failed.is_connected
            assert not hub.t.connected and not hub._active and not hub._waiters

            stub_bleak.missing_rx, stub_bleak.notify_hook = False, None
            await hub.connect(battery_interval_ms=0)
            failed.disconnected_callback(failed)
            await asyncio.sleep(0)
            assert hub._active and hub.t.connected and hub.hub_name == 'Offline'
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await asyncio.wait_for(hub.close(), 1)


@pytest.mark.parametrize('cleanup_failure', ['error', 'timeout'])
async def test_ble_setup_cleanup_is_bounded_and_preserves_error(stub_bleak, cleanup_failure):
    hub = HubConnection(BleTransport('offline-only'))
    cleanup_cancelled = asyncio.Event()

    async def failed_notify(client):
        raise HubError('notification setup failed')

    async def failed_disconnect(client):
        if cleanup_failure == 'error':
            raise OSError('cleanup failed')
        try:
            await asyncio.Event().wait()
        finally:
            cleanup_cancelled.set()

    stub_bleak.notify_hook = failed_notify
    stub_bleak.disconnect_hook = failed_disconnect
    async with asyncio.timeout(4):
        with pytest.raises(HubError, match='notification setup failed'):
            await hub.connect(battery_interval_ms=0)
    assert stub_bleak.clients[-1].disconnect_calls == 1
    assert hub.t.client is None and not hub._active and not hub._waiters
    assert cleanup_cancelled.is_set() == (cleanup_failure == 'timeout')


async def test_failed_old_ble_setup_cleanup_preserves_replacement(stub_bleak):
    hub = HubConnection(BleTransport('offline-only'))
    cleanup_entered, cleanup_release = asyncio.Event(), asyncio.Event()

    async def failed_notify(client):
        if client is stub_bleak.clients[0]:
            raise HubError('old notification setup failed')

    async def delayed_disconnect(client):
        if client is stub_bleak.clients[0]:
            cleanup_entered.set()
            await cleanup_release.wait()

    stub_bleak.notify_hook = failed_notify
    stub_bleak.disconnect_hook = delayed_disconnect
    pending = asyncio.create_task(hub.connect(battery_interval_ms=0))
    try:
        async with asyncio.timeout(3):
            await cleanup_entered.wait()
            await hub.connect(battery_interval_ms=0)
            current = hub.t.client
            cleanup_release.set()
            with pytest.raises(HubError, match='old notification setup failed'):
                await pending
            assert hub.t.client is current and hub.t.connected and hub._active
            assert current.disconnect_calls == 0 and not hub._waiters
    finally:
        cleanup_release.set()
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await asyncio.wait_for(hub.close(), 1)


class ObservedLock(asyncio.Lock):
    def __init__(self):
        super().__init__()
        self.queued = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.queued.set()
        return await super().acquire()


@pytest.mark.parametrize('barrier', ['response', 'write'])
@pytest.mark.parametrize('operation', ['run', 'connect', 'restart'])
async def test_invalidated_start_never_crosses_serialized_send(settings, barrier, operation):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    flow_messages = []
    original_handle = fake._handle

    def capture(message):
        if message[0] == L.PROGRAM_FLOW_REQUEST:
            flow_messages.append(message)
        original_handle(message)

    fake._handle = capture
    lock = ObservedLock()
    pending = stopping = None
    try:
        async with asyncio.timeout(4):
            if operation != 'connect':
                await robot.connect()
            if barrier == 'response':
                robot.hub._response_locks[L.PROGRAM_FLOW_RESPONSE] = lock
            else:
                robot.hub._write_lock = lock
            original_start = robot.hub.start_program

            async def start(slot):
                # Preserve the existing one-argument fake hook, after upload/STOP.
                await lock.acquire()
                return await original_start(slot)

            robot.hub.start_program = start
            slot = 18 if operation == 'run' else 19
            if operation == 'run':
                pending = asyncio.create_task(robot.run_program(b'pass\n', slot))
            elif operation == 'connect':
                pending = asyncio.create_task(robot.connect())
            else:
                pending = asyncio.create_task(robot.restart_receiver())
            await lock.queued.wait()  # START is now inside request/send, waiting on the lock.
            count_before_stop = len(flow_messages)
            robot.invalidate_pending_program()
            stopping = asyncio.create_task(robot.stop_program(slot))
            await asyncio.sleep(0)
            lock.release()
            with pytest.raises(HubError, match='cancelled by stop or disconnect'):
                await pending
            assert await stopping is True
            after_stop = flow_messages[count_before_stop:]
            assert after_stop and all(message[1] == L.PROGRAM_ACTION_STOP for message in after_stop)
            assert L.program_flow_request(True, slot) in after_stop
            assert not robot.hub._waiters and L.PROGRAM_FLOW_RESPONSE not in robot.hub._poisoned
            assert robot.hub._start_guard.get() is None
    finally:
        if lock.locked():
            lock.release()
        tasks = [task for task in (pending, stopping) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.wait_for(robot.close(), 1)
