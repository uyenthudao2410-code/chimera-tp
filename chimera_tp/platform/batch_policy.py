"""Bounded, passive resource policy for a single Chimera daemon.

Only the host operator can select a trial mode. Never change a process priority,
a system setting or the placement of arbitrary commands as an admission side effect.
"""
from __future__ import annotations

import functools
import hashlib
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

MODES = ("legacy", "shadow", "lab")


def configured_mode() -> str:
    value = os.environ.get("CHIMERA_BATCH_MODE", "").lower().strip()
    return value if value in MODES else "legacy"


@dataclass(frozen=True, slots=True)
class Pressure:
    cpu_pct: float | None = None
    commit_pct: float | None = None
    free_gib: float | None = None

    @property
    def level(self) -> str:
        if ((self.commit_pct is not None and self.commit_pct >= 90)
                or (self.cpu_pct is not None and self.cpu_pct >= 80)
                or (self.free_gib is not None and self.free_gib <= 2.5)):
            return "high"
        if (self.cpu_pct is None or self.free_gib is None
                or (os.name == "nt" and self.commit_pct is None)):
            return "unknown"
        if (self.cpu_pct >= 65 or self.free_gib <= 4
                or (self.commit_pct is not None and self.commit_pct >= 82)):
            return "busy"
        return "normal"


def _reading(value, maximum=math.inf) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= maximum:
        return float(value)
    return None


class HostPressure:
    """Sample at most four times a second, on demand. No sampler thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._host = None
        self._sample = Pressure()
        self._last = float("-inf")

    def __call__(self) -> Pressure:
        with self._lock:
            now = time.monotonic()
            if now - self._last < 0.25:
                return self._sample
            first = self._host is None
            try:
                if first:
                    from ..host_governor import HostYieldGovernor
                    self._host = HostYieldGovernor()
                host = self._host.get_host_metrics()
                cpu = _reading(host.get("cpu_pct"), 100)
                commit = None
                if os.name == "nt":
                    from .win_agent_turbo import get_windows_commit_telemetry
                    memory = get_windows_commit_telemetry()
                    if memory.get("ok"):
                        commit = _reading(memory.get("commit_used_pct"), 100)
                    if first:
                        cpu = None  # GetSystemTimes needs a second observation.
                free = _reading(host.get("free_ram_gb")) if host.get("ram_measured") else None
                self._sample = Pressure(cpu, commit, free)
            except Exception:
                self._sample = Pressure()
            self._last = now
            return self._sample


@dataclass(frozen=True, slots=True)
class Limits:
    total: int
    compute: int
    heavy: int
    browser: int

    @classmethod
    def for_host(cls, total: int, sample: Pressure) -> Limits:
        level = sample.level
        # A busy CPU is a reason to limit sustained work. Short metadata
        # operations can still be concurrent unless memory is also scarce.
        if ((sample.commit_pct is not None and sample.commit_pct >= 96)
                or (sample.free_gib is not None and sample.free_gib <= 2.5)):
            return cls(min(total, 5), min(total, 2), 1, 1)
        if level == "high":
            return cls(total, min(total, 5), 1, 1)
        if level != "normal":
            return cls(total, min(total, 6), 1, 1)
        return cls(total, min(total, 7), min(total, 2), min(total, 2))


def default_capacity() -> int:
    # Leave headroom for the foreground. This limits tasks, never CPU affinity.
    return max(1, min(12, os.cpu_count() or 4))


def managed_command(run):
    """Route direct-exec and macro DAG commands through the same local budget."""
    @functools.wraps(run)
    def dispatch(self, argv, **kw):
        mode = configured_mode()
        if mode == "legacy" or not argv or not isinstance(argv, list):
            return run(self, argv, **kw)
        from .batch_scheduler import shared_scheduler

        return shared_scheduler().run_local(
            Path(kw.get("cwd", ".")).resolve(), argv, lambda: run(self, argv, **kw),
            shadow=mode == "shadow",
        )
    return dispatch


def project_key(path: Path) -> bytes:
    return hashlib.blake2s(os.fsencode(os.path.normcase(path)), digest_size=16).digest()


def task_key(project: bytes, argv: list[str]) -> bytes:
    """Commands are transient. Keep only bounded, opaque keys in host telemetry."""
    digest = hashlib.blake2s(project, digest_size=16)
    for arg in argv:
        digest.update(b"\0")
        digest.update(arg.encode("utf-8", "surrogatepass"))
    return digest.digest()


def native_git_probe(argv: list[str]) -> list[str]:
    """Resolve only opted-in metadata queries in a standard Git for Windows tree.

    Do not consult the project directory or change PATH. An explicit wrapper or
    an unknown layout must keep its original behaviour. Never retry execution.
    """
    if os.name != "nt" or not argv:
        return argv
    install = os.environ.get("ProgramFiles")
    if not install or not Path(install).is_absolute():
        return argv
    return _resolve_git_probe(argv, Path(install) / "Git")


def _resolve_git_probe(argv: list[str], root: Path) -> list[str]:
    if argv[1:4] != ["--no-optional-locks", "-c", "core.fsmonitor=false"]:
        return argv
    query = argv[4:]
    if not (
        query in (["rev-parse", "--is-inside-work-tree"], ["rev-parse", "--show-object-format"],
                  ["rev-parse", "--show-toplevel"], ["rev-parse", "--git-dir"])
        or (len(query) >= 3 and query[:2] == ["ls-files", "--"])
    ):
        return argv
    shim = root / "cmd" / "git.exe"
    native = root / "mingw64" / "bin" / "git.exe"
    if Path(argv[0]) != shim:
        return argv
    try:
        if (shim.is_file() and native.is_file() and shim.resolve(strict=True) == shim
                and native.resolve(strict=True) == native):
            return [str(native), *argv[1:]]
    except (OSError, RuntimeError, ValueError):
        pass
    return argv


def workload(argv: list[str]) -> str:
    """A scheduling estimate only. Never a trust or cache classification."""
    exe = Path(argv[0]).stem.lower()
    args = [item.lower() for item in argv[1:9]]
    if exe in {"playwright", "chrome", "chromium", "msedge", "cypress"} or (
            exe in {"npx", "npm", "pnpm", "yarn", "python", "python3", "node"}
            and any(item in {"playwright", "cypress", "test:e2e", "e2e"} for item in args)):
        return "browser"
    if exe in {"msbuild", "cl", "cmake", "ninja", "make", "cargo", "rustc", "tsc",
               "webpack", "vite", "gradle", "mvn", "llama-server", "llama-cli"}:
        return "heavy"
    if exe in {"npm", "npx", "pnpm", "yarn", "bun", "dotnet"} and any(
            item in {"build", "test", "publish", "install", "restore", "tsc", "vite"} for item in args):
        return "heavy"
    if exe in {"pytest", "py.test"} or (exe.startswith("python") and "pytest" in args):
        # A whole suite or pytest-xdist is expensive. A targeted file can share.
        if any(item.startswith("-n") for item in args) or not any(".py" in item for item in args):
            return "heavy"
    if exe == "git":
        cursor = 0
        while cursor < len(argv) - 1:
            arg = argv[cursor + 1]
            if arg in {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}:
                cursor += 2
            elif arg.startswith("-"):
                cursor += 1
            else:
                if arg in {"status", "ls-files", "rev-parse", "diff", "show", "ls-tree", "cat-file"}:
                    return "light"
                break
    if exe in {"rg", "grep", "findstr", "cat", "ls", "echo"}:
        return "light"
    return "compute"
