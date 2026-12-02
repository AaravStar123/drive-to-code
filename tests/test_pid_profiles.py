"""Static contracts and executable export regressions; no hub is contacted."""
# ruff: noqa: S102 - execution here is limited to controlled test fixtures and generated code.
import asyncio
import errno
import sys
import time as real_time
import types

import pytest

from app.code_generator import (
    build_program,
    disable_top_level_calls,
    generate_route_code,
    patch_constants,
)
from app.pid_profile import (
    DEFAULT_PID,
    analyze_source,
    effective_pid_source,
    validate_profile,
)
from app.route_model import Movement, Route
from app.spike_sim_runtime import simulate_program


def route(*movements, name="Custom PID"):
    result = Route(name)
    for movement in movements:
        result.add(movement)
    return result


def custom(settings, source, **profile):
    settings.data["pid"] = validate_profile({"source": source, **profile})
    settings.section("codegen")["reset_gyro_at_start"] = False
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    return settings.data["pid"]


@pytest.mark.parametrize("invalid", [
    {"unknown": 1}, {"source": 42}, {"source": " " * 200001}, {"source": "def x(:"},
    {"functions": {"arc": "anything"}}, {"functions": {"drive": "x()"}},
    {"functions": {"drive": "class"}}, {"functions": {"drive": None}},
    {"arguments": {"drive": ["port"]}}, {"arguments": {"drive": ["speed", "speed"]}},
    {"arguments": {"turn": "heading"}}, {"arguments": {"get_yaw": ["heading"]}},
    {"arguments": {"drive": [None]}}, {"distance_unit": "meters"}, {"speed_unit": "rpm"},
    {"turn_mode": "automatic"}, {"source_ports": {"left": "AA"}}, {"source_ports": {"left": "E"}},
    {"constants": {"KP": float("nan")}}, {"constants": {"KP": float("inf")}},
    {"constants": {"KP": True}}, {"constants": {"KP": "1; run()"}}, {"constants": {"class": 3}},
    {"startup_calls": ["run()"]}, {"startup_calls": ["run", "run"]}, {"name": "bad\nname"},
])
def test_profile_rejects_invalid_contracts(invalid):
    with pytest.raises(ValueError):
        validate_profile(invalid)


def test_normalized_profiles_are_independent_and_allow_optional_roles():
    profile = validate_profile({"functions": {"slow_drive": "", "attachment": ""}})
    assert profile["functions"]["drive"] == "gyroDrive"
    profile["arguments"]["drive"].clear()
    assert DEFAULT_PID["arguments"]["drive"] == ["distance", "speed", "heading"]
    assert validate_profile({}) == DEFAULT_PID


def test_analysis_is_static_and_reports_signatures_ports_and_startup():
    source = '''
from hub import port as socket
import motor_pair as wheels
GAIN: float = 2.5
LEFT_PORT = socket.B
ATT1_PORT = socket.C
wheels.pair(wheels.PAIR_1, socket.B, socket.A)
def setup():
    raise RuntimeError("never execute this during inspection")
async def travel(distance, speed, heading=0, *, timeout=4000):
    pass
setup()
'''
    result = analyze_source(source)
    assert result["constants"] == {"GAIN": 2.5}
    assert result["ports"] == ["A", "B", "C"]
    assert result["source_ports"] == {"left": "B", "right": "A", "attachment_1": "C"}
    assert result["startup_calls"] == ["setup"]
    function = result["functions"][1]
    assert function["async"] is True
    assert function["parameters"] == [
        {"name": "distance", "required": True, "default": None},
        {"name": "speed", "required": True, "default": None},
        {"name": "heading", "required": False, "default": 0},
        {"name": "timeout", "required": False, "default": 4000},
    ]
    assert result["warnings"]


def test_effective_source_does_not_write_original(settings, pid_source):
    original = settings.pid_path.read_bytes()
    assert effective_pid_source(settings) == pid_source
    settings.data["pid"]["source"] = "def travel(): pass\n"
    assert effective_pid_source(settings) == "def travel(): pass\n"
    assert settings.pid_path.read_bytes() == original


@pytest.mark.parametrize("unit,expected", [("cm", 10), ("degrees", 189.5), ("rotations", 189.5 / 360)])
def test_custom_mapping_units_reverse_and_python_defaults(settings, unit, expected):
    source = '''
calls = []
def travel(speed, distance, heading=91, optional=123):
    calls.append((speed, distance, heading, optional))
'''
    custom(settings, source, functions={"drive": "travel"}, arguments={"drive": ["speed", "distance"]},
           distance_unit=unit, speed_unit="dps")
    exported = build_program(source, route(Movement(type="reverse", distance_cm=10, speed=20)), settings)
    namespace = {}
    exec(exported.text, namespace)
    assert namespace["calls"] == [(-220, pytest.approx(expected, abs=1e-6), 91, 123)]


