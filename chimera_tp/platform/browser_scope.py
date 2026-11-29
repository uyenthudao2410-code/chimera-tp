"""systemd scope for a headless Chromium Snap launched by a Chimera workload."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import peer_guard


def _group(pid: int) -> Path:
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::/"):
            return Path("/sys/fs/cgroup") / line[4:]
    raise RuntimeError("Chromium requires the provisioned cgroup v2 budget")


@dataclass(frozen=True)
class SnapScope:
    unit: str
    parent: Path
    owner: str | None

    @classmethod
    def for_caller(cls) -> SnapScope | None:
        """A guest shares the worker's actual hard limits and dies with its unit."""
        current = _group(os.getpid())
        guest = current.name == "chimera-peer-guest.service"
        defaults = peer_guard.DEFAULTS
        if guest:
            slice_name = current.parent.name
            if not re.fullmatch(r"app-chimeraguest_m[0-9]+_c[0-9]+_t[0-9]+\.slice", slice_name):
                raise RuntimeError("No shared Chromium budget for this guest")
            parent = current.parent
            budget = peer_guard._limits(current, Path.cwd())
        else:
            slice_name = peer_guard.configured_guest_slice(defaults)
            if not slice_name:
                return None
            subprocess.run(["systemctl", "--user", "start", slice_name], check=True, timeout=5)
            group = subprocess.check_output(
                ["systemctl", "--user", "show", slice_name, "-p", "ControlGroup", "--value"],
                text=True, timeout=5,
            ).strip()
            if not group.startswith("/") or Path(group).name != slice_name:
                raise RuntimeError("Cannot locate the configured Chromium slice")
            parent = Path("/sys/fs/cgroup") / group.lstrip("/")
            size = defaults["job_memory_mib"] * 1024 ** 2
            budget = dict(memory_max=size, memory_high=size * 4 // 5, swap_max=0,
                          cpu_quota_pct=defaults["cpu_quota_pct"], tasks_max=defaults["max_tasks"],
                          io_write_bps=None)

        actual = peer_guard._limits(parent, Path.cwd())
        for key in ("memory_max", "memory_high", "swap_max", "cpu_quota_pct", "tasks_max", "io_write_bps"):
            limit = budget[key]
            if key == "io_write_bps" and limit is None:
                continue
            if limit is None or actual[key] is None or actual[key] > limit:
                raise RuntimeError(f"Shared Chromium budget does not enforce {key}")

        # Use the genuine app's tracking scope. Snap still launches through
        # snap-confine, with its normal AppArmor and seccomp profiles.
        unit = f"snap.chromium.chromium-{uuid.uuid4()}.scope"
        owner = current.name if guest or current.name == "chimera-hyper-daemon.service" else None
        return cls(unit, parent, owner)

    def profile_parent(self) -> Path:
        if self.owner != "chimera-peer-guest.service":
            path = Path.home() / "snap" / "chromium" / "common"
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            return path
        path = Path(f"/run/user/{os.getuid()}/snap.chromium/chimera-peer-guest")
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError("Chromium guest profile directory is not private")
        return path

    def command(self, argv: list[str]) -> list[str]:
        cmd = ["systemd-run", "--user", "--scope", "--collect", "--quiet",
               "--unit=" + self.unit, "--slice=" + self.parent.name, "--property=TimeoutStopSec=3s"]
        if self.owner:
            cmd.extend(["--property=BindsTo=" + self.owner, "--property=After=" + self.owner])
        return [*cmd, "--", *argv]

    def check_process(self, pid: int) -> None:
        expected = self.parent / self.unit
        observed = _group(pid)
        if observed != expected and expected not in observed.parents:
            raise RuntimeError("Chromium process is outside its reserved scope")

    def stop(self) -> None:
        group = self.parent / self.unit
        if not group.exists():
            return
        result = subprocess.run(["systemctl", "--user", "stop", self.unit],
                                capture_output=True, timeout=7)
        try:
            events = (group / "cgroup.events").read_text().splitlines()
        except FileNotFoundError:
            return
        if "populated 1" in events:
            raise RuntimeError(f"Chromium scope still populated after stop ({result.returncode})")
