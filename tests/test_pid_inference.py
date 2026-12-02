"""Python 3 / pytest: automatic PID contracts without importing submitted source."""
from pathlib import Path

import pytest

from app.code_generator import disable_top_level_calls, generate_route_code, patch_constants
from app.pid_inference import infer_pid_setup
from app.pid_profile import DEFAULT_PID, analyze_source, validate_profile
from app.route_model import Movement, Route


ROOT = Path(__file__).resolve().parents[1]


CUSTOM = '''
from hub import port as socket, motion_sensor as imu
import motor as motors
import motor_pair as wheels
MAX_DEG = 1000
DEG_PER_CM = 20
MAX_DRIVE_PCT = 45
LEFT_PORT = socket.B
RIGHT_PORT = socket.A
wheels.pair(wheels.PAIR_1, LEFT_PORT, RIGHT_PORT)

def read_heading():
    return -imu.tilt_angles()[0] / 10

def zero_heading():
    imu.reset_yaw(0)

def drive_straight(velocity, cm, target=0, /, *, timeout_ms=4000):
    while abs(motors.relative_position(LEFT_PORT)) < cm * DEG_PER_CM:
        wheels.move_tank(wheels.PAIR_1, velocity, velocity)

def turn_to(velocity, angle, direction='right'):
    while abs(angle - read_heading()) > 1:
        wheels.move_tank(wheels.PAIR_1, velocity, -velocity)

def initialize():
    zero_heading()

def mission():
    drive_straight(200, 40)

def launch():
    mission()

initialize()
launch()
'''


def assert_ready(result):
    assert result["ready"], result["issues"]
    assert not result["issues"]
    profile = result["values"]["pid"]
    assert validate_profile(profile) == profile
    assert set(result["values"]) == {"pid", "calibration", "attachments", "simulator"}
    assert len(set(profile["source_ports"].values())) == 4
    assert not any(key.endswith("_port") for key in result["values"]["attachments"])
    return profile


@pytest.mark.parametrize("path,unit,left,right,startup", [
    ("hub/robot_pid.py", "cm", "F", "E", ["run5"]),
    ("hub/examples/blocks_pid.py", "degrees", "B", "A", []),
])
def test_provided_pids_are_ready_without_configuration(path, unit, left, right, startup):
    source = (ROOT / path).read_text()
    result = infer_pid_setup(source)
    profile = assert_ready(result)
    assert set(result["analysis"]) == set(analyze_source(source))
    assert profile["source"] == source
    assert profile["distance_unit"] == unit
    assert profile["speed_unit"] == "percent"
    assert profile["turn_mode"] == "absolute"
    assert profile["startup_calls"] == startup
    assert profile["source_ports"] == {"left": left, "right": right, "attachment_1": "C", "attachment_2": "D"}
    assert profile["functions"] == DEFAULT_PID["functions"]
    assert profile["constants"] == {}
    assert result["values"]["calibration"]["DEG_PER_CM"] == 18.95
    assert result["values"]["attachments"] == {"att_max_deg": 1000}
    assert any("Confirm the actual desired motor ports" in n for n in result["notes"])
    if unit == "degrees":
        assert result["analysis"]["constants"]["KP_REVERSE"] == 0.7
        assert result["values"]["calibration"]["KP_DRIVE"] == 2


def test_reordered_positional_only_and_keyword_only_arguments_generate_correct_calls(settings):
    result = infer_pid_setup(CUSTOM)
    profile = assert_ready(result)
    assert profile["arguments"]["drive"] == ["speed", "distance", "heading", "timeout"]
    assert profile["arguments"]["turn"] == ["speed", "heading", "direction"]
    assert profile["distance_unit"] == "cm"
    assert profile["speed_unit"] == "dps"
    assert profile["turn_mode"] == "absolute"
    assert profile["startup_calls"] == ["launch"]
    assert profile["functions"]["slow_drive"] == ""
    settings.data["pid"] = profile
    settings.cal.update(result["values"]["calibration"])
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    route = Route("Inferred")
    route.add(Movement(type="forward", distance_cm=10, speed=20, target_heading=30))
    route.add(Movement(type="pivot_left", start_heading=30, end_heading=-20, target_heading=-20, speed=10))
    code = generate_route_code(route, settings).code
    assert "drive_straight(200, 10, 30, timeout_ms=4000)" in code
    assert "turn_to(100, -20, 'left')" in code
    patched, report = disable_top_level_calls(CUSTOM, profile["startup_calls"])
    assert "\ninitialize()\n" in patched
    assert "disabled" in patched and report


def test_custom_callable_alias_maps_underlying_stable_definition():
    source = CUSTOM.replace("drive_straight", "sail") + "\ngyroDrive = sail\n"
    result = infer_pid_setup(source)
    profile = assert_ready(result)
    assert profile["functions"]["drive"] == "sail"
    assert profile["name"] == "sail PID"
    assert profile["startup_calls"] == ["launch"]


