"""Every exported program must run alone on a SPIKE Prime hub: all imports and helpers included."""
import ast

import pytest

from app.code_generator import build_program
from app.program_check import HUB_MODULES, MICROPYTHON_BUILTINS, check_self_contained
from app.route_model import Movement, Route
from app.settings import Settings
from app.spike_sim_runtime import simulate_program


def full_route():
    r = Route("Self contained")
    r.add(Movement(type="forward", distance_cm=30, target_heading=0, speed=30, start_heading=0, end_heading=0))
    r.add(Movement(type="pivot_right", target_heading=90, speed=30, start_heading=0, end_heading=90))
    r.add(Movement(type="arc_fwd_left", distance_cm=10, right_cm=25, target_heading=0, speed=30,
                   start_heading=90, end_heading=0))
    r.add(Movement(type="forward", distance_cm=8, target_heading=0, speed=20, slow=True))
    r.add(Movement(type="attachment", port="C", position=180, speed=40, duration_s=0.5))
    r.add(Movement(type="attachment", port="D", position=-45, speed=30, duration_s=0.5))
    r.add(Movement(type="arc_rev_right", distance_cm=12, right_cm=6, target_heading=-30, speed=25,
                   start_heading=0, end_heading=-30))
    r.add(Movement(type="reverse", distance_cm=20, target_heading=-30, speed=25, start_heading=-30, end_heading=-30))
    return r


def assert_self_contained(text):
    tree = ast.parse(text)
    assert check_self_contained(text) == []
    # Independent cross-check: every name the route function calls or reads an
    # attribute from is bound at module level, and every import is a hub module.
    defined = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    defined |= {a.asname or a.name.split(".")[0] for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
                for a in n.names}
    defined |= {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    route = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "recorded_run")
    for node in ast.walk(route):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            assert node.id in defined | MICROPYTHON_BUILTINS, node.id
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in HUB_MODULES for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in HUB_MODULES
    assert text.rstrip().endswith("runloop.run(main())")


@pytest.mark.parametrize("variant", ["default", "remapped", "inverted", "absolute_startup", "no_startup",
                                     "settle", "no_gyro_reset", "legacy_startup_settings", "empty"])
def test_export_is_self_contained_and_runs(tmp_path, variant):
    s = Settings(tmp_path / "config.json")  # a fresh install: nothing configured
    route = full_route()
    if variant == "remapped":
        s.data["hub"].update(left_port="A", right_port="B")
        s.data["attachments"].update(att1_port="E", att2_port="F")
        for m in route.movements:
            if m.type == "attachment":
                m.port = {"C": "E", "D": "F"}[m.port]
    elif variant == "inverted":
        s.data["hub"]["left_inverted"] = True
        s.data["attachments"]["att1_inverted"] = True
    elif variant == "absolute_startup":
        s.data["startup"].update(att1_mode="absolute", att1_position=90)
    elif variant == "no_startup":
        s.data["startup"].update(att1_mode="none", att2_mode="none")
    elif variant == "settle":
        s.data["codegen"]["settle_ms"] = 150
    elif variant == "no_gyro_reset":
        s.data["codegen"]["reset_gyro_at_start"] = False
    elif variant == "legacy_startup_settings":
        s.data.pop("startup")
    elif variant == "empty":
        route = Route("Empty")
    out = build_program(route, s)
    assert_self_contained(out.text)
    if variant == "inverted":
        return  # the simulated robot is not physically rewired, so motion would differ
    result = simulate_program(out.text, s)
    assert result["status"] == "finished", result["error"]


@pytest.mark.parametrize(("source", "problem"), [
    ("import numpy\n", "module 'numpy'"),
    ("from pybricks.hubs import PrimeHub\n", "module 'pybricks'"),
    ("def run():\n    gyroArc(1, 2, 3, 4)\nrun()\n", "'gyroArc'"),
    ("class K:\n    LIMIT = 3\n    def f(self):\n        return LIMIT\n", "'LIMIT'"),
    ("from . import helpers\n", "module '.'"),
    ("def f(:\n", "syntax error"),
])
def test_checker_reports_missing_names_and_foreign_modules(source, problem):
    assert any(problem in p for p in check_self_contained(source))


def test_checker_accepts_scoping_forms():
    source = '''
import motor as m
from hub import port
def outer(a, *rest, k=1, **kw):
    total = 0
    def inner():
        nonlocal total
        return total + a + k
    for i, (x, y) in enumerate([(1, 2)]):
        total += x + y + i
    try:
        pass
    except OSError as exc:
        print(exc)
    with open("f") as stream:
        stream.read()
    squares = [v * v for v in rest if v]
    if (n := len(squares)) > 0:
        print(n)
    return inner() + (lambda q: q + total)(1) + m.relative_position(port.A)
'''
    assert check_self_contained(source) == []


def test_generator_refuses_to_emit_a_program_that_is_not_self_contained(settings, monkeypatch):
    import app.code_generator as cg
    monkeypatch.setattr(cg, "_MOTION", cg._MOTION.replace("def get_yaw():", "def renamed_yaw():"))
    with pytest.raises(RuntimeError, match="not self-contained.*get_yaw"):
        build_program(full_route(), settings)
