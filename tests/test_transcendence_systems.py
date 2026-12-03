"""Adversarial and end-to-end checks of repair, result reuse, review and adapter laws."""

import copy
import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

import pytest

from chimera_tp.platform.frontier import functor_os, godel_engine
from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine, PART_34_ACTIONS
from chimera_tp.platform.frontier.integer_rewrites import digest, source_target
from chimera_tp.platform.frontier.maxwell_demon import LandauerHarvester, energy_accounting, reconcile
from chimera_tp.platform.frontier.propagator_mind import PropagatorNetwork

ROOT = Path(__file__).resolve().parents[1]


def fact(label, cell, *, lo=None, hi=None, cost=0):
    return dict(id=label, cell=cell, lo=lo, hi=hi, retractable=bool(cost), cost=cost)


def test_bidirectional_interval_closure_and_input_permutation():
    facts = [fact("s", "sum", lo=8, hi=9), fact("a", "a", lo=2, hi=3)]
    rules = [dict(op="add", a="a", b="b", out="sum"),
             dict(op="affine", a="b", out="neg", factor=-2, bias=3)]
    r = PropagatorNetwork(facts, rules).solve()
    assert r["intervals"]["b"] == ["5", "7"] and r["intervals"]["neg"] == ["-11", "-7"]
    assert PropagatorNetwork(facts[::-1], rules[::-1]).solve() == r
    facts = [fact("neg", "neg", lo=-7, hi=-5)]
    assert PropagatorNetwork(facts, rules).solve()["intervals"]["b"] == ["4", "5"]


def test_tms_repairs_match_exhaustive_weighted_oracle():
    facts = [fact("shared", "x", lo=8, cost=3), fact("low1", "y", hi=3, cost=2),
             fact("low2", "z", hi=3, cost=2), fact("hard", "z", lo=2)]
    rules = [dict(op="equal", a="x", out=c) for c in ("y", "z")]
    net = PropagatorNetwork(facts, rules)
    candidates = []
    for k in range(4):
        for dropped in combinations(facts[:3], k):
            remaining = [f for f in facts if f not in dropped]
            if max((f["lo"] for f in remaining if f["lo"] is not None), default=-99) <= min(
                    (f["hi"] for f in remaining if f["hi"] is not None), default=99):
                candidates.append(sum(f["cost"] for f in dropped))
    r = net.solve()
    assert r["repair_cost"] == min(candidates) and r["retracted"] == ["shared"]
    assert r["intervals"]["x"] == ["2", "3"]
    for core in r["nogoods"]:
        fs = [f for f in facts if f["id"] in core["assumptions"]]
        assert core["inclusion_minimal"]
        assert PropagatorNetwork(fs, rules).solve(repair=False)["status"] == "conflict"
        assert all(PropagatorNetwork([f for f in fs if f != removed], rules).solve(repair=False)["ok"]
                   for removed in fs)
    assert net.solve(max_states=1)["status"] == "branch_limit"


def test_tms_hard_conflict_and_diverging_cycle_have_distinct_outcomes():
    assert PropagatorNetwork([fact("bad", "x", hi=2, lo=3)], []).solve()["status"] == "hard_conflict"
    net = PropagatorNetwork([fact("lower", "x", lo=0)], [dict(op="affine", a="x", out="x", factor=1, bias=1)])
    assert net.solve(max_updates=15)["status"] == "propagation_limit"


def test_landauer_concurrent_producer_retry_and_exact_scope(tmp_path):
    store = LandauerHarvester(tmp_path)
    calls = []
    def compute(raw):
        calls.append(1)
        time.sleep(.01)
        return raw*17

    def get(env="p311", scope="alpha", params=None):
        return store.get_or_compute("compile:v1", b"abc", compute, environment=env, scope=scope, parameters=params)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: get(), range(4)))
    assert len(calls) == 1 and sum(not r[1]["hit"] for r in results) == 1
    assert len({r[0] for r in results}) == 1
    assert len({get()[1]["work_sha256"], get("other")[1]["work_sha256"], get(scope="beta")[1]["work_sha256"],
                get(params={"v": 1})[1]["work_sha256"]}) == 4

    def crash(_):
        raise RuntimeError("interrupted producer")
    with pytest.raises(RuntimeError):
        store.get_or_compute("failed", b"x", crash, environment="v1", scope="t")
    assert not store.get_or_compute("failed", b"x", bytes, environment="v1", scope="t")[1]["hit"]


