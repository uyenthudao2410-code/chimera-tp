"""Exercise the serving MCP process with same-timestamp web edits and external witnesses."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from .measure_dotnet_live import request
else:
    from measure_dotnet_live import request

SUITES = ["direct.test.cjs", "indirect.test.cjs"]


def cases(kind, route):
    if kind == "cjs":
        for value in (2, 3, 2, 3):
            yield f"module.exports = {value};", False, "tests_failed" if value == 2 else None
    elif kind == "types":
        bad = "export const count: number = 'x';"
        yield bad, False, None
        yield bad, True, "type_error"
        if route == "agent":
            yield bad, False, "type_error"
        yield bad.replace("'x'", "123"), route == "direct", None
    else:
        good = "throw Error('must only be parsed'); export const el = <x>ok</x>;"
        yield good, False, None
        yield good.replace("</x>", "</y>"), False, "syntax_error"
        yield good, False, None


def setup(root, kind, witness):
    root.mkdir()
    record = "require('node:fs').appendFileSync(" + json.dumps(str(witness)) + ", "
    if kind == "cjs":
        (root / "api.cjs").write_text("module.exports = require('./core.cjs');", encoding="utf8")
        for i, name in enumerate(SUITES):
            code = (
                f"const value = require('./{('core', 'api')[i]}.cjs');\n"
                f"require('node:test')('{name}', () => {{\n"
                f"    {record}'{('D', 'I')[i]}' + value + '\\n');\n"
                f"    require('node:assert/strict').equal({('typeof value', 'value')[i]}, "
                + ("'number'" if i == 0 else "3") + ");\n});\n"
            )
            (root / name).write_text(code, encoding="utf8")
        return root / "core.cjs"
    (root / "tsconfig.json").write_text(
        '{"compilerOptions":{"strict":true,"skipLibCheck":true,"jsx":"preserve"},"include":["*.tsx"]}',
        encoding="utf8",
    )
    (root / "green.test.cjs").write_text(
        "require('node:test')('green', () => " + record + "'G\\n'));", encoding="utf8")
    return root / ("Widget.tsx" if kind == "types" else "Component." + kind)


def run_case(root, kind, route, call):
    witness = root.with_suffix(".witness")
    source = setup(root, kind, witness)
    previous = ""
    seen = 0
    rows = []
    stamp = None
    for index, (code, typecheck, expected) in enumerate(cases(kind, route)):
        start = time.perf_counter()
        source.write_bytes(code.encode("utf8"))
        if stamp is None:
            stamp = source.stat().st_mtime_ns
        os.utime(source, ns=(stamp, stamp))
        params = dict(repo=str(root), changed_files=[source.name], offload="local", typecheck=typecheck,
                      auto_harvest=False, timeout_s=60)
        tool = "chimera_commit_verify"
        if route == "agent":
            tool = "chimera_hive_cortex"
            params.update(action="agent_cycle", goal="verify", previous=previous,
                          conversation_id="web-live-" + root.parent.name + "-" + kind)
        result = call(tool, params)
        elapsed = round((time.perf_counter() - start) * 1000, 3)
        proof = result.get("verify") or result
        previous = result.get("context_id", "")
        assert route != "agent" or previous
        assert proof.get("error") == expected and result["ok"] is (expected is None), (
            kind, route, index, proof.get("error"), proof.get("stage"))
        assert source.stat().st_mtime_ns == stamp and source.read_bytes() == code.encode()
        assert not (root / "Widget.js").exists() and not (root / "Widget.jsx").exists()
        markers = witness.read_text(encoding="utf8").splitlines()
        item = dict(kind=kind, route=route, i=index, requested=typecheck, ok=result["ok"],
                    error=proof.get("error"), ms=elapsed, checks=proof["checks"], suites=proof["suites"],
                    cache_hit=proof["cache_hit"], witness=sorted(markers[seen:]), mtime_ns=stamp,
                    digest=hashlib.sha256(source.read_bytes()).hexdigest())
        seen = len(markers)
        rows.append(item)
    return rows


def validate(rows):
    expected = [(kind, route) for route in ("direct", "agent") for kind in ("cjs", "jsx", "tsx", "types")]
    assert len(rows) == len(expected)
    for sequence, (kind, route) in zip(rows, expected, strict=True):
        assert len({r["mtime_ns"] for r in sequence}) == 1
        for i, (row, case) in enumerate(zip(sequence, cases(kind, route), strict=True)):
            code, requested, error = case
            assert type(row["mtime_ns"]) is int and row["mtime_ns"] > 0
            assert row["i"] == i and (row["kind"], row["route"]) == (kind, route)
            assert row["digest"] == hashlib.sha256(code.encode()).hexdigest()
            assert row["requested"] is requested and row["ok"] is (error is None) and row["error"] == error
            assert 0 < row["ms"] < 65000 and row["cache_hit"] is False
            checks = row["checks"]
            assert checks["types_verified"] is (kind == "types" and i > 0 and error is None)
            if error in {"syntax_error", "type_error"}:
                assert not row["suites"] and not row["witness"] and not checks["tests_verified"]
                continue
            assert checks["syntax_verified"] and checks["syntax_files"] == checks["node_launches"] == 1
            tests = SUITES if kind == "cjs" else ["green.test.cjs"]
            assert len(row["suites"]) == checks["node_files_verified"] == len(tests)
            assert sorted(s["tests"] for s in row["suites"]) == [[name] for name in tests]
            for suite in row["suites"]:
                failed = bool(error) and suite["tests"] == [SUITES[1]]
                assert suite["ok"] is (not failed)
                assert suite["passed"] == int(not failed) and suite["failed"] == int(failed)
                assert suite["skipped"] == suite["todo"] == 0
            if kind == "cjs":
                v = 2 if error else 3
                assert row["witness"] == [f"D{v}", f"I{v}"]
            else:
                assert row["witness"] == ["G"] and checks["typescript"] == "5.9.3"
    return sum(map(len, rows))


def run(epoch):
    before = request(".well-known/chimera.json")
    assert Path(before["runtime_source_dir"]).name == epoch

    def call(name, arguments):
        message = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=name, arguments=arguments))
        return request("mcp", message)["result"]["structuredContent"]

    with tempfile.TemporaryDirectory(prefix="chimera-web-proof-") as folder:
        rows = [run_case(Path(folder) / (route + "-" + kind), kind, route, call)
                for route in ("direct", "agent") for kind in ("cjs", "jsx", "tsx", "types")]
    after = request(".well-known/chimera.json")
    assert after["pid"] == before["pid"] and after["runtime_source_dir"] == before["runtime_source_dir"]
    return dict(epoch=epoch, pid=before["pid"], rows=rows, count=validate(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32" or args.out.exists() or not __debug__:
        parser.error("requires Windows, assertions and a fresh output file")
    result = run(args.epoch)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(result, out, allow_nan=False)
    print(result["epoch"], result["pid"], result["count"])
