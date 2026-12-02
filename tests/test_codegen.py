"""Code generation uses YOUR functions with absolute headings."""
import ast
import hashlib

import pytest

from app.code_generator import build_program, generate_route_code, patch_constants
from app.route_model import Movement, Route
from tests.conftest import PID_PATH


@pytest.fixture(autouse=True)
def legacy_startup(settings):
    """Retain regression coverage for saved settings predating startup profiles."""
    settings.data.pop("startup", None)


def route_from(*moves):
    r = Route("Test route")
    for m in moves:
        r.add(m)
    return r


def body(code):
    tree = ast.parse(code)
    route = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "recorded_run")
    return [ln.strip().split("  #")[0] for ln in code.splitlines()[route.lineno:route.end_lineno]]


def example_route():
    return route_from(
        Movement(type="forward", distance_cm=35.2, target_heading=0, speed=30, start_heading=0, end_heading=0.3),
        Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0.3, end_heading=89.8),
        Movement(type="reverse", distance_cm=22.8, target_heading=90, speed=25, start_heading=89.8, end_heading=90.1),
        Movement(type="pivot_right", target_heading=180, speed=25, start_heading=90.1, end_heading=179.6),
        Movement(type="forward", distance_cm=41.0, target_heading=180, speed=30, start_heading=179.6, end_heading=180),
    )


def test_spec_example(settings):
    gen = generate_route_code(example_route(), settings)
    assert body(gen.code) == [
        "resetGyro()",
        "gyroDrive(35.2, 30, 0)",
        "doubleTurn(90, right, 30)",
        "gyroDrive(22.8, -25, 90)",
        "doubleTurn(180, right, 25)",
        "gyroDrive(41, 30, 180)",
    ]
    assert gen.code.startswith("# Generated")
    assert "def recorded_run():" in gen.code
    # 180 is right on the getYaw() wrap point: the user must be warned
    assert any("near +/-180" in w for w in gen.warnings)


def test_headings_are_absolute_not_relative(settings):
    r = route_from(
        Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0, end_heading=90),
        Movement(type="pivot_right", target_heading=135, speed=30, start_heading=90, end_heading=135),
        Movement(type="pivot_left", target_heading=-45, speed=30, start_heading=135, end_heading=-45),
    )
    lines = body(generate_route_code(r, settings).code)
    assert lines[1:] == ["doubleTurn(90, right, 30)", "doubleTurn(135, right, 30)", "doubleTurn(-45, left, 30)"]


def test_never_negative_distance(settings):
    r = route_from(Movement(type="reverse", distance_cm=-20, target_heading=0, speed=40))
    assert body(generate_route_code(r, settings).code)[1] == "gyroDrive(20, -40, 0)"


def test_slow_flag_uses_gyroDriveSlow(settings):
    r = route_from(Movement(type="forward", distance_cm=12.5, target_heading=-30, speed=20, slow=True))
    assert body(generate_route_code(r, settings).code)[1] == "gyroDriveSlow(12.5, 20, -30)"


def test_heading_over_180_is_normalised(settings):
    r = route_from(Movement(type="forward", distance_cm=10, target_heading=270, speed=20))
    assert body(generate_route_code(r, settings).code)[1] == "gyroDrive(10, 20, -90)"


def test_wrap_problem_is_detected(settings):
    # recorded: +20 degrees clockwise from 170 to 190, but doubleTurn(-170) from 170
    # would spin -340 because the user's turn does not wrap.
    r = route_from(
        Movement(type="pivot_right", target_heading=170, speed=30, start_heading=0, end_heading=170),
        Movement(type="pivot_right", target_heading=190, speed=30, start_heading=170, end_heading=190),
    )
    gen = generate_route_code(r, settings)
    assert "doubleTurn(-170, right, 30)" in gen.code
    assert any("will turn -340" in w for w in gen.warnings)


