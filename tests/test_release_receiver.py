"""Release regressions: queued motion must not outlive reset/stop barriers."""
import pytest

from tests.virtual_hub import VirtualHub


def capture_motion(hub):
    """Observe motor starts, including ones too brief for telemetry to expose."""
    calls = []
    pair = hub.runtime.modules["motor_pair"]
    motor = hub.runtime.modules["motor"]
    move_tank, run = pair.move_tank, motor.run

    def drive(pair_id, left, right, **kwargs):
        if left or right:
            calls.append((hub.clock.now(), "drive", left, right))
        return move_tank(pair_id, left, right, **kwargs)

    def attachment(port, velocity, **kwargs):
        if velocity:
            calls.append((hub.clock.now(), "attachment", port, velocity))
        return run(port, velocity, **kwargs)

    pair.move_tank, motor.run = drive, attachment
    return calls


def heartbeat_backlog():
    return "".join(f"H {seq}\n" for seq in range(2, 27))


def assert_only_fresh_motion(calls):
    assert [(kind, first, second) for _, kind, first, second in calls] == [
        ("drive", 200, 200), ("attachment", 2, -250),   # attachment 1 runs inverted by default
    ]
    assert all(when >= .65 for when, *_ in calls)


@pytest.mark.parametrize("arrival", [.12, .345])
def test_reset_settling_backlog_requires_fresh_motion_after_ack(settings, arrival):
    # The receiver drains a bounded batch per tick, so an early backlog is
    # blocked during settling; a late one (arrival .345) is still being
    # dispatched after the reset ACK and must stay blocked there too.
    hub = VirtualHub(settings, limit_s=2)
    calls = capture_motion(hub)
    hub.at(.1, "Z 1 0\n")
    hub.at(arrival, heartbeat_backlog() + "D 27 300 300 800\nM 28 0 400\n")
    hub.at(.65, "D 29 200 200 800\nM 30 0 250\n")
    hub.run(.9)

    ack = next(when for when, line in hub.received if line == "A 1 Z")
    blocked = [when for when, line in hub.received if line == "E motion blocked"]
    assert len(blocked) == 2
    if arrival > .3:
        assert all(when > ack for when in blocked), (ack, blocked)
    assert all(m.left_dps == m.right_dps == m.att1 == 0
               for when, m in hub.telemetry() if when < .65)
    assert_only_fresh_motion(calls)


def test_stop_backlog_requires_fresh_motion_after_ack(settings):
    hub = VirtualHub(settings, limit_s=2)
    calls = capture_motion(hub)
    hub.at(.1, "S 1\n" + heartbeat_backlog() + "D 27 300 300 800\nM 28 0 400\n")
    hub.at(.65, "D 29 200 200 800\nM 30 0 250\n")
    hub.run(.9)

    ack = next(when for when, line in hub.received if line == "A 1 S")
    blocked = [when for when, line in hub.received if line == "E motion blocked"]
    assert len(blocked) == 2 and all(when > ack for when in blocked)
    assert_only_fresh_motion(calls)


def test_motion_between_stop_acks_waits_for_the_last_barrier(settings):
    hub = VirtualHub(settings, limit_s=2)
    calls = capture_motion(hub)

    def receive(payload):
        hub._got(payload)
        if payload == b"A 1 S\n":
            hub.runtime.tunnel.deliver(b"D 3 300 300 800\nM 4 0 400\n")
        elif payload == b"A 2 S\n":
            hub.runtime.tunnel.deliver(b"D 5 200 200 800\nM 6 0 250\n")

    hub.runtime.tunnel.on_send = receive
    hub.at(.1, "S 1\nS 2\n")
    hub.run(.4)

    assert [line for _, line in hub.received if line.startswith("A ")] == ["A 1 S", "A 2 S"]
    assert sum(line == "E motion blocked" for _, line in hub.received) == 2
    assert [(kind, first, second) for _, kind, first, second in calls] == [
        ("drive", 200, 200), ("attachment", 2, -250),   # attachment 1 runs inverted by default
    ]


def test_failed_reset_does_not_release_its_motion_backlog(settings):
    hub = VirtualHub(settings, limit_s=2)
    calls = capture_motion(hub)

    def fail_reset(yaw):
        raise OSError("injected gyro failure")

    hub.runtime.modules["hub"].motion_sensor.reset_yaw = fail_reset
    hub.at(.1, "Z 1 0\n")
    hub.at(.12, heartbeat_backlog() + "D 27 300 300 800\nM 28 0 400\n")
    hub.at(.65, "D 29 200 200 800\nM 30 0 250\n")
    hub.run(.9)

    assert any("injected gyro failure" in line for _, line in hub.received)
    assert not any(line == "A 1 Z" for _, line in hub.received)
    assert_only_fresh_motion(calls)


def test_failed_stop_retry_does_not_release_its_motion_backlog(settings):
    hub = VirtualHub(settings, limit_s=2)
    calls = capture_motion(hub)
    pair = hub.runtime.modules["motor_pair"]
    motor = hub.runtime.modules["motor"]
    pair_stop, motor_stop = pair.stop, motor.stop

    def fail_pair(pair_id, **kwargs):
        if .1 <= hub.clock.now() < .15:
            raise OSError("injected pair stop failure")
        return pair_stop(pair_id, **kwargs)

    def fail_left(port, **kwargs):
        if port == 5 and .1 <= hub.clock.now() < .15:
            raise OSError("injected left stop failure")
        return motor_stop(port, **kwargs)

    pair.stop, motor.stop = fail_pair, fail_left
    hub.at(.1, "S 1\n" + heartbeat_backlog() + "D 27 300 300 800\nM 28 0 400\n")
    hub.at(.65, "D 29 200 200 800\nM 30 0 250\n")
    hub.run(.9)

    assert any("motor stop failed" in line for _, line in hub.received)
    assert not any(line == "A 1 S" for _, line in hub.received)
    assert_only_fresh_motion(calls)
