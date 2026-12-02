"""Static PID profiles; importing or inspecting a profile never executes its Python.

Mappings describe positional parameters (then keyword-only parameters in declaration
order). Unmapped trailing defaults are preserved. Distances are positive; reverse
is a negative speed. Headings/attachment positions are degrees, direction is the
string ``left``/``right``, and timeout is milliseconds. Constants are finite numbers.
Only module-level Python functions are callable mappings: decorators, generators,
dynamic/imported callables and variadic signatures require an explicit plain wrapper.
Wiring transformations support static hub.port attributes, including import aliases.
They cannot infer integer ports, arbitrary hardware objects or computed wiring.
"""
from __future__ import annotations

import ast
import copy
import keyword
import math
import re

DEFAULT_PID = {
    "source": "", "name": "Built-in SPIKE PID",
    "functions": {
        "drive": "gyroDrive", "slow_drive": "gyroDriveSlow", "turn": "doubleTurn",
        "reset_gyro": "resetGyro", "get_yaw": "getYaw", "attachment": "attachmentTo",
        "reset_attachment": "resetAttachment",
    },
    "arguments": {
        "drive": ["distance", "speed", "heading"],
        "slow_drive": ["distance", "speed", "heading"],
        "turn": ["heading", "direction", "speed"],
        "reset_gyro": [], "get_yaw": [],
        "attachment": ["port", "position", "speed"], "reset_attachment": ["port"],
    },
    "distance_unit": "cm", "speed_unit": "percent", "turn_mode": "absolute",
    "source_ports": {"left": "F", "right": "E", "attachment_1": "C", "attachment_2": "D"},
    "constants": {}, "startup_calls": ["run5"],
}

_TOKENS = {
    "drive": {"distance", "speed", "heading", "timeout"},
    "slow_drive": {"distance", "speed", "heading", "timeout"},
    "turn": {"heading", "direction", "speed", "timeout"},
    "reset_gyro": set(), "get_yaw": set(),
    "attachment": {"port", "position", "speed", "timeout"},
    "reset_attachment": {"port"},
}


def valid_name(value: object) -> bool:
    return isinstance(value, str) and value.isascii() and value.isidentifier() and not keyword.iskeyword(value)


def parse_source(source: str) -> ast.Module:
    if not isinstance(source, str):
        raise ValueError("PID source must be a string")  # noqa: TRY004 - profile API uses ValueError throughout.
    if len(source) > 200000:
        raise ValueError("PID source exceeds 200000 characters")
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid PID Python: {exc}") from exc


def validate_profile(profile: dict) -> dict:
    """Validate a partial profile and return an independent, complete profile."""
    if not isinstance(profile, dict):
        raise ValueError("pid must be an object")  # noqa: TRY004
    unknown = set(profile) - set(DEFAULT_PID)
    if unknown:
        raise ValueError(f"Unknown PID keys: {', '.join(map(str, unknown))}")
    result = copy.deepcopy(DEFAULT_PID)
    for key, value in profile.items():
        if key in ("functions", "arguments", "source_ports"):
            if not isinstance(value, dict) or set(value) - set(DEFAULT_PID[key]):
                raise ValueError(f"Invalid PID {key} keys")
            result[key].update(copy.deepcopy(value))
        else:
            result[key] = copy.deepcopy(value)
    if not isinstance(result["name"], str) or not result["name"].strip() or len(result["name"]) > 200:
        raise ValueError("PID name must contain 1–200 characters")
    if any(ord(c) < 32 for c in result["name"]):
        raise ValueError("PID name must be a single line")
    result["name"] = result["name"].strip()
    parse_source(result["source"])
    for role, name in result["functions"].items():
        if name != "" and not valid_name(name):
            raise ValueError(f"Invalid PID function name for {role}")
    for role, tokens in result["arguments"].items():
        if (not isinstance(tokens, list) or any(not isinstance(t, str) for t in tokens)
                or any(t not in _TOKENS[role] for t in tokens) or len(set(tokens)) != len(tokens)):
            raise ValueError(f"Invalid PID argument tokens for {role}")
    for key, allowed in (("distance_unit", ("cm", "degrees", "rotations")),
                         ("speed_unit", ("percent", "dps")), ("turn_mode", ("absolute", "relative"))):
        if result[key] not in allowed:
            raise ValueError(f"PID {key} must be one of {', '.join(allowed)}")
    ports = result["source_ports"]
    if any(not isinstance(p, str) or p not in tuple("ABCDEF") for p in ports.values()):
        raise ValueError("PID source ports must be letters A–F")
    if len(set(ports.values())) != 4:
        raise ValueError("PID source ports must all be different")
    constants = result["constants"]
    if not isinstance(constants, dict):
        raise ValueError("PID constants must be an object of finite numbers")  # noqa: TRY004
    for name, value in constants.items():
        if (not valid_name(name) or isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError(f"Invalid PID constant {name!r}: expected a name and finite number")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"Invalid PID constant {name!r}: expected a finite number")
    calls = result["startup_calls"]
    if not isinstance(calls, list) or any(not valid_name(n) for n in calls) or len(set(calls)) != len(calls):
        raise ValueError("PID startup_calls must be distinct Python function names")
    return result


