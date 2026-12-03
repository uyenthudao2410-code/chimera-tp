"""Measure Part XXXIV and replay a saved, content-bound benchmark receipt."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _daemon_probe():
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.zygote_worker import current_rss_mib

    with tempfile.TemporaryDirectory() as directory:
        cfg = OpsConfig(node_name="xxxiv-probe", role="server", dashboard_bind="127.0.0.1:0",
                        beam_port=0, query_port=0, rpc_v4_port=0, rpc_v6_port=-1,
                        warp_port=0, nat_punch_port=0, edge_proxy_port=-1, edge_targets={},
                        search_roots=[directory], allowed_query_roots=[directory])
        daemon = ChimeraDaemon(config=cfg, ops_dir=Path(directory))
        daemon.start()
        try:
            endpoint = f"http://127.0.0.1:{daemon.http_addr[1]}/v1/frontier"
            prefix = "chimera_tp.platform.frontier"
            boot_modules = sorted(m for m in sys.modules if m.startswith(prefix))
            rss = current_rss_mib()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(endpoint+"/abi", timeout=10) as response:
                manifest = json.load(response)
            req = urllib.request.Request(endpoint+"/dispatch", method="POST",
                                         headers={"Content-Type": "application/json"},
                                         data=_json(dict(action="xxxiv_padic", paths={"r": [], "c": ["x"]},
                                                         first="r", second="c")))
            with opener.open(req, timeout=10) as response:
                result = json.load(response)
            first_rss = current_rss_mib()
            from threading import Event, Thread
            done = Event()
            samples = [rss, first_rss]

            def sample():
                while not done.wait(0.005):
                    samples.append(current_rss_mib())

            sampler = Thread(target=sample, daemon=True)
            sampler.start()
            try:
                ab_req = urllib.request.Request(endpoint+"/dispatch", method="POST",
                                                data=_json(dict(action="xxxiv_ab", repeats=3)),
                                                headers={"Content-Type": "application/json"})
                with opener.open(ab_req, timeout=60) as response:
                    ab = json.load(response)
                after_all = current_rss_mib()
            finally:
                done.set()
                sampler.join()
            peak = max([after_all, *samples])
            return dict(ok=result.get("distance") == "1" and not boot_modules and ab["ok"],
                        cold_frontier_modules=boot_modules, cold_working_set_mib=rss,
                        after_request_working_set_mib=first_rss, after_all_working_set_mib=after_all,
                        sampled_peak_mib=peak, sample_count=len(samples), sample_interval_ms=5,
                        under_80_mib=0 < peak < 80, http_status=response.status,
                        advertised_actions=sum(a.startswith("xxxiv_") for a in manifest["actions"]),
                        http_result=result)
        finally:
            daemon.close()


def _sources():
    root = ROOT/"chimera_tp"/"platform"/"frontier"
    modules = ("__init__", "engine", "sheaf_cohomology", "wasserstein_fluid", "noether_invariant", "padic_cortex",
               "propagator_mind", "maxwell_demon", "crystal_exchange", "integer_rewrites", "godel_engine", "functor_os",
               "transcendence", "transcendence_bench", "ozaki_rns", "egraph_optimizer", "causal_koopman",
               "tropical_calculus", "sketch_iblt_proof")
    files = [root/(m+".py") for m in modules]
    files.extend([root.parent/"guarded_cas.py", root.parent/"bios"/"soul.py",
                  root.parent/"agent_workspace.py", root.parent/"substrate.py", root.parent/"client.py",
                  root.parent/"frontier"/"coprime_kv_swarm.py", Path(__file__).resolve(),
                  ROOT/"scripts"/"check_transcendence_mutations.py", ROOT/"tests"/"test_transcendence_math.py",
                  ROOT/"tests"/"test_transcendence_systems.py"])
    return {f.relative_to(ROOT).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def _probe_subprocess():
    p = subprocess.run([sys.executable, __file__, "--probe-only"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=90)
    if p.returncode:
        raise RuntimeError(p.stderr[-1500:])
    return json.loads(p.stdout.splitlines()[-1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write a new JSON receipt")
    parser.add_argument("--verify", type=Path, help="replay a saved receipt against this checkout")
    parser.add_argument("--repeats", type=int, default=21)
    parser.add_argument("--probe-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe_only:
        print(json.dumps(_daemon_probe(), ensure_ascii=True))
        return 0
    if args.verify:
        from chimera_tp.platform.frontier.godel_engine import verify
        receipt = json.loads(args.verify.read_text(encoding="utf-8"))
        digest = receipt.pop("measurement_sha256")
        ok = (digest == hashlib.sha256(_json(receipt)).hexdigest() and
              receipt["sources"] == _sources() and verify(receipt["ab"]["results"]["godel"]["proposal"]))
        print(json.dumps({"verified": ok, "measurement_sha256": digest}))
        return 0 if ok else 1
    if args.output and args.output.exists():
        parser.error("--output must name a new file")
    from chimera_tp import __version__
    from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine
    probe = _probe_subprocess()
    result = ChimeraFrontierEngine(repo_root=ROOT).dispatch("xxxiv_ab", repeats=args.repeats)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    receipt = dict(schema="chimera.transcendence.measurement.v1", utc=stamp, package_version=__version__,
                   python=sys.version, os=platform.platform(), machine=platform.machine(), daemon=probe,
                   sources=_sources(), ab=result, auto_activated=False)
    receipt["measurement_sha256"] = hashlib.sha256(_json(receipt)).hexdigest()
    if args.output:
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(receipt, f, indent=2, ensure_ascii=True, allow_nan=False)
            f.write("\n")
    print(json.dumps(dict(ok=result["ok"] and probe["ok"], receipt=receipt["measurement_sha256"],
                          workloads=result["workloads"], godel=result["results"]["godel"]["status"],
                          daemon=probe, output=str(args.output) if args.output else None)))
    return 0 if result["ok"] and probe["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