def test_arithmetic_aliases_custom_constants_and_metadata_are_from_input(settings):
    source = CUSTOM.replace("MAX_DEG = 1000", "BASE = 500\nMAX_DEG = BASE * 2")
    source = source.replace("DEG_PER_CM = 20", "from math import pi as PI\nWHEEL_CM = 6\nDEG_PER_CM = 360 / (PI * WHEEL_CM)")
    source += '''
PID_NAME = 'My calculated PID'
GAIN = 2 ** 3 / 4
KP_DRIVE = GAIN
KI_DRIVE = 0.125 * 2
ATT_MAX_DEG = MAX_DEG - 100
TRACK_WIDTH_CM = 10 + 1.25
CUSTOM_NEGATIVE = -(GAIN + 0.75)
DRIVE_DISTANCE_UNIT = 'cm'
SPEED_UNIT = 'dps'
TURN_MODE = 'absolute'
'''
    result = infer_pid_setup(source)
    profile = assert_ready(result)
    assert profile["name"] == "My calculated PID"
    assert profile["source"] == source
    assert profile["constants"] == {}
    assert result["analysis"]["constants"]["CUSTOM_NEGATIVE"] == -2.75
    assert result["values"]["calibration"]["DEG_PER_CM"] == pytest.approx(19.098593171)
    assert result["values"]["calibration"]["KP_DRIVE"] == 2
    assert result["values"]["calibration"]["KI_DRIVE"] == 0.25
    assert result["values"]["attachments"] == {"att_max_deg": 900}
    assert result["values"]["simulator"] == {"track_cm": 11.25}
    settings.data["pid"] = profile
    settings.cal.update(result["values"]["calibration"])
    settings.section("attachments").update(result["values"]["attachments"])
    patched, _ = patch_constants(source, settings)
    assert "CUSTOM_NEGATIVE = -(GAIN + 0.75)" in patched
    assert "MAX_DEG = 1000" in patched
    assert "KP_DRIVE = 2.0" in patched


@pytest.mark.parametrize("expression", [
    "angle - (read_heading() - initial)",
    "(initial + angle) - read_heading()",
])
def test_relative_turn_error_forms(expression):
    source = CUSTOM.replace("def turn_to(velocity, angle, direction='right'):\n", "def turn_to(velocity, angle, direction='right'):\n    initial = read_heading()\n")
    source = source.replace("angle - read_heading()", expression)
    profile = assert_ready(infer_pid_setup(source))
    assert profile["turn_mode"] == "relative"


def test_relative_turn_after_zeroing_the_gyro():
    source = CUSTOM.replace("def turn_to(velocity, angle, direction='right'):\n", "def turn_to(velocity, angle, direction='right'):\n    zero_heading()\n")
    assert assert_ready(infer_pid_setup(source))["turn_mode"] == "relative"


def test_distance_rotations_against_raw_encoder():
    source = CUSTOM.replace("velocity, cm, target", "velocity, rotations, target").replace("cm * DEG_PER_CM", "rotations * 360")
    assert assert_ready(infer_pid_setup(source))["distance_unit"] == "rotations"


def test_optional_unrecognized_trailing_parameters_preserve_defaults():
    source = CUSTOM.replace("target=0, /, *, timeout_ms=4000", "target=0, quiet=True, timeout=4000")
    assert assert_ready(infer_pid_setup(source))["arguments"]["drive"] == ["speed", "distance", "heading"]


def test_required_parameter_after_unmapped_default_is_not_guessed():
    source = CUSTOM.replace("target=0, /, *, timeout_ms=4000", "target=0, quiet=True, *, tuning_mode")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("tuning_mode" in issue for issue in result["issues"])


def test_missing_source_roles_receive_unique_unused_placeholders():
    source = CUSTOM.replace("LEFT_PORT = socket.B", "LEFT_PORT = socket.C").replace("RIGHT_PORT = socket.A", "RIGHT_PORT = socket.D")
    result = infer_pid_setup(source)
    profile = assert_ready(result)
    assert profile["source_ports"]["left"] == "C"
    assert profile["source_ports"]["right"] == "D"
    assert profile["source_ports"]["attachment_1"] not in "CD"
    assert profile["source_ports"]["attachment_2"] not in "CD"
    assert len([n for n in result["notes"] if "placeholder" in n]) == 2
    assert result["analysis"]["source_ports"] == {"left": "C", "right": "D"}


def test_startup_aliases_and_async_runner_preserve_independent_setup():
    source = CUSTOM.replace("\nlaunch()\n", "\nimport runloop\nentry = launch\nif __name__ == '__main__':\n    runloop.run(entry())\n")
    profile = assert_ready(infer_pid_setup(source))
    assert profile["startup_calls"] == ["launch"]
    patched, _ = disable_top_level_calls(source, profile["startup_calls"])
    assert "\ninitialize()\n" in patched
    assert "runloop.run(entry())" not in patched


