"""Python 3 / pid_inference.py: bounded, non-executing SPIKE PID setup inference.

The returned PID is a replacement profile, not a patch to an old profile. Source
text and custom tuning expressions are retained verbatim. ``ready`` describes a
statically understood drive/turn contract, not physical wiring or calibration.
Only the port-selection UI can confirm the robot's actual motor connections.
"""
from __future__ import annotations

import ast
import copy
import math
from dataclasses import dataclass, field
from itertools import pairwise

from .pid_profile import (
    DEFAULT_PID,
    analyze_source,
    assignment_name,
    binding_names,
    function_parameters,
    import_bindings,
    module_statements,
    parse_source,
    port_letter,
    qualified_name,
    update_port_bindings,
)
from .settings import CALIBRATION_KEYS, LIMITS


def _key(name):
    return name.lower().replace("_", "")


_FUNCTIONS = {
    "drive": ("gyroDrive", "gyro_straight", "drive_straight", "straight", "drive_distance", "drive", "travel", "move_straight"),
    "slow_drive": ("gyroDriveSlow", "drive_straight_slow", "slow_drive", "drive_slow", "slow_straight"),
    "turn": ("doubleTurn", "gyro_turn", "turn_to", "turn_to_heading", "turn", "pivot", "rotate", "turn_relative"),
    "reset_gyro": ("resetGyro", "reset_yaw", "zero_gyro", "zero_heading", "reset_heading"),
    "get_yaw": ("getYaw", "get_heading", "read_yaw", "read_heading", "yaw", "heading"),
    "attachment": ("attachmentTo", "attachment_to", "move_attachment_to", "attachment_position", "set_attachment", "move_attachment"),
    "reset_attachment": ("resetAttachment", "reset_attachment", "zero_attachment", "reset_attachment_position"),
}
_PARAMETERS = {
    "distance": {"distance", "dist", "d", "cm", "centimeters", "centimetres", "distancecm", "distcm", "degrees", "degree", "deg", "distancedeg", "distancedegrees", "motordegrees", "rotations", "revolutions", "revs"},
    "speed": {"speed", "spd", "s", "power", "velocity", "vel", "v", "pct", "percent", "percentage", "speedpct", "speedpercent", "speeddps", "dps", "maxspeed", "maxvelocity", "topspeed"},
    "heading": {"heading", "target", "targetheading", "targetangle", "targetyaw", "angle", "yaw", "h", "absoluteheading", "relativeangle", "deltaangle", "degrees", "degree", "deg"},
    "direction": {"direction", "dir", "turndirection"},
    "port": {"port", "p", "motor", "motorport", "attachment", "attachmentport", "socket"},
    "position": {"position", "pos", "target", "targetposition", "angle", "degrees", "degree", "deg"},
    "timeout": {"timeout", "timeoutms", "timelimit", "timelimitms", "maxdurationms"},
}
_ROLE_TOKENS = {
    "drive": ("distance", "speed", "heading", "timeout"),
    "slow_drive": ("distance", "speed", "heading", "timeout"),
    "turn": ("heading", "direction", "speed", "timeout"),
    "reset_gyro": (), "get_yaw": (),
    "attachment": ("port", "position", "speed", "timeout"),
    "reset_attachment": ("port",),
}
_ESSENTIAL = {
    "drive": {"distance", "speed"}, "slow_drive": {"distance", "speed"},
    "turn": {"heading", "speed"}, "attachment": {"port", "position", "speed"},
    "reset_attachment": {"port"}, "reset_gyro": set(), "get_yaw": set(),
}
_CAL_ALIASES = {
    "DEG_PER_CM": ("degrees_per_cm", "cm_to_deg", "motor_degrees_per_cm"),
    "MAX_DEG": ("max_dps", "max_speed_dps", "max_motor_dps"),
    "MAX_DRIVE_PCT": ("max_speed_pct", "max_drive_percent"),
    "KP_DRIVE": ("drive_kp",), "KI_DRIVE": ("drive_ki",), "KD_DRIVE": ("drive_kd",),
    "KP_TURN": ("turn_kp",), "KP_SINGLE": ("single_kp",),
    "MIN_TURN_DEG": ("min_turn_dps",), "TURN_TOLERANCE": ("turn_tolerance_deg",),
    "ATT_MAX_DEG": ("attachment_max_dps", "att_max_dps"),
    "TRACK_CM": ("track_width_cm", "wheel_track_cm", "axle_track_cm", "axle_width_cm"),
}
_CM_FACTORS = {_key(n) for n in ("DEG_PER_CM", *_CAL_ALIASES["DEG_PER_CM"])}
_MAX_SPEEDS = {_key(n) for n in ("MAX_DEG", "ATT_MAX_DEG", *_CAL_ALIASES["MAX_DEG"], *_CAL_ALIASES["ATT_MAX_DEG"])}
_UNKNOWN = object()
_MOTION_CALLS = {
    "motor_pair.move_tank", "motor_pair.move", "motor.run", "motor.run_for_degrees",
    "motor.run_to_relative_position", "motor.run_to_absolute_position",
}


def _number(value):
    # Check magnitude before float conversion: a 400-digit integer is valid AST.
    return type(value) in (int, float) and abs(value) <= 1e12 and math.isfinite(value)


