"""Pre-write checking of generated, bounded, numeric leaf functions. No user code is executed."""

import ast
import math
import operator
import time
from collections import deque

OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.BitAnd: operator.and_,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
NEG = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.GtE,
    ast.LtE: ast.Gt,
    ast.Gt: ast.LtE,
    ast.GtE: ast.Lt,
}


class OutsideSubset(ValueError):
    pass


def _expr(node, env):
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if (
        isinstance(node, ast.Constant)
        and type(node.value) in (int, float, bool)
        and math.isfinite(node.value)
    ):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) <= 32:
        return ("list", *(_expr(v, env) for v in node.elts))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.Not)):
        a = _expr(node.operand, env)
        return (ast.Sub, 0, a) if isinstance(node.op, ast.USub) else ("not", a)
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return (type(node.op), _expr(node.left, env), _expr(node.right, env))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in NEG:
        return (type(node.ops[0]), _expr(node.left, env), _expr(node.comparators[0], env))
    if isinstance(node, ast.Subscript):
        return ("index", _expr(node.value, env), _expr(node.slice, env))
    if isinstance(node, ast.BoolOp):
        return ("and" if isinstance(node.op, ast.And) else "or", *(_expr(v, env) for v in node.values))
    raise OutsideSubset("unsupported numeric expression")


def _bounded_expr(node, env):
    # Assignments share symbolic subtrees. Count expanded visits before evaluation
    # and before hashing a path condition, which both walk the expanded tree.
    expr = _expr(node, env)
    pending, visits = [expr], 0
    while pending:
        part = pending.pop()
        visits += 1
        if visits > 512:
            raise OutsideSubset("expanded expression exceeds the numeric contract budget")
        if isinstance(part, tuple):
            pending.extend(part[1:])
    return expr


def _numeric(op, left, right):
    if type(left) not in (int, float, bool) or type(right) not in (int, float, bool):
        raise OutsideSubset("numeric operands required")
    result = OPS[op](left, right)
    if type(result) is int and result.bit_length() > 1024 or type(result) is float and not math.isfinite(result):
        raise OutsideSubset("arithmetic result exceeds the finite numeric domain")
    return result


def _value(e, x, path=None):
    if isinstance(e, str):
        return x[e]
    if not isinstance(e, tuple):
        return e
    k, *args = e
    if k == "not":
        return not _value(args[0], x, path)
    if k in ("and", "or"):
        for a in args:
            result = _value(a, x, path)
            truth = bool(result)
            if path is not None:
                path.append((a, truth))
            if truth == (k == "or"):
                break
        return result
    vals = [_value(a, x, path) for a in args]
    if k == "list":
        return vals
    if k == "index":
        a, b = vals
        if not isinstance(a, list) or type(b) is not int:
            raise OutsideSubset("only integer indexing of finite literals")
        if path is not None:
            path.append(((ast.GtE, args[1], -len(a)), b >= -len(a)))
            path.append(((ast.Lt, args[1], len(a)), b < len(a)))
        return a[b]
    if path is not None and k in (ast.Div, ast.FloorDiv, ast.Mod):
        path.append(((ast.NotEq, args[1], 0), vals[1] != 0))
    return _numeric(k, *vals)


def _is_int_bounds(pair):
    return isinstance(pair[0], int) and isinstance(pair[1], int)


def _known_bits(lo, hi):
    lo, hi = int(lo), int(hi)
    if lo >= 0 or hi < 0:
        vary = (1 << (lo ^ hi).bit_length()) - 1
        return lo & ~vary, lo | vary
    return 0, -1


def _known_bits_expr(e, box):
    if isinstance(e, tuple) and len(e) == 3 and e[0] is ast.BitAnd:
        left = _known_bits_expr(e[1], box)
        right = _known_bits_expr(e[2], box)
        if left is None or right is None:
            return None
        return left[0] & right[0], left[1] & right[1]
    b = _bounds(e, box)
    if b is None or not _is_int_bounds(b):
        return None
    return _known_bits(b[0], b[1])


