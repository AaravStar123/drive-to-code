"""Code generation: a self-contained SPIKE program built only from the route and robot settings."""
import ast
import math

import pytest

from app.code_generator import build_program, generate_route_code
from app.route_model import Movement, Route
from app.spike_sim_runtime import simulate_program
from tests.replay_observation import assert_attachment_path, observe_replay


@pytest.fixture(autouse=True)
def no_startup(settings):
    settings.section("startup").update(att1_mode="none", att2_mode="none")


def route_from(*moves):
    r = Route("Test route")
    for m in moves:
        r.add(m)
    return r


def body(code):
    tree = ast.parse(code)
    route = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "recorded_run")
    return [ln.strip().split("  #")[0] for ln in code.splitlines()[route.lineno:route.end_lineno]]


def example_route():
    return route_from(
        Movement(type="forward", distance_cm=35.2, target_heading=0, speed=30, start_heading=0, end_heading=0.3),
        Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0.3, end_heading=89.8),
        Movement(type="reverse", distance_cm=22.8, target_heading=90, speed=25, start_heading=89.8, end_heading=90.1),
        Movement(type="pivot_right", target_heading=180, speed=25, start_heading=90.1, end_heading=179.6),
        Movement(type="forward", distance_cm=41.0, target_heading=180, speed=30, start_heading=179.6, end_heading=180),
    )


def run(route, settings):
    result = simulate_program(build_program(route, settings).text, settings)
    assert result["status"] == "finished", result["error"]
    return result


def test_spec_example(settings):
    gen = generate_route_code(example_route(), settings)
    assert body(gen.code) == [
        "await reset_gyro()",
        "await drive(35.2, 30, 0)",
        "await turn(90, 89.7, 30)",
        "await drive(22.8, -25, 90)",
        "await turn(180, 89.9, 25)",
        "await drive(41, 30, 180)",
    ]
    assert gen.code.startswith("# ====")
    assert gen.code.rstrip().endswith("runloop.run(main())")
    assert "async def recorded_run():" in gen.code


def test_program_has_no_pid_dependency_and_uses_settings_wiring(settings):
    settings.data["hub"].update(left_port="A", right_port="B", right_inverted=True)
    settings.data["attachments"].update(att1_port="C", att2_port="D", att1_inverted=True)
    settings.cal["DEG_PER_CM"] = 20.5
    text = build_program(example_route(), settings).text
    for line in ("LEFT_WHEEL = port.A", "RIGHT_WHEEL = port.B", "RIGHT_SIGN = -1", "LEFT_SIGN = 1",
                 "ATT1_SIGN = -1", "DEG_PER_CM = 20.5"):
        assert line in text
    for retired in ("gyroDrive", "doubleTurn", "KP_DRIVE", "robot_pid", "PID"):
        assert retired not in text
    imports = {getattr(n, "module", None) or a.name for n in ast.walk(ast.parse(text))
               if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert imports == {"hub", "motor", "motor_pair", "runloop", "time"}


def test_example_route_replays_in_simulator(settings):
    result = run(example_route(), settings)
    x, y, heading = result["final"]
    # 35.2 north, face east and back 22.8 west, then 41 south: ends ~(-22.8, -5.8) at 180.
    assert math.hypot(x + 22.8, y - (35.2 - 41)) < 3
    assert abs(((heading - 180) + 180) % 360 - 180) < 2


def test_never_negative_distance(settings):
    r = route_from(Movement(type="reverse", distance_cm=-20, target_heading=0, speed=40))
    assert body(generate_route_code(r, settings).code)[1] == "await drive(20, -40, 0)"


def test_slow_flag_uses_slow_approach(settings):
    r = route_from(Movement(type="forward", distance_cm=12.5, target_heading=-30, speed=20, slow=True))
    assert body(generate_route_code(r, settings).code)[1] == "await drive(12.5, 20, -30, slow=True)"


def test_heading_over_180_is_normalised(settings):
    r = route_from(Movement(type="forward", distance_cm=10, target_heading=270, speed=20))
    assert body(generate_route_code(r, settings).code)[1] == "await drive(10, 20, -90)"


def test_turns_across_the_wrap_take_the_recorded_direction(settings):
    # Recorded +20 degrees clockwise from 170 to 190: must not spin -340 (K001).
    r = route_from(
        Movement(type="pivot_right", target_heading=170, speed=30, start_heading=0, end_heading=170),
        Movement(type="pivot_right", target_heading=190, speed=30, start_heading=170, end_heading=190),
    )
    assert body(generate_route_code(r, settings).code)[1:] == ["await turn(170, 170, 30)", "await turn(-170, 20, 30)"]
    result = run(r, settings)
    assert abs(result["final"][2] - 190) < 2  # continuous simulator heading: no extra revolution


def test_turn_longer_than_half_a_circle_keeps_direction(settings):
    r = route_from(Movement(type="pivot_left", target_heading=90, speed=30, start_heading=0, end_heading=-270))
    assert body(generate_route_code(r, settings).code)[1] == "await turn(90, -270, 30)"
    assert abs(run(r, settings)["final"][2] + 270) < 2


def test_edited_turn_target_turns_short_way_from_planned_heading(settings):
    r = route_from(Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0, end_heading=90))
    r.update(0, {"target_heading": 45})
    assert body(generate_route_code(r, settings).code)[1] == "await turn(45, 45, 30)"


