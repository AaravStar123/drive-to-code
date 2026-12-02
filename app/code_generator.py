"""Generate routes against an explicit, statically checked Python PID contract.

The input file is never written. Full exports patch numeric assignment spans,
disable selected mission entries, remap static hub.port references simultaneously,
and adapt supported SPIKE motor APIs for configured inversion. Arbitrary dynamic
hardware APIs, decorated/generator functions and computed startup dispatch need a
plain Python wrapper. Arcs require the HeadingPID(kp, ki, kd, target).update(yaw)
contract returning (correction_dps, error), plus a mapped degree-valued yaw reader.
Startup absolute angles use the motor's physical absolute frame, not gyro degrees
or the inverted relative frame. Marking an encoder zero is not physical homing.
"""
from __future__ import annotations

import ast
import builtins
import datetime as _dt
import math
from dataclasses import dataclass, field

from .pid_profile import (
    DEFAULT_PID,
    analyze_source,
    assignment_name,
    binding_names,
    edit_source,
    effective_pid_source,
    function_parameters,
    import_bindings,
    module_statements,
    parse_source,
    port_letter,
    profile_for,
    qualified_name,
    source_span,
    update_port_bindings,
    valid_name,
)
from .route_model import ARCS, ATTACH, PIVOTS, STRAIGHT, Route, normalize180
from .settings import CALIBRATION_KEYS


@dataclass
class GenResult:
    code: str
    warnings: list = field(default_factory=list)
    unsupported: list = field(default_factory=list)
    function_name: str = "recorded_run"
    arcs: int = 0
    is_async: bool = False
    runloop_name: str = "runloop"


@dataclass
class ExportResult:
    text: str
    report: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def fmt(x: float, decimals: int = 6) -> str:
    value = _number(x, "generated value")
    rounded = round(value, decimals)
    if value and not rounded:
        raise ValueError("Movement value is below the supported output precision")
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.{decimals}f}".rstrip("0").rstrip(".")


def _number(value, label):
    try:
        finite = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _numeric_literal(value, label):
    """Tuning values retain their precision independently of movement formatting."""
    _number(value, label)
    return repr(value)


def _comment(value) -> str:
    # Metadata is always one physical comment line, including CR/Unicode separators.
    return str(value).encode("unicode_escape").decode("ascii")


def code_heading(h: float) -> float:
    return normalize180(round(_number(h, "heading"), 1))


def defined_names(source: str) -> set:
    tree = parse_source(source)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names.update(n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    names.update(import_bindings(tree))
    names.update(alias.asname or alias.name.split(".")[0]
                 for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names)
    return names


def _allocate(preferred: str, occupied: set) -> str:
    if not valid_name(preferred):
        raise ValueError(f"Invalid generated Python function name: {preferred!r}")
    candidate, index = preferred, 0
    while candidate in occupied:
        index += 1
        candidate = preferred + "_generated" + (str(index) if index > 1 else "")
    occupied.add(candidate)
    return candidate


def _configured_ports(settings) -> dict:
    hub, att = settings.section("hub"), settings.section("attachments")
    ports = {"left": hub["left_port"], "right": hub["right_port"],
             "attachment_1": att["att1_port"], "attachment_2": att["att2_port"]}
    if any(not isinstance(p, str) or p not in tuple("ABCDEF") for p in ports.values()) or len(set(ports.values())) != 4:
        raise ValueError("Configured motor ports must be four distinct letters A–F")
    return ports


def patch_constants(source: str, settings) -> tuple[str, list]:
    """Patch only AST value spans, including repeated/annotated/computed assignments."""
    tree = parse_source(source)
    profile = profile_for(settings)
    assignments = {}
    for node in tree.body:
        if name := assignment_name(node):
            assignments.setdefault(name, []).append(node)
    requested = {k: settings.cal[k] for k in CALIBRATION_KEYS if k in assignments}
    if "ATT_MAX_DEG" in assignments:
        requested["ATT_MAX_DEG"] = settings.section("attachments")["att_max_deg"]
    requested.update(profile["constants"])
    edits, report = [], []
    for name, value in requested.items():
        if name not in assignments:
            raise ValueError(f"Constant override {name}: no simple module-level assignment exists")
        for node in module_statements(tree):
            if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == name
                    and not any(node is getattr(n, "target", None) or node in getattr(n, "targets", [])
                                for n in assignments[name])):
                raise ValueError(f"Constant override {name}: conditional, chained or dynamic reassignment is unsupported")
        if any(isinstance(n, ast.Global) and name in n.names for n in ast.walk(tree)):
            raise ValueError(f"Constant override {name}: runtime global reassignment is unsupported")
        if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name for n in tree.body):
            raise ValueError(f"Constant override {name}: name also binds a function/class")
        _number(value, f"constant {name}")
        # Preserve tuning precision; movement-display rounding does not apply to gains.
        replacement = repr(value)
        old_values = []
        for node in assignments[name]:
            old = ast.get_source_segment(source, node.value)
            try:
                old_value = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                old_value = None
            if type(old_value) in (int, float) and old_value == value:
                continue
            old_values.append(old)
            edits.append((*source_span(source, node.value), replacement))
        if old_values:
            report.append(f"{name}: {_comment(old_values[-1])} -> {replacement} (your PID file was NOT changed)")
    return edit_source(source, edits), report