def test_relative_turn_and_keyword_only_mapping(settings):
    source = "calls=[]\ndef pivot(speed, *, angle, direction='right'):\n    calls.append((speed,angle,direction))\n"
    custom(settings, source, functions={"turn": "pivot"}, arguments={"turn": ["speed", "heading", "direction"]}, turn_mode="relative")
    movement = Movement(type="pivot_left", speed=20, start_heading=170, end_heading=130, target_heading=130)
    namespace = {}
    exec(build_program(source, route(movement), settings).text, namespace)
    assert namespace["calls"] == [(20, -40, "left")]


def test_inserted_turn_direction_without_recorded_geometry(settings):
    source = "calls=[]\ndef pivot(heading,direction,speed): calls.append(direction)\n"
    custom(settings, source, functions={"turn": "pivot"})
    namespace = {}
    exec(build_program(source, route(Movement(type="pivot_right", target_heading=90)), settings).text, namespace)
    assert namespace["calls"] == ["right"]


def test_missing_functions_checked_only_when_route_needs_them(settings):
    source = "def go(distance,speed,heading): pass\n"
    custom(settings, source, functions={"drive": "go", "slow_drive": "", "turn": "", "attachment": ""})
    build_program(source, route(Movement(type="forward", distance_cm=2)), settings)
    with pytest.raises(ValueError, match="slow_drive"):
        build_program(source, route(Movement(type="forward", distance_cm=2, slow=True)), settings)


@pytest.mark.parametrize("signature", ["distance,speed,heading,required", "distance,speed,heading,*,required"])
def test_unsatisfied_required_parameters_rejected(settings, signature):
    source = f"def go({signature}): pass\n"
    custom(settings, source, functions={"drive": "go"})
    with pytest.raises(ValueError, match="unmapped required parameters: required"):
        build_program(source, route(Movement(type="forward", distance_cm=2)), settings)


@pytest.mark.parametrize("source", [
    "def go(*args): pass\n", "def go(distance,speed,heading): yield 1\n",
    "@decorate\ndef go(distance,speed,heading): pass\n",
    "def go(distance,speed,heading): pass\ngo = 3\n",
])
def test_unsupported_call_contracts_rejected(settings, source):
    custom(settings, source, functions={"drive": "go"})
    with pytest.raises(ValueError):
        build_program(source, route(Movement(type="forward", distance_cm=2)), settings)


def test_async_custom_pid_uses_one_generated_async_route(settings, monkeypatch):
    source = '''
events = []
async def zero(): events.append('zero')
async def travel(distance,speed,heading,timeout=500): events.append((distance,speed,heading,timeout))
def pivot(heading,direction,speed): events.append((heading,direction,speed))
async def old_mission(): raise RuntimeError('old mission ran')
import runloop
runloop.run(old_mission())
'''
    custom(settings, source, functions={"drive": "travel", "turn": "pivot", "reset_gyro": "zero"}, startup_calls=["old_mission"])
    settings.section("codegen").update(reset_gyro_at_start=True, settle_ms=10)
    async def sleep_ms(ms):
        assert ms == 10
    monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(run=asyncio.run, sleep_ms=sleep_ms))
    program = build_program(source, route(Movement(type="forward", distance_cm=4),
                                          Movement(type="pivot_right", target_heading=90, end_heading=90)), settings)
    namespace = {}
    exec(program.text, namespace)
    assert namespace["events"] == ["zero", (4, 25, 0, 500), (90, "right", 25)]
    assert "async def recorded_run():" in program.text
    assert "await travel(" in program.text
    assert program.text.rstrip().endswith("runloop.run(recorded_run())")


def test_ast_constant_edits_preserve_unicode_strings_semicolons_and_parentheses(settings):
    source = 'DOC = """\nGAIN = 99\n"""\nUNICODE = "é"; GAIN = (1 +\n 2); KEEP = 42\nGAIN: float = 7\n'
    custom(settings, source, constants={"GAIN": 3.25})
    patched, report = patch_constants(source, settings)
    namespace = {}
    exec(patched, namespace)
    assert namespace["DOC"] == "\nGAIN = 99\n"
    assert namespace["GAIN"] == 3.25 and namespace["KEEP"] == 42
    assert "UNICODE = \"é\"" in patched and "GAIN = (3.25)" in patched
    assert len(report) == 1


