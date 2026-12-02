# Python 3.11+; tests/test_release_codegen.py; offline export semantic regressions.
# ruff: noqa: S102 - execute only controlled exports against in-memory fake modules.
import asyncio
import sys
import types

import pytest

from app.code_generator import build_program, disable_top_level_calls
from app.route_model import Movement, Route
from app.settings import Settings
from tests.test_pid_profiles import custom, fake_modules, route


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path / "config.json")


@pytest.mark.parametrize("ports", [("B", "A", "F", "E"), ("F", "E", "C", "D"), ("A", "B", "D", "C")])
def test_local_port_aliases_remap_simultaneously(settings, monkeypatch, ports):
    source = '''
from hub import port
import motor_pair as drive
import motor
DESCRIPTION = 'port.B port.C'
def setup():
    left: int = port.B
    saved_left = left
    left = None
    right = port.A
    attachment_1 = port.C
    attachment_2 = port.D
    def pair():
        drive.pair(0, saved_left, right)
    pair()
    motor.run(attachment_1, 10)
    motor.run(attachment_2, -10)
    return saved_left, right, attachment_1, attachment_2
actual = setup()
'''
    custom(settings, source, source_ports={"left": "B", "right": "A"}, startup_calls=[])
    settings.section("hub").update(left_port=ports[0], right_port=ports[1])
    settings.section("attachments").update(att1_port=ports[2], att2_port=ports[3])
    events, _, _, _ = fake_modules(monkeypatch)
    namespace = {}
    exec(build_program(source, Route(), settings).text, namespace)
    expected = tuple("ABCDEF".index(port) for port in ports)
    assert namespace["actual"] == expected
    assert namespace["DESCRIPTION"] == "port.B port.C"
    assert ("pair", 0, *expected[:2]) in events
    assert ("run", expected[2], 10) in events
    assert ("run", expected[3], -10) in events


@pytest.mark.parametrize("reader", [
    "def read(port):\n        return port.B",
    "def read(*, port):\n        return port.B",
    "read = lambda port: port.B",
    "def read(**port):\n        return port['port'].B",
])
def test_nested_parameter_shadow_is_not_a_hardware_reference(settings, monkeypatch, reader):
    source = ("from hub import port\nfrom types import SimpleNamespace\n"
              "def setup():\n    " + reader + "\n"
              "    return read(port=SimpleNamespace(B=42,F=99))\n"
              "actual=setup()\nphysical=port.B\n")
    custom(settings, source, source_ports={"left": "B", "right": "A"}, startup_calls=[])
    fake_modules(monkeypatch)
    namespace = {}
    exec(build_program(source, Route(), settings).text, namespace)
    assert namespace["actual"] == 42
    assert namespace["physical"] == 5


def test_hub_shadow_and_default_use_their_respective_scopes(settings, monkeypatch):
    source = '''
import hub
from hub import port
from types import SimpleNamespace
def setup():
    def read(hub):
        return hub.port.B
    def physical(port=port.B):
        return port
    return read(SimpleNamespace(port=SimpleNamespace(B=42,F=99))), physical()
actual=setup()
'''
    custom(settings, source, source_ports={"left": "B", "right": "A"}, startup_calls=[])
    fake_modules(monkeypatch)
    namespace = {}
    exec(build_program(source, Route(), settings).text, namespace)
    assert namespace["actual"] == (42, 5)


@pytest.mark.parametrize("compound", [
    "for _ in [0]:\n    go = run5",
    "while condition:\n    go = run5\n    break",
    "try:\n    go = run5\nfinally:\n    KEEP = 42",
    "with context:\n    go = run5",
    "for _ in [0]:\n    if condition:\n        go = run5",
    "alias = run5\nfor _ in [0]:\n    go = alias",
])
def test_compound_created_selected_mission_alias_is_rejected(compound):
    source = ("events=[]\ndef setup(): events.append('ready')\n"
              "def run5(): events.append('motion')\nsetup()\n" + compound + "\ngo(); KEEP=42\n")
    with pytest.raises(ValueError, match="startup.*loop/try/with"):
        disable_top_level_calls(source, ["run5"])


def test_unselected_loop_and_straight_line_selected_alias_preserve_setup():
    source = '''
events=[]
def setup(): events.append('ready')
def run5(): events.append('motion')
for _ in [0]:
    go=setup
go()
go=run5
go(); KEEP=42
'''
    exported, report = disable_top_level_calls(source, ["run5"])
    namespace = {}
    exec(exported, namespace)
    assert namespace["events"] == ["ready"]
    assert namespace["KEEP"] == 42
    assert len(report) == 1


ARC_PID = '''
gains=[]
class HeadingPID:
    def __init__(self,kp,ki,kd,target):
        gains.append((kp,ki,kd))
    def update(self,yaw):
        return 0,0
def getYaw():
    return 0
'''


