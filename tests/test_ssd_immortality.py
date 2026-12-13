"""Verification tests for CHIMERA S9: SSD-Immortality Shield."""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s9_process_io_watchdog_zero_spawn_and_rate_posture() -> None:
    from chimera_tp.platform.ssd_immortality import ProcessIoWatchdog, sample_process_io

    live = sample_process_io()
    assert live["elapsed_ms"] < 500.0
    assert isinstance(live["families"], dict)

    wd = ProcessIoWatchdog(amber_gb_per_hr=1.0, red_gb_per_hr=2.0)
    t0 = 1000.0
    s1 = {
        "ts": t0,
        "backend": "synthetic",
        "elapsed_ms": 1.0,
        "families": {
            "antigravity": {"procs": 5, "write_bytes": 100 * 1048576, "read_bytes": 0, "write_ops": 100, "write_mb": 100.0, "read_mb": 0.0},
            "chimera_python": {"procs": 1, "write_bytes": 1 * 1048576, "read_bytes": 0, "write_ops": 10, "write_mb": 1.0, "read_mb": 0.0},
        },
    }
    r1 = wd.poll(sample_override=s1)
    assert r1["posture"] == "GREEN"

    # +10 MB in 10 seconds -> 3.5156 GB/hr -> RED!
    s2 = {
        "ts": t0 + 10.0,
        "backend": "synthetic",
        "elapsed_ms": 1.0,
        "families": {
            "antigravity": {"procs": 5, "write_bytes": 110 * 1048576, "read_bytes": 0, "write_ops": 500, "write_mb": 110.0, "read_mb": 0.0},
            "chimera_python": {"procs": 1, "write_bytes": 1 * 1048576, "read_bytes": 0, "write_ops": 12, "write_mb": 1.0, "read_mb": 0.0},
        },
    }
    r2 = wd.poll(sample_override=s2)
    assert r2["posture"] == "RED"
    assert r2["write_rate_gb_per_hr"] > 2.0
    assert r2["efficiency_ratio_vs_agy"] >= 100.0


def test_s9_task_log_guillotine_caps_runaway_log_losslessly(tmp_path: Path) -> None:
    from chimera_tp.platform.ssd_immortality import TaskLogGuillotine

    brain = tmp_path / "brain"
    snap_dir = tmp_path / "snaps"
    log_dir = brain / "conv_runaway_01" / ".system_generated" / "tasks"
    log_dir.mkdir(parents=True)
    log_file = log_dir / "task-999.log"

    # Write a 6 MiB synthetic runaway task log with unique head + buried ERROR + tail
    head = b"HEADER_START_SENTINEL_12345\n"
    filler = b"INFO polling tick steady state ok...\n" * 165000  # ~6.1 MB
    tail = b"ERROR: OOM_GUARD_SIGNAL_98765\nFINAL_TAIL_SENTINEL_XYZ\n"
    log_file.write_bytes(head + filler + tail)
    before_sz = log_file.stat().st_size
    assert before_sz > 5 * 1024 * 1024

    g = TaskLogGuillotine(brain_root=brain, snapshot_dir=snap_dir, max_log_bytes=5 * 1024 * 1024)
    res = g.scan(apply=True)
    assert res["ok"] is True
    assert res["offenders_found"] == 1
    assert len(res["actions"]) == 1
    act = res["actions"][0]
    assert act["action"] == "truncated"
    assert act["saved_bytes"] > 5 * 1024 * 1024

    after_txt = log_file.read_text(encoding="utf-8")
    assert log_file.stat().st_size < 16384
    assert "HEADER_START_SENTINEL_12345" in after_txt
    assert "ERROR: OOM_GUARD_SIGNAL_98765" in after_txt
    assert "FINAL_TAIL_SENTINEL_XYZ" in after_txt
    assert Path(act["snapshot"]).is_file()


