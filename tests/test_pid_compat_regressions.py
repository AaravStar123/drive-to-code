# Python 3.11+; tests/test_pid_compat_regressions.py; offline PID export compatibility.
import ast
import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from app.code_generator import build_program, disable_top_level_calls
from app.example_profiles import blocks_profile
from app.pid_profile import analyze_source, function_parameters, import_bindings, validate_profile
from app.route_model import Movement, Route
from tests.test_pid_profiles import custom, fake_modules, route


BLOCKS_PATH = Path(__file__).resolve().parents[1] / "hub/examples/blocks_pid.py"


def blocks_hardware(monkeypatch):
    """Raw encoder/command capture; no simulated mounting or hardware connection."""
    events, motor, positions, angles = fake_modules(monkeypatch)
    hub = sys.modules["hub"]
    hub.motion_sensor = types.SimpleNamespace(tilt_angles=lambda: (0, 0, 0), reset_yaw=lambda _: None)
    drive = sys.modules["motor_pair"]
    pair_motor_ports = {}
    old_pair, old_tank, old_run = drive.pair, drive.move_tank, motor.run

    def pair(number, left, right):
        pair_motor_ports[number] = (left, right)
        old_pair(number, left, right)

    def tank(number, left, right, **kwargs):
        old_tank(number, left, right, **kwargs)
        for port, velocity in zip(pair_motor_ports[number], (left, right)):
            positions[port] = positions.get(port, 0) + velocity / 100

    def run(port, velocity, **kwargs):
        old_run(port, velocity, **kwargs)
        positions[port] = positions.get(port, 0) + velocity / 100

    drive.pair, drive.move_tank, motor.run = pair, tank, run
    return events, positions, angles


@pytest.mark.parametrize("ports", [("F", "E", "B", "A"), ("A", "B", "D", "C")])
@pytest.mark.parametrize("inverted", [False, True])
def test_shipped_blocks_remap_invert_and_preserve_source(settings, monkeypatch, ports, inverted):
    original = BLOCKS_PATH.read_bytes()
    source = original.decode()
    settings.data.update(blocks_profile())
    left, right, att1, att2 = ports
    settings.section("hub").update(left_port=left, right_port=right, left_inverted=inverted)
    settings.section("attachments").update(att1_port=att1, att2_port=att2, att1_inverted=inverted)
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    events, positions, _ = blocks_hardware(monkeypatch)
    recorded = route(Movement(type="forward", distance_cm=3, speed=20),
                     Movement(type="reverse", distance_cm=2, speed=20),
                     Movement(type="attachment", port=att1, position=90, speed=30))
    result = build_program(source, recorded, settings)
    namespace = {}
    exec(result.text, namespace)
    indices = tuple("ABCDEF".index(p) for p in ports)
    assert (namespace["LEFT_MOTOR"], namespace["RIGHT_MOTOR"], namespace["ATT1_PORT"], namespace["ATT2_PORT"]) == indices
    assert ("pair", 0, indices[0], indices[1]) in events
    tanks = [event[2:] for event in events if event[0] == "tank"]
    assert tanks[0] == (-220 if inverted else 220, 220)
    assert tanks[-1] == (220 if inverted else -220, -220)
    assert abs(positions[indices[2]] - (-90 if inverted else 90)) <= 3
    assert any(event[0] == "run" and event[1] == indices[2] for event in events)
    assert BLOCKS_PATH.read_bytes() == original


@pytest.mark.parametrize("write", [
    "LEFT_MOTOR += 1", "LEFT_MOTOR: int = choose()", "LEFT_MOTOR: int",
    "LEFT_MOTOR, other = choose()", "LEFT_MOTOR = other = choose()",
    "if condition:\n    LEFT_MOTOR = choose()", "del LEFT_MOTOR",
])
def test_invalidated_port_alias_is_not_accepted_for_pairing(settings, write):
    source = ("from hub import port\nimport motor_pair as drive\n"
              "LEFT_MOTOR = port.B\nRIGHT_MOTOR = port.A\n" + write +
              "\ndrive.pair(drive.PAIR_1, LEFT_MOTOR, RIGHT_MOTOR)\n")
    custom(settings, source, source_ports={"left": "B", "right": "A"})
    with pytest.raises(ValueError, match="static port aliases"):
        build_program(source, Route(), settings)


def test_port_alias_validation_uses_binding_at_pair_call(settings):
    source = ("from hub import port\nimport motor_pair as drive\n"
              "LEFT_MOTOR = choose()\nRIGHT_MOTOR = port.A\n"
              "drive.pair(drive.PAIR_1, LEFT_MOTOR, RIGHT_MOTOR)\nLEFT_MOTOR = port.B\n")
    custom(settings, source, source_ports={"left": "B", "right": "A"})
    with pytest.raises(ValueError, match="static port aliases"):
        build_program(source, Route(), settings)


