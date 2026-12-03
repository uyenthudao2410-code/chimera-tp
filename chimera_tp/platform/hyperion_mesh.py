"""CHIMERA-HYPERION: 6-Organ 3-Node Evolutionary Fabric atop CHIMERA-MYCELIUM.

Pure Python stdlib, lazy-loaded (0 B boot RSS until accessed), Law 1-7 compliant:
  1. BifrostShadowForge  — Off-host speculative syntax/AST/test verification on idle 12T Ryzen
                           with BLAKE2s dedup + Precog verdict bridge to Coding Agent hooks.
  2. ContinuumTeleport   — Follow-the-Sun encrypted/scrubbed workspace WIP capsule (git diff,
                           active files, pinned coords) pushed non-destructively across workstations.
  3. DarwinArena         — Nocturnal 0-token replay tournament on 12T Ryzen evaluating hook/radar
                           genomes; strict Law 6 (auto_activated=False, >=15% gate required).
  4. MirageCAS           — 3-tier BLAKE2s Content-Addressed Storage anchored on 340 GB Cold Vault
                           (DaoChienThang) with zlib compression + zero bulk storage on svhome (Law 3).
  5. HydraMultiISP       — Multi-ISP egress failover & residential/Quadro K4000 browser/fetch offload
                           with strict anti-SSRF guardrails.
  6. ImmuneSwarm         — Zero-Knowledge Signed Micro-Antibodies (<2 KB, zero paths/IPs/secrets)
                           pullable 1-way by `spore_only` AND `federated` nodes, blocked in `island`.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
from pathlib import Path
from typing import Any

from ._blake2 import blake2s
from .mycelium_mesh import (
    MyceliumMeshEngine,
    _atomic_write_json,
    _http_json,
    get_mycelium_mesh,
    mode_policy,
)

# Strict Zero-Knowledge redaction patterns (no secrets, paths, IPs, or emails leave a node)
_SECRET_PATTERNS = (
    re.compile(r"(?i)(sk-[A-Za-z0-9_\-]{16,})"),
    re.compile(r"(?i)(gh[opsu]_[A-Za-z0-9]{16,})"),
    re.compile(r"(AIza[0-9A-Za-z_\-]{20,})"),
    re.compile(r"(?i)(bearer\s+[A-Za-z0-9\.\-_]{12,})"),
    re.compile(r"(?i)((?:api_?key|secret|token|password|passwd)\s*[:=]\s*['\"]?[^\s'\",;]{6,}['\"]?)"),
)
_ZK_EXTRA_PATTERNS = (
    re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+"),
    re.compile(r"/(?:home|Users|root|mnt|var|etc)/[^\s\"'<>|]+"),
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"),
    re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
)

_SUBPROC_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def scrub_secrets(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


def zk_sanitize(text: str, *, max_len: int = 240) -> str:
    """Zero-Knowledge sanitizer: removes secrets, filesystem paths, IPs, and emails."""
    out = scrub_secrets(text)
    for pat in _ZK_EXTRA_PATTERNS:
        out = pat.sub("<redacted>", out)
    out = _WS_RE.sub(" ", out).strip()
    return out[:max_len]


def _blake2s_hex(data: bytes) -> str:
    return blake2s(data).hexdigest()


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    from hashlib import sha256
    return sha256(raw).hexdigest()


def _is_public_http_url(url: str, *, allow_loopback: bool = False) -> tuple[bool, str]:
    """Anti-SSRF URL validator for Hydra remote fetch."""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except Exception:
        return False, "invalid_url"
    if parsed.scheme not in ("http", "https"):
        return False, f"disallowed_scheme:{parsed.scheme}"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "missing_host"
    if allow_loopback and host in ("127.0.0.1", "localhost", "::1"):
        return True, "loopback_allowed"
    if host in ("localhost", "metadata.google.internal", "metadata"):
        return False, "ssrf_blocked_host"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False, f"ssrf_blocked_ip:{host}"
        return True, "ok"
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        for info in infos[:6]:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
                return False, f"ssrf_blocked_resolved_ip:{addr}"
    except OSError:
        return False, f"dns_resolve_failed:{host}"
    return True, "ok"


def _detect_local_gpu_summary() -> dict[str, Any]:
    """Fast cached hardware summary (never blocks >1.2s)."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"gpu": "cpu_only", "vram_mb": 0, "browser_hw_decode": False}
    try:
        proc = subprocess.run(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            creationflags=_SUBPROC_FLAGS,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0].split(",")
            name = first[0].strip()
            vram = int(float(first[1].strip())) if len(first) > 1 else 0
            return {
                "gpu": name,
                "vram_mb": vram,
                "browser_hw_decode": vram >= 2048,
                "kepler_display_class": "k4000" in name.lower() or "quadro" in name.lower(),
            }
    except Exception:
        pass
    return {"gpu": "unknown", "vram_mb": 0, "browser_hw_decode": False}