def test_reuse_cross_process_and_verified_import(tmp_path):
    root = tmp_path/"a"
    a, b = LandauerHarvester(root), LandauerHarvester(tmp_path/"b")
    raw, info = a.get_or_compute("id", b"something", bytes, environment="v1", scope="local")
    key, wanted = info["work_sha256"], hashlib.sha256(raw).hexdigest()
    snippet = """
from chimera_tp.platform.frontier.maxwell_demon import LandauerHarvester
import sys
def missed(_):
    raise RuntimeError('unnecessary recomputation')
assert LandauerHarvester(sys.argv[1]).get_or_compute('id', b'something', missed, environment='v1', scope='local')[1]['hit']
"""
    subprocess.run([sys.executable, "-c", snippet, str(root)], cwd=ROOT, check=True, timeout=15)
    delta = reconcile(a.inventory(), b.inventory())
    assert delta["only_left"] == [key] and not delta["only_right"]
    manifest, blob = a.export(key)
    with pytest.raises(ValueError):
        b.receive(manifest, blob, expected_work=key, expected_output="0"*64)
    with pytest.raises(ValueError):
        b.receive(manifest, blob+b"extra", expected_work=key, expected_output=wanted)
    import zlib
    forged_blob = zlib.compress(b"X"*len(raw))
    forged = dict(manifest, object_blake2s=hashlib.blake2s(forged_blob, digest_size=16).hexdigest())
    with pytest.raises(ValueError, match="result SHA-256"):
        b.receive(forged, forged_blob, expected_work=key, expected_output=wanted)
    assert b.receive(manifest, blob, expected_work=key, expected_output=wanted)
    assert not b.receive(manifest, blob, expected_work=key, expected_output=wanted)
    assert b.export(key) == (manifest, blob)
    obj = info["object_blake2s"]
    path = root/"objects"/obj[:2]/obj
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        a.export(key)


def test_reconciliation_and_energy_fail_closed():
    a = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(128)]
    assert not reconcile(a, [], cells=16)["ok"]
    assert reconcile([a[0]], [a[0][:16]+"0"*48])["error"] == "compact_id_collision"
    assert energy_accounting()["avoided_j"] is None
    assert energy_accounting(recompute_j=10, reuse_j=2, cluster_j=40)["reuse_ratio"] == .2
    assert energy_accounting(recompute_j=2, reuse_j=3, cluster_j=40)["avoided_j"] == -1
    with pytest.raises(ValueError):
        energy_accounting(recompute_j=-1)


def _timings(before, after):
    return [dict(z=z, order=[0, 1] if i % 2 else [1, 0], ns=[256*before+i, 256*after+i])
            for i in range(24) for z in range(2)]


def test_proof_gate_all_outcomes_and_review_diff(monkeypatch):
    assert godel_engine.propose(candidate=["add", "m", "n"])["status"] == "rejected_equivalence"
    assert godel_engine.propose(policy={"deadline_ms": .5})["status"] == "rejected_envelope"
    monkeypatch.setattr(godel_engine, "_measure", lambda *args: _timings(200, 300))
    p = godel_engine.propose()
    assert p["payload"]["status"] == "insufficient_measured_gain" and p["review_diff"] is None
    monkeypatch.setattr(godel_engine, "_measure", lambda *args: _timings(300, 200))
    p = json.loads(json.dumps(godel_engine.propose()))
    assert p["payload"]["status"] == "awaiting_human_review" and godel_engine.verify(p)
    assert godel_engine.propose(policy={"minimum_gain_ns": 150})["payload"]["status"] == "insufficient_measured_gain"
    subprocess.run(["git", "apply", "--check", "--", "-"], cwd=ROOT, input=p["review_diff"].encode(),
                   check=True, capture_output=True)
    assert source_target("ozaki_memory")[0]["file_sha256"] == p["payload"]["source"]["file_sha256"]


