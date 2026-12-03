"""Exercise the same URLs the installed dashboard and local applications use."""

import tempfile
import unittest
from pathlib import Path

from test_genesis_protocol import ECHO, EXTRA, intent, request

from chimera_tp.platform.genesis import digest, encode


@unittest.skipUnless(EXTRA, "requires chimera-tp[genesis]")
class TestGenesisAnchor(unittest.TestCase):
    def test_lazy_beacon_intent_and_friction_on_existing_port(self):
        from wasmtime import wat2wasm

        from chimera_tp.dashboard import ChimeraDaemon, OpsConfig

        with tempfile.TemporaryDirectory() as td:
            cfg = OpsConfig(role="server", node_name="genesis-anchor", dashboard_bind="127.0.0.1:0",
                            beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
                            edge_proxy_port=-1, phantom_enabled=False, allowed_query_roots=[td],
                            search_roots=[td], edge_targets={})
            daemon = ChimeraDaemon(config=cfg, ops_dir=Path(td) / "ops", auto_seed_on_empty=False).start()
            try:
                base = f"http://127.0.0.1:{daemon.http_addr[1]}"
                self.assertFalse(request(base, "/.well-known/chimera.json")[1]["genesis"]["loaded"])
                self.assertEqual(request(base, "/v1/genesis/status")[1]["nodes"][0]["name"], "genesis-anchor")
                self.assertTrue(request(base, "/.well-known/chimera.json")[1]["genesis"]["loaded"])
                _, cell = request(base, "/v1/genesis/cells/sign", {"name": "echo", "wasm": encode(wat2wasm(ECHO))})
                _, source = request(base, "/v1/genesis/cas/put", {"data": encode(b"anchor")})
                code, out = request(base, "/v1/intent/submit", intent(cell["digest"], [source["digest"]]))
                self.assertEqual(code, 200, out)
                self.assertEqual(out["shards"][0]["output"], digest(b"anchor"))
                for _ in range(3):
                    daemon.record_flow("test", "local", "cas", "READ", 123, 901, "fixture", True)
                stats = request(base, "/v1/genesis/status")[1]["evolution"]["signals"]
                self.assertGreaterEqual(stats["latency"], 3)
                self.assertGreaterEqual(stats["repetition"], 1)
                self.assertEqual(request(base, "/v1/genesis/cells/sign", {}, {"Origin": "https://example.invalid"})[0], 403)
                key = "a1" * 32
                self.assertEqual(request(base, "/v1/genesis/enroll", {"key": key, "ring": 3})[0], 200)
            finally:
                daemon.close()
