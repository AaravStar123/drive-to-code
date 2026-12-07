"""Round trip: drive manually -> record -> generate code -> run it in the simulator.

The exported, self-contained program is executed
against the same physics model. The robot should end where the recording
ended. This checks the conversion logic; it is not a test of the real robot.
"""
import ast
import math


from app.code_generator import build_program
from app.route_model import Movement, Route, normalize180
from app.spike_sim_runtime import simulate_program
from tests.virtual_hub import VirtualHub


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
    # Every movement decelerates and waits for the wheels to stop, so even
    # without settle pauses nothing rolls into the next movement.
    assert math.hypot(x - true_end[0], y - true_end[1]) < 0.5


def test_replay_is_exact_when_settle_pause_enabled(settings):
    hub = drive_session(settings)
    route, _ = hub.record_route()
    settings.section("codegen")["settle_ms"] = 400
    program = build_program(route, settings).text
    assert program.count("runloop.sleep_ms(400)") == 4      # between 5 movements
    result = simulate_program(program, settings)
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


def test_recorded_arcs_replay_with_arc_helper(settings):
    """W+A / S+D arcs are recorded with both wheel distances and replayed by arc()."""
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
    assert "await arc(" in program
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
    calls = [node for node in ast.walk(ast.parse(program)) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "attachment"]
    targets = [(call.args[2].value, call.args[3].value) for call in calls if len(call.args) >= 4
               and isinstance(call.args[2], ast.Constant) and isinstance(call.args[3], ast.Constant)]
    assert (extension.position, 40) in targets
    assert (att.position, 40) in targets
    assert "await attachment_startup(ATTACHMENT_1, 'zero'" in program
    res = simulate_program(program + "\nprint(motor.relative_position(port.C))\n", settings)
    assert res["status"] == "finished", res["error"]
    assert abs(int(res["console"][-1]) * sign - att.position) <= 3      # the attachment got there