def test_unknown_and_dynamic_constant_overrides_rejected(settings):
    custom(settings, "GAIN=1\n", constants={"UNKNOWN": 2})
    with pytest.raises(ValueError, match="no simple"):
        patch_constants("GAIN=1\n", settings)
    custom(settings, "GAIN=1\nif condition: GAIN=2\n", constants={"GAIN": 3})
    with pytest.raises(ValueError, match="dynamic reassignment"):
        patch_constants(settings.data["pid"]["source"], settings)


def test_constant_override_does_not_modify_same_named_local(settings):
    source = "GAIN=1\ndef local():\n    GAIN=9\n    return GAIN\n"
    custom(settings, source, constants={"GAIN": 2})
    patched, _ = patch_constants(source, settings)
    namespace = {}
    exec(patched, namespace)
    assert namespace["GAIN"] == 2 and namespace["local"]() == 9


def test_constant_overrides_keep_small_gain_precision(settings):
    source = "GAIN=1\n"
    custom(settings, source, constants={"GAIN": 1.23456789e-10})
    namespace = {}
    exec(patch_constants(source, settings)[0], namespace)
    assert namespace["GAIN"] == 1.23456789e-10


@pytest.mark.parametrize("startup", ["run5(); KEEP = 42", "result = run5(); KEEP = 42",
                                     "if __name__ == '__main__':\n    run5()\nKEEP = 42",
                                     "go = run5\ngo(); KEEP = 42",
                                     "import runloop\nrunloop.run(run5()); KEEP = 42"])
def test_only_selected_mission_removed_setup_survives(startup, monkeypatch):
    source = "events=[]\ndef setup(): events.append('ready')\ndef run5(): raise RuntimeError('mission ran')\nsetup()\n" + startup + "\n"
    monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(run=lambda value: pytest.fail("wrapper still ran")))
    patched, report = disable_top_level_calls(source, ["run5"])
    namespace = {"__name__": "__main__"}
    exec(patched, namespace)
    assert namespace["KEEP"] == 42
    assert namespace["events"] == ["ready"]
    assert len(report) == 1


def test_ambiguous_selected_startup_rejected():
    with pytest.raises(ValueError, match="mixed with setup"):
        disable_top_level_calls("setup(run5())\n", ["run5"])
    source = "def setup(): pass\nsetup()\n"
    assert disable_top_level_calls(source, [])[0] == source
    with pytest.raises(ValueError, match="Computed startup dispatch"):
        disable_top_level_calls("missions=[run5]\nmissions[0]()\n", ["run5"])


def test_metadata_remains_comments_and_colliding_names_are_allocated(settings):
    source = '''
events=[]
def travel(distance,speed,heading): events.append(distance)
recorded_run_generated = 'keep'
main = 'keep main'
'''
    custom(settings, source, functions={"drive": "travel"})
    settings.section("codegen")["function_name"] = "int"
    movement = Movement(type="forward", distance_cm=1)
    contaminated = route(movement)
    contaminated.name = "Name\nevents.append('BAD')\n#"
    contaminated.movements[0].source = "edited\nevents.append('BAD')"
    program = build_program(source, contaminated, settings)
    namespace = {}
    exec(program.text, namespace)
    assert namespace["events"] == [1]
    assert namespace["main"] == "keep main"
    assert namespace["recorded_run_generated"] == "keep"
    assert "def int_generated():" in program.text


@pytest.mark.parametrize("name", ["class", "x():\n print(1)", ""])
def test_invalid_generated_names(settings, name):
    custom(settings, "", functions={"drive": ""})
    settings.section("codegen")["function_name"] = name
    with pytest.raises(ValueError, match="function name"):
        generate_route_code(route(), settings)


def test_simultaneous_all_motor_port_remap(settings):
    source = '''
from hub import port as socket
import motor_pair as wheels
wheels.pair(wheels.PAIR_1, socket.F, socket.E)
LEFT = socket.F
RIGHT = socket.E
ATT1 = socket.C
ATT2 = socket.D
DESCRIPTION = 'socket.F socket.C'
'''
    custom(settings, source)
    settings.section("hub").update(left_port="E", right_port="F")
    settings.section("attachments").update(att1_port="D", att2_port="C")
    result = build_program(source, route(), settings)
    assert "wheels.pair(wheels.PAIR_1, socket.E, socket.F)" in result.text
    assert "LEFT = socket.E\nRIGHT = socket.F\nATT1 = socket.D\nATT2 = socket.C" in result.text
    assert "DESCRIPTION = 'socket.F socket.C'" in result.text
    assert len([item for item in result.report if "motor port" in item]) == 4