def test_fold_replay_mutants_and_attestation(monkeypatch):
    monkeypatch.setattr(godel_engine, "_measure", lambda *args: _timings(300, 200))
    key = bytes(range(32))
    envelope = godel_engine.propose_attested(key)
    assert godel_engine.verify_attested(envelope, key)
    assert not godel_engine.verify_attested(envelope, key[::-1])
    p = envelope["proposal"]
    for field, value in [("auto_activated", True), ("status", "activated"), ("laws_sha256", "0"*64),
                         ("candidate", ["add", "k", "n"])]:
        changed = copy.deepcopy(p)
        changed["payload"][field] = value
        changed["receipt_sha256"] = digest([changed["payload"], changed["certificate"]])
        assert not godel_engine.verify(changed)
    for field in ("w_acc_hex", "transcript_root", "r_acc_hex", "steps_folded"):
        changed = copy.deepcopy(p)
        changed["certificate"]["receipt"][field] = 0
        assert not godel_engine.verify(changed)
    changed = copy.deepcopy(p)
    changed["review_diff"] += "altered"
    assert not godel_engine.verify(changed)
    forged = copy.deepcopy(envelope)
    forged["proposal"]["payload"]["timings"][0]["ns"][0] += 1
    assert not godel_engine.verify_attested(forged, key)


def _poset(n):
    arrows = {f"{i}{j}": [str(i), str(j)] for i in range(n) for j in range(i, n)}
    return dict(objects=list(map(str, range(n))), arrows=arrows,
                identities={str(i): str(i)*2 for i in range(n)},
                composition=[[f, g, f[0]+g[1]] for f in arrows for g in arrows if f[1] == g[0]])


def _mapping(cat, obj):
    return dict(objects=obj, arrows={f: obj[a]+obj[b] for f, (a, b) in cat["arrows"].items()})


def test_finite_adjunction_naturality_and_adapter_fallback():
    c, d = _poset(3), _poset(2)
    f = _mapping(c, {"0": "0", "1": "1", "2": "1"})
    g = _mapping(d, {"0": "0", "1": "2"})
    result = functor_os.adjunction(c, d, f, g, {"0": "00", "1": "12", "2": "22"}, {"0": "00", "1": "11"})
    assert result["ok"] and not result["triangle_violations"]
    group = dict(objects=["x"], arrows={a: ["x", "x"] for a in "iu"}, identities={"x": "i"},
                 composition=[[a, b, "i" if a == b else "u"] for a in "iu" for b in "iu"])
    identity = dict(objects={"x": "x"}, arrows={"i": "i", "u": "u"})
    collapse = dict(objects={"x": "x"}, arrows={"i": "i", "u": "i"})
    assert not functor_os.naturality(group, group, identity, collapse, {"x": "i"})["ok"]
    corrupt = copy.deepcopy(c)
    corrupt["composition"].pop()
    with pytest.raises(ValueError):
        functor_os.FiniteCategory(**corrupt)
    ops = {"a": dict(input="bytes", output="int", capability="transport"),
           "b": dict(input="int", output="int", capability="tropical")}
    fallback = {"transport": len, "tropical": lambda x: 2*x}
    plan = functor_os.compile_adapter(ops, ["a", "b"], input_type="bytes")
    assert functor_os.run_adapter(plan, b"abc", fallback=fallback) == 6
    assert functor_os.run_adapter(plan, b"abc", fallback=fallback, attached={"tropical": lambda x: x+1}) == 4
    assert functor_os.run_adapter(functor_os.compile_adapter({}, [], input_type="bytes"), b"abc", fallback={}) == b"abc"
    with pytest.raises(ValueError):
        functor_os.compile_adapter(ops, ["b", "a"], input_type="int")


def test_real_proposal_guard_and_dispatch(tmp_path):
    from chimera_tp.platform.client import ChimeraClient
    engine = ChimeraFrontierEngine(repo_root=tmp_path)
    assert set(PART_34_ACTIONS) <= set(engine.open_abi_manifest()["actions"])
    package = engine.dispatch("xxxiv_propose")
    assert package["ok"] and engine.dispatch("xxxiv_verify", proposal=package)["ok"]
    for guard in ({}, {"accepted": False}, {"accepted": True, "decision": "defer"}):
        assert not engine.dispatch("xxxiv_functor_audit", proposal=package, admission=guard, node="test")["ok"]
    assert engine.dispatch("xxxiv_functor_audit", proposal=package,
                           admission=dict(accepted=True, decision="accept"), node="test")["ok"]
    assert not engine.dispatch("xxxiv_sheaf", nodes=["x"], edges=[{}])["ok"]
    args = dict(operation="xor_scale", input_hex="abcd", scope="test")
    assert not engine.dispatch("xxxiv_reuse", **args)["hit"]
    assert engine.dispatch("xxxiv_reuse", **args)["hit"]
    cli = ChimeraClient(app="verify", anchor_url="http://127.0.0.1:1", auto_register=False)
    cli.available = False
    r = cli.frontier_dispatch("xxxiv_drift", before=[1, 0], after=[0, 1])
    assert r["ok"] and r["via"] == "in_process_fallback"