def disable_top_level_calls(source: str, startup_calls=None) -> tuple[str, list]:
    """Disable explicitly selected mission calls, preserving setup and adjacent code.

    Supports direct calls, aliases, assignment results, main guards and runloop.run
    wrappers. Ambiguous mixed expressions/loop dispatch are rejected, not guessed.
    """
    selected = set(DEFAULT_PID["startup_calls"] if startup_calls is None else startup_calls)
    tree = parse_source(source)
    aliases = {name: name for name in selected}
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    bindings = import_bindings(tree)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def contains(node, active):
        return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in active
                   for n in ast.walk(node))

    def entry(node, active):
        if isinstance(node, ast.Await):
            return entry(node.value, active)
        if not isinstance(node, ast.Call):
            return None
        if isinstance(node.func, ast.Name) and node.func.id in active:
            if active[node.func.id] is None:
                raise ValueError("Ambiguous startup alias after conditional rebinding; use a plain mission entry wrapper")
            if any(isinstance(n, ast.Call) for arg in node.args for n in ast.walk(arg)) or node.keywords:
                raise ValueError("Startup entry arguments with side effects/keywords need an explicit wrapper")
            return node.func.id
        if qualified_name(node.func, bindings) in ("runloop.run", "asyncio.run", "print") and len(node.args) == 1 and not node.keywords:
            return entry(node.args[0], active)
        return None

    edits, report = [], []

    def initialization_nodes(node):
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            children = list(getattr(node, "decorator_list", [])) + list(node.args.defaults)
            children += [n for n in node.args.kw_defaults if n is not None]
        else:
            children = ast.iter_child_nodes(node)
        for child in children:
            yield from initialization_nodes(child)

    def advance(node, active):
        name = assignment_name(node)
        written_names = binding_names(node)
        if (not name and written_names & active.keys()
                and isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))):
            raise ValueError("Ambiguous startup alias rebinding; use a plain mission entry wrapper")
        alias = node.value.id if name and isinstance(node.value, ast.Name) else None
        identity = active.get(alias)
        is_alias = alias in active
        if name in active and not is_alias and name and not (
                isinstance(node.value, ast.Constant) or alias in defined):
            raise ValueError("Ambiguous startup alias rebinding; use a plain mission entry wrapper")
        for written in written_names:
            active.pop(written, None)
        if is_alias:
            active[name] = identity
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in selected:
            active[node.name] = node.name

    def visit(statements, active):
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Defaults/decorators execute at import even though the body does not.
                initializers = list(node.decorator_list)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    initializers += list(node.args.defaults) + [n for n in node.args.kw_defaults if n]
                else:
                    initializers += list(node.bases) + [k.value for k in node.keywords] + list(node.body)
                if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in active
                       for initializer in initializers for n in initialization_nodes(initializer)):
                    raise ValueError("Selected startup entry in class initialization or a decorator/default is unsupported")
                advance(node, active)
                continue
            for n in initialization_nodes(node):
                if not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in active):
                    continue
                parent = parents[n]
                if isinstance(parent, ast.Call) and parent.func is n:
                    continue
                if assignment_name(parent) and parent.value is n:
                    continue
                raise ValueError("Computed startup dispatch is unsupported; select a plain mission entry wrapper")
            if isinstance(node, ast.If):
                if contains(node.test, active):
                    raise ValueError("Selected startup entry in a conditional expression is unsupported")
                yes, no = dict(active), dict(active)
                visit(node.body, yes)
                visit(node.orelse, no)
                active.clear()
                active.update({name: yes[name] if name in yes and name in no and yes[name] == no[name] else None
                               for name in yes.keys() | no.keys()})
                continue
            if (not isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign))
                    and any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in active
                            for n in initialization_nodes(node))):
                # A loop can create a new alias without calling the mission until
                # later. Dropping its writes would lose that alias entirely.
                raise ValueError("Selected startup entry inside a loop/try/with needs an explicit wrapper")
            if not contains(node, active):
                advance(node, active)
                continue
            if not isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign)):
                raise ValueError("Selected startup entry inside a loop/try/with needs an explicit wrapper")  # noqa: TRY004
            mission = entry(node.value, active)
            if not mission:
                raise ValueError("Selected startup entry mixed with setup expressions needs an explicit wrapper")
            if isinstance(node, ast.Expr):
                start, end = source_span(source, node)
                # Keep the familiar comment for a standalone, top-level bare call.
                line_start = source.rfind("\n", 0, start) + 1
                line_end = source.find("\n", end)
                suffix = source[end:line_end if line_end != -1 else len(source)].strip()
                if node.col_offset == 0 and line_start == start and not suffix:
                    replacement = "# [disabled by FLL Drive Recorder export] " + _comment(source[start:end])
                else:
                    replacement = "pass"
                edits.append((start, end, replacement))
            else:
                edits.append((*source_span(source, node.value), "None"))
            report.append(f"disabled top-level call on line {node.lineno}: {mission}()")
            # The replacement assignment binds None rather than a callable.
            for written in binding_names(node):
                active.pop(written, None)
    visit(tree.body, aliases)
    return edit_source(source, edits), report


