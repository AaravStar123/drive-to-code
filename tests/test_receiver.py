"""The real hub/receiver.py, run in virtual time: watchdog, limits, protocol."""
import ast
import re
from pathlib import Path

from hub import protocol as P
from tests.virtual_hub import VirtualHub

RECEIVER = (Path(__file__).resolve().parent.parent / "hub" / "receiver.py").read_text()


def speeds_at(hub, t):
    """Wheel target speeds the receiver set, as seen in telemetry closest to t."""
    best = min(hub.telemetry(), key=lambda e: abs(e[0] - t))[1]
    return best.left_dps, best.right_dps, best.state


def test_ready_and_telemetry_format(settings):
    hub = VirtualHub(settings)
    hub.run(0.5)
    assert hub.received[0][1].startswith(f"READY {P.PROTOCOL_VERSION} ")
    tel = hub.telemetry()
    assert len(tel) >= 8                      # every 50 ms
    assert all(isinstance(m, P.Telemetry) for _, m in tel)


def test_watchdog_stops_motors_when_commands_stop(settings):
    hub = VirtualHub(settings)
    hub.config(0.0, wd=500)
    hub.at(0.2, P.cmd_drive(1, 300, 300, 800))     # one command, then silence
    hub.run(2.0)
    assert speeds_at(hub, 0.5)[:2] == (300, 300)
    l, r, st = speeds_at(hub, 1.2)
    assert (l, r) == (0, 0) and st == P.STATE_WATCHDOG_STOP
    assert any("E watchdog" in line for _, line in hub.received)
    # and the robot really stopped moving
    assert abs(hub.physics.v[0]) < 1 and abs(hub.physics.v[1]) < 1


def test_drive_keeps_going_while_commands_arrive(settings):
    hub = VirtualHub(settings)
    hub.config(0.0)
    hub.hold(0.1, 2.0, "forward", 300, 300, 27)
    hub.run(2.5)
    assert not any("watchdog" in line for _, line in hub.received)
    assert speeds_at(hub, 1.9)[:2] == (300, 300)


def test_speed_is_clamped_on_the_hub(settings):
    hub = VirtualHub(settings)
    hub.config(0.0, max_dps=440)
    hub.at(0.2, P.cmd_drive(5, 2000, -2000, 800))
    hub.run(0.4)
    assert speeds_at(hub, 0.35)[:2] == (440, -440)


def test_config_cannot_exceed_hard_limit(settings):
    hub = VirtualHub(settings)
    hub.at(0.05, P.cmd_config(1, 5000, 10, 1))
    hub.at(0.2, P.cmd_drive(2, 3000, 3000, 800))
    hub.run(0.4)
    assert speeds_at(hub, 0.35)[:2] == (P.HARD_DRIVE_DPS, P.HARD_DRIVE_DPS) == (1100, 1100)


def test_stop_and_ack(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, P.cmd_drive(1, 300, 300, 800))
    hub.at(0.3, P.cmd_stop(2))
    hub.run(0.6)
    assert (0.3, "A 2 S") in [(round(t, 1), line) for t, line in hub.received]
    assert speeds_at(hub, 0.55)[:2] == (0, 0)


def test_reset_gyro(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, P.cmd_drive(1, 400, -400, 2000))   # spin
    hub.at(0.6, P.cmd_reset_gyro(2))
    hub.run(1.5)
    assert any(line == "A 2 Z" for _, line in hub.received)
    last = hub.telemetry()[-1][1]
    assert abs(last.yaw) < 0.5


def test_unknown_command_reports_error(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, "X 1\n")
    hub.run(0.3)
    assert any(line == "E unknown X" for _, line in hub.received)


def test_protocol_constants_match_receiver():
    assert f"PROTO = {P.PROTOCOL_VERSION}" in RECEIVER
    assert f"HARD_MAX_DPS = {P.HARD_MAX_DPS}" in RECEIVER
    assert f"HARD_DRIVE_DPS = {P.HARD_DRIVE_DPS}" in RECEIVER
    assert "LEFT = port.F" in RECEIVER and "RIGHT = port.E" in RECEIVER
    # only SPIKE App 3 modules are imported
    imports = set(re.findall(r"^(?:import|from) (\w+)", RECEIVER, re.M))
    assert imports <= {"hub", "motor", "motor_pair", "runloop", "time", "gc", "struct"}


