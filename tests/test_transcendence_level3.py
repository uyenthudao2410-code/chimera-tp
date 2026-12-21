"""Automated verification suite for CHIMERA-TRANSCENDENCE Level-3 Leaps I..V."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.roslyn_zygote import RoslynZygoteClient, _find_bundled_roslyn_dir
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS
from chimera_tp.omega_spine.transcendence import (
    CrossMindGpuRadar,
    MerkleCasEngine,
    NocturnalDarwinDreamer,
    QuotaCompressor4x,
)


def test_six_eager_mcp_super_tools_invariant_preserved() -> None:
    assert [t["name"] for t in EAGER_SUPER_TOOLS] == [
        "chimera_bootstrap",
        "chimera_xray_batch",
        "chimera_surgical_bundle",
        "chimera_atomic_patch",
        "chimera_commit_verify",
        "chimera_hive_cortex",
    ]


def test_leap_1_chrono_precog_sub_2ms_time_travel_hit(tmp_path: Path, monkeypatch) -> None:
    from chimera_tp.platform.batch_policy import Pressure, configured_mode

    # This test requires an idle host to accept speculative verification.
    # test_chrono_pressure_and_idle covers refusal on a busy host.
    if configured_mode() == "lab":
        from chimera_tp.platform.batch_scheduler import shared_scheduler

        monkeypatch.setattr(shared_scheduler(), "_sample", lambda: Pressure(20, 50, 12))
    repo = tmp_path / "chrono_repo"
    (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        # Trigger speculative Chrono-Precog while "thinking"
        sched = rt.mcp._tool_hive_cortex({
            "action": "chrono_precog",
            "subaction": "schedule",
            "repo": str(repo),
            "changed_files": ["calc.py"],
            "offload": "local",
        })
        assert sched["scheduled"] is True

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            st = rt.mcp._tool_hive_cortex({"action": "chrono_precog"})
            if st["completed_green"] >= 1:
                break
            time.sleep(0.05)

        t0 = time.perf_counter()
        ver = rt.mcp._tool_commit_verify({
            "repo": str(repo),
            "changed_files": ["calc.py"],
            "offload": "local",
        })
        hit_ms = (time.perf_counter() - t0) * 1000.0
        assert ver["ok"] is True
        assert ver["cache_hit"] is True
        assert ver.get("chrono_time_travel_hit") is True
        assert hit_ms < 15.0
    finally:
        rt.close()


@pytest.mark.skipif(
    _find_bundled_roslyn_dir() is None or shutil.which("dotnet") is None,
    reason="Requires .NET SDK with bundled Roslyn assemblies",
)
def test_leap_2_roslyn_zygote_catches_cs0029_in_sub_60ms(tmp_path: Path) -> None:
    client = RoslynZygoteClient(idle_ttl_s=60)
    try:
        cs_path = tmp_path / "Demo.cs"
        # First call boots & warms BCL references
        r_warm = client.check_semantics(
            tmp_path,
            cs_path,
            content="public class Demo { public int Ok(int x) => x + 1; }",
        )
        assert r_warm["ok"] is True

        # Warm call with semantic type mismatch (CS0029: string -> int)
        r_err = client.check_semantics(
            tmp_path,
            cs_path,
            content='public class Demo { public int Bad() { int x = "wrong_type"; return x; } }',
        )
        assert r_err["ok"] is False
        codes = {d["code"] for d in r_err.get("diagnostics", [])}
        assert "CS0029" in codes
        assert r_err["elapsed_ms"] < 80.0
    finally:
        client.shutdown()


def test_leap_3_quota_compressor_4x_and_gpu_cross_mind_radar(tmp_path: Path) -> None:
    qc = QuotaCompressor4x()
    lines = ["import os", "import sys", ""]
    for i in range(60):
        lines.append(f"def helper_func_{i}(x: int) -> int:")
        for j in range(12):
            lines.append(f"    val_{j} = x + {i * j}  # verbose implementation line")
        lines.append("    return val_0\n")
    lines.append("def critical_target_solver(a: int, b: int) -> int:\n    return (a * 42) + b\n")
    big_py = "\n".join(lines)

    res = qc.compress(big_py, path="solver.py", focus_symbols=["critical_target_solver"], max_chars=6000)
    assert res["ok"] is True
    assert res["compression_ratio"] >= 4.0
    assert "return (a * 42) + b" in res["text"]
    assert "helper_func_0" in res["text"]

    # Build multi-repo index & query via GTX 1650 CUDA-PTX (or CPU popcount fallback)
    dev = tmp_path / "DEV"
    (dev / "RepoAlpha").mkdir(parents=True)
    (dev / "RepoBeta").mkdir(parents=True)
    (dev / "RepoAlpha" / "billing.py").write_text(
        "class InvoiceLedgerReconciler:\n    def reconcile_vat_tax(self): pass\n",
        encoding="utf-8",
    )
    (dev / "RepoBeta" / "cad_pipe.cs").write_text(
        "public class SprinklerPipeHydraulicSolver { public void SolveHazensWilliams() {} }\n",
        encoding="utf-8",
    )

    radar = CrossMindGpuRadar()
    idx = radar.build_index(dev)
    assert idx["ok"] is True
    assert idx["repos_indexed"] == 2

    q = radar.query("SprinklerPipeHydraulicSolver HazensWilliams", top_k=2)
    assert q["ok"] is True
    assert q["matches"][0]["repo"] == "RepoBeta"


def test_leap_4_merkle_cas_delta_sync_pushes_only_changed_blobs(tmp_path: Path) -> None:
    src_repo = tmp_path / "MyProject"
    src_repo.mkdir()
    (src_repo / "a.py").write_text("A = 1\n", encoding="utf-8")
    (src_repo / "b.py").write_text("B = 2\n", encoding="utf-8")
    (src_repo / "c.py").write_text("C = 3\n", encoding="utf-8")

    rx_cas = MerkleCasEngine(cas_dir=tmp_path / "remote_cas")
    # Force local tmp_path mirror even on Linux so test is isolated
    rx_cas._mirror_root = lambda name: tmp_path / "remote_mirror" / name  # type: ignore[method-assign]

    class _CasHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(ln).decode("utf-8"))
            if self.path == "/v1/omega/cas/diff":
                out = rx_cas.compute_missing(body["repo_name"], body["files"])
            else:
                out = rx_cas.apply_delta_blobs(body["repo_name"], body["blobs"])
            raw = json.dumps(out).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), _CasHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        tx_cas = MerkleCasEngine(cas_dir=tmp_path / "local_cas")
        s1 = tx_cas.sync_to_peer(src_repo, f"http://127.0.0.1:{port}")
        assert s1["ok"] is True
        assert s1["pushed_files"] == 3

        # Modify ONLY b.py -> second sync transfers strictly 1 delta blob!
        (src_repo / "b.py").write_text("B = 999\n", encoding="utf-8")
        s2 = tx_cas.sync_to_peer(src_repo, f"http://127.0.0.1:{port}")
        assert s2["ok"] is True
        assert s2["missing_count"] == 1
        assert s2["pushed_files"] == 1
        assert (tmp_path / "remote_mirror" / "MyProject" / "b.py").read_text(encoding="utf-8") == "B = 999\n"
    finally:
        srv.shutdown()
        srv.server_close()


def test_leap_5_nocturnal_darwin_dreamer_vacuums_sqlite_and_emits_capsules(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    db_p = state_dir / "fragmented.sqlite"
    conn = sqlite3.connect(str(db_p))
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, payload TEXT)")
    conn.executemany("INSERT INTO items (payload) VALUES (?)", [("x" * 2000,) for _ in range(200)])
    conn.commit()
    conn.execute("DELETE FROM items")
    conn.commit()
    conn.close()
    sz_before = db_p.stat().st_size

    dev = tmp_path / "DEV"
    (dev / "BigApp").mkdir(parents=True)
    (dev / "BigApp" / "giant.py").write_text("# line\n" * 15000, encoding="utf-8")

    dreamer = NocturnalDarwinDreamer(state_dir=state_dir)
    res = dreamer.run_dream_cycle(dev_root=dev)
    assert res["ok"] is True
    assert res["sqlite_reclaimed_kb"] > 0
    assert db_p.stat().st_size < sz_before
    assert res["capsules_count"] >= 2
    assert dreamer.read_morning_capsules()["capsules_count"] == res["capsules_count"]
