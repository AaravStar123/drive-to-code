"""Tiny offline callable/export checks; firmware dependencies are local stubs."""
import asyncio
import sys
import types

from app.code_generator import build_program, generate_route_code
from app.pid_profile import analyze_source, validate_profile
from app.route_model import Movement, Route
from app.settings import Settings


def configured(tmp_path, source, **profile):
    settings = Settings(tmp_path / "unused-config.json")
    settings.data["pid"] = validate_profile({"source": source, **profile})
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    settings.section("codegen")["reset_gyro_at_start"] = False
    return settings


def test_positional_keyword_only_defaults_and_async(tmp_path, monkeypatch):
    source = """
events = []
async def travel(speed, /, distance, *, heading=91, timeout_ms=600, tolerance=(1, 2)):
    events.append((speed, distance, heading, timeout_ms, tolerance))
"""
    inspected = analyze_source(source)["functions"][0]
    assert inspected["async"] is True
    assert [p["name"] for p in inspected["parameters"]] == [
        "speed", "distance", "heading", "timeout_ms", "tolerance"
    ]
    assert [p["required"] for p in inspected["parameters"]] == [True, True, False, False, False]
    settings = configured(tmp_path, source, functions={"drive": "travel"})
    route = Route("Callable binding")
    route.add(Movement(type="reverse", distance_cm=10, speed=20, target_heading=30))
    monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(run=asyncio.run))
    for tokens, expected_heading in [(["speed", "distance", "heading"], 30),
                                     (["speed", "distance"], 91)]:
        settings.data["pid"]["arguments"]["drive"] = tokens
        namespace = {}
        exec(build_program(source, route, settings).text, namespace)
        assert namespace["events"] == [(-20, 10, expected_heading, 600, (1, 2))]


def test_generated_runloop_dependencies_fragment_and_full_export(tmp_path, monkeypatch):
    cases = [
        ("", "_recorded_runloop", {}),
        ("import runloop as scheduler\n", "scheduler", {}),
        ("import runloop\nrunloop = 7\n", "_recorded_runloop", {"runloop": 7}),
        ("_recorded_runloop = 9\n", "_recorded_runloop_generated", {"_recorded_runloop": 9}),
        ("from runloop import run as begin\n", "_recorded_runloop", {}),
    ]
    for prefix, expected_alias, preserved in cases:
        sleeps, launches = [], []

        async def sleep_ms(ms):
            sleeps.append(ms)
            await asyncio.sleep(0)

        def run(coroutine):
            launches.append(True)
            return asyncio.run(coroutine)

        monkeypatch.setitem(sys.modules, "runloop", types.SimpleNamespace(run=run, sleep_ms=sleep_ms))
        source = prefix + """
events = []
async def travel(distance, /, speed, *, heading=0):
    events.append(('drive', distance, speed, heading))
def pivot(heading, *, direction, speed=17):
    events.append(('turn', heading, direction, speed))
"""
        settings = configured(tmp_path, source, functions={"drive": "travel", "turn": "pivot"})
        settings.section("codegen")["settle_ms"] = 13
        route = Route("Runloop dependencies")
        route.add(Movement(type="forward", distance_cm=4, speed=20))
        route.add(Movement(type="pivot_right", speed=25, target_heading=90, end_heading=90))
        generated = generate_route_code(route, settings)
        assert generated.is_async and generated.runloop_name == expected_alias
        namespace = {}
        exec(source + "\n" + generated.code, namespace)
        asyncio.run(namespace[generated.function_name]())
        expected_events = [('drive', 4, 20, 0), ('turn', 90, 'right', 25)]
        assert namespace["events"] == expected_events
        assert sleeps == [13] and not launches
        namespace = {}
        exec(build_program(source, route, settings).text, namespace)
        assert namespace["events"] == expected_events
        assert sleeps == [13, 13] and launches == [True]
        assert all(namespace[name] == value for name, value in preserved.items())
