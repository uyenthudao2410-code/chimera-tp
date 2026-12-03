"""Small integer rewrite language and source bindings for the Frontier review gate."""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import keyword
import re
from pathlib import Path

from .egraph_optimizer import EGraph, RewriteRule

OPS = {"add": ast.Add, "mul": ast.Mult, "shl": ast.LShift}
WEIGHTS = {"add": 1, "mul": 3, "shl": 1}
RULES = [
    RewriteRule("factor", ("add", ("mul", "?x", "?y"), ("mul", "?x", "?z")),
                ("mul", "?x", ("add", "?y", "?z"))),
    RewriteRule("mul_comm", ("mul", "?x", "?y"), ("mul", "?y", "?x")),
    RewriteRule("add_comm", ("add", "?x", "?y"), ("add", "?y", "?x")),
    RewriteRule("zero", ("add", "?x", "0"), "?x"),
    RewriteRule("one", ("mul", "?x", "1"), "?x"),
    RewriteRule("double", ("mul", "?x", "2"), ("shl", "?x", "1")),
]
TARGETS = {"ozaki_memory": ("OzakiCrossoverGate", "decide", "mem_elements"),
           "ozaki_radix": ("OzakiCombinatorialSolver", "_modulus_cost", "base")}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def expression(expr):
    count = 0

    def visit(e, depth):
        nonlocal count
        count += 1
        if depth > 7 or count > 31:
            raise ValueError("integer expression exceeds 31 nodes or depth 7")
        if isinstance(e, (tuple, list)) and len(e) == 3 and e[0] in OPS:
            a, b = visit(e[1], depth+1), visit(e[2], depth+1)
            if e[0] == "shl" and b != "1":
                raise ValueError("only a one-bit shift is admitted")
            return (e[0], a, b)
        if type(e) is int and abs(e) <= 1024:
            return str(e)
        if isinstance(e, str) and re.fullmatch("-?(0|[1-9][0-9]{0,3})", e) and abs(int(e)) <= 1024:
            return str(int(e))
        if isinstance(e, str) and re.fullmatch("[a-z][a-z0-9_]{0,23}", e) and not keyword.iskeyword(e):
            return e
        raise ValueError("unsupported integer expression")

    return visit(expr, 0)


def work_units(e):
    return 1 if isinstance(e, str) else WEIGHTS[e[0]] + work_units(e[1]) + work_units(e[2])


def synthesize(old):
    graph = EGraph()
    root = graph.add_expr(expression(old))
    graph.saturate(RULES, max_iters=6, max_nodes=256)
    _, candidate = graph.extract(root, lambda op, kids: WEIGHTS.get(op, 1) + sum(kids))
    return expression(candidate)


def equivalent(old, new):
    graph = EGraph()
    a, b = graph.add_expr(old), graph.add_expr(new)
    graph.saturate(RULES, max_iters=6, max_nodes=512)
    return graph.equiv(a, b)


def _ast(e):
    if isinstance(e, str):
        return ast.Name(e, ast.Load()) if e.isidentifier() else ast.Constant(int(e))
    return ast.BinOp(_ast(e[1]), OPS[e[0]](), _ast(e[2]))


def compile_pair(old, new):
    bodies = [_ast(expression(e)) for e in (old, new)]
    names = sorted({n.id for body in bodies for n in ast.walk(body) if isinstance(n, ast.Name)})
    functions = []
    for body in bodies:
        args = ast.arguments(posonlyargs=[], args=[ast.arg(arg=n) for n in names],
                             kwonlyargs=[], kw_defaults=[], defaults=[])
        tree = ast.fix_missing_locations(ast.Expression(ast.Lambda(args, body)))
        # Every AST node above is constructed from our closed integer grammar.
        functions.append(eval(compile(tree, "<frontier-integer>", "eval"), {"__builtins__": {}}))
    return names, functions


def source_target(target):
    if target not in TARGETS:
        raise ValueError("unknown registered source target")
    cls, method, name = TARGETS[target]
    file = Path(__file__).with_name("ozaki_rns.py")
    raw = file.read_bytes()
    source = raw.decode("utf-8")
    tree = ast.parse(source)
    owners = [t for t in tree.body if isinstance(t, ast.ClassDef) and t.name == cls]
    methods = [f for t in owners for f in t.body if isinstance(f, ast.FunctionDef) and f.name == method]
    if len(owners) != 1 or len(methods) != 1:
        raise ValueError("registered method changed")
    fn, = methods
    nodes = [n.value for n in fn.body if isinstance(n, ast.Assign) and
             any(isinstance(a, ast.Name) and a.id == name for a in n.targets)]
    if len(nodes) != 1:
        raise ValueError("registered assignment changed")
    node, = nodes

    def read(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Name):
            return n.id
        if isinstance(n, ast.BinOp):
            op = next((k for k, v in OPS.items() if isinstance(n.op, v)), None)
            if op:
                return (op, read(n.left), read(n.right))
        raise ValueError("registered assignment outside the integer grammar")

    binding = dict(target=target, path="chimera_tp/platform/frontier/ozaki_rns.py",
                   file_sha256=hashlib.sha256(raw).hexdigest(), symbol=f"{cls}.{method}.{name}",
                   line=node.lineno, old=expression(read(node)))
    return binding, source, node


def review_diff(binding, new):
    fresh, source, node = source_target(binding["target"])
    if canonical(fresh) != canonical(binding) or node.lineno != node.end_lineno:
        raise ValueError("source binding changed")
    lines = source.splitlines(keepends=True)
    idx = node.lineno-1
    raw = lines[idx].encode("utf-8")
    replacement = ast.unparse(_ast(expression(new))).encode("utf-8")
    updated = lines.copy()
    updated[idx] = (raw[:node.col_offset]+replacement+raw[node.end_col_offset:]).decode("utf-8")
    # Emit portable LF patch text for Git's normalized source tree.
    before, after = [s.replace("\r\n", "\n") for s in lines], [s.replace("\r\n", "\n") for s in updated]
    return "".join(difflib.unified_diff(before, after, "a/"+binding["path"], "b/"+binding["path"]))
