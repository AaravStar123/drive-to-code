"""The real hub/receiver.py, run in virtual time: watchdog, limits, protocol."""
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
    assert hub.received[0][1].startswith("READY 1 ")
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
    assert speeds_at(hub, 0.35)[:2] == (1100, 1100)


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
    assert "LEFT = port.F" in RECEIVER and "RIGHT = port.E" in RECEIVER
    # only SPIKE App 3 modules are imported
    imports = set(re.findall(r"^(?:import|from) (\w+)", RECEIVER, re.M))
    assert imports <= {"hub", "motor", "motor_pair", "runloop", "time"}


def test_receiver_port_template(settings):
    from app.robot_connection import receiver_source
    settings.section("hub")["left_port"] = "A"
    src = receiver_source(settings).decode()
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
    assert hub.physics.attach[2]["vel"] == 300


def test_old_telemetry_format_still_parses():
    t = P.parse_line("T 1 2 3 4 5 0 0 0")
    assert t.att1 == P.NO_MOTOR
    t = P.parse_line("T 1 2 3 4 5 0 0 0 90 -12")
    assert (t.att1, t.att2) == (90, -12)