def test_arcs_use_both_wheel_distances_and_signed_sweep(settings):
    r = route_from(
        Movement(type="arc_fwd_left", distance_cm=6.3, right_cm=15.8, speed=30, start_heading=0,
                 end_heading=-40, target_heading=-40),
        Movement(type="arc_rev_right", distance_cm=12, right_cm=4.8, speed=25, start_heading=-40,
                 end_heading=-70, target_heading=-70))
    gen = generate_route_code(r, settings)
    assert body(gen.code)[1:] == ["await arc(6.3, 15.8, 30, -40, -40)", "await arc(12, 4.8, -25, -70, -30)"]
    assert gen.arcs == 2
    assert abs(run(r, settings)["final"][2] + 70) < 5  # gyro steers inconsistent wheel data towards the target


def test_full_circle_arc_keeps_winding(settings):
    # B031: a 360.4 degree arc ending near its start must not become a long straight.
    r = route_from(Movement(type="arc_fwd_left", distance_cm=20, right_cm=90, start_heading=0,
                            end_heading=-360.4, target_heading=-0.4, speed=30))
    x, y, heading = run(r, settings)["final"]
    assert math.hypot(x, y) < 5 and heading < -350


def test_attachments_capture_run_start_and_move_with_failure_check(settings):
    settings.section("attachments")["att_max_deg"] = 500  # B007: calibration reaches export
    r = route_from(
        Movement(type="forward", distance_cm=20, speed=30),
        Movement(type="attachment", port="C", position=198, speed=60),
        Movement(type="attachment", port="D", position=-90, speed=40),
    )
    settings.data.pop("startup")
    text = generate_route_code(r, settings).code
    assert body(text) == ["await reset_gyro()", "_attachment_origins[ATTACHMENT_1] = motor.relative_position(ATTACHMENT_1)",
                          "_attachment_origins[ATTACHMENT_2] = motor.relative_position(ATTACHMENT_2)", "await drive(20, 30, 0)",
                          "if not await attachment(ATTACHMENT_1, ATT1_SIGN, 198, 60):",
                          "raise RuntimeError('Attachment movement #2 did not reach its position')",
                          "if not await attachment(ATTACHMENT_2, ATT2_SIGN, -90, 40):",
                          "raise RuntimeError('Attachment movement #3 did not reach its position')"]
    assert "ATT_MAX_DEG = 500" in text
    observed = observe_replay(text, settings, initial_positions={2: 720, 3: -360})
    assert_attachment_path(observed, 2, [198])
    assert_attachment_path(observed, 3, [-90])


def test_long_attachment_move_is_not_truncated(settings):
    # B003: 1800 degrees at 40 % used to stop at a fixed 3 s timeout.
    r = route_from(Movement(type="attachment", port="C", position=1800, speed=40),
                   Movement(type="forward", distance_cm=5, speed=30))
    observed = observe_replay(build_program(r, settings).text, settings, initial_positions={2: 720})
    assert_attachment_path(observed, 2, [1800])  # inverted: raw shaft reaches -1080, then returns to +720
    assert observed.returned_at > 3
    assert observed.runtime.physics.y == pytest.approx(5, abs=.5)


def test_stalled_attachment_aborts_and_stops(settings):
    r = route_from(Movement(type="attachment", port="C", position=90, speed=40),
                   Movement(type="forward", distance_cm=30, speed=30))
    text = "import motor\nmotor.run = lambda *args, **kwargs: None\n" + build_program(r, settings).text
    result = simulate_program(text, settings)
    assert result["status"] == "error" and "did not reach" in result["error"]
    assert result["final"][1] < 1  # the drive after the failed attachment never started


