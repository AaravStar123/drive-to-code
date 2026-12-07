"""Robot Link: receiver responsiveness and telemetry accuracy (protocol 3)."""
from app.recorder import Odometry
from app.route_model import wrap_delta
from hub import protocol as P
from tests.virtual_hub import VirtualHub


def test_b080_fast_spin_between_sparse_reports_is_not_aliased(settings):
    """At 500 ms telemetry a fast pivot exceeds 180 deg per report. The hub
    counts wraps every 10 ms, so the recorded heading matches the physics."""
    hub = VirtualHub(settings)
    hub.config(0.0, max_dps=1100, tel=500)
    hub.hold(0.05, 2.05, "pivot_right", 1100, -1100, 100, accel=10000)
    hub.run(2.6)
    tel = [m for _, m in hub.telemetry()]
    assert all(m.yaw_turns is not None for m in tel)

    exact, legacy = Odometry(settings.cal["DEG_PER_CM"]), 0.0
    last = None
    for m in tel:
        exact.update(m)
        if last is not None:
            legacy += wrap_delta(m.yaw, last.yaw)
        last = m
    physical = hub.physics.heading
    per_report = max(abs(b.continuous_yaw - a.continuous_yaw) for a, b in zip(tel, tel[1:]))
    assert per_report > 180                      # the old protocol is ambiguous here
    assert abs(legacy - physical) > 90           # ... and really did alias
    assert abs(exact.heading - physical) < 1.0   # protocol 3 does not


def test_yaw_turns_reset_with_the_gyro(settings):
    hub = VirtualHub(settings)
    hub.config(0.0, max_dps=1100)
    hub.hold(0.05, 1.5, "pivot_right", 1100, -1100, 100, accel=10000)
    hub.at(1.8, P.cmd_reset_gyro(500, 0))
    hub.run(2.4)
    assert any(m.yaw_turns != 0 for t, m in hub.telemetry() if t < 1.6)
    after = [m for t, m in hub.telemetry() if t > 2.1]
    assert after and all(m.yaw_turns == 0 and abs(m.yaw_raw) < 10 for m in after)


def test_boundary_telemetry_is_sent_when_motion_changes(settings):
    """Sparse periodic reports no longer hide when a movement started/stopped."""
    hub = VirtualHub(settings)
    hub.config(0.0, tel=500)
    hub.at(0.23, P.cmd_drive(50, 300, 300, 800))
    hub.at(0.61, P.cmd_stop(51))
    hub.at(0.62, P.cmd_attachment(52, 0, 300))
    hub.at(0.81, P.cmd_attachment(53, 0, 0))
    hub.run(1.0)
    tel = hub.telemetry()

    def first_after(t, cond):
        return next(when for when, m in tel if when >= t and cond(m)) - t

    assert first_after(0.23, lambda m: m.left_dps == 300) < 0.03
    assert first_after(0.61, lambda m: m.seq == 51 and m.left_dps == 0) < 0.03
    assert first_after(0.62, lambda m: m.seq == 52) < 0.03
    assert first_after(0.81, lambda m: m.seq == 53) < 0.03
    # Heartbeats alone do not add reports.
    assert len(tel) < 12


def test_command_burst_applies_in_one_tick(settings):
    hub = VirtualHub(settings)
    applied = []
    pair, motor = hub.runtime.modules["motor_pair"], hub.runtime.modules["motor"]
    move_tank, run = pair.move_tank, motor.run
    pair.move_tank = lambda *a, **k: (applied.append(hub.clock.now()), move_tank(*a, **k))[1]
    motor.run = lambda *a, **k: (applied.append(hub.clock.now()), run(*a, **k))[1]
    hub.at(0.2, "H 1\nH 2\nM 3 0 300\nM 4 1 300\nD 5 300 300 800\n")
    hub.run(0.4)
    assert len(applied) == 3 and max(applied) - min(applied) < 0.005


def test_persistent_sensor_fault_fails_closed_without_flooding(settings):
    hub = VirtualHub(settings)
    original = hub.runtime.modules["motor"].relative_position

    def fail_read(port):
        if port == 5 and hub.clock.now() > .2:
            raise OSError("encoder disconnected")
        return original(port)

    hub.runtime.modules["motor"].relative_position = fail_read
    hub.at(.1, "D 1 300 300 800\n")
    hub.run(1.25)
    errors = [line for _, line in hub.received if line.startswith("E bad")]
    assert 1 <= len(errors) <= 3
    assert hub.physics.target == [0, 0]


def test_protocol_3_parses_turns_and_keeps_older_formats():
    t = P.parse_line("T 1 2 3 4 -1795 1 5 6 7 8 -2")
    assert t.yaw_turns == -2 and t.continuous_yaw == (-1795 - 7200) / -10
    assert P.parse_line("T 1 2 3 4 5 0 0 0 9 9").yaw_turns is None
    assert P.parse_line("T 1 2 3 4 5 0 0 0").continuous_yaw is None
