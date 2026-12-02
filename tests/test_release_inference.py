"""Python 3 / pytest: offline pre-push PID inference regression contracts."""
import ast
from pathlib import Path

import pytest

from app.code_generator import disable_top_level_calls, generate_route_code
from app.pid_inference import infer_pid_setup
from app.route_model import Movement, Route
from tests.test_pid_inference import CUSTOM, assert_ready

PAIR = "wheels.pair(wheels.PAIR_1, LEFT_PORT, RIGHT_PORT)"
DRIVE_LOOP = "while abs(motors.relative_position(LEFT_PORT)) < cm * DEG_PER_CM:"
TURN = "def turn_to(velocity, angle, direction='right'):\n"


def reverse_code(source, settings):
    result = infer_pid_setup(source)
    settings.data["pid"] = assert_ready(result)
    settings.cal.update(result["values"]["calibration"])
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    route = Route("Offline reverse")
    route.add(Movement(type="reverse", distance_cm=10, speed=20))
    return generate_route_code(route, settings).code


def test_canonical_definition_replaces_earlier_alias(settings):
    source = CUSTOM.replace("drive_straight", "sail") + """
gyroDrive = sail
def gyroDrive(speed, distance, target=0):
    while abs(motors.relative_position(LEFT_PORT)) < distance * DEG_PER_CM:
        wheels.move_tank(wheels.PAIR_1, speed / 2, speed / 2)
"""
    profile = assert_ready(infer_pid_setup(source))
    assert profile["functions"]["drive"] == "gyroDrive"
    assert profile["startup_calls"] == ["launch"]
    assert "gyroDrive(-200, 10, 0)" in reverse_code(source, settings)


def test_alias_to_old_definition_is_not_retargeted_to_new_definition():
    source = CUSTOM.replace("drive_straight", "sail") + """
gyroDrive = sail
def sail(speed, distance, target=0):
    pass
"""
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("identity" in issue for issue in result["issues"])


@pytest.mark.parametrize("tail,expected", [
    ("go = launch\ngo()\ngo = initialize\ngo()", ["launch"]),
    ("go = initialize\ngo()\ngo = launch\nnext_go = go\nnext_go()", ["launch"]),
    ("if __name__ == '__main__':\n    go = launch\n    go()", ["launch"]),
    ("if condition:\n    go = launch\nelse:\n    go = launch\ngo()", ["launch"]),
])
def test_startup_aliases_follow_each_call_site(tail, expected):
    source = CUSTOM.replace("\nlaunch()\n", "\n") + tail + "\nKEEP = 42\n"
    profile = assert_ready(infer_pid_setup(source))
    assert profile["startup_calls"] == expected
    patched, report = disable_top_level_calls(source, expected)
    assert report and "KEEP = 42" in patched and "initialize()" in patched


@pytest.mark.parametrize("tail", [
    "go = launch\nif condition:\n    go = initialize\ngo()",
    "for _ in [0]:\n    go = launch\ngo()",
    "class Boot:\n    launch()",
    "wheels.move_tank(wheels.PAIR_1, 100, 100)",
])
def test_ambiguous_or_computed_startup_is_rejected(tail):
    result = infer_pid_setup(CUSTOM.replace("\nlaunch()\n", "\n") + tail + "\n")
    assert not result["ready"]
    assert any("startup" in issue.lower() for issue in result["issues"])


@pytest.mark.parametrize("conversion,unit", [
    ("cm *= DEG_PER_CM", "cm"),
    ("cm *= 360", "rotations"),
])
def test_augmented_distance_conversion_is_applied(conversion, unit, settings):
    source = CUSTOM.replace(DRIVE_LOOP, conversion + "\n    " + DRIVE_LOOP.replace("cm * DEG_PER_CM", "cm"))
    assert assert_ready(infer_pid_setup(source))["distance_unit"] == unit
    code = reverse_code(source, settings)
    if unit == "cm":
        assert "drive_straight(-200, 10, 0, timeout_ms=4000)" in code
    else:
        call = next(node for node in ast.walk(ast.parse(code)) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "drive_straight")
        assert ast.literal_eval(call.args[1]) == pytest.approx(200 / 360, abs=1e-6)