def test_receiver_port_template(settings):
    from app.robot_connection import receiver_source
    settings.section("hub")["left_port"] = "A"
    src = ast.unparse(ast.parse(receiver_source(settings).decode()))
    assert "LEFT = port.A" in src and "RIGHT = port.E" in src


def test_attachment_runs_stops_and_reports(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, P.cmd_reset_attachments(1))
    hub.at(0.2, P.cmd_attachment(2, 0, 500))
    hub.at(0.4, P.cmd_heartbeat(3))
    hub.at(0.6, P.cmd_attachment(4, 0, 0))
    hub.run(1.0)
    assert any(line == "A 1 Y" for _, line in hub.received)
    pos = hub.telemetry()[-1][1].att1
    assert 180 <= pos <= 220                     # 500 deg/s for 0.4 s
    assert hub.physics.attach[2]["vel"] == 0


def test_watchdog_also_stops_attachments(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, P.cmd_attachment(1, 1, -300))    # then silence
    hub.run(1.2)
    assert hub.physics.attach[3]["vel"] == 0
    assert any("E watchdog" in line for _, line in hub.received)


def test_drive_stop_does_not_stop_attachment(settings):
    hub = VirtualHub(settings)
    hub.at(0.1, P.cmd_attachment(1, 0, 300))
    hub.at(0.15, P.cmd_drive(2, 300, 300, 800))
    hub.at(0.3, P.cmd_drive(3, 0, 0, 800))       # keys released for driving only
    hub.run(0.4)
    assert hub.physics.attach[2]["vel"] == -300   # attachments run inverted by default


def test_old_telemetry_format_still_parses():
    t = P.parse_line("T 1 2 3 4 5 0 0 0")
    assert t.att1 == P.NO_MOTOR
    t = P.parse_line("T 1 2 3 4 5 0 0 0 90 -12")
    assert (t.att1, t.att2) == (90, -12)


def test_stop_survives_overflow_and_clears_queued_motion(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "D 1 300 300 800\n")
    hub.at(.2, "D 2 400 400 800\nS 3\n" + "".join(f"H {i}\n" for i in range(4, 44)))
    hub.run(.6)
    assert any(line == "A 3 S" for _, line in hub.received)
    assert all(t.left_dps == t.right_dps == 0 for when, t in hub.telemetry() if when > .25)


def test_reset_backlog_never_replays_old_motion(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "Z 1 0\nZ 2 0\nZ 3 0\nD 4 300 300 800\nM 5 0 400\n")
    hub.run(1.1)
    assert all(t.left_dps == t.right_dps == 0 and t.att1 == 0 for _, t in hub.telemetry())


def test_stop_interrupts_gyro_settling_promptly(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "Z 1 0\n")
    hub.at(.12, "S 2\n")
    hub.run(.5)
    assert any(line == "A 2 S" and when < .17 for when, line in hub.received)
    assert not any(line == "A 1 Z" for _, line in hub.received)


def test_live_cap_is_enforced_before_ack(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "D 1 400 -400 800\n")
    hub.at(.2, "C 2 100 500 50\n")
    hub.at(.3, "C 3 0 500 50\n")
    hub.run(.45)
    assert speeds_at(hub, .26)[:2] == (100, -100)
    assert speeds_at(hub, .4)[:2] == (0, 0)
    assert {"A 2 C", "A 3 C"} <= {line for _, line in hub.received}


def test_unknown_commands_do_not_extend_watchdog_lease(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "D 1 300 300 800\n")
    for i in range(2, 12):
        hub.at(i / 10, f"UNKNOWN {i}\n")
    hub.run(1.2)
    assert speeds_at(hub, .8)[:2] == (0, 0)
    assert any(line == "E watchdog" for _, line in hub.received)


def test_invalid_attachment_index_never_selects_a_motor(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "M 1 -1 300\nM 2 2 300\nM 3 99 -300\n")
    hub.run(.4)
    assert all(t.att1 == t.att2 == 0 for _, t in hub.telemetry())
    assert sum("invalid attachment index" in line for _, line in hub.received) == 3


def test_fragmented_command_waits_for_newline(settings):
    hub = VirtualHub(settings)
    hub.at(.1, "M 1 0 3")
    hub.at(.2, "00\n")
    hub.run(.4)
    assert all(t.att1 == 0 for when, t in hub.telemetry() if when < .2)
    assert 40 < hub.telemetry()[-1][1].att1 < 65