def _remap_ports(source, profile, settings):
    targets = _configured_ports(settings)
    mapping = {old: targets[role] for role, old in profile["source_ports"].items()}
    if all(old == new for old, new in mapping.items()):
        return source, []
    tree = parse_source(source)
    edits, changed = [], set()
    deferred = []

    def parameters(arguments):
        return {arg.arg for arg in (arguments.posonlyargs + arguments.args + arguments.kwonlyargs
                                    + [arg for arg in (arguments.vararg, arguments.kwarg) if arg])}

    def shadow(bindings, names):
        # An explicit unknown binding also prevents qualified_name's bare-name
        # fallback from treating a parameter named `hub` as the imported module.
        bindings.update(dict.fromkeys(names, ""))

    def initializers(node, bindings, closure):
        for expression in (list(getattr(node, "decorator_list", [])) + list(node.args.defaults)
                           + [value for value in node.args.kw_defaults if value is not None]):
            rewrite(expression, bindings, closure)

    def rewrite(node, bindings, closure):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Defaults execute in the defining scope; parameters shadow only
            # inside the body. Function globals/closure cells resolve later.
            initializers(node, bindings, closure)
            deferred.append((node, closure))
            return
        if isinstance(node, ast.ClassDef):
            for expression in node.decorator_list + node.bases + [k.value for k in node.keywords]:
                rewrite(expression, bindings, closure)
            # Class attributes are not lexical bindings for method bodies.
            statements(node.body, dict(bindings), closure)
            return
        if isinstance(node, ast.Lambda):
            initializers(node, bindings, closure)
            context = dict(bindings)
            shadow(context, parameters(node.args) | binding_names(node.body))
            rewrite(node.body, context, context)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            context = dict(bindings)
            for generator in node.generators:
                rewrite(generator.iter, context, context)
                shadow(context, binding_names(generator.target))
                for condition in generator.ifs:
                    rewrite(condition, context, context)
            for expression in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                rewrite(expression, context, context)
            return
        if (isinstance(node, ast.ImportFrom) and node.module == "hub.port"
                and any(alias.name in mapping and alias.name != mapping[alias.name] for alias in node.names)):
            raise ValueError("Port remapping requires hub.port attributes, not directly imported port letters")
        letter = port_letter(node, bindings)
        if letter in mapping and letter != mapping[letter] and isinstance(node, ast.Attribute):
            # Keep alias names intact; transform each original attribute once.
            _start, end = source_span(source, node)
            edits.append((end - 1, end, mapping[letter]))
            changed.add(letter)
        if (isinstance(node, ast.Call) and qualified_name(node.func, bindings) == "motor_pair.pair"
                and (len(node.args) < 3 or any(port_letter(arg, bindings) is None for arg in node.args[1:3]))):
            raise ValueError("Port remapping requires literal hub.port attributes or static port aliases in motor_pair.pair")
        for child in ast.iter_child_nodes(node):
            rewrite(child, bindings, closure)

    def statements(body, bindings, closure=None):
        closure = bindings if closure is None else closure
        for statement in body:
            context = dict(bindings)
            if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Import, ast.ImportFrom,
                                          ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Conditional/computed writes cannot supply stable port aliases.
                shadow(context, binding_names(statement))
            rewrite(statement, context, closure)
            update_port_bindings(bindings, statement)
            shadow(bindings, binding_names(statement) - bindings.keys())

    statements(tree.body, {})
    # Traversing a function may enqueue nested functions with that function's
    # own final local bindings, rather than accidentally inheriting its globals.
    index = 0
    while index < len(deferred):
        function, outer = deferred[index]
        index += 1
        context = dict(outer)
        locals_ = parameters(function.args)
        for statement in function.body:
            locals_.update(binding_names(statement))
        shadow(context, locals_)
        statements(function.body, context)
    report = [f"motor port {old} -> {mapping[old]} (simultaneous export-only remap)" for old in sorted(changed)]
    return edit_source(source, edits), report


_ADAPTER = '''
class {cls}:
    # Isolated export adapter: original firmware modules are never monkey-patched.
    def __init__(self):
        import motor
        import motor_pair
        from hub import port
        self.motor = motor
        self.drive = motor_pair
        self.signs = {{{signs}}}
        self.pairs = {{}}

    def pair(self, pair, left, right):
        result = self.drive.pair(pair, left, right)
        self.pairs[pair] = (self.signs.get(left, 1), self.signs.get(right, 1))
        return result

    def move_tank(self, pair, velocity_left, velocity_right, *args, **kwargs):
        if pair not in self.pairs:
            raise RuntimeError("Inverted motor pair must be paired through the export adapter")
        left, right = self.pairs[pair]
        return self.drive.move_tank(pair, velocity_left * left, velocity_right * right, *args, **kwargs)

    def run(self, port, velocity, *args, **kwargs):
        return self.motor.run(port, velocity * self.signs.get(port, 1), *args, **kwargs)

    def run_to_relative_position(self, port, position, velocity, *args, **kwargs):
        return self.motor.run_to_relative_position(port, position * self.signs.get(port, 1), velocity, *args, **kwargs)

    def reset_relative_position(self, port, position):
        return self.motor.reset_relative_position(port, position * self.signs.get(port, 1))

    def relative_position(self, port):
        return self.motor.relative_position(port) * self.signs.get(port, 1)

{instance} = {cls}()
'''


