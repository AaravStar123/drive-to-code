# Python 3.14; audit/repro_connection.py; offline connection fault reproductions.
"""Assert the existing faulty behavior documented as C01-C11.

Run: PYTHONDONTWRITEBYTECODE=1 .venv/bin/python audit/repro_connection.py

REPRODUCED means a bug assertion passed, not that the application is correct.
Fixing a finding should make its reproduction fail until its expectations change.
Only FakeHubTransport, simulated programs, and in-memory stubs are used. Each
case has a fresh event loop, a deadline, task cleanup, and simulated-thread cleanup.
"""
from __future__ import annotations

import asyncio
import copy
import struct
import sys
import time
import traceback
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import lego_protocol as L
from app.robot_connection import (
    HubError,
    RealRobot,
    ReceiverClient,
    SerialTransport,
)
from app.settings import DEFAULTS, Settings
from tests.fake_hub import FakeHubTransport


def fresh_settings():
    """Use application defaults without reading or writing config.json."""
    settings = object.__new__(Settings)
    settings.data = copy.deepcopy(DEFAULTS)
    return settings


async def until(predicate, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


async def cancel_tasks(tasks):
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2.0)


class FakeRig:
    """Own fake execution resources even when a bug assertion fails."""

    def __init__(self, settings=None):
        self.fake = FakeHubTransport(asyncio.get_running_loop())
        self.robot = RealRobot(settings or fresh_settings(), self.fake)
        self.hub = self.robot.hub
        self.tasks = []
        self.receivers = [self.robot]
        self.executions = []
        self.originals = {
            name: getattr(self.fake, name)
            for name in ("write", "_handle", "_reply", "_start_program")
        }

        def track_program(source):
            self.originals["_start_program"](source)
            self.executions.append(self.fake.running)

        self.fake._start_program = track_program

    async def __aenter__(self):
        return self

    def task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    async def __aexit__(self, exc_type, exc, tb):
        try:
            await cancel_tasks(self.tasks)
        finally:
            # Restore injected faults before exercising the normal close path.
            for name, original in self.originals.items():
                setattr(self.fake, name, original)
            try:
                await asyncio.wait_for(self.robot.close(), 3.0)
            finally:
                for execution in self.executions:
                    execution["clock"].stopped = True
                for execution in self.executions:
                    execution["thread"].join(timeout=1.0)
                for waiters in self.hub._waiters.values():
                    for future in waiters:
                        future.cancel()
                self.hub._waiters.clear()
                for client in self.receivers:
                    for future in client._acks.values():
                        future.cancel()
                    client._acks.clear()
                # Fake replies and HubConnection each schedule an event-loop hop.
                for _ in range(3):
                    await asyncio.sleep(0)
                assert all(not e["thread"].is_alive() for e in self.executions), (
                    "cleanup left a simulated program thread alive"
                )


async def repro_c01_stop_during_upload():
    async with FakeRig() as rig:
        await rig.robot.connect()
        upload_waiting = asyncio.Event()
        held = []

        def hold_chunk_ack(payload):
            if payload[0] == L.TRANSFER_CHUNK_RESPONSE:
                held.append(payload)
                upload_waiting.set()
            else:
                rig.originals["_reply"](payload)

        rig.fake._reply = hold_chunk_ack
        execution = rig.task(rig.robot.run_program(
            b"import time\ntime.sleep_ms(5000)\n", 18))
        await asyncio.wait_for(upload_waiting.wait(), 2.0)
        assert len(held) == 1
        await asyncio.wait_for(rig.robot.stop_program(18), 2.0)
        assert rig.fake.running is None, "STOP must finish before upload resumes"
        rig.fake._reply = rig.originals["_reply"]
        for payload in held:
            rig.fake._reply(payload)
        await asyncio.wait_for(execution, 2.0)
        assert rig.fake.running is not None
        assert rig.fake.running["thread"].is_alive()
        return "program started after acknowledged STOP during upload"