def test_copied_port_alias_survives_original_rebinding(settings, monkeypatch):
    source = ("from hub import port\nimport motor_pair as drive\n"
              "LEFT_MOTOR = port.B\nSAVED_LEFT = LEFT_MOTOR\nLEFT_MOTOR = None\n"
              "drive.pair(drive.PAIR_1, SAVED_LEFT, port.A)\n")
    custom(settings, source, source_ports={"left": "B", "right": "A"})
    events, _, _, _ = fake_modules(monkeypatch)
    exec(build_program(source, Route(), settings).text, {})
    assert ("pair", 0, 5, 4) in events


@pytest.mark.parametrize("start,end,target,source,expected", [
    (170, 190, -170, "recorded", 20), (-170, -190, 170, "recorded", -20),
    (10, 370, 10, "recorded", 360), (170, 190, 90, "edited", -80),
])
def test_relative_turn_wrap_and_edited_target(settings, start, end, target, source, expected):
    pid = "calls=[]\ndef pivot(heading,direction,speed): calls.append((heading,direction,speed))\n"
    custom(settings, pid, functions={"turn": "pivot"}, turn_mode="relative", speed_unit="dps")
    movement = Movement(type="pivot_right" if expected > 0 else "pivot_left", start_heading=start,
                        end_heading=end, target_heading=target, source=source, speed=20)
    namespace = {}
    exec(build_program(pid, route(movement), settings).text, namespace)
    assert namespace["calls"] == [(expected, "right" if expected > 0 else "left", 220)]


@pytest.mark.parametrize("tail,expected_reports", [
    ("go = run5\ngo = setup\ngo()", 0),
    ("go = setup\ngo()\ngo = run5\ngo()", 1),
    ("go = run5\nnext_go = go\nnext_go()\nsetup()", 1),
    ("if __name__ == '__main__':\n    go = run5\n    go()\nsetup()", 1),
])
def test_mission_aliases_follow_statement_order_preserving_initialization(tail, expected_reports):
    source = ("events=[]\ndef run5(): events.append('mission')\n"
              "def setup(): events.append('ready')\n" + tail + "\n")
    patched, report = disable_top_level_calls(source, ["run5"])
    namespace = {"__name__": "__main__"}
    exec(patched, namespace)
    assert namespace["events"] == ["ready"]
    assert len(report) == expected_reports


@pytest.mark.parametrize("tail", [
    "class Boot:\n    run5()", "class Boot(run5()):\n    pass",
    "class Boot:\n    class Nested:\n        run5()",
    "go = run5\ngo = factory()\ngo()",
    "go = run5\ngo = another = factory()\ngo()",
    "go = run5\ngo: object\ngo()",
    "go = run5\nif condition:\n    go = setup\ngo()",
])
def test_ambiguous_or_class_startup_cannot_escape_suppression(tail):
    source = "def run5(): pass\ndef setup(): pass\n" + tail + "\n"
    with pytest.raises(ValueError, match="startup|Startup"):
        disable_top_level_calls(source, ["run5"])


def test_startup_alias_analysis_reports_original_mission_and_preserves_class_methods():
    source = ("def run5(): pass\ndef setup(): pass\nsetup()\ngo=run5\nnext_go=go\nnext_go()\n"
              "class Helper:\n    def later(self): run5()\n")
    assert analyze_source(source)["startup_calls"] == ["setup", "run5"]
    patched, report = disable_top_level_calls(source, ["run5"])
    assert "def later(self): run5()" in patched
    assert len(report) == 1


@pytest.mark.parametrize("write", ["GAIN += 2", "GAIN: float = choose()", "GAIN: float",
                                  "GAIN, other = choose()", "GAIN = other = choose()",
                                  "if condition:\n    GAIN = 3", "del GAIN", "import math as GAIN"])
def test_inspection_discards_stale_literals_and_port_aliases(write):
    info = analyze_source("GAIN=2\n" + write + "\n")
    assert "GAIN" not in info["constants"]
    info = analyze_source("from hub import port\nLEFT_MOTOR=port.B\n" + write.replace("GAIN", "LEFT_MOTOR") + "\n")
    assert "left" not in info["source_ports"]