def _inversions(settings):
    hub, att = settings.section("hub"), settings.section("attachments")
    ports = _configured_ports(settings)
    flags = {"left": hub.get("left_inverted", False), "right": hub.get("right_inverted", False),
             "attachment_1": att.get("att1_inverted", False), "attachment_2": att.get("att2_inverted", False)}
    if any(type(v) is not bool for v in flags.values()):
        raise ValueError("Motor inversion settings must be booleans")
    return {ports[role]: -1 for role, inverted in flags.items() if inverted}


def _adapt_motor_references(source, instance, bindings=None):
    tree = parse_source(source)
    bindings = {**(bindings or {}), **import_bindings(tree)}
    methods = {"motor_pair.pair": "pair", "motor_pair.move_tank": "move_tank",
               **{f"motor.{name}": name for name in ("run", "run_to_relative_position", "reset_relative_position", "relative_position")}}
    edits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Name)) and isinstance(node.ctx, ast.Load):
            root = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id.startswith("_startup_motor"):
                continue
            if method := methods.get(qualified_name(node, bindings)):
                edits.append((*source_span(source, node), f"{instance}.{method}"))
    return edit_source(source, edits)


def _validate_inverted_contract(source, roots):
    """Only reject unsupported motor APIs reachable from setup/the selected route."""
    tree = parse_source(source)
    bindings = import_bindings(tree)
    functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    allowed = {"motor.run", "motor.run_to_relative_position", "motor.reset_relative_position", "motor.relative_position",
               "motor.stop", "motor.absolute_position", "motor_pair.pair", "motor_pair.move_tank",
               "motor_pair.stop", "motor_pair.unpair"}
    nodes = list(module_statements(tree))
    pending = list(roots) + [n.func.id for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        body = list(ast.walk(functions[name]))
        nodes.extend(body)
        pending.extend(n.func.id for n in body if isinstance(n, ast.Call) and isinstance(n.func, ast.Name))
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node not in tree.body:
            raise ValueError("Motor inversion requires module-level hardware imports; local imports are unsupported")
        if isinstance(node, ast.Call):
            name = qualified_name(node.func, bindings)
            if name.startswith(("motor.", "motor_pair.")) and name not in allowed:
                raise ValueError(f"Motor inversion does not support {name}; wrap it using move_tank/run/relative-position APIs")


_STARTUP_HELPER = '''
{async_prefix}def {name}(p, mode, position, velocity, timeout, skip_missing):
    # 'zero' marks the current position; 'absolute' moves first, then marks zero.
    if mode == 'none':
        return
    present = True
    try:
        try:
            {motor}.relative_position(p)
        except OSError as exc:
            # ENODEV/ENXIO identify absence; timeouts and other hardware faults abort.
            if skip_missing and exc.args and exc.args[0] in (19, 6):
                present = False
                return False
            raise
        if mode == 'absolute':
            started = {clock}.ticks_ms()
            while True:
                angle = {motor}.absolute_position(p)
                if angle is None:
                    raise RuntimeError("Attachment absolute encoder unavailable")
                elapsed = {clock}.ticks_diff({clock}.ticks_ms(), started)
                if elapsed > timeout:
                    raise RuntimeError("Attachment startup positioning timed out")
                error = (position - angle + 180) % 360 - 180
                if abs(error) <= 2:
                    break
                if elapsed >= timeout:
                    raise RuntimeError("Attachment startup positioning timed out")
                command = min(velocity, max(20, int(abs(error) * 10)))
                {motor}.run(p, command if error > 0 else -command)
                {sleep}
        {motor}.stop(p, stop={motor}.HOLD)
        {motor}.reset_relative_position(p, 0)
    finally:
        if present:
            {motor}.stop(p, stop={motor}.HOLD)
    return True
'''


ARC_HELPER = '''
{async_prefix}def {name}(leftCm, rightCm, speed, target, sweep=None):
    # Recorded signed sweep preserves arcs longer than 180 degrees/full circles.
    speed = max(-{max_pct}, min({max_pct}, speed))
    outer = max(leftCm, rightCm)
    if outer <= 0:
        return
    base = {max_deg} * speed / 100
    limit = {max_deg} * {max_pct} / 100
    baseL, baseR = base * leftCm / outer, base * rightCm / outer
    start = {yaw}
    turn = (target - start + 180) % 360 - 180 if sweep is None else sweep + (target - start - sweep + 180) % 360 - 180
    p = {port}.{left} if leftCm >= rightCm else {port}.{right}
    total = outer * {deg_per_cm}
    pid = HeadingPID({kp} if speed >= 0 else {kp_reverse}, {ki}, {kd}, 0)
    {motor}.reset_relative_position(p, 0)
    started = {clock}.ticks_ms()
    timeout = max(3000, int(total / max(abs(base), 1) * 2000 + 2000))
    try:
        while True:
            done = abs({motor}.relative_position(p))
            if done >= total:
                break
            if {clock}.ticks_diff({clock}.ticks_ms(), started) >= timeout:
                raise RuntimeError("Recorded arc timed out")
            want = start + turn * done / total
            err = (want - ({yaw}) + 180) % 360 - 180
            corr, error = pid.update(-err)
            {drive}.move_tank({drive}.PAIR_1, int(max(-limit, min(limit, baseL + corr))),
                             int(max(-limit, min(limit, baseR - corr))), acceleration=1000)
    finally:
        {drive}.stop({drive}.PAIR_1, stop={motor}.HOLD)
'''


class _Calls:
    def __init__(self, source, profile):
        self.tree = parse_source(source)
        self.profile = profile
        self.functions = {n.name: n for n in self.tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.used = set()
        self.is_async = False

    def function(self, role):
        name = self.profile["functions"][role]
        if not name or name not in self.functions:
            raise ValueError(f"Route needs PID {role}: mapped function {name or '(unsupported)'} is missing")
        fn = self.functions[name]
        if fn.decorator_list or fn.args.vararg or fn.args.kwarg or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
            raise ValueError(f"PID {name}: decorators, generators and variadic parameters require a plain wrapper")
        # A later assignment/import/definition can invalidate a function binding.
        last = None
        for node in self.tree.body:
            if ((isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name)
                    or assignment_name(node) == name
                    or (isinstance(node, (ast.Import, ast.ImportFrom))
                        and name in import_bindings(ast.Module(body=[node], type_ignores=[])))):
                last = node
        if any(isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)) and n.id == name
               and n.lineno > fn.lineno for n in module_statements(self.tree)):
            last = None
        if last is not fn:
            raise ValueError(f"PID mapped function {name} is overwritten during initialization")
        return fn

    def call(self, role, values, extra_timeout=None):
        fn = self.function(role)
        tokens = self.profile["arguments"][role]
        params = function_parameters(fn)
        if len(tokens) > len(params):
            raise ValueError(f"PID {fn.name}: mapping supplies too many arguments")
        missing = [p["name"] for p in params[len(tokens):] if p["required"]]
        if missing:
            raise ValueError(f"PID {fn.name}: unmapped required parameters: {', '.join(missing)}; "
                             "use a plain wrapper if optional parameters must be skipped")
        positional_count = len(fn.args.posonlyargs) + len(fn.args.args)
        args = [values[token] if index < positional_count else f"{params[index]['name']}={values[token]}"
                for index, token in enumerate(tokens)]
        if extra_timeout is not None and "timeout" not in tokens:
            optional = next((p for p in params[len(tokens):] if p["name"] == "timeout"), None)
            if optional and (type(optional["default"]) not in (int, float) or extra_timeout > optional["default"]):
                if params.index(optional) < len(fn.args.posonlyargs):
                    raise ValueError(f"PID {fn.name}: map the positional-only timeout parameter to extend its deadline")
                # Expression/name defaults are descriptive text, not evaluated
                # Python. Supply the route's adequate deadline explicitly.
                args.append(f"timeout={extra_timeout}")
        self.used.add(fn.name)
        asynchronous = isinstance(fn, ast.AsyncFunctionDef)
        self.is_async |= asynchronous
        return ("await " if asynchronous else "") + f"{fn.name}({', '.join(args)})"