async def repro_c02_restart_without_configuration():
    settings = fresh_settings()
    settings.cal["MAX_DRIVE_PCT"] = 10
    settings.section("hub")["watchdog_ms"] = 150
    async with FakeRig(settings) as rig:
        await rig.robot.connect()
        await rig.robot.drive(300, 300, 800)
        await until(lambda: rig.robot.telemetry and rig.robot.telemetry.left_dps == 110)
        await rig.robot.stop(wait=True)
        dropped = []

        def drop_config(message):
            if message[0] == L.TUNNEL_MESSAGE:
                text = L.parse_tunnel(message)
                if text.startswith(b"C "):
                    dropped.append(text)
                    return
            rig.originals["_handle"](message)

        rig.fake._handle = drop_config
        result = await asyncio.wait_for(rig.robot.restart_receiver(), 4.0)
        assert result is None and rig.robot.ready.is_set() and len(dropped) == 1
        await rig.robot.drive(300, 300, 800)
        await until(lambda: rig.robot.telemetry.left_dps == 300)
        assert rig.robot.telemetry.left_dps > settings.pct_to_dps(10)
        return "restart returned success; requested cap=110 dps, actual=300 dps"


async def repro_c03_rejected_stop():
    async with FakeRig() as rig:
        await rig.robot.connect()
        await rig.robot.drive(300, 300, 800)
        await until(lambda: rig.robot.telemetry and rig.robot.telemetry.left_dps == 300)
        rejected = []

        def refuse_stop(message):
            if (message[0] == L.PROGRAM_FLOW_REQUEST
                    and message[1] == L.PROGRAM_ACTION_STOP):
                rejected.append(message)
                rig.fake._reply(bytes([L.PROGRAM_FLOW_RESPONSE, 1]))
            else:
                rig.originals["_handle"](message)

        rig.fake._handle = refuse_stop
        result = await asyncio.wait_for(rig.robot.stop_program(19), 2.0)
        assert result is None and len(rejected) == 1
        assert rig.fake.running is not None
        assert rig.fake.running["physics"].target == [300.0, 300.0]
        return "negative STOP status ignored; simulated motor targets remain 300/300"


async def repro_c04_concurrent_uploads():
    async with FakeRig() as rig:
        await rig.hub.connect(0)
        uploads = [rig.task(rig.hub.upload(b"A" * 128, 1)),
                   rig.task(rig.hub.upload(b"B" * 128, 2))]
        results = await asyncio.wait_for(
            asyncio.gather(*uploads, return_exceptions=True), 3.0)
        assert results[0] is None
        assert isinstance(results[1], HubError)
        assert "chunk at byte 0" in str(results[1])
        assert rig.fake.slots == {} and rig.fake.upload["slot"] == 2
        return "upload A returned success, B rejected byte 0, neither slot committed"


class BrokenReceiver(ReceiverClient):
    async def _send_text(self, text):
        raise HubError("injected write failure")


class SilentReceiver(ReceiverClient):
    async def _send_text(self, text):
        pass


async def repro_c05_stale_waiters():
    async with FakeRig() as rig:
        await rig.hub.connect(0)
        rig.fake._handle = lambda message: None
        payload = L.program_flow_request(True, 19)
        try:
            await rig.hub.request(payload, L.PROGRAM_FLOW_RESPONSE, .02)
        except HubError:
            pass
        else:
            raise AssertionError("dropped reply did not time out")
        stale = rig.hub._waiters[L.PROGRAM_FLOW_RESPONSE]
        assert len(stale) == 1 and stale[0].cancelled()

        replies = []

        def observe_reply(message):
            replies.append(message)
            rig.originals["_reply"](message)

        rig.fake._handle = rig.originals["_handle"]
        rig.fake._reply = observe_reply
        try:
            await rig.hub.request(payload, L.PROGRAM_FLOW_RESPONSE, .05)
        except HubError:
            pass
        else:
            raise AssertionError("the valid second response was not discarded")
        assert bytes([L.PROGRAM_FLOW_RESPONSE, 0]) in replies
        assert len(stale) == 1 and stale[0].cancelled()

        # Cancellation and send failure independently retain official waiters.
        rig.fake._handle = lambda message: None
        pending = rig.task(rig.hub.request(L.clear_slot_request(3), L.CLEAR_SLOT_RESPONSE))
        await until(lambda: bool(rig.hub._waiters.get(L.CLEAR_SLOT_RESPONSE)))
        await cancel_tasks([pending])
        assert rig.hub._waiters[L.CLEAR_SLOT_RESPONSE][0].cancelled()

        async def broken_write(packet):
            raise HubError("injected transport write failure")

        rig.fake.write = broken_write
        try:
            await rig.hub.request(L.get_hub_name_request(), L.GET_HUB_NAME_RESPONSE)
        except HubError as error:
            assert "injected" in str(error)
        else:
            raise AssertionError("injected write failure did not propagate")
        assert len(rig.hub._waiters[L.GET_HUB_NAME_RESPONSE]) == 1
        assert not rig.hub._waiters[L.GET_HUB_NAME_RESPONSE][0].done()

        broken = BrokenReceiver()
        silent = SilentReceiver()
        rig.receivers.extend([broken, silent])
        try:
            await broken.configure(100, 150, 20)
        except HubError:
            pass
        else:
            raise AssertionError("injected receiver send failure did not propagate")
        assert (1, "C") in broken._acks and not broken._acks[(1, "C")].done()
        pending_ack = rig.task(silent.configure(100, 150, 20))
        await until(lambda: (1, "C") in silent._acks)
        await cancel_tasks([pending_ack])
        assert silent._acks[(1, "C")].cancelled()
        return "valid reply lost after timeout; official/receiver cancel and send leaks confirmed"