def fake_modules(monkeypatch):
    ports = types.SimpleNamespace(**{letter: index for index, letter in enumerate("ABCDEF")})
    events, positions, angles = [], {}, {2: 0, 3: 0}
    clock = {"ms": 0}

    def reset(p, position):
        events.append(("reset", p, position))
        positions[p] = position

    def run(p, velocity, **kwargs):
        events.append(("run", p, velocity))
        angles[p] = (angles.get(p, 0) + (1 if velocity > 0 else -1)) % 360

    motor = types.SimpleNamespace(
        HOLD=2, relative_position=lambda p: positions.get(p, 0),
        absolute_position=lambda p: angles.get(p, 0), reset_relative_position=reset, run=run,
        run_to_relative_position=lambda p, position, velocity, **kwargs: events.append(("position", p, position, velocity)),
        stop=lambda p, **kwargs: events.append(("stop", p, kwargs)),
    )
    pair = types.SimpleNamespace(PAIR_1=0, pair=lambda pair, left, right: events.append(("pair", pair, left, right)),
                                 move_tank=lambda pair, left, right, **kwargs: events.append(("tank", pair, left, right)),
                                 stop=lambda *args, **kwargs: None)
    def sleep(ms):
        clock["ms"] += ms
    time = types.ModuleType("time")
    time.__dict__.update(vars(real_time))
    time.ticks_ms = lambda: clock["ms"]
    time.ticks_diff = lambda a, b: a - b
    time.sleep_ms = sleep
    for name, module in {"hub": types.SimpleNamespace(port=ports), "motor": motor, "motor_pair": pair, "time": time}.items():
        monkeypatch.setitem(sys.modules, name, module)
    return events, motor, positions, angles


def test_motor_inversion_adapts_drive_attachment_and_encoder_frames(settings, monkeypatch):
    events, motor, _positions, _ = fake_modules(monkeypatch)
    source = '''
from hub import port
import motor as m
import motor_pair as wheels
wheels.pair(0, port.F, port.E)
readings=[]
def travel(distance,speed,heading):
    wheels.move_tank(0,speed,speed)
    m.reset_relative_position(port.F,5)
    m.run(port.F,speed)
    readings.append(m.relative_position(port.F))
def attach(p,position,speed):
    m.run_to_relative_position(p,position,speed)
'''
    custom(settings, source, functions={"drive": "travel", "attachment": "attach"})
    settings.section("hub").update(left_port="E", right_port="F", left_inverted=True)
    settings.section("attachments").update(att1_port="D", att2_port="C", att1_inverted=True)
    program = build_program(source, route(Movement(type="forward", distance_cm=1, speed=25),
                                          Movement(type="attachment", port="D", position=90, speed=30)), settings)
    namespace = {}
    exec(program.text, namespace)
    assert ("pair", 0, 4, 5) in events
    assert ("tank", 0, -25, 25) in events
    assert ("reset", 4, -5) in events and ("run", 4, -25) in events
    assert ("position", 3, -90, 30) in events
    assert namespace["readings"] == [5]
    assert motor.relative_position(4) == -5  # Underlying module was not monkey-patched.


def test_attachment_speed_calibration_and_long_move_timeout(settings, pid_source):
    settings.section("attachments")["att_max_deg"] = 500
    movement = Movement(type="attachment", port="C", position=2000, speed=40, duration_s=10)
    program = build_program(pid_source, route(movement), settings)
    assert "ATT_MAX_DEG = 500" in program.text
    assert "attachmentTo(port.C, 2000, 40, timeout=22000)" in program.text
    assert any("ATT_MAX_DEG" in item for item in program.report)
    result = simulate_program(program.text + "\nprint(motor.relative_position(port.C))\n", settings, limit_s=25)
    assert result["status"] == "finished", result["error"]
    assert abs(int(result["console"][-1]) - 2000) <= 3


def test_attachment_failure_aborts_following_drive(settings, monkeypatch):
    fake_modules(monkeypatch)
    source = "events=[]\ndef attach(p,position,speed): return False\ndef travel(distance,speed,heading): events.append('drive')\n"
    custom(settings, source, functions={"drive": "travel", "attachment": "attach"})
    program = build_program(source, route(Movement(type="attachment", port="C", position=50),
                                          Movement(type="forward", distance_cm=1)), settings)
    namespace = {}
    with pytest.raises(RuntimeError, match="Attachment movement #1 failed"):
        exec(program.text, namespace)
    assert namespace["events"] == []