def test_blocked_drive_ends_movement_and_stops_motors(settings):
    # B002: a stalled drive must not loop forever with motors applied.
    r = route_from(Movement(type="forward", distance_cm=30, speed=30),
                   Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0, end_heading=90))
    text = build_program(r, settings).text.replace(
        "def tank(left, right):\n", "def tank(left, right):\n    return\n", 1)
    result = simulate_program(text, settings, limit_s=30)
    assert result["status"] == "finished", result["error"]
    assert result["seconds"] < 30
    assert any("stalled" in line for line in result["console"])


def test_low_speed_requests_are_not_exceeded(settings):
    # B004/B005: slow approach and minimum turn speed never exceed the request.
    text = build_program(route_from(Movement(type="forward", distance_cm=5, speed=5, slow=True),
                                    Movement(type="pivot_right", target_heading=20, speed=2,
                                             start_heading=0, end_heading=20)), settings).text
    assert "floor = min(MIN_DRIVE_DPS, peak)" in text and "floor = min(MIN_TURN_DPS, peak)" in text
    assert "limit = peak * SLOW_FACTOR if slow" in text
    run(route_from(Movement(type="pivot_right", target_heading=20, speed=2, start_heading=0, end_heading=20)), settings)


def test_speed_above_max_warns(settings):
    settings.validated_update({"calibration": {"MAX_DRIVE_PCT": 75}})
    r = route_from(Movement(type="forward", distance_cm=10, speed=80))
    assert any("MAX_DRIVE_PCT" in w for w in generate_route_code(r, settings).warnings)


def test_settle_and_gyro_reset_options(settings):
    settings.section("codegen").update(settle_ms=150, reset_gyro_at_start=False)
    lines = body(generate_route_code(example_route(), settings).code)
    assert lines[0] == "await drive(35.2, 30, 0)"
    assert lines.count("await runloop.sleep_ms(150)") == 4


@pytest.mark.parametrize("name", ["main", "drive", "turn", "time", "port", "int", "print"])
def test_route_function_name_never_shadows_program_names(settings, name):
    # B030
    settings.section("codegen")["function_name"] = name
    gen = generate_route_code(example_route(), settings)
    assert gen.function_name != name and gen.function_name.startswith(name)
    run(example_route(), settings)


def test_route_name_metadata_cannot_inject_code(settings):
    # B035: names are single escaped comment lines.
    r = example_route()
    r.name = "x\u2028print('INJECTED')"
    text = build_program(r, settings).text
    assert "print('INJECTED')" not in [line.strip() for line in text.splitlines()]
    assert "INJECTED" not in "".join(simulate_program(text, settings)["console"])


def test_export_report_describes_settings(settings):
    settings.data["hub"]["left_inverted"] = True
    report = build_program(example_route(), settings).report
    assert report[0] == "wheels: left F, right E (left inverted)"
    assert "DEG_PER_CM 18.95" in report[2]


def test_mismatched_attachment_port_is_rejected(settings):
    r = route_from(Movement(type="attachment", port="A", position=90, speed=40))
    with pytest.raises(ValueError, match="attachment ports"):
        build_program(r, settings)


@pytest.mark.parametrize("movement", [
    Movement(type="forward", distance_cm=1e308, speed=30),
    Movement(type="arc_fwd_left", distance_cm=1, right_cm=2e5, speed=30),
    Movement(type="attachment", port="C", position=10 ** 7, speed=30),
])
def test_unrepresentable_commands_are_rejected(settings, movement):
    # B006: values that cannot become exact hub commands fail before export.
    with pytest.raises(ValueError, match="too large"):
        build_program(route_from(movement), settings)


@pytest.mark.parametrize("pivot", ["pivot_right", "pivot_left"])
def test_pivot_after_drive_does_not_carry_the_robot_forward(settings, pivot):
    # Each movement waits for the wheels to stop before the next one starts.
    drive_only = run(route_from(Movement(type="forward", distance_cm=30, speed=25)), settings)["final"]
    heading = 90 if pivot == "pivot_right" else -90
    both = run(route_from(Movement(type="forward", distance_cm=30, speed=25),
                          Movement(type="pivot_right" if heading > 0 else "pivot_left", target_heading=heading,
                                   speed=15, start_heading=0, end_heading=heading)), settings)["final"]
    assert math.hypot(both[0] - drive_only[0], both[1] - drive_only[1]) < 0.1
    assert abs(both[2] - heading) < 1.5