async def repro_c06_unbounded_send():
    async with FakeRig() as rig:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def stalled_write(packet):
            entered.set()
            await release.wait()

        rig.fake.write = stalled_write
        pending = rig.task(rig.hub.request(L.info_request(), L.INFO_RESPONSE, .01))
        await asyncio.wait_for(entered.wait(), 1.0)
        await asyncio.sleep(.05)
        assert not pending.done() and rig.hub._write_lock.locked()

        class StalledReceiver(ReceiverClient):
            async def _send_text(self, text):
                await release.wait()

        client = StalledReceiver()
        rig.receivers.append(client)
        ack = rig.task(client._send_wait("C 1 100 150 20\n", 1, "C", .01))
        await until(lambda: bool(client._acks))
        await asyncio.sleep(.05)
        assert not ack.done()
        return "both official and receiver requests exceed 5x timeout inside send"


async def repro_c07_disconnect_state():
    async with FakeRig() as rig:
        await rig.fake.open()
        rig.hub.loop = asyncio.get_running_loop()
        rig.robot.connected = True
        rig.robot.ready.set()
        rig.robot.feed(b"T 1 0 0 0 0 0 0 0\npartial")
        telemetry = rig.robot.telemetry
        rig.hub._handle(L.pack(bytes([L.PROGRAM_FLOW_NOTIFICATION, L.PROGRAM_ACTION_STOP])))
        assert rig.robot.ready.is_set(), "program-stop notification cleared READY"
        fragment = L.pack(L.tunnel_message(b"unfinished"))[:-1]
        rig.hub._handle(fragment)
        assert rig.hub.assembler.low
        rig.fake._handle = lambda message: None
        pending = rig.task(rig.hub.request(L.info_request(), L.INFO_RESPONSE, 10))
        ack = rig.task(rig.robot.configure(100, 150, 20))
        await until(lambda: bool(rig.hub._waiters.get(L.INFO_RESPONSE)) and bool(rig.robot._acks))
        rig.fake.connected = False
        rig.fake.on_disconnect()
        await until(lambda: not rig.robot.connected)
        assert rig.robot.ready.is_set() and not pending.done() and not ack.done()
        assert rig.robot.telemetry is telemetry
        assert rig.robot.lines.buf == "partial" and rig.hub.assembler.low
        await asyncio.wait_for(rig.robot.close(), 2.0)
        assert rig.robot.ready.is_set() and not pending.done() and not ack.done()
        assert rig.robot.lines.buf == "partial" and rig.hub.assembler.low
        return "disconnect/close retain READY, pending requests, telemetry and partial buffers"


async def repro_c08_callback_batch_loss():
    async with FakeRig() as rig:
        response = L.pack(bytes([L.PROGRAM_FLOW_RESPONSE, 0]))
        future = asyncio.get_running_loop().create_future()
        rig.hub._waiters[L.PROGRAM_FLOW_RESPONSE] = [future]
        try:
            rig.hub._handle(L.pack(bytes([L.TUNNEL_MESSAGE])) + response)
        except struct.error:
            pass
        else:
            raise AssertionError("short tunnel frame did not raise")
        assert not future.done() and not rig.hub.assembler.low

        def throwing_console(text):
            raise RuntimeError("injected observer failure")

        rig.hub.on_console = throwing_console
        try:
            rig.hub._handle(L.pack(bytes([L.CONSOLE_NOTIFICATION]) + b"hello\x00") + response)
        except RuntimeError as error:
            assert "injected observer failure" in str(error)
        else:
            raise AssertionError("observer failure did not escape dispatch")
        assert not future.done() and not rig.hub.assembler.low
        return "malformed tunnel and throwing observer each discard a valid trailing response"