def _startup_settings(settings):
    try:
        values = settings.section("startup")
    except KeyError:
        return None
    for number in (1, 2):
        if values[f"att{number}_mode"] not in ("none", "zero", "absolute"):
            raise ValueError("Attachment startup mode must be none, zero or absolute")
        position = _number(values[f"att{number}_position"], "startup position")
        if not 0 <= position <= 359:
            raise ValueError("Attachment startup position must be between 0 and 359 degrees")
    if not 0 < _number(values["speed"], "startup speed") <= 100:
        raise ValueError("Attachment startup speed must be between 0 and 100 percent")
    if not 0 < _number(values["timeout_ms"], "startup timeout") <= 120000:
        raise ValueError("Attachment startup timeout must be between 1 and 120000 ms")
    if type(values["skip_missing"]) is not bool:
        raise ValueError("Attachment startup skip_missing must be a boolean")
    return values


def _generate(route, settings, source, function_name=None, arc_name="gyroArc", occupied=None):
    profile = profile_for(settings)
    cg, rec, cal = settings.section("codegen"), settings.section("recording"), settings.cal
    ports = _configured_ports(settings)
    occupied = occupied if occupied is not None else defined_names(source) | set(dir(builtins))
    name = _allocate(function_name or cg["function_name"], occupied)
    arc_name = _allocate(arc_name, occupied)
    calls = _Calls(source, profile)
    imports, helpers, body, moves = [], [], [], []
    bindings = import_bindings(calls.tree)
    generated_imports = set()
    startup_template, startup_body = None, []

    def dependency(module, preferred, isolated=False):
        # Helpers use fresh private aliases: any imported user name (started,
        # p, speed, etc.) can also be a parameter or local in their templates.
        existing = next((alias for alias, target in bindings.items() if target == module
                         and (not isolated or alias in generated_imports)), None)
        if existing:
            return existing
        alias = _allocate(preferred, occupied)
        imports.append(f"from hub import port as {alias}" if module == "hub.port" else f"import {module} as {alias}")
        bindings[alias] = module
        generated_imports.add(alias)
        return alias

    res = GenResult(code="", function_name=name)
    if cg["reset_gyro_at_start"]:
        body.append(calls.call("reset_gyro", {}))
    att_ports = sorted({m.port for m in route.movements if m.type in ATTACH})
    if any(p not in (ports["attachment_1"], ports["attachment_2"]) for p in att_ports):
        raise ValueError("Route attachment ports must match the configured attachment ports")
    startup = _startup_settings(settings)
    if startup and any(startup[f"att{i}_mode"] != "none" for i in (1, 2)):
        helper = _allocate("_recorded_attachment_startup", occupied)
        # Dedicated raw imports keep physical absolute startup separate from inversion.
        raw_motor = _allocate("_startup_motor", occupied)
        clock = dependency("time", "_recorded_time", isolated=True)
        port = dependency("hub.port", "port")
        imports.append(f"import motor as {raw_motor}")
        startup_template = {"name": helper, "motor": raw_motor, "clock": clock}
        startup_helper_index = len(helpers)
        helpers.append(_STARTUP_HELPER.format(**startup_template, async_prefix="", sleep=f"{clock}.sleep_ms(10)"))
        velocity = max(1, int(settings.section("attachments")["att_max_deg"] * startup["speed"] / 100))
        for i in (1, 2):
            mode = startup[f"att{i}_mode"]
            if mode != "none":
                p = ports[f"attachment_{i}"]
                initialization = (f"{helper}({port}.{p}, {mode!r}, "
                                  f"{fmt(startup[f'att{i}_position'])}, {velocity}, {int(startup['timeout_ms'])}, {startup['skip_missing']!r})")
                # Clear optional PID attachment bookkeeping only after successful
                # physical positioning, and only for ports the route actually uses.
                reset_name = profile["functions"]["reset_attachment"]
                reset = None
                if p in att_ports and reset_name in calls.functions:
                    try:
                        reset = calls.call("reset_attachment", {"port": f"{port}.{p}"})
                    except ValueError:
                        res.warnings.append("Optional PID reset_attachment is incompatible; startup resets the SPIKE encoder directly")
                startup_body.append(len(body))
                body.append(f"if {initialization}:\n    {reset}" if reset else initialization)
        res.warnings.append("Attachment startup uses SPIKE motor absolute/relative encoders and time.ticks_ms; zero only marks the current position")
    elif startup is None:
        for p in att_ports:
            body.append(calls.call("reset_attachment", {"port": f"{dependency('hub.port', 'port')}.{p}"})
                        + "  # attachment must start where it was when recording began")

    yaw_now, positions = 0.0, {}
    for index, movement in enumerate(route.movements, 1):
        m = movement
        target = code_heading(m.target_heading)
        speed = _number(m.speed, f"#{index} speed")
        distance = _number(m.distance_cm, f"#{index} distance")
        right_cm = _number(m.right_cm, f"#{index} right distance")
        start = _number(m.start_heading, f"#{index} start heading")
        end = _number(m.end_heading, f"#{index} end heading")
        duration = _number(m.duration_s, f"#{index} duration")
        if speed <= 0 or speed > 100 or distance < 0 or right_cm < 0 or duration < 0:
            raise ValueError(f"#{index}: speed must be in (0, 100], distances and duration nonnegative")
        physical_max = settings.section("attachments")["att_max_deg"] if m.type in ATTACH else cal["MAX_DEG"]
        velocity = physical_max * speed / 100
        if velocity < 1:
            raise ValueError(f"#{index}: speed is below the motor's 1 degree/second resolution")
        if m.type in STRAIGHT + ARCS and speed > cal["MAX_DRIVE_PCT"]:
            res.warnings.append(f"#{index}: speed {fmt(speed)}% is above MAX_DRIVE_PCT {fmt(cal['MAX_DRIVE_PCT'])}%; built-in drive/arc functions cap it")
        comment = ""
        if cg["inline_comments"]:
            comment = f"  # #{index} {_comment(m.label)}"
            if m.type in ARCS:
                comment += f", {fmt(start)} -> {fmt(end)} deg"
            if m.type in ATTACH:
                comment += f" {_comment(m.port)}"
            if m.type in STRAIGHT:
                comment += f", {fmt(distance)} cm"
                if m.source == "recorded" and (delta := m.encoder.get("left_delta")) is not None:
                    comment += f" (port {ports['left']}: {_comment(delta)} deg)"
            if m.source != "recorded":
                comment += f" [{_comment(m.source)}]"
        converted_distance = distance
        if profile["distance_unit"] != "cm":
            converted_distance *= cal["DEG_PER_CM"]
            if profile["distance_unit"] == "rotations":
                converted_distance /= 360
        signed_speed = -speed if m.type == "reverse" or m.type.startswith("arc_rev") else speed
        converted_speed = signed_speed if profile["speed_unit"] == "percent" else signed_speed * physical_max / 100
        timeout = max(3000, int(max(duration, distance * cal["DEG_PER_CM"] / velocity) * 2000 + 2000))
        values = {"distance": fmt(converted_distance), "speed": fmt(converted_speed), "heading": fmt(target),
                  "direction": repr("right" if end - start > 0 else "left"), "timeout": str(timeout)}
        if m.type in STRAIGHT:
            if distance == 0:
                res.warnings.append(f"#{index}: distance is 0 cm, skipped")
                continue
            if abs(target) > rec["wrap_warn_deg"]:
                res.warnings.append(f"#{index}: target heading {fmt(target)} is near +/-180; verify the PID's wrap handling")
            command = calls.call("slow_drive" if m.slow else "drive", values)
            yaw_now = target
        elif m.type in PIVOTS:
            intended, will_turn = end - start, target - yaw_now
            if not intended:
                intended = m.target_heading - start
            if profile["turn_mode"] == "relative":
                # Recorded geometry is continuous across wrap; target edits invalidate it.
                intended = (end - start + normalize180(m.target_heading - end)
                            if m.pose_valid and end != start else m.target_heading - start)
            direction = "right" if intended > 0 or (not intended and m.type == "pivot_right") else "left"
            values["direction"] = repr(direction)
            # Keep the stock public constants when present, otherwise use strings.
            direction_node = next((n for n in calls.tree.body if assignment_name(n) == direction), None)
            if direction_node and isinstance(direction_node.value, ast.Constant) and direction_node.value.value == direction:
                values["direction"] = direction
            if profile["turn_mode"] == "relative":
                values["heading"] = fmt(intended)
            elif abs(will_turn - intended) > 90:
                res.warnings.append(f"#{index}: recorded turn was {fmt(intended)} deg, but absolute PID from heading {fmt(yaw_now)} will turn {fmt(will_turn)} deg unless it wraps")
            if abs(target) > rec["wrap_warn_deg"]:
                res.warnings.append(f"#{index}: turn target {fmt(target)} is near +/-180 (see wrap note)")
            command = calls.call("turn", values)
            yaw_now = target
        elif m.type in ARCS:
            if not max(distance, right_cm):
                res.warnings.append(f"#{index}: arc has no wheel distance, skipped")
                continue
            if not res.arcs:
                heading_pid = next((n for n in calls.tree.body if isinstance(n, ast.ClassDef) and n.name == "HeadingPID"), None)
                if heading_pid is None or not any(isinstance(n, ast.FunctionDef) and n.name == "update" for n in heading_pid.body):
                    raise ValueError("Arcs require HeadingPID(kp, ki, kd, target).update(yaw) -> (correction_dps, error); this custom PID needs an arc-compatible adapter")
                yaw = calls.call("get_yaw", {})
                motor = dependency("motor", "_recorded_motor", isolated=True)
                drive = dependency("motor_pair", "_recorded_drive", isolated=True)
                port = dependency("hub.port", "_recorded_port", isolated=True)
                clock = dependency("time", "_recorded_time", isolated=True)
                arc_gains = {**cal, **profile["constants"]}
                known_constants = analyze_source(source)["constants"] | profile["constants"]
                reverse_gain = ("KP_REVERSE" if "KP_REVERSE" in known_constants
                                else _numeric_literal(arc_gains["KP_DRIVE"], "KP_DRIVE"))
                helpers.append(ARC_HELPER.format(
                    name=arc_name, async_prefix="async " if yaw.startswith("await ") else "", yaw=yaw,
                    motor=motor, drive=drive, port=port, clock=clock, left=ports["left"], right=ports["right"],
                    max_pct=_numeric_literal(cal["MAX_DRIVE_PCT"], "MAX_DRIVE_PCT"),
                    max_deg=_numeric_literal(cal["MAX_DEG"], "MAX_DEG"),
                    deg_per_cm=_numeric_literal(cal["DEG_PER_CM"], "DEG_PER_CM"),
                    kp=_numeric_literal(arc_gains["KP_DRIVE"], "KP_DRIVE"), kp_reverse=reverse_gain,
                    ki=_numeric_literal(arc_gains["KI_DRIVE"], "KI_DRIVE"),
                    kd=_numeric_literal(arc_gains["KD_DRIVE"], "KD_DRIVE")))
            res.arcs += 1
            prefix = "await " if isinstance(calls.function("get_yaw"), ast.AsyncFunctionDef) else ""
            command = f"{prefix}{arc_name}({fmt(distance)}, {fmt(right_cm)}, {fmt(signed_speed)}, {fmt(target)}, {fmt(end - start)})"
            yaw_now = target
        elif m.type in ATTACH:
            position = _number(m.position, f"#{index} attachment position")
            travel = abs(position - positions.get(m.port, 0))
            timeout = max(3000, math.ceil(max(duration, travel / velocity) * 2000 + 2000))
            values.update(port=f"{dependency('hub.port', 'port')}.{m.port}", position=fmt(position), timeout=str(timeout))
            call = calls.call("attachment", values, extra_timeout=timeout)
            # True/None are accepted; an explicit failure must abort before driving.
            command = f"if ({call}) is False:\n    raise RuntimeError('Attachment movement #{index} failed')"
            positions[m.port] = position
        else:
            raise ValueError(f"Unsupported movement type: {m.type!r}")
        moves.append(command + comment)
    res.is_async = calls.is_async
    if calls.is_async:
        res.runloop_name = dependency("runloop", "_recorded_runloop", isolated=True)
        if startup_template:
            helpers[startup_helper_index] = _STARTUP_HELPER.format(
                **startup_template, async_prefix="async ", sleep=f"await {res.runloop_name}.sleep_ms(10)")
            for index in startup_body:
                body[index] = body[index].replace(startup_template["name"] + "(", "await " + startup_template["name"] + "(", 1)
    settle = int(_number(cg.get("settle_ms", 0), "settle_ms"))
    for index, command in enumerate(moves):
        body.append(command)
        if settle > 0 and index < len(moves) - 1:
            if calls.is_async:
                body.append(f"await {res.runloop_name}.sleep_ms({settle})  # settle before the next movement")
            else:
                body.append(f"{dependency('time', '_recorded_time')}.sleep_ms({settle})  # settle before the next movement")
    lines = [f"# Generated by FLL Drive Recorder on {_dt.datetime.now():%Y-%m-%d %H:%M}",
             f"# Route: {_comment(route.name)}",
             f"# PID profile: {_comment(profile['name'])}; distances {profile['distance_unit']}, speeds {profile['speed_unit']}."]
    lines += imports
    lines += helpers
    lines.append(f"{'async ' if calls.is_async else ''}def {name}():")
    for command in body or ["pass"]:
        lines.extend("    " + line for line in command.splitlines())
    res.code = "\n".join(lines) + "\n"
    compile(res.code, "recorded_route.py", "exec")
    return res, calls.used, occupied