def _bounds(e, box):
    if isinstance(e, str):
        return box[e]
    if not isinstance(e, tuple):
        return e, e
    if len(e) != 3:
        return None
    op, left, right = e
    if op not in (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.BitAnd):
        return None
    a, b = _bounds(left, box), _bounds(right, box)
    if a is None or b is None:
        return None
    if op in (ast.Add, ast.Sub, ast.Mult):
        try:
            v = [_numeric(op, x, y) for x in a for y in b]
        except (OutsideSubset, ArithmeticError, TypeError):
            return None
        return min(v), max(v)
    if op in (ast.Div, ast.FloorDiv):
        if b[0] <= 0 <= b[1]:
            return None
        try:
            v = [_numeric(op, x, y) for x in a for y in b]
        except (OutsideSubset, ArithmeticError, TypeError):
            return None
        return min(v), max(v)
    if op is ast.Mod:
        if b[0] <= 0 <= b[1]:
            return None
        if b[0] == b[1]:
            d = b[0]
            if _is_int_bounds(a) and isinstance(d, int):
                lo, hi, d = int(a[0]), int(a[1]), int(d)
                if lo // d == hi // d:
                    return lo % d, hi % d
                return (0, d - 1) if d > 0 else (d + 1, 0)
            try:
                if _numeric(ast.FloorDiv, a[0], d) == _numeric(ast.FloorDiv, a[1], d):
                    r_lo, r_hi = _numeric(ast.Mod, a[0], d), _numeric(ast.Mod, a[1], d)
                    if r_lo <= r_hi:
                        return r_lo, r_hi
            except (OutsideSubset, ArithmeticError, TypeError):
                return None
            return (0.0, float(d)) if d > 0 else (float(d), 0.0)
        if _is_int_bounds(a) and _is_int_bounds(b):
            return (0, int(b[1]) - 1) if b[0] > 0 else (int(b[0]) + 1, 0)
        return (0.0, float(b[1])) if b[0] > 0 else (float(b[0]), 0.0)
    if op is ast.BitAnd:
        if not (_is_int_bounds(a) and _is_int_bounds(b)):
            return None
        a_lo, a_hi = int(a[0]), int(a[1])
        b_lo, b_hi = int(b[0]), int(b[1])
        if a_lo == a_hi and b_lo == b_hi:
            val = a_lo & b_lo
            return val, val
        a_m1, a_y1 = _known_bits(a_lo, a_hi)
        b_m1, b_y1 = _known_bits(b_lo, b_hi)
        r_m1, r_y1 = a_m1 & b_m1, a_y1 & b_y1
        if a_lo >= 0 or b_lo >= 0:
            hi = r_y1
            if a_lo >= 0 and a_hi < hi:
                hi = a_hi
            if b_lo >= 0 and b_hi < hi:
                hi = b_hi
            return r_m1, hi
        if a_hi < 0 and b_hi < 0:
            return r_m1, r_y1
        return None
    return None