def test_s9_ring_tee_wrapper_caps_10mb_stream_and_preserves_errors() -> None:
    script = REPO_ROOT / "scripts" / "chimera_ring_tee.py"
    # Child emits ~2 MB of noise + 3 explicit ERROR lines
    child_code = (
        "import sys\n"
        "for i in range(40000):\n"
        "    if i in (100, 20000, 39990):\n"
        "        print(f'ERROR: critical_marker_{i}')\n"
        "    else:\n"
        "        print(f'INFO noisy heartbeat tick line number {i} padding_xyz_0123456789')\n"
    )
    proc = subprocess.run(
        [sys.executable, str(script), "--heartbeat-s", "2.0", "--max-ring-kb", "32", "--label", "unit", "--", sys.executable, "-c", child_code],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0
    out = proc.stdout
    # Total emitted stdout must stay tiny (< 8 KB vs > 2.4 MB raw!)
    assert len(out.encode("utf-8")) < 8192
    assert "critical_marker_100" in out
    assert "critical_marker_20000" in out
    assert "critical_marker_39990" in out
    assert "[CHIMERA-RING-TEE] DONE" in out


def test_s9_daemon_detector_and_wear_mirage_local_migration(tmp_path: Path) -> None:
    from chimera_tp.platform.ssd_immortality import SsdWearMirage, detect_long_running_daemon_cmd, is_junction_or_symlink

    assert detect_long_running_daemon_cmd("npm run dev")["risky"] is True
    assert detect_long_running_daemon_cmd("echo hi", is_daemon=True)["risky"] is True
    assert detect_long_running_daemon_cmd("pytest -q")["risky"] is False
    assert detect_long_running_daemon_cmd("python scripts/chimera_ring_tee.py -- npm run dev")["risky"] is False

    # Synthetic Wear Mirage migration test inside tmp_path (zero impact on real profile)
    fake_home = tmp_path / "home"
    fake_appdata = tmp_path / "roaming"
    fake_local = tmp_path / "local"
    sink = tmp_path / "sink"
    rec_dir = fake_home / ".gemini" / "antigravity" / "browser_recordings"
    rec_dir.mkdir(parents=True)
    (rec_dir / "clip1.bin").write_bytes(b"A" * 4096)
    (rec_dir / "clip2.bin").write_bytes(b"B" * 4096)

    mir = SsdWearMirage(
        sink_root=sink,
        manifest_path=tmp_path / "manifest.json",
        home_dir=fake_home,
        appdata_dir=fake_appdata,
        localappdata_dir=fake_local,
    )
    aud_before = mir.audit(include_chrome=False)
    assert aud_before["unshielded_count"] == 1 and aud_before["shielded_count"] == 0

    mig = mir.migrate_unlocked(ids=["gemini_browser_recordings"], dry_run=False)
    assert mig["ok"] is True and mig["migrated_count"] == 1
    assert is_junction_or_symlink(rec_dir) is True
    assert (rec_dir / "clip1.bin").read_bytes() == b"A" * 4096

    aud_after = mir.audit(include_chrome=False)
    assert aud_after["shielded_count"] == 1 and aud_after["unshielded_count"] == 0


def test_s9_http_routes_deck_and_mcp_6tool_invariant(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    # MCP 6 Super-Tool invariant + ssd_status action
    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        code, tools_res, _ = mcp.handle_post(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode())
        assert code == 200 and len(tools_res["result"]["tools"]) == 6
        st = mcp.call_tool("chimera_hive_cortex", {"action": "ssd_status", "include_mirage": False})
        assert st["ok"] is True and st["schema"] == "chimera.ssd_immortality.v1"
    finally:
        aka.close()

    # Live HTTP E2E on ephemeral daemon: /v1/ssd/status, /v1/ssd/io, /v1/ssd/guillotine, /v1/autopoiesis/deck
    cfg = OpsConfig(
        role="server", node_name="s9-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ssd_st = json.loads(op.open(f"{base}/v1/ssd/status?mirage=0", timeout=5).read())
        assert ssd_st["ok"] is True and "wear_posture" in ssd_st and "guillotine" in ssd_st

        io_st = json.loads(op.open(f"{base}/v1/ssd/io", timeout=5).read())
        assert io_st["ok"] is True and "cumulative_mb" in io_st

        req = urllib.request.Request(
            f"{base}/v1/ssd/guillotine",
            data=json.dumps({"apply": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        g_res = json.loads(op.open(req, timeout=5).read())
        assert g_res["ok"] is True and "logs_scanned" in g_res

        deck = json.loads(op.open(f"{base}/v1/autopoiesis/deck", timeout=5).read())
        assert deck["ok"] is True and "ssd_radar" in deck and "wear_posture" in deck["ssd_radar"]
    finally:
        d.close()
