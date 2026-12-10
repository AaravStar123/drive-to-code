"""Model MCU decoding cost: long traces must not starve STOP or heartbeats."""
import pytest

from tests.test_replay_memory import queue_route, receiver_globals, run_receiver
from tests.virtual_hub import VirtualHub


def slow_receiver(settings, count=600, period_ms=10, watchdog_ms=500):
    hub = VirtualHub(settings, limit_s=25)
    namespace = receiver_globals(hub)
    base = namespace["ReplayBuffer"]

    class SlowBuffer(base):
        def __getitem__(self, index):
            hub.clock.advance(.002)
            return super().__getitem__(index)

        def opcode(self, index):
            hub.clock.advance(.002)
            return super().opcode(index)

    namespace["ReplayBuffer"] = SlowBuffer
    hub.config(0, wd=watchdog_ms)
    rows = [(0, 18.95, 1100, 100, 800, 1000)]
    rows += [(8, i * period_ms, 0, 0, 0, 0, 0) for i in range(count)]
    uploaded = queue_route(hub, rows)
    return hub, namespace, uploaded


@pytest.mark.parametrize("watchdog_ms", [150, 500])
def test_long_trace_preparation_keeps_heartbeat_and_telemetry_responsive(settings, watchdog_ms):
    hub, namespace, uploaded = slow_receiver(settings, watchdog_ms=watchdog_ms)
    for i in range(100):
        hub.at(uploaded + i * .1, f"H {11000 + i}\n")
    run_receiver(hub, namespace, uploaded + 9)
    events = [line for _, line in hub.received]
    assert any(line.startswith("RUN 1 finished ") for line in events), [e for e in events if e.startswith(("RUN ", "E "))]
    assert not any(line.startswith("E ") for line in events)
    telemetry = [t for t, _ in hub.telemetry() if t >= uploaded - .1]
    assert max(b - a for a, b in zip(telemetry, telemetry[1:])) < .2
    assert namespace["cfg"]["watchdog_ms"] == watchdog_ms


def test_stop_is_acknowledged_promptly_while_preparing_a_long_trace(settings):
    hub, namespace, uploaded = slow_receiver(settings)
    stop_at = uploaded + .15
    hub.at(uploaded + .05, "H 11000\n")
    hub.at(stop_at, "S 12000\n")
    run_receiver(hub, namespace, uploaded + 2)
    ack_at = next(t for t, line in hub.received if line == "A 12000 S")
    assert ack_at - stop_at < .1
    assert any(line.startswith("RUN 1 stopped ") for _, line in hub.received)
    assert hub.physics.target == [0, 0]
    assert namespace["replay"]["commands"] is None


def test_preparation_still_stops_when_heartbeats_really_disappear(settings):
    hub, namespace, uploaded = slow_receiver(settings)
    run_receiver(hub, namespace, uploaded + 2)
    terminal = [(t, line) for t, line in hub.received
                if line.startswith("RUN 1 ") and any(f" {phase} " in line for phase in ("stopped", "error"))]
    assert terminal and terminal[0][0] - uploaded < .7
    assert not any(" finished " in line for _, line in terminal)
    assert hub.physics.target == [0, 0]


def test_delayed_tick_catches_up_dense_samples_without_blocking_heartbeats(settings):
    hub, namespace, uploaded = slow_receiver(settings, count=400, period_ms=1)
    original = namespace["motion_sleep"]
    delayed = []

    async def one_late_tick(ms):
        if ms == 10 and not delayed:
            delayed.append(hub.clock.now())
            await original(300)
        else:
            await original(ms)

    namespace["motion_sleep"] = one_late_tick
    for i in range(70):
        hub.at(uploaded + i * .1, f"H {11000 + i}\n")
    run_receiver(hub, namespace, uploaded + 6)
    assert delayed
    assert any(line.startswith("RUN 1 finished ") for _, line in hub.received)
    assert not any(line.startswith("E ") for _, line in hub.received)
    telemetry = [t for t, _ in hub.telemetry() if t >= uploaded - .1]
    assert max(b - a for a, b in zip(telemetry, telemetry[1:])) < .2


def test_synchronously_completed_commands_yield_between_steps(settings):
    hub = VirtualHub(settings, limit_s=25)
    namespace = receiver_globals(hub)
    base, original_sleep = namespace["ReplayBuffer"], namespace["motion_sleep"]

    class SlowCommands(base):
        def __getitem__(self, index):
            hub.clock.advance(.002)
            return super().__getitem__(index)

    async def immediate_zero_sleep(ms):
        if ms:
            await original_sleep(ms)
        else:
            namespace["motion_guard"]()

    namespace["ReplayBuffer"] = SlowCommands
    namespace["motion_sleep"] = immediate_zero_sleep
    rows = [(0, 18.95, 1100, 100, 800, 1000)] + [(7, 0)] * 500
    uploaded = queue_route(hub, rows)
    for i in range(70):
        hub.at(uploaded + i * .1, f"H {11000 + i}\n")
    run_receiver(hub, namespace, uploaded + 6)
    assert any(line.startswith("RUN 1 finished ") for _, line in hub.received)
    assert not any(line.startswith("E ") for _, line in hub.received)
