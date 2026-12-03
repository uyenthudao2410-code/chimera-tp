"""Bounded multi-round search with cross-round Stage crossover, antibodies, and Concolic gate."""

from __future__ import annotations

import hmac
import itertools

from . import integer_rewrites as ir

DEFAULT = (
    "add",
    ("add", ("mul", "x", "y"), ("mul", "x", "z")),
    ("add", ("mul", "b", "2"), ("mul", "c", "1")),
)

# Real repo target matching OzakiCrossoverGate.decide: m*k + k*n + m*n
OZAKI_MEMORY_TARGET = (
    "add",
    ("add", ("mul", "m", "k"), ("mul", "k", "n")),
    ("mul", "m", "n"),
)

PRESETS = {
    "default": DEFAULT,
    "ozaki_memory": OZAKI_MEMORY_TARGET,
}


def _choices(node, path=""):
    if isinstance(node, str):
        return
    op, a, b = node
    if op == "add" and isinstance(a, tuple) and isinstance(b, tuple):
        if a[0] == b[0] == "mul" and a[1] == b[1]:
            yield (path, "factor")
        elif a[0] == b[0] == "mul" and a[2] == b[1]:
            yield (path + "L", "commute")
        elif a[0] == b[0] == "mul" and a[1] == b[2]:
            yield (path + "R", "commute")
    if (op, b) in (("add", "0"), ("mul", "1")):
        yield (path, "identity")
    if op == "mul" and b == "2":
        yield (path, "double")
    if op in ("mul", "add") and a != b:
        yield (path, "commute")
    yield from _choices(a, path + "L")
    yield from _choices(b, path + "R")


def _apply(node, path, rule):
    op, a, b = node
    if path.startswith("L"):
        return op, _apply(a, path[1:], rule), b
    if path.startswith("R"):
        return op, a, _apply(b, path[1:], rule)
    if path or ("", rule) not in _choices(node):
        raise ValueError("invalid rewrite for this subtree")
    if rule == "factor":
        return "mul", a[1], ("add", a[2], b[2])
    if rule == "double":
        return "shl", a, "1"
    if rule == "identity":
        return a
    return op, b, a


def _disjoint_paths(p1: str, p2: str) -> bool:
    return not (p1.startswith(p2) or p2.startswith(p1))


def _render_concolic_expr(node) -> str:
    if isinstance(node, str):
        return node
    op, a, b = node
    lhs = _render_concolic_expr(a)
    rhs = _render_concolic_expr(b)
    if op == "add":
        return f"({lhs} + {rhs})"
    if op == "mul":
        return f"({lhs} * {rhs})"
    if op == "shl" and b == "1":
        # Exact integer equivalence for ConcolicProver (which excludes BitLShift)
        return f"({lhs} + {lhs})"
    raise ValueError(f"unsupported concolic op: {op}")


def _concolic_check(base, optimized, names: list[str]) -> dict:
    """Verify exact equivalence via E-Graph algebraic proof + ConcolicProver over bounded integer domains."""
    from .concolic_prover import check as concolic_check

    egraph_ok = ir.equivalent(base, optimized)
    if not egraph_ok:
        return {"ok": False, "status": "egraph_not_equivalent", "probes": 0, "egraph_verified": False}
    if not names:
        return {"ok": True, "status": "constant_expression", "probes": 0, "egraph_verified": True}
    old_src = _render_concolic_expr(base)
    new_src = _render_concolic_expr(optimized)
    if len(names) <= 4:
        params = ", ".join(names)
        src = f"def _tala_equiv({params}):\n    assert ({old_src}) == ({new_src})\n    return 1\n"
        hi = 1 if len(names) == 4 else 2
        domains = {k: (-1, hi) for k in names}
        res = concolic_check(src, "_tala_equiv", domains, max_ms=800, max_probes=8192)
        return {**res, "egraph_verified": True}
    # For >4 variables, check 4-variable slices with extra vars fixed at boundary values
    active = names[:4]
    fixed = names[4:]
    params = ", ".join(active)
    total_probes = 0
    for val in (-2, 2):
        bindings = "\n".join(f"    {k} = {val}" for k in fixed)
        src = (
            f"def _tala_equiv({params}):\n"
            f"{bindings}\n"
            f"    assert ({old_src}) == ({new_src})\n"
            f"    return 1\n"
        )
        domains = {k: (-1, 1) for k in active}
        res = concolic_check(src, "_tala_equiv", domains, max_ms=800, max_probes=8192)
        total_probes += int(res.get("probes", 0))
        if not res.get("ok"):
            return {**res, "egraph_verified": True}
    return {"ok": True, "status": "covered_sliced_domains", "probes": total_probes, "slices": 2, "egraph_verified": True}


def replay(base, moves):
    tree = ir.expression(base)
    for path, rule in moves:
        if not isinstance(path, str) or len(path) > 7 or set(path) - {"L", "R"}:
            raise ValueError("invalid relative path")
        tree = _apply(tree, path, rule)
    return tree