@pytest.mark.parametrize("conversion", ["velocity *= MAX_DEG / 100", "velocity *= MAX_DEG\n    velocity /= 100"])
def test_augmented_percent_scaling_is_applied(conversion, settings):
    source = CUSTOM.replace("    " + DRIVE_LOOP, "    " + conversion + "\n    " + DRIVE_LOOP)
    source = source.replace(TURN, TURN + "    " + conversion + "\n")
    assert assert_ready(infer_pid_setup(source))["speed_unit"] == "percent"
    assert "drive_straight(-20, 10, 0, timeout_ms=4000)" in reverse_code(source, settings)


@pytest.mark.parametrize("signature,call", [
    ("distance, factor=DEG_PER_CM", "_encoder_target(cm)"),
    ("distance, /, *, factor=DEG_PER_CM", "_encoder_target(cm)"),
    ("distance, factor=360", "_encoder_target(cm, factor=DEG_PER_CM)"),
])
def test_helper_distance_defaults_and_keyword_overrides(signature, call, settings):
    source = CUSTOM.replace("cm * DEG_PER_CM", call)
    source += f"\ndef _encoder_target({signature}):\n    return distance * factor\n"
    assert assert_ready(infer_pid_setup(source))["distance_unit"] == "cm"
    assert "drive_straight(-200, 10, 0, timeout_ms=4000)" in reverse_code(source, settings)


def test_helper_defaults_capture_definition_time_values():
    source = CUSTOM.replace("cm * DEG_PER_CM", "_encoder_target(cm)") + """
FACTOR = 360
def _encoder_target(distance, factor=FACTOR):
    return distance * factor
FACTOR = 2
"""
    assert assert_ready(infer_pid_setup(source))["distance_unit"] == "rotations"


def test_helper_speed_defaults_propagate_units(settings):
    source = CUSTOM.replace("wheels.move_tank(wheels.PAIR_1, velocity,", "wheels.move_tank(wheels.PAIR_1, _velocity(velocity),")
    source = source.replace(", velocity)", ", _velocity(velocity))").replace(", -velocity)", ", -_velocity(velocity))")
    source += "\ndef _velocity(value, *, maximum=MAX_DEG, divisor=100):\n    return value * maximum / divisor\n"
    assert assert_ready(infer_pid_setup(source))["speed_unit"] == "percent"
    assert "drive_straight(-20, 10, 0, timeout_ms=4000)" in reverse_code(source, settings)


@pytest.mark.parametrize("helper", [
    "def _encoder_target(distance, factor=unknown()):\n    return distance * factor\n",
    "def _encoder_target(distance, factor):\n    return distance * factor\n",
])
def test_unresolved_or_missing_helper_default_is_not_guessed(helper):
    source = CUSTOM.replace("cm * DEG_PER_CM", "_encoder_target(cm)") + "\n" + helper
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("helper" in issue for issue in result["issues"])


@pytest.mark.parametrize("prepare", [
    "def prepare_turn():\n    zero_heading()\n",
    "def prepare_turn():\n    _zero()\ndef _zero():\n    zero_heading()\n",
    "def prepare_turn(value=0):\n    imu.reset_yaw(value)\n",
])
def test_delegated_reset_establishes_relative_turn(prepare):
    source = CUSTOM.replace(TURN, TURN + "    prepare_turn()\n") + "\n" + prepare
    assert assert_ready(infer_pid_setup(source))["turn_mode"] == "relative"


def test_conditional_delegated_reset_is_ambiguous():
    source = CUSTOM.replace(TURN, TURN + "    prepare_turn()\n")
    source += "\ndef prepare_turn():\n    if condition:\n        zero_heading()\n"
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("incompatible turn mode" in issue for issue in result["issues"])


def test_reset_after_turn_error_does_not_relabel_previous_evidence():
    source = CUSTOM.replace("velocity, -velocity)\n", "velocity, -velocity)\n    zero_heading()\n")
    assert assert_ready(infer_pid_setup(source))["turn_mode"] == "absolute"


@pytest.mark.parametrize("write", [
    "if True:\n    BASE = 20", "if condition:\n    BASE = 20", "BASE += 10",
    "BASE, other = values", "import math as BASE", "del BASE",
])
def test_unsupported_constant_write_invalidates_subsequent_dependencies(write):
    source = CUSTOM.replace("DEG_PER_CM = 20", f"BASE = 10\n{write}\nDERIVED = BASE * 2\nDEG_PER_CM = DERIVED")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert "DEG_PER_CM" not in result["values"]["calibration"]
    assert "DERIVED" not in result["analysis"]["constants"]
    assert any("DEG_PER_CM" in issue for issue in result["issues"])