def test_stop_failure_keeps_obligation_and_retries_all_ports(settings):
    hub = VirtualHub(settings)
    original = hub.runtime.modules["motor"].stop
    failed = []
    attempts = []

    def one_failure(port, *, stop):
        attempts.append((hub.clock.now(), port))
        if port == 2 and hub.clock.now() > .2 and not failed:
            failed.append(port)
            raise OSError("injected stop failure")
        return original(port, stop=stop)

    hub.runtime.modules["motor"].stop = one_failure
    hub.at(.1, "M 1 0 300\nM 2 1 300\n")
    hub.at(.21, "S 3\n")
    hub.at(.3, "S 4\n")
    hub.run(.5)
    assert not any(line == "A 3 S" for _, line in hub.received)
    assert any(line == "A 4 S" for _, line in hub.received)
    assert sum(port == 2 and when > .2 for when, port in attempts) >= 2
    assert any(port == 3 and .2 < when < .3 for when, port in attempts)
    assert hub.physics.attach[2]["vel"] == hub.physics.attach[3]["vel"] == 0


def test_pair_stop_failure_does_not_skip_attachments(settings):
    hub = VirtualHub(settings)
    original = hub.runtime.modules["motor_pair"].stop

    def fail_pair(*args, **kwargs):
        if hub.clock.now() > .2:
            raise OSError("pair failed")
        return original(*args, **kwargs)

    hub.runtime.modules["motor_pair"].stop = fail_pair
    hub.at(.1, "M 1 0 300\nM 2 1 300\nD 3 300 300 800\n")
    hub.at(.22, "S 4\n")
    hub.run(.5)
    assert hub.physics.attach[2]["vel"] == hub.physics.attach[3]["vel"] == 0
    assert speeds_at(hub, .4)[:2] == (0, 0)


def test_encoder_read_failure_stops_healthy_motors(settings):
    hub = VirtualHub(settings)
    original = hub.runtime.modules["motor"].relative_position

    def fail_read(port):
        if port == 5 and hub.clock.now() > .2:
            raise OSError("encoder disconnected")
        return original(port)

    hub.runtime.modules["motor"].relative_position = fail_read
    hub.at(.1, "D 1 300 300 800\nM 2 0 300\n")
    hub.run(.5)
    assert hub.physics.target == [0, 0] and hub.physics.attach[2]["vel"] == 0
    assert any("encoder disconnected" in line for _, line in hub.received)


def test_reset_failure_does_not_ack_success(settings):
    hub = VirtualHub(settings)
    original = hub.runtime.modules["motor"].reset_relative_position

    def fail_reset(port, position):
        if port == 2:
            raise OSError("reset failed")
        return original(port, position)

    hub.runtime.modules["motor"].reset_relative_position = fail_reset
    hub.at(.1, "M 1 0 300\n")
    hub.at(.3, "Y 2\n")
    hub.run(.5)
    assert not any(line == "A 2 Y" for _, line in hub.received)
    assert hub.telemetry()[-1][1].att1 > 0


def test_single_attachment_reset_and_inversion_use_logical_frame(settings):
    settings.section("hub")["left_inverted"] = True
    settings.section("attachments")["att1_inverted"] = True
    hub = VirtualHub(settings)
    physical = []
    hub.at(.1, "D 1 300 200 800\nM 2 0 300\nM 3 1 300\n")
    hub.clock.schedule(.25, lambda: physical.append((list(hub.physics.target), hub.physics.attach[2]["vel"])))
    hub.at(.3, "Y 4 0\n")
    hub.run(.5)
    assert physical == [([-300, 200], -300)]
    before = min(hub.telemetry(), key=lambda row: abs(row[0] - .25))[1]
    assert (before.left_dps, before.right_dps) == (300, 200) and before.att1 > 0
    assert hub.telemetry()[-1][1].att1 == 0 and hub.telemetry()[-1][1].att2 > before.att2
    assert any(line == "A 4 Y" for _, line in hub.received)


def test_acceleration_only_update_reaches_motor_api(settings):
    hub = VirtualHub(settings)
    observed = []
    original = hub.runtime.modules["motor_pair"].move_tank

    def capture(*args, **kwargs):
        observed.append(kwargs["acceleration"])
        return original(*args, **kwargs)

    hub.runtime.modules["motor_pair"].move_tank = capture
    hub.at(.1, "D 1 300 300 100\n")
    hub.at(.2, "D 2 300 300 2000\n")
    hub.run(.4)
    assert observed == [100, 2000]
