"""Wire, sandbox and trust regressions for GENESIS. No LAN peers or production homes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from chimera_tp.platform.genesis import Rejected, canonical, decode, digest, encode
from chimera_tp.platform.genesis.intent import contract, ranked
from chimera_tp.platform.genesis.kernel import make_server
from chimera_tp.platform.genesis.trust import Authority

EXTRA = all(find_spec(k) for k in ("nacl", "wasmtime", "psutil", "httptools"))
GUARD_UNCONFIGURED = sys.platform.startswith("linux") and os.environ.get("CHIMERA_TEST_PROVISIONED_GUARD") != "1"
ECHO = '(module (memory (export "memory") 1) (func (export "run") (param i32) (result i32) local.get 0))'
BUDGET = {"allow_battery": True, "max_cpu_pct": 100}
TENSOR = {"os": "windows", "arch": "amd64", "cpu_threads": 8, "cpu_score": 400,
          "gpu_tier": "none", "vram_gb": None, "disk_tier": "unknown", "power": "24x7",
          "net": "unknown", "tools": [], "free_ram_gb": 8, "cpu_pct": 10, "ram_pct": 50,
          "idle_s": None, "uptime_s": 1000, "sandbox": True}


def request(base, path, body=None, headers=None):
    req = Request(base + path, data=None if body is None else canonical(body),
                  headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urlopen(req, timeout=12) as res:
            return res.status, json.load(res)
    except HTTPError as exc:
        return exc.code, json.load(exc)


class Node:
    def __init__(self, stack, root, name="qa", mode="island"):
        self.server = make_server(root, name, mode=mode)
        self.s = self.server.genesis
        self.key = self.s.auth.id
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        self.closed = False
        stack.callback(self.close)

    def close(self):
        if not self.closed:
            self.closed = True
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()

    def pair(self, other, ring=1, **options):
        for a, b in ((self, other), (other, self)):
            code, _ = request(a.base, "/v1/genesis/enroll",
                              {"key": b.key, "url": b.base, "ring": ring, **options})
            if code != 200:
                raise AssertionError(code)

    def cell(self, project="personal", wat=ECHO):
        from wasmtime import wat2wasm
        code, body = request(self.base, "/v1/genesis/cells/sign",
                             {"project": project, "name": "sample", "wasm": encode(wat2wasm(wat))})
        if code != 200:
            raise AssertionError(body)
        return body["digest"]

    def blob(self, data, project="personal"):
        code, body = request(self.base, "/v1/genesis/cas/put", {"project": project, "data": encode(data)})
        if code != 200:
            raise AssertionError(body)
        return body["digest"]

    def wait_live(self, count, timeout=4):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            status = self.s.status()
            if sum(n["online"] for n in status["nodes"]) == count:
                return status
            time.sleep(0.04)
        raise AssertionError(self.s.status()["topology"])


def intent(cell, digests, project="personal", **overrides):
    return {"cell": cell, "needs": {}, "privacy": "local_only", "project": project,
            "io_cas": {"inputs": digests}, "disruption_budget": BUDGET,
            "verifier": {"blake2s": digests}, **overrides}


@unittest.skipUnless(EXTRA, "requires chimera-tp[genesis]")
class TestGenesis(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))

    def node(self, name="qa", mode="island"):
        return Node(self.stack, self.root / name, name, mode)

    def test_wire_matches_pynacl_for_existing_keys_and_rejects_changes(self):
        from nacl.public import Box
        from nacl.signing import SigningKey

        from chimera_tp.platform.genesis.sodium import Identity, verify

        alice_seed = bytes(range(32))
        alice = Identity(alice_seed)
        reference = SigningKey(alice_seed)
        bob = SigningKey(bytes(reversed(alice_seed)))
        peer = alice.box(bob.verify_key.encode())
        other = Box(bob.to_curve25519_private_key(), reference.verify_key.to_curve25519_public_key())
        self.assertEqual(alice.public, reference.verify_key.encode())
        for data in (b"", b"wire\x00message", bytes(range(256)) * 256):
            with self.subTest(size=len(data)):
                signature = alice.signature(data)
                self.assertEqual(signature, reference.sign(data).signature)
                verify(alice.public, data, signature)
                with self.assertRaises(ValueError):
                    verify(alice.public, data + b"!", signature)
                with self.assertRaises(ValueError):
                    verify(alice.public, data, signature[:-1])
                for packet in (peer.encrypt(data), bytes(other.encrypt(data))):
                    self.assertEqual(other.decrypt(packet), data)
                    self.assertEqual(peer.decrypt(packet), data)
                    modified = packet[:-1] + bytes([packet[-1] ^ 1])
                    with self.assertRaises(ValueError):
                        peer.decrypt(modified)
        for malformed in (b"", bytes(23), bytes(39)):
            with self.assertRaises(ValueError):
                peer.decrypt(malformed)
        with self.assertRaises(ValueError):
            alice.box(bytes(32))
        with self.assertRaises(ValueError):
            Identity(bytes(31))

    def test_island_wasm_empty_and_nonempty_digests_and_local_verifier(self):
        n = self.node()
        cell = n.cell()
        inputs = [n.blob(b""), n.blob(b"hello")]
        code, out = request(n.base, "/v1/intent/submit", intent(cell, inputs))
        self.assertEqual(code, 200, out)
        self.assertEqual([r["output"] for r in out["shards"]], inputs)
        self.assertTrue(all(r["verified"] and r["fuel_used"] > 0 for r in out["shards"]))
        proof = n.cell(wat='(module (memory (export "memory") 1) (func (export "run") (param i32) '
                           '(result i32) i32.const 0 i32.const 1 i32.store8 i32.const 1))')
        spec = intent(cell, inputs[:1], verifier={"cell": proof})
        # Five-field form carries all object references, including the program, inside io_cas.
        spec["io_cas"].update(cell=spec.pop("cell"), project=spec.pop("project"))
        self.assertEqual(len(spec), 5)
        self.assertTrue(request(n.base, "/v1/intent/submit", spec)[1]["ok"])
        self.assertEqual(request(n.base, "/v1/intent/submit", {**spec, "cell": proof})[0], 400)
        self.assertEqual(request(n.base, "/v1/intent/submit", {**spec, "project": "other"})[0], 400)
        bad = intent(cell, inputs[:1], verifier={"blake2s": [digest(b"different")]})
        self.assertEqual(request(n.base, "/v1/intent/submit", bad)[0], 422)

    def test_spooled_upload_preserves_scope_and_reports_corrupt_mirage_data(self):
        import zlib

        node = self.node()
        data = bytes(range(251)) * 320
        code, out = request(node.base, "/v1/genesis/cas/put", {"data": encode(data), "project": "large"})
        self.assertEqual((code, out["digest"]), (200, digest(data)))
        query = {"digest": out["digest"], "project": "large"}
        self.assertEqual(request(node.base, "/v1/genesis/cas/get", query), (200, {"data": encode(data)}))
        self.assertEqual(request(node.base, "/v1/genesis/cas/get", {**query, "project": "other"})[0], 404)
        for bad, status in [(encode(data)[:-1] + "!", 400), ("A" * 1_400_000, 413)]:
            self.assertEqual(request(node.base, "/v1/genesis/cas/put", {"data": bad})[0], status)
        engine = node.s.cells.mirage()
        packed = engine._cas_root() / out["digest"][:2] / (out["digest"] + ".z")
        for corruption in (zlib.compress(data)[:-1], zlib.compress(data) + b"suffix",
                           zlib.compress(bytes(1024**2 + 1))):
            packed.write_bytes(corruption)
            self.assertEqual(request(node.base, "/v1/genesis/cas/get", query)[0], 422)

    def test_tensor_is_available_while_the_identity_store_is_opening(self):
        for mode in ("island", "spore_only"):
            with self.assertRaisesRegex(Rejected, "require_loopback"):
                make_server(self.root, "private", ("0.0.0.0", 0), mode)
        release = threading.Event()
        def open_authority(root):
            if not release.wait(5):
                raise RuntimeError("authority_test_timeout")
            return Authority(root)
        with (
            patch("chimera_tp.platform.genesis.service.Authority", side_effect=open_authority),
            make_server(self.root, "first", background_init=True) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                self.assertEqual(request(base, "/v1/genesis/capability", headers={"Host": "remote.test"})[0], 403)
                code, device = request(base, "/v1/genesis/capability")
                self.assertEqual(code, 200)
                self.assertFalse(device["identity_ready"])
                self.assertGreater(device["tensor"]["cpu_score"], 0)
            finally:
                release.set()
                server.shutdown()
                thread.join()
            self.assertEqual(len(server.genesis.auth.id), 64)

    def test_reject_untrusted_cell_invalid_signature_import_and_fuel(self):
        a, b = self.node("a"), self.node("b")
        raw = b.s.cells.read("personal", b.cell())
        with self.assertRaisesRegex(Rejected, "untrusted"):
            a.s.cells.verify_cell("personal", raw)
        a.pair(b)
        changed = json.loads(raw)
        changed["body"]["name"] = "changed"
        with self.assertRaisesRegex(Rejected, "bad_signature"):
            a.s.cells.verify_cell("personal", canonical(changed))
        source = a.blob(b"")
        cases = [
            ('(module (import "host" "file" (func)) (memory (export "memory") 1) '
             '(func (export "run") (param i32) (result i32) i32.const 0))'),
            ('(module (memory (export "memory") 1) (func (export "run") (param i32) '
             '(result i32) (loop $spin br $spin) i32.const 0))'),
            '(module (memory (export "memory") 256) (func (export "run") (param i32) (result i32) i32.const 0))']
        for wat, reason in zip(cases, ("cell_imports_forbidden", "sandbox_rejected", "sandbox_rejected")):
            with self.subTest(wat=wat):
                code, res = request(a.base, "/v1/intent/submit", intent(a.cell(wat=wat), [source]))
                self.assertEqual(code, 422, res)
                self.assertEqual(res["shards"][0]["attempts"][0]["error"], reason)

    def test_project_boundary_and_durable_replay_denial(self):
        a = self.node("s", "federated")
        b = self.node("t", "federated")
        a.pair(b, ring=2, project="blue", fuel=1500000, memory_mib=4)
        grant = b.s.auth.grant(b.s.auth.pin(a.key))
        dg = b.blob(b"private")
        for scope, token in [("personal", grant), ("red", grant), ("blue", None)]:
            with self.assertRaises(Rejected):
                a.s.transport.call(b.key, "get", {"project": scope, "grant": token, "digest": dg})
        with self.assertRaisesRegex(Rejected, "scoped_object_missing"):
            a.s.transport.call(b.key, "get", {"project": "blue", "grant": grant, "digest": dg})
        data = b"project-only"
        params = {"data": encode(data), "digest": digest(data), "project": "blue", "grant": grant}
        wire, nonce = a.s.auth.seal(b.key, "put", params)
        self.assertNotIn("project-only", str(wire))
        answer = b.s.peer(wire)
        _, msg = a.s.auth.unseal(answer, expected_peer=b.key, reply_to=nonce)
        self.assertEqual(msg["body"]["digest"], digest(data))
        with self.assertRaisesRegex(Rejected, "replayed_or_unsolicited"):
            a.s.auth.unseal(answer, expected_peer=b.key, reply_to=nonce)
        with self.assertRaisesRegex(Rejected, "replayed"):
            b.s.peer(wire)
        path = b.s.mesh.chimera_dir / "genesis"
        b.close()
        restarted = Authority(path)
        try:
            with self.assertRaisesRegex(Rejected, "replayed"):
                restarted.unseal(wire)
        finally:
            restarted.close()

    @unittest.skipIf(GUARD_UNCONFIGURED, "set CHIMERA_TEST_PROVISIONED_GUARD=1 on a provisioned Linux receiver")
    def test_ring2_transfer_scoped_execution_and_cache(self):
        a, b = self.node("sender", "federated"), self.node("receiver", "federated")
        a.pair(b, ring=2, project="drawing")
        for n, tools in ((a, []), (b, ["autocad"])):
            n.s.probe.sample = lambda tools=tools: {**TENSOR, "tools": tools}
        a.wait_live(2)
        spec = intent(a.cell("drawing"), [a.blob(b"project payload", "drawing")],
                      "drawing", privacy="zk_sandbox", needs=["tools:autocad", "cpu>=8T"])
        for visit in range(2):
            with patch.object(a.s.transport, "call", wraps=a.s.transport.call) as spy:
                code, res = request(a.base, "/v1/intent/submit", spec)
                self.assertEqual(code, 200, res)
                self.assertEqual(res["shards"][0]["node"], b.key)
                sends = [c for c in spy.call_args_list if c.args[1] == "put"]
                self.assertEqual(len(sends), 2 if visit == 0 else 0)
        for changes in [{"privacy": "local_only"}, {"privacy": "personal_mesh"},
                        {"disruption_budget": {**BUDGET, "memory_mib": 16}}]:
            self.assertEqual(request(a.base, "/v1/intent/submit", {**spec, **changes})[0], 409)

    def test_live_lease_promotes_standby_after_primary_loss(self):
        a, b, c = [self.node(name, "federated") for name in ("a", "b", "c")]
        for n, up in [(a, 60), (b, 1200), (c, 600)]:
            n.s.probe.sample = lambda up=up: {**TENSOR, "uptime_s": up}
        a.pair(b)
        a.pair(c)
        b.pair(c)
        topology = a.wait_live(3)["topology"]
        self.assertEqual((topology["primary"], topology["standby"]), (b.key, c.key))
        # Only the signed hop via b can deliver this CAS read. The relay receives opaque ciphertext.
        from chimera_tp.platform.genesis import peers
        original = peers.exchange
        stored = c.blob(b"private relay payload")
        def cut_direct(url, **opts):
            if url == c.base + "/v1/genesis/peer" and not getattr(route, "relay", False):
                raise Rejected("peer_unavailable", 503)
            return original(url, **opts)
        route = threading.local()
        forward = b.s.transport.forward
        def observe_forward(pin, body):
            self.assertNotIn("private relay payload", str(body))
            route.relay = True
            try:
                return forward(pin, body)
            finally:
                route.relay = False
        b.wait_live(3)
        with patch.object(peers, "exchange", side_effect=cut_direct), patch.object(b.s.transport, "forward", side_effect=observe_forward):
            obj = a.s.transport.call(c.key, "get", {"project": "personal", "grant": None, "digest": stored})
            self.assertEqual(decode(obj["data"], 1024), b"private relay payload")
        start = time.monotonic()
        b.close()
        topology = a.wait_live(2, 3)["topology"]
        self.assertEqual(topology["primary"], c.key)
        self.assertLess(time.monotonic() - start, 3)

    @unittest.skipIf(GUARD_UNCONFIGURED, "set CHIMERA_TEST_PROVISIONED_GUARD=1 on a provisioned Linux receiver")
    def test_five_way_partition_and_node_loss_during_submission(self):
        nodes = [self.node(str(i), "federated") for i in range(5)]
        sender = nodes[0]
        for i, n in enumerate(nodes):
            n.s.probe.sample = lambda i=i: {**TENSOR, "cpu_pct": 10 + i}
            if n is not sender:
                sender.pair(n)
        sender.wait_live(5)
        cell = sender.cell()
        sources = [sender.blob(bytes([i + 1])) for i in range(5)]
        spec = intent(cell, sources, privacy="personal_mesh")
        code, out = request(sender.base, "/v1/intent/submit", spec)
        self.assertEqual(code, 200, out)
        self.assertEqual(len({r["node"] for r in out["shards"]}), 5)
        verifier = sender.cell(wat='(module (memory (export "memory") 1) '
                                   '(func (export "run") (param i32) (result i32) '
                                   'i32.const 0 i32.const 1 i32.store8 i32.const 1))')
        code, checked = request(sender.base, "/v1/intent/submit", {**spec, "verifier": {"cell": verifier}})
        self.assertEqual(code, 200, checked)
        self.assertTrue(all(r["verified"] and not r["attempts"] for r in checked["shards"]), checked)
        # Fail one transport after bidding, before the shard returns. All outputs are still verified locally.
        call = sender.s.transport.call
        failed = threading.Event()
        def lose_one(key, action, payload, *args, **kwargs):
            if key == nodes[1].key and action == "run":
                failed.set()
                raise Rejected("peer_unavailable", 503)
            return call(key, action, payload, *args, **kwargs)
        with patch.object(sender.s.transport, "call", side_effect=lose_one):
            code, out = request(sender.base, "/v1/intent/submit", spec)
        self.assertTrue(failed.is_set())
        self.assertEqual(code, 200, out)
        self.assertEqual([r["output"] for r in out["shards"]], sources)
        self.assertTrue(any(r["attempts"] for r in out["shards"]))

    def test_router_100_nodes_and_unknowns(self):
        base = intent("a" * 64, ["b" * 64], privacy="personal_mesh", needs=["vram>=12GB"])
        rows = [{"id": f"{i:064x}", "local": i == 0, "ring": 1, "online": i != 99, "rtt_ms": i,
                 "tensor": {**TENSOR, "vram_gb": 12 if i % 2 else None}} for i in range(100)]
        spec = contract(base)
        start = time.perf_counter_ns()
        order, frontier = ranked(spec, rows)
        self.assertLess((time.perf_counter_ns() - start) / 1e6, 5)
        self.assertEqual(len(order), 49)
        self.assertEqual(frontier, 1)
        with self.assertRaises(Rejected):
            contract({**base, "needs": {"new_field_typo": 1}})
        with self.assertRaises(Rejected):
            contract({**base, "disruption_budget": {"max_cpu_pct": float("nan")}})

    def test_origin_mode_and_untrusted_incoming_authority(self):
        a, b = self.node("a"), self.node("b", "federated")
        a.pair(b)
        with self.assertRaisesRegex(Rejected, "federation_off"):
            a.s.transport.call(b.key, "heartbeat", {})
        wire, _ = b.s.auth.seal(a.key, "heartbeat", {})
        self.assertEqual(request(a.base, "/v1/genesis/peer", wire)[0], 403)
        for hdr in [{"Host": "remote.invalid"}, {"Origin": "https://untrusted.invalid"},
                    {"Host": "app.chimera.local"}]:
            self.assertEqual(request(a.base, "/v1/genesis/status", headers=hdr)[0], 403)
        self.assertEqual(request(a.base, "/v1/genesis/cas/put", {}, {"Content-Type": "text/plain"})[0], 415)
        a.s.auth.revoke(b.key)
        with self.assertRaisesRegex(Rejected, "untrusted"):
            a.s.auth.pin(b.key)


class TestGenesisHttpAdmit(unittest.TestCase):
    def test_trusted_operator_host_requires_loopback_client_and_same_origin(self):
        from chimera_tp.platform.genesis.http import admit

        with patch.dict(os.environ, {"CHIMERA_OPERATOR_HOSTS": "svhome.tail0e4032.ts.net"}, clear=False):
            # Tailscale Serve loopback reverse proxy with matching Origin is allowed.
            admit("GET", "/v1/genesis/status",
                  {"Host": "svhome.tail0e4032.ts.net:9781", "Origin": "https://svhome.tail0e4032.ts.net:9781"},
                  "127.0.0.1", "federated")
            # Non-loopback client IP is still strictly denied.
            with self.assertRaisesRegex(Rejected, "local_operator_required"):
                admit("GET", "/v1/genesis/status", {"Host": "svhome.tail0e4032.ts.net:9781"},
                      "100.72.186.41", "federated")
            # Cross-origin and untrusted/virtual hosts remain denied.
            with self.assertRaisesRegex(Rejected, "cross_origin_denied"):
                admit("GET", "/v1/genesis/status",
                      {"Host": "svhome.tail0e4032.ts.net:9781", "Origin": "https://evil.invalid"},
                      "127.0.0.1", "federated")
            with self.assertRaisesRegex(Rejected, "local_operator_required"):
                admit("GET", "/v1/genesis/status", {"Host": "remote.invalid"}, "127.0.0.1", "federated")
            with self.assertRaisesRegex(Rejected, "virtual_host_denied"):
                admit("GET", "/v1/genesis/status", {"Host": "app.chimera.local"}, "127.0.0.1", "federated")

