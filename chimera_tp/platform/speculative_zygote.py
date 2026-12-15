"""Warm pytest runner with bounded, content-addressed local proofs.

A worker keeps pytest warm for one project and one environment at a time.
Direct and indirect project modules must be imported anew on every run.
ThinkTimeSpeculativeExecutor can start a check in the background after edits.
"""

from __future__ import annotations

import collections
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .verification_inputs import CACHE_TTL, capture, environment_id

# Persistent worker script run inside `python -u -c <_ZYGOTE_WORKER_CODE>`
_ZYGOTE_WORKER_CODE = r"""
import contextlib, importlib, io, json, os, sys, time
import pytest

original_path = sys.path[:]
original_env = dict(os.environ)
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    try:
        req = json.loads(raw)
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
        continue
    if req.get("cmd") == "ping":
        sys.stdout.write(json.dumps({"ok": True, "pong": True, "pid": os.getpid()}) + "\n")
        sys.stdout.flush()
        continue
    if req.get("cmd") == "quit":
        break
    repo = str(req.get("repo") or "")
    test_args = list(req.get("pytest_args") or [])
    t0 = time.perf_counter()
    sys.path[:] = [repo, *original_path]
    # Rewriting an untouched empty value can drop it from Windows child
    # environments, including Git's inherited credential-reset settings.
    for key in os.environ.keys() - original_env.keys():
        del os.environ[key]
    for key, value in original_env.items():
        if os.environ.get(key) != value:
            os.environ[key] = value
    # -B alone still reads stale timestamp-based bytecode. Use a new,
    # unpopulated location for both normal imports and pytest rewriting.
    sys.dont_write_bytecode = True
    sys.pycache_prefix = req["pycache_prefix"]
    repo_prefix = os.path.normcase(os.path.realpath(repo)) + os.sep
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if origin and os.path.normcase(os.path.abspath(origin)).startswith(repo_prefix):
            sys.modules.pop(name, None)
    importlib.invalidate_caches()
    old_cwd = os.getcwd()
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    rc = 1
    try:
        if repo and os.path.isdir(repo):
            os.chdir(repo)
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = int(pytest.main(["-q", "--tb=short", "--no-header", "-o", "cache_dir=.pytest_cache", *test_args]))
    except SystemExit as se:
        rc = int(se.code) if isinstance(se.code, int) else 1
    except Exception as exc:
        buf_err.write(f"ZygoteException: {exc}\n")
        rc = 2
    finally:
        try:
            os.chdir(old_cwd)
        except OSError:
            pass
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    out_txt = (buf_out.getvalue() + "\n" + buf_err.getvalue()).strip()
    sys.stdout.write(json.dumps({"ok": rc == 0, "rc": rc, "elapsed_ms": ms, "output": out_txt[-6000:]}) + "\n")
    sys.stdout.flush()
"""


def compute_transitive_blake2s(repo: Path, files: list[Path]) -> str:
    """Legacy interface. A partial input tree deliberately produces a nonce."""
    return capture(repo, ["pytest", [str(p) for p in files]], executables=(sys.executable,)).key