def profile_for(settings) -> dict:
    try:
        profile = settings.section("pid")
    except KeyError:  # Also supports settings created before PID profiles were introduced.
        profile = {}
    return validate_profile(profile)


def effective_pid_source(settings) -> str:
    profile = profile_for(settings)
    source = profile["source"] or settings.pid_path.read_text(encoding="utf8")
    parse_source(source)
    return source


def source_span(source: str, node: ast.AST) -> tuple[int, int]:
    """AST columns are UTF-8 bytes, whereas Python string slices use characters."""
    # Python recognizes only LF, CRLF and CR, not splitlines()' Unicode separators.
    line_starts = [0] + [match.end() for match in re.finditer(r"\r\n?|\n", source)]

    def offset(lineno: int, column: int) -> int:
        start = line_starts[lineno - 1]
        end = line_starts[lineno] if lineno < len(line_starts) else len(source)
        line = source[start:end]
        return start + len(line.encode("utf8")[:column].decode("utf8"))

    return offset(node.lineno, node.col_offset), offset(node.end_lineno, node.end_col_offset)


def edit_source(source: str, edits: list[tuple[int, int, str]]) -> str:
    boundary = len(source)
    for start, end, replacement in sorted(edits, reverse=True):
        if end > boundary:
            raise ValueError("Overlapping PID source edits")
        source = source[:start] + replacement + source[end:]
        boundary = start
    return source