def test_earlier_captured_constant_survives_later_dependency_rebinding():
    source = CUSTOM.replace("DEG_PER_CM = 20", "BASE = 10\nDEG_PER_CM = BASE * 2\nif condition:\n    BASE = 20")
    result = infer_pid_setup(source)
    assert_ready(result)
    assert result["values"]["calibration"]["DEG_PER_CM"] == 20


@pytest.mark.parametrize("expression", [
    "abs(velocity)", "max(0, velocity)", "min(0, velocity)", "_magnitude(velocity)",
    "velocity if velocity >= 0 else -velocity", "-velocity if velocity < 0 else velocity",
])
def test_sign_erasing_drive_commands_are_rejected(expression):
    source = CUSTOM.replace("velocity, velocity)", f"{expression}, {expression})")
    source += "\ndef _magnitude(value):\n    return abs(value)\n"
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("negative-speed" in issue for issue in result["issues"])


def test_one_sign_erasing_branch_cannot_hide_behind_signed_branch():
    source = CUSTOM.replace("    " + DRIVE_LOOP, "    if condition:\n        velocity = abs(velocity)\n    " + DRIVE_LOOP)
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("negative-speed" in issue for issue in result["issues"])


def test_explicit_sign_times_magnitude_remains_supported():
    source = CUSTOM.replace("    " + DRIVE_LOOP,
                            "    sign = 1 if velocity > 0 else -1\n    magnitude = abs(velocity)\n    " + DRIVE_LOOP)
    source = source.replace("velocity, velocity)", "sign * magnitude, sign * magnitude)")
    assert_ready(infer_pid_setup(source))


def test_conditional_magnitude_restores_the_original_sign():
    source = CUSTOM.replace("    " + DRIVE_LOOP,
                            "    magnitude = abs(velocity)\n    command = magnitude if velocity >= 0 else -magnitude\n    " + DRIVE_LOOP)
    source = source.replace("velocity, velocity)", "command, command)")
    assert_ready(infer_pid_setup(source))


def test_sign_erasing_conditional_assignment_is_rejected():
    source = CUSTOM.replace("    " + DRIVE_LOOP, "    if velocity < 0:\n        velocity = -velocity\n    " + DRIVE_LOOP)
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("negative-speed" in issue for issue in result["issues"])


def test_pairing_uses_binding_at_call_not_final_alias_value():
    source = CUSTOM.replace("LEFT_PORT", "PIN").replace("motors.relative_position(PIN)", "motors.relative_position(socket.B)")
    source = source.replace(PAIR.replace("LEFT_PORT", "PIN"), PAIR.replace("LEFT_PORT", "PIN") + "\nPIN = socket.C")
    result = infer_pid_setup(source)
    profile = assert_ready(result)
    assert profile["source_ports"]["left"] == "B"
    assert result["analysis"]["source_ports"] == {"left": "B", "right": "A"}


@pytest.mark.parametrize("write", [
    "LEFT_PORT = None", "LEFT_PORT += 1", "del LEFT_PORT", "LEFT_PORT, other = choose()",
    "if condition:\n    LEFT_PORT = socket.C", "import math as LEFT_PORT",
])
def test_invalidated_port_alias_is_rejected_at_pairing(write):
    result = infer_pid_setup(CUSTOM.replace(PAIR, write + "\n" + PAIR))
    assert not result["ready"]
    assert any("pairing" in issue for issue in result["issues"])


def test_pairing_before_port_declaration_is_not_repaired_by_future_assignment():
    source = CUSTOM.replace("LEFT_PORT = socket.B\n", "").replace(PAIR, PAIR + "\nLEFT_PORT = socket.B")
    result = infer_pid_setup(source)
    assert not result["ready"]
    assert any("pairing" in issue for issue in result["issues"])


def test_copied_port_binding_survives_original_rebinding():
    source = CUSTOM.replace("LEFT_PORT = socket.B", "PIN = socket.B\nLEFT_PORT = PIN\nPIN = None")
    assert assert_ready(infer_pid_setup(source))["source_ports"]["left"] == "B"


@pytest.mark.parametrize("filename,unit", [("robot_pid.py", "cm"), ("examples/blocks_pid.py", "degrees")])
def test_bundled_profiles_remain_ready_with_source_preserved(filename, unit):
    source = (Path(__file__).resolve().parents[1] / "hub" / filename).read_text()
    profile = assert_ready(infer_pid_setup(source))
    assert profile["source"] == source
    assert profile["distance_unit"] == unit
    assert profile["speed_unit"] == "percent"
    assert profile["turn_mode"] == "absolute"