def test_numeric_inspection_and_defaults_are_finite_json_safe():
    huge = "9" * 400
    with pytest.raises(ValueError, match="finite"):
        validate_profile({"constants": {"GAIN": int(huge)}})
    info = analyze_source(f"GAIN={huge}\ndef drive(a=1e309,b=-1e309,c=float('nan'),d={huge}): pass\n")
    assert "GAIN" not in info["constants"]
    assert all(isinstance(p["default"], str) for p in info["functions"][0]["parameters"])
    json.dumps(info, allow_nan=False)
    fn = ast.parse("def f(value=0): pass").body[0]
    fn.args.defaults[0] = ast.Constant(float("nan"))
    json.dumps(function_parameters(fn), allow_nan=False)


def test_dotted_import_and_rebound_alias_bindings():
    bindings = import_bindings(ast.parse("import hub.port\nimport runloop as loop\nloop=7\n"))
    assert bindings == {"hub": "hub"}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("override", [False, True])
def test_blocks_arc_gain_and_corrected_motor_cap(settings, monkeypatch, reverse, override):
    settings.data.update(blocks_profile())
    if override:
        settings.section("pid")["constants"].update(KP_DRIVE=3.5, KP_REVERSE=1.2)
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    events, _, _ = blocks_hardware(monkeypatch)
    movement = Movement(type="arc_rev_right" if reverse else "arc_fwd_right", distance_cm=3,
                        right_cm=1, target_heading=10, end_heading=10, speed=40)
    program = build_program(BLOCKS_PATH.read_text(), route(movement), settings)
    tree = ast.parse(program.text)
    tree.body.pop()  # Delay only the generated entrypoint to install a command/gain probe.
    namespace = {}
    exec(compile(tree, "arc_probe.py", "exec"), namespace)
    gains = []
    original = namespace["HeadingPID"]

    class CapturedPID(original):
        def __init__(self, kp, ki, kd, target):
            gains.append(kp)
            super().__init__(kp, ki, kd, target)

        def update(self, yaw):
            return 100000, 1  # Saturated correction must still respect the wheel cap.

    namespace["HeadingPID"] = CapturedPID
    namespace["recorded_run"]()
    expected = (1.2 if reverse else 3.5) if override else (0.7 if reverse else 2.0)
    assert gains == [expected]
    tanks = [event[2:] for event in events if event[0] == "tank"]
    assert tanks and max(abs(value) for pair in tanks for value in pair) == 440


@pytest.mark.parametrize("stalled", [False, True])
def test_async_startup_yields_and_rebound_runloop_is_not_reused(settings, monkeypatch, stalled):
    events, motor, _, _ = fake_modules(monkeypatch)
    source = "import runloop\nrunloop=7\ncalls=[]\nasync def travel(distance,speed,heading): calls.append('drive')\n"
    custom(settings, source, functions={"drive": "travel"})
    settings.section("startup").update(att1_mode="absolute", att1_position=30,
                                       att2_mode="none", timeout_ms=50 if stalled else 5000)
    if stalled:
        motor.absolute_position = lambda _: 0
    peer_progress, sleeps = [], []

    async def peer():
        peer_progress.append(True)

    async def sleep_ms(ms):
        sys.modules["time"].sleep_ms(ms)
        await asyncio.sleep(0)
        sleeps.append(bool(peer_progress))

    async def runner(coroutine):
        task = asyncio.create_task(peer())
        try:
            await coroutine
        finally:
            await task

    monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(
        run=lambda coroutine: asyncio.run(runner(coroutine)), sleep_ms=sleep_ms))
    program = build_program(source, route(Movement(type="forward", distance_cm=1)), settings)
    namespace = {}
    if stalled:
        with pytest.raises(RuntimeError, match="startup positioning timed out"):
            exec(program.text, namespace)
        assert namespace["calls"] == []
    else:
        exec(program.text, namespace)
        assert namespace["calls"] == ["drive"]
    assert namespace["runloop"] == 7
    assert sleeps and all(sleeps)
    assert events[-1][:2] == ("stop", 2)


def test_argument_defaults_preserved_and_unrepresentable_gap_is_explicit(settings):
    source = "calls=[]\ndef travel(distance,speed,heading=0,heading_tolerance=1): calls.append(heading_tolerance)\n"
    custom(settings, source, functions={"drive": "travel"})
    namespace = {}
    exec(build_program(source, route(Movement(type="forward", distance_cm=1)), settings).text, namespace)
    assert namespace["calls"] == [1]
    source = "def travel(distance,speed,gain=1,*,heading): pass\n"
    custom(settings, source, functions={"drive": "travel"})
    with pytest.raises(ValueError, match="plain wrapper"):
        build_program(source, route(Movement(type="forward", distance_cm=1)), settings)