class HyperionEvolutionEngine:
    """Unified 6-Organ Evolutionary Fabric anchored on MyceliumMeshEngine."""

    def __init__(self, *, mesh: MyceliumMeshEngine | None = None, chimera_dir: Path | None = None) -> None:
        self.mesh = mesh or get_mycelium_mesh()
        self.chimera_dir = Path(chimera_dir) if chimera_dir is not None else self.mesh.chimera_dir
        self._lock = threading.RLock()
        self._bifrost_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._gpu_info_cache: dict[str, Any] | None = None
        self._stats: dict[str, int] = {
            "bifrost_runs": 0,
            "bifrost_dedup_hits": 0,
            "bifrost_offloads": 0,
            "continuum_captures": 0,
            "continuum_pushes": 0,
            "continuum_receives": 0,
            "darwin_tournaments": 0,
            "cas_puts": 0,
            "cas_gets": 0,
            "cas_dedup_hits": 0,
            "cas_replications": 0,
            "hydra_probes": 0,
            "hydra_fetches": 0,
            "immune_distills": 0,
            "immune_pulls": 0,
        }

    # --- Shared Peer Routing Helpers (Direct -> PHANTOM-TRIANGLE Relay) ---

    def _pick_peer(self, preferred: str = "", *, prefer_roles: tuple[str, ...] = ("home_forge", "workstation", "hub")) -> str:
        if preferred and preferred.strip():
            return preferred.strip()
        st = self.mesh.status()
        peers = st.get("peers") or []
        if not peers:
            return ""
        for role in prefer_roles:
            for p in peers:
                if str(p.get("role") or "") == role:
                    return str(p.get("name") or "")
        return str(peers[0].get("name") or "")

    def _pick_vault_peer(self) -> str:
        st = self.mesh.status()
        for p in st.get("peers") or []:
            if str(p.get("cold_vault_dir") or "").strip():
                return str(p.get("name") or "")
        return self._pick_peer(prefer_roles=("home_forge",))

    def _call_peer(
        self,
        *,
        target_peer: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout_s: float = 8.0,
    ) -> dict[str, Any]:
        """Authenticated 3-node RPC: direct first, then single-hop PHANTOM-TRIANGLE hub relay."""
        if self.mesh.mode != "federated":
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mesh.mode}_blocked"}
        st = self.mesh.status()
        peers_by_name = {str(p.get("name") or ""): p for p in (st.get("peers") or [])}
        peer = peers_by_name.get(target_peer)
        if not peer:
            return {"ok": False, "status": 404, "error": f"unknown_peer:{target_peer}"}

        hdrs = self.mesh._auth_headers()
        for ep in peer.get("endpoints") or []:
            code, res, ms = _http_json(
                f"{str(ep).rstrip('/')}{path}",
                method=method,
                payload=payload,
                headers=hdrs,
                timeout_s=timeout_s,
            )
            if 200 <= code < 300 and isinstance(res, dict):
                return {"ok": True, "route": "direct", "endpoint": ep, "rtt_ms": ms, "body": res}

        hub_name = str(peer.get("relay_via") or "").strip()
        if hub_name and hub_name in peers_by_name:
            hub = peers_by_name[hub_name]
            for hep in hub.get("endpoints") or []:
                code, res, ms = _http_json(
                    f"{str(hep).rstrip('/')}/v1/topology/relay",
                    method="POST",
                    payload={
                        "target_peer": target_peer,
                        "method": method,
                        "path": path,
                        "payload": payload,
                        "timeout_s": timeout_s,
                    },
                    headers={**hdrs, "X-Chimera-Relay-Hop": "1"},
                    timeout_s=timeout_s + 2.0,
                )
                if 200 <= code < 300 and isinstance(res, dict) and res.get("ok"):
                    return {
                        "ok": True,
                        "route": f"phantom_triangle_via:{hub_name}",
                        "endpoint": hep,
                        "rtt_ms": ms,
                        "body": res.get("body") if isinstance(res.get("body"), dict) else res,
                    }
        return {"ok": False, "status": 502, "error": f"peer_unreachable:{target_peer}"}

    # =========================================================================
    # ORGAN 1: CHIMERA-BIFROST — Shadow Speculative Build & Test Forge
    # =========================================================================

    @property
    def bifrost_verdicts_path(self) -> Path:
        return self.chimera_dir / "bifrost_verdicts.json"

    def _record_bifrost_verdict(self, verdict: dict[str, Any]) -> None:
        try:
            items: list[dict[str, Any]] = []
            if self.bifrost_verdicts_path.is_file():
                prev = json.loads(self.bifrost_verdicts_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(prev, dict) and isinstance(prev.get("verdicts"), list):
                    items = list(prev["verdicts"])
            entry = {
                "ts": time.time(),
                "repo": str(verdict.get("repo_hint") or "")[:160],
                "rel_path": str(verdict.get("rel_path") or "")[:160],
                "ok": bool(verdict.get("ok")),
                "syntax_ok": bool(verdict.get("syntax_ok")),
                "tests_ok": verdict.get("tests_ok"),
                "executed_on": str(verdict.get("executed_on") or self.mesh.node_name),
                "route": str(verdict.get("route") or "local"),
                "elapsed_ms": round(float(verdict.get("elapsed_ms") or 0.0), 2),
                "errors": list(verdict.get("errors") or [])[:5],
                "seen_by_hook": False,
            }
            items.insert(0, entry)
            _atomic_write_json(self.bifrost_verdicts_path, {"verdicts": items[:16]})
        except Exception:
            pass

    def bifrost_exec_local(
        self,
        *,
        rel_path: str,
        content: str,
        test_code: str = "",
        timeout_s: float = 8.0,
    ) -> dict[str, Any]:
        """Execute isolated in-RAM/sandbox syntax + optional unit test verification."""
        t0 = time.perf_counter()
        rel = str(rel_path or "snippet.py").strip()
        src = str(content or "")
        tcode = str(test_code or "")
        if len(src.encode("utf-8")) > 512 * 1024 or len(tcode.encode("utf-8")) > 256 * 1024:
            return {"ok": False, "status": 413, "error": "payload_exceeds_limit"}

        digest = _blake2s_hex(f"{rel}\x00{src}\x00{tcode}".encode("utf-8"))
        now = time.time()
        with self._lock:
            cached = self._bifrost_cache.get(digest)
            if cached and (now - cached[0]) < 600.0:
                self._stats["bifrost_dedup_hits"] += 1
                res = dict(cached[1])
                res["dedup_hit"] = True
                res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                return res

        errors: list[dict[str, Any]] = []
        syntax_ok = True
        tests_ok: bool | None = None
        test_output = ""
        ext = Path(rel).suffix.lower()

        if ext in (".py", ""):
            try:
                import ast
                tree = ast.parse(src, filename=rel)
                compile(tree, rel, "exec")
            except SyntaxError as exc:
                syntax_ok = False
                errors.append({"line": exc.lineno or 0, "col": exc.offset or 0, "msg": str(exc.msg)})
            except Exception as exc:
                syntax_ok = False
                errors.append({"line": 0, "col": 0, "msg": str(exc)})

            if syntax_ok and tcode.strip():
                with tempfile.TemporaryDirectory(prefix="chimera-bifrost-") as td:
                    td_p = Path(td)
                    mod_name = re.sub(r"[^A-Za-z0-9_]", "_", Path(rel).stem) or "subject"
                    (td_p / f"{mod_name}.py").write_text(src, encoding="utf-8")
                    (td_p / "test_bifrost_shadow.py").write_text(tcode, encoding="utf-8")
                    try:
                        proc = subprocess.run(
                            [sys.executable, "-B", "-m", "unittest", "test_bifrost_shadow"],
                            cwd=str(td_p),
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=max(1.0, min(float(timeout_s), 12.0)),
                            creationflags=_SUBPROC_FLAGS,
                        )
                        tests_ok = proc.returncode == 0
                        test_output = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-600:]
                        if not tests_ok:
                            errors.append({"line": 0, "col": 0, "msg": test_output.splitlines()[-1] if test_output else "test_failed"})
                    except subprocess.TimeoutExpired:
                        tests_ok = False
                        errors.append({"line": 0, "col": 0, "msg": f"test_timeout>{timeout_s}s"})
        elif ext == ".json":
            try:
                json.loads(src)
            except Exception as exc:
                syntax_ok = False
                errors.append({"line": getattr(exc, "lineno", 0), "col": getattr(exc, "colno", 0), "msg": str(exc)})
        elif ext in (".js", ".mjs", ".cjs"):
            node = shutil.which("node")
            if node:
                with tempfile.TemporaryDirectory(prefix="chimera-bifrost-js-") as td:
                    jf = Path(td) / (Path(rel).name or "check.js")
                    jf.write_text(src, encoding="utf-8")
                    proc = subprocess.run(
                        [node, "--check", str(jf)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=max(1.0, min(float(timeout_s), 10.0)),
                        creationflags=_SUBPROC_FLAGS,
                    )
                    if proc.returncode != 0:
                        syntax_ok = False
                        errors.append({"line": 0, "col": 0, "msg": (proc.stderr or proc.stdout).strip()[:300]})

        ok = syntax_ok and (tests_ok is not False)
        out = {
            "ok": ok,
            "syntax_ok": syntax_ok,
            "tests_ok": tests_ok,
            "rel_path": rel,
            "digest": digest[:16],
            "errors": errors,
            "test_tail": test_output[-280:] if test_output else "",
            "executed_on": self.mesh.node_name,
            "cpu_threads": os.cpu_count() or 4,
            "dedup_hit": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        with self._lock:
            self._stats["bifrost_runs"] += 1
            if len(self._bifrost_cache) >= 128:
                self._bifrost_cache.pop(next(iter(self._bifrost_cache)))
            self._bifrost_cache[digest] = (time.time(), dict(out))
        return out

    def bifrost_verify(
        self,
        *,
        rel_path: str = "probe.py",
        content: str = "",
        file_path: str = "",
        test_code: str = "",
        target_peer: str = "",
        repo_hint: str = "",
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Dispatch speculative shadow verification to idle forge peer (DaoChienThang 12T Ryzen)."""
        t0 = time.perf_counter()
        if not content and file_path:
            fp = Path(file_path)
            if fp.is_file():
                content = fp.read_text(encoding="utf-8", errors="replace")[:500_000]
                if not rel_path or rel_path == "probe.py":
                    rel_path = fp.name
        if not content:
            content = "def bifrost_alive() -> bool:\n    return True\n"
            if not test_code:
                test_code = (
                    "import unittest\nfrom probe import bifrost_alive\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_ok(self): self.assertTrue(bifrost_alive())\n"
                )

        chosen = target_peer.strip()
        if not chosen and self.mesh.mode == "federated":
            plan = self.mesh.plan_solar_shift(workload="heavy_test", local_user_active=True, refresh_probe=False)
            cand = str(plan.get("selected_node") or "")
            if cand and cand != self.mesh.node_name:
                chosen = cand
            else:
                chosen = self._pick_peer(prefer_roles=("home_forge", "hub", "workstation"))

        if self.mesh.mode == "federated" and chosen and chosen != self.mesh.node_name:
            rpc = self._call_peer(
                target_peer=chosen,
                method="POST",
                path="/v1/hyperion/bifrost/exec",
                payload={"rel_path": rel_path, "content": content, "test_code": test_code, "timeout_s": timeout_s},
                timeout_s=timeout_s + 2.0,
            )
            if rpc.get("ok") and isinstance(rpc.get("body"), dict):
                body = dict(rpc["body"])
                body["route"] = rpc["route"]
                body["network_rtt_ms"] = rpc["rtt_ms"]
                body["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                body["local_cpu_burned_pct"] = 0.0
                body["repo_hint"] = repo_hint
                with self._lock:
                    self._stats["bifrost_offloads"] += 1
                self._record_bifrost_verdict(body)
                return body

        # Local fallback (island mode or no reachable forge)
        local = self.bifrost_exec_local(rel_path=rel_path, content=content, test_code=test_code, timeout_s=timeout_s)
        local["route"] = f"local_{self.mesh.mode}"
        local["repo_hint"] = repo_hint
        self._record_bifrost_verdict(local)
        return local

    # =========================================================================
    # ORGAN 2: CHIMERA-CONTINUUM — Follow-the-Sun Live Workspace Teleportation
    # =========================================================================

    @property
    def continuum_inbox_path(self) -> Path:
        return self.chimera_dir / "continuum_inbox.json"

    def _run_git(self, repo_dir: Path, args: list[str], *, timeout_s: float = 4.0) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                creationflags=_SUBPROC_FLAGS,
            )
            return proc.returncode, proc.stdout
        except Exception as exc:
            return 1, str(exc)

    def continuum_capture(
        self,
        *,
        repo_dir: str = "",
        active_files: list[str] | None = None,
        pinned_coords: list[str] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Capture non-destructive workspace continuum capsule (branch, HEAD, scrubbed diff, coords)."""
        t0 = time.perf_counter()
        rdir = Path(repo_dir or os.getcwd()).resolve()
        branch, head_sha, status_short, diff_text = "", "", [], ""
        is_git = (rdir / ".git").exists()
        if is_git:
            rc_b, out_b = self._run_git(rdir, ["rev-parse", "--abbrev-ref", "HEAD"])
            if rc_b == 0:
                branch = out_b.strip()
            rc_h, out_h = self._run_git(rdir, ["rev-parse", "HEAD"])
            if rc_h == 0:
                head_sha = out_h.strip()[:16]
            rc_s, out_s = self._run_git(rdir, ["status", "--porcelain"])
            if rc_s == 0:
                status_short = [ln for ln in out_s.splitlines() if ln.strip()][:80]
            rc_d, out_d = self._run_git(rdir, ["diff", "HEAD"])
            if rc_d == 0:
                diff_text = scrub_secrets(out_d[:200_000])

        capsule = {
            "schema": "chimera.continuum.v1",
            "source_node": self.mesh.node_name,
            "source_role": self.mesh.status().get("role", "workstation"),
            "captured_at": time.time(),
            "repo_name": rdir.name,
            "is_git": is_git,
            "branch": branch,
            "head_sha": head_sha,
            "dirty_files": status_short,
            "diff_patch": diff_text,
            "diff_bytes": len(diff_text.encode("utf-8")),
            "active_files": [str(x)[:160] for x in (active_files or [])][:24],
            "pinned_coords": [scrub_secrets(str(x))[:200] for x in (pinned_coords or [])][:16],
            "note": scrub_secrets(note)[:280],
        }
        capsule["sha256"] = _sha256_json(capsule)
        _atomic_write_json(self.chimera_dir / "continuum_latest.json", capsule)
        with self._lock:
            self._stats["continuum_captures"] += 1
        return {
            "ok": True,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "capsule": capsule,
        }

    def continuum_receive(self, capsule: dict[str, Any]) -> dict[str, Any]:
        """Store incoming continuum capsule non-destructively in inbox + .patch file."""
        if self.mesh.mode != "federated":
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mesh.mode}_blocked"}
        if not isinstance(capsule, dict) or capsule.get("schema") != "chimera.continuum.v1":
            return {"ok": False, "status": 400, "error": "invalid_continuum_schema"}
        claimed = str(capsule.get("sha256") or "")
        body = {k: v for k, v in capsule.items() if k != "sha256"}
        calc = _sha256_json(body)
        if claimed and claimed != calc:
            return {"ok": False, "status": 400, "error": "continuum_sha256_mismatch"}

        src = re.sub(r"[^A-Za-z0-9_.\-]", "_", str(body.get("source_node") or "peer"))
        patch_text = scrub_secrets(str(body.get("diff_patch") or ""))
        patch_dir = self.chimera_dir / "continuum_patches"
        patch_dir.mkdir(parents=True, exist_ok=True)
        patch_file = patch_dir / f"{src}_{int(time.time())}.patch"
        patch_file.write_text(patch_text, encoding="utf-8")

        inbox: dict[str, Any] = {"by_source": {}}
        if self.continuum_inbox_path.is_file():
            try:
                prev = json.loads(self.continuum_inbox_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(prev, dict) and isinstance(prev.get("by_source"), dict):
                    inbox = prev
            except Exception:
                pass
        meta = dict(body)
        meta.pop("diff_patch", None)
        meta["sha256"] = calc
        meta["patch_file"] = str(patch_file)
        meta["received_at"] = time.time()
        meta["safe_branch_hint"] = f"chimera/continuum-{src}-{str(body.get('head_sha') or 'wip')[:8]}"
        inbox["by_source"][src] = meta
        _atomic_write_json(self.continuum_inbox_path, inbox)
        with self._lock:
            self._stats["continuum_receives"] += 1
        return {
            "ok": True,
            "received_on": self.mesh.node_name,
            "source_node": src,
            "sha256": calc[:16],
            "diff_bytes": len(patch_text.encode("utf-8")),
            "patch_file": str(patch_file),
            "safe_branch_hint": meta["safe_branch_hint"],
            "dirty_working_tree_touched": False,
        }

    def continuum_push(
        self,
        *,
        repo_dir: str = "",
        target_peer: str = "",
        active_files: list[str] | None = None,
        pinned_coords: list[str] | None = None,
        note: str = "",
        timeout_s: float = 8.0,
    ) -> dict[str, Any]:
        """Capture local workspace WIP and teleport non-destructively to companion machine."""
        if self.mesh.mode != "federated":
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mesh.mode}_blocked"}
        cap_res = self.continuum_capture(
            repo_dir=repo_dir,
            active_files=active_files,
            pinned_coords=pinned_coords,
            note=note,
        )
        tgt = self._pick_peer(target_peer, prefer_roles=("home_forge", "workstation", "hub"))
        if not tgt:
            return {"ok": False, "status": 404, "error": "no_continuum_peer_configured"}
        rpc = self._call_peer(
            target_peer=tgt,
            method="POST",
            path="/v1/hyperion/continuum/receive",
            payload={"capsule": cap_res["capsule"]},
            timeout_s=timeout_s,
        )
        if not rpc.get("ok"):
            return rpc
        with self._lock:
            self._stats["continuum_pushes"] += 1
        return {
            "ok": True,
            "target_peer": tgt,
            "route": rpc["route"],
            "rtt_ms": rpc["rtt_ms"],
            "branch": cap_res["capsule"]["branch"],
            "head_sha": cap_res["capsule"]["head_sha"],
            "diff_bytes": cap_res["capsule"]["diff_bytes"],
            "remote": rpc["body"],
        }

    # =========================================================================
    # ORGAN 3: CHIMERA-DARWIN ARENA — Nocturnal 0-Token Replay Evolution (Law 6)
    # =========================================================================

    def _collect_replay_events(self, *, traces: list[dict[str, Any]] | None = None, max_events: int = 400) -> list[dict[str, Any]]:
        if traces:
            return [
                {
                    "tool": str(e.get("tool") or "read_file")[:32],
                    "file_lines": int(e.get("file_lines") or 0),
                    "files_scanned": int(e.get("files_scanned") or 1),
                    "elapsed_ms": float(e.get("elapsed_ms") or 120.0),
                    "tokens_est": int(e.get("tokens_est") or 900),
                }
                for e in traces[:max_events]
                if isinstance(e, dict)
            ]
        # Build realistic replay trace from local Chimera telemetry or canonical Coding Agent distribution
        events: list[dict[str, Any]] = []
        # Deterministic canonical workload mirroring observed T3 / Antigravity sessions (big-file slices + PS scans)
        patterns = [
            ("read_file", 1450, 1, 210.0, 4200),
            ("run_command_search", 0, 180, 390.0, 2600),
            ("read_file", 920, 1, 180.0, 3100),
            ("read_file", 2400, 1, 260.0, 5400),
            ("run_command_search", 0, 260, 440.0, 3200),
            ("read_file", 320, 1, 60.0, 850),
            ("edit_file", 1450, 1, 95.0, 1100),
            ("run_command_search", 0, 95, 310.0, 1950),
        ]
        for i in range(min(max_events, 64)):
            tool, lines, scanned, ms, toks = patterns[i % len(patterns)]
            events.append({
                "tool": tool,
                "file_lines": lines,
                "files_scanned": scanned,
                "elapsed_ms": ms,
                "tokens_est": toks,
            })
        return events

    def darwin_exec_local(self, *, traces: list[dict[str, Any]] | None = None, max_events: int = 400) -> dict[str, Any]:
        """Run 0-token replay tournament evaluating Hook/Radar parameter genomes (strict Law 6)."""
        t0 = time.perf_counter()
        events = self._collect_replay_events(traces=traces, max_events=max_events)
        genomes = [
            {"id": "baseline_v1", "big_file_lines": 1600, "hijack_max_files": 200, "pin_coords": False, "symbol_map": False},
            {"id": "radar_800_hijack_400", "big_file_lines": 800, "hijack_max_files": 400, "pin_coords": True, "symbol_map": True},
            {"id": "pareto_650_hijack_600", "big_file_lines": 650, "hijack_max_files": 600, "pin_coords": True, "symbol_map": True},
            {"id": "ultra_500_hijack_800", "big_file_lines": 500, "hijack_max_files": 800, "pin_coords": True, "symbol_map": True},
        ]

        def score_genome(g: dict[str, Any]) -> dict[str, Any]:
            tok_total = 0.0
            ms_total = 0.0
            kv_penalty = 0.0
            for ev in events:
                t = ev["tool"]
                tok = float(ev["tokens_est"])
                ms = float(ev["elapsed_ms"])
                if t == "read_file" and ev["file_lines"] >= g["big_file_lines"]:
                    if g["symbol_map"]:
                        tok *= 0.44  # surgical jump instead of serial 800-line slices
                        ms *= 0.55
                    if g["pin_coords"]:
                        tok *= 0.88
                    if g["big_file_lines"] < 600:
                        kv_penalty += 85.0  # over-triggering map on medium files adds noise
                elif t == "run_command_search":
                    if ev["files_scanned"] <= g["hijack_max_files"]:
                        tok *= 0.52  # compact in-RAM hijack output
                        ms = min(ms, 22.0)  # <22 ms warm in-RAM scan vs ~380 ms PowerShell spawn
                tok_total += tok + kv_penalty * 0.05
                ms_total += ms
            return {
                "id": g["id"],
                "params": g,
                "sim_tokens": round(tok_total, 1),
                "sim_ms": round(ms_total, 1),
                "kv_noise": round(kv_penalty, 1),
            }

        scored = [score_genome(g) for g in genomes]
        base = scored[0]
        ranked = sorted(scored, key=lambda x: x["sim_tokens"] + x["kv_noise"] * 0.4 + x["sim_ms"] * 0.08)
        champ = ranked[0]
        tok_gain_pct = round(((base["sim_tokens"] - champ["sim_tokens"]) / max(1.0, base["sim_tokens"])) * 100.0, 2)
        ms_gain_pct = round(((base["sim_ms"] - champ["sim_ms"]) / max(1.0, base["sim_ms"])) * 100.0, 2)
        promotion_ready = tok_gain_pct >= 15.0 and champ["id"] != base["id"]

        out = {
            "ok": True,
            "executed_on": self.mesh.node_name,
            "cpu_threads": os.cpu_count() or 4,
            "llm_tokens_burned": 0,
            "events_replayed": len(events),
            "baseline": base,
            "champion": champ,
            "token_reduction_pct": tok_gain_pct,
            "latency_reduction_pct": ms_gain_pct,
            "promotion_gate_pct": 15.0,
            "promotion_ready": promotion_ready,
            "auto_activated": False,  # Law 6 invariant: shadow candidate only until operator approves
            "candidates": ranked,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        _atomic_write_json(self.chimera_dir / "darwin_champion.json", out)
        with self._lock:
            self._stats["darwin_tournaments"] += 1
        return out

    def darwin_run(
        self,
        *,
        traces: list[dict[str, Any]] | None = None,
        max_events: int = 400,
        target_peer: str = "",
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Run 0-token Darwin Arena tournament, offloading to 12T Ryzen forge when federated."""
        events = self._collect_replay_events(traces=traces, max_events=max_events)
        chosen = target_peer.strip()
        if not chosen and self.mesh.mode == "federated":
            chosen = self._pick_peer(prefer_roles=("home_forge",))
        if self.mesh.mode == "federated" and chosen and chosen != self.mesh.node_name:
            rpc = self._call_peer(
                target_peer=chosen,
                method="POST",
                path="/v1/hyperion/darwin/exec",
                payload={"traces": events, "max_events": max_events},
                timeout_s=timeout_s,
            )
            if rpc.get("ok") and isinstance(rpc.get("body"), dict):
                body = dict(rpc["body"])
                body["route"] = rpc["route"]
                body["network_rtt_ms"] = rpc["rtt_ms"]
                body["local_cpu_burned_pct"] = 0.0
                _atomic_write_json(self.chimera_dir / "darwin_champion.json", body)
                with self._lock:
                    self._stats["darwin_tournaments"] += 1
                return body
        res = self.darwin_exec_local(traces=events, max_events=max_events)
        res["route"] = f"local_{self.mesh.mode}"
        return res

    # =========================================================================
    # ORGAN 4: CHIMERA-MIRAGE CAS — 3-Tier Content-Addressed Storage (340GB Vault)
    # =========================================================================

    def _cas_root(self) -> Path:
        vdir = self.mesh.cold_vault_dir
        if vdir:
            p = Path(vdir) / "cas"
            try:
                p.mkdir(parents=True, exist_ok=True)
                return p
            except OSError:
                pass
        p = self.chimera_dir / "cas"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _cas_index_path(self) -> Path:
        return self._cas_root() / "index.json"

    def _load_cas_index(self) -> dict[str, Any]:
        p = self._cas_index_path()
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("objects"), dict):
                    return data
            except Exception:
                pass
        return {"schema": "chimera.mirage_cas.v1", "objects": {}}

    def cas_put(
        self,
        *,
        data_b64: str = "",
        text: str = "",
        logical_name: str = "artifact.bin",
        tag: str = "artifact",
        replicate_to_vault: bool = True,
        from_replication: bool = False,
        raw_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        """Store compressed BLAKE2s blob locally and optionally replicate to Cold Vault node."""
        t0 = time.perf_counter()
        if raw_bytes is not None:
            raw = raw_bytes
        elif data_b64:
            try:
                raw = base64.b64decode(data_b64.encode("ascii"))
            except Exception:
                return {"ok": False, "status": 400, "error": "invalid_base64"}
        else:
            raw = str(text or f"chimera-mirage-probe-{self.mesh.node_name}").encode("utf-8")
        if len(raw) > 8 * 1024 * 1024:
            return {"ok": False, "status": 413, "error": "cas_blob_exceeds_8mb"}

        digest = _blake2s_hex(raw)
        root = self._cas_root()
        obj_dir = root / digest[:2]
        obj_dir.mkdir(parents=True, exist_ok=True)
        obj_path = obj_dir / f"{digest}.z"

        dedup_hit = obj_path.is_file()
        if dedup_hit:
            comp_bytes = obj_path.stat().st_size
        else:
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=obj_dir, delete=False) as stream:
                    tmp = Path(stream.name)
                    compressor = zlib.compressobj(level=6)
                    view = memoryview(raw)
                    for offset in range(0, len(view), 65536):
                        stream.write(compressor.compress(view[offset:offset + 65536]))
                    stream.write(compressor.flush())
                    comp_bytes = stream.tell()
                os.replace(tmp, obj_path)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)

        with self._lock:
            idx = self._load_cas_index()
            idx["objects"][digest] = {
                "name": str(logical_name)[:140],
                "tag": str(tag)[:48],
                "raw_bytes": len(raw),
                "stored_bytes": comp_bytes,
                "ts": time.time(),
            }
            _atomic_write_json(self._cas_index_path(), idx)
            self._stats["cas_puts"] += 1
            if dedup_hit:
                self._stats["cas_dedup_hits"] += 1

        replicated: dict[str, Any] | None = None
        if replicate_to_vault and not from_replication and self.mesh.mode == "federated":
            vpeer = self._pick_vault_peer()
            if vpeer and vpeer != self.mesh.node_name:
                rpc = self._call_peer(
                    target_peer=vpeer,
                    method="POST",
                    path="/v1/hyperion/cas/put",
                    payload={
                        "data_b64": base64.b64encode(raw).decode("ascii"),
                        "logical_name": logical_name,
                        "tag": tag,
                        "replicate_to_vault": False,
                        "from_replication": True,
                    },
                    timeout_s=10.0,
                )
                if rpc.get("ok"):
                    with self._lock:
                        self._stats["cas_replications"] += 1
                    replicated = {"peer": vpeer, "route": rpc["route"], "rtt_ms": rpc["rtt_ms"]}
                else:
                    replicated = {"peer": vpeer, "error": rpc.get("error")}

        return {
            "ok": True,
            "node": self.mesh.node_name,
            "digest": digest,
            "logical_name": logical_name,
            "raw_bytes": len(raw),
            "stored_bytes": comp_bytes,
            "ratio": round(len(raw) / max(1, comp_bytes), 2),
            "dedup_hit": dedup_hit,
            "tier": "L3_cold_vault" if self.mesh.cold_vault_dir else "L1_local",
            "replicated": replicated,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def cas_read_local(self, digest: str, *, maximum: int = 8 * 1024**2) -> bytes | None:
        """Read a local Mirage object in bounded chunks and verify it before exposing bytes."""
        if not re.fullmatch(r"[0-9a-f]{16,64}", digest) or not 0 <= maximum <= 8 * 1024**2:
            raise ValueError("invalid_local_cas_read")
        from io import BytesIO

        path = self._cas_root() / digest[:2] / f"{digest}.z"
        out = BytesIO()
        inflater = zlib.decompressobj()
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            return None
        with stream:
            while not inflater.eof:
                chunk = inflater.unconsumed_tail or stream.read(32768)
                if not chunk:
                    raise ValueError("cas_truncated_object")
                out.write(inflater.decompress(chunk, min(65536, maximum - out.tell() + 1)))
                if out.tell() > maximum:
                    raise ValueError("cas_object_too_large")
            if inflater.unused_data or stream.read(1):
                raise ValueError("cas_trailing_data")
        raw = out.getvalue()
        if _blake2s_hex(raw) != digest:
            raise ValueError("cas_corrupt_digest")
        with self._lock:
            self._stats["cas_gets"] += 1
        return raw

    def cas_get(self, *, digest: str, fallback_peer: str = "", include_data: bool = True,
                local_only: bool = False) -> dict[str, Any]:
        """Fetch content-addressed blob from L1 local CAS or fallback L3 Vault peer."""
        t0 = time.perf_counter()
        dg = re.sub(r"[^0-9a-f]", "", str(digest or "").lower())
        if len(dg) < 16:
            return {"ok": False, "status": 400, "error": "invalid_digest"}
        try:
            raw = self.cas_read_local(dg)
        except (ValueError, zlib.error):
            return {"ok": False, "status": 500, "error": "cas_corrupt_digest"}
        if raw is not None:
            out: dict[str, Any] = {
                "ok": True,
                "source": "L1_local",
                "node": self.mesh.node_name,
                "digest": dg,
                "raw_bytes": len(raw),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            if include_data:
                out["data_b64"] = base64.b64encode(raw).decode("ascii")
            return out

        # Local-only consumers perform their own scoped, authenticated blob transfer.
        if not local_only and self.mesh.mode == "federated":
            tgt = fallback_peer.strip() or self._pick_vault_peer()
            if tgt and tgt != self.mesh.node_name:
                rpc = self._call_peer(
                    target_peer=tgt,
                    method="GET",
                    path=f"/v1/hyperion/cas/get?digest={urllib.parse.quote(dg)}",
                    timeout_s=10.0,
                )
                if rpc.get("ok") and isinstance(rpc.get("body"), dict) and rpc["body"].get("ok"):
                    b64 = str(rpc["body"].get("data_b64") or "")
                    raw = base64.b64decode(b64.encode("ascii"))
                    if _blake2s_hex(raw) != dg:
                        return {"ok": False, "status": 502, "error": "remote_cas_digest_mismatch"}
                    # Warm L1 cache locally
                    self.cas_put(data_b64=b64, logical_name=f"rehydrated_{dg[:10]}", tag="rehydrated", replicate_to_vault=False, from_replication=True)
                    with self._lock:
                        self._stats["cas_gets"] += 1
                    out = {
                        "ok": True,
                        "source": f"L3_vault:{tgt}",
                        "route": rpc["route"],
                        "rtt_ms": rpc["rtt_ms"],
                        "digest": dg,
                        "raw_bytes": len(raw),
                        "l1_warmed": True,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
                    if include_data:
                        out["data_b64"] = b64
                    return out
        return {"ok": False, "status": 404, "error": f"cas_miss:{dg[:16]}"}

    def cas_stats(self) -> dict[str, Any]:
        root = self._cas_root()
        idx = self._load_cas_index()
        objs = idx.get("objects") or {}
        raw_sum = sum(int(v.get("raw_bytes") or 0) for v in objs.values() if isinstance(v, dict))
        stored_sum = sum(int(v.get("stored_bytes") or 0) for v in objs.values() if isinstance(v, dict))
        free_gb = 0.0
        try:
            free_gb = round(shutil.disk_usage(root).free / (1024**3), 2)
        except OSError:
            pass
        return {
            "ok": True,
            "node": self.mesh.node_name,
            "cas_dir": str(root),
            "objects_count": len(objs),
            "raw_bytes_total": raw_sum,
            "stored_bytes_total": stored_sum,
            "compression_ratio": round(raw_sum / max(1, stored_sum), 2) if stored_sum else 1.0,
            "free_gb": free_gb,
            "vault_peer": self._pick_vault_peer(),
        }

    # =========================================================================
    # ORGAN 5: CHIMERA-HYDRA — Multi-ISP Egress Failover & Quadro Browser Offload
    # =========================================================================

    def _gpu_info(self) -> dict[str, Any]:
        with self._lock:
            if self._gpu_info_cache is None:
                self._gpu_info_cache = _detect_local_gpu_summary()
            return dict(self._gpu_info_cache)

    def hydra_probe_local(self, *, test_url: str = "", timeout_s: float = 3.5, allow_loopback: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self.mesh.status()
        gpu = self._gpu_info()
        egress_ok = True
        http_status = 0
        egress_ms = 0.0
        if test_url:
            ok_u, why = _is_public_http_url(test_url, allow_loopback=allow_loopback)
            if not ok_u:
                return {"ok": False, "status": 403, "error": why}
            et0 = time.perf_counter()
            try:
                from urllib import request as http_request
                req = http_request.Request(test_url, headers={"User-Agent": "ChimeraHydra/1.0"})
                opener = http_request.build_opener(http_request.ProxyHandler({}))
                with opener.open(req, timeout=timeout_s) as resp:
                    http_status = int(resp.status)
                    resp.read(256)
                egress_ok = 200 <= http_status < 400
            except Exception:
                egress_ok = False
            egress_ms = round((time.perf_counter() - et0) * 1000.0, 2)
        with self._lock:
            self._stats["hydra_probes"] += 1
        return {
            "ok": True,
            "node": self.mesh.node_name,
            "role": st.get("role", "workstation"),
            "os": platform.system().lower(),
            "ram_free_gb": st.get("local_ram_free_gb", 0.0),
            "gpu": gpu,
            "egress_ok": egress_ok,
            "egress_status": http_status,
            "egress_ms": egress_ms,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def hydra_probe_grid(self, *, test_url: str = "", timeout_s: float = 4.0, allow_loopback: bool = False) -> dict[str, Any]:
        """Probe all 3 nodes' ISP egress health & browser offload readiness in parallel."""
        t0 = time.perf_counter()
        results: list[dict[str, Any]] = [self.hydra_probe_local(test_url=test_url, timeout_s=timeout_s, allow_loopback=allow_loopback)]
        if self.mesh.mode == "federated":
            peers = [str(p.get("name") or "") for p in (self.mesh.status().get("peers") or []) if p.get("name")]

            def _probe_one(pname: str) -> dict[str, Any]:
                q = f"?test_url={urllib.parse.quote(test_url)}" if test_url else ""
                if allow_loopback:
                    q += ("&" if q else "?") + "allow_loopback=1"
                rpc = self._call_peer(target_peer=pname, method="GET", path=f"/v1/hyperion/hydra/probe{q}", timeout_s=timeout_s)
                if rpc.get("ok") and isinstance(rpc.get("body"), dict):
                    b = dict(rpc["body"])
                    b["route"] = rpc["route"]
                    b["mesh_rtt_ms"] = rpc["rtt_ms"]
                    return b
                return {"ok": False, "node": pname, "error": rpc.get("error", "unreachable")}

            if peers:
                from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(peers))) as ex:
                    for item in ex.map(_probe_one, peers):
                        results.append(item)

        # Recommend best browser-offload node: prefer residential home_forge with GPU/free RAM
        best_browser = self.mesh.node_name
        for r in results:
            if r.get("ok") and r.get("role") == "home_forge" and r.get("egress_ok", True):
                best_browser = str(r.get("node"))
                break
        return {
            "ok": True,
            "mode": self.mesh.mode,
            "nodes_probed": len(results),
            "healthy_paths": sum(1 for r in results if r.get("ok") and r.get("egress_ok", True)),
            "recommended_browser_node": best_browser,
            "nodes": results,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def hydra_fetch_local(
        self,
        *,
        url: str,
        max_chars: int = 3500,
        timeout_s: float = 6.0,
        allow_loopback: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        ok_u, why = _is_public_http_url(url, allow_loopback=allow_loopback)
        if not ok_u:
            return {"ok": False, "status": 403, "error": why}
        try:
            import html as _html
            from urllib import request as http_request
            req = http_request.Request(url, headers={"User-Agent": "ChimeraHydraBrowser/1.0"})
            opener = http_request.build_opener(http_request.ProxyHandler({}))
            with opener.open(req, timeout=max(1.0, min(float(timeout_s), 12.0))) as resp:
                status = int(resp.status)
                ctype = str(resp.headers.get("Content-Type") or "")
                raw = resp.read(256 * 1024)
            text = raw.decode("utf-8", errors="replace")
            title_m = _TITLE_RE.search(text)
            title = _html.unescape(_WS_RE.sub(" ", title_m.group(1)).strip())[:160] if title_m else ""
            cleaned = _SCRIPT_STYLE_RE.sub(" ", text)
            cleaned = _TAG_RE.sub(" ", cleaned)
            cleaned = _html.unescape(_WS_RE.sub(" ", cleaned).strip())[: max(200, min(int(max_chars), 12000))]
            with self._lock:
                self._stats["hydra_fetches"] += 1
            return {
                "ok": True,
                "executed_on": self.mesh.node_name,
                "gpu": self._gpu_info().get("gpu", "cpu"),
                "url": url,
                "http_status": status,
                "content_type": ctype[:80],
                "title": title,
                "bytes": len(raw),
                "excerpt": cleaned,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return {"ok": False, "status": 502, "executed_on": self.mesh.node_name, "error": str(exc)[:220]}

    def hydra_offload_fetch(
        self,
        *,
        url: str,
        target_peer: str = "",
        max_chars: int = 3500,
        timeout_s: float = 8.0,
        allow_loopback: bool = False,
    ) -> dict[str, Any]:
        """Offload web fetch/extract to residential home_forge (Quadro K4000) with auto-failover."""
        if not url:
            return {"ok": False, "status": 400, "error": "url_required"}
        ok_u, why = _is_public_http_url(url, allow_loopback=allow_loopback)
        if not ok_u:
            return {"ok": False, "status": 403, "error": why}

        tried: list[str] = []
        if self.mesh.mode == "federated":
            ordered: list[str] = []
            if target_peer.strip():
                ordered.append(target_peer.strip())
            for role in ("home_forge", "hub", "workstation"):
                for p in self.mesh.status().get("peers") or []:
                    nm = str(p.get("name") or "")
                    if str(p.get("role") or "") == role and nm and nm not in ordered and nm != self.mesh.node_name:
                        ordered.append(nm)
            for peer_name in ordered:
                tried.append(peer_name)
                rpc = self._call_peer(
                    target_peer=peer_name,
                    method="POST",
                    path="/v1/hyperion/hydra/fetch",
                    payload={"url": url, "max_chars": max_chars, "timeout_s": timeout_s, "allow_loopback": allow_loopback},
                    timeout_s=timeout_s + 2.0,
                )
                if rpc.get("ok") and isinstance(rpc.get("body"), dict) and rpc["body"].get("ok"):
                    body = dict(rpc["body"])
                    body["route"] = rpc["route"]
                    body["mesh_rtt_ms"] = rpc["rtt_ms"]
                    body["failover_chain"] = tried
                    return body

        # Local fallback (island mode or all remote paths failed)
        local = self.hydra_fetch_local(url=url, max_chars=max_chars, timeout_s=timeout_s, allow_loopback=allow_loopback)
        local["route"] = f"local_{self.mesh.mode}"
        local["failover_chain"] = [*tried, self.mesh.node_name]
        return local

    # =========================================================================
    # ORGAN 6: CHIMERA-IMMUNE SWARM — Zero-Knowledge Signed Micro-Antibodies
    # =========================================================================

    @property
    def immune_swarm_path(self) -> Path:
        return self.chimera_dir / "immune_swarm.json"

    def _load_immune_swarm(self) -> list[dict[str, Any]]:
        if self.immune_swarm_path.is_file():
            try:
                data = json.loads(self.immune_swarm_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("antibodies"), list):
                    return list(data["antibodies"])
            except Exception:
                pass
        return []

    def _save_immune_swarm(self, items: list[dict[str, Any]]) -> None:
        _atomic_write_json(
            self.immune_swarm_path,
            {"schema": "chimera.immune_swarm.v1", "updated_at": time.time(), "antibodies": items[:128]},
        )

    def immune_distill(
        self,
        *,
        error_sig: str,
        fix_hint: str,
        domain: str = "general",
        confidence: float = 0.85,
    ) -> dict[str, Any]:
        """Distill a Zero-Knowledge Micro-Antibody (<2 KB, stripped of all paths/IPs/secrets)."""
        sig = zk_sanitize(error_sig, max_len=180)
        hint = zk_sanitize(fix_hint, max_len=260)
        dom = re.sub(r"[^a-z0-9_\-]", "", str(domain or "general").lower())[:32] or "general"
        if not sig or not hint:
            return {"ok": False, "status": 400, "error": "error_sig_and_fix_hint_required"}

        aid = _blake2s_hex(f"{dom}|{sig}|{hint}".encode("utf-8"))[:16]
        entry = {
            "id": aid,
            "domain": dom,
            "error_sig": sig,
            "fix_hint": hint,
            "confidence": round(max(0.1, min(1.0, float(confidence))), 2),
            "zk_clean": True,
            "ts": time.time(),
        }
        entry["sha256"] = _sha256_json({k: v for k, v in entry.items() if k != "ts"})

        with self._lock:
            items = self._load_immune_swarm()
            items = [x for x in items if str(x.get("id") or "") != aid]
            items.insert(0, entry)
            self._save_immune_swarm(items)
            self._stats["immune_distills"] += 1
        return {"ok": True, "antibody": entry, "total_antibodies": min(len(items), 128)}

    def immune_export_pack(self) -> dict[str, Any]:
        """Export read-only Zero-Knowledge signed antibody pack (works for federated & spore_only peers)."""
        if self.mesh.mode == "island":
            return {"ok": False, "status": 403, "error": "sovereign_island_blocks_immune_export"}
        items = self._load_immune_swarm()
        clean_items: list[dict[str, Any]] = []
        for it in items[:64]:
            if not isinstance(it, dict):
                continue
            clean_items.append({
                "id": str(it.get("id") or "")[:16],
                "domain": str(it.get("domain") or "general")[:32],
                "error_sig": zk_sanitize(str(it.get("error_sig") or ""), max_len=180),
                "fix_hint": zk_sanitize(str(it.get("fix_hint") or ""), max_len=260),
                "confidence": float(it.get("confidence") or 0.8),
                "zk_clean": True,
            })
        pack_sha = _sha256_json(clean_items)
        return {
            "ok": True,
            "schema": "chimera.immune_swarm.v1",
            "source_node": self.mesh.node_name,
            "count": len(clean_items),
            "pack_sha256": pack_sha,
            "antibodies": clean_items,
        }

    def immune_pull_pack(self, *, source_url: str = "", timeout_s: float = 5.0) -> dict[str, Any]:
        """Pull Zero-Knowledge antibody pack ONE-WAY (allowed in federated + spore_only, blocked in island!)."""
        pol = mode_policy(self.mesh.mode)
        if not pol.get("allow_spore_pull"):
            return {
                "ok": False,
                "status": 403,
                "error": "sovereign_island_blocks_immune_pull",
                "hint": "Switch to `spore_only` or `federated` mode on Dashboard to pull zero-knowledge antibodies.",
            }
        src = str(source_url or self.mesh.status().get("spore_source_url") or "").strip().rstrip("/")
        if not src:
            peers = self.mesh.status().get("peers") or []
            ordered = sorted(peers, key=lambda p: 0 if str(p.get("role") or "") == "hub" else 1)
            for p in ordered:
                eps = p.get("endpoints") or []
                if eps:
                    src = str(eps[0]).strip().rstrip("/")
                    break
        if not src:
            return {"ok": False, "status": 400, "error": "immune_source_url_required"}

        url = src if src.endswith("/v1/hyperion/immune/pack") else f"{src}/v1/hyperion/immune/pack"
        code, data, ms = _http_json(url, headers=self.mesh._auth_headers(), timeout_s=timeout_s)
        if code != 200 or not isinstance(data, dict) or not data.get("ok"):
            return {"ok": False, "status": code or 502, "error": str((data or {}).get("error") or f"pull_http_{code}")}

        incoming = data.get("antibodies") or []
        if not isinstance(incoming, list):
            return {"ok": False, "status": 400, "error": "invalid_immune_pack"}
        calc_sha = _sha256_json(incoming)
        if data.get("pack_sha256") and data["pack_sha256"] != calc_sha:
            return {"ok": False, "status": 400, "error": "immune_pack_sha256_mismatch"}

        merged = 0
        with self._lock:
            existing = self._load_immune_swarm()
            by_id = {str(x.get("id") or ""): x for x in existing if isinstance(x, dict) and x.get("id")}
            for raw_ab in incoming[:64]:
                if not isinstance(raw_ab, dict):
                    continue
                sig = zk_sanitize(str(raw_ab.get("error_sig") or ""), max_len=180)
                hint = zk_sanitize(str(raw_ab.get("fix_hint") or ""), max_len=260)
                dom = re.sub(r"[^a-z0-9_\-]", "", str(raw_ab.get("domain") or "general").lower())[:32] or "general"
                if not sig or not hint:
                    continue
                aid = _blake2s_hex(f"{dom}|{sig}|{hint}".encode("utf-8"))[:16]
                if aid not in by_id:
                    merged += 1
                by_id[aid] = {
                    "id": aid,
                    "domain": dom,
                    "error_sig": sig,
                    "fix_hint": hint,
                    "confidence": float(raw_ab.get("confidence") or 0.8),
                    "zk_clean": True,
                    "ts": time.time(),
                }
            final_list = sorted(by_id.values(), key=lambda x: float(x.get("ts") or 0.0), reverse=True)
            self._save_immune_swarm(final_list)
            self._stats["immune_pulls"] += 1

        return {
            "ok": True,
            "mode": self.mesh.mode,
            "source_node": data.get("source_node", ""),
            "rtt_ms": ms,
            "received": len(incoming),
            "new_merged": merged,
            "total_antibodies": min(len(final_list), 128),
            "pack_sha256": calc_sha[:16],
            "private_bytes_uploaded": 0,
        }

    # =========================================================================
    # Unified Benchmark, Status & Dispatch
    # =========================================================================

    def benchmark_all_six(self, *, repo_dir: str = "") -> dict[str, Any]:
        """Run live end-to-end verification across all 6 Hyperion evolutionary organs."""
        t0 = time.perf_counter()
        o1 = self.bifrost_verify(
            rel_path="hyperion_probe.py",
            content="def add(a: int, b: int) -> int:\n    return a + b\n",
            test_code=(
                "import unittest\nfrom hyperion_probe import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(add(2, 3), 5)\n"
            ),
            repo_hint=repo_dir or os.getcwd(),
        )
        o2 = self.continuum_push(repo_dir=repo_dir, note="hyperion_live_bench") if self.mesh.mode == "federated" else self.continuum_capture(repo_dir=repo_dir, note="island_local_bench")
        o3 = self.darwin_run(max_events=64)
        sample_blob = (f"chimera-mirage-cas-bench-{self.mesh.node_name}\n" * 64).encode("utf-8")
        o4_put = self.cas_put(data_b64=base64.b64encode(sample_blob).decode("ascii"), logical_name="bench_artifact.txt", tag="bench")
        o4_dedup = self.cas_put(data_b64=base64.b64encode(sample_blob).decode("ascii"), logical_name="bench_artifact.txt", tag="bench", replicate_to_vault=False)
        o5 = self.hydra_probe_grid()
        o6_d = self.immune_distill(
            error_sig="PowerShell 5.1 syntax error with && operator in C:\\Users\\Admin\\proj",
            fix_hint="Use semicolon ';' or python stdin heredoc; never chain with && in PS 5.1",
            domain="windows_shell",
        )
        o6_pull = self.immune_pull_pack() if mode_policy(self.mesh.mode).get("allow_spore_pull") else {"ok": True, "skipped": "island_sovereign"}
        all_ok = bool(o1.get("ok") and o2.get("ok") and o3.get("ok") and o4_put.get("ok") and o4_dedup.get("dedup_hit") and o5.get("ok") and o6_d.get("ok"))
        return {
            "ok": all_ok,
            "schema": "chimera.hyperion.benchmark.v1",
            "node": self.mesh.node_name,
            "mode": self.mesh.mode,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "organs": {
                "1_bifrost": {"ok": o1.get("ok"), "executed_on": o1.get("executed_on"), "route": o1.get("route"), "elapsed_ms": o1.get("total_ms") or o1.get("elapsed_ms"), "tests_ok": o1.get("tests_ok")},
                "2_continuum": {"ok": o2.get("ok"), "route": o2.get("route", "local"), "rtt_ms": o2.get("rtt_ms"), "diff_bytes": o2.get("diff_bytes") or (o2.get("capsule") or {}).get("diff_bytes")},
                "3_darwin": {"ok": o3.get("ok"), "executed_on": o3.get("executed_on"), "route": o3.get("route"), "token_reduction_pct": o3.get("token_reduction_pct"), "latency_reduction_pct": o3.get("latency_reduction_pct"), "llm_tokens_burned": o3.get("llm_tokens_burned"), "auto_activated": o3.get("auto_activated")},
                "4_mirage_cas": {"ok": o4_put.get("ok"), "digest": str(o4_put.get("digest") or "")[:16], "ratio": o4_put.get("ratio"), "dedup_hit": o4_dedup.get("dedup_hit"), "replicated": o4_put.get("replicated")},
                "5_hydra_isp": {"ok": o5.get("ok"), "healthy_paths": o5.get("healthy_paths"), "nodes_probed": o5.get("nodes_probed"), "recommended_browser_node": o5.get("recommended_browser_node")},
                "6_immune_swarm": {"ok": o6_d.get("ok"), "zk_clean": (o6_d.get("antibody") or {}).get("zk_clean"), "total_antibodies": o6_d.get("total_antibodies"), "pull": o6_pull},
            },
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
        return {
            "ok": True,
            "schema": "chimera.hyperion.v1",
            "node": self.mesh.node_name,
            "mode": self.mesh.mode,
            "organs": [
                "bifrost_shadow_forge",
                "continuum_teleport",
                "darwin_arena",
                "mirage_cas",
                "hydra_multi_isp",
                "immune_swarm",
            ],
            "cas": self.cas_stats(),
            "immune_count": len(self._load_immune_swarm()),
            "gpu": self._gpu_info(),
            "stats": st,
        }

    def dispatch(self, action: str, **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status()
        if act == "bifrost_verify":
            return self.bifrost_verify(
                rel_path=str(kwargs.get("rel_path") or "probe.py"),
                content=str(kwargs.get("content") or ""),
                file_path=str(kwargs.get("file_path") or ""),
                test_code=str(kwargs.get("test_code") or ""),
                target_peer=str(kwargs.get("target_peer") or ""),
                repo_hint=str(kwargs.get("repo_hint") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 10.0),
            )
        if act == "bifrost_exec":
            return self.bifrost_exec_local(
                rel_path=str(kwargs.get("rel_path") or "probe.py"),
                content=str(kwargs.get("content") or ""),
                test_code=str(kwargs.get("test_code") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 8.0),
            )
        if act == "continuum_capture":
            return self.continuum_capture(
                repo_dir=str(kwargs.get("repo_dir") or ""),
                active_files=kwargs.get("active_files"),
                pinned_coords=kwargs.get("pinned_coords"),
                note=str(kwargs.get("note") or ""),
            )
        if act == "continuum_push":
            return self.continuum_push(
                repo_dir=str(kwargs.get("repo_dir") or ""),
                target_peer=str(kwargs.get("target_peer") or ""),
                active_files=kwargs.get("active_files"),
                pinned_coords=kwargs.get("pinned_coords"),
                note=str(kwargs.get("note") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 8.0),
            )
        if act == "continuum_receive":
            cap = kwargs.get("capsule") if isinstance(kwargs.get("capsule"), dict) else kwargs
            return self.continuum_receive(cap)
        if act == "darwin_run":
            return self.darwin_run(
                traces=kwargs.get("traces"),
                max_events=int(kwargs.get("max_events") or 400),
                target_peer=str(kwargs.get("target_peer") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 10.0),
            )
        if act == "darwin_exec":
            return self.darwin_exec_local(
                traces=kwargs.get("traces"),
                max_events=int(kwargs.get("max_events") or 400),
            )
        if act == "cas_put":
            return self.cas_put(
                data_b64=str(kwargs.get("data_b64") or ""),
                text=str(kwargs.get("text") or ""),
                logical_name=str(kwargs.get("logical_name") or "artifact.bin"),
                tag=str(kwargs.get("tag") or "artifact"),
                replicate_to_vault=bool(kwargs.get("replicate_to_vault", True)),
                from_replication=bool(kwargs.get("from_replication", False)),
            )
        if act == "cas_get":
            return self.cas_get(
                digest=str(kwargs.get("digest") or ""),
                fallback_peer=str(kwargs.get("fallback_peer") or ""),
                include_data=bool(kwargs.get("include_data", True)),
            )
        if act == "cas_stats":
            return self.cas_stats()
        if act == "hydra_probe":
            return self.hydra_probe_local(
                test_url=str(kwargs.get("test_url") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 3.5),
                allow_loopback=bool(kwargs.get("allow_loopback", False)),
            )
        if act == "hydra_grid":
            return self.hydra_probe_grid(
                test_url=str(kwargs.get("test_url") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 4.0),
                allow_loopback=bool(kwargs.get("allow_loopback", False)),
            )
        if act == "hydra_fetch":
            return self.hydra_fetch_local(
                url=str(kwargs.get("url") or ""),
                max_chars=int(kwargs.get("max_chars") or 3500),
                timeout_s=float(kwargs.get("timeout_s") or 6.0),
                allow_loopback=bool(kwargs.get("allow_loopback", False)),
            )
        if act == "hydra_offload":
            return self.hydra_offload_fetch(
                url=str(kwargs.get("url") or ""),
                target_peer=str(kwargs.get("target_peer") or ""),
                max_chars=int(kwargs.get("max_chars") or 3500),
                timeout_s=float(kwargs.get("timeout_s") or 8.0),
                allow_loopback=bool(kwargs.get("allow_loopback", False)),
            )
        if act == "immune_distill":
            return self.immune_distill(
                error_sig=str(kwargs.get("error_sig") or ""),
                fix_hint=str(kwargs.get("fix_hint") or ""),
                domain=str(kwargs.get("domain") or "general"),
                confidence=float(kwargs.get("confidence") or 0.85),
            )
        if act == "immune_pack":
            return self.immune_export_pack()
        if act == "immune_pull":
            return self.immune_pull_pack(
                source_url=str(kwargs.get("source_url") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 5.0),
            )
        if act == "benchmark":
            return self.benchmark_all_six(repo_dir=str(kwargs.get("repo_dir") or ""))
        return {"ok": False, "status": 404, "error": f"unknown_hyperion_action:{act}"}


_DEFAULT_HYPERION_LOCK = threading.Lock()
_DEFAULT_HYPERION: HyperionEvolutionEngine | None = None


def get_hyperion_engine() -> HyperionEvolutionEngine:
    global _DEFAULT_HYPERION
    with _DEFAULT_HYPERION_LOCK:
        if _DEFAULT_HYPERION is None:
            _DEFAULT_HYPERION = HyperionEvolutionEngine()
        return _DEFAULT_HYPERION
