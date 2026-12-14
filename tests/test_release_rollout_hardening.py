"""Isolated unit tests for RC2 release rollout hardening (100% stdlib unittest + pytest compatible):

1. ReleaseConductor native sidecar preservation (`_chimera_core`, `_axiom_numeric`,
   `axiom_reactor.ptx`, `chimera_genesis.py`, `bin/chimera-hook*`), cross-OS rejection,
   SHA-256 receipts, and `stage_from_wheel()` integrity/security/standby gates.
2. `scripts/chimera_release_watcher.py` proxy-immune loopback probes, strict Law-6/7
   health gates (exact 6 MCP tools, RSS < 80 MiB, Windows session parity), Linux
   systemd drop-in conflict detection & safe superseding, `98-compact-index.conf`,
   `.pyc` precompilation, Windows ScheduledTask script quoting + `PT0S`, and `--audit-only`.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from chimera_tp.omega_spine import release_conductor as rc_mod
from chimera_tp.omega_spine.release_conductor import ReleaseConductor

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WATCHER_PATH = _REPO_ROOT / "scripts" / "chimera_release_watcher.py"


def _load_watcher_module():
    spec = importlib.util.spec_from_file_location("chimera_release_watcher_under_test", _WATCHER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _host_suffix() -> str:
    return ".dll" if os.name == "nt" else ".so"


def _foreign_suffix() -> str:
    return ".so" if os.name == "nt" else ".dll"


def _host_hook_name() -> str:
    return "chimera-hook.exe" if os.name == "nt" else "chimera-hook"


def _foreign_hook_name() -> str:
    return "chimera-hook" if os.name == "nt" else "chimera-hook.exe"


def _host_wheel_tag() -> str:
    return "py3-none-win_amd64" if os.name == "nt" else "py3-none-linux_x86_64"


def _foreign_wheel_tag() -> str:
    return "py3-none-linux_x86_64" if os.name == "nt" else "py3-none-win_amd64"


def _make_full_source_tree(base: Path, *, mcp_tools_count: int = 6, include_both_os_bins: bool = True) -> Path:
    src = base / "src_repo"
    osp = src / "chimera_tp" / "omega_spine"
    frontier = src / "chimera_tp" / "platform" / "frontier"
    bin_dir = src / "bin"
    osp.mkdir(parents=True, exist_ok=True)
    frontier.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)

    (src / "chimera_tp" / "__init__.py").write_text('__version__ = "18.0.0"\n', encoding="utf-8")
    (src / "chimera_tp" / "platform" / "__init__.py").write_text("", encoding="utf-8")
    (frontier / "__init__.py").write_text("", encoding="utf-8")
    (osp / "__init__.py").write_text("OK = True\n", encoding="utf-8")
    tools_list = ", ".join(f'{{"name": "tool_{i}"}}' for i in range(mcp_tools_count))
    (osp / "streamable_mcp.py").write_text(f"EAGER_SUPER_TOOLS = [{tools_list}]\n", encoding="utf-8")
    (osp / "hook_router.py").write_text("HOOKS = True\n", encoding="utf-8")
    (osp / "release_conductor.py").write_text("RC = True\n", encoding="utf-8")
    (src / "chimera_genesis.py").write_text("def main():\n    return 0\n", encoding="utf-8")

    (frontier / "axiom_reactor.ptx").write_bytes(b".version 7.0\n.target sm_75\n")
    (src / "chimera_tp" / f"_chimera_core{_host_suffix()}").write_bytes(b"HOST_CORE_BIN_V2")
    (frontier / f"_axiom_numeric{_host_suffix()}").write_bytes(b"HOST_AXIOM_BIN_V2")
    (bin_dir / _host_hook_name()).write_bytes(b"HOST_HOOK_BIN_V2")

    if include_both_os_bins:
        (src / "chimera_tp" / f"_chimera_core{_foreign_suffix()}").write_bytes(b"FOREIGN_CORE_BIN")
        (frontier / f"_axiom_numeric{_foreign_suffix()}").write_bytes(b"FOREIGN_AXIOM_BIN")
        (bin_dir / _foreign_hook_name()).write_bytes(b"FOREIGN_HOOK_BIN")
    return src


def _build_wheel(
    wheel_path: Path,
    *,
    tag: str,
    mcp_tools_count: int = 6,
    native_suffix: str | None = None,
    extra_entries: dict[str, bytes] | None = None,
    symlink_entry: str | None = None,
    include_genesis: bool = True,
) -> tuple[Path, str]:
    tools_list = ", ".join(f'{{"name": "tool_{i}"}}' for i in range(mcp_tools_count))
    files: dict[str, bytes] = {
        "chimera_tp/__init__.py": b'__version__ = "18.0.0"\n',
        "chimera_tp/omega_spine/__init__.py": b"OK = True\n",
        "chimera_tp/omega_spine/streamable_mcp.py": f"EAGER_SUPER_TOOLS = [{tools_list}]\n".encode("utf-8"),
        "chimera_tp/omega_spine/hook_router.py": b"HOOKS = True\n",
        "chimera_tp/omega_spine/release_conductor.py": b"RC = True\n",
        "chimera_tp/platform/__init__.py": b"",
        "chimera_tp/platform/frontier/__init__.py": b"",
        "chimera_tp/platform/frontier/axiom_reactor.ptx": b".version 7.0\n.target sm_75\n// wheel ptx\n",
        "chimera_tp-18.0.0.dist-info/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: unittest\nRoot-Is-Purelib: false\n"
            f"Tag: {tag}\n"
        ).encode("utf-8"),
        "chimera_tp-18.0.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: chimera-tp\nVersion: 18.0.0\n",
    }
    if include_genesis:
        files["chimera_genesis.py"] = b"GENESIS_WHEEL = True\n"
    if native_suffix:
        files[f"chimera_tp/_chimera_core{native_suffix}"] = b"WHEEL_CORE_NEW_BYTES"
        files[f"chimera_tp/platform/frontier/_axiom_numeric{native_suffix}"] = b"WHEEL_AXIOM_NEW_BYTES"
    if extra_entries:
        files.update(extra_entries)

    wheel_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in files.items():
            zf.writestr(arcname, content)
        if symlink_entry is not None:
            zi = zipfile.ZipInfo(symlink_entry)
            zi.create_system = 3  # Unix
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, b"/etc/passwd")

    return wheel_path, _sha256(wheel_path.read_bytes())


class _MockDaemonServer:
    """Ephemeral local HTTP server simulating `/.well-known/chimera.json` and `POST /mcp`."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/.well-known/chimera.json":
                    body = json.dumps(outer.state["well_known"]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                ln = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(ln)
                if self.path == "/mcp":
                    n = int(outer.state["mcp_tools_count"])
                    resp = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": f"t{i}"} for i in range(n)]}}
                    body = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, *_args):
                pass

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> "_MockDaemonServer":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._srv.shutdown()
        self._srv.server_close()


class TestReleaseRolloutHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="chimera-rollout-hardening-")
        self.tmp_path = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    # ------------------------------------------------------------------
    # 1. ReleaseConductor tests (directory, pack/receive, stage_from_wheel)
    # ------------------------------------------------------------------

    def test_stage_release_copies_host_sidecars_ptx_genesis_and_filters_cross_os(self) -> None:
        src = _make_full_source_tree(self.tmp_path, include_both_os_bins=True)
        rel_root = self.tmp_path / "releases"
        rc = ReleaseConductor(releases_root=rel_root)

        res = rc.stage_release(src, epoch="rc2_dir_stage", verify=True, write_desired=False)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["has_chimera_genesis"])
        self.assertEqual(res["verify"]["mcp_tools_count"], 6)

        staged = rel_root / "rc2_dir_stage"
        host_core = f"chimera_tp/_chimera_core{_host_suffix()}"
        host_axiom = f"chimera_tp/platform/frontier/_axiom_numeric{_host_suffix()}"
        ptx_rel = "chimera_tp/platform/frontier/axiom_reactor.ptx"
        hook_rel = f"bin/{_host_hook_name()}"

        for rel in (host_core, host_axiom, ptx_rel, "chimera_genesis.py", hook_rel):
            fp = staged / rel
            self.assertTrue(fp.is_file(), f"Missing expected staged artifact: {rel}")
            self.assertEqual(res["binary_sha256"][rel], _sha256(fp.read_bytes()))

        # Foreign-OS binaries MUST NEVER be copied!
        self.assertFalse((staged / f"chimera_tp/_chimera_core{_foreign_suffix()}").exists())
        self.assertFalse((staged / f"chimera_tp/platform/frontier/_axiom_numeric{_foreign_suffix()}").exists())
        self.assertFalse((staged / f"bin/{_foreign_hook_name()}").exists())

        manifest = json.loads((staged / "RELEASE_MANIFEST.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["binary_sha256"], res["binary_sha256"])
        self.assertTrue(manifest["has_chimera_genesis"])

    def test_pack_and_receive_release_preserves_host_sidecars_ptx_and_genesis(self) -> None:
        src = _make_full_source_tree(self.tmp_path, include_both_os_bins=True)
        sender_root = self.tmp_path / "sender_rel"
        receiver_root = self.tmp_path / "receiver_rel"

        donor = receiver_root / "prev_active"
        (donor / "chimera_tp" / "platform" / "frontier").mkdir(parents=True)
        (donor / "bin").mkdir(parents=True)
        host_core_bytes = b"DONOR_HOST_CORE"
        host_axiom_bytes = b"DONOR_HOST_AXIOM"
        host_hook_bytes = b"DONOR_HOST_HOOK"
        (donor / "chimera_tp" / f"_chimera_core{_host_suffix()}").write_bytes(host_core_bytes)
        (donor / "chimera_tp" / "platform" / "frontier" / f"_axiom_numeric{_host_suffix()}").write_bytes(host_axiom_bytes)
        (donor / "bin" / _host_hook_name()).write_bytes(host_hook_bytes)
        (donor / "chimera_tp" / "platform" / "frontier" / f"_axiom_numeric{_foreign_suffix()}").write_bytes(b"STRAY_FOREIGN")

        sender_rc = ReleaseConductor(releases_root=sender_root)
        recv_rc = ReleaseConductor(releases_root=receiver_root, active_release_dir=donor)

        staged = sender_rc.stage_release(src, epoch="rc2_wire_01", verify=True)
        self.assertTrue(staged["ok"], staged)

        wire = sender_rc.pack_release_payload("rc2_wire_01")
        self.assertTrue(wire["has_chimera_genesis"])
        self.assertIn("chimera_genesis.py", wire["packed_artifacts_sha256"])
        self.assertIn("chimera_tp/platform/frontier/axiom_reactor.ptx", wire["packed_artifacts_sha256"])

        recv = recv_rc.receive_release(wire)
        self.assertTrue(recv["ok"], recv)
        self.assertTrue(recv["has_chimera_genesis"])

        host_core_rel = f"chimera_tp/_chimera_core{_host_suffix()}"
        host_axiom_rel = f"chimera_tp/platform/frontier/_axiom_numeric{_host_suffix()}"
        hook_rel = f"bin/{_host_hook_name()}"
        self.assertIn(host_core_rel, recv["preserved_binaries"])
        self.assertIn(host_axiom_rel, recv["preserved_binaries"])
        self.assertIn(hook_rel, recv["preserved_binaries"])
        self.assertEqual(recv["preserved_binary_sha256"][host_core_rel], _sha256(host_core_bytes))
        self.assertEqual(recv["preserved_binary_sha256"][host_axiom_rel], _sha256(host_axiom_bytes))
        self.assertEqual(recv["preserved_binary_sha256"][hook_rel], _sha256(host_hook_bytes))

        dest = receiver_root / "rc2_wire_01"
        self.assertTrue((dest / "chimera_genesis.py").is_file())
        self.assertTrue((dest / "chimera_tp" / "platform" / "frontier" / "axiom_reactor.ptx").is_file())
        self.assertFalse((dest / "chimera_tp" / "platform" / "frontier" / f"_axiom_numeric{_foreign_suffix()}").exists())

        # Crafted archive attempting to drop a foreign-OS binary MUST be rejected
        bad_buf = io.BytesIO()
        with tarfile.open(fileobj=bad_buf, mode="w:gz") as tf:
            data = b"FOREIGN_PAYLOAD"
            ti = tarfile.TarInfo(f"chimera_tp/platform/frontier/_axiom_numeric{_foreign_suffix()}")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        bad_bytes = bad_buf.getvalue()

        bad_recv = recv_rc.receive_release({
            "epoch": "bad_cross_os",
            "archive_sha256": _sha256(bad_bytes),
            "archive_b64": base64.b64encode(bad_bytes).decode("ascii"),
        })
        self.assertFalse(bad_recv["ok"])
        self.assertIn("Cross-OS native binary", bad_recv["error"])

    def test_stage_from_wheel_success_pyc_donor_hook_and_receipts(self) -> None:
        rel_root = self.tmp_path / "releases"
        donor = rel_root / "trust_shield_prev"
        (donor / "chimera_tp").mkdir(parents=True)
        (donor / "bin").mkdir(parents=True)
        (donor / "chimera_tp" / f"_chimera_core{_host_suffix()}").write_bytes(b"OLD_DONOR_CORE_SHOULD_NOT_OVERWRITE")
        donor_hook_bytes = b"DONOR_HOOK_KEEP_ME"
        (donor / "bin" / _host_hook_name()).write_bytes(donor_hook_bytes)

        whl_path, whl_sha = _build_wheel(
            self.tmp_path / f"chimera_tp-18.0.0-{_host_wheel_tag()}.whl",
            tag=_host_wheel_tag(),
            mcp_tools_count=6,
            native_suffix=_host_suffix(),
        )

        rc = ReleaseConductor(releases_root=rel_root, active_release_dir=donor)
        res = rc.stage_from_wheel(
            whl_path,
            epoch="axiom_rc2_001",
            expected_sha256=whl_sha.upper(),
            verify=True,
            write_desired=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["epoch"], "axiom_rc2_001")
        self.assertEqual(res["wheel_sha256"], whl_sha)
        self.assertTrue(res["pyc_compiled"])
        self.assertTrue(res["has_chimera_genesis"])
        self.assertEqual(res["verify"]["mcp_tools_count"], 6)

        staged = rel_root / "axiom_rc2_001"
        core_fp = staged / "chimera_tp" / f"_chimera_core{_host_suffix()}"
        axiom_fp = staged / "chimera_tp" / "platform" / "frontier" / f"_axiom_numeric{_host_suffix()}"
        ptx_fp = staged / "chimera_tp" / "platform" / "frontier" / "axiom_reactor.ptx"
        genesis_fp = staged / "chimera_genesis.py"
        hook_fp = staged / "bin" / _host_hook_name()

        self.assertEqual(core_fp.read_bytes(), b"WHEEL_CORE_NEW_BYTES")
        self.assertEqual(axiom_fp.read_bytes(), b"WHEEL_AXIOM_NEW_BYTES")
        self.assertTrue(ptx_fp.is_file())
        self.assertTrue(genesis_fp.is_file())
        self.assertEqual(hook_fp.read_bytes(), donor_hook_bytes)
        self.assertIn(f"bin/{_host_hook_name()}", res["preserved_binaries"])
        self.assertEqual(res["binary_sha256"][f"chimera_tp/_chimera_core{_host_suffix()}"], _sha256(b"WHEEL_CORE_NEW_BYTES"))
        self.assertEqual(
            res["binary_sha256"][f"chimera_tp/platform/frontier/_axiom_numeric{_host_suffix()}"],
            _sha256(b"WHEEL_AXIOM_NEW_BYTES"),
        )
        self.assertEqual(res["binary_sha256"]["chimera_genesis.py"], _sha256(genesis_fp.read_bytes()))

        pyc_files = list((staged / "chimera_tp").rglob("*.pyc"))
        self.assertGreaterEqual(len(pyc_files), 4)

        desired = json.loads(rc.desired_manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(desired["epoch"], "axiom_rc2_001")
        self.assertEqual(desired["rollback_epoch"], "trust_shield_prev")

    def test_stage_from_wheel_rejects_bad_sha_cross_os_traversal_symlink_and_bad_mcp(self) -> None:
        rel_root = self.tmp_path / "releases"
        rc = ReleaseConductor(releases_root=rel_root)

        # 1. SHA-256 mismatch
        good_whl, _ = _build_wheel(
            self.tmp_path / f"good-{_host_wheel_tag()}.whl",
            tag=_host_wheel_tag(),
            native_suffix=_host_suffix(),
        )
        r_sha = rc.stage_from_wheel(good_whl, epoch="bad_sha", expected_sha256="0" * 64)
        self.assertFalse(r_sha["ok"])
        self.assertEqual(r_sha["error"], "wheel_sha256_mismatch")
        self.assertFalse((rel_root / "bad_sha").exists())

        # 2. Foreign platform tag rejected
        foreign_tag_whl, _ = _build_wheel(
            self.tmp_path / f"foreign-{_foreign_wheel_tag()}.whl",
            tag=_foreign_wheel_tag(),
            native_suffix=None,
        )
        r_tag = rc.stage_from_wheel(foreign_tag_whl, epoch="bad_tag")
        self.assertFalse(r_tag["ok"])
        self.assertIn("Incompatible wheel platform tag", r_tag["error"])
        self.assertFalse((rel_root / "bad_tag").exists())

        # 3. Cross-OS native binary smuggled inside pure `py3-none-any` wheel rejected
        smuggled_whl, _ = _build_wheel(
            self.tmp_path / "smuggled-py3-none-any.whl",
            tag="py3-none-any",
            native_suffix=_foreign_suffix(),
        )
        r_cross = rc.stage_from_wheel(smuggled_whl, epoch="bad_cross_bin")
        self.assertFalse(r_cross["ok"])
        self.assertIn("Cross-OS native binary", r_cross["error"])
        self.assertFalse((rel_root / "bad_cross_bin").exists())

        # 4. Path traversal (`../escape.py` and `chimera_tp/../../escape2.py`) rejected
        trav_whl, _ = _build_wheel(
            self.tmp_path / "trav-py3-none-any.whl",
            tag="py3-none-any",
            extra_entries={"../escape.py": b"print('pwn')\n"},
        )
        r_trav = rc.stage_from_wheel(trav_whl, epoch="bad_trav")
        self.assertFalse(r_trav["ok"])
        self.assertIn("Unsafe wheel member path", r_trav["error"])
        self.assertFalse((rel_root / "bad_trav").exists())
        self.assertFalse((rel_root / "escape.py").exists())

        trav2_whl, _ = _build_wheel(
            self.tmp_path / "trav2-py3-none-any.whl",
            tag="py3-none-any",
            extra_entries={"chimera_tp/../../escape2.py": b"print('pwn2')\n"},
        )
        r_trav2 = rc.stage_from_wheel(trav2_whl, epoch="bad_trav2")
        self.assertFalse(r_trav2["ok"])
        self.assertIn("Unsafe wheel member path", r_trav2["error"])
        self.assertFalse((rel_root / "bad_trav2").exists())

        # 5. Symlink member in wheel rejected
        sym_whl, _ = _build_wheel(
            self.tmp_path / "sym-py3-none-any.whl",
            tag="py3-none-any",
            symlink_entry="chimera_tp/evil_link.py",
        )
        r_sym = rc.stage_from_wheel(sym_whl, epoch="bad_sym")
        self.assertFalse(r_sym["ok"])
        self.assertIn("Unsafe wheel symlink", r_sym["error"])
        self.assertFalse((rel_root / "bad_sym").exists())

        # 6. Broken MCP tool count (7 != 6) rejected BEFORE atomic move into releases_root / epoch
        bad_mcp_whl, _ = _build_wheel(
            self.tmp_path / "bad_mcp-py3-none-any.whl",
            tag="py3-none-any",
            mcp_tools_count=7,
        )
        r_mcp = rc.stage_from_wheel(bad_mcp_whl, epoch="bad_mcp_7", verify=True)
        self.assertFalse(r_mcp["ok"])
        self.assertEqual(r_mcp["error"], "standby_verification_failed")
        self.assertIn("invalid_mcp_tools_count:7", r_mcp["verify"].get("stderr") or "")
        self.assertFalse((rel_root / "bad_mcp_7").exists())

    def test_release_conductor_cross_os_simulation_never_mixes_dll_and_so(self) -> None:
        src = _make_full_source_tree(self.tmp_path, include_both_os_bins=True)

        # Simulate Linux host: MUST copy .so + PTX + chimera_genesis.py + chimera-hook, NEVER .dll/.exe!
        with patch.object(rc_mod, "_host_is_windows", return_value=False):
            linux_root = self.tmp_path / "linux_releases"
            rc_linux = ReleaseConductor(releases_root=linux_root)
            res_l = rc_linux.stage_release(src, epoch="sim_linux_01", verify=True)
            self.assertTrue(res_l["ok"], res_l)
            d_l = linux_root / "sim_linux_01"
            self.assertTrue((d_l / "chimera_tp" / "_chimera_core.so").is_file())
            self.assertTrue((d_l / "chimera_tp" / "platform" / "frontier" / "_axiom_numeric.so").is_file())
            self.assertTrue((d_l / "chimera_tp" / "platform" / "frontier" / "axiom_reactor.ptx").is_file())
            self.assertTrue((d_l / "chimera_genesis.py").is_file())
            self.assertTrue((d_l / "bin" / "chimera-hook").is_file())
            self.assertFalse((d_l / "chimera_tp" / "_chimera_core.dll").exists())
            self.assertFalse((d_l / "chimera_tp" / "platform" / "frontier" / "_axiom_numeric.dll").exists())
            self.assertFalse((d_l / "bin" / "chimera-hook.exe").exists())

        # Simulate Windows host: MUST copy .dll + PTX + chimera_genesis.py + chimera-hook.exe, NEVER .so!
        with patch.object(rc_mod, "_host_is_windows", return_value=True):
            win_root = self.tmp_path / "win_releases"
            rc_win = ReleaseConductor(releases_root=win_root)
            res_w = rc_win.stage_release(src, epoch="sim_win_01", verify=True)
            self.assertTrue(res_w["ok"], res_w)
            d_w = win_root / "sim_win_01"
            self.assertTrue((d_w / "chimera_tp" / "_chimera_core.dll").is_file())
            self.assertTrue((d_w / "chimera_tp" / "platform" / "frontier" / "_axiom_numeric.dll").is_file())
            self.assertTrue((d_w / "chimera_tp" / "platform" / "frontier" / "axiom_reactor.ptx").is_file())
            self.assertTrue((d_w / "chimera_genesis.py").is_file())
            self.assertTrue((d_w / "bin" / "chimera-hook.exe").is_file())
            self.assertFalse((d_w / "chimera_tp" / "_chimera_core.so").exists())
            self.assertFalse((d_w / "chimera_tp" / "platform" / "frontier" / "_axiom_numeric.so").exists())
            self.assertFalse((d_w / "bin" / "chimera-hook").exists())

    # ------------------------------------------------------------------
    # 2. chimera_release_watcher.py tests
    # ------------------------------------------------------------------

    def test_watcher_probe_health_proxy_immune_strict_6_tools_rss_and_session(self) -> None:
        watcher = _load_watcher_module()

        env_override = dict(os.environ)
        env_override["HTTP_PROXY"] = "http://127.0.0.1:9"
        env_override["HTTPS_PROXY"] = "http://127.0.0.1:9"
        env_override.pop("NO_PROXY", None)
        env_override.pop("no_proxy", None)

        state: dict[str, Any] = {
            "well_known": {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": "/opt/chimera/releases/rc2_epoch_ok",
                "zero_weight": {"daemon_ram_mb": 44.25},
            },
            "mcp_tools_count": 6,
        }

        with patch.dict(os.environ, env_override, clear=True), _MockDaemonServer(state) as srv:
            ok, info = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=1.0, poll_interval_s=0.05)
            self.assertTrue(ok, info)
            self.assertEqual(info["mcp_tools"], 6)
            self.assertTrue(info["mcp_tools_ok"])
            self.assertAlmostEqual(info["rss_mib"], 44.25, places=3)
            self.assertTrue(info["rss_ok"])
            if os.name == "nt":
                self.assertIsInstance(info["session_id"], int)
                self.assertIs(info["same_session"], True)

            # Reject 5 MCP tools
            state["mcp_tools_count"] = 5
            ok5, info5 = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.15, poll_interval_s=0.05)
            self.assertFalse(ok5)
            self.assertEqual(info5["mcp_tools"], 5)
            self.assertFalse(info5["mcp_tools_ok"])

            # Reject 7 MCP tools (strict == 6, NOT >= 6!)
            state["mcp_tools_count"] = 7
            ok7, info7 = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.15, poll_interval_s=0.05)
            self.assertFalse(ok7)
            self.assertEqual(info7["mcp_tools"], 7)
            self.assertFalse(info7["mcp_tools_ok"])

            # Restore 6 tools, reject RSS >= 80.0 MiB (zero_weight.daemon_ram_mb)
            state["mcp_tools_count"] = 6
            state["well_known"]["zero_weight"]["daemon_ram_mb"] = 80.0
            ok_rss_eq, info_rss_eq = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.15, poll_interval_s=0.05)
            self.assertFalse(ok_rss_eq)
            self.assertFalse(info_rss_eq["rss_ok"])

            state["well_known"]["zero_weight"]["daemon_ram_mb"] = 86.4
            ok_rss_hi, info_rss_hi = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.15, poll_interval_s=0.05)
            self.assertFalse(ok_rss_hi)
            self.assertFalse(info_rss_hi["rss_ok"])

            # Top-level `rss_mib` fallback when `zero_weight` absent
            state["well_known"] = {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": "/opt/chimera/releases/rc2_epoch_ok",
                "rss_mib": 82.1,
            }
            ok_top_hi, info_top_hi = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.15, poll_interval_s=0.05)
            self.assertFalse(ok_top_hi)
            self.assertFalse(info_top_hi["rss_ok"])

            state["well_known"]["rss_mib"] = 51.5
            ok_top_ok, info_top_ok = watcher._probe_health(srv.url, "rc2_epoch_ok", timeout_s=0.5, poll_interval_s=0.05)
            self.assertTrue(ok_top_ok)
            self.assertAlmostEqual(info_top_ok["rss_mib"], 51.5, places=3)

    def test_watcher_linux_systemd_dropin_audit_supersede_compact_index_and_precompile(self) -> None:
        watcher = _load_watcher_module()

        dropin_dir = self.tmp_path / "systemd_dropins"
        dropin_dir.mkdir()
        (dropin_dir / "10-initial.conf").write_text("[Service]\nWorkingDirectory=/opt/old\n", encoding="utf-8")
        # Later drop-in WITHOUT WorkingDirectory (jemalloc allocator on svhome — MUST NOT be touched!)
        (dropin_dir / "zzzz-svhome-allocator.conf").write_text(
            "[Service]\nEnvironment=LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libjemalloc.so.2\nMemoryHigh=85M\n",
            encoding="utf-8",
        )
        (dropin_dir / "zzzzz-comment-only.conf").write_text(
            "[Service]\n# WorkingDirectory=/commented/out\n",
            encoding="utf-8",
        )
        # Exact svhome live conflict
        (dropin_dir / "zzzzzzzzzz-quota-shield-20261129.conf").write_text(
            "[Service]\nWorkingDirectory=/home/svhome/.local/share/chimera/releases/trust_shield_42e0e2fca059\n",
            encoding="utf-8",
        )

        before = watcher.audit_linux_systemd_dropins(dropin_dir)
        self.assertTrue(before["ok"])
        self.assertFalse(before["clean"])
        self.assertFalse(before["compact_index_cache_configured"])
        self.assertEqual(before["conflicting_working_dir_dropins"], ["zzzzzzzzzz-quota-shield-20261129.conf"])

        rel_dir = self.tmp_path / "releases" / "axiom_rc2_linux"
        (rel_dir / "chimera_tp").mkdir(parents=True)
        (rel_dir / "chimera_tp" / "__init__.py").write_text('__version__ = "18.0.0"\n', encoding="utf-8")
        (rel_dir / "chimera_tp" / "sample_mod.py").write_text("X = 42\n", encoding="utf-8")
        (rel_dir / "chimera_genesis.py").write_text("G = 1\n", encoding="utf-8")

        systemctl_calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            systemctl_calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(watcher.subprocess, "run", side_effect=fake_run):
            applied = watcher._apply_linux_systemd(rel_dir, dropin_dir=dropin_dir)

        self.assertTrue(applied["ok"])
        self.assertTrue(applied["precompiled"])
        self.assertTrue(applied["compact_index_written"])
        self.assertEqual(
            applied["superseded_dropins"],
            [
                {
                    "original": "zzzzzzzzzz-quota-shield-20261129.conf",
                    "renamed_to": "zzzzzzzzzz-quota-shield-20261129.conf.superseded_by_watcher",
                }
            ],
        )
        self.assertEqual(
            systemctl_calls,
            [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "restart", "chimera-hyper-daemon.service"],
            ],
        )

        self.assertFalse((dropin_dir / "zzzzzzzzzz-quota-shield-20261129.conf").exists())
        self.assertTrue((dropin_dir / "zzzzzzzzzz-quota-shield-20261129.conf.superseded_by_watcher").is_file())
        self.assertTrue((dropin_dir / "zzzz-svhome-allocator.conf").is_file())
        self.assertTrue((dropin_dir / "zzzzz-comment-only.conf").is_file())
        self.assertEqual(
            (dropin_dir / "98-compact-index.conf").read_text(encoding="utf-8"),
            "[Service]\nEnvironment=CHIMERA_COMPACT_INDEX_CACHE=1\n",
        )
        self.assertEqual(
            (dropin_dir / "zz-workstation-active-release.conf").read_text(encoding="utf-8"),
            f"[Service]\nWorkingDirectory={rel_dir.as_posix()}\n",
        )
        self.assertGreaterEqual(len(list((rel_dir / "chimera_tp").rglob("*.pyc"))), 2)

        after = watcher.audit_linux_systemd_dropins(dropin_dir)
        self.assertTrue(after["clean"])
        self.assertEqual(after["conflicting_working_dir_dropins"], [])
        self.assertTrue(after["compact_index_cache_configured"])
        self.assertEqual(after["effective_working_directory"], rel_dir.as_posix())

    def test_exact_epoch_and_missing_rss_fail_the_health_gate(self) -> None:
        watcher = _load_watcher_module()
        state = {"well_known": {"pid": os.getpid(), "runtime_source_dir": "/releases/v44",
                                "zero_weight": {"daemon_ram_mb": 44.0}}, "mcp_tools_count": 6}
        with _MockDaemonServer(state) as srv:
            self.assertFalse(watcher._probe_health_once(srv.url, "v4")[0])
            state["well_known"].pop("zero_weight")
            self.assertFalse(watcher._probe_health_once(srv.url, "v44")[0])

    @unittest.skipUnless(os.name == "posix", "Linux release symlink")
    def test_current_link_tracks_verified_epoch_repair_and_rollback(self) -> None:
        watcher = _load_watcher_module()
        root = self.tmp_path / "releases"
        for name in ("old", "live", "next"):
            (root / name / "chimera_tp").mkdir(parents=True)
        link = root / "current"
        link.symlink_to(root / "old")
        manifest = root / "DESIRED_RELEASE.json"
        manifest.write_text(json.dumps({"epoch": "live", "rollback_epoch": "old"}))
        healthy = (True, {"runtime_source_dir": str(root / "live")})
        with patch.object(watcher, "_probe_health", return_value=healthy):
            watcher.converge(root, dry_run=True)
            self.assertEqual(link.resolve(), root / "old")
            self.assertTrue(watcher.converge(root)["ok"])
            self.assertEqual(link.resolve(), root / "live")
            self.assertEqual(watcher.converge(root)["current_link"]["action"], "unchanged")
        manifest.write_text(json.dumps({"epoch": "next", "rollback_epoch": "old"}))
        rollback = (True, {"runtime_source_dir": str(root / "old")})
        with patch.object(watcher, "_probe_health", side_effect=[(False, {}), (False, {}), rollback]), \
                patch.object(watcher, "_apply_linux_systemd", return_value={"ok": True}):
            receipt = watcher.converge(root)
            self.assertTrue(receipt["rolled_back"])
            self.assertFalse(receipt["ok"])
            self.assertEqual(link.resolve(), root / "old")
        link.unlink()
        link.write_text("operator-owned")
        result = watcher._publish_current(root, root / "live", healthy[1])
        self.assertFalse(result["ok"])
        self.assertEqual(link.read_text(), "operator-owned")

    def test_watcher_converge_records_superseded_dropins_in_receipt(self) -> None:
        watcher = _load_watcher_module()
        rel_root = self.tmp_path / "releases"
        rel_dir = rel_root / "rc2_converge_test"
        (rel_dir / "chimera_tp").mkdir(parents=True)
        (rel_dir / "chimera_tp" / "__init__.py").write_text('__version__ = "18.0.0"\n', encoding="utf-8")
        (rel_root / "DESIRED_RELEASE.json").write_text(
            json.dumps({"epoch": "rc2_converge_test", "rollback_epoch": ""}),
            encoding="utf-8",
        )

        dropin_dir = self.tmp_path / "dropins"
        dropin_dir.mkdir()
        (dropin_dir / "zzzzzzzzzz-quota-shield-20261129.conf").write_text(
            "[Service]\nWorkingDirectory=/old/release\n",
            encoding="utf-8",
        )

        state: dict[str, Any] = {
            "well_known": {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": "/old/release",
                "zero_weight": {"daemon_ram_mb": 42.0},
            },
            "mcp_tools_count": 6,
        }

        def fake_run(cmd, **kwargs):
            if "restart" in cmd:
                state["well_known"]["runtime_source_dir"] = rel_dir.as_posix()
            return subprocess.CompletedProcess(cmd, 0)

        with (
            patch.object(watcher, "_is_windows", return_value=False),
            patch.object(watcher.subprocess, "run", side_effect=fake_run),
            _MockDaemonServer(state) as srv,
        ):
            receipt = watcher.converge(rel_root, anchor_url=srv.url, dropin_dir=dropin_dir)

        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(
            receipt["superseded_dropins"],
            [
                {
                    "original": "zzzzzzzzzz-quota-shield-20261129.conf",
                    "renamed_to": "zzzzzzzzzz-quota-shield-20261129.conf.superseded_by_watcher",
                }
            ],
        )
        saved = json.loads((rel_root / "RELEASE_RECEIPT.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["superseded_dropins"], receipt["superseded_dropins"])
        self.assertTrue(saved["apply"]["compact_index_written"])

    def test_watcher_windows_schtask_script_quoting_pt0s_and_shutdown_guard(self) -> None:
        watcher = _load_watcher_module()

        tricky_dir = r"C:\Users\O'Brien\$env:TEMP; Start-Process calc\releases\rc2"
        tricky_task = "Chimera'Hyper$Dashboard"
        ps = watcher._build_windows_schtask_script(tricky_dir, tricky_task, port=9780)

        self.assertIn("$taskName = 'Chimera''Hyper$Dashboard';", ps)
        self.assertIn("$workDir = 'C:\\Users\\O''Brien\\$env:TEMP; Start-Process calc\\releases\\rc2';", ps)
        self.assertIn("$s.ExecutionTimeLimit = 'PT0S';", ps)
        self.assertIn("Set-ScheduledTask -TaskName $taskName -Action $na -Settings $s | Out-Null;", ps)
        self.assertNotIn("-Principal", ps)
        self.assertNotIn("LogonType", ps)

        stop_idx = ps.index("Stop-Process")
        wait_idx = ps.index("Wait-Process")
        verify_idx = ps.index("still listening after owner shutdown")
        start_idx = ps.index("Start-ScheduledTask -TaskName $taskName")
        self.assertLess(stop_idx, wait_idx)
        self.assertLess(wait_idx, verify_idx)
        self.assertLess(verify_idx, start_idx)

        with self.assertRaises(ValueError):
            watcher._build_windows_schtask_script("C:\\rel\nRemove-Item -Recurse C:\\", "ChimeraHyperDashboard")
        with self.assertRaises(ValueError):
            watcher._build_windows_schtask_script("C:\\rel", "Bad\x00Task")

        if os.name == "nt":
            parse_cmd = (
                "$errs = $null; "
                "$script = [Console]::In.ReadToEnd(); "
                "[void][System.Management.Automation.Language.Parser]::ParseInput($script, [ref]$null, [ref]$errs); "
                "if ($errs.Count -gt 0) { $errs | ForEach-Object { $_.Message }; exit 1 }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", parse_cmd],
                input=ps,
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=0x08000000,
            )
            self.assertEqual(proc.returncode, 0, f"PowerShell parse error: {proc.stdout}\n{proc.stderr}")

    def test_watcher_cli_audit_only_outputs_readonly_json(self) -> None:
        watcher = _load_watcher_module()

        dropin_dir = self.tmp_path / "dropins"
        dropin_dir.mkdir()
        conflict_file = dropin_dir / "zzzzzzzzzz-quota-shield-20261129.conf"
        conflict_file.write_text("[Service]\nWorkingDirectory=/old\n", encoding="utf-8")

        state: dict[str, Any] = {
            "well_known": {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": "/opt/chimera/releases/trust_shield_42e0e2fca059",
                "zero_weight": {"daemon_ram_mb": 39.5},
            },
            "mcp_tools_count": 6,
        }

        buf = io.StringIO()
        cm = (
            patch.object(
                watcher,
                "audit_windows_schtask",
                return_value={
                    "ok": True,
                    "supported": True,
                    "task_name": "ChimeraHyperDashboard",
                    "logon_type": "Interactive",
                    "execution_time_limit": "PT72H",
                    "interactive_logon": True,
                    "unlimited_execution_time": False,
                    "warnings": ["execution_time_limit_capped:PT72H"],
                    "clean": False,
                },
            )
            if os.name == "nt"
            else contextlib.nullcontext()
        )
        with cm, _MockDaemonServer(state) as srv, contextlib.redirect_stdout(buf):
            rc = watcher.main([
                "--audit-only",
                "--releases-root",
                str(self.tmp_path),
                "--anchor-url",
                srv.url,
                "--dropin-dir",
                str(dropin_dir),
            ])

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "audit_only")
        self.assertTrue(payload["live"]["reachable"])
        self.assertTrue(payload["live"]["healthy"])
        self.assertEqual(payload["live"]["mcp_tools"], 6)
        self.assertTrue(conflict_file.is_file())
        if os.name == "nt":
            self.assertTrue(payload["windows_schtask"]["interactive_logon"])
            self.assertIs(payload["session_parity"]["same_session"], True)
            self.assertIn("schtask:execution_time_limit_capped:PT72H", payload["findings"])
        else:
            self.assertEqual(
                payload["linux_systemd_dropins"]["conflicting_working_dir_dropins"],
                ["zzzzzzzzzz-quota-shield-20261129.conf"],
            )
            self.assertIn("systemd_missing_compact_index_cache", payload["findings"])

    def test_watcher_windows_soak_schtask_script_quoting_pt0s_and_parse(self) -> None:
        watcher = _load_watcher_module()

        ps = watcher._build_windows_soak_schtask_script(
            r"C:\Program Files\Python312\pythonw.exe",
            r"E:\DEV\chimera-tp\scripts\monitor_daemon_budget.py",
            out_path=r"E:\DEV\O'Brien\tasks\live_daemon_soak_tala_full_20261203.json",
            rollout_path=r"E:\DEV\O'Brien\tasks\workstation_rollout_tala_full_20261203.json",
            release="tala_full_20261203",
            windows_pid=17964,
            linux_pid=2176099,
            interval=120,
            task_name="Chimera'Soak24h",
            work_dir=r"E:\DEV\O'Brien\chimera-tp",
            reattach=True,
        )

        self.assertIn("$taskName = 'Chimera''Soak24h';", ps)
        self.assertIn("$settings.ExecutionTimeLimit = 'PT0S';", ps)
        self.assertIn("$settings.RestartCount = 0;", ps)
        self.assertIn("-LogonType Interactive -RunLevel Limited", ps)
        self.assertIn("-MultipleInstances IgnoreNew", ps)
        self.assertIn("Register-ScheduledTask -TaskName $taskName", ps)
        self.assertIn("Start-ScheduledTask -TaskName $taskName", ps)
        self.assertIn("--release tala_full_20261203", ps)
        self.assertIn("--windows-pid 17964", ps)
        self.assertIn("--linux-pid 2176099", ps)
        self.assertIn("--interval 120", ps)
        self.assertIn("--reattach", ps)
        self.assertIn("O''Brien", ps)

        with self.assertRaises(ValueError):
            watcher._build_windows_soak_schtask_script(
                "pythonw.exe", "monitor.py", out_path="a.json", rollout_path="r.json",
                release="tala", windows_pid=0, linux_pid=10,
            )
        with self.assertRaises(ValueError):
            watcher._build_windows_soak_schtask_script(
                "pythonw.exe", "monitor.py", out_path="a.json", rollout_path="r.json",
                release="tala", windows_pid=10, linux_pid=20, interval=5,
            )
        with self.assertRaises(ValueError):
            watcher._build_windows_soak_schtask_script(
                "pythonw.exe", "monitor.py", out_path="a.json\nRemove-Item C:\\", rollout_path="r.json",
                release="tala", windows_pid=10, linux_pid=20,
            )

        if os.name == "nt":
            parse_cmd = (
                "$errs = $null; "
                "$script = [Console]::In.ReadToEnd(); "
                "[void][System.Management.Automation.Language.Parser]::ParseInput($script, [ref]$null, [ref]$errs); "
                "if ($errs.Count -gt 0) { $errs | ForEach-Object { $_.Message }; exit 1 }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", parse_cmd],
                input=ps,
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=0x08000000,
            )
            self.assertEqual(proc.returncode, 0, f"PowerShell parse error: {proc.stdout}\n{proc.stderr}")

    def test_watcher_build_rollout_receipt_passes_soak_verifier_and_rejects_drift(self) -> None:
        from datetime import datetime, timezone
        from types import SimpleNamespace

        watcher = _load_watcher_module()
        budget_mod = watcher._load_sibling_script("monitor_daemon_budget")
        checker_mod = watcher._load_sibling_script("check_daemon_soak")

        epoch = "tala_full_20261203"
        win_root = self.tmp_path / "releases" / epoch
        pkg_dir = win_root / "chimera_tp"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "__init__.py").write_text('__version__ = "18.0.0"\n', encoding="utf-8")
        dll_bytes = b"MZ-FAKE-CHIMERA-CORE-DLL"
        (pkg_dir / "_chimera_core.dll").write_bytes(dll_bytes)
        linux_so_sha = hashlib.sha256(b"ELF-FAKE-CHIMERA-CORE-SO").hexdigest()

        expected_files = {
            "chimera_tp/__init__.py": hashlib.sha256((pkg_dir / "__init__.py").read_bytes()).hexdigest(),
        }
        now_iso = datetime.now(timezone.utc).isoformat()
        live = {
            "win-desktop": {
                "pid": 17964,
                "started_at": now_iso,
                "version": "18.0.0",
                "rss_bytes": 32 * 1024 ** 2,
                "peak_bytes": 44 * 1024 ** 2,
                "verified": 3,
            },
            "svhome": {
                "pid": 2176099,
                "started_at": now_iso,
                "version": "18.0.0",
                "rss_bytes": 54 * 1024 ** 2,
                "peak_bytes": 58 * 1024 ** 2,
                "verified": 1,
            },
        }
        linux_probe = {
            "node": "svhome",
            "pid": 2176099,
            "root": f"/home/svhome/.local/share/chimera/releases/{epoch}",
            "files": dict(expected_files),
            "mapped_native_sha256": linux_so_sha,
        }
        fake_parity = SimpleNamespace(
            windows_runtime_root=lambda pid: win_root,
            inventory=lambda root: dict(expected_files),
            read_peer=lambda peer: dict(linux_probe),
        )
        fake_budget = SimpleNamespace(readings=lambda: (live, "phantom"))

        tasks_dir = self.tmp_path / "tasks"
        rollout_path = tasks_dir / f"workstation_rollout_{epoch}.json"
        receipt = watcher.build_workstation_rollout_receipt(
            epoch,
            out_path=rollout_path,
            rollback_epoch="axiom_zero_full_20261203",
            parity_mod=fake_parity,
            budget_mod=fake_budget,
        )
        self.assertEqual(receipt["schema"], "chimera.workstation-rollout/1")
        self.assertEqual(receipt["release"], epoch)
        self.assertEqual(receipt["verified_python_files"], 1)
        self.assertEqual(receipt["native_sha256"]["win-desktop"], hashlib.sha256(dll_bytes).hexdigest())
        self.assertEqual(receipt["native_sha256"]["svhome"], linux_so_sha)
        self.assertTrue(rollout_path.is_file())

        # Must pass monitor_daemon_budget.verify_release_sources directly!
        with patch.object(budget_mod, "parity", fake_parity):
            budget_mod.verify_release_sources(receipt, live)

        # Must pass check_daemon_soak.check with a 1-sample live journal!
        soak_path = tasks_dir / f"live_daemon_soak_{epoch}.json"
        journal_path = soak_path.with_suffix(".jsonl")
        sample_utc = datetime.now(timezone.utc).isoformat()
        journal_path.write_text(
            json.dumps({"utc": sample_utc, "nodes": live, "peer_transport": "phantom", "release_sources_verified": True}) + "\n",
            encoding="utf-8",
        )
        soak_report = {
            "schema": "chimera.live-daemon-soak/1",
            "release": epoch,
            "expected_pids": {"win-desktop": 17964, "svhome": 2176099},
            "monitor_pid": os.getpid(),
            "started_utc": sample_utc,
            "updated_utc": sample_utc,
            "required_seconds": 86400,
            "interval_seconds": 120,
            "exclusive_limit_bytes": 80 * 1024 ** 2,
            "samples": 1,
            "missed": 0,
            "observed_seconds": 0,
            "maximum_bytes": {"win-desktop": 44 * 1024 ** 2, "svhome": 58 * 1024 ** 2},
            "state": "running",
            "journal": journal_path.name,
            "rollout_receipt": rollout_path.name,
            "rollout_sha256": hashlib.sha256(rollout_path.read_bytes()).hexdigest(),
            "source_check_interval_seconds": 3600,
            "source_checks": 1,
            "new_window_after_restart": False,
        }
        soak_path.write_text(json.dumps(soak_report, indent=2) + "\n", encoding="utf-8")
        checked = checker_mod.check(soak_path, None)
        self.assertEqual(checked["state"], "running")
        self.assertEqual(checked["samples"], 1)
        self.assertEqual(checked["source_checks"], 1)

        # Drift rejection: 1 changed hash on svhome must abort receipt generation!
        drifted_parity = SimpleNamespace(
            windows_runtime_root=lambda pid: win_root,
            inventory=lambda root: dict(expected_files),
            read_peer=lambda peer: {**linux_probe, "files": {"chimera_tp/__init__.py": "0" * 64}},
        )
        with self.assertRaisesRegex(ValueError, "Node source parity mismatch"):
            watcher.build_workstation_rollout_receipt(
                epoch, parity_mod=drifted_parity, budget_mod=fake_budget,
            )

    def test_watcher_auto_soak_opt_in_rollback_guard_and_collision_safety(self) -> None:
        from datetime import datetime, timezone
        from types import SimpleNamespace

        watcher = _load_watcher_module()
        epoch = "tala_soak_test"
        rel_root = self.tmp_path / "releases"
        rel_dir = rel_root / epoch
        pkg_dir = rel_dir / "chimera_tp"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "__init__.py").write_text('__version__ = "18.0.0"\n', encoding="utf-8")
        (pkg_dir / "_chimera_core.dll").write_bytes(b"MZ-TEST")
        (rel_root / "DESIRED_RELEASE.json").write_text(
            json.dumps({"epoch": epoch, "rollback_epoch": "prev_epoch"}),
            encoding="utf-8",
        )

        # 1) Default converge (auto_soak=False) must NEVER call launch_soak_monitor
        state_ok: dict[str, Any] = {
            "well_known": {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": str(rel_dir),
                "zero_weight": {"daemon_ram_mb": 34.0},
            },
            "mcp_tools_count": 6,
        }
        with (
            patch.object(watcher, "launch_soak_monitor") as mock_launch,
            _MockDaemonServer(state_ok) as srv,
        ):
            res = watcher.converge(rel_root, anchor_url=srv.url)
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "already_converged")
        self.assertNotIn("soak", res)
        mock_launch.assert_not_called()

        # 2) auto_soak=True on healthy converge triggers launch_soak_monitor
        with (
            patch.object(watcher, "launch_soak_monitor", return_value={"ok": True, "action": "soak_started"}) as mock_launch,
            _MockDaemonServer(state_ok) as srv,
        ):
            res2 = watcher.converge(rel_root, anchor_url=srv.url, auto_soak=True, soak_dir=self.tmp_path / "tasks")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["soak"]["action"], "soak_started")
        mock_launch.assert_called_once()

        # 3) auto_soak=True on unhealthy converge (failed gate) must NOT trigger launch_soak_monitor
        state_bad: dict[str, Any] = {
            "well_known": {
                "ok": True,
                "pid": os.getpid(),
                "runtime_source_dir": str(rel_root / "old_epoch"),
                "zero_weight": {"daemon_ram_mb": 95.0},
            },
            "mcp_tools_count": 6,
        }
        with (
            patch.object(watcher, "_is_windows", return_value=True),
            patch.object(watcher, "_apply_windows_schtask", return_value={"ok": True, "superseded_dropins": []}),
            patch.object(watcher, "_probe_health", return_value=(False, {"rss_mib": 95.0})),
            patch.object(watcher, "launch_soak_monitor") as mock_launch_bad,
        ):
            res_bad = watcher.converge(rel_root, anchor_url="http://127.0.0.1:9780", auto_soak=True)
        self.assertFalse(res_bad["ok"])
        self.assertNotIn("soak", res_bad)
        mock_launch_bad.assert_not_called()

        # 4) launch_soak_monitor idempotency + non-colliding suffix for stale/finished reports
        tasks_dir = self.tmp_path / "soak_tasks"
        tasks_dir.mkdir()
        now_iso = datetime.now(timezone.utc).isoformat()
        expected_files = {"chimera_tp/__init__.py": hashlib.sha256((pkg_dir / "__init__.py").read_bytes()).hexdigest()}
        live = {
            "win-desktop": {"pid": 1111, "started_at": now_iso, "version": "18.0.0", "rss_bytes": 1000, "peak_bytes": 2000, "verified": 1},
            "svhome": {"pid": 2222, "started_at": now_iso, "version": "18.0.0", "rss_bytes": 1000, "peak_bytes": 2000, "verified": 1},
        }
        fake_parity = SimpleNamespace(
            windows_runtime_root=lambda pid: rel_dir,
            inventory=lambda root: dict(expected_files),
            read_peer=lambda peer: {"node": "svhome", "pid": 2222, "root": f"/home/svhome/releases/{epoch}", "files": dict(expected_files), "mapped_native_sha256": "a" * 64},
        )
        fake_budget = SimpleNamespace(readings=lambda: (live, "phantom"))

        # Fresh running soak -> returns soak_already_running without spawning PowerShell
        base_out = tasks_dir / f"live_daemon_soak_{epoch}.json"
        base_out.write_text(
            json.dumps({
                "schema": "chimera.live-daemon-soak/1",
                "release": epoch,
                "state": "running",
                "expected_pids": {"win-desktop": 1111, "svhome": 2222},
                "updated_utc": now_iso,
                "rollout_receipt": f"workstation_rollout_{epoch}.json",
            }),
            encoding="utf-8",
        )
        with patch.object(watcher, "_is_windows", return_value=True), patch.object(watcher.subprocess, "run") as mock_ps:
            already = watcher.launch_soak_monitor(
                epoch, tasks_dir=tasks_dir, parity_mod=fake_parity, budget_mod=fake_budget,
            )
        self.assertEqual(already["action"], "soak_already_running")
        mock_ps.assert_not_called()

        # Finished/failed existing soak -> uses UTC-suffixed filename so monitor_daemon_budget never hits FileExistsError
        base_out.write_text(
            json.dumps({
                "schema": "chimera.live-daemon-soak/1",
                "release": epoch,
                "state": "failed",
                "expected_pids": {"win-desktop": 1111, "svhome": 2222},
                "updated_utc": now_iso,
            }),
            encoding="utf-8",
        )
        with (
            patch.object(watcher, "_is_windows", return_value=True),
            patch.object(watcher, "_read_git_metadata", return_value=None),
            patch.object(watcher.subprocess, "run") as mock_ps,
        ):
            started = watcher.launch_soak_monitor(
                epoch, tasks_dir=tasks_dir, parity_mod=fake_parity, budget_mod=fake_budget,
            )
        self.assertEqual(started["action"], "soak_started")
        self.assertNotEqual(Path(started["out_path"]), base_out)
        self.assertTrue(Path(started["rollout_path"]).is_file())
        mock_ps.assert_called_once()
        self.assertEqual(mock_ps.call_args.args[0][0], "powershell")


if __name__ == "__main__":
    unittest.main()
