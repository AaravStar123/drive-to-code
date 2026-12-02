# Python 3.11+; tests/test_blocks_pid_example.py; offline screenshot-controller checks.
from pathlib import Path
import math

import pytest

from app.code_generator import build_program
from app.pid_profile import analyze_source
from app.route_model import Movement, Route
from app.spike_sim_runtime import RobotPhysics, SpikeRuntime, VirtualClock, simulate_program

SOURCE = (Path(__file__).resolve().parents[1] / "hub/examples/blocks_pid.py").read_text()


def profile(settings):
    analysis = analyze_source(SOURCE)
    settings.validated_update({
        "pid": {"source": SOURCE, "name": "Blocks P controller", "distance_unit": "degrees",
                "source_ports": analysis["source_ports"], "startup_calls": []},
        "hub": {"left_port": "B", "right_port": "A"},
        "calibration": {k: v for k, v in analysis["constants"].items() if k in settings.cal},
        "attachments": {"att_max_deg": analysis["constants"]["ATT_MAX_DEG"]},
    })


def test_literal_values_and_motor_roles_are_detected(settings):
    info = analyze_source(SOURCE)
    assert info["constants"]["KP_DRIVE"] == 2.0
    assert info["constants"]["KP_REVERSE"] == 0.7
    assert info["constants"]["STOP_EARLY_DEG"] == 0
    assert info["source_ports"] == {"left": "B", "right": "A", "attachment_1": "C", "attachment_2": "D"}
    assert info["startup_calls"] == []
    profile(settings)


def test_downloadable_profile_configures_units_ports_and_extracted_values(settings):
    from app.example_profiles import blocks_profile
    settings.validated_update(blocks_profile())
    assert settings.section("pid")["distance_unit"] == "degrees"
    assert settings.cal["KP_DRIVE"] == 2.0
    assert settings.section("hub")["left_port"] == "B"
    assert settings.section("pid")["source"] == SOURCE


@pytest.mark.parametrize("call,sign", [("Forward(360, 25)", 1), ("Backward(360, 25)", -1)])
def test_block_wrappers_move_full_distance_and_stop(settings, call, sign):
    profile(settings)
    result = simulate_program(SOURCE + "\n" + call, settings)
    assert result["status"] == "finished", result
    assert abs(result["final"][1] - sign * 360 / settings.cal["DEG_PER_CM"]) < 1.0


def test_short_request_is_not_discarded(settings):
    profile(settings)
    result = simulate_program(SOURCE + "\nForward(30, 10)", settings)
    assert result["status"] == "finished", result
    assert result["final"][1] > 1


def test_generated_route_uses_degrees_and_absolute_headings(settings):
    profile(settings)
    route = Route()
    route.add(Movement(type="forward", distance_cm=10, speed=20))
    route.add(Movement(type="pivot_right", target_heading=90, end_heading=90, speed=15))
    route.add(Movement(type="reverse", distance_cm=5, target_heading=90, start_heading=90, end_heading=90, speed=20))
    route.add(Movement(type="attachment", port="C", position=120, speed=30))
    program = build_program(SOURCE, route, settings)
    assert "gyroDrive(189.5, 20, 0)" in program.text
    result = simulate_program(program.text, settings)
    assert result["status"] == "finished", result
    assert abs(result["final"][2] - 90) < 2
    assert abs(result["final"][0] + 5) < 1.5
    assert abs(result["final"][1] - 10) < 1.5


@pytest.mark.parametrize("kind,sign", [("arc_fwd_right", 1), ("arc_rev_right", -1)])
def test_example_supports_generated_arc_helper(settings, kind, sign):
    profile(settings)
    target = sign * math.degrees((15 - 6) / settings.section("simulator")["track_cm"])
    route = Route()
    route.add(Movement(type=kind, distance_cm=15, right_cm=6, target_heading=target, end_heading=target, speed=20))
    result = simulate_program(build_program(SOURCE, route, settings).text, settings)
    assert result["status"] == "finished", result
    assert abs(result["final"][2] - target) < 3


def test_long_attachment_move_and_stall_cleanup(settings):
    profile(settings)
    result = simulate_program(SOURCE + "\nattachmentTo(port.C, 1800, 40)\nprint(motor.relative_position(port.C))", settings)
    assert result["status"] == "finished", result
    assert abs(int(result["console"][-1]) - 1800) <= 3
    physics = RobotPhysics(left_port=1, right_port=0)
    physics._step = lambda dt: None
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=5))
    with pytest.raises(RuntimeError, match="progress"):
        runtime.run_source(SOURCE + "\nattachmentTo(port.C, 1800, 40)")
    assert physics.attach[2]["vel"] == 0


@pytest.mark.parametrize("speed", [25, -25])
def test_heading_correction_reduces_positive_yaw_in_both_directions(speed):
    physics = RobotPhysics(heading=10, left_port=1, right_port=0)
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=10))
    runtime.run_source(SOURCE + f"\ngyroDrive(360, {speed}, 0)")
    assert abs(physics.heading) < 3
    assert physics.target == [0, 0]


def test_stalled_drive_raises_and_stops_motors():
    physics = RobotPhysics(left_port=1, right_port=0)
    physics._step = lambda dt: None
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=5))
    with pytest.raises(RuntimeError, match="progress"):
        runtime.run_source(SOURCE + "\ngyroDrive(360, 25, 0)")
    assert physics.target == [0, 0]


def test_turn_across_yaw_wrap_takes_short_path():
    physics = RobotPhysics(heading=170, left_port=1, right_port=0)
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=10))
    runtime.run_source(SOURCE + "\ndoubleTurn(-170, right, 15)")
    assert abs(physics.heading - 190) < 2
