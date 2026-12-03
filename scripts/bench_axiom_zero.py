"""Measure the eight Part XXXVII workloads and the public ABI of an isolated daemon."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if not sys.flags.isolated:
    sys.path.insert(0, str(ROOT))

for _proxy_key in ("NO_PROXY", "no_proxy"):
    _items = [item.strip() for item in os.environ.get(_proxy_key, "").split(",") if item.strip()]
    for _loopback in ("127.0.0.1", "localhost"):
        if _loopback not in _items:
            _items.append(_loopback)
    os.environ[_proxy_key] = ",".join(_items)


def daemon_probe():
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.zygote_worker import current_rss_mib

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory(prefix="axiom-daemon-") as directory:
        config = OpsConfig(node_name="axiom-acceptance", role="server", dashboard_bind="127.0.0.1:0",
                           beam_port=0, query_port=0, rpc_v4_port=0, rpc_v6_port=-1, warp_port=0,
                           nat_punch_port=0, edge_proxy_port=-1, edge_targets={}, phantom_enabled=False,
                           search_roots=[directory], allowed_query_roots=[directory])
        daemon = ChimeraDaemon(config=config, ops_dir=Path(directory), auto_seed_on_empty=False).start()
        base = f"http://127.0.0.1:{daemon.http_addr[1]}"

        def http(path, obj=None, headers=None):
            request = urllib.request.Request(base + path, data=None if obj is None else json.dumps(obj).encode(),
                                             headers={"Content-Type": "application/json", **(headers or {})})
            with opener.open(request, timeout=240) as response:
                payload = response.read()
                return (json.loads(payload) if payload else None), response.headers

        stop = threading.Event()
        samples = [current_rss_mib()]
        boot = sorted(x for x in sys.modules if x.startswith("chimera_tp.platform.frontier"))

        def poll():
            while not stop.wait(.005):
                samples.append(current_rss_mib())

        sampler = threading.Thread(target=poll, daemon=True)
        sampler.start()
        try:
            manifest, _ = http("/v1/frontier/abi")
            actions = [a for a in manifest["actions"] if a.startswith("axiom_")]
            init, headers = http("/mcp", dict(jsonrpc="2.0", id=1, method="initialize",
                                 params=dict(protocolVersion="2025-03-26", clientInfo={"name": "axiom-check"})))
            sid = {"Mcp-Session-Id": headers["Mcp-Session-Id"]}
            http("/mcp", dict(jsonrpc="2.0", method="notifications/initialized"), sid)
            listing, _ = http("/mcp", dict(jsonrpc="2.0", id=2, method="tools/list"), sid)
            tools = [t["name"] for t in listing["result"]["tools"]]
            def dispatch(action, **kwargs):
                return http("/v1/frontier/dispatch", dict(action=action, **kwargs))[0]
            proof = dispatch("axiom_vdf", seed_hex="6162", steps=16)
            results = [
                dispatch("axiom_silicon", op="ntt", values=[1, 1]).get("result") == [2, 0],
                dispatch("axiom_cbf", nominal=[1], barriers=[dict(margin=1, drift=0, gains=[-1],
                         disturbance_bound=0)], dt_s=1, gamma=.5, guard=dict(accepted=True, decision="accept")
                         ).get("control") == [.5],
                dispatch("axiom_conformal", stream=[[1, 1]] * 4, calibration=[.5] * 8,
                         mode="thermal").get("ok") is True,
                dispatch("axiom_oram", count=8, block_bytes=4, operations=[dict(id=0, data_hex="01020304"),
                         dict(id=0)]).get("prior_values") == ["00000000", "01020304"],
                dispatch("axiom_session", roles=["a", "b"], traces=[[{"from":"a","to":"b","tag":"hello"}]]
                         ).get("ok") is True,
                dispatch("axiom_vdf", seed_hex="6162", steps=16, proof=proof["proof"]).get("ok") is True,
                len(dispatch("axiom_lrc", op="encode", data_hex="3132333435363738").get("word_hex", "")) == 36,
                dispatch("axiom_concolic", source="def f(x):\n    return x + 1", function="f",
                         domains={"x":[0, 2]}, bounds=[1, 3]).get("ok") is True,
            ]
            both = dispatch("axiom_ab", steps=512, hardware=False)
            # Both externally accessible patch routes must reject before modifying either file.
            scratch = Path(directory) / "patch-fixture"
            scratch.mkdir()
            before = b"def ratio(x):\n    return x + 3\n"
            fixture = scratch / "model.py"
            fixture.write_bytes(before)
            contract = dict(function="ratio", domains={"x": [0, 10]})
            echo = {"path":"model.py", "numeric_contracts":[contract]}
            try:
                sym, _ = http("/v1/agent/atomic-patch", dict(repo=str(scratch), run_tests=False, edits=[
                    {**echo, "target":"x + 3", "replacement":"1 / (x - 7)"}]))
            except urllib.error.HTTPError as error:
                if not sys.platform.startswith("linux") or error.code != 409:
                    raise
                with error:
                    sym = json.load(error)
                if sym.get("error") != "guarded_build_required":
                    raise RuntimeError(f"unexpected Linux gate: {sym}")
            sym_unchanged = fixture.read_bytes() == before
            mcp, _ = http("/mcp", dict(jsonrpc="2.0", id=3, method="tools/call", params=dict(
                name="chimera_atomic_patch", arguments=dict(repo=str(scratch), edits=[
                    {**echo, "old":"x + 3", "new":"1 / (x - 7)"}]))), sid)
            payload = mcp["result"].get("structuredContent")
            if payload is None:
                payload = json.loads(mcp["result"]["content"][0]["text"])
            gates = dict(symbiont=sym.get("stage", sym.get("error")), mcp=payload.get("stage"),
                         symbiont_unchanged=sym_unchanged, mcp_unchanged=fixture.read_bytes() == before)
            stop.set()
            sampler.join()
            samples.append(current_rss_mib())
            peak = max(samples)
            return dict(ok=all(results) and both.get("ok") is True and len(tools)==6 and len(actions)==9
                        and not boot and 0 < peak < 80 and gates["mcp"] == "numeric_gate"
                        and gates["symbiont"] == ("guarded_build_required" if sys.platform.startswith("linux")
                                                   else "numeric_gate")
                        and gates["symbiont_unchanged"] and gates["mcp_unchanged"],
                        parts=manifest["parts"], subsystems=manifest["subsystems_count"], actions=actions,
                        direct_dispatch_order=["silicon","cbf","conformal","oram","session","vdf","lrc","concolic"],
                        direct_dispatch=results, aggregate=both.get("ok"), mcp_tools=tools,
                        negotiated_protocol=init["result"]["protocolVersion"], patch_gates=gates,
                        imported_at_boot=boot, cold_mib=samples[0], peak_mib=peak, ending_mib=samples[-1],
                        samples=len(samples), polling_ms=5)
        finally:
            stop.set()
            sampler.join()
            daemon.close()


def run(args):
    import chimera_tp
    from chimera_tp.platform.frontier.axiom_bench import benchmark, large_oram
    before = json.loads(args.before.read_text(encoding="utf-8-sig"))
    cmd = [sys.executable, *(["-I"] if sys.flags.isolated else []), str(Path(__file__).resolve()), "--daemon"]
    daemon = json.loads(subprocess.check_output(cmd, text=True, timeout=300).splitlines()[-1])
    result = benchmark(steps=args.steps, hardware=args.hardware)
    large = large_oram()
    cpu = result["results"]["silicon"]
    previous = statistics.median(r["ntt_ms"] for r in before["ntt"])
    current = statistics.median(r["ntt_ms"] for r in cpu["wildcard"])
    host = platform.platform()
    baseline_platform = before.get("platform")
    return dict(
        ok=bool(result["ok"] and daemon["ok"] and large["ok"]),
        large_oram=large,
        version=chimera_tp.__version__,
        utc=datetime.now(timezone.utc).isoformat(),
        python=platform.python_version(),
        host=host,
        source_package=str(Path(chimera_tp.__file__).resolve()),
        sha256_before=hashlib.sha256(args.before.read_bytes()).hexdigest(),
        before_ntt_platform=baseline_platform,
        before_ntt_ms=previous,
        after_ntt_ms=current,
        ntt_ratio=previous / current if baseline_platform == host else None,
        software=daemon,
        workloads=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, default=ROOT/"tasks"/"axiom_zero_before_20261202.json")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--steps", type=int, default=20000)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    record = daemon_probe() if args.daemon else run(args)
    if args.out:
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
        print(f"{args.out}: ok={record['ok']}")
    else:
        print(json.dumps(record, ensure_ascii=True, allow_nan=False))
    raise SystemExit(0 if record["ok"] else 1)