def test_one_request_reply_over_loopback_and_full_hash_collision(tmp_path):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    import urllib.request
    from chimera_tp.platform.frontier.crystal_exchange import consume_reply, pull_reply, pull_request

    producer, consumer = (LandauerHarvester(tmp_path/n) for n in ("producer", "consumer"))
    for data in (b"one", b"shared"):
        producer.get_or_compute("id", data, bytes, environment="v1", scope="test")
    for data in (b"two", b"shared"):
        consumer.get_or_compute("id", data, bytes, environment="v1", scope="test")
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(request)
            reply = pull_reply(producer, request)
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    request = pull_request(consumer)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.handle_request, daemon=True)
        worker.start()
        with opener.open(
            urllib.request.Request(f"http://127.0.0.1:{server.server_port}/pull", data=request),
            timeout=5,
        ) as response:
            reply = response.read()
        worker.join(5)
    assert calls == [request]
    keys = producer.inventory()
    expected = {k: producer.export(k)[0]["output_sha256"] for k in keys}
    with pytest.raises(ValueError):
        consume_reply(consumer, request, reply, expected_outputs={})
    assert consume_reply(consumer, request, reply, expected_outputs=expected)["inserted"] == 1
    assert set(keys) <= set(consumer.inventory())
    with pytest.raises(ValueError, match="inventory changed"):
        consume_reply(consumer, request, reply, expected_outputs=expected)
    # Deliberately collide the short IDs across stores; the full inventory commitment catches it.
    class Fixture:
        def __init__(self, digest):
            self.key = digest
        def inventory(self):
            return [self.key]
    local, remote = Fixture("0"*64), Fixture("0"*16+"1"*48)
    req = pull_request(local)
    with pytest.raises(ValueError, match="full inventory mismatch"):
        consume_reply(local, req, pull_reply(remote, req), expected_outputs={})


def test_loopback_exchange_ignores_ambient_http_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    test_one_request_reply_over_loopback_and_full_hash_collision(tmp_path)

def test_six_substrate_bindings_and_denial_before_egress(tmp_path):
    engine = ChimeraFrontierEngine(repo_root=tmp_path)
    requests = []
    class LocalApp:
        frontier_dispatch = engine.dispatch
        def fetch(self, url):
            requests.append(url)
            return {"ok": True, "route": "application-test-double"}

    handlers = functor_os.substrate_bindings(LocalApp())
    order = ["transport", "kv_prefix", "tropical", "pearl", "landauer", "egress"]
    ops = {n: {"input": "request", "output": "request", "capability": n} for n in order}
    plan = functor_os.compile_adapter(ops, order, input_type="request")
    args = {
        "transport": dict(source=[1], target=[1], costs=[[0]]),
        "kv_prefix": dict(agent_id="test", blocks=[dict(layer=3, key="b", content="Y"),
                                                   dict(layer=0, key="a", content="X")]),
        "tropical": dict(service=dict(name="cpu", rate=1000, latency_s=.001),
                         candidate=dict(name="work", rate=10, burst=1)),
        "pearl": dict(records=[dict(x=x, z=z, y=x+z) for z in range(2) for x in range(2)]),
        "landauer": dict(operation="xor_scale", input_hex="aa", scope="test", return_result=True),
        "egress": dict(url="http://unused.invalid/"),
    }
    result = functor_os.run_adapter(plan, {"requests": args}, fallback=handlers)["results"]
    assert list(result) == order and result["landauer"]["output_hex"] == "f0"
    assert [v["key"] for v in result["kv_prefix"]["blocks"]] == ["a", "b"]
    args["tropical"]["candidate"]["rate"] = 2000
    with pytest.raises(ValueError):
        functor_os.run_adapter(plan, {"requests": args}, fallback=handlers)
    assert len(requests) == 1