def _arithmetic(op, left, right):
    """No dispatch to source objects: operands are bounded built-in numbers."""
    if not _number(left) or not _number(right):
        return _UNKNOWN
    try:
        if isinstance(op, ast.Add):
            value = left + right
        elif isinstance(op, ast.Sub):
            value = left - right
        elif isinstance(op, ast.Mult):
            value = left * right
        elif isinstance(op, ast.Div):
            value = left / right
        elif isinstance(op, ast.FloorDiv):
            value = left // right
        elif isinstance(op, ast.Mod):
            value = left % right
        elif isinstance(op, ast.Pow) and abs(right) <= 12:
            value = left ** right
        else:
            return _UNKNOWN
        return value if _number(value) else _UNKNOWN
    except (ArithmeticError, ValueError, TypeError):
        return _UNKNOWN


def _literal(node, values, bindings, depth=0):
    if depth > 32:
        return _UNKNOWN
    if isinstance(node, ast.Constant):
        value = node.value
        if _number(value) or isinstance(value, str) and len(value) <= 200:
            return value
    elif isinstance(node, ast.Name) and node.id in values:
        return values[node.id]
    elif isinstance(node, (ast.Name, ast.Attribute)):
        return {"math.pi": math.pi, "math.tau": math.tau, "math.e": math.e}.get(qualified_name(node, bindings), _UNKNOWN)
    elif isinstance(node, ast.UnaryOp):
        value = _literal(node.operand, values, bindings, depth + 1)
        if _number(value):
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return value
    elif isinstance(node, ast.BinOp):
        return _arithmetic(node.op, _literal(node.left, values, bindings, depth + 1),
                           _literal(node.right, values, bindings, depth + 1))
    return _UNKNOWN


def _constants(tree, bindings, definitions=None):
    values, expressions = {}, {}
    unstable = set()
    current_bindings = {}
    for node in tree.body:
        if definitions is not None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definitions[id(node)] = (dict(values), dict(expressions))
        name = assignment_name(node)
        value = _literal(node.value, values, current_bindings) if name else _UNKNOWN
        for written in binding_names(node):
            values.pop(written, None)
            if written != name:
                unstable.add(written)
        update_port_bindings(current_bindings, node)
        if name:
            expressions[name] = node.value
            if value is not _UNKNOWN:
                values[name] = value
                unstable.discard(name)
            else:
                unstable.add(name)
    # A later runtime global write also makes the global lookup nonconstant.
    runtime_globals = {name for n in ast.walk(tree) if isinstance(n, ast.Global) for name in n.names}
    unstable.update(runtime_globals)
    for name in runtime_globals:
        values.pop(name, None)
    return values, expressions, unstable


def _arguments(fn, role):
    if fn.decorator_list or fn.args.vararg or fn.args.kwarg or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
        return None, "decorated, variadic or generator functions need a plain module-level wrapper"
    tokens, stopped = [], False
    for param in function_parameters(fn):
        token = next((token for token in _ROLE_TOKENS[role] if _key(param["name"]) in _PARAMETERS[token]), None)
        if stopped or token is None or token in tokens:
            stopped = True
            if param["required"]:
                return None, f"required parameter {param['name']!r} has no supported automatic mapping"
        else:
            tokens.append(token)
    if not _ESSENTIAL[role] <= set(tokens):
        return None, "the callable does not expose the movement parameters needed by the recorder"
    return tokens, ""