async def repro_c09_telemetry_freshness():
    client = ReceiverClient()
    client.feed(b"T 1 0 0 0 0 0 0 0\n")
    telemetry = client.telemetry
    assert telemetry is not None
    for line in (b"not a protocol message\n", b"READY 1 500 440\n",
                 b"A 99 C\n", b"E example error\n"):
        client.last_rx = time.monotonic() - 99
        assert client.telemetry_age() >= 99
        before = time.monotonic()
        client.feed(line)
        assert client.last_rx >= before
        assert client.telemetry_age() < 1
        assert client.telemetry is telemetry
    return "garbage, READY, ACK and error lines each refresh unchanged telemetry"


async def repro_c10_blocking_serial():
    events = []

    class MemorySerial:
        is_open = True

        def write(self, packet):
            events.append("write enter")
            time.sleep(.08)
            events.append("write exit")
            return len(packet)

        def close(self):
            self.is_open = False

    transport = SerialTransport("offline-stub-only")
    transport.ser = MemorySerial()
    loop = asyncio.get_running_loop()
    fired = loop.create_future()
    start = time.monotonic()

    def timer():
        events.append("timer")
        fired.set_result(time.monotonic() - start)

    handle = loop.call_later(.01, timer)
    try:
        await transport.write(b"abcdef")
        assert not fired.done(), "timer could run during the serial write"
        elapsed = await asyncio.wait_for(fired, 1.0)
        assert elapsed >= .07
        assert events == ["write enter", "write exit", "timer"]
        return f"10 ms event-loop timer blocked by serial write for {elapsed * 1000:.1f} ms"
    finally:
        handle.cancel()
        await asyncio.wait_for(transport.close(), 1.0)


async def repro_c11_fake_lifecycle():
    async with FakeRig() as rig:
        stopped = []
        disconnected = []
        rig.hub.on_program_stopped = lambda: stopped.append(True)
        rig.hub.on_disconnect = lambda: disconnected.append(True)
        await rig.hub.connect(0)
        await rig.hub.upload(b"pass\n", 18)
        await rig.hub.start_program(18)
        execution = rig.fake.running
        await until(lambda: not execution["thread"].is_alive())
        await asyncio.sleep(0)
        assert rig.fake.running is execution and stopped == []
        try:
            await rig.hub.upload(b"pass\n", 17)
        except HubError as error:
            assert "hub refused the upload" in str(error)
        else:
            raise AssertionError("fake no longer rejects upload after normal exit")
        await rig.fake.close()
        assert not rig.fake.connected
        response = await rig.hub.request(L.info_request(), L.INFO_RESPONSE, .2)
        assert response[0] == L.INFO_RESPONSE and disconnected == []
        return "dead program retained/rejects upload; closed fake still answers requests"


CASES = [
    ("C01", repro_c01_stop_during_upload),
    ("C02", repro_c02_restart_without_configuration),
    ("C03", repro_c03_rejected_stop),
    ("C04", repro_c04_concurrent_uploads),
    ("C05", repro_c05_stale_waiters),
    ("C06", repro_c06_unbounded_send),
    ("C07", repro_c07_disconnect_state),
    ("C08", repro_c08_callback_batch_loss),
    ("C09", repro_c09_telemetry_freshness),
    ("C10", repro_c10_blocking_serial),
    ("C11", repro_c11_fake_lifecycle),
]


async def run_case(check):
    loop = asyncio.get_running_loop()
    callback_errors = []
    loop.set_exception_handler(lambda _loop, context: callback_errors.append(context))
    try:
        result = await asyncio.wait_for(check(), 12.0)
        for _ in range(3):
            await asyncio.sleep(0)
        assert not callback_errors, f"unexpected event-loop callback errors: {callback_errors!r}"
        return result
    finally:
        remaining = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        await cancel_tasks(remaining)


def main():
    if not __debug__:
        raise SystemExit("Run without -O: bug assertions must remain enabled.")
    failures = []
    for finding, check in CASES:
        try:
            observation = asyncio.run(run_case(check))
        except Exception:  # noqa: BLE001 - isolate failures so every finding is exercised.
            failures.append(finding)
            print(f"FAILED {finding}: expected faulty behavior was not confirmed", flush=True)
            traceback.print_exc()
        else:
            print(f"REPRODUCED {finding}: {observation}", flush=True)
    print(f"\n{len(CASES) - len(failures)}/{len(CASES)} findings reproduced; "
          f"{len(failures)} failures. No physical hardware used.", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