def moving_modules(monkeypatch):
    events, _, positions, _ = fake_modules(monkeypatch)
    drive = sys.modules["motor_pair"]
    original = drive.move_tank

    def tank(pair, left, right, **kwargs):
        original(pair, left, right, **kwargs)
        positions[5] = positions.get(5, 0) + abs(left) / 10
        positions[4] = positions.get(4, 0) + abs(right) / 10
        assert len(events) < 1000, "Mock arc failed to make progress"

    drive.move_tank = tank
    return events


@pytest.mark.parametrize("import_line", [
    "import time as started", "import time as timeout", "import motor as p",
    "import motor as speed", "import motor_pair as base", "import motor_pair as pid",
    "from hub import port as p", "from hub import port as leftCm",
])
def test_arc_helper_import_aliases_do_not_collide_with_locals(settings, monkeypatch, import_line):
    source = import_line + "\n" + ARC_PID
    custom(settings, source)
    events = moving_modules(monkeypatch)
    movement = Movement(type="arc_fwd_right", distance_cm=1, right_cm=0.4, speed=20, end_heading=10)
    namespace = {}
    exec(build_program(source, route(movement), settings).text, namespace)
    assert namespace["gains"] == [(settings.cal["KP_DRIVE"], settings.cal["KI_DRIVE"], settings.cal["KD_DRIVE"])]
    assert any(event[0] == "tank" for event in events)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("clock_alias", ["started", "timeout", "p"])
def test_startup_helper_uses_unshadowed_clock_and_runner(settings, monkeypatch, asynchronous, clock_alias):
    source = (f"import time as {clock_alias}\n" + ("import runloop as mode\n" if asynchronous else "")
              + "calls=[]\n" + ("async " if asynchronous else "")
              + "def attachmentTo(p,position,speed): calls.append((p,position)); return True\n")
    custom(settings, source)
    settings.section("startup").update(att1_mode="absolute", att1_position=30)
    events, _, positions, angles = fake_modules(monkeypatch)

    async def sleep_ms(ms):
        sys.modules["time"].sleep_ms(ms)

    if asynchronous:
        monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(run=asyncio.run, sleep_ms=sleep_ms))
    namespace = {}
    exec(build_program(source, route(Movement(type="attachment", port="C", position=0, speed=20)), settings).text,
         namespace)
    assert namespace["calls"] == [(2, 0)]
    assert abs(angles[2] - 30) <= 2
    assert positions[2] == 0
    assert ("reset", 2, 0) in events


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("override", [False, True])
def test_arc_pid_gains_retain_full_precision(settings, monkeypatch, reverse, override):
    expected = {"KP_DRIVE": 1.2345678901234567, "KI_DRIVE": 1.23456789e-10, "KD_DRIVE": 0.12345678901234566}
    source = "KP_DRIVE=2\nKI_DRIVE=0\nKD_DRIVE=0\n" + ARC_PID
    custom(settings, source, constants=expected if override else {})
    if not override:
        settings.cal.update(expected)
    moving_modules(monkeypatch)
    movement = Movement(type="arc_rev_right" if reverse else "arc_fwd_right", distance_cm=1,
                        right_cm=0.4, speed=20, end_heading=10)
    namespace = {}
    exec(build_program(source, route(movement), settings).text, namespace)
    assert namespace["gains"] == [tuple(expected.values())]
    assert all(namespace[name] == value for name, value in expected.items())


@pytest.mark.parametrize("default,expected", [
    ("3000", [22000, 42000]), ("3 * 1000", [22000, 42000]),
    ("DEFAULT_TIMEOUT", [22000, 42000]), ("float('3000')", [22000, 42000]),
    ("60000", [60000, 60000]),
])
@pytest.mark.parametrize("keyword_only", [False, True])
def test_attachment_deadlines_cover_both_legs(settings, monkeypatch, default, expected, keyword_only):
    source = ("DEFAULT_TIMEOUT=3000\ncalls=[]\n"
              f"def attachmentTo(p,position,speed,{'*,' if keyword_only else ''}timeout={default}):\n"
              "    calls.append((position,timeout))\n    return True\n")
    custom(settings, source)
    settings.section("attachments")["att_max_deg"] = 500
    fake_modules(monkeypatch)
    recorded = route(Movement(type="attachment", port="C", position=2000, speed=40, duration_s=10),
                     Movement(type="attachment", port="C", position=-2000, speed=40))
    namespace = {}
    exec(build_program(source, recorded, settings).text, namespace)
    assert namespace["calls"] == [(2000, expected[0]), (-2000, expected[1])]


def test_unknown_positional_only_deadline_requires_explicit_mapping(settings):
    source = "def attachmentTo(p,position,speed,timeout=3*1000,/): return True\n"
    custom(settings, source)
    with pytest.raises(ValueError, match="map the positional-only timeout"):
        build_program(source, route(Movement(type="attachment", port="C", position=2000, speed=40)), settings)
