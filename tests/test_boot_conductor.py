"""Comprehensive tests for Organ 4+5 Chrono-Stagger Boot Conductor & Host Triage CLI."""

from __future__ import annotations

import ast
import http.server
import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from chimera_tp.platform.boot_conductor import (
    BootWaveManifest,
    ChronoStaggerConductor,
    GhostPortRegistry,
    QuiescenceGate,
    WaveServiceSpec,
    parse_disk_performance_buffer,
    probe_linux_disk_queue,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TRIAGE_SCRIPT = REPO_ROOT / "scripts" / "chimera_host_triage.py"
_WIN_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get_json(url: str, timeout: float = 5.0) -> tuple[int, dict]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


def _load_triage_module():
    spec = importlib.util.spec_from_file_location("chimera_host_triage_mod", str(TRIAGE_SCRIPT))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["chimera_host_triage_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


class _InMemoryStartupStore:
    """Mock HKCU StartupApproved registry store for safe apply + rollback testing."""

    def __init__(self, initial: dict[tuple[str, str, str], bytes] | None = None) -> None:
        self.data: dict[tuple[str, str, str], bytes] = dict(initial or {})

    def read_binary(self, hive: str, subkey: str, value_name: str) -> bytes | None:
        return self.data.get((hive, subkey, value_name))

    def write_binary(self, hive: str, subkey: str, value_name: str, data: bytes) -> None:
        if hive != "HKCU":
            raise PermissionError("Mock store refuses non-HKCU writes")
        self.data[(hive, subkey, value_name)] = bytes(data)


class TestBootConductorAndHostTriage(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="chimera_boot_cond_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    # --- 1. Law 7: 0 B Boot RSS Lazy-Load Check ---

    def test_01_zero_boot_rss_lazy_load(self) -> None:
        probe_code = (
            "import json, sys, threading; "
            "import chimera_tp; "
            "base_loaded = 'chimera_tp.platform.boot_conductor' in sys.modules; "
            "prom_loaded_before = 'chimera_tp.platform.prometheus' in sys.modules; "
            "t_before = threading.active_count(); "
            "import chimera_tp.platform.boot_conductor as bc; "
            "prom_loaded_after_bc = 'chimera_tp.platform.prometheus' in sys.modules; "
            "t_after = threading.active_count(); "
            "print(json.dumps({"
            "'boot_conductor_eager': base_loaded, "
            "'prometheus_eager_on_pkg': prom_loaded_before, "
            "'prometheus_eager_on_bc': prom_loaded_after_bc, "
            "'threads_spawned_on_import': t_after - t_before"
            "}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15.0,
            creationflags=_WIN_CREATE_NO_WINDOW,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["boot_conductor_eager"], "chimera_tp must NOT eagerly import boot_conductor")
        self.assertFalse(data["prometheus_eager_on_pkg"], "chimera_tp must NOT eagerly import prometheus")
        self.assertFalse(data["prometheus_eager_on_bc"], "boot_conductor must lazily import prometheus")
        self.assertEqual(data["threads_spawned_on_import"], 0)

    # --- 2. QuiescenceGate Thresholds, Streak, Fallback & Zero-Subprocess ---

    def test_02_quiescence_gate_thresholds_and_fallback(self) -> None:
        samples = iter(
            [
                {"cpu_pct": 18.0, "disk_queue": 1.5, "user_idle_s": 5.0},  # disk busy
                {"cpu_pct": 31.0, "disk_queue": 0.2, "user_idle_s": 5.0},  # cpu busy
                {"cpu_pct": 14.0, "disk_queue": 0.4, "user_idle_s": 5.0},  # quiet #1 (stabilizing)
                {"cpu_pct": 12.0, "disk_queue": 0.1, "user_idle_s": 5.0},  # quiet #2 -> OPEN
                {"cpu_pct": 40.0, "disk_queue": 0.0, "user_idle_s": 5.0},  # spike resets streak
            ]
        )
        gate = QuiescenceGate(
            max_disk_queue=1.0,
            max_cpu_pct=25.0,
            consecutive_samples=2,
            sample_fn=lambda: next(samples),
        )
        r1 = gate.check()
        self.assertFalse(r1["quiet"])
        self.assertFalse(r1["disk_ok"])
        self.assertEqual(r1["streak"], 0)

        r2 = gate.check()
        self.assertFalse(r2["quiet"])
        self.assertFalse(r2["cpu_ok"])
        self.assertEqual(r2["streak"], 0)

        r3 = gate.check()
        self.assertTrue(r3["instant_quiet"])
        self.assertFalse(r3["quiet"])
        self.assertEqual(r3["streak"], 1)

        r4 = gate.check()
        self.assertTrue(r4["quiet"])
        self.assertEqual(r4["streak"], 2)

        r5 = gate.check()
        self.assertFalse(r5["quiet"])
        self.assertEqual(r5["streak"], 0)

        # Unmeasured disk queue: unset stays distinct from zero
        gate_fb = QuiescenceGate(
            consecutive_samples=1,
            allow_unmeasured_disk_fallback=True,
            sample_fn=lambda: {
                "cpu_pct": 9.5,
                "disk_queue": None,
                "disk_queue_measured": False,
                "disk_queue_source": "unavailable",
            },
        )
        rfb = gate_fb.check()
        self.assertTrue(rfb["quiet"])
        self.assertTrue(rfb["degraded_disk_probe"])
        self.assertIsNone(rfb["snapshot"]["disk_queue"])

        gate_strict = QuiescenceGate(
            consecutive_samples=1,
            allow_unmeasured_disk_fallback=False,
            sample_fn=lambda: {
                "cpu_pct": 9.5,
                "disk_queue": None,
                "disk_queue_measured": False,
                "disk_queue_source": "unavailable",
            },
        )
        rstrict = gate_strict.check()
        self.assertFalse(rstrict["quiet"])
        self.assertFalse(rstrict["disk_ok"])
        self.assertIn("disk_queue_unmeasured", rstrict["reasons"])

    # --- 3. IOCTL_DISK_PERFORMANCE Binary Struct & Linux /proc/diskstats ---

    def test_03_disk_performance_struct_and_linux_diskstats(self) -> None:
        mgr_bytes = "PARTMGR".encode("utf-16-le").ljust(16, b"\x00")
        raw = struct.pack(
            "<5q4IqI16s",
            22_000_000_000,  # BytesRead
            15_000_000_000,  # BytesWritten
            123456,          # ReadTime
            654321,          # WriteTime
            999999,          # IdleTime
            1000,            # ReadCount
            2000,            # WriteCount
            3,               # QueueDepth
            7,               # SplitCount
            5555555,         # QueryTime
            1,               # StorageDeviceNumber
            mgr_bytes,       # StorageManagerName[8]
        )
        parsed = parse_disk_performance_buffer(raw)
        self.assertTrue(parsed["measured"])
        self.assertEqual(parsed["bytes_read"], 22_000_000_000)
        self.assertEqual(parsed["bytes_written"], 15_000_000_000)
        self.assertEqual(parsed["queue_depth"], 3)
        self.assertEqual(parsed["storage_device_number"], 1)
        self.assertEqual(parsed["storage_manager_name"], "PARTMGR")

        with self.assertRaises(ValueError):
            parse_disk_performance_buffer(b"too_short")

        diskstats = self.root / "diskstats"
        diskstats.write_text(
            "   8       0 sda 100 0 200 10 50 0 100 5 2 15 15\n"
            "   8       1 sda1 100 0 200 10 50 0 100 5 9 15 15\n"
            " 259       0 nvme0n1 100 0 200 10 50 0 100 5 1 15 15\n"
            " 259       1 nvme0n1p1 100 0 200 10 50 0 100 5 7 15 15\n"
            "   7       0 loop0 0 0 0 0 0 0 0 0 5 0 0\n",
            encoding="utf-8",
        )
        self.assertEqual(probe_linux_disk_queue(str(diskstats)), 3.0)

    # --- 4. BootWaveManifest Default Recipes & JSON Persistence ---

    def test_04_boot_wave_manifest_recipes_and_persistence(self) -> None:
        m = BootWaveManifest.default_win_desktop_manifest()
        self.assertFalse(m.auto_activated, "Law 6 requires auto_activated=False by default")

        w0 = {s.name for s in m.services_for_wave(0)}
        self.assertTrue({"unikey", "tailscale", "chimera-anchor"}.issubset(w0))

        w1 = {s.name: s for s in m.services_for_wave(1)}
        self.assertIn("local-relay", w1)
        self.assertTrue(w1["local-relay"].dev_drive_preferred)

        w2 = {s.name: s for s in m.services_for_wave(2)}
        self.assertEqual(w2["ricoh-office-dispatch"].listen_port, 8463)
        self.assertEqual(w2["ricoh-print-dashboard"].listen_port, 8766)
        self.assertEqual(w2["lavitak-websk"].listen_port, 8780)
        self.assertIn("sta-hr-gateway", w2)
        self.assertEqual(w2["windows-mcp"].listen_port, 8000)

        w3 = {s.name: s for s in m.services_for_wave(3)}
        self.assertIn("onedrive-sync", w3)
        self.assertGreaterEqual(w3["onedrive-sync"].min_user_idle_s, 120.0)

        out_path = self.root / "boot_waves.json"
        m.save(out_path)
        reloaded = BootWaveManifest.load(out_path)
        self.assertEqual(m.manifest_sha256(), reloaded.manifest_sha256())

    # --- 5. ChronoStaggerConductor Wave Gating & Law-6 Defaults ---

    def test_05_chrono_stagger_wave_gating_and_law6_dry_run(self) -> None:
        state = {"cpu_pct": 52.0, "disk_queue": 3.4, "user_idle_s": 5.0}
        gate = QuiescenceGate(
            max_disk_queue=1.0,
            max_cpu_pct=25.0,
            consecutive_samples=1,
            sample_fn=lambda: dict(state),
        )
        launched: list[str] = []

        def _fake_launch(spec: WaveServiceSpec) -> dict:
            launched.append(spec.name)
            return {"name": spec.name, "action": "mock_launched", "launched": True}

        # Default auto_activated=False -> zero side effects
        cond_default = ChronoStaggerConductor(gate=gate, launcher_fn=_fake_launch)
        self.assertFalse(cond_default.auto_activated)
        dry = cond_default.run_orchestration(waves=(0, 1, 2, 3))
        self.assertTrue(dry["dry_run"])
        self.assertEqual(launched, [])

        # Explicit auto_activated=True -> Wave 0 admitted even when busy, Waves 1 & 3 deferred
        cond = ChronoStaggerConductor(gate=gate, auto_activated=True, launcher_fn=_fake_launch)
        try:
            r0 = cond.step_wave(0)
            self.assertTrue(r0["admitted"])
            self.assertIn("chimera-anchor", launched)

            r1_busy = cond.step_wave(1)
            self.assertFalse(r1_busy["admitted"])
            self.assertEqual(r1_busy["status"], "deferred_quiescence")
            self.assertNotIn("local-relay", launched)

            # Host settles, but user is still active (idle=15s < 120s)
            state.update({"cpu_pct": 9.0, "disk_queue": 0.2, "user_idle_s": 15.0})
            r1_quiet = cond.step_wave(1)
            self.assertTrue(r1_quiet["admitted"])
            self.assertIn("local-relay", launched)

            r3_active = cond.step_wave(3)
            self.assertFalse(r3_active["admitted"])
            self.assertEqual(r3_active["status"], "deferred_quiescence")
            self.assertNotIn("onedrive-sync", launched)

            # User goes idle >= 180s -> Wave 3 admitted!
            state.update({"cpu_pct": 6.0, "disk_queue": 0.0, "user_idle_s": 210.0})
            r3_idle = cond.step_wave(3)
            self.assertTrue(r3_idle["admitted"])
            self.assertIn("onedrive-sync", launched)
            self.assertIn("google-drive-fs", launched)
        finally:
            cond.close()

    # --- 6. Real Localhost TCP SocketActivationProxy Wake + Proxy + Idle Sleep ---

    def test_06_real_tcp_socket_activation_wake_roundtrip_and_idle_sleep(self) -> None:
        backend_port = _free_port()
        holder: dict[str, object] = {"srv": None, "starts": 0, "stops": 0}

        class _GhostBackend(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"ok": True, "service": "lavitak-websk", "path": self.path}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args) -> None:
                return

        def _start_backend() -> bool:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", backend_port), _GhostBackend)
            holder["srv"] = srv
            holder["starts"] = int(holder["starts"]) + 1
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return True

        def _stop_backend() -> None:
            srv = holder.get("srv")
            holder["srv"] = None
            holder["stops"] = int(holder["stops"]) + 1
            if srv is not None:
                srv.shutdown()
                srv.server_close()

        manifest = BootWaveManifest(
            auto_activated=True,
            services=[
                WaveServiceSpec(
                    name="lavitak-websk",
                    wave=2,
                    kind="ghost_port",
                    listen_port=0,
                    backend_port=backend_port,
                    idle_timeout_s=0.4,
                    wake_timeout_s=4.0,
                )
            ],
        )
        conductor = ChronoStaggerConductor(manifest=manifest, auto_activated=True)
        conductor.register_ghost_hooks(
            "lavitak-websk",
            start_backend_fn=_start_backend,
            stop_backend_fn=_stop_backend,
        )
        try:
            arm = conductor.step_wave(2)
            self.assertTrue(arm["admitted"])
            listen_port = arm["services"][0]["listen_port"]
            self.assertGreater(listen_port, 0)

            # Before first request: 0 backend running!
            st0 = conductor.ghost_registry.status()
            self.assertEqual(st0["awake_backends"], 0)
            self.assertEqual(st0["sleeping_backends"], 1)
            self.assertEqual(holder["starts"], 0)

            # First real TCP/HTTP request wakes backend and proxies response cleanly
            code, payload = _http_get_json(f"http://127.0.0.1:{listen_port}/api/ping")
            self.assertEqual(code, 200)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["service"], "lavitak-websk")
            self.assertEqual(payload["path"], "/api/ping")
            self.assertEqual(holder["starts"], 1)
            self.assertEqual(conductor.ghost_registry.status()["services"]["lavitak-websk"]["wakes"], 1)

            # Wait past idle_timeout_s -> idle reaper shuts backend back down to 0
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                st = conductor.ghost_registry.status()["services"]["lavitak-websk"]
                if not st["backend_awake"] and st["sleeps"] >= 1:
                    break
                time.sleep(0.1)
            st_final = conductor.ghost_registry.status()["services"]["lavitak-websk"]
            self.assertFalse(st_final["backend_awake"])
            self.assertGreaterEqual(st_final["sleeps"], 1)
            self.assertGreaterEqual(holder["stops"], 1)
        finally:
            conductor.close()

    def test_06b_subprocess_ghost_port_wake_and_reap(self) -> None:
        backend_port = _free_port()
        server_code = (
            "import http.server, sys\n"
            "port = int(sys.argv[1])\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "  def do_GET(self):\n"
            "    b = b'{\"ok\":true,\"proc\":\"child\"}'\n"
            "    self.send_response(200)\n"
            "    self.send_header('Content-Type','application/json')\n"
            "    self.send_header('Content-Length', str(len(b)))\n"
            "    self.end_headers()\n"
            "    self.wfile.write(b)\n"
            "  def log_message(self, *a): return\n"
            "http.server.ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()\n"
        )
        reg = GhostPortRegistry()
        spec = WaveServiceSpec(
            name="subproc-echo",
            wave=2,
            kind="ghost_port",
            command=[sys.executable, "-c", server_code, str(backend_port)],
            listen_port=0,
            backend_port=backend_port,
            idle_timeout_s=0.45,
            wake_timeout_s=5.0,
        )
        try:
            info = reg.register(spec, auto_start=True)
            listen_port = info["listen_port"]
            self.assertGreater(listen_port, 0)
            code, payload = _http_get_json(f"http://127.0.0.1:{listen_port}/check")
            self.assertEqual(code, 200)
            self.assertEqual(payload["proc"], "child")

            # Confirm idle reaper terminates subprocess cleanly
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                st = reg.status()["services"]["subproc-echo"]
                if not st["backend_awake"] and st["sleeps"] >= 1:
                    break
                time.sleep(0.1)
            st_end = reg.status()["services"]["subproc-echo"]
            self.assertFalse(st_end["backend_awake"])
            self.assertGreaterEqual(st_end["sleeps"], 1)
        finally:
            reg.close()

    # --- 7. .antigravityignore & Constitutional AST Audit (Law 2 + Zero-Popup) ---

    def test_07_antigravityignore_and_constitutional_ast_audit(self) -> None:
        ig_path = REPO_ROOT / ".antigravityignore"
        self.assertTrue(ig_path.exists(), ".antigravityignore must exist at repo root")
        rules = {
            ln.strip()
            for ln in ig_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
        for required in (
            "tasks/*.json",
            "tasks/*.xml",
            "tasks/*.jsonl",
            "tasks/*.zip",
            "tasks/*.pdf",
            ".chimera_cold_backing/",
        ):
            self.assertIn(required, rules)
        self.assertNotIn("tasks/lessons.md", rules)
        self.assertNotIn("tasks/", rules)

        # Verify Law 2 (no choking APIs) and Zero-Console-Popup (creationflags on every subprocess call)
        forbidden_tokens = (
            "NtSuspendProcess",
            "EmptyWorkingSet",
            "PROCTHROTTLEMAX",
            "SetProcessAffinityMask",
        )
        for src_path in (
            REPO_ROOT / "chimera_tp" / "platform" / "boot_conductor.py",
            TRIAGE_SCRIPT,
        ):
            src = src_path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(src_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute) and node.func.attr in ("Popen", "run", "check_output", "call"):
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                            kw_names = {kw.arg for kw in node.keywords}
                            self.assertIn(
                                "creationflags",
                                kw_names,
                                f"{src_path.name}:{node.lineno} subprocess.{node.func.attr} missing creationflags",
                            )
                    if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_tokens:
                        self.fail(f"Forbidden Law-2 call {node.func.attr} in {src_path.name}:{node.lineno}")

    # --- 8. chimera_host_triage.py --dry-run CLI + Atomic Rollback Manifest Round-Trip ---

    def test_08_host_triage_cli_dry_run_and_rollback_roundtrip(self) -> None:
        backup_dir = self.root / "backups-\u1ebf"
        baseline_out = self.root / "baseline.json"
        ps1_out = self.root / "apply_elevated.ps1"
        pipe_env = {**os.environ, "PYTHONIOENCODING": "ascii"}

        proc = subprocess.run(
            [
                sys.executable,
                str(TRIAGE_SCRIPT),
                "--dry-run",
                "--backup-dir",
                str(backup_dir),
                "--baseline-out",
                str(baseline_out),
                "--ps1-out",
                str(ps1_out),
                "--json",
                "--skip-schtasks",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=pipe_env,
            timeout=20.0,
            creationflags=_WIN_CREATE_NO_WINDOW,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(report["applied_records"], [])

        # Baseline schema completeness
        baseline = report["baseline"]
        for key in (
            "cpu_and_memory",
            "disk_performance",
            "processes",
            "startup_approved",
            "scheduled_tasks",
            "non_ms_auto_services",
            "search_indexer_e_rules",
            "antigravity_ignore",
        ):
            self.assertIn(key, baseline)
        self.assertTrue(baseline["antigravity_ignore"]["compliant"])

        # Atomic manifest and standalone outputs exist
        manifest_path = Path(report["manifest"]["manifest_path"])
        self.assertTrue(manifest_path.exists())
        self.assertTrue(manifest_path.name.startswith("host_triage_backup_"))
        self.assertTrue(baseline_out.exists())
        self.assertTrue(ps1_out.exists())

        ps1_text = ps1_out.read_text(encoding="utf-8")
        self.assertIn("#Requires -RunAsAdministrator", ps1_text)
        self.assertIn("Include -Value 0", ps1_text)
        self.assertIn("'BkavCA Token Manager'", ps1_text)
        # CLI output follows the observed host, not a fixed list of installed services.
        svc_line = next(ln for ln in ps1_text.splitlines() if ln.startswith("$targetServices ="))
        planned_names = [
            action["service_name"]
            for action in report["plan"]["admin_only_actions"]
            if action["kind"] == "windows_service_start_mode"
        ]
        self.assertEqual(svc_line, "$targetServices = @(" + ", ".join(repr(n) for n in planned_names) + ")")
        self.assertNotIn("'Tailscale'", svc_line)
        self.assertNotIn("'WinDefend'", svc_line)

        # CLI --rollback on dry-run manifest validates SHA-256 and exits 0 cleanly
        rb_cli = subprocess.run(
            [sys.executable, str(TRIAGE_SCRIPT), "--rollback", str(manifest_path), "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=pipe_env,
            timeout=15.0,
            creationflags=_WIN_CREATE_NO_WINDOW,
        )
        self.assertEqual(rb_cli.returncode, 0, msg=rb_cli.stderr)
        rb_json = json.loads(rb_cli.stdout)
        self.assertTrue(rb_json["ok"])
        self.assertEqual(rb_json["restored_count"], 0)

        # End-to-end safe-apply + rollback round-trip using mock registry + temp repo
        mod = _load_triage_module()
        fake_repo = self.root / "fake_repo"
        fake_repo.mkdir()
        (fake_repo / ".antigravityignore").write_text("# initial\ntasks/*.json\n", encoding="utf-8")

        subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
        enabled_bytes = bytes.fromhex("020000000000000000000000")
        store = _InMemoryStartupStore(
            {
                ("HKCU", subkey, "GoogleUpdaterTaskUser149.0.7814.0"): enabled_bytes,
                ("HKCU", subkey, "GoogleUpdaterTaskUser152.0.7933.0"): enabled_bytes,
            }
        )
        synthetic_baseline = {
            "antigravity_ignore": mod.probe_antigravity_ignore(fake_repo),
            "startup_approved": {
                "trees": {
                    f"HKCU\\{subkey}": {
                        "measured": True,
                        "entries": {
                            "GoogleUpdaterTaskUser149.0.7814.0": mod.decode_startup_approved_bytes(enabled_bytes),
                            "GoogleUpdaterTaskUser152.0.7933.0": mod.decode_startup_approved_bytes(enabled_bytes),
                        },
                    }
                }
            },
            "search_indexer_e_rules": {"e_drive_rules": []},
            "non_ms_auto_services": {
                "target_services": {
                    "MuMuPlayerRemoteService": {"start": 2},
                    "FirebirdGuardianDefaultInstance": {"start": 3},
                    "Tailscale": {"start": 2},
                    "WinDefend": {"start": 2},
                },
            },
            "scheduled_tasks": {"matched_duplicate_targets": []},
        }
        plan = mod.build_triage_plan(synthetic_baseline, repo_root=fake_repo)
        self.assertEqual(len(plan["safe_user_actions"]), 2)
        fixture_apply, _ = mod.render_elevated_powershell_scripts(plan)
        fixture_services = next(ln for ln in fixture_apply.splitlines() if ln.startswith("$targetServices ="))
        self.assertIn("'MuMuPlayerRemoteService'", fixture_services)
        self.assertNotIn("'FirebirdGuardianDefaultInstance'", fixture_services)
        self.assertNotIn("'Tailscale'", fixture_services)
        self.assertNotIn("'WinDefend'", fixture_services)
        apply_ps1, rollback_ps1 = mod.render_elevated_powershell_scripts(plan)

        applied = mod.apply_safe_actions(plan, registry_store=store)
        self.assertEqual(len(applied), 2)
        self.assertTrue(all(rec["applied"] for rec in applied))
        # Older updater disabled (0x03), newer updater untouched (0x02)
        self.assertEqual(store.read_binary("HKCU", subkey, "GoogleUpdaterTaskUser149.0.7814.0")[0], 0x03)
        self.assertEqual(store.read_binary("HKCU", subkey, "GoogleUpdaterTaskUser152.0.7933.0")[0], 0x02)
        self.assertTrue(mod.probe_antigravity_ignore(fake_repo)["compliant"])

        m_meta = mod.write_rollback_manifest(
            backup_dir=backup_dir,
            mode="apply_safe",
            baseline=synthetic_baseline,
            plan=plan,
            applied_records=applied,
            elevated_apply_ps1=apply_ps1,
            elevated_rollback_ps1=rollback_ps1,
        )
        rb_res = mod.rollback_from_manifest(m_meta["manifest_path"], registry_store=store)
        self.assertTrue(rb_res["ok"])
        self.assertEqual(rb_res["restored_count"], 2)
        # Bit-for-bit restoration verified!
        self.assertEqual(store.read_binary("HKCU", subkey, "GoogleUpdaterTaskUser149.0.7814.0"), enabled_bytes)
        self.assertEqual(
            (fake_repo / ".antigravityignore").read_text(encoding="utf-8"),
            "# initial\ntasks/*.json\n",
        )

        # Tampered manifest must fail SHA-256 verification
        tampered = Path(m_meta["manifest_path"])
        raw_obj = json.loads(tampered.read_text(encoding="utf-8"))
        raw_obj["mode"] = "tampered"
        tampered.write_text(json.dumps(raw_obj), encoding="utf-8")
        with self.assertRaises(ValueError):
            mod.rollback_from_manifest(tampered, registry_store=store)


if __name__ == "__main__":
    unittest.main()
