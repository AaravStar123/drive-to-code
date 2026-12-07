"""Static self-containment check for programs uploaded to a SPIKE Prime hub.

An exported program runs alone on the hub: every name it reads must be bound by
the file itself (import, def, class, assignment, parameter, loop/with/except
target) or be a MicroPython builtin, and every import must name a module that
exists in SPIKE App 3 firmware. The check never executes the program.
"""
from __future__ import annotations

import ast

# Modules available to a SPIKE Prime (SPIKE App 3 / MicroPython) program.
HUB_MODULES = frozenset({
    "hub", "motor", "motor_pair", "runloop", "time", "app", "color", "color_matrix",
    "color_sensor", "device", "distance_sensor", "force_sensor", "orientation",
    "math", "random", "sys", "struct", "ustruct", "utime", "urandom", "gc",
    "micropython", "collections", "ucollections", "uasyncio", "asyncio",
    "json", "ujson", "re", "ure", "array", "binascii", "errno", "io", "os",
})

MICROPYTHON_BUILTINS = frozenset({
    "abs", "all", "any", "bin", "bool", "bytearray", "bytes", "callable", "chr",
    "classmethod", "complex", "dict", "dir", "divmod", "enumerate", "eval", "exec",
    "filter", "float", "frozenset", "getattr", "globals", "hasattr", "hash", "hex",
    "id", "input", "int", "isinstance", "issubclass", "iter", "len", "list", "locals",
    "map", "max", "memoryview", "min", "next", "object", "oct", "open", "ord", "pow",
    "print", "property", "range", "repr", "reversed", "round", "set", "setattr",
    "slice", "sorted", "staticmethod", "str", "sum", "super", "tuple", "type", "zip",
    "__name__", "__file__", "__import__", "NotImplemented", "Ellipsis",
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
    "EOFError", "Exception", "GeneratorExit", "ImportError", "IndentationError",
    "IndexError", "KeyError", "KeyboardInterrupt", "LookupError", "MemoryError",
    "NameError", "NotImplementedError", "OSError", "OverflowError", "RuntimeError",
    "StopAsyncIteration", "StopIteration", "SyntaxError", "SystemExit", "TypeError",
    "UnicodeError", "ValueError", "ZeroDivisionError",
})

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
           ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _bound(node) -> set:
    """Names bound directly in one scope (nested scopes contribute only their name)."""
    names = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = node.args
        names.update(x.arg for x in a.posonlyargs + a.args + a.kwonlyargs)
        names.update(x.arg for x in (a.vararg, a.kwarg) if x)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        for generator in node.generators:
            names.update(n.id for n in ast.walk(generator.target) if isinstance(n, ast.Name))
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return names
    body = node.body if isinstance(node.body, list) else [node.body]
    pending = list(body)
    while pending:
        child = pending.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(child.name)
            pending.extend(child.decorator_list)
            if not isinstance(child, ast.ClassDef):
                pending.extend(child.args.defaults + [d for d in child.args.kw_defaults if d])
            else:
                pending.extend(child.bases)
            continue
        if isinstance(child, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # Walrus targets in comprehensions bind in the enclosing scope.
            names.update(n.target.id for n in ast.walk(child)
                         if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name))
            continue
        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            names.add(child.id)
        elif isinstance(child, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split(".")[0] for alias in child.names)
        elif isinstance(child, ast.ExceptHandler) and child.name:
            names.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            names.update(child.names)
        elif isinstance(child, ast.MatchAs) and child.name:
            names.add(child.name)
        pending.extend(ast.iter_child_nodes(child))
    return names


def check_self_contained(source: str, modules=HUB_MODULES) -> list[str]:
    """Return human-readable problems; an empty list means the file stands alone."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"syntax error on line {exc.lineno}: {exc.msg}"]
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            roots = [] if node.module == "__future__" and not node.level else [
                (node.module or "").split(".")[0] if not node.level else "."]
        else:
            continue
        for root in roots:
            if root not in modules:
                problems.append(f"line {node.lineno}: module {root!r} is not available on the SPIKE hub")
    module_names = _bound(tree)
    seen = set()

    def visit(scope, chain):
        # Class bodies are not visible from their methods (Python scoping).
        names = _bound(scope)
        inner = chain if isinstance(scope, ast.ClassDef) else chain + [names]
        lookup = set().union(*chain, names) if chain else names
        if not isinstance(scope, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            pending = list(scope.body if isinstance(scope.body, list) else [scope.body])
        else:
            pending = [scope.elt] if hasattr(scope, "elt") else [scope.key, scope.value]
            for generator in scope.generators:
                pending.extend([generator.iter, generator.target, *generator.ifs])
        while pending:
            node = pending.pop()
            if isinstance(node, _SCOPES):
                # Decorators/defaults/bases evaluate in the enclosing scope.
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    pending.extend(getattr(node, "decorator_list", []))
                    pending.extend(node.args.defaults + [d for d in node.args.kw_defaults if d])
                elif isinstance(node, ast.ClassDef):
                    pending.extend(node.decorator_list + node.bases + [k.value for k in node.keywords])
                visit(node, inner)
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in lookup and node.id not in module_names and node.id not in MICROPYTHON_BUILTINS:
                    if (node.id, node.lineno) not in seen:
                        seen.add((node.id, node.lineno))
                        problems.append(f"line {node.lineno}: name {node.id!r} is used but never defined or imported")
            pending.extend(ast.iter_child_nodes(node))

    visit(tree, [])
    return sorted(problems, key=lambda text: (int(text.split()[1].rstrip(":")) if text.startswith("line ") else 0, text))
