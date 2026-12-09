"""Long recorded routes keep bounded allocations and a responsive receiver."""
import asyncio

import pytest

from app.robot_connection import HubError, ReceiverClient, receiver_source
from app.spike_sim_runtime import SimStop
from hub import protocol as P
from tests.virtual_hub import VirtualHub


def receiver_globals(hub):
    runloop = hub.runtime.modules["runloop"]
    original = runloop.run

    def definitions_only(*coroutines):
        for coroutine in coroutines:
            coroutine.close()

    runloop.run = definitions_only
    try:
        return hub.runtime.run_source(receiver_source(hub.settings).decode())
    finally:
        runloop.run = original


def run_receiver(hub, namespace, until):
    hub.clock.schedule(until, lambda: setattr(hub.clock, "stopped", True))
    try:
        hub.runtime.modules["runloop"].run(namespace["main"](), namespace["route_service"]())
    except SimStop:
        pass


@pytest.mark.parametrize("count", [1, 31, 32, 33, 376, 4096])
def test_replay_storage_is_paged_and_preserves_integer_samples(settings, count):
    g = receiver_globals(VirtualHub(settings))
    buffer = g["ReplayBuffer"](count)
    for index in range(count):
        row = (8, index * 50, index * -213, index * 217, index * -999, P.NO_MOTOR, index * 231)
        buffer.append(row)
        assert buffer[index] == row
        assert all(type(value) is int for value in buffer[index])
    assert sum(len(page) for page in buffer.pages) == count * 25
    assert max(map(len, buffer.pages)) <= 800
    assert buffer[-1] == buffer[count - 1]
    with pytest.raises(IndexError):
        _ = buffer[count]
    with pytest.raises(ValueError, match="full"):
        buffer.append((1,))


def test_packed_commands_preserve_shapes_fractional_values_and_api_integers(settings):
    rows = [(0, 18.95, 1100, 100, 800, 1000), (1,), (2, 0, 2, 359, 200, 5000, 1),
            (3, 12.25, -30, 90.5, 1), (4, -90.5, -90.5, 25),
            (5, 10.5, 25.25, -25, 45.5, 45.5), (6, 2, -1000000, 40), (7, 400)]
    g = receiver_globals(VirtualHub(settings))
    buffer = g["ReplayBuffer"](len(rows))
    for index, row in enumerate(rows):
        buffer.append(row)
        assert buffer[index] == pytest.approx(row, abs=1e-5)
    assert type(buffer[2][5]) is int
    assert type(buffer[7][1]) is int


def queue_route(hub, rows, run_id=1, start=.05):
    hub.at(start, f"B 100 {run_id} {len(rows)}\n")
    for index, row in enumerate(rows):
        hub.at(start + .02 * (index + 1), f"Q {101 + index} {run_id} {index} " + " ".join(map(str, row)) + "\n")
    end = start + .02 * (len(rows) + 1)
    hub.at(end, f"R 9999 {run_id}\n")
    return end


def test_long_replay_runs_directly_from_compact_storage_and_releases_it(settings):
    hub = VirtualHub(settings, limit_s=12)
    g = receiver_globals(hub)
    rows = [(0, 18.95, 1100, 100, 800, 1000)]
    # 375 trajectory points: same scale as the reported 49-movement recording.
    rows += [(8, i * 10, min(i, 100), min(i, 100), 0, 0, 0) for i in range(375)]
    uploaded = queue_route(hub, rows)
    for i in range(45):
        hub.at(uploaded + i * .1, f"H {11000 + i}\n")
    buffers = []
    original = g["replay_trace"]

    async def observe(points, **kwargs):
        buffers.append((type(points), len(points), kwargs))
        return await original(points, **kwargs)

    g["replay_trace"] = observe
    run_receiver(hub, g, 11.9)
    assert buffers == [(g["ReplayBuffer"], len(rows), {"offset": 1, "start": 1, "end": len(rows)})]
    assert any(line.startswith("RUN 1 finished ") for _, line in hub.received)
    assert not any(line.startswith("E ") for _, line in hub.received)
    assert g["replay"]["commands"] is None
    assert hub.physics.travel[0] > 95 and hub.physics.travel[1] > 95
    assert hub.physics.target == [0, 0]


def test_memory_exhaustion_rejects_route_but_keeps_telemetry_and_manual_control(settings):
    hub = VirtualHub(settings, limit_s=2)
    g = receiver_globals(hub)

    def exhausted(capacity):
        raise MemoryError("allocating 2048 bytes")

    g["ReplayBuffer"] = exhausted
    hub.at(.1, "B 1 7 376\n")
    hub.at(.2, "G 2\n")
    hub.hold(.3, .6, "forward", 200, 200, 20)
    run_receiver(hub, g, .8)
    errors = [line for _, line in hub.received if line.startswith("RUN 7 error ")]
    assert len(errors) == 1 and "Not enough hub memory" in errors[0]
    assert not hub.acked(1, "B")
    assert g["replay"]["commands"] is None and not g["replay"]["loading"]
    assert any(when > .7 for when, _ in hub.telemetry())
    assert hub.physics.travel[0] > 0
    assert hub.physics.target == [0, 0]


def test_stop_releases_partially_loaded_buffer_and_rejects_old_rows(settings):
    hub = VirtualHub(settings, limit_s=1)
    g = receiver_globals(hub)
    hub.at(.1, "B 1 1 376\n")
    hub.at(.2, "Q 2 1 0 0 18.95 1100 100 800 1000\n")
    hub.at(.3, "S 3\n")
    hub.at(.4, "Q 4 1 1 8 0 0 0 0 0 0\n")
    run_receiver(hub, g, .6)
    assert hub.acked(1, "B") and hub.acked(2, "Q") and hub.acked(3, "S")
    assert not hub.acked(4, "Q")
    assert g["replay"]["commands"] is None
    assert not g["replay"]["active"]


@pytest.mark.parametrize("phase", ["error", "stopped"])
async def test_host_reports_replay_failure_immediately_instead_of_ack_timeout(phase):
    class RejectingReceiver(ReceiverClient):
        async def _send_text(self, text):
            self.feed(f"RUN {self.run_id} {phase} 0 376 Not enough hub memory\n".encode())

    robot = RejectingReceiver()
    robot.connected = True
    with pytest.raises(HubError, match="Not enough hub memory"):
        await asyncio.wait_for(robot.run_route([(0, 18.95, 1100, 100, 800, 1000)]), .1)
    assert robot.connected and not robot.route_active and not robot._acks