def verify(receipt, signing_key=None):
    """Verify ancestry and the reported optimum by replay; optionally authenticate the envelope."""
    try:
        if receipt.get("schema") != "chimera.tala.rewrites.v1":
            return False
        unsigned = {k: v for k, v in receipt.items() if k != "hmac_sha256"}
        if signing_key is not None:
            if not isinstance(signing_key, bytes) or len(signing_key) < 32:
                return False
            expected = hmac.digest(signing_key, ir.canonical(unsigned), "sha256").hex()
            if not hmac.compare_digest(expected, receipt.get("hmac_sha256", "")):
                return False
        base, moves = ir.expression(receipt["base"]), receipt["moves"]
        if not isinstance(moves, (list, tuple)) or len(moves) > 8:
            return False
        tree = replay(base, moves)
        return (
            ir.digest(base) == receipt["base_sha256"]
            and ir.expression(receipt["optimized"]) == tree
            and ir.work_units(base) == receipt["work_before"]
            and ir.work_units(tree) == receipt["work_after"]
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def search(
    base=DEFAULT,
    *,
    target: str | None = None,
    rounds=4,
    branches=4,
    trials=64,
    signing_key=None,
    concolic_verify: bool = True,
):
    if target is not None:
        if target not in PRESETS:
            raise ValueError(f"unknown rewrite preset: {target}")
        base = PRESETS[target]
    if any(type(x) is not int for x in (rounds, branches, trials)) or not (
        1 <= rounds <= 8 and 1 <= branches <= 8 and 1 <= trials <= 256
    ):
        raise ValueError("expected 1..8 rounds/branches and at most 256 candidate evaluations")
    base = ir.expression(base)
    frontier, seen = [()], {ir.digest(base)}
    best, best_cost = (), ir.work_units(base)
    total, history = 0, []
    # Stage latent pool: winning disjoint moves discovered across rounds + dead-end antibodies
    stage_winners: dict[tuple[str, str], int] = {}
    antibodies: set[tuple[str, str]] = set()
    crossover_hits = 0

    for generation in range(1, rounds + 1):
        candidates = []

        # Cross-Round Stage Attention / Crossover (rounds >= 2):
        # graft winning disjoint subtree moves discovered in earlier rounds onto current frontier plans.
        if generation >= 2 and stage_winners:
            ranked_winners = sorted(stage_winners.items(), key=lambda kv: (kv[1], kv[0]))
            for prefix in frontier:
                if total >= trials:
                    break
                if len(prefix) >= 8:
                    continue
                current = replay(base, prefix)
                used_paths = [p for p, _ in prefix]
                for move, _delta in ranked_winners:
                    if total >= trials:
                        break
                    if move in prefix:
                        continue
                    if not all(_disjoint_paths(move[0], p) for p in used_paths):
                        continue
                    try:
                        tree = _apply(current, *move)
                    except ValueError:
                        continue
                    fingerprint = ir.digest(tree)
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    plan, cost = (*prefix, move), ir.work_units(tree)
                    candidates.append((cost, plan))
                    crossover_hits += 1
                    history.append(
                        dict(
                            round=generation,
                            parent=ir.digest(prefix),
                            move=move,
                            result=fingerprint,
                            work_units=cost,
                            via="crossover",
                        )
                    )
                    total += 1

        for prefix in frontier:
            if total >= trials:
                break
            if len(prefix) >= 8:
                continue
            current = replay(base, prefix)
            current_cost = ir.work_units(current)
            seen_local: set[tuple[str, str]] = set()
            for move in _choices(current):
                if move in seen_local:
                    continue
                seen_local.add(move)
                # Suppress repeated non-improving moves flagged as antibodies unless needed to unlock factoring
                if move in antibodies and move[1] != "commute":
                    continue
                tree = _apply(current, *move)
                fingerprint = ir.digest(tree)
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                plan, cost = (*prefix, move), ir.work_units(tree)
                delta = cost - current_cost
                if delta < 0:
                    prev = stage_winners.get(move)
                    if prev is None or delta < prev:
                        stage_winners[move] = delta
                elif delta > 0:
                    antibodies.add(move)
                candidates.append((cost, plan))
                history.append(
                    dict(
                        round=generation,
                        parent=ir.digest(prefix),
                        move=move,
                        result=fingerprint,
                        work_units=cost,
                    )
                )
                total += 1
                if total >= trials:
                    break
        if not candidates:
            break
        candidates.sort()
        if candidates[0][0] < best_cost:
            best_cost, best = candidates[0]
        frontier = [plan for _, plan in candidates[:branches]]
        if total >= trials:
            break

    optimized = replay(base, best)
    # Replay proves the rewrite sequence by construction; the independent finite grid
    # and optional ConcolicProver gate catch bugs in the rewrite interpreter or AST compiler.
    names, (before, after) = ir.compile_pair(base, optimized)
    points = itertools.islice(itertools.product((-3, 0, 2), repeat=len(names)), 256)
    checked = 0
    for inputs in points:
        if before(*inputs) != after(*inputs):
            raise ArithmeticError("independent arithmetic counterexample")
        checked += 1

    concolic_result = _concolic_check(base, optimized, names) if concolic_verify else None
    if concolic_result is not None and not concolic_result.get("ok"):
        raise ArithmeticError(f"concolic gate rejected rewrite: {concolic_result}")

    receipt = dict(
        schema="chimera.tala.rewrites.v1",
        base_sha256=ir.digest(base),
        base=base,
        moves=best,
        optimized=optimized,
        work_before=ir.work_units(base),
        work_after=best_cost,
        candidates=total,
        crossover_hits=crossover_hits,
        stage_winners_count=len(stage_winners),
        antibodies_count=len(antibodies),
        history=history,
        grid_points=checked,
        concolic_verified=bool(concolic_result and concolic_result.get("ok")),
        concolic_probes=int(concolic_result.get("probes", 0)) if concolic_result else 0,
        worktrees_created=0,
        auto_activated=False,
    )
    if signing_key is not None:
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("expected a key of at least 32 bytes")
        receipt["hmac_sha256"] = hmac.digest(signing_key, ir.canonical(receipt), "sha256").hex()
    return receipt
