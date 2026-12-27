"""Explicit, single-session Google Colab worker with account-level metering."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ...agent_workspace import LeaseBusy, file_lock
from ...colab_cli_bridge import ColabCliBridge
from ...peer_guard import fast_egress_fuse
from .colab_job import SOURCE_REVISION, build_job, verify_result

_LIMIT = {"T4": 4.0, "L4": 10.0, "A100": 16.0}
_MARGIN = 70
_ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_EMAIL = re.compile(r"Email:\s*([^\s]+@[^\s]+)", re.I)


def bridge():
    return ColabCliBridge(Path.home() / ".chimera" / "exile-colab")


def meter(client):
    current = client.get_usage()
    if not current.get("available"):
        raise RuntimeError("meter_unavailable")
    fields = ("balance_cu", "usage_rate_hr", "active_assignments")
    values = {k: current.get(k) for k in fields}
    if any(type(v) not in (float, int) or not math.isfinite(v) or v < 0 for v in values.values()):
        raise RuntimeError("invalid_meter")
    if type(values["active_assignments"]) is not int:
        raise RuntimeError("invalid_assignment_count")
    return values


def tquota_match(email):
    """Use only loopback account metadata. Never export credentials or identifiers."""
    conn = http.client.HTTPConnection("127.0.0.1", 12500, timeout=3)
    try:
        conn.request("GET", "/api/accounts", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return {"available": False}
        value = json.loads(response.read(2**21))
        entries = value if isinstance(value, list) else value["accounts"]
        pool = [row for row in entries if row.get("provider") in ("antigravity", "gemini")]
        matches = [row for row in pool if str(row.get("email", "")).strip().casefold() == email.casefold()]
        return {
            "available": True, "gemini_entries": len(pool),
            "enabled": sum(row.get("enabled") is True for row in pool),
            "matched": bool(matches), "matched_enabled": any(row.get("enabled") is True for row in matches),
        }
    except (OSError, ValueError, TypeError, AttributeError, KeyError, http.client.HTTPException):
        return {"available": False}
    finally:
        conn.close()


def identity(client):
    try:
        result = client._run_colab(["whoami"], timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("colab_cli_unavailable") from exc
    match = _EMAIL.search(_ANSI.sub("", result.stdout))
    if result.returncode or not match:
        raise RuntimeError("colab_login_required")
    return match[1].strip().casefold()


def probe(client=None):
    client = client or bridge()
    account = identity(client)
    try:
        version = client._run_colab(["version"], timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("colab_version_unavailable") from exc
    matched = re.search(r"Version:\s*(\d+\.\d+\.\d+)", version.stdout)
    return {"ok": True, "authenticated": True, "cli_version": matched[1] if matched else None,
            "usage": meter(client), "tquota": tquota_match(account), "auto_allocate": False}


@dataclass(frozen=True)
class Trial:
    kind: str
    gpu: str
    max_cu: float
    require_tquota: bool = False

    def __post_init__(self):
        if self.kind not in ("smoke", "quality") or self.gpu not in _LIMIT:
            raise ValueError("unsupported Colab workload or GPU")
        if type(self.max_cu) not in (int, float) or not 0 < self.max_cu <= 8:
            raise ValueError("expected a monitored budget in (0, 8] CU")
        if self.seconds < 90:
            raise ValueError("insufficient shutdown margin")

    @property
    def seconds(self):
        return min(1200 if self.kind == "quality" else 300,
                   int(self.max_cu * 3600 / _LIMIT[self.gpu]) - _MARGIN)

    def check(self, initial, current):
        rate = current["usage_rate_hr"]
        spent = max(0, initial["balance_cu"] - current["balance_cu"])
        if current["active_assignments"] > 1 or rate > _LIMIT[self.gpu]:
            raise RuntimeError("unexpected_account_activity")
        if spent + max(rate, _LIMIT[self.gpu]) * _MARGIN / 3600 >= self.max_cu:
            raise RuntimeError("budget_reserve_reached")


def _complete(client, proc, session):
    """Release only our unique session, even when billing or transport fails."""
    for attempt in range(4):
        if proc.poll() is None or attempt == 2:
            try:
                client._run_colab(["stop", "-s", session], timeout=25, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        try:
            now = meter(client)
            if now["active_assignments"] == 0 and now["usage_rate_hr"] == 0:
                sessions = client.list_sessions()
                if sessions.get("ok") and not sessions["sessions"]:
                    return now
        except (RuntimeError, OSError, subprocess.SubprocessError):
            pass
        time.sleep(3)
    return None


def _diagnostic(log):
    """Retain stages and known failure categories. Never include CLI output or OAuth URLs."""
    stages = re.findall(r"OURO_PROGRESS=([A-Za-z0-9_.-]{1,64})", log)
    known = re.findall(
        r"public_checkpoint_http_\d+|checkpoint_digest|upstream checksum mismatch|"
        r"isolated_library_install_failed|cuda_required|insufficient_gpu|unexpected_label_tokenization|"
        r"CUDA out of memory|[A-Za-z]+Error: No module named '[\w.]+'|HTTP Error \d+|"
        r"GPU not available|resource exhausted|insufficient quota|too many sessions|"
        r"allocation refused|no available runtimes|permission denied|timed out|unavailable|denied", log, re.I)
    return {"stages": stages[:24], "diagnostic": known[-5:]}


def _execute(client, trial, folder, report):
    script = folder / "trial.py"
    log = folder / "output.txt"
    session = report["session"]
    code = build_job(trial.kind, session)
    script.write_bytes(code.encode())
    report["job_sha256"] = hashlib.sha256(code.encode()).hexdigest()
    args = [client.find_colab_bin(), "--config", str(client.sessions_config_path), "run",
            "-s", session, "--gpu", trial.gpu, "--timeout", "240", str(script)]
    t0 = time.monotonic()
    reason = None
    with log.open("wb") as output:
        proc = subprocess.Popen(
            args, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            # A slow assignment can exceed AuthorizedSession's default 120-second timeout.
            # Don't submit a second assignment after an ambiguous timeout.
            env={**os.environ, "PYTHONUTF8": "1", "NO_COLOR": "1",
                 "COLAB_CLI_REQUEST_TIMEOUT": str(min(trial.seconds - 30, 210)),
                 "COLAB_CLI_ASSIGN_RETRIES": "0"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while proc.poll() is None:
                elapsed = time.monotonic() - t0
                if elapsed >= trial.seconds:
                    reason = "deadline"
                    break
                try:
                    proc.wait(timeout=min(10, trial.seconds - elapsed))
                except subprocess.TimeoutExpired:
                    observation = meter(client)
                    trial.check(report["before"], observation)
                    report["peak_rate_hr"] = max(report["peak_rate_hr"], observation["usage_rate_hr"])
                    report["polls"] += 1
        except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
            reason = str(exc) if isinstance(exc, RuntimeError) else "monitor_error"
        finally:
            report["after"] = _complete(client, proc, session)
            report["elapsed_s"] = round(time.monotonic() - t0, 3)
            report["rc"] = proc.returncode
    raw = _ANSI.sub("", log.read_text(encoding="utf-8", errors="replace"))
    report.update(_diagnostic(raw))
    after = report["after"]
    was_ready = "[colab] Session READY" in raw
    report["runtime_ready"] = was_ready
    report["released"] = after is not None
    if after is None:
        return {**report, "error": "release_unconfirmed", "state": "indeterminate"}
    delta = round(report["before"]["balance_cu"] - after["balance_cu"], 4)
    report["meter_delta_cu"] = delta
    if not was_ready and "timed out" in raw.lower():
        return {**report, "state": "indeterminate", "error": "assignment_timeout",
                "released": None}
    if reason or proc.returncode or delta > trial.max_cu:
        return {**report, "error": reason or ("cli_failure" if proc.returncode else "budget_exceeded")}
    if not was_ready or "[colab] Session terminated." not in raw:
        return {**report, "error": "missing_session_lifecycle"}
    lines = re.findall(r"^OURO_RESULT=(\{[^\r\n]+\})\s*$", raw, re.MULTILINE)
    try:
        if len(lines) != 1:
            raise ValueError("missing or duplicate result")
        result = verify_result(json.loads(lines[0]), session, trial.kind, trial.gpu)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return {**report, "error": "invalid_colab_receipt"}
    return {**report, "state": "completed", "ok": True, "result": result}


def run_trial(trial, *, client=None):
    client = client or bridge()
    try:
        with file_lock(client.state_dir / "client.lock"):
            allowed, _ = fast_egress_fuse(force_refresh=True)
            if not allowed:
                return {"ok": False, "state": "deferred", "error": "egress_fuse"}
            who = identity(client)
            match = tquota_match(who)
            if trial.require_tquota and not match.get("matched_enabled"):
                return {"ok": False, "state": "deferred", "error": "tquota_identity_not_enabled"}
            sessions = client.list_sessions()
            if not sessions.get("ok") or sessions.get("sessions") != []:
                return {"ok": False, "state": "deferred", "error": "session_check_failed_or_busy"}
            before = meter(client)
            if before["active_assignments"] or before["usage_rate_hr"] or before["balance_cu"] < trial.max_cu:
                return {"ok": False, "state": "deferred", "error": "account_busy_or_insufficient", "usage": before}
            report = {
                "schema": "chimera.ouroboros.colab.v1", "ok": False, "state": "failed",
                "session": "ouro-" + uuid.uuid4().hex[:14], "before": before,
                "gpu": trial.gpu, "kind": trial.kind, "max_cu": trial.max_cu, "deadline_s": trial.seconds,
                "hard_billing_cap": False, "peak_rate_hr": 0.0, "polls": 0, "source": SOURCE_REVISION,
                "started_utc": datetime.now(timezone.utc).isoformat(), "tquota": match, "require_tquota": trial.require_tquota,
            }
            with tempfile.TemporaryDirectory(prefix="ouro-colab-") as root:
                outcome = _execute(client, trial, Path(root), report)
            try:
                same = identity(client) == who
            except RuntimeError:
                same = False
            if not same:
                return {**report, "ok": False, "state": "indeterminate",
                        "error": "identity_changed_or_unconfirmed", "released": None,
                        "meter_delta_cu": None}
            return outcome
    except LeaseBusy:
        return {"ok": False, "state": "deferred", "error": "colab_client_busy"}
