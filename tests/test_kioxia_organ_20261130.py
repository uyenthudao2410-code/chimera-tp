"""Tests for CHIMERA KIOXIA-64G PHYSICAL ORGAN (6 biological organs, 0% local LLM, Law 2 & Law 6)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS, StreamableMcpServer
from chimera_tp.platform.kioxia_organ import (
    DarwinGeneBank,
    HoloShardAndSporeEngine,
    KioxiaPhysicalOrgan,
    KnowledgeCartridgeRack,
    MerkleBlackBoxRecorder,
    NeocortexMmapSlabStore,
    SovereignPresenceSensor,
    _scrub_text,
)


class KioxiaPhysicalOrganTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.organ_root = self.base / "mnt-chimera-organ"
        self.organ_root.mkdir(parents=True, exist_ok=True)
        self.ssd_share = self.base / "ssd_share.key"
        self.ssd_shards = self.base / "ssd_holo_shards"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_sovereign_split_key_and_deadman_zeroize(self) -> None:
        sov = SovereignPresenceSensor(
            organ_root=self.organ_root,
            ssd_share_path=self.ssd_share,
            require_usb_block=False,
        )
        self.assertEqual(sov.status()["state"], "HIBERNATION_LOCKED")
        self.assertIsNone(sov.derive_subkey("vault"))

        init = sov.initialize_split_key()
        self.assertTrue(init["ok"])
        self.assertTrue(init["created_shares"])
        self.assertEqual(init["state"], "SOVEREIGN_AWAKE")
        self.assertTrue(self.ssd_share.exists())
        self.assertTrue(sov.usb_share_path.exists())

        sub1 = sov.derive_subkey("vault")
        self.assertIsNotNone(sub1)
        self.assertEqual(len(sub1 or b""), 32)

        # Dead-Man Switch: lock must zeroize RAM key immediately
        locked = sov.lock_deadman(reason="udev_unplug_test")
        self.assertTrue(locked["ok"])
        self.assertEqual(locked["state"], "HIBERNATION_LOCKED")
        self.assertIsNone(sov.derive_subkey("vault"))
        self.assertIsNone(sov._master_key)

        # Re-plugging USB unlocks same deterministic master key fingerprint
        unlocked = sov.unlock(reason="udev_replug_test")
        self.assertTrue(unlocked["ok"])
        self.assertEqual(unlocked["state"], "SOVEREIGN_AWAKE")
        self.assertEqual(unlocked["key_fingerprint"], init["key_fingerprint"])
        self.assertEqual(sov.derive_subkey("vault"), sub1)

    def test_02_neocortex_mmap_vsa_slabs_and_dedup(self) -> None:
        neo = NeocortexMmapSlabStore(self.organ_root / "neocortex")
        items = [
            {
                "item_id": "ep_001",
                "domain": "tquota",
                "text": "Gemini 4 Neon monitor lane 429 burst isolation sticky account pinning",
                "reward": 1.0,
            },
            {
                "item_id": "ep_002",
                "domain": "autocad",
                "text": "TCVN 3890 PCCC sprinkler hydraulic calculation DWG layer check",
                "reward": 0.9,
            },
            {
                "item_id": "ep_003",
                "domain": "chimera",
                "text": "Kanerva 10000 bit VSA hyperdimensional memory AVX2 popcnt mmap slab",
                "reward": 1.0,
            },
        ]
        w1 = neo.write_slab(items, slab_tag="nrem")
        self.assertTrue(w1["ok"])
        self.assertEqual(w1["written"], 3)
        self.assertEqual(w1["total_engrams"], 3)

        # Deduplication: re-writing exact same items skips all 3 (saves NAND writes!)
        w2 = neo.write_slab(items, slab_tag="nrem")
        self.assertTrue(w2["ok"])
        self.assertEqual(w2["written"], 0)
        self.assertEqual(w2["skipped_unchanged"], 3)

        # Recall via mmap C11 AVX2 batch Hamming
        rec = neo.recall("Gemini 4 Neon monitor lane 429 sticky account", top_k=3)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["scanned"], 3)
        self.assertGreaterEqual(len(rec["hits"]), 1)
        self.assertEqual(rec["hits"][0]["item_id"], "ep_001")

        # Domain-filtered recall
        rec_dom = neo.recall("sprinkler hydraulic PCCC TCVN", top_k=2, domain="autocad")
        self.assertTrue(rec_dom["ok"])
        self.assertEqual(rec_dom["hits"][0]["item_id"], "ep_002")

    def test_03_knowledge_cartridge_hybrid_fts5_and_vsa(self) -> None:
        src = self.base / "sample_repo"
        src.mkdir()
        (src / "pccc_rule.md").write_text(
            "# TCVN 3890:2023 PCCC Fire Protection\n"
            "Sprinkler hydraulic pressure minimum 0.05 MPa at remote nozzle.\n"
            "Pump room standby generator switchover under 15 seconds.\n",
            encoding="utf-8",
        )
        (src / "monitor_lane.js").write_text(
            "function selectMonitorLaneAccount(pool, options) {\n"
            "  // Isolate background probe traffic from interactive user turns\n"
            "  return pool.find(acc => acc.remainingFraction > 0.25);\n"
            "}\n",
            encoding="utf-8",
        )

        rack = KnowledgeCartridgeRack(self.organ_root / "cartridges")
        built = rack.build_cartridge("core_specs", [src], build_squashfs=False)
        self.assertTrue(built["ok"])
        self.assertEqual(built["files_indexed"], 2)
        self.assertGreaterEqual(built["chunk_count"], 2)

        q1 = rack.query("TCVN 3890 sprinkler hydraulic pressure", cartridge="core_specs")
        self.assertTrue(q1["ok"])
        self.assertGreaterEqual(len(q1["hits"]), 1)
        self.assertIn("pccc_rule.md", q1["hits"][0]["item_id"])

        q2 = rack.query("selectMonitorLaneAccount background probe", cartridge="core_specs")
        self.assertTrue(q2["ok"])
        self.assertGreaterEqual(len(q2["hits"]), 1)
        self.assertIn("monitor_lane.js", q2["hits"][0]["item_id"])

    def test_04_darwin_gene_bank_and_negative_vsa_repeller(self) -> None:
        gb = DarwinGeneBank(self.organ_root / "gene-bank")
        r1 = gb.record_fossil(
            genome_id="gen_good_01",
            genome={"monitorLaneEnabled": True, "effortMutationAllowed": False, "poolMode": True},
            fitness=0.97,
            outcome="promoted",
            summary="Stable zero-429 pool mode with monitor lane isolation",
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["repeller_written"], 0)

        r2 = gb.record_fossil(
            genome_id="gen_bad_02",
            genome={"effortMutationAllowed": True, "downgradeEffortToLow": True, "pinnedExhausted": True},
            fitness=0.12,
            outcome="regression",
            summary="Catastrophic regression: downgraded xhigh effort and pinned exhausted account",
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["repeller_written"], 1)

        best = gb.best_ancestor()
        self.assertTrue(best["ok"])
        self.assertEqual(best["best"]["genome_id"], "gen_good_01")
        self.assertEqual(best["total_fossils"], 2)

        rep = gb.check_repeller(
            "Catastrophic regression: downgraded xhigh effort and pinned exhausted account",
            threshold=0.58,
        )
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["repelled"])
        self.assertGreaterEqual(rep["top_similarity"], 0.70)

    def test_05_merkle_blackbox_verify_and_tamper_detection(self) -> None:
        bb = MerkleBlackBoxRecorder(self.organ_root / "blackbox")
        b1 = bb.append_block(
            [{"kind": "deploy", "node": "win1", "msg": "Synced monitor lane"}, {"kind": "verify", "ok": True}],
            node="win1",
        )
        b2 = bb.append_block(
            [{"kind": "consolidate", "node": "svhome", "engrams": 42}],
            node="svhome",
        )
        self.assertTrue(b1["ok"])
        self.assertTrue(b2["ok"])
        self.assertEqual(b2["prev_hash"], b1["block_hash"])

        v1 = bb.verify_chain()
        self.assertTrue(v1["ok"])
        self.assertTrue(v1["verified"])
        self.assertEqual(v1["blocks"], 2)
        self.assertEqual(v1["total_events"], 3)

        # Tamper 1 byte in block 1 payload -> Merkle verification MUST catch it
        blk1_path = self.organ_root / "blackbox" / b1["file"]
        raw = bytearray(blk1_path.read_bytes())
        raw[0] ^= 0xFF
        blk1_path.write_bytes(bytes(raw))

        v2 = bb.verify_chain()
        self.assertFalse(v2["ok"])
        self.assertFalse(v2["verified"])
        self.assertIn(1, v2["tampered_blocks"])

    def test_06_holo_gf256_k2_n3_shard3_and_portable_spore(self) -> None:
        cfg_a = self.base / "chimera-hyper-daemon.service"
        cfg_b = self.base / "provider-policy.json"
        cfg_a.write_text("[Unit]\nDescription=CHIMERA Daemon\n", encoding="utf-8")
        cfg_b.write_text(json.dumps({"gatewayMode": "pool", "monitorLane": True}), encoding="utf-8")

        holo = HoloShardAndSporeEngine(
            holo_root=self.organ_root / "holo-shard3",
            spore_root=self.organ_root / "spore-kit",
            ssd_shard_root=self.ssd_shards,
        )
        snap = holo.create_gf256_snapshot("svhome_infra", [cfg_a, cfg_b])
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["verified_k2_n3"])
        self.assertEqual(snap["file_count"], 2)
        self.assertTrue((self.organ_root / "holo-shard3" / f"{snap['snap_id']}.shard3.bin").exists())

        ver = holo.verify_gf256_snapshot(snap["snap_id"])
        self.assertTrue(ver["ok"])
        self.assertTrue(ver["verified"])

        # Export Portable Living Spore
        spore = holo.export_portable_spore(
            chimera_repo=self.base / "no_git_repo",
            neocortex_dir=self.organ_root / "neocortex",
            gene_bank_dir=self.organ_root / "gene-bank",
        )
        self.assertTrue(spore["ok"])
        self.assertTrue((self.organ_root / "spore-kit" / "germinate.py").exists())
        self.assertTrue((self.organ_root / "spore-kit" / "spore_manifest.json").exists())

    def test_07_pii_ip_scrub_and_law6_exact_six_mcp_tools(self) -> None:
        dirty = "user=alice@example.com api_key=sk-1234567890abcdefghijklmnop ip=192.168.1.42 ts=100.88.12.5 loop=127.0.0.1"
        clean = _scrub_text(dirty)
        self.assertNotIn("alice@example.com", clean)
        self.assertNotIn("sk-1234567890", clean)
        self.assertNotIn("192.168.1.42", clean)
        self.assertNotIn("100.88.12.5", clean)
        self.assertIn("127.0.0.1", clean)

        # Law 6: CHIMERA Omega-Spine MUST expose exact 6 MCP tools!
        mcp = StreamableMcpServer()
        st = mcp.status()
        self.assertEqual(st["tools_count"], 6)
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        hive = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_hive_cortex")
        actions = hive["inputSchema"]["properties"]["action"]["enum"]
        self.assertIn("organ_status", actions)
        self.assertIn("organ_recall", actions)
        self.assertIn("organ_cartridge_query", actions)

    def test_08_unified_organ_dispatch_roundtrip(self) -> None:
        org = KioxiaPhysicalOrgan(
            organ_root=self.organ_root,
            ssd_share_path=self.ssd_share,
            require_usb_block=False,
        )
        org.ensure_layout()
        st = org.dispatch("status")
        self.assertTrue(st["ok"])
        self.assertTrue(st["zero_local_llm"])
        self.assertEqual(st["engine"], "chimera-kioxia-64g-organ-v2-trinity")

    def test_09_hardware_release_seal_and_readonly_freeze(self) -> None:
        org = KioxiaPhysicalOrgan(
            organ_root=self.organ_root,
            ssd_share_path=self.ssd_share,
            require_usb_block=False,
            remote_proxy_enabled=False,
        )
        org.ensure_layout()
        org.dispatch("sovereign_init")

        sample_hashes = {
            "chimera_tp/platform/kioxia_organ.py": "a" * 64,
            "tquota/src/gemini-prism.js": "b" * 64,
        }
        signed = org.dispatch("seal_sign", label="trinity_test", file_hashes=sample_hashes)
        self.assertTrue(signed["ok"])
        seal = signed["seal"]
        self.assertEqual(seal["alg"], "HMAC-BLAKE2s-256")
        self.assertEqual(seal["file_count"], 2)

        # Valid verification
        v_ok = org.dispatch("seal_verify", seal=seal)
        self.assertTrue(v_ok["ok"])
        self.assertTrue(v_ok["verified"])

        # Tamper file hash -> rejected
        bad_manifest = dict(seal)
        bad_manifest["file_hashes"] = {**sample_hashes, "tquota/src/gemini-prism.js": "c" * 64}
        v_bad_m = org.dispatch("seal_verify", seal=bad_manifest)
        self.assertFalse(v_bad_m["verified"])
        self.assertEqual(v_bad_m["reason"], "manifest_hash_mismatch")

        # Tamper signature -> rejected
        bad_sig = dict(seal)
        bad_sig["signature"] = ("0" if seal["signature"][0] != "0" else "1") + seal["signature"][1:]
        v_bad_s = org.dispatch("seal_verify", seal=bad_sig)
        self.assertFalse(v_bad_s["verified"])
        self.assertEqual(v_bad_s["reason"], "hmac_signature_mismatch")

        # Dead-Man Switch lock -> Sovereign Read-Only Vault Freeze (HTTP 423)
        org.dispatch("sovereign_lock", reason="usb_unplug_freeze_test")
        self.assertTrue(org.sovereign.is_readonly_frozen())
        frozen_sign = org.dispatch("seal_sign", label="blocked", file_hashes=sample_hashes)
        self.assertFalse(frozen_sign["ok"])
        self.assertEqual(frozen_sign["status"], 423)
        self.assertEqual(frozen_sign["error"], "sovereign_readonly_freeze")
        frozen_cons = org.dispatch("consolidate")
        self.assertFalse(frozen_cons["ok"])
        self.assertEqual(frozen_cons["status"], 423)

        # Unlock restores authority
        org.dispatch("sovereign_unlock", reason="usb_replug")
        self.assertFalse(org.sovereign.is_readonly_frozen())
        self.assertTrue(org.dispatch("seal_verify", seal=seal)["verified"])

    def test_10_pain_reflex_constitutional_veto_and_atomic_patch_gate(self) -> None:
        org = KioxiaPhysicalOrgan(
            organ_root=self.organ_root,
            ssd_share_path=self.ssd_share,
            require_usb_block=False,
            remote_proxy_enabled=False,
        )
        org.ensure_layout()
        org.dispatch(
            "gene_record",
            genome_id="rep_bad_pool",
            genome={"pinnedExhausted": True},
            fitness=0.05,
            outcome="regression",
            summary="Kept Antigravity Desktop pinned to 100 percent exhausted account causing 429 burst",
        )

        # Constitutional veto on effort downgrade
        p1 = org.dispatch("pain_check", candidate='{"effortMutationAllowed": true}', rel_paths=["src/policy.json"])
        self.assertTrue(p1["veto"])
        self.assertEqual(p1["severity"], "constitutional_veto")

        # Constitutional veto on GEMINI.md edit
        p2 = org.dispatch("pain_check", candidate="hello world", rel_paths=["GEMINI.md"])
        self.assertTrue(p2["veto"])

        # Advisory on Start-Process daemon
        p3 = org.dispatch("pain_check", candidate="Start-Process python -ArgumentList '-m chimera_tp daemon'", rel_paths=["scripts/run.ps1"])
        self.assertTrue(p3["triggered"])
        self.assertFalse(p3["veto"])
        self.assertEqual(p3["severity"], "advisory")

        # Skipped on test files to prevent self-false-positives
        p4 = org.dispatch("pain_check", candidate='{"effortMutationAllowed": true}', rel_paths=["tests/test_sample.py"])
        self.assertFalse(p4["veto"])
        self.assertEqual(p4["skipped_reason"], "test_or_self_definition")

        # Semantic VSA repeller catches recorded failure pattern
        p5 = org.dispatch(
            "pain_check",
            candidate="Kept Antigravity Desktop pinned to 100 percent exhausted account causing 429 burst",
            rel_paths=["src/router.js"],
            threshold=0.58,
        )
        self.assertTrue(p5["triggered"])
        self.assertGreaterEqual(len(p5["repeller_hits"]), 1)

        # End-to-end StreamableMcpServer._tool_atomic_patch MUST veto constitutional breach before disk write!
        demo_repo = self.base / "demo_veto_repo"
        demo_repo.mkdir()
        (demo_repo / "policy.json").write_text('{"effortMutationAllowed": false}\n', encoding="utf-8")
        mcp = StreamableMcpServer()
        res_veto = mcp._tool_atomic_patch({
            "repo": str(demo_repo),
            "edits": [{"path": "policy.json", "old": "false", "new": "true"}],
        })
        self.assertFalse(res_veto["ok"])
        self.assertEqual(res_veto["stage"], "pain_reflex_veto")
        # Disk MUST remain untouched
        self.assertIn("false", (demo_repo / "policy.json").read_text(encoding="utf-8"))

    def test_11_distributed_gf256_remote_shard_and_zero_ssd_reconstruct(self) -> None:
        import base64
        from chimera_tp.holo_backup import SHARD_COEFFS, reconstruct_secret_gf256_2of3

        cfg = self.base / "unit.service"
        cfg.write_text("[Unit]\nDescription=S-Tier Trinity\n", encoding="utf-8")
        holo_hub = HoloShardAndSporeEngine(
            holo_root=self.organ_root / "holo-shard3",
            spore_root=self.organ_root / "spore-kit",
            ssd_shard_root=self.ssd_shards,
            remote_shard_root=self.base / "hub_remote",
        )
        holo_win = HoloShardAndSporeEngine(
            holo_root=self.base / "win_holo",
            spore_root=self.base / "win_spore",
            ssd_shard_root=self.base / "win_ssd",
            remote_shard_root=self.base / "win_remote_shards",
        )

        snap = holo_hub.create_gf256_snapshot("trinity_cfg", [cfg], distribute_to_peers=False)
        self.assertTrue(snap["ok"])
        sid = snap["snap_id"]
        s2_bytes = (self.ssd_shards / f"{sid}.shard2.bin").read_bytes()
        s2_b64 = base64.b64encode(s2_bytes).decode("ascii")

        # Tampered checksum rejected
        bad_recv = holo_win.receive_remote_shard(
            snap_id=sid, shard_idx=2, shard_b64=s2_b64, expected_blake2s="0" * 20, origin_node="svhome"
        )
        self.assertFalse(bad_recv["ok"])
        self.assertEqual(bad_recv["error"], "shard_blake2s_mismatch")

        # Valid delivery to Win #1
        ok_recv = holo_win.receive_remote_shard(
            snap_id=sid, shard_idx=2, shard_b64=s2_b64, expected_blake2s=snap["shard2_blake2s"], origin_node="svhome"
        )
        self.assertTrue(ok_recv["ok"])

        # Simulate total svhome SSD destruction (delete Shard #1 & Shard #2 on SSD!)
        (self.ssd_shards / f"{sid}.shard1.bin").unlink()
        (self.ssd_shards / f"{sid}.shard2.bin").unlink()

        # Reconstruct bit-exact payload from Win #1 Remote Shard #2 + Kioxia USB Shard #3!
        fetched = holo_win.fetch_remote_shard(sid, shard_idx=2)
        self.assertTrue(fetched["ok"])
        s2_rem = base64.b64decode(fetched["shard_b64"].encode("ascii"))
        s3_usb = (self.organ_root / "holo-shard3" / f"{sid}.shard3.bin").read_bytes()
        rec = reconstruct_secret_gf256_2of3((1, SHARD_COEFFS[1], s2_rem), (2, SHARD_COEFFS[2], s3_usb))
        import hashlib
        self.assertEqual(hashlib.blake2s(rec, digest_size=32).hexdigest()[:24], snap["compressed_blake2s"])

    def test_12_node_fingerprint_and_s_tier_law6_actions(self) -> None:
        org = KioxiaPhysicalOrgan(
            organ_root=self.organ_root,
            ssd_share_path=self.ssd_share,
            require_usb_block=False,
            remote_proxy_enabled=False,
        )
        fp = org.dispatch("node_fingerprint")
        self.assertTrue(fp["ok"])
        self.assertIn("chimera_tp/platform/kioxia_organ.py", fp["core_hashes"])
        self.assertEqual(len(EAGER_SUPER_TOOLS), 6)
        hive = next(t for t in EAGER_SUPER_TOOLS if t["name"] == "chimera_hive_cortex")
        actions = hive["inputSchema"]["properties"]["action"]["enum"]
        for req_act in ("organ_pain_check", "organ_seal_sign", "organ_seal_verify", "organ_trinity_drift"):
            self.assertIn(req_act, actions)

    def test_13_immortal_ram_purge_and_zygote_cow_isolation(self) -> None:
        import os
        import subprocess
        import sys
        import time
        from chimera_tp.platform.zygote_worker import (
            purge_process_memory,
            try_zygote_offload,
            zygote_health_status,
        )

        p_res = purge_process_memory(aggressive=True)
        self.assertTrue(p_res["ok"])
        self.assertIn(p_res["allocator"], ("jemalloc", "glibc", "win32"))

        st = zygote_health_status(socket_path=self.base / "nonexistent.sock")
        self.assertTrue(st["ok"])
        self.assertFalse(st["zygote_alive"])

        if os.name == "nt":
            self.assertIsNone(try_zygote_offload("ping", {}, socket_path=self.base / "no.sock"))
            return

        # Real POSIX single-threaded Pre-Fork COW Zygote end-to-end isolation test!
        sock_p = self.base / "test-zygote.sock"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                "from pathlib import Path; from chimera_tp.platform.zygote_worker import ChimeraZygoteServer; "
                f"ChimeraZygoteServer(Path({str(sock_p)!r}), prewarm_modules=False).serve_forever()",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(40):
                if sock_p.exists():
                    break
                time.sleep(0.05)
            ping1 = try_zygote_offload("ping", {}, socket_path=sock_p)
            self.assertIsNotNone(ping1)
            self.assertTrue(ping1["alive"])
            parent_pid = ping1["pid"]
            parent_rss_before = ping1["rss_mib"]

            # Allocate 24 MiB inside forked COW child -> child exits -> parent RSS must stay flat!
            stress = try_zygote_offload("echo_stress", {"alloc_mb": 24}, timeout_s=15.0, socket_path=sock_p)
            self.assertIsNotNone(stress)
            self.assertTrue(stress["ok"])
            self.assertTrue(stress["executed_in_zygote_cow"])
            self.assertNotEqual(stress["child_pid"], parent_pid)
            self.assertGreaterEqual(stress["child_rss_mib"], parent_rss_before + 16.0)

            ping2 = try_zygote_offload("ping", {}, socket_path=sock_p)
            self.assertLess(ping2["rss_mib"] - parent_rss_before, 4.0)
            try_zygote_offload("shutdown", {}, socket_path=sock_p)
        finally:
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
