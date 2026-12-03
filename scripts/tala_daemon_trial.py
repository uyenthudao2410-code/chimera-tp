"""Exercise the shipped ABI on a temporary loopback daemon and sample its process RSS."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def experiment(model=False):
    import psutil
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon

    parent = psutil.Process()
    start_dir = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="tala-http-") as tmp:
        root = Path(tmp)
        config = OpsConfig(node_name="tala-acceptance", role="server", dashboard_bind="127.0.0.1:0",
                           beam_port=0, query_port=0, rpc_v4_port=0, rpc_v6_port=-1, warp_port=0,
                           nat_punch_port=0, edge_proxy_port=-1, edge_targets={}, phantom_enabled=False,
                           search_roots=[tmp], allowed_query_roots=[tmp])
        os.chdir(root)
        daemon = None
        stop = threading.Event()
        samples = []
        def sample():
            while not stop.wait(.01):
                samples.append(parent.memory_info().rss)
        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            daemon = ChimeraDaemon(config=config, ops_dir=root, auto_seed_on_empty=False).start()
            unloaded = not any(".frontier.tala_" in name for name in sys.modules)
            anchor = f"http://127.0.0.1:{daemon.http_addr[1]}"
            client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            def send(endpoint, payload=None):
                body = json.dumps(payload).encode() if payload is not None else None
                req = urllib.request.Request(anchor+endpoint, data=body,
                                             headers={"Content-Type": "application/json"})
                try:
                    with client.open(req, timeout=125) as res:
                        return json.load(res)
                except urllib.error.HTTPError as exc:
                    with exc:
                        error = json.load(exc)
                    if isinstance(error, dict) and "ok" in error:
                        return error
                    raise RuntimeError(f"HTTP {exc.code}: {error}") from exc
            def dispatch(action, **fields):
                return send("/v1/frontier/dispatch", dict(action=action, **fields))
            abi = send("/v1/frontier/abi")
            before = parent.memory_info().rss
            frozen = dispatch("tala_spine", mode="freeze", session="net",
                              blocks=[dict(layer=0, key="rule", content="immutable")])
            stage = dispatch("tala_spine", mode="update", session="net", key="rule",
                             generation=1, text="immutable plus edit")
            receipt = dispatch("tala_spine", mode="read", session="net")
            anchors_ok = (frozen["anchors"]["rule"] == hashlib.sha256(b"immutable").hexdigest()
                          and stage["frame_bytes"] <= 250 and receipt["messages"][1]["seq"] == 1)
            roma = dispatch("tala_object", sha256=frozen["anchors"]["rule"])
            facts = dispatch("tala_facts", mode="record", namespace="e", name="v",
                             evidence="observed version 2", facts={"v": 2})
            check = dispatch("tala_facts", mode="interpret", namespace="e", name="v",
                             branch="review", epoch=1, claims={"v": 1})
            algebra = dispatch("tala_search", rounds=2)
            handoff = dispatch("tala_exchange", op="inventory", cells=16)
            numeric = dispatch("tala_scores", bank=[[1,2]], decoder=[[3],[-4]], queries=[[9]])
            layout = dispatch("tala_cache_budget", tokens=8)
            details = dispatch("tala_infer", rows=[[25,24,51,45,33,4]], device="cuda" if model else "cpu")
            ok = all((anchors_ok, roma["content_base64"]=="aW1tdXRhYmxl", facts["ok"], check["conflicts"]["v"],
                      algebra["work_after"] < algebra["work_before"], handoff["request"],
                      numeric["scores"]==[[-45]], layout["tala_bytes"]==223232,
                      (details.get("worker_exited") and details.get("ok")) if model else
                      details.get("status")=="unconfigured"))
            samples.append(parent.memory_info().rss)
            return dict(ok=ok, abi_actions=[n for n in abi["actions"] if n.startswith("tala_")],
                        daemon_rss_before_actions=before, daemon_rss_peak_sample_bytes=max(samples),
                        daemon_rss_after_bytes=samples[-1], rss_sample_count=len(samples),
                        lazy_at_boot=unloaded, torch_in_daemon="torch" in sys.modules, model=details)
        finally:
            stop.set()
            sampler.join()
            try:
                if daemon is not None:
                    daemon.close()
            finally:
                os.chdir(start_dir)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model", action="store_true")
    p.add_argument("--receipt", type=Path)
    args = p.parse_args()
    result = experiment(args.model)
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2, allow_nan=False)
    print(json.dumps(result, allow_nan=False))
    sys.exit(0 if result["ok"] else 1)
