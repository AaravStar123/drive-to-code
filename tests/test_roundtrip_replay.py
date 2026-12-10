"""Round trip: drive manually -> record -> generate code -> run it in the simulator.

The exported, self-contained program is executed
against the same physics model. The robot should end where the recording
ended. This checks the conversion logic; it is not a test of the real robot.
"""
import math


from app.code_generator import build_program
from app.route_model import Movement, Route, normalize180
from app.spike_sim_runtime import simulate_program
from tests.virtual_hub import VirtualHub
from tests.replay_observation import assert_attachment_path, exported_trace, observe_replay


def drive_session(settings):
    hub = VirtualHub(settings)
    v = settings.pct_to_dps(30)
    hub.config(0.0)
    hub.hold(0.5, 2.5, "forward", v, v, 30)            # forward ~30 cm
    hub.hold(3.5, 4.1, "pivot_right", v, -v, 30)       # right turn
    hub.hold(5.0, 6.2, "forward", v, v, 30)
    hub.hold(7.0, 7.6, "pivot_left", -v, v, 30)        # back left
    hub.hold(8.5, 9.5, "reverse", -v, -v, 30)
    hub.run(11.0)
    return hub


def test_recorded_route_replays(settings):
    hub = drive_session(settings)
    route, odo = hub.record_route()
    assert [m.type for m in route.movements] == ["forward", "pivot_right", "forward", "pivot_left", "reverse"]
    program = build_program(route, settings).text
    result = simulate_program(program, settings)
    assert result["status"] == "finished", result["error"]

    true_end = (hub.physics.x, hub.physics.y, hub.physics.heading)
    x, y, h = result["final"]
    # heading: turns and drives hold within TURN_TOLERANCE (1 deg) plus rounding
    assert abs(normalize180(h - true_end[2])) <= 2.0
    # Replay follows the measured trajectory, including its recorded stops.
    assert math.hypot(x - true_end[0], y - true_end[1]) < 0.5


def test_measured_replay_preserves_pauses_when_settle_option_changes(settings):
    hub = drive_session(settings)
    route, _ = hub.record_route()
    original = exported_trace(build_program(route, settings).text)
    settings.section("codegen")["settle_ms"] = 400
    program = build_program(route, settings).text
    points = exported_trace(program)
    assert points == original  # A sequential-helper setting must not rewrite measured timing.
    saved = route.meta["replay"]["points"]
    assert list(points[0]) == saved[0] and list(points[-1]) == saved[-1]

    def at(stamp):
        a, b = next((a, b) for a, b in zip(points, points[1:]) if a[0] <= stamp <= b[0])
        fraction = (stamp - a[0]) / (b[0] - a[0])
        return [a[k] + (b[k] - a[k]) * fraction for k in (1, 2, 3)]

    # Deliberate pauses between commands, measured in hub milliseconds. Small
    # residual interpolation is bounded by the trace's 2-degree/.2-degree resolution.
    for begin, end in ((2700, 3400), (4300, 4900), (6400, 6900), (7800, 8400)):
        assert all(abs(a - b) <= 2 for a, b in zip(at(begin), at(end)))
    result = simulate_program(program, settings)
    assert result["status"] == "finished", result["error"]
    assert result["seconds"] >= (points[-1][0] - points[0][0]) / 1000
    x, y, h = result["final"]
    assert math.hypot(x - hub.physics.x, y - hub.physics.y) < 0.5
    assert abs(normalize180(h - hub.physics.heading)) <= 1.5


def test_each_straight_reproduces_recorded_encoder_degrees(settings):
    """drive(distance) must turn the wheels by the recorded number of degrees."""
    hub = drive_session(settings)
    route, _ = hub.record_route()
    for m in route.movements:
        if m.type not in ("forward", "reverse"):
            continue
        single = Route("one")
        single.add(Movement(type=m.type, distance_cm=m.distance_cm, speed=m.speed))
        src = build_program(single, settings).text + "\nprint(abs(motor.relative_position(port.F)))\n"
        res = simulate_program(src, settings)
        got = int(res["console"][-1])
        want = abs(m.encoder["left_delta"])
        assert abs(got - want) <= 0.05 * want + 3, (m.type, got, want)


def test_preview_reports_errors_in_user_code(settings):
    res = simulate_program("import hub\nundefined_function()\n", settings)
    assert res["status"] == "error" and "NameError" in res["error"]


def test_preview_stops_runaway_programs(settings):
    res = simulate_program("import time\nwhile True:\n    time.sleep_ms(10)\n", settings, limit_s=2)
    assert res["status"] == "timeout"


