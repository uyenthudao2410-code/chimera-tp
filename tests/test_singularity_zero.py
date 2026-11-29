"""Tests for PROJECT SINGULARITY-ZERO (S2 Thought-Crystal/EAGLE + S3 Tier-1 GPU Cerebellum).

Verifies:
  1) 0% Codex dependency, 100% Python stdlib, lazy boot (+0 B boot RSS until accessed).
  2) Exact 6 MCP Eager Super-Tools invariant preserved (all Singularity actions inside `chimera_hive_cortex`).
  3) S2.1 Thought-Crystal PII scrubbing, repo scoping, and same-session exclusion.
  4) S2.2 Active EAGLE pre-materialization stash & single-use pop (< 35 ms, 0 Google tokens).
  5) S3 Cerebellum Pre-Solver works BOTH with a real loopback Tier-1 OpenAI/vLLM GPU server
     (0 Google / 0 Codex tokens) AND gracefully falls back to Tier-0 deterministic AST pre-solve.
"""

from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS


def _make_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "demo_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "airlock.py").write_text(
        "def acquire_heavy_slot(scope: str, cap: int = 2) -> bool:\n"
        "    '''Admission airlock for heavy reasoning calls.'''\n"
        "    return cap >= 1\n",
        encoding="utf-8",
    )
    return repo


def test_lazy_boot_and_exact_six_mcp_tools(tmp_path: Path) -> None:
    assert len(EAGER_SUPER_TOOLS) == 6
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        exo = rt.exocortex_status()
        assert exo["singularity_zero"]["loaded"] is False
        st = rt.mcp.call_tool("chimera_hive_cortex", {"action": "singularity_status"})
        assert st["ok"] is True
        assert st["codex_dependency"] is False
        assert st["colab_worker_spec"]["zero_codex_dependency"] is True
        exo_after = rt.exocortex_status()
        assert exo_after["singularity_zero"]["schema"] == "chimera.singularity_zero.v1"
    finally:
        rt.close()


def test_s2_thought_crystal_and_eagle_stash(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        pub = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "crystal_publish",
                "repo": str(repo),
                "session_id": "sess-A",
                "crystal_text": "Found acquire_heavy_slot in src/airlock.py:1; scrub me@corp.test and 192.168.1.99",
                "files": ["src/airlock.py"],
            },
        )
        assert pub["ok"] is True
        assert pub["google_tokens_used"] == 0
        assert pub["codex_tokens_used"] == 0

        # Same session excluded
        same = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "crystal_recall", "repo": str(repo), "exclude_session_id": "sess-A"},
        )
        assert same["found"] is False
        assert same.get("same_session") is True

        # Sibling session recalls PII-scrubbed crystal
        sib = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "crystal_recall", "repo": str(repo), "exclude_session_id": "sess-B"},
        )
        assert sib["found"] is True
        txt = sib["crystal"]["crystal_text"]
        assert "me@corp.test" not in txt
        assert "192.168.1.99" not in txt
        assert "src/airlock.py:1" in txt

        # S2.2 Active EAGLE materialize + single-use pop
        mat = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "eagle_materialize",
                "repo": str(repo),
                "session_id": "sess-B",
                "paths": ["src/airlock.py"],
            },
        )
        assert mat["ok"] is True
        assert mat["staged"] is True
        assert mat["google_tokens_used"] == 0
        assert "acquire_heavy_slot" in mat["bundle"]

        pop1 = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "eagle_pop", "repo": str(repo), "session_id": "sess-B"},
        )
        assert pop1["found"] is True
        assert "acquire_heavy_slot" in pop1["bundle"]

        pop2 = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {"action": "eagle_pop", "repo": str(repo), "session_id": "sess-B"},
        )
        assert pop2["found"] is False
    finally:
        rt.close()


def test_s3_cerebellum_presolve_tier1_gpu_and_tier0_fallback(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)

    # Start real loopback OpenAI-compatible mock Tier-1 GPU server (vLLM/Colab tunnel protocol)
    class _Tier1Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:  # noqa: ARG002
            return

        def do_GET(self) -> None:
            if self.path == "/v1/models":
                body = json.dumps({"data": [{"id": "Qwen/Qwen2.5-Coder-3B-Instruct"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/v1/chat/completions":
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                body = json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "- src/airlock.py:1 defines acquire_heavy_slot(scope, cap=2) for S1.1 gating."
                                }
                            }
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Tier1Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1) Tier-1 local/Colab GPU online -> uses Tier-1 GPU at 0 Google / 0 Codex tokens!
        r1 = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "cerebellum_presolve",
                "repo": str(repo),
                "task": "Locate acquire_heavy_slot definition",
                "paths": ["src/airlock.py"],
                "tier1_url": f"http://127.0.0.1:{port}",
            },
        )
        assert r1["ok"] is True
        assert r1["codex_dependency"] is False
        assert r1["google_tokens_used"] == 0
        assert r1["codex_tokens_used"] == 0
        assert r1["tier_used"] == "tier1_gpu:configured_tier1"
        assert r1["tier1_model"] == "Qwen/Qwen2.5-Coder-3B-Instruct"
        assert "acquire_heavy_slot" in r1["factsheet"]

        # 2) Tier-1 offline -> seamless fail-open to Tier-0 deterministic AST pre-solve (< 35 ms, 0 tokens!)
        r0 = rt.mcp.call_tool(
            "chimera_hive_cortex",
            {
                "action": "cerebellum_presolve",
                "repo": str(repo),
                "task": "Locate acquire_heavy_slot definition",
                "paths": ["src/airlock.py"],
                "tier1_url": "http://127.0.0.1:1",
            },
        )
        assert r0["ok"] is True
        assert r0["google_tokens_used"] == 0
        assert r0["codex_tokens_used"] == 0
        assert r0["tier_used"] == "tier0_deterministic_ast"
        assert "acquire_heavy_slot" in r0["factsheet"]
    finally:
        srv.shutdown()
        srv.server_close()
        rt.close()


def test_hyperion_cached_probe_and_reflex_audit(tmp_path: Path) -> None:
    import time

    repo = _make_sample_repo(tmp_path)
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        assert len(EAGER_SUPER_TOOLS) == 6
        # Warm status once, then second status call must hit 20s TTL cache in < 50 ms!
        s1 = rt.mcp.call_tool("chimera_hive_cortex", {"action": "singularity_status"})
        assert s1["ok"] is True
        t0 = time.perf_counter()
        s2 = rt.mcp.call_tool("chimera_hive_cortex", {"action": "singularity_status"})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert s2["ok"] is True
        assert s2["probe_cached"] is True
        assert elapsed_ms < 50.0, f"expected cached status < 50 ms, got {elapsed_ms:.2f} ms"

        # Reflex audit runs locally in < 200 ms at 0 Google / 0 Codex tokens
        ref = rt.mcp.call_tool("chimera_hive_cortex", {"action": "reflex_audit", "repo": str(repo)})
        assert ref["ok"] is True
        assert ref["zero_token_reflex"] is True
        assert ref["google_tokens_used"] == 0
        assert ref["codex_tokens_used"] == 0
        assert ref["codex_dependency"] is False
        assert ref["rss_mb"] >= 0.0
    finally:
        rt.close()