def test_arc_fragment_contains_helper_and_preserves_full_circle(settings, pid_source):
    settings.section("codegen")["reset_gyro_at_start"] = False
    arc = Movement(type="arc_fwd_right", distance_cm=118.7, right_cm=48.3,
                   start_heading=0, end_heading=360.4, target_heading=360, speed=30)
    generated = generate_route_code(route(arc), settings)
    assert "def gyroArc(" in generated.code
    assert "gyroArc(118.7, 48.3, 30, 0, 360.4)" in generated.code
    source = disable_top_level_calls(pid_source)[0] + "\n" + generated.code + "\nrecorded_run()\n"
    result = simulate_program(source, settings, limit_s=25)
    assert result["status"] == "finished", result["error"]
    assert abs(result["final"][0]) < 5 and abs(result["final"][1]) < 5


def test_custom_arcs_without_heading_pid_are_explicitly_unsupported(settings):
    custom(settings, "def yaw(): return 0\n", functions={"get_yaw": "yaw"})
    with pytest.raises(ValueError, match="Arcs require HeadingPID"):
        generate_route_code(route(Movement(type="arc_fwd_right", distance_cm=10, right_cm=4)), settings)


def test_small_nonzero_movements_are_not_rounded_to_zero(settings):
    custom(settings, "calls=[]\ndef go(distance,speed,heading): calls.append((distance,speed))\n", functions={"drive": "go"})
    namespace = {}
    recorded = route(Movement(type="forward", distance_cm=0.01, speed=1))
    recorded.movements[0].speed = 0.1  # Exercise the exporter boundary independently of editor validation.
    exec(build_program("", recorded, settings).text, namespace)
    assert namespace["calls"] == [(0.01, 0.1)]
    recorded.movements[0].speed = 0
    with pytest.raises(ValueError, match="speed must be"):
        build_program("", recorded, settings)


def startup_program(settings, mode="zero", position=0, timeout=5000):
    source = "events=[]\ndef travel(distance,speed,heading): events.append('drive')\n"
    custom(settings, source, functions={"drive": "travel", "reset_attachment": ""})
    settings.section("startup").update(att1_mode=mode, att1_position=position, att2_mode="zero", timeout_ms=timeout)
    return build_program(source, route(Movement(type="forward", distance_cm=1)), settings).text


def test_startup_zeros_both_configured_attachments_even_when_unused(settings, monkeypatch):
    events, _, positions, _ = fake_modules(monkeypatch)
    positions.update({2: 50, 3: -30})
    namespace = {}
    exec(startup_program(settings), namespace)
    assert positions == {2: 0, 3: 0}
    assert namespace["events"] == ["drive"]
    assert not any(event[0] == "run" for event in events)


def test_startup_absolute_positions_before_zeroing_and_ignores_relative_inversion(settings, monkeypatch):
    events, _, positions, angles = fake_modules(monkeypatch)
    positions[2], angles[2] = 200, 10
    settings.section("attachments")["att1_inverted"] = True
    exec(startup_program(settings, "absolute", 30), {})
    assert angles[2] == 28  # two-degree arrival tolerance
    assert positions[2] == 0
    first_run = next(i for i, event in enumerate(events) if event[0] == "run")
    first_reset = next(i for i, event in enumerate(events) if event[0] == "reset")
    assert first_run < first_reset
    assert all(event[2] > 0 for event in events if event[0] == "run")
    assert any(event[0] == "stop" and event[1] == 2 for event in events)


def test_startup_timeout_stops_and_aborts_route(settings, monkeypatch):
    events, motor, _, _ = fake_modules(monkeypatch)
    motor.absolute_position = lambda p: 0  # stalled mechanism
    namespace = {}
    with pytest.raises(RuntimeError, match="startup positioning timed out"):
        exec(startup_program(settings, "absolute", 90, timeout=50), namespace)
    assert namespace["events"] == []
    assert events[-1][0:2] == ("stop", 2)
    assert not any(event[0] == "reset" for event in events)


@pytest.mark.parametrize("error,skipped", [(errno.ENODEV, True), (errno.ENXIO, True), (errno.EIO, False), (errno.ETIMEDOUT, False)])
def test_startup_skip_missing_does_not_swallow_faults(settings, monkeypatch, error, skipped):
    events, motor, _, _ = fake_modules(monkeypatch)
    original = motor.relative_position
    def probe(p):
        if p == 2:
            raise OSError(error, "motor unavailable")
        return original(p)
    motor.relative_position = probe
    namespace = {}
    if skipped:
        exec(startup_program(settings), namespace)
        assert namespace["events"] == ["drive"]
        assert any(event[0:2] == ("reset", 3) for event in events)
    else:
        with pytest.raises(OSError):
            exec(startup_program(settings), namespace)
        assert namespace["events"] == []
