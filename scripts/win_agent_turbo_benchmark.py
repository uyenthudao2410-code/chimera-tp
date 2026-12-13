#!/usr/bin/env python3
"""CHIMERA Windows Coding-Agent Turbo: Canonical Before vs After Evaluation Harness.

Reads `tasks/win_agent_turbo_before_20261213.json`, captures fresh live post-optimization
measurements across OS memory/disk/bloat, WarmPowerShell/WarmPython/rg/chimera-hook/K4000 VRAM/
SWR Conduit/svhome LAN Zygote, and writes `tasks/win_agent_turbo_after_20261213.json` with exact
deltas and speedup ratios.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _dir_stats(p: Path) -> dict[str, Any]:
    if not p.exists():
        return {"exists": False, "mb": 0.0, "files": 0}
    total = 0
    cnt = 0
    for root, _, files in os.walk(p):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
                cnt += 1
            except OSError:
                pass
    return {"exists": True, "mb": round(total / 1048576.0, 2), "files": cnt}


def run_after_evaluation() -> dict[str, Any]:
    from chimera_tp.platform.smart_digest import fast_filter_alert_lines
    from chimera_tp.platform.vram_agent_index import VramAgentIndex
    from chimera_tp.platform.warm_worker_pool import WarmWorkerPool
    from chimera_tp.platform.win_agent_turbo import (
        CrossAgentBrain,
        ZeroFlushTempFile,
        get_windows_commit_telemetry,
        run_on_svhome_lan_zygote,
    )

    home = Path.home()
    codex_dir = home / ".codex"
    agy_dir = home / ".gemini" / "antigravity"
    rel_dir = Path(os.environ["LOCALAPPDATA"]) / "chimera" / "releases"
    plugin_root = home / ".gemini" / "config" / "plugins" / "chimera-cortex"
    hook_bin = plugin_root / "bin" / "chimera-hook.exe"

    # 1. WarmPowerShell & WarmPython live latencies
    pool = WarmWorkerPool(enabled=True)
    try:
        pool.try_run(["powershell", "-NoProfile", "-Command", "Write-Output ok"], cwd=REPO_ROOT)
        ps_echo = []
        for _ in range(5):
            t0 = time.perf_counter()
            pool.try_run(["powershell", "-NoProfile", "-Command", "Write-Output ok"], cwd=REPO_ROOT)
            ps_echo.append(round((time.perf_counter() - t0) * 1000.0, 2))

        ps_sel = []
        for _ in range(3):
            t0 = time.perf_counter()
            pool.try_run(
                ["powershell", "-NoProfile", "-Command", r"Select-String -Path 'e:\Github\chimera-tp\chimera_tp\omega_spine\*.py' -Pattern 'SpeculativeCache' | Select-Object -First 5"],
                cwd=REPO_ROOT,
            )
            ps_sel.append(round((time.perf_counter() - t0) * 1000.0, 2))

        pool.try_run(["python", "-c", "print('ok')"], cwd=REPO_ROOT)
        py_warm = []
        for _ in range(5):
            t0 = time.perf_counter()
            pool.try_run(["python", "-c", "print('ok')"], cwd=REPO_ROOT)
            py_warm.append(round((time.perf_counter() - t0) * 1000.0, 2))
    finally:
        pool.close()

    # 2. rg.exe search latency
    rg_exe = shutil.which("rg")
    rg_times = []
    if rg_exe:
        for _ in range(3):
            t0 = time.perf_counter()
            subprocess.run([rg_exe, "--no-heading", "-n", "SpeculativeCache", str(REPO_ROOT / "chimera_tp" / "omega_spine")], capture_output=True, text=True, timeout=10)
            rg_times.append(round((time.perf_counter() - t0) * 1000.0, 2))

    # 3. chimera-hook.exe round-trip latency
    hook_times = []
    if hook_bin.is_file():
        for _ in range(5):
            t0 = time.perf_counter()
            subprocess.run(
                [str(hook_bin), "codex_pre_tool_use"],
                input=json.dumps({"session_id": "eval-after", "cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": "git status"}}),
                capture_output=True, text=True, timeout=5,
            )
            hook_times.append(round((time.perf_counter() - t0) * 1000.0, 2))

    # 4. K4000 GDDR5 VramAgentIndex full repo search + yield
    vram_eval: dict[str, Any] = {}
    vi = VramAgentIndex(max_vram_mb=512, min_free_vram_mb=512)
    try:
        if vi.status().get("ok"):
            idx = vi.index_repo(REPO_ROOT, max_file_kb=512, max_files=2500)
            q_spec = vi.search("SpeculativeCache", max_hits=10)
            q_hydra = vi.search("HydraCommitExorcist", max_hits=10)
            yld = vi.yield_vram()
            vram_eval = {
                "ok": True,
                "device": idx.get("device"),
                "files_indexed": idx.get("files_indexed"),
                "raw_mb": idx.get("raw_mb"),
                "vram_mb": idx.get("vram_mb"),
                "compression_ratio": idx.get("compression_ratio"),
                "codec": idx.get("codec"),
                "htod_gbps": idx.get("htod_gbps"),
                "search_SpeculativeCache_ms": q_spec.get("elapsed_ms"),
                "search_HydraCommitExorcist_ms": q_hydra.get("elapsed_ms"),
                "yield_ms": yld.get("yield_ms"),
            }
    finally:
        vi.close()

    # 5. SWR /v1/openai/v1/models live E2E
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    swr_eval: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as td:
        cfg = OpsConfig(
            role="server", node_name="eval-after", dashboard_bind="127.0.0.1:0",
            beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
            warp_port=-1, edge_proxy_port=-1,
            allowed_query_roots=[str(REPO_ROOT)], search_roots=[str(REPO_ROOT)],
            edge_targets={}, phantom_enabled=False,
        )
        d = ChimeraDaemon(config=cfg, ops_dir=Path(td), auto_seed_on_empty=False).start()
        try:
            base = f"http://127.0.0.1:{d.http_addr[1]}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            t0 = time.perf_counter()
            with opener.open(f"{base}/v1/openai/v1/models", timeout=10) as r:
                cold_b = json.loads(r.read().decode("utf-8"))
            cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            warm_ms = []
            for _ in range(5):
                t0 = time.perf_counter()
                with opener.open(f"{base}/v1/openai/v1/models", timeout=5) as r:
                    warm_b = json.loads(r.read().decode("utf-8"))
                warm_ms.append(round((time.perf_counter() - t0) * 1000.0, 2))
            swr_eval = {
                "cold_ms": cold_ms,
                "models_count": len(cold_b.get("data", [])),
                "has_gpt_6_2_sol": any(m.get("id") == "gpt-6.2-sol" for m in cold_b.get("data", [])),
                "warm_median_ms": sorted(warm_ms)[len(warm_ms)//2],
                "cache_tag": warm_b.get("chimera_cache"),
            }
        finally:
            d.close()

    # 6. svhome LAN CoW Zygote
    zyg_eval = run_on_svhome_lan_zygote("text_stats", {"text": "CHIMERA eval " * 100})

    # 7. Cross-Agent Brain store counts + DGM filter + ZeroFlushTemp
    brain = CrossAgentBrain()
    stores = {}
    for label, db, tbl in [
        ("handoff_capsules", brain.symbiont_db, "handoff_capsules"),
        ("mnemosyne_memories", brain.mnemosyne_db, "memories"),
        ("aeon_synapse_facts", brain.aeon_db, "synapse_facts"),
    ]:
        if db.is_file():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            stores[label] = con.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0]
            con.close()

    corpus = [f"tests/t_{i}.py::test_k ... ok" for i in range(4000)]
    corpus[50] = "ERROR: fail"
    t0 = time.perf_counter()
    for _ in range(20):
        fast_filter_alert_lines(corpus)
    dgm_ms = round(((time.perf_counter() - t0) / 20.0) * 1000.0, 3)

    # 8. Verify live daemon RSS < 80 MiB (Law 7)
    live_chim = {}
    try:
        with urllib.request.urlopen("http://127.0.0.1:9780/.well-known/chimera.json", timeout=3) as r:
            wk = json.loads(r.read().decode("utf-8"))
        live_chim = {
            "pid": wk.get("pid"),
            "rss_mb": (wk.get("zero_weight") or {}).get("daemon_ram_mb"),
            "law7_ok": (wk.get("zero_weight") or {}).get("zero_weight_ok"),
            "runtime_dir": wk.get("runtime_source_dir"),
        }
    except Exception as e:
        live_chim = {"err": str(e)}

    # 9. Verify svhome USB vault
    sv_usb = {}
    try:
        sp = subprocess.run(["ssh", "-o", "BatchMode=yes", "svhome", "ls -lh /mnt/chimera-organ/win_agent_vault 2>/dev/null; df -BG /mnt/chimera-organ | tail -n 1"], capture_output=True, text=True, timeout=10)
        sv_usb = {"ok": sp.returncode == 0, "out": sp.stdout.strip()}
    except Exception as e:
        sv_usb = {"ok": False, "err": str(e)}

    crystals_dir = home / ".chimera" / "phoenix_crystals"
    hooks_txt = (plugin_root / "hooks.json").read_text(encoding="utf-8", errors="ignore") if (plugin_root / "hooks.json").is_file() else ""

    after = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "memory": get_windows_commit_telemetry(),
        "disks": {
            "C_free_gb": round(shutil.disk_usage("C:\\").free / (1024**3), 2),
            "F_free_gb": round(shutil.disk_usage("F:\\").free / (1024**3), 2) if Path("F:\\").exists() else None,
        },
        "bloat": {
            "codex_tmp": _dir_stats(codex_dir / ".tmp"),
            "codex_sessions": _dir_stats(codex_dir / "sessions"),
            "agy_brain": _dir_stats(agy_dir / "brain"),
            "agy_conversations": _dir_stats(agy_dir / "conversations"),
            "agy_presence_locks": len(list((agy_dir / "presence").glob("*"))) if (agy_dir / "presence").exists() else 0,
            "win_releases_count": len([p for p in rel_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]) if rel_dir.exists() else 0,
            "win_releases": _dir_stats(rel_dir),
            "phoenix_crystals_count": len(list(crystals_dir.glob("*.json"))) if crystals_dir.is_dir() else 0,
        },
        "hooks_after": {
            "codex_hooks_json": (codex_dir / "hooks.json").is_file(),
            "agy_hooks_points_to_daoth": ("Users\\daoth" in hooks_txt or "Users\\\\daoth" in hooks_txt) and ("Users\\Admin" not in hooks_txt),
            "rg_on_path": bool(rg_exe),
        },
        "latencies_after": {
            "warm_powershell_echo_median_ms": sorted(ps_echo)[len(ps_echo)//2],
            "warm_powershell_select_string_median_ms": sorted(ps_sel)[len(ps_sel)//2],
            "warm_python_print_median_ms": sorted(py_warm)[len(py_warm)//2],
            "rg_search_median_ms": sorted(rg_times)[len(rg_times)//2] if rg_times else None,
            "chimera_hook_roundtrip_median_ms": sorted(hook_times)[len(hook_times)//2] if hook_times else None,
            "dgm_fast_filter_4k_lines_ms": dgm_ms,
            "swr_openai_models": swr_eval,
            "k4000_vram_index": vram_eval,
            "svhome_lan_zygote": {
                "ok": zyg_eval.get("ok"),
                "lan_rtt_ms": zyg_eval.get("elapsed_ms"),
                "linux_cow_exec_ms": (zyg_eval.get("result") or {}).get("elapsed_ms"),
            },
        },
        "cross_agent_brain": {
            "stores": stores,
            "crystal_bytes": len(json.dumps(brain.read_crystal()).encode("utf-8")),
        },
        "live_chimera_daemon": live_chim,
        "svhome_usb_vault": sv_usb,
    }

    # Compute exact Before vs After deltas if before receipt exists
    before_path = REPO_ROOT / "tasks" / "win_agent_turbo_before_20261213.json"
    if before_path.is_file():
        b = json.loads(before_path.read_text(encoding="utf-8"))
        b_lat = b.get("latencies_before") or {}
        b_ps = (b_lat.get("powershell_cold_echo") or {}).get("median_ms") or 1.0
        b_sel = (b_lat.get("powershell_select_string_50files") or {}).get("median_ms") or 1.0
        b_py = (b_lat.get("python_cold_print") or {}).get("median_ms") or 1.0
        b_tq = (b_lat.get("tquota_models") or {}).get("median_ms") or 1.0
        after["deltas_vs_before"] = {
            "C_free_gb_delta": round(after["disks"]["C_free_gb"] - (b.get("disks") or {}).get("C_free_gb", 0.0), 2),
            "ps_echo_speedup_x": round(b_ps / max(0.01, after["latencies_after"]["warm_powershell_echo_median_ms"]), 1),
            "ps_select_string_vs_warm_x": round(b_sel / max(0.01, after["latencies_after"]["warm_powershell_select_string_median_ms"]), 1),
            "ps_select_string_vs_rg_x": round(b_sel / max(0.01, after["latencies_after"]["rg_search_median_ms"] or 1.0), 1),
            "ps_select_string_vs_k4000_vram_x": round(b_sel / max(0.01, (vram_eval.get("search_HydraCommitExorcist_ms") or 1.0)), 1),
            "py_print_speedup_x": round(b_py / max(0.01, after["latencies_after"]["warm_python_print_median_ms"]), 1),
            "models_tquota_vs_swr_x": round(b_tq / max(0.01, swr_eval.get("warm_median_ms") or 1.0), 1),
            "releases_mb_delta": round(after["bloat"]["win_releases"]["mb"] - (b.get("bloat") or {}).get("win_releases", {}).get("mb", 0.0), 2),
            "agy_conversations_mb_delta": round(after["bloat"]["agy_conversations"]["mb"] - (b.get("bloat") or {}).get("agy_conversations", {}).get("mb", 0.0), 2),
            "agy_brain_mb_delta": round(after["bloat"]["agy_brain"]["mb"] - (b.get("bloat") or {}).get("agy_brain", {}).get("mb", 0.0), 2),
            "codex_sessions_mb_delta": round(after["bloat"]["codex_sessions"]["mb"] - (b.get("bloat") or {}).get("codex_sessions", {}).get("mb", 0.0), 2),
            "codex_tmp_files_delta": after["bloat"]["codex_tmp"]["files"] - (b.get("bloat") or {}).get("codex_tmp", {}).get("files", 0),
        }

    out_path = REPO_ROOT / "tasks" / "win_agent_turbo_after_20261213.json"
    out_path.write_text(json.dumps(after, indent=2), encoding="utf-8")
    return after


if __name__ == "__main__":
    print(json.dumps(run_after_evaluation(), indent=2))