def test_recorded_arcs_preserve_wheel_curvature_and_heading_in_trace(settings):
    """W+A / S+D arcs retain wheel direction, curvature and measured end pose."""
    hub = VirtualHub(settings)
    v = settings.pct_to_dps(30)
    inner = int(v * 0.4)
    hub.config(0.0)
    hub.hold(0.5, 1.5, "forward", v, v, 30)
    hub.hold(2.5, 4.0, "arc_fwd_left", inner, v, 30)
    hub.hold(5.0, 6.2, "arc_rev_right", -v, -inner, 30)
    hub.run(8.0)
    route, _ = hub.record_route()
    assert [m.type for m in route.movements] == ["forward", "arc_fwd_left", "arc_rev_right"]
    arc = route.movements[1]
    assert arc.right_cm > arc.distance_cm * 2         # right (outer) wheel travelled further
    assert arc.end_heading < -20                       # it really turned left
    settings.section("codegen")["settle_ms"] = 400
    program = build_program(route, settings).text
    points = exported_trace(program)
    deltas = [[b[k] - a[k] for k in (1, 2, 3)] for a, b in zip(points, points[1:])]
    assert any(0 < left < right * .6 and yaw < 0 for left, right, yaw in deltas)
    assert any(left < right < 0 and abs(right) < abs(left) * .6 and yaw < 0
               for left, right, yaw in deltas)
    assert abs(points[-1][3] / 10 - hub.physics.heading) <= .2
    result = simulate_program(program, settings)
    assert result["status"] == "finished", result["error"]
    x, y, h = result["final"]
    assert abs(normalize180(h - hub.physics.heading)) <= 2.0
    assert math.hypot(x - hub.physics.x, y - hub.physics.y) < 2.0


def test_recorded_attachment_replays(settings):
    hub = VirtualHub(settings)
    hub.config(0.0)
    hub.at(0.2, "Y 900\n")                          # reset attachment positions (like Record)
    hub.hold(0.5, 1.2, "forward", 300, 300, 27)
    hub.hold_attachment(2.0, 2.6, 0, 400, 40)        # attachment 1 (port C) up
    hub.hold_attachment(3.5, 3.8, 0, -400, 40)       # a little back down
    hub.run(5.0)
    route, _ = hub.record_route(start_after=0.3)
    kinds = [m.type for m in route.movements]
    assert kinds == ["forward", "attachment", "attachment"]  # opposite directions are separate actions
    extension, att = route.movements[1:]
    assert extension.position > att.position > 0
    sign = -1 if settings.section("attachments")["att1_inverted"] else 1   # raw motor = logical * sign
    true_c = hub.physics.raw_position(2) * sign
    assert att.port == "C" and abs(att.position - true_c) <= 2
    program = build_program(route, settings).text
    points = exported_trace(program)
    assert max(point[4] for point in points) == extension.position
    assert points[-1][4] == att.position
    assert "await attachment_startup(ATTACHMENT_1, 'zero'" in program
    observed = observe_replay(program, settings)
    assert_attachment_path(observed, 2, [extension.position, att.position], sign=sign)


def test_measured_replay_keeps_attachment_reversal_overlapping_drive(settings):
    hub = VirtualHub(settings)
    hub.config(0.0)
    hub.hold(.5, 3.0, "forward", 275, 275, 25)
    hub.hold_attachment(1.0, 1.6, 0, 400, 40)
    hub.hold_attachment(1.8, 2.1, 0, -400, 40)
    hub.run(4.0)
    route, _ = hub.record_route()
    attachment_moves = [move for move in route.movements if move.type == "attachment"]
    assert len(attachment_moves) == 2
    extension, retract = attachment_moves
    assert extension.position > retract.position > 0
    program = build_program(route, settings).text
    points = exported_trace(program)
    for direction in (1, -1):
        assert any(b[1] + b[2] > a[1] + a[2] and (b[4] - a[4]) * direction > 0
                   for a, b in zip(points, points[1:]))
    observed = observe_replay(program, settings)
    sign = -1 if settings.section("attachments")["att1_inverted"] else 1
    assert_attachment_path(observed, 2, [extension.position, retract.position], sign=sign)
    for direction in (1, -1):
        assert any(sum(b.wheels) - sum(a.wheels) > .1
                   and (b.attachments[0] - a.attachments[0]) * sign * direction > .1
                   for a, b in zip(observed.samples, observed.samples[1:]))
    physics = observed.runtime.physics
    assert math.hypot(physics.x - hub.physics.x, physics.y - hub.physics.y) < .5
    assert abs(normalize180(physics.heading - hub.physics.heading)) <= 1.5
