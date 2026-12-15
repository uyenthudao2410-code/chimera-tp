"""Audit paired Node, guest TypeScript and complete workspace hash evidence."""
from __future__ import annotations

import math
import sys
from pathlib import Path

if __package__:
    from . import measure_node_groups as node
    from . import measure_typescript_guest as ts
    from .verify_adapter_evidence import valid_hash
    from .verify_dotnet_report import require
    from .verify_scope_performance import FIXTURE, V47, distribution, script_hash
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure_node_groups as node
    import measure_typescript_guest as ts
    from verify_adapter_evidence import valid_hash
    from verify_dotnet_report import require
    from verify_scope_performance import FIXTURE, V47, distribution, script_hash


def check_node_session(session, route, arm, release, *, windows=True):
    require(__debug__ and session["arm"] == arm and session["release"] == release
            and session["route"] == route and session["fixture_sha256"] == FIXTURE, "Node session")
    try:
        node.check(session)
    except AssertionError as exc:
        raise ValueError("incomplete Node evidence") from exc
    for row in session["rows"]:
        kind = row["kind"]
        target = [f"z.test.{kind}"]
        inputs = [f"src/core.{kind}"]
        if kind in node.KINDS[-2:]:
            target = ["direct.test.cjs", "indirect.test.cjs"]
            inputs = ["core.cjs", *(f"unused_{i}.cjs" for i in range(7))]
        commands = row["commands"]
        require(row["target"] == target and sorted(commands[0]["files"]) == sorted(inputs), "Node fixture")
        require(all(c["files"] for c in commands) and len({c["pid"] for c in commands}) == len(commands),
                "Node launches")
        if windows:
            require(all(c["job"] is True and c["work_conserving"] is (arm != "baseline") for c in commands),
                    "unexpected scheduling")


def check_node(data, epoch):
    sessions = data["sessions"]
    require(data["pairs"] == 4 and len(sessions) == 24, "Node coverage")
    for index, session in enumerate(sessions):
        pair, step = divmod(index, 6)
        route, turn = divmod(step, 3)
        order = node.ARMS[::(-1 if (pair + route) % 2 else 1)]
        arm = order[turn]
        require(session["pair"] == pair, "Node pair")
        check_node_session(session, node.ROUTES[route], arm, V47 if arm == "baseline" else epoch)
    summary = node.summarize(sessions)
    require(data["summary"] == summary, "Node summary")
    for arm in node.ARMS:
        group = summary[arm + "_multi"]
        require(group["test_files"] == group["n"] * 2 == 96 and
                group["launches"] == (96 if arm == "candidate" else 144), "batch counts")
    return summary


def check_guest(data):
    require(__debug__ and data["compiler"] == "5.9.3" and data["pairs"] == 4, "guest TypeScript sample")
    try:
        ts.check(data)
    except AssertionError as exc:
        raise ValueError("guest compiler evidence") from exc
    summary = ts.summarize(data["points"])
    for key in ("ms", "throttled_ms", "guest_psi_ms"):
        require(summary["single"][key] < summary["default"][key], "guest compiler regression " + key)
    return summary


def _tree_controls(rows):
    names = ["initial", "repeat", "tail", "original", "new", "moved", "removed"]
    require([r["mode"] for r in rows] == names and len({r["mtime_ns"] for r in rows}) == 1,
            "snapshot timestamp controls")
    for i, row in enumerate(rows):
        require(row["complete"] and not row["reason"] and row["digest"] == row["oracle"]
                and valid_hash(row["digest"]) and valid_hash(row["manifest"]), "full hash oracle")
        extra = int(i in (4, 5))
        require(row["files"] == 3 + extra and row["bytes"] == (84 << 20) + 3 * extra
                and row["size"] == 28 << 20 and type(row["mtime_ns"]) is int, "mutation count")
        require(row["directories"] == 4 and row["reused"] == [0, 4, 2, 2, 2, 1, 2][i], "receipt invalidation")
    for key in ("digest", "manifest"):
        require(len({rows[i][key] for i in (0, 1, 3, 6)}) == 1
                and len({r[key] for r in rows}) == 4, "content, rename or restoration missed")


def check_tree(data):
    require(valid_hash(data["before"]) and valid_hash(data["after"]) and data["before"] != data["after"]
            and data["tool"] == script_hash(Path(__file__).with_name("measure_verification_tree.py")),
            "snapshot code identity")
    old = data["original"]
    require(old["mode"] == "original" and old["complete"] is False and old["reason"] == "byte_limit"
            and old["manifest"] is None and 0 < old["bytes"] <= 32 << 20, "old limit")
    rows = data["rows"]
    require(len(rows) == 36 and len({(r["files"], r["bytes"], r["manifest"]) for r in rows}) == 1
            and 32 << 20 < rows[0]["bytes"] <= 128 << 20, "inconsistent checkout")
    modes = ["raised", "fresh", "incremental"]
    digests = {}
    for i, row in enumerate(rows):
        pair, step = divmod(i, 3)
        order = modes[pair % 3:] + modes[:pair % 3]
        mode = order[::(-1 if pair % 2 else 1)][step]
        require(row["pair"] == pair and row["mode"] == mode and row["complete"] is True and not row["reason"]
                and row["files"] > old["files"] and 0 < row["ms"] < math.inf, "snapshot pairs")
        require(valid_hash(row["manifest"]) and valid_hash(row["digest"]) and
                digests.setdefault(mode == "raised", row["digest"]) == row["digest"], "snapshot identity")
        if mode == "incremental":
            require(row["directories"] > 0 and row["reused"] == (row["directories"] if pair else 0),
                    "directory reuse")
        else:
            require(row["directories"] is None and row["reused"] is None, "unexpected reuse")
    _tree_controls(data["controls"])
    summary = {mode: distribution([r["ms"] for r in rows if r["mode"] == mode]) for mode in modes}
    require(summary == data["summary"], "snapshot summary")
    return summary