def binding_names(node: ast.AST) -> set[str]:
    """Names written in this scope; nested function/class locals are excluded."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                for alias in node.names}
    if isinstance(node, ast.Lambda):
        return set()
    names = {node.id} if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) else set()
    if isinstance(node, ast.ExceptHandler) and node.name:
        names.add(node.name)
    for child in ast.iter_child_nodes(node):
        names.update(binding_names(child))
    return names


def _import_entries(node: ast.AST) -> dict[str, str]:
    if isinstance(node, ast.Import):
        # `import hub.port` binds `hub`, not an alias for `hub.port`.
        return {alias.asname or alias.name.split(".")[0]: alias.name if alias.asname else alias.name.split(".")[0]
                for alias in node.names}
    if isinstance(node, ast.ImportFrom) and node.module:
        return {alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names}
    return {}


def import_bindings(tree: ast.Module) -> dict[str, str]:
    """Imports whose names survive module initialization without rebinding."""
    bindings = {}
    for node in tree.body:
        for name in binding_names(node):
            bindings.pop(name, None)
        bindings.update(_import_entries(node))
    return bindings


def update_port_bindings(bindings: dict[str, str], node: ast.AST) -> None:
    """Advance static import/port aliases, invalidating every unsupported write."""
    name = assignment_name(node)
    letter = port_letter(node.value, bindings) if name else None
    for written in binding_names(node):
        bindings.pop(written, None)
    bindings.update(_import_entries(node))
    if letter:
        bindings[name] = f"hub.port.{letter}"


def qualified_name(node: ast.AST, bindings: dict) -> str:
    if isinstance(node, ast.Name):
        return bindings.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        parent = qualified_name(node.value, bindings)
        return f"{parent}.{node.attr}" if parent else ""
    return ""


def port_letter(node: ast.AST, bindings: dict) -> str | None:
    name = qualified_name(node, bindings)
    return name[-1] if name.startswith("hub.port.") and name[9:] in tuple("ABCDEF") else None


def assignment_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return node.target.id
    return None


def function_parameters(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict]:
    positional = node.args.posonlyargs + node.args.args
    defaults = [None] * (len(positional) - len(node.args.defaults)) + list(node.args.defaults)
    parameters = []
    for arg, default in zip(positional + node.args.kwonlyargs, defaults + node.args.kw_defaults):
        value = None
        if default is not None:
            try:
                value = ast.literal_eval(default)
                if (not isinstance(value, (str, int, float, bool, type(None)))
                        or (type(value) in (int, float) and not math.isfinite(value))):
                    value = ast.unparse(default)
            except (ValueError, TypeError, OverflowError):
                value = ast.unparse(default)
        parameters.append({"name": arg.arg, "required": default is None, "default": value})
    for arg, prefix in ((node.args.vararg, "*"), (node.args.kwarg, "**")):
        if arg:
            parameters.append({"name": prefix + arg.arg, "required": False, "default": None})
    return parameters


def module_statements(tree: ast.AST):
    """Walk initialization suites, not function/class bodies."""
    for child in ast.iter_child_nodes(tree):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield child
        yield from module_statements(child)


def analyze_source(source: str) -> dict:
    tree = parse_source(source)
    bindings = import_bindings(tree)
    functions, constants, warnings, detected = [], {}, [], {}
    port_bindings = {}
    paired = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append({"name": node.name, "parameters": function_parameters(node),
                              "async": isinstance(node, ast.AsyncFunctionDef)})
            if node.decorator_list or node.args.vararg or node.args.kwarg:
                warnings.append(f"{node.name}: decorated/variadic functions need a plain explicit wrapper")
        for written in binding_names(node):
            constants.pop(written, None)
        name = assignment_name(node)
        if name:
            try:
                value = ast.literal_eval(node.value)
                if type(value) in (int, float) and math.isfinite(value):
                    constants[name] = value
            except (ValueError, TypeError, OverflowError):
                pass
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for call in ast.walk(node):
                if (isinstance(call, ast.Call) and qualified_name(call.func, port_bindings) == "motor_pair.pair"
                        and len(call.args) >= 3):
                    for role, arg in zip(("left", "right"), call.args[1:3]):
                        if letter := port_letter(arg, port_bindings):
                            paired[role] = letter
        update_port_bindings(port_bindings, node)
    for name, value in port_bindings.items():
        if not value.startswith("hub.port.") or value[9:] not in tuple("ABCDEF"):
            continue
        key = name.lower().replace("_", "")
        for role, labels in {"left": ("leftport", "leftmotor", "left"),
                             "right": ("rightport", "rightmotor", "right"),
                             "attachment_1": ("att1port", "attachment1", "attachment1port"),
                             "attachment_2": ("att2port", "attachment2", "attachment2port")}.items():
            if key in labels:
                detected[role] = value[-1]
    for role, letter in paired.items():
        if role in detected and detected[role] != letter:
            warnings.append(f"Multiple {role} drive ports; select source_ports explicitly")
        else:
            detected[role] = letter
    ports = sorted({letter for n in ast.walk(tree) if (letter := port_letter(n, bindings))})
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and qualified_name(node.func, bindings) == "motor_pair.pair"
                and len(node.args) >= 3):
            for role, arg in zip(("left", "right"), node.args[1:3]):
                letter = port_letter(arg, bindings)
                if letter:
                    if role in detected and detected[role] != letter:
                        warnings.append(f"Multiple {role} drive ports; select source_ports explicitly")
                    else:
                        detected[role] = letter
    startup = []

    def startup_candidates(statements, aliases):
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                aliases[node.name] = node.name
                continue
            if isinstance(node, ast.If):
                yes, no = dict(aliases), dict(aliases)
                startup_candidates(node.body, yes)
                startup_candidates(node.orelse, no)
                aliases.clear()
                aliases.update({name: value for name, value in yes.items() if no.get(name) == value})
                continue
            if isinstance(node, ast.ClassDef):
                startup_candidates(node.body, dict(aliases))
            else:
                for call in ast.walk(node):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                        identity = aliases.get(call.func.id)
                        if identity and identity not in startup:
                            startup.append(identity)
            name = assignment_name(node)
            identity = aliases.get(node.value.id) if name and isinstance(node.value, ast.Name) else None
            for written in binding_names(node):
                aliases.pop(written, None)
            if identity:
                aliases[name] = identity

    startup_candidates(tree.body, {})
    if startup:
        warnings.append("Startup candidates include setup: select only mission entries to disable")
    if any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(tree) if n not in tree.body):
        warnings.append("Function-local imports cannot be statically rewired; use module-level hardware imports")
    return {"functions": functions, "constants": constants, "ports": ports,
            "source_ports": detected, "startup_calls": startup, "warnings": warnings}
