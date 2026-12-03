"""Friction pipeline, real replay, mode separation and delta distribution regressions."""

import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_genesis_protocol import EXTRA, Node, intent, request

from chimera_tp.platform.genesis import Rejected, canonical, digest
from chimera_tp.platform.genesis.discovery import LocalLink
from chimera_tp.platform.genesis.evolution import Evolution, replay
from chimera_tp.platform.genesis.trust import Authority


@unittest.skipUnless(EXTRA, "requires chimera-tp[genesis]")
class TestEvolution(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))

    def node(self, name, mode):
        return Node(self.stack, self.root / name, name, mode)

    def seed_replay(self, node):
        value = b"repeated payload" * 100
        dg = node.blob(value)
        for _ in range(16):
            self.assertEqual(node.s.cells.read("personal", dg), value)
        proposal = node.s.trial(manual=True)
        self.assertGreaterEqual(proposal["gain"], 0.15)
        self.assertGreater(proposal["baseline_us"], proposal["candidate_us"])
        return proposal, dg

    def test_five_signals_private_history_and_remote_repeat(self):
        a, b = self.node("a", "federated"), self.node("b", "federated")
        a.pair(b)
        private = "/home/user/private.txt"
        for _ in range(3):
            a.s.evolution.observe(private, ms=750, ram_pct=93, misses=9, error="same stack")
        b.s.evolution.observe("other-entry", error="same stack")
        a.s.transport.heartbeat(a.s.auth.pin(b.key))
        b.s.transport.heartbeat(b.s.auth.pin(a.key))
        a.s.transport.heartbeat(a.s.auth.pin(b.key))
        state = a.s.status()["evolution"]
        self.assertTrue(all(n > 0 for n in state["signals"].values()))
        self.assertGreater(state["mesh_signals"]["recurring_error"], state["signals"]["recurring_error"])
        summary = canonical(a.s.beacon(a.s.auth.pin(b.key)))
        for secret in (private, "same stack"):
            self.assertNotIn(secret.encode(), summary)
            self.assertNotIn(secret, repr(a.s.evolution.history))

    def test_real_replay_live_accept_then_export_pull_once(self):
        a, b = self.node("owner", "federated"), self.node("island", "spore_only")
        # Exercise manual pull deterministically, independent of the wall-clock scheduler.
        b.s.last_pull = time.monotonic()
        b.s.auth.enroll(a.key, a.base, 3)
        proposal, dg = self.seed_replay(a)
        with patch.object(a.s.evolution, "clock", return_value=5000) as clock:
            a.s.evolution.decide(proposal["id"], True)
            for _ in range(24):
                a.s.cells.read("personal", dg)
            clock.return_value += 60
            self.assertEqual(a.s.evolution.snapshot()["proposals"][-1]["state"], "active")
        cell = a.cell("commons")
        a.s.commons.list_cell(cell)
        invalid_wat = '(module (import "host" "tool" (func)) (memory (export "memory") 1))'
        invalid_cell = a.cell("commons", invalid_wat)
        payload = a.blob(b"public", "commons")
        code, _ = request(a.base, "/v1/intent/submit", intent(invalid_cell, [payload], project="commons"))
        self.assertEqual(code, 422)
        a.s.commons.list_cell(invalid_cell)
        delta = a.s.commons.export()
        self.assertEqual(delta["body"]["antibodies"], {invalid_cell: "cell_imports_forbidden"})
        self.assertEqual(set(delta["body"]), {"revision", "cells", "policy", "antibodies"})
        self.assertNotIn(dg, repr(delta))
        policy = delta["body"]["policy"]
        self.assertEqual(set(policy), {"entries", "baseline_entries", "proof"})
        self.assertEqual(a.s.commons.export(), delta)
        from chimera_tp.platform.genesis.spore_proof import run_proof
        proof = policy["proof"]
        args = (a.key, policy["entries"], policy["baseline_entries"])
        with self.assertRaisesRegex(Rejected, "invalid_spore_gain_proof"):
            run_proof("verify", b.key, *args[1:], proof)
        with self.assertRaisesRegex(Rejected, "invalid_spore_gain_proof"):
            run_proof("verify", *args, {**proof, "ranges": list(reversed(proof["ranges"]))})
        with self.assertRaisesRegex(Rejected, "invalid_spore_gain_proof"):
            run_proof("prove", *args, [100, 86])
        boundary = run_proof("prove", *args, [100, 85])
        self.assertTrue(run_proof("verify", *args, boundary))
        first = b.s.commons.pull(a.key)
        self.assertEqual(first["cells"], 2)
        self.assertEqual(first["proposal"]["state"], "proposed")
        self.assertEqual(first["proposal"]["source"], "verified_spore")
        self.assertNotIn("baseline_us", first["proposal"])
        self.assertEqual(b.s.evolution.cache.entries, 0)
        self.assertTrue(b.s.commons.pull(a.key)["idempotent"])
        src = b.blob(b"portable", "commons")
        spec = intent(cell, [src], project="commons")
        self.assertEqual(request(b.base, "/v1/intent/submit", spec)[0], 200)
        invalid = {**delta, "body": {**delta["body"], "revision": delta["body"]["revision"] + 1}}
        with self.assertRaisesRegex(Rejected, "bad_signature"):
            b.s.commons.ingest(invalid)
        with self.assertRaisesRegex(Rejected, "stale"):
            b.s.commons.ingest(a.s.auth.sign("spore", {**delta["body"], "cells": {}}))
        b.s.mesh.set_mode("island")
        with self.assertRaisesRegex(Rejected, "requires_spore_only"):
            b.s.commons.pull(a.key)

    def test_cancel_insufficient_live_data_and_restart_rollback(self):
        a = self.node("qa", "island")
        p, _ = self.seed_replay(a)
        self.assertEqual(a.s.evolution.decide(p["id"], False)["state"], "cancelled")
        p = a.s.trial(manual=True)
        with patch.object(a.s.evolution, "clock", return_value=100) as clock:
            a.s.evolution.decide(p["id"], True)
            clock.return_value += 59
            with patch("chimera_tp.platform.genesis.evolution.time.time", return_value=10**10):
                self.assertIsNotNone(a.s.evolution.snapshot()["canary"])
            clock.return_value += 1
            snap = a.s.evolution.snapshot()
            self.assertEqual(snap["proposals"][-1]["state"], "rolled_back")
            self.assertEqual(snap["cache_entries"], 0)
        p = a.s.trial(manual=True)
        a.s.evolution.decide(p["id"], True)
        state_dir = a.s.mesh.chimera_dir / "genesis"
        a.close()
        auth = Authority(state_dir)
        try:
            snap = Evolution(auth).snapshot()
            self.assertEqual(snap["cache_entries"], 0)
            self.assertEqual(snap["proposals"][-1]["reason"], "process_restarted")
        finally:
            auth.close()

    def test_background_spore_pull_and_night_replay(self):
        a, b = self.node("night", "federated"), self.node("subscriber", "spore_only")
        cell = a.cell("commons")
        a.s.commons.list_cell(cell)
        b.s.auth.enroll(a.key, a.base, 3)
        b.s.last_pull = float("-inf")
        until = time.monotonic() + 4
        while not b.s.auth.owns("commons", cell) and time.monotonic() < until:
            time.sleep(0.04)
        self.assertTrue(b.s.auth.owns("commons", cell))
        dg = a.blob(b"workload" * 160)
        for _ in range(18):
            a.s.cells.read("personal", dg)
        with patch.object(a.s, "night", return_value=True), patch.object(a.s, "idle", return_value=True):
            a.s.last_trial = float("-inf")
            until = time.monotonic() + 4
            while not a.s.evolution.snapshot()["proposals"] and time.monotonic() < until:
                time.sleep(0.04)
        self.assertEqual(a.s.evolution.snapshot()["proposals"][-1]["state"], "proposed")

    def test_personal_delta_uses_pinned_encrypted_transport(self):
        a, b = self.node("source", "federated"), self.node("member", "federated")
        dg = a.cell("commons")
        a.s.commons.list_cell(dg)
        a.pair(b)
        b.wait_live(2)
        b.s.last_pull = float("-inf")
        end = time.monotonic() + 8
        while not b.s.auth.owns("commons", dg) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(b.s.auth.owns("commons", dg))
        self.assertTrue(b.s.commons.sync_personal(a.key)["idempotent"])
        b.s.mesh.set_mode("island")
        with self.assertRaisesRegex(Rejected, "personal_spore_required"):
            b.s.commons.sync_personal(a.key)

    def test_no_promotions_for_unique_access_or_insufficient_gain(self):
        events = [{"key": digest(bytes([n])), "size": 40} for n in range(6)]
        with self.assertRaisesRegex(Rejected, "no_reuse"):
            replay(events)
        a = self.node("qa", "island")
        report = {"entries": 8, "baseline_entries": 0, "baseline_us": 10, "candidate_us": 9.8,
                  "gain": 0.99, "samples": 40}
        result = a.s.evolution.offer(report)
        self.assertFalse(result["qualified"])
        self.assertFalse(a.s.evolution.snapshot()["proposals"])

    def test_signed_local_discovery_never_enrolls_an_unknown_key(self):
        a, b = self.node("a", "federated"), self.node("b", "federated")
        # Drive the real datagram parser with a recorded-format packet, without LAN traffic.
        with patch.object(LocalLink, "_loop"):
            link = LocalLink(a.s, lambda: 9780)
        self.addCleanup(link.close)
        msg = b.s.auth.sign("link-beacon", {"ts": int(time.time()), "port": 9780})
        link.receive(canonical(msg), "127.0.0.1")
        self.assertEqual(link.candidates(), [{"key": b.key, "url": "http://127.0.0.1:9780"}])
        self.assertFalse(a.s.auth.peers())
        a.pair(b)
        self.assertFalse(link.candidates())
        self.assertEqual(link.route(a.s.auth.pin(b.key)), "http://127.0.0.1:9780")
        with self.assertRaisesRegex(Rejected, "bad_signature"):
            link.receive(canonical({**msg, "body": {**msg["body"], "port": 9781}}), "127.0.0.1")
        a.s.mesh.set_mode("island")
        self.assertEqual(link.candidates(), [])