def _advance_functions(node, scope):
    """Keep function identities, including uncertainty, in initialization order."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope[node.name] = frozenset({node})
        return
    if isinstance(node, ast.If):
        branches = [dict(scope), dict(scope)]
        for suite, branch in zip((node.body, node.orelse), branches):
            for child in suite:
                _advance_functions(child, branch)
        for name in branches[0].keys() | branches[1].keys():
            scope[name] = branches[0].get(name, frozenset({None})) | branches[1].get(name, frozenset({None}))
        return
    name = assignment_name(node)
    target = scope.get(node.value.id, frozenset({None})) if name and isinstance(node.value, ast.Name) else frozenset({None})
    for written in binding_names(node):
        scope[written] = frozenset({None})
    if name:
        scope[name] = target


def _function_aliases(tree, functions, issues=None):
    scope = {}
    for node in tree.body:
        _advance_functions(node, scope)
    aliases = {}
    labels = {_key(label) for names in _FUNCTIONS.values() for label in names}
    for name, targets in scope.items():
        target = next(iter(targets)) if len(targets) == 1 else None
        if (target is not None and functions.get(target.name) is target
                and scope.get(target.name) == frozenset({target})):
            aliases[name] = target.name
        elif issues is not None and _key(name) in labels and (name in functions or any(targets)):
            issues.append(f"{name} has an ambiguous or rebound function identity; use a stable plain module-level wrapper.")
    return aliases


def _choose_functions(tree, functions, aliases, bindings, issues, notes):
    selected, arguments = {}, {}
    for role, labels in _FUNCTIONS.items():
        candidates = {}
        for alias, target in aliases.items():
            if target not in functions:
                continue
            normalized = [_key(label) for label in labels]
            if _key(alias) in normalized:
                score = 1000 - normalized.index(_key(alias))
                candidates[target] = max(score, candidates.get(target, 0))
        if not candidates:
            for name, fn in functions.items():
                if name.startswith("_") or aliases.get(name) != name:
                    continue
                tokens, _ = _arguments(fn, role)
                calls = {qualified_name(n.func, bindings) for n in ast.walk(fn) if isinstance(n, ast.Call)}
                structural = (role == "drive" and tokens and "distance" in tokens and "motor.relative_position" in calls
                              or role == "reset_gyro" and tokens == [] and "hub.motion_sensor.reset_yaw" in calls
                              or role == "get_yaw" and tokens == [] and "hub.motion_sensor.tilt_angles" in calls
                              and any(isinstance(n, ast.Return) for n in ast.walk(fn)))
                if structural:
                    candidates[name] = 100
        if not candidates:
            selected[role], arguments[role] = "", []
            if role in ("drive", "turn", "reset_gyro"):
                issues.append(f"No supported {role.replace('_', ' ')} function was found. Paste the complete PID library with its plain movement wrappers.")
            else:
                notes.append(f"No {role.replace('_', ' ')} wrapper was detected; that optional capability is unavailable.")
            continue
        score = max(candidates.values())
        winners = sorted(name for name in candidates if candidates[name] == score)
        if len(winners) != 1:
            selected[role], arguments[role] = "", []
            issues.append(f"Multiple equally plausible {role} functions ({', '.join(winners)}); provide a single named movement wrapper in the PID source.")
            continue
        name = winners[0]
        fn = functions[name]
        tokens, error = _arguments(fn, role)
        selected[role], arguments[role] = name, tokens or []
        if error:
            issues.append(f"{name}: {error}. Use a plain wrapper in the PID source.")
        overwritten = any((assignment_name(n) == name or name in import_bindings(ast.Module(body=[n], type_ignores=[])))
                          for n in tree.body if n.lineno > fn.lineno)
        overwritten |= any(isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))
                           and n.id == name and n.lineno > fn.lineno for n in module_statements(tree))
        if overwritten:
            issues.append(f"{name} is rebound after its definition; export needs a stable module-level function.")
    return selected, arguments


@dataclass
class _Flow:
    deps: set = field(default_factory=set)
    names: set = field(default_factory=set)
    tags: set = field(default_factory=set)
    opaque: set = field(default_factory=set)
    yaw: dict = field(default_factory=dict)
    number: object = _UNKNOWN


def _join(*flows):
    result = _Flow()
    for flow in flows:
        result.deps |= flow.deps
        result.names |= flow.names
        result.tags |= flow.tags
        result.opaque |= flow.opaque
        for key, value in flow.yaw.items():
            result.yaw[key] = value  # Branch union, not arithmetic addition.
    if len(flows) == 1:
        result.number = flows[0].number
    return result


class _Semantics:
    """Small abstract interpreter: tracks dependencies, never runs source calls."""

    def __init__(self, functions, aliases, bindings, values, expressions, profile, definitions=None):
        self.functions, self.aliases, self.bindings = functions, aliases, bindings
        self.values, self.expressions, self.profile = values, expressions, profile
        self.distance, self.speed, self.turn = set(), set(), set()
        self.opaque = set()
        self.budget = 12000
        self.stack = []
        self.reset_in_turn = {False}
        self.definitions = definitions or {}
        self.sign_erased = False
        self.role = ""
        self._global_cache = {}

    def global_value(self, name):
        if name in self._global_cache:
            return self._global_cache[name]
        result = _Flow(names={_key(name)}, number=self.values.get(name, _UNKNOWN))
        pending, seen = [name], set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            if len(seen) > 256:
                raise ValueError("Constant alias graph is too complex for bounded PID inference.")
            result.names.add(_key(current))
            if current in self.expressions:
                for node in ast.walk(self.expressions[current]):
                    self.budget -= 1
                    if self.budget <= 0:
                        raise ValueError("PID constant analysis exceeded its static budget.")
                    if isinstance(node, ast.Name):
                        pending.append(node.id)
        self._global_cache[name] = result
        return result

    def binary(self, op, left, right):
        result = _join(left, right)
        result.number = _arithmetic(op, left.number, right.number)
        if isinstance(op, (ast.Add, ast.Sub)):
            sign = -1 if isinstance(op, ast.Sub) else 1
            result.yaw = {key: left.yaw.get(key, 0) + sign * right.yaw.get(key, 0) for key in left.yaw.keys() | right.yaw.keys()}
            if (("speed_signed" in left.tags and "speed_bound" in right.tags)
                    or ("speed_signed" in right.tags and "speed_bound" in left.tags)):
                result.tags.discard("speed_erased")
        if isinstance(op, (ast.Mult, ast.Div)):
            if "distance" in result.deps and result.names & _CM_FACTORS:
                result.tags.discard("distance_raw")
                result.tags.add("cm")
            if "distance" in result.deps and isinstance(op, ast.Mult) and (left.number == 360 or right.number == 360):
                result.tags.discard("distance_raw")
                result.tags.add("rotations")
            if "encoder" in left.deps and isinstance(op, ast.Div):
                if right.names & _CM_FACTORS:
                    result.tags.add("cm")
                elif right.number == 360:
                    result.tags.add("rotations")
            if isinstance(op, ast.Div) and right.number == 100:
                result.tags.add("hundred")
            if "speed" in result.deps and "hundred" in result.tags and result.names & _MAX_SPEEDS:
                result.tags.add("percent")
            if "unknown_scale" in result.tags:
                result.opaque |= result.deps & {"distance", "speed"}
            if isinstance(op, ast.Mult) and "speed_sign_factor" in result.tags and "speed_erased" in result.tags:
                result.tags.discard("speed_erased")
                result.tags.discard("speed_sign_factor")
                result.tags.add("speed_signed")
        if (self.role == "turn" and isinstance(op, ast.Sub)
                and {"heading", "yaw"} <= result.deps and not result.opaque):
            coefficients = [v for v in result.yaw.values() if v]
            for reset in self.reset_in_turn:
                if reset or len(coefficients) >= 2 and abs(sum(coefficients)) < 1e-8:
                    self.turn.add("relative")
                elif len(coefficients) == 1:
                    self.turn.add("absolute")
        return result

    def default_value(self, fn, node):
        previous = self.values, self.expressions, self._global_cache
        self.values, self.expressions = self.definitions.get(id(fn), (self.values, self.expressions))
        self._global_cache = {}
        try:
            if any(isinstance(child, ast.Call) for child in ast.walk(node)):
                return _Flow(tags={"unknown_scale"})
            result = self.expression(node, {})
            if result.number is _UNKNOWN and not result.deps:
                result.tags.add("unknown_scale")
            return result
        finally:
            self.values, self.expressions, self._global_cache = previous

    def bind_helper(self, fn, args, keywords):
        positional = fn.args.posonlyargs + fn.args.args
        params = positional + fn.args.kwonlyargs
        if (fn.decorator_list or fn.args.vararg or fn.args.kwarg or None in keywords
                or len(args) > len(positional)):
            raise ValueError(f"{fn.name}: helper calls need a plain, statically bound signature.")
        child = {p.arg: value for p, value in zip(positional, args)}
        allowed = {p.arg for p in fn.args.args + fn.args.kwonlyargs}
        if any(name not in allowed or name in child for name in keywords):
            raise ValueError(f"{fn.name}: helper keyword arguments cannot be bound unambiguously.")
        child.update(keywords)
        defaults = [None] * (len(positional) - len(fn.args.defaults)) + fn.args.defaults + fn.args.kw_defaults
        for param, default in zip(params, defaults):
            if param.arg not in child:
                if default is None:
                    raise ValueError(f"{fn.name}: missing required helper argument {param.arg!r}.")
                child[param.arg] = self.default_value(fn, default)
        return child

    def conditional_value(self, test_node, test, body, orelse, left, right):
        result = _join(left, right)
        if not ("speed_signed" in test.tags and "speed_erased" not in test.tags
                and isinstance(test_node, ast.Compare) and isinstance(test_node.left, ast.Name)
                and len(test_node.ops) == 1 and isinstance(test_node.comparators[0], ast.Constant)
                and test_node.comparators[0].value == 0):
            return result
        op = test_node.ops[0]
        positive = isinstance(op, (ast.Gt, ast.GtE))
        negative = isinstance(op, (ast.Lt, ast.LtE))
        if not (positive or negative):
            return result
        if ((positive and left.number == 1 and right.number == -1)
                or (negative and left.number == -1 and right.number == 1)):
            result.deps.add("speed")
            result.tags.add("speed_sign_factor")

        def signed_name(node):
            if isinstance(node, ast.Name):
                return node.id, 1
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Name):
                return node.operand.id, -1
            return None, 0

        left_name, left_sign = signed_name(body)
        right_name, right_sign = signed_name(orelse)
        if left_name is not None and left_name == right_name and left_sign == -right_sign:
            if left_name == test_node.left.id:
                result.tags.discard("speed_signed")
                result.tags.add("speed_erased")
            elif "speed_erased" in result.tags and left_sign == (1 if positive else -1):
                result.tags.discard("speed_erased")
                result.tags.add("speed_signed")
        return result

    def expression(self, node, env):
        self.budget -= 1
        if self.budget <= 0:
            raise ValueError("PID inference exceeded its static analysis budget; simplify the movement wrappers.")
        if node is None:
            return _Flow()
        if isinstance(node, ast.Name):
            return env[node.id] if node.id in env else self.global_value(node.id)
        if isinstance(node, ast.Constant):
            return _Flow(number=node.value if _number(node.value) else _UNKNOWN)
        if isinstance(node, ast.UnaryOp):
            result = _join(self.expression(node.operand, env))
            if isinstance(node.op, ast.USub) and _number(result.number):
                result.number = -result.number
            return result
        if isinstance(node, ast.BinOp):
            return self.binary(node.op, self.expression(node.left, env), self.expression(node.right, env))
        if isinstance(node, ast.Call):
            name = qualified_name(node.func, self.bindings)
            args = [self.expression(n, env) for n in node.args]
            keywords = {n.arg: self.expression(n.value, env) for n in node.keywords}
            combined = _join(*args, *keywords.values())
            target = self.aliases.get(name, name)
            if name == "hub.motion_sensor.reset_yaw":
                if not args or args[0].number != 0:
                    raise ValueError("Turn gyro reset needs a statically known zero heading.")
                self.reset_in_turn = {True}
                return _Flow()
            if target == self.profile["functions"]["get_yaw"] or name == "hub.motion_sensor.tilt_angles":
                return _Flow(deps={"yaw"}, yaw={node.lineno: 1})
            if name == "motor.relative_position":
                return _Flow(deps={"encoder"})
            if target in self.functions and target not in self.stack and len(self.stack) < 8:
                fn = self.functions[target]
                if self.aliases.get(name) != target or any(isinstance(arg, ast.Starred) for arg in node.args):
                    raise ValueError(f"{name}: helper binding is unstable or uses unpacked arguments; use a plain explicit call.")
                child = self.bind_helper(fn, args, keywords)
                self.stack.append(target)
                try:
                    returns = self.statements(fn.body, child)
                finally:
                    self.stack.pop()
                return _join(*returns) if returns else _Flow()
            if name in ("abs", "int", "float", "round", "min", "max"):
                if "speed" in combined.deps and (name == "abs"
                        or name == "max" and any(_number(arg.number) and arg.number >= 0 for arg in args)
                        or name == "min" and any(_number(arg.number) and arg.number <= 0 for arg in args)):
                    combined.tags.discard("speed_signed")
                    combined.tags.add("speed_erased")
                if name in ("min", "max") and any("speed_bound" in arg.tags or
                        "speed" not in arg.deps and {"yaw", "heading"} & arg.deps for arg in args):
                    # A speed-dependent correction limit is not the drive command's sign.
                    combined.tags.add("speed_bound")
                return combined
            if name in ("print", "str", "repr"):
                return _Flow()
            if name in _MOTION_CALLS:
                if "speed" in combined.deps:
                    if "speed" in combined.opaque:
                        self.opaque.add("speed")
                    else:
                        self.speed.add("percent" if "percent" in combined.tags else "dps")
                    if self.role in ("drive", "slow_drive"):
                        self.sign_erased |= any("speed_erased" in value.tags
                                                for value in [*args, *keywords.values()])
                if name == "motor.run_for_degrees" and len(args) > 1 and "distance" in args[1].deps:
                    self.distance.update(self.distance_units(args[1], _Flow()))
                return _Flow()
            if name.startswith(("motor.", "motor_pair.", "time.", "hub.motion_sensor.")):
                return combined
            combined.opaque |= combined.deps & {"distance", "speed", "heading"}
            self.opaque |= combined.opaque & {"distance", "speed"}
            return combined
        if isinstance(node, ast.Compare):
            parts = [self.expression(n, env) for n in [node.left, *node.comparators]]
            for left, right in pairwise(parts):
                joined = _join(left, right)
                if {"distance", "encoder"} <= joined.deps:
                    if "distance" in joined.opaque:
                        self.opaque.add("distance")
                    else:
                        distance, encoder = (left, right) if "distance" in left.deps else (right, left)
                        self.distance.update(self.distance_units(distance, encoder))
            return _join(*parts)
        if isinstance(node, ast.IfExp):
            test = self.expression(node.test, env)
            left, right = self.expression(node.body, env), self.expression(node.orelse, env)
            return self.conditional_value(node.test, test, node.body, node.orelse, left, right)
        if isinstance(node, ast.Lambda):
            return _Flow()
        return _join(*(self.expression(n, env) for n in ast.iter_child_nodes(node) if isinstance(n, ast.expr)))

    @staticmethod
    def distance_units(distance, encoder):
        units = distance.tags & {"cm", "rotations"}
        if "distance_raw" in distance.tags:
            units |= encoder.tags & {"cm", "rotations"} or {"degrees"}
        return units or {"degrees"}

    def statements(self, statements, env):
        returns = []
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                value = self.expression(node.value, env)
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        env[target.id] = self.binary(node.op, env.get(target.id, self.global_value(target.id)), value) if isinstance(node, ast.AugAssign) else value
                    elif isinstance(target, (ast.Tuple, ast.List)):
                        for item in target.elts:
                            if isinstance(item, ast.Name):
                                env[item.id] = value
            elif isinstance(node, ast.Return):
                returns.append(self.expression(node.value, env))
                break
            elif isinstance(node, ast.If):
                test = self.expression(node.test, env)
                original_reset = set(self.reset_in_turn)
                branches, resets = [], set()
                for suite in (node.body, node.orelse):
                    branch = dict(env)
                    self.reset_in_turn = set(original_reset)
                    returns += self.statements(suite, branch)
                    branches.append(branch)
                    resets |= self.reset_in_turn
                self.reset_in_turn = resets
                for name in branches[0].keys() | branches[1].keys():
                    left, right = (branch.get(name, _Flow()) for branch in branches)
                    choices = []
                    for suite in (node.body, node.orelse):
                        choices.append(suite[0].value if len(suite) == 1 and assignment_name(suite[0]) == name
                                       else ast.Name(id=name))
                    env[name] = self.conditional_value(node.test, test, *choices, left, right)
            else:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.expr):
                        self.expression(child, env)
                suites = [getattr(node, name, []) for name in ("body", "orelse", "finalbody")]
                suites += [handler.body for handler in getattr(node, "handlers", [])]
                original_reset = set(self.reset_in_turn)
                for suite in suites:
                    branch = dict(env)
                    returns += self.statements(suite, branch)
                    for key, value in branch.items():
                        env[key] = value
                if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                    self.reset_in_turn |= original_reset
        return returns

    def inspect(self, role):
        self.role = role
        name = self.profile["functions"][role]
        if not name:
            return
        fn = self.functions[name]
        parameters = function_parameters(fn)
        env = {p["name"]: _Flow(deps={token}, names={_key(p["name"])}, tags={"distance_raw"} if token == "distance" else {"speed_signed"} if token == "speed" else set())
               for p, token in zip(parameters, self.profile["arguments"][role])}
        positional = fn.args.posonlyargs + fn.args.args
        defaults = [None] * (len(positional) - len(fn.args.defaults)) + fn.args.defaults + fn.args.kw_defaults
        for param, default in zip(positional + fn.args.kwonlyargs, defaults):
            if param.arg not in env and default is not None:
                env[param.arg] = self.default_value(fn, default)
        self.stack = [name]
        self.statements(fn.body, env)


def _infer_units(functions, aliases, bindings, values, expressions, profile, issues, notes, definitions=None):
    distances, speeds, modes = set(), set(), set()
    for role in ("drive", "slow_drive", "turn", "attachment"):
        name = profile["functions"][role]
        if not name:
            continue
        semantics = _Semantics(functions, aliases, bindings, values, expressions, profile, definitions)
        semantics.inspect(role)
        parameters = function_parameters(functions[name])
        names = {token: _key(p["name"]) for p, token in zip(parameters, profile["arguments"][role])}
        if role in ("drive", "slow_drive"):
            if not semantics.distance:
                param = names.get("distance", "")
                if param in ("cm", "centimeters", "centimetres", "distancecm", "distcm"):
                    semantics.distance.add("cm")
                elif param in ("degrees", "degree", "deg", "distancedeg", "distancedegrees", "motordegrees"):
                    semantics.distance.add("degrees")
                elif param in ("rotations", "revolutions", "revs"):
                    semantics.distance.add("rotations")
            distances |= semantics.distance
            if not semantics.distance and "DRIVE_DISTANCE_UNIT" not in values and "DISTANCE_UNIT" not in values:
                issues.append(f"{name}: distance units could not be established from encoder comparisons or delegation. Paste its complete movement helper implementation.")
        if not semantics.speed:
            if names.get("speed") in ("percent", "percentage", "pct", "speedpct", "speedpercent"):
                semantics.speed.add("percent")
            elif names.get("speed") in ("velocity", "vel", "dps", "speeddps", "maxvelocity"):
                semantics.speed.add("dps")
        speeds |= semantics.speed
        if not semantics.speed and "SPEED_UNIT" not in values:
            issues.append(f"{name}: speed units could not be established. Paste the helper that converts speed to motor velocity.")
        if role == "turn":
            modes |= semantics.turn
            if not modes and names.get("heading") in ("relativeangle", "deltaangle"):
                modes.add("relative")
        if semantics.opaque:
            issues.append(f"{name}: opaque helper calls transform {', '.join(sorted(semantics.opaque))}; include plain Python helper implementations.")
        if semantics.sign_erased:
            issues.append(f"{name}: motor commands erase the negative-speed reverse sign; preserve signed speed in a plain movement wrapper.")
    for key, evidence, metadata, allowed in (
        ("distance_unit", distances, ("DRIVE_DISTANCE_UNIT", "DISTANCE_UNIT"), {"cm", "degrees", "rotations"}),
        ("speed_unit", speeds, ("SPEED_UNIT",), {"percent", "dps"}),
        ("turn_mode", modes, ("TURN_MODE",), {"absolute", "relative"}),
    ):
        declared = [values[n] for n in metadata if n in values]
        if declared:
            if any(not isinstance(v, str) or v not in allowed for v in declared) or len(set(declared)) != 1:
                issues.append(f"Invalid {metadata[0]} declaration in the PID source; supported values are {', '.join(sorted(allowed))}.")
                continue
            if evidence and evidence != {declared[0]}:
                issues.append(f"{metadata[0]} contradicts detected movement behavior ({', '.join(sorted(evidence))}). Use consistent public movement wrappers.")
            profile[key] = declared[0]
            notes.append(f"{key.replace('_', ' ').capitalize()}: {declared[0]} (source metadata).")
        elif len(evidence) == 1:
            profile[key] = next(iter(evidence))
            notes.append(f"{key.replace('_', ' ').capitalize()}: {profile[key]} (static movement analysis).")
        elif len(evidence) > 1:
            issues.append(f"The PID mixes incompatible {key.replace('_', ' ')} conventions ({', '.join(sorted(evidence))}); its public wrappers must use one convention.")
        else:
            issues.append(f"The PID's {key.replace('_', ' ')} is not statically identifiable. Paste the complete PID implementation or use the provided PID template.")


def _ports(tree, bindings, functions, profile, issues, notes):
    found, attachment_ports = {}, []
    port_declarations = set()

    def assign(role, value):
        if value is None:
            return
        if role in found and found[role] != value:
            issues.append(f"Source wiring assigns multiple ports to {role}; use one static wiring declaration in the PID source.")
        else:
            found[role] = value

    labels = {
        "left": {"left", "leftport", "leftmotor", "leftmotorport", "motorleft"},
        "right": {"right", "rightport", "rightmotor", "rightmotorport", "motorright"},
        "attachment_1": {"att1", "att1port", "attachment1", "attachment1port", "attachment1motor"},
        "attachment_2": {"att2", "att2port", "attachment2", "attachment2port", "attachment2motor"},
    }
    mapped = {profile["functions"][role]: profile["arguments"][role]
              for role in ("attachment", "reset_attachment") if profile["functions"][role]}

    def inspect(node, current):
        for call in ast.walk(node):
            if not isinstance(call, ast.Call):
                continue
            name = qualified_name(call.func, current)
            if name == "motor_pair.pair":
                if len(call.args) < 3 or any(port_letter(arg, current) is None for arg in call.args[1:3]):
                    issues.append("Computed/integer motor pairing cannot be rewired automatically; use static hub.port references in the PID source.")
                else:
                    for role, arg in zip(("left", "right"), call.args[1:3]):
                        assign(role, port_letter(arg, current))
            candidate = None
            if name in mapped and "port" in mapped[name]:
                index = mapped[name].index("port")
                if len(call.args) > index:
                    candidate = port_letter(call.args[index], current)
                else:
                    params = function_parameters(functions[name])
                    candidate = next((port_letter(k.value, current) for k in call.keywords if k.arg == params[index]["name"]), None)
            elif name in ("motor.run", "motor.run_to_relative_position", "motor.run_to_absolute_position") and call.args:
                candidate = port_letter(call.args[0], current)
            if candidate and candidate not in attachment_ports:
                attachment_ports.append(candidate)

    def visit(statements, current):
        for node in statements:
            name = assignment_name(node)
            if name and port_letter(node.value, current):
                port_declarations.add(name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                update_port_bindings(current, node)
                continue
            if isinstance(node, ast.If):
                inspect(node.test, current)
                yes, no = dict(current), dict(current)
                visit(node.body, yes)
                visit(node.orelse, no)
                current.clear()
                current.update({name: value for name, value in yes.items() if no.get(name) == value})
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)):
                # Conditional/loop writes cannot supply a guaranteed static port.
                for written in binding_names(node):
                    current.pop(written, None)
                inspect(node, current)
            else:
                inspect(node, current)
                update_port_bindings(current, node)

    current = {}
    visit(tree.body, current)
    declared = {name for node in tree.body for name in binding_names(node)}
    for name in declared:
        if (any(_key(name) in names for names in labels.values()) and name not in current
                and (_key(name) not in {"left", "right"} or name in port_declarations)):
            issues.append(f"Source port {name} is not a stable hub.port binding; use a static wiring declaration.")
    for name in current:
        for role, names in labels.items():
            if _key(name) in names:
                assign(role, port_letter(ast.Name(id=name), current))
    for fn in functions.values():
        local = dict(current)
        for param in function_parameters(fn):
            local.pop(param["name"], None)
        for node in fn.body:
            for written in binding_names(node):
                local.pop(written, None)
        visit(fn.body, local)
    for candidate in attachment_ports:
        if candidate in found.values():
            continue
        role = next((r for r in ("attachment_1", "attachment_2") if r not in found), None)
        if role:
            found[role] = candidate
        else:
            issues.append("More than two attachment ports occur in the PID; the recorder supports two attachment roles.")
    if len(set(found.values())) != len(found):
        issues.append("Source motor roles share a port; four distinct role ports are required for reliable rewiring.")
    detected = dict(found)
    used = set()
    for role in DEFAULT_PID["source_ports"]:
        if role in found and found[role] not in used:
            used.add(found[role])
        else:
            preferred = DEFAULT_PID["source_ports"][role]
            available = [p for p in preferred + "ABCDEF" if p not in used and p not in detected.values()]
            found[role] = available[0]
            used.add(found[role])
            notes.append(f"No source port for {role.replace('_', ' ')} was identifiable; {found[role]} is an unused source-map placeholder.")
    notes.append("Source ports describe code wiring only. Confirm the actual desired motor ports using the port selectors; no physical wiring was auto-detected.")
    profile["source_ports"] = found
    return detected


def _startup(tree, functions, aliases, bindings, profile, issues, notes):
    moving = {profile["functions"][role] for role in ("drive", "slow_drive", "turn", "attachment")} - {""}
    selected = []
    budget = 30000

    def motion(targets, scope, imports):
        nonlocal budget
        pending, seen = list(targets), set()
        while pending:
            fn = pending.pop()
            if fn is None or fn in seen:
                continue
            seen.add(fn)
            if fn.name in moving:
                return True
            for child in ast.walk(fn):
                budget -= 1
                if budget <= 0:
                    raise ValueError("Startup analysis exceeded its static budget; simplify the mission entry wrappers.")
                if isinstance(child, ast.Call) and qualified_name(child.func, imports) in _MOTION_CALLS:
                    return True
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Name):
                    pending.extend(scope.get(child.func.id, ()))
        return False

    def active(scope, imports):
        return {name for name, targets in scope.items() if motion(targets, scope, imports)}

    def entry(node, scope, imports, moving_aliases):
        if isinstance(node, ast.Await):
            return entry(node.value, scope, imports, moving_aliases)
        if not isinstance(node, ast.Call):
            return None
        if isinstance(node.func, ast.Name) and node.func.id in moving_aliases:
            if node.keywords or any(isinstance(n, ast.Call) for arg in node.args for n in ast.walk(arg)):
                return None
            targets = scope[node.func.id]
            target = next(iter(targets)) if len(targets) == 1 else None
            if target is not None and functions.get(target.name) is target:
                return target.name
            return None
        if qualified_name(node.func, imports) in ("runloop.run", "asyncio.run", "print") and len(node.args) == 1 and not node.keywords:
            return entry(node.args[0], scope, imports, moving_aliases)
        return None

    def check(node, scope, imports, allowed=True):
        moving_aliases = active(scope, imports)
        parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
        calls = [n for n in ast.walk(node) if isinstance(n, ast.Call)
                 and (isinstance(n.func, ast.Name) and n.func.id in moving_aliases
                      or qualified_name(n.func, imports) in _MOTION_CALLS)]
        if calls:
            name = entry(node.value, scope, imports, moving_aliases) if allowed and isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign)) else None
            if name:
                if name not in selected:
                    selected.append(name)
            else:
                issues.append(f"Startup motion on line {node.lineno} is mixed with setup/dispatch or has an ambiguous binding; use a plain mission entry.")
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load) and child.id in moving_aliases:
                parent = parents.get(child)
                if (isinstance(parent, ast.Call) and parent.func is child
                        or allowed and parent is not None and assignment_name(parent) and parent.value is child):
                    continue
                issues.append(f"Computed startup dispatch references {child.id}; call a plain mission entry instead of passing/storing a motion callback.")

    def visit(statements, scope, imports, allowed=True):
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                initializers = list(node.decorator_list)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    initializers += list(node.args.defaults) + [n for n in node.args.kw_defaults if n]
                else:
                    initializers += node.bases + [k.value for k in node.keywords]
                    visit(node.body, dict(scope), dict(imports), False)
                for initializer in initializers:
                    check(initializer, scope, imports, False)
            elif isinstance(node, ast.If):
                check(node.test, scope, imports, False)
                branches = [dict(scope), dict(scope)]
                import_branches = [dict(imports), dict(imports)]
                for suite, branch, imported in zip((node.body, node.orelse), branches, import_branches):
                    visit(suite, branch, imported, allowed)
                for name in branches[0].keys() | branches[1].keys():
                    scope[name] = branches[0].get(name, frozenset({None})) | branches[1].get(name, frozenset({None}))
                imports.clear()
                imports.update({name: value for name, value in import_branches[0].items() if import_branches[1].get(name) == value})
                continue
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)):
                check(node, scope, imports, False)
                for suite in (getattr(node, "body", []), getattr(node, "orelse", []), getattr(node, "finalbody", [])):
                    visit(suite, dict(scope), dict(imports), False)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, dict(scope), dict(imports), False)
            else:
                check(node, scope, imports, allowed)
            _advance_functions(node, scope)
            update_port_bindings(imports, node)
    visit(tree.body, {}, {})
    profile["startup_calls"] = selected
    if selected:
        notes.append(f"Export disables motion entry calls: {', '.join(selected)}. Independent initialization calls are preserved.")


def infer_pid_setup(source: str) -> dict:
    """Infer a fresh, complete profile and detected settings without executing input.

    Missing optional capabilities are empty mappings. An unsupported/ambiguous
    core contract returns ``ready=False`` with source-level repair explanations;
    it never requests manual function/argument/unit/calibration configuration.
    ``analysis.constants`` also includes safely resolved arithmetic/custom values.
    Numeric custom source assignments need no overrides, so ``pid.constants`` is
    reset to an empty replacement dictionary. Consumers must replace that map.
    """
    profile = copy.deepcopy(DEFAULT_PID)
    profile.update(source=source if isinstance(source, str) else "", name="Imported PID", constants={}, startup_calls=[])
    profile["functions"] = {role: "" for role in DEFAULT_PID["functions"]}
    profile["arguments"] = {role: [] for role in DEFAULT_PID["arguments"]}
    result = {"analysis": {"functions": [], "constants": {}, "ports": [], "source_ports": {}, "startup_calls": [], "warnings": []},
              "values": {"pid": profile, "calibration": {}, "attachments": {}, "simulator": {}},
              "ready": False, "issues": [], "notes": []}
    issues, notes = result["issues"], result["notes"]
    try:
        tree = parse_source(source)
        if sum(1 for _ in ast.walk(tree)) > 30000:
            raise ValueError("PID source is too complex for bounded automatic inference; paste only the PID library and its movement wrappers.")
        if not tree.body:
            raise ValueError("Paste or upload the complete Python PID source first.")
        result["analysis"] = analyze_source(source)
        bindings = import_bindings(tree)
        definitions = {}
        values, expressions, unstable = _constants(tree, bindings, definitions)
        result["analysis"]["constants"] = {name: value for name, value in values.items() if _number(value)}
        for canonical in (*CALIBRATION_KEYS, "ATT_MAX_DEG", "TRACK_CM"):
            labels = {_key(canonical), *(_key(n) for n in _CAL_ALIASES.get(canonical, ()))}
            names = sorted(n for n in expressions.keys() | unstable if _key(n) in labels)
            detected = {n: values[n] for n in names if n in values and _number(values[n])}
            if names and (len(detected) != len(names) or any(n in unstable for n in names)):
                issues.append(f"{canonical} is computed dynamically or cannot be resolved safely; use bounded numeric arithmetic in the PID's tuning declarations.")
                continue
            if not detected:
                continue
            if len(set(detected.values())) != 1:
                issues.append(f"Conflicting {canonical} calibration declarations in the PID source.")
                continue
            value = next(iter(detected.values()))
            if canonical == "ATT_MAX_DEG":
                section, key = "attachments", "att_max_deg"
            elif canonical == "TRACK_CM":
                section, key = "simulator", "track_cm"
            else:
                section, key = "calibration", canonical
            low, high = LIMITS[(section, key)]
            if not low <= value <= high:
                issues.append(f"{canonical}={value} is outside the recorder's supported range {low}–{high}; check the PID source's tuning declaration.")
            result["values"][section][key] = value
        functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        aliases = _function_aliases(tree, functions, issues)
        profile["functions"], profile["arguments"] = _choose_functions(tree, functions, aliases, bindings, issues, notes)
        declared_name = next((values[n] for n in ("PID_NAME", "PROFILE_NAME") if isinstance(values.get(n), str) and values[n].strip()), None)
        profile["name"] = (declared_name or f"{profile['functions']['drive'] or 'Imported'} PID").strip()[:200]
        profile["name"] = " ".join(profile["name"].split())
        _infer_units(functions, aliases, bindings, values, expressions, profile, issues, notes, definitions)
        result["analysis"]["source_ports"] = _ports(tree, bindings, functions, profile, issues, notes)
        _startup(tree, functions, aliases, bindings, profile, issues, notes)
        if any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(tree) if n not in tree.body):
            issues.append("Function-local imports cannot be reliably rewired; keep hardware imports at module level in the PID source.")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        issues.append(str(exc) or "The PID source is too deeply nested for automatic inference.")
    result["issues"] = list(dict.fromkeys(issues))
    result["notes"] = list(dict.fromkeys(notes))
    result["ready"] = not result["issues"]
    return result