class WindowsPytestZygote:
    """Persistent warm in-RAM pytest worker + Transitive BLAKE2s Proof Cache."""

    def __init__(self, *, max_proof_entries: int = 128) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._proof_cache: collections.OrderedDict[str, tuple[float, dict[str, Any]]] = collections.OrderedDict()
        self._environment = ""
        self._workspace: Path | None = None
        self._max_proof = max(16, int(max_proof_entries))
        self._stats = {
            "zygote_spawns": 0,
            "zygote_runs": 0,
            "proof_cache_hits": 0,
            "last_run_ms": 0.0,
        }

    def _ensure_worker_locked(self, root: Path | None = None) -> subprocess.Popen[str]:
        current = environment_id()
        if current != self._environment or (
            root is not None and self._workspace is not None and self._workspace != root
        ):
            self._close_locked()
        self._environment = current
        if root is not None:
            self._workspace = root
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            [sys.executable, "-B", "-u", "-c", _ZYGOTE_WORKER_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._stats["zygote_spawns"] += 1
        # Warm-up handshake
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(json.dumps({"cmd": "ping"}) + "\n")
        self._proc.stdin.flush()
        _ = self._proc.stdout.readline()
        return self._proc

    def warm(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        with self._lock:
            p = self._ensure_worker_locked()
            pid = p.pid
        return {"ok": True, "worker_pid": pid, "warm_ms": round((time.perf_counter() - t0) * 1000.0, 2)}

    def run_tests(
        self,
        repo: str | Path,
        pytest_args: list[str],
        *,
        edited_files: list[str] | None = None,
        use_proof_cache: bool = True,
    ) -> dict[str, Any]:
        """Reuse only successful checks on stable local inputs."""
        from copy import deepcopy

        t0 = time.perf_counter()
        repo_p = Path(repo).resolve()
        policy = ["pytest_zygote", list(pytest_args), list(edited_files or [])]
        disabled = "" if use_proof_cache else "disabled"
        targets = [arg.split("::")[0] for arg in pytest_args if not arg.startswith("-")]
        if not targets or any(not (repo_p / t).resolve().is_relative_to(repo_p)
                              for t in [*targets, *(edited_files or [])]):
            disabled = "ambiguous_targets"

        def snapshot():
            return capture(repo_p, policy, executables=(sys.executable,), disabled=disabled)

        # Snapshot only after acquiring the worker. Another test may have
        # changed the workspace while this request waited in the queue.
        with self._lock:
            before = snapshot()
            proof_key = before.key
            cached = self._proof_cache.get(proof_key) if before.reusable else None
            if cached and time.monotonic() - cached[0] <= CACHE_TTL:
                self._proof_cache.move_to_end(proof_key)
                self._stats["proof_cache_hits"] += 1
                return {
                    **deepcopy(cached[1]),
                    "proof_cache_hit": True,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                }
            self._proof_cache.pop(proof_key, None)

            proc = self._ensure_worker_locked(repo_p)
            assert proc.stdin is not None and proc.stdout is not None
            payload = {
                "cmd": "run",
                "repo": str(repo_p),
                "pytest_args": list(pytest_args),
            }
            from tempfile import TemporaryDirectory

            # Explicit py_compile calls ignore -B. A fresh prefix per attempt
            # prevents a failed worker leaving behind importable bytecode.
            def send(worker):
                with TemporaryDirectory(prefix="chimera-pyc-") as prefix:
                    worker.stdin.write(json.dumps(dict(payload, pycache_prefix=prefix)) + "\n")
                    worker.stdin.flush()
                    return worker.stdout.readline()

            line = send(proc)
            if not line:
                # Worker died unexpectedly — restart once
                self._proc = None
                proc = self._ensure_worker_locked(repo_p)
                assert proc.stdin is not None and proc.stdout is not None
                line = send(proc)
            res = json.loads(line) if line else {"ok": False, "rc": 2, "output": "zygote_empty_response"}
            self._stats["zygote_runs"] += 1
            self._stats["last_run_ms"] = float(res.get("elapsed_ms") or 0.0)
            changed = before.reusable and before != snapshot()

        from ..omega_spine.hyper_verbs import scalpel_traceback

        raw_out = str(res.get("output") or "")
        scalpel = scalpel_traceback(raw_out, repo_root=repo_p) if not res.get("ok") else None
        final = {
            "ok": bool(res.get("ok")),
            "rc": int(res.get("rc", 1)),
            "backend": "windows_pytest_zygote",
            "proof_cache_hit": False,
            "worker_ms": res.get("elapsed_ms", 0.0),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": (raw_out.splitlines()[-1][:200] if raw_out.splitlines() else ""),
            "scalpel": scalpel,
            "output": raw_out[:2400],
        }
        if changed:
            final.update(ok=False, rc=1, error="inputs_changed", retryable=True)
        reason = "inputs_changed" if changed else ("" if final["ok"] else "failed")
        final["receipt"] = before.receipt(reason=reason)
        if before.reusable and final["ok"]:
            with self._lock:
                self._proof_cache[proof_key] = (time.monotonic(), deepcopy(final))
                self._proof_cache.move_to_end(proof_key)
                while len(self._proof_cache) > self._max_proof:
                    self._proof_cache.popitem(last=False)
        return final

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
            return {
                "ok": True,
                "worker_alive": alive,
                "worker_pid": self._proc.pid if alive and self._proc else None,
                "proof_cache_entries": len(self._proof_cache),
                **self._stats,
            }

    def _close_locked(self) -> None:
        proc, self._proc = self._proc, None
        self._workspace = None
        if proc is None:
            return
        try:
            proc.communicate(json.dumps({"cmd": "quit"}) + "\n", timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.communicate()

    def close(self) -> None:
        with self._lock:
            self._close_locked()


class ThinkTimeSpeculativeExecutor:
    """Runs AST + impacted PytestZygote specs in background while cloud LLM spends 3-15s thinking."""

    def __init__(self, zygote: WindowsPytestZygote | None = None) -> None:
        self.zygote = zygote or WindowsPytestZygote()
        self._lock = threading.Lock()
        self._results: collections.OrderedDict[tuple[Path, str], tuple[str, dict]] = collections.OrderedDict()
        self._stats = {"speculations_launched": 0, "red_caught_early": 0, "green_prewarmed": 0, "instant_hits": 0}

    def _save(self, repo: Path, path: str, identity: str, record: dict) -> None:
        # Called with self._lock held, including syntax-only notifications.
        key = (repo, path)
        self._results[key] = (identity, record)
        self._results.move_to_end(key)
        while len(self._results) > 48:
            self._results.popitem(last=False)

    @staticmethod
    def infer_impacted_test(repo: Path, rel_path: str) -> str | None:
        p = Path(rel_path)
        if p.name.startswith("test_") and p.suffix == ".py":
            return rel_path.replace("\\", "/")
        stem = p.stem
        for cand in (f"tests/test_{stem}.py", f"tests/test_s10_{stem}.py", f"tests/test_s11_{stem}.py", f"tests/test_s12_{stem}.py"):
            if (repo / cand).is_file():
                return cand
        return None

    def trigger_after_edit(self, repo: str | Path, rel_path: str, *, run_pytest: bool = True) -> dict[str, Any]:
        """Fire instant AST check + background think-time pytest speculation right after edit_file."""
        repo_p = Path(repo).resolve()
        rel = rel_path.replace("\\", "/")
        fp = repo_p / rel
        if not fp.is_file() or fp.suffix.lower() != ".py":
            return {"launched": False, "reason": "non_python"}

        from ..omega_spine.contract_gate import python_syntax
        raw = fp.read_bytes()
        identity = hashlib.sha256(raw).hexdigest()
        check = python_syntax(raw.decode("utf-8", errors="replace"), rel)
        if not check.get("ok"):
            diagnostic = (check.get("diagnostics") or [{}])[0]
            red = {
                "ok": False,
                "stage": "ast_syntax",
                "file": rel,
                "error": f"SyntaxError: {diagnostic.get('message', 'syntax check failed')} at {rel}:{diagnostic.get('line', 1)}",
                "ts": time.time(),
            }
            with self._lock:
                self._save(repo_p, rel, identity, dict(red))
                self._stats["red_caught_early"] += 1
            return {"launched": True, "immediate_red": red}

        test_rel = self.infer_impacted_test(repo_p, rel)
        if not run_pytest or not test_rel:
            ok_ast = {"ok": True, "stage": "ast_only", "file": rel, "ts": time.time()}
            with self._lock:
                self._save(repo_p, rel, identity, ok_ast)
            return {"launched": True, "stage": "ast_only", "impacted_test": None}

        with self._lock:
            self._stats["speculations_launched"] += 1

        def _bg() -> None:
            try:
                r = self.zygote.run_tests(repo_p, [test_rel], edited_files=[rel], use_proof_cache=True)
                rec = {"ok": r["ok"], "stage": "pytest_zygote", "file": rel, "test": test_rel, "result": r, "ts": time.time()}
                with self._lock:
                    receipt = r.get("receipt", {})
                    if receipt.get("sha256") and receipt.get("reason") in ("stable", "failed"):
                        self._save(repo_p, rel, receipt["sha256"], rec)
                        self._save(repo_p, test_rel, receipt["sha256"], rec)
                    if r["ok"]:
                        self._stats["green_prewarmed"] += 1
                    else:
                        self._stats["red_caught_early"] += 1
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True, name="chimera-s12-thinktime-spec").start()
        return {"launched": True, "stage": "bg_pytest_zygote", "impacted_test": test_rel}

    def poll_result(self, rel_or_test: str, *, repo: str | Path | None = None,
                    max_age_s: float = CACHE_TTL) -> dict[str, Any] | None:
        from copy import deepcopy
        key = rel_or_test.replace("\\", "/")
        root = Path(repo).resolve() if repo else None
        with self._lock:
            # Preserve legacy callers only for unambiguous matches.
            matches = [(r, v) for (r, path), v in self._results.items()
                       if path == key and (root is None or root == r)]
            if len(matches) != 1:
                return None
            root, (identity, rec) = matches[0]
            if time.time() - rec["ts"] > min(CACHE_TTL, max_age_s):
                return None
        if rec["stage"] == "pytest_zygote":
            policy = ["pytest_zygote", [rec["test"]], [rec["file"]]]
            current = capture(root, policy, executables=(sys.executable,)).sha256
        else:
            try:
                current = hashlib.sha256((root / rec["file"]).read_bytes()).hexdigest()
            except OSError:
                return None
        if current != identity:
            return None
        with self._lock:
            self._stats["instant_hits"] += 1
        return deepcopy(rec)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"ok": True, "cached_results": len(self._results), **self._stats, "zygote": self.zygote.status()}


_GLOBAL_SPEC_EXEC: ThinkTimeSpeculativeExecutor | None = None
_GLOBAL_SPEC_LOCK = threading.Lock()


def get_speculative_executor() -> ThinkTimeSpeculativeExecutor:
    global _GLOBAL_SPEC_EXEC
    with _GLOBAL_SPEC_LOCK:
        if _GLOBAL_SPEC_EXEC is None:
            _GLOBAL_SPEC_EXEC = ThinkTimeSpeculativeExecutor()
        return _GLOBAL_SPEC_EXEC