def _eq_possible(lhs, rhs, a, b, box):
    if not (a[0] <= b[1] and b[0] <= a[1]):
        return False
    kb_a = _known_bits_expr(lhs, box)
    kb_b = _known_bits_expr(rhs, box)
    if kb_a is not None and kb_b is not None:
        if (kb_a[0] & ~kb_b[1]) != 0 or (kb_b[0] & ~kb_a[1]) != 0:
            return False
    expr, target = None, None
    if b[0] == b[1] and isinstance(b[0], int):
        expr, target = lhs, int(b[0])
    elif a[0] == a[1] and isinstance(a[0], int):
        expr, target = rhs, int(a[0])
    if expr is None:
        return True
    for _ in range(8):
        if not isinstance(expr, tuple) or len(expr) != 3:
            break
        op, u, v = expr
        if op not in (ast.Add, ast.Sub):
            break
        ub, vb = _bounds(u, box), _bounds(v, box)
        if vb is not None and vb[0] == vb[1] and isinstance(vb[0], int):
            c = int(vb[0])
            expr, target = u, (target - c if op is ast.Add else target + c)
        elif ub is not None and ub[0] == ub[1] and isinstance(ub[0], int):
            c = int(ub[0])
            expr, target = v, (target - c if op is ast.Add else c - target)
        else:
            break
    kb = _known_bits_expr(expr, box)
    if kb is not None:
        if (target & kb[0]) != kb[0] or (target | kb[1]) != kb[1]:
            return False
    if isinstance(expr, tuple) and len(expr) == 3 and expr[0] is ast.Mod:
        ub, db = _bounds(expr[1], box), _bounds(expr[2], box)
        if (
            ub is not None
            and db is not None
            and db[0] == db[1]
            and _is_int_bounds(ub)
            and isinstance(db[0], int)
            and db[0] != 0
        ):
            u_lo, u_hi, d = int(ub[0]), int(ub[1]), int(db[0])
            if d > 0:
                if not 0 <= target < d:
                    return False
                if u_lo + ((target - u_lo) % d) > u_hi:
                    return False
            else:
                if not d < target <= 0:
                    return False
                m = -d
                rem = target % m
                if u_lo + ((rem - u_lo) % m) > u_hi:
                    return False
    return True


def _possible(e, truth, box):
    if not isinstance(e, tuple) or e[0] not in NEG:
        return True
    op = e[0] if truth else NEG[e[0]]
    a, b = _bounds(e[1], box), _bounds(e[2], box)
    if a is None or b is None:
        return True
    if op is ast.Eq:
        return _eq_possible(e[1], e[2], a, b, box)
    if op is ast.NotEq:
        return a[0] != a[1] or b[0] != b[1] or a[0] != b[0]
    return OPS[op](a[0], b[1]) if op in (ast.Lt, ast.LtE) else OPS[op](a[1], b[0])