def test_arcs_use_gyroArc_with_both_wheel_distances(settings, pid_source):
    r = route_from(
        Movement(type="arc_fwd_left", distance_cm=6.3, right_cm=15.8, speed=30, start_heading=0,
                 end_heading=-40, target_heading=-40),
        Movement(type="arc_rev_right", distance_cm=12, right_cm=4.8, speed=25, start_heading=-40,
                 end_heading=-10, target_heading=-10))
    gen = generate_route_code(r, settings)
    assert body(gen.code)[1:] == ["gyroArc(6.3, 15.8, 30, -40, -40)", "gyroArc(12, 4.8, -25, -10, 30)"]
    assert "gyroDrive" not in gen.code          # never silently turned into a straight drive
    assert gen.arcs == 2
    text = build_program(pid_source, r, settings).text
    assert text.count("def gyroArc(leftCm, rightCm, speed, target, sweep=None):") == 1
    assert "def doubleTurn(heading, direction, speed):" in text      # theirs untouched
    compile(text, "x.py", "exec")


def test_no_arc_helper_without_arcs(settings, pid_source):
    text = build_program(pid_source, example_route(), settings).text
    assert "def gyroArc" not in text


def test_attachments_generate_reset_and_attachmentTo(settings, pid_source):
    r = route_from(
        Movement(type="forward", distance_cm=20, speed=30),
        Movement(type="attachment", port="C", position=198, speed=60),
        Movement(type="attachment", port="D", position=-90, speed=40),
    )
    lines = body(generate_route_code(r, settings).code)
    assert lines == ["resetGyro()", "resetAttachment(port.C)", "resetAttachment(port.D)",
                     "gyroDrive(20, 30, 0)", "if (attachmentTo(port.C, 198, 60)) is False:",
                     "raise RuntimeError('Attachment movement #2 failed')",
                     "if (attachmentTo(port.D, -90, 40)) is False:",
                     "raise RuntimeError('Attachment movement #3 failed')"]
    compile(build_program(pid_source, r, settings).text, "x.py", "exec")
    with pytest.raises(ValueError):
        build_program(pid_source.replace("def attachmentTo", "def renamedTo"), r, settings)


def test_speed_above_max_warns(settings):
    r = route_from(Movement(type="forward", distance_cm=10, speed=80))
    assert any("MAX_DRIVE_PCT" in w for w in generate_route_code(r, settings).warnings)


def test_export_keeps_pid_code_and_disables_run5(settings, pid_source):
    before = hashlib.sha256(PID_PATH.read_bytes()).hexdigest()
    res = build_program(pid_source, example_route(), settings)
    text = res.text
    assert "# [disabled by FLL Drive Recorder export] run5()" in text
    assert "\nrun5()" not in text
    assert "def gyroDrive(distance, speed, target):" in text       # their code, unchanged
    assert "drive.pair(drive.PAIR_1, port.F, port.E)" in text
    assert "KP_DRIVE = 14" in text and "DEG_PER_CM = 18.95" in text
    assert text.rstrip().endswith("main()")
    assert "def recorded_run():" in text
    compile(text, "x.py", "exec")
    assert hashlib.sha256(PID_PATH.read_bytes()).hexdigest() == before   # original untouched
    assert res.report == ["disabled top-level call on line 362: run5()"]


def test_export_reports_changed_calibration(settings, pid_source):
    settings.cal["DEG_PER_CM"] = 19.4
    res = build_program(pid_source, example_route(), settings)
    assert "DEG_PER_CM = 19.4    # 360 /" in res.text
    assert any("DEG_PER_CM: 18.95 -> 19.4" in r for r in res.report)
    # the other values are untouched
    _src, rep = patch_constants(pid_source, settings)
    assert len(rep) == 1


def test_export_rejects_missing_functions(settings):
    with pytest.raises(ValueError):
        build_program("def gyroDrive(a,b,c):\n    pass\n", example_route(), settings)