@pytest.mark.parametrize("tail", [
    "callbacks = [launch]\ncallbacks[0]()\n",
    "initialize(launch())\n",
    "while True:\n    launch()\n",
    "runloop.run(launch)\n",
])
def test_unsupported_startup_dispatch_is_actionable(tail):
    result = infer_pid_setup(CUSTOM.replace("\nlaunch()\n", "\n") + tail)
    assert not result["ready"]
    assert any("startup" in issue.lower() for issue in result["issues"])


@pytest.mark.parametrize("source", ["", " ", "def broken(:", "def mystery(a,b,c):\n    return a\n", "x = 1\n", 42])
def test_malformed_or_uninferrable_source_returns_the_contract(source):
    result = infer_pid_setup(source)
    assert set(result) == {"analysis", "values", "ready", "issues", "notes"}
    assert not result["ready"] and result["issues"]
    assert result["values"]["pid"]["constants"] == {}


@pytest.mark.parametrize("change", [
    "DEG_PER_CM = opaque()", "DEG_PER_CM = 2 ** 1000000000",
    "DEG_PER_CM = 1 / 0", "DEG_PER_CM = float('nan')",
])
def test_unresolved_calibration_is_not_replaced_with_old_defaults(change):
    result = infer_pid_setup(CUSTOM.replace("DEG_PER_CM = 20", change))
    assert not result["ready"]
    assert "DEG_PER_CM" not in result["values"]["calibration"]
    assert any("DEG_PER_CM" in issue for issue in result["issues"])


def test_input_is_never_executed_even_when_it_has_top_level_side_effects(tmp_path):
    marker = tmp_path / "must-not-exist"
    malicious = f"\n__import__('pathlib').Path({str(marker)!r}).write_text('executed')\nraise RuntimeError('never execute')\n"
    profile = assert_ready(infer_pid_setup(CUSTOM + malicious))
    assert malicious in profile["source"]
    assert not marker.exists()


def test_two_calls_are_fresh_and_do_not_mutate_defaults():
    first = assert_ready(infer_pid_setup(CUSTOM))
    first["constants"]["OLD_GAIN"] = 999
    first["arguments"]["drive"].clear()
    second = assert_ready(infer_pid_setup(CUSTOM))
    assert second["constants"] == {}
    assert second["arguments"]["drive"]
    assert DEFAULT_PID["arguments"]["drive"] == ["distance", "speed", "heading"]


def test_conflicting_metadata_and_mixed_speed_contracts_are_rejected():
    result = infer_pid_setup(CUSTOM + "\nDRIVE_DISTANCE_UNIT = 'rotations'\n")
    assert not result["ready"]
    assert any("contradicts" in issue for issue in result["issues"])
    source = CUSTOM.replace("velocity, -velocity", "MAX_DEG * velocity / 100, -MAX_DEG * velocity / 100")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("mixes incompatible speed" in issue for issue in result["issues"])


@pytest.mark.parametrize("mutation", [
    "drive_straight = 5\n", "if True:\n    DEG_PER_CM = 99\n",
    "DRIVE_DISTANCE_UNIT = 'meters'\n",
])
def test_unstable_function_calibration_and_bad_metadata_fail(mutation):
    result = infer_pid_setup(CUSTOM + mutation)
    assert not result["ready"]
    assert result["issues"]


def test_huge_integer_and_shared_alias_graph_are_bounded():
    source = CUSTOM + "\nHUGE = " + "9" * 400 + "\n"
    result = infer_pid_setup(source)
    assert_ready(result)
    assert "HUGE" not in result["analysis"]["constants"]
    source += "BASE0 = 1\n" + "".join(f"BASE{i} = BASE{i-1} + BASE{i-1}\n" for i in range(1, 31))
    assert_ready(infer_pid_setup(source))


def test_equal_function_aliases_are_ambiguous():
    source = CUSTOM + "\ndef gyroDrive(speed, distance, target):\n    pass\ndef gyro_drive(speed, distance, target):\n    pass\n"
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("equally plausible" in issue for issue in result["issues"])


def test_conditional_distance_conventions_are_not_collapsed():
    source = CUSTOM.replace("while abs(motors.relative_position(LEFT_PORT)) < cm * DEG_PER_CM:",
                            "total = cm\n    if unknown_mode:\n        total = cm * DEG_PER_CM\n    while abs(motors.relative_position(LEFT_PORT)) < total:")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("mixes incompatible distance" in issue for issue in result["issues"])


def test_unknown_external_movement_helper_is_not_inferred_from_parameter_names():
    source = CUSTOM.replace("while abs(motors.relative_position(LEFT_PORT)) < cm * DEG_PER_CM:\n        wheels.move_tank(wheels.PAIR_1, velocity, velocity)",
                            "external_driver(cm, velocity, target)")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("opaque helper" in issue for issue in result["issues"])


def test_renamed_delegation_and_removed_comments_preserve_degree_inference():
    import ast

    source = (ROOT / "hub/examples/blocks_pid.py").read_text().replace("_drive_degrees", "_internal_movement")
    source = ast.unparse(ast.parse(source))
    assert assert_ready(infer_pid_setup(source))["distance_unit"] == "degrees"
