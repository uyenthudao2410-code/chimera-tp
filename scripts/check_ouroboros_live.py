"""Check the deployed loopback daemon with a disposable import graph.

The two MCP calls are inspections only. They neither execute tests nor allocate
a GPU. Only aggregate counts and release identity are written to stdout.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:9780"
FILES = ["pkg/core.py", "pkg/a.py", "pkg/b.py", "pkg/c.py"]
BRIDGE = "pkg/api.py"
TEST = "tests/test_api.py"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def fetch(opener, path, data=None):
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with opener.open(request, timeout=15) as response:
        return json.loads(response.read(2**20))


def rpc(opener, method, params):
    reply = fetch(opener, "/mcp", dict(jsonrpc="2.0", id=17, method=method, params=params))
    require(not reply.get("error") and reply.get("id") == 17, "MCP request failed")
    result = reply["result"]
    require(not result.get("isError"), "MCP returned a tool error")
    if method == "tools/list":
        return result["tools"]
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def inspect_pair(opener):
    with tempfile.TemporaryDirectory(prefix="ouro-live-") as directory:
        root = Path(directory)
        (root / "pkg").mkdir()
        (root / "tests").mkdir()
        (root / "pkg/__init__.py").touch()
        for name in FILES:
            (root / name).write_text("def calculate(n): return n + 1\n", encoding="utf-8")
        (root / BRIDGE).write_text("from .core import calculate\n", encoding="utf-8")
        (root / TEST).write_text(
            "from pkg.api import calculate\ndef test_value(): assert calculate(2) == 3\n",
            encoding="utf-8",
        )
        request = dict(
            repo=str(root), conversation_id=uuid.uuid4().hex, changed_files=FILES,
            action="agent_cycle", goal="inspect",
        )
        responses = []
        for options in ({}, {"intent": "refine_context", "rounds": 2}):
            item = rpc(opener, "tools/call", {
                "name": "chimera_hive_cortex", "arguments": {**request, **options},
            })
            require(item["ok"] and item["files_read"] == 4 and not item.get("verify"),
                    "unexpected read or verification")
            require(item["plan"]["tests"] == [TEST], "test scope changed")
            responses.append(item)
        baseline, refined = responses
        proof = refined["evidence"]["context_harness"]
        require([head["path"] for head in baseline["context"]] == FILES, "baseline changed")
        require([head["path"] for head in refined["context"]] == [FILES[0], BRIDGE, TEST, FILES[1]],
                "incomplete dependency path")
        require(proof["baseline"] == 0 and proof["composed"] == 1 and proof["delivered"]
                and not proof["learned"] and not proof["promoted"], "unexpected selection evidence")
        return dict(paths=[proof["baseline"], proof["composed"]], heads=4, routing=proof["routing"])


def check(expected, version):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def beacon():
        info = fetch(opener, "/.well-known/chimera.json")
        require(info.get("ok") and info["package_version"] == version, "wrong package")
        require(Path(info["runtime_source_dir"]).name == expected, "wrong epoch")
        rss = float(info["zero_weight"]["daemon_ram_mb"])
        require(0 < rss < 80, "memory budget exceeded")
        return info["pid"], rss

    before, start = beacon()
    tools = rpc(opener, "tools/list", {})
    require(len(tools) == 6 and any(t["name"] == "chimera_hive_cortex" for t in tools),
            "unexpected MCP catalog")
    status = fetch(opener, "/v1/frontier/dispatch", {"action": "ouroboros_status"})
    require(status.get("ok") and status["package_version"] == version
            and status["policy_max_passes"] == 1 and not status["colab"]["automatic"]
            and not status["colab"]["account_rotation"], "unexpected worker policy")
    try:
        policy = fetch(opener, "/v1/frontier/dispatch", {"action": "ouroboros_policy", "experiment": True})
        code = 200
        require(policy["ok"] and policy["valid"], "inconsistent ENDO response")
    except urllib.error.HTTPError as exc:
        # Frontier maps ok=false to 400. Accept only the explicit no-signal
        # plan and retain the actual status and reason for the operator.
        if exc.code != 400:
            raise
        with exc:
            policy = json.loads(exc.read(4096))
        code = exc.code
        require(policy["source"] == "nixl" and policy["ok"] is False and policy["valid"] is False
                and policy["error"] and policy["plan"] == dict(
                    mode="unavailable", passes=1, alpha=1.0, chunk_tokens=4096, consolidate=False
                ), "unexpected error from policy endpoint")
    require(policy["plan"]["passes"] == 1, "unbounded public policy")
    context = inspect_pair(opener)
    after, end = beacon()
    require(before == after, "daemon changed mid-probe")
    return dict(ok=True, version=version, epoch=expected, tools=len(tools), passes=1,
                endocrine=policy["plan"]["mode"], policy_http=code,
                signal_error=policy.get("error"), context=context, rss_mib=[start, end])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--version", default="18.2.0")
    args = parser.parse_args()
    print(json.dumps(check(args.epoch, args.version), allow_nan=False))
