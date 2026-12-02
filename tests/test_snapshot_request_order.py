# Python 3.11+; tests/test_snapshot_request_order.py; deterministic snapshot races.
import asyncio

import pytest

from app.controller import Controller
from app.robot_connection import ReceiverClient


def frame(sequence, ticks=100):
    return f"T {sequence} {ticks} 0 0 0 0 0 0 0 0\n".encode()


@pytest.mark.parametrize("previous,expected", [(9, 10), (99999, 0)])
async def test_snapshot_ignores_queued_periodic_duplicate_then_accepts_same_tick_reply(settings, previous, expected):
    controller = Controller(settings)
    receiver = ReceiverClient()
    receiver.connected = True
    receiver.seq = previous
    controller.robot = receiver
    receiver.on_telemetry = controller._on_telemetry
    receiver.feed(frame(previous))

    async def respond(command):
        assert command.strip() == f"G {expected}"
        receiver.feed(frame(previous))  # Already queued before G; same millisecond.
        assert all(not waiter.done() for waiter in receiver._telemetry_waiters)
        receiver.feed(frame(expected))

    receiver._send_text = respond
    snapshot = await controller._request_snapshot(receiver)
    assert snapshot.hub_seq == expected and snapshot.hub_ms == 100
    assert not receiver._telemetry_waiters


async def test_concurrent_snapshot_requests_do_not_share_an_earlier_reply():
    receiver = ReceiverClient()
    commands = []

    async def send(command):
        commands.append(command.strip())

    receiver._send_text = send
    first = asyncio.create_task(receiver.request_telemetry())
    second = asyncio.create_task(receiver.request_telemetry())
    try:
        await asyncio.sleep(0)
        assert commands == ["G 1", "G 2"]
        receiver.feed(frame(1))
        await asyncio.sleep(0)
        assert first.done() and not second.done()
        receiver.feed(frame(2))
        assert (await first).seq == 1
        assert (await second).seq == 2
        assert not receiver._telemetry_waiters
    finally:
        for task in (first, second):
            if not task.done():
                task.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