def _walk(stmts, env, x, path, bounds):
    for node in stmts:
        if isinstance(node, ast.If):
            cond = _bounded_expr(node.test, env)
            truth = bool(_value(cond, x, path))
            path.append((cond, truth))
            result = _walk(node.body if truth else node.orelse, env, x, path, bounds)
            if result is not None:
                return result
        elif (
            isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
        ):
            e = _bounded_expr(node.value, env)
            _value(e, x, path)
            env[node.targets[0].id] = e
        elif isinstance(node, ast.Return):
            expr = _bounded_expr(node.value, env)
            value = _value(expr, x, path)
            if type(value) not in (int, float, bool):
                raise OutsideSubset("numeric return required")
            if bounds is not None:
                for op, limit in zip((ast.GtE, ast.LtE), bounds):
                    truth = OPS[op](value, limit)
                    path.append(((op, expr, limit), truth))
                    if not truth:
                        raise AssertionError()
            return value
        elif isinstance(node, ast.Assert):
            e = _bounded_expr(node.test, env)
            truth = bool(_value(e, x, path))
            path.append((e, truth))
            if not truth:
                raise AssertionError()
        elif (
            isinstance(node, ast.Pass) or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            continue
        else:
            raise OutsideSubset("unsupported numeric statement")
    return None


def check(source, function, domains, *, max_ms=50, max_probes=8192, bounds=None):
    if (
        not 1 <= max_ms <= 1000
        or not 1 <= max_probes <= 65536
        or len(source) > 524288
        or not 1 <= len(domains) <= 4
    ):
        raise ValueError("invalid analysis budget")
    matches = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == function]
    fn = matches[0] if len(matches) == 1 else None
    if (
        fn is None
        or fn.decorator_list
        or fn.args.vararg
        or fn.args.kwarg
        or fn.args.kwonlyargs
        or fn.args.posonlyargs
    ):
        return dict(ok=False, status="unsupported_signature")
    if set(domains) != {a.arg for a in fn.args.args} or sum(1 for _ in ast.walk(fn)) > 384:
        return dict(ok=False, status="unsupported_domain")
    spans = {}
    for k, d in domains.items():
        lo, hi, *scale = d
        s = scale[0] if scale else 1
        if (
            len(d) not in (2, 3)
            or not all(type(j) is int for j in (lo, hi, s))
            or not 1 <= s <= 10**6
            or not -(10**9) <= lo <= hi <= 10**9
        ):
            raise ValueError("integer-grid domain required")
        spans[k] = (lo, hi, s)
    if bounds is not None and (
        len(bounds) != 2 or not all(map(math.isfinite, bounds)) or bounds[0] > bounds[1]
    ):
        raise ValueError("invalid output interval")
    keys = list(spans)
    start = tuple((spans[k][0], spans[k][1]) for k in keys)
    deadline = time.perf_counter() + max_ms / 1000
    probes = 0

    def point(coords):
        return {k: v if spans[k][2] == 1 else v / spans[k][2] for k, v in zip(keys, coords)}

    def solve(constraints):
        nonlocal probes
        boxes = [start]
        while boxes:
            if probes >= max_probes or time.perf_counter() > deadline:
                raise TimeoutError()
            box = boxes.pop()
            probes += 1
            real = {
                k: (lo, hi) if spans[k][2] == 1 else (lo / spans[k][2], hi / spans[k][2])
                for k, (lo, hi) in zip(keys, box)
            }
            if any(not _possible(e, t, real) for e, t in constraints):
                continue
            mids = [(lo + hi) // 2 for lo, hi in box]
            x = point(mids)
            try:
                if all(bool(_value(e, x)) == t for e, t in constraints):
                    return x
            except (ArithmeticError, IndexError):
                pass
            i = max(range(len(box)), key=lambda i: box[i][1] - box[i][0])
            lo, hi = box[i]
            if lo < hi:
                mid = mids[i]
                boxes.append(box[:i] + ((mid + 1, hi),) + box[i + 1 :])
                boxes.append(box[:i] + ((lo, mid),) + box[i + 1 :])
        return None

    pending, seen = deque([()]), {()}
    try:
        while pending:
            x = solve(pending.popleft())
            if x is None:
                continue
            path = []
            env = {k: k for k in keys}
            try:
                value = _walk(fn.body, env, x, path, bounds)
                if value is None:
                    raise OutsideSubset("explicit numeric return required")
            except (AssertionError, ZeroDivisionError, IndexError) as exc:
                return dict(
                    ok=False,
                    status="counterexample",
                    function=function,
                    inputs=x,
                    violation=type(exc).__name__,
                    probes=probes,
                )
            for i, (e, t) in enumerate(path):
                other = tuple(path[:i] + [(e, not t)])
                if other not in seen:
                    seen.add(other)
                    pending.append(other)
    except (OutsideSubset, TypeError, OverflowError) as exc:
        return dict(ok=False, status="unsupported", detail=str(exc))
    except TimeoutError:
        return dict(ok=False, status="inconclusive", probes=probes)
    return dict(ok=True, status="covered_declared_paths", probes=probes, paths=len(seen))


def staged_contracts(edits, sources):
    """Run only explicitly requested contracts against final in-memory multi-edit contents."""
    checked = []
    for ed in edits:
        contracts = ed.get("numeric_contracts", [])
        if not isinstance(contracts, list) or len(contracts) + len(checked) > 8:
            return dict(ok=False, status="invalid_contract_count")
        from pathlib import PurePosixPath

        rel = str(PurePosixPath(str(ed.get("path", "")).replace("\\", "/")))
        for contract in contracts:
            try:
                if rel not in sources or not rel.endswith(".py") or not isinstance(contract, dict):
                    raise ValueError("contract must name a staged Python file")
                verdict = check(sources[rel], **contract)
            except (ValueError, KeyError, TypeError, SyntaxError) as exc:
                verdict = dict(ok=False, status="invalid_contract", detail=str(exc))
            checked.append(dict(file=rel, **verdict))
            if not verdict["ok"]:
                return dict(ok=False, status="numeric_gate", checks=checked)
    return dict(ok=True, checks=checked)