def generate_route_code(route: Route, settings, function_name: str | None = None, arc_name: str = "gyroArc") -> GenResult:
    """Copyable route plus every generated helper/import; assumes the selected PID.

    Existing PID definitions cannot be rewritten by an appended fragment. Port or
    direction changes therefore require the full-program export (reported here).
    """
    source = effective_pid_source(settings)
    result, _, _ = _generate(route, settings, source, function_name, arc_name)
    profile = profile_for(settings)
    if profile["source_ports"] != _configured_ports(settings) or _inversions(settings):
        result.warnings.append("Use the full-program export to apply motor port remapping/inversion to your PID definitions")
    if profile["constants"]:
        result.warnings.append("Use the full-program export to apply PID constant overrides")
    return result


def build_program(pid_source: str, route: Route, settings) -> ExportResult:
    profile = profile_for(settings)
    # Explicit source argument is kept for existing callers; profile source wins when pasted.
    source = profile["source"] or pid_source
    parse_source(source)
    occupied = defined_names(source) | set(dir(builtins))
    gen, roots, occupied = _generate(route, settings, source, occupied=occupied)
    src, report = patch_constants(source, settings)
    src, calls = disable_top_level_calls(src, profile["startup_calls"])
    report += calls
    src, ports = _remap_ports(src, profile, settings)
    report += ports
    adapter = ""
    if signs := _inversions(settings):
        _validate_inverted_contract(src, roots)
        cls = _allocate("_RecordedMotorAdapter", occupied)
        instance = _allocate("_recorded_motors", occupied)
        adapter = _ADAPTER.format(cls=cls, instance=instance,
                                  signs=", ".join(f"port.{p}: {sign}" for p, sign in sorted(signs.items())))
        bindings = import_bindings(parse_source(src))
        src = _adapt_motor_references(src, instance)
        # Adapt generated arc hardware references, but physical absolute startup stays raw.
        gen.code = _adapt_motor_references(gen.code, instance, bindings)
        report.append("motor inversion adapter: " + ", ".join(sorted(signs)))
    header = ("# ==========================================================================\n"
              f"# Exported by FLL Drive Recorder on {_dt.datetime.now():%Y-%m-%d %H:%M}\n"
              f"# Route: {_comment(route.name)} ({len(route.movements)} movements)\n"
              "# Changes affect this export only:\n"
              + "".join(f"#   - {_comment(item)}\n" for item in (report or ["none"]))
              + "# ==========================================================================\n\n")
    # Keep module docstrings/future imports first; adapters must precede motor setup.
    if adapter:
        tree = parse_source(src)
        insertion = 0
        for node in tree.body:
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)) or (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
                insertion = source_span(src, node)[1]
            else:
                break
        src = src[:insertion] + "\n" + adapter + "\n" + src[insertion:]
    if gen.is_async:
        execution = f"\n{gen.runloop_name}.run({gen.function_name}())\n"
    else:
        main = _allocate("main", occupied)
        execution = f"\n\ndef {main}():\n    {gen.function_name}()\n\n\n{main}()\n"
    text = header + src.rstrip() + "\n\n# GENERATED AUTONOMOUS ROUTE\n" + gen.code + execution
    compile(text, "exported_program.py", "exec")
    return ExportResult(text=text, report=report, warnings=gen.warnings)
