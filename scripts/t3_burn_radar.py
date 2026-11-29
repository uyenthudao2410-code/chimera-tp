#!/usr/bin/env python3
"""T3 Antigravity Monitor Burn Radar (0 LLM tokens, 0 network, 100% stdlib).

Scans local T3 Code `acp-server-*.log` files, separates HARD MEASURED values
(`measured_trajectory_chars`, exact `Calling LLM` / `SKIPPED` / `429` counts)
from heuristic estimates (`est_tokens_div4`), flags threads crossing the O(N^2)
trajectory threshold (default: 120,000 chars), writes a PII-scrubbed JSON
snapshot for local dashboards, and optionally emits a local OS notification
(never through any LLM chat loop).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})"
)
_NON_LOOPBACK_IPV4_RE = re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b")

_LOG_NAME_RE = re.compile(r"^acp-server-(\d{8})_(\d{6})-(\d+)\.log$")
_SIR_FINISHED_RE = re.compile(
    r'Monitor\s+sir_flash_lite\s+FINISHED:\s+triggered=(true|false),\s+reason="(.*?)"(?:,\s+duration=([0-9.a-z]+))?'
)
_SIR_SKIPPED_RE = re.compile(r"Monitor\s+sir_flash_lite\s+SKIPPED")
_SIR_CALLING_RE = re.compile(r"LLM\s+Monitor\s+sir_flash_lite:\s+Calling\s+LLM\s+\(model:\s*([^)]+)\)")
_SONAR_TRAJ_RE = re.compile(
    r"LLM\s+Monitor\s+severe_internal_risks_agy:\s+Trajectory\s+formatted,\s+length:\s*(\d+)"
)
_SONAR_CALLING_RE = re.compile(
    r"LLM\s+Monitor\s+severe_internal_risks_agy:\s+Calling\s+LLM\s+\(model:\s*([^)]+)\)"
)
_SONAR_SKIPPED_RE = re.compile(r"Monitor\s+severe_internal_risks_agy\s+SKIPPED")
_HTTP_429_RE = re.compile(
    r"(?:status(?:\s+code)?[:=\s]+429\b|\bHTTP\s+429\b|RESOURCE_EXHAUSTED|rate[_\s-]*limit|Error\s+429)",
    re.IGNORECASE,
)


def scrub_text(raw: str) -> str:
    s = str(raw or "")
    s = _EMAIL_RE.sub("<redacted-email>", s)
    s = _SECRET_RE.sub("<redacted-secret>", s)
    s = _NON_LOOPBACK_IPV4_RE.sub("<redacted-ip>", s)
    return s


def discover_acp_log_dirs(explicit_dir: str | Path | None = None) -> list[Path]:
    if explicit_dir:
        p = Path(explicit_dir).expanduser().resolve()
        return [p] if p.is_dir() else []
    base = Path.home() / ".t3" / "userdata" / "providers" / "antigravity"
    if not base.is_dir():
        return []
    found: list[Path] = []
    for cand in sorted(base.glob("*/antigravity-acp/log")):
        if cand.is_dir():
            found.append(cand)
    return found


def _scan_single_log(
    log_path: Path,
    *,
    threshold_chars: int,
    reason_counter: Counter[str],
    model_counter: Counter[str],
) -> dict[str, Any]:
    m_name = _LOG_NAME_RE.match(log_path.name)
    date_tag = m_name.group(1) if m_name else "unknown"
    time_tag = m_name.group(2) if m_name else "000000"
    pid = int(m_name.group(3)) if m_name else 0

    sir_calling = 0
    sir_trig_true = 0
    sir_trig_false = 0
    sir_skipped = 0
    monitor_429 = 0

    sonar_calling = 0
    sonar_skipped = 0
    traj_lengths: list[int] = []
    pending_traj_len: int | None = None
    last_trigger_reason = ""

    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "sir_flash_lite" in line:
                    m_fin = _SIR_FINISHED_RE.search(line)
                    if m_fin:
                        if m_fin.group(1) == "true":
                            sir_trig_true += 1
                            reason = scrub_text(m_fin.group(2).strip())[:140]
                            if reason:
                                last_trigger_reason = reason
                                reason_counter[reason[:96]] += 1
                        else:
                            sir_trig_false += 1
                    elif _SIR_CALLING_RE.search(line):
                        sir_calling += 1
                    elif _SIR_SKIPPED_RE.search(line):
                        sir_skipped += 1
                    if _HTTP_429_RE.search(line):
                        monitor_429 += 1
                elif "severe_internal_risks_agy" in line:
                    m_tr = _SONAR_TRAJ_RE.search(line)
                    if m_tr:
                        pending_traj_len = int(m_tr.group(1))
                    else:
                        m_call = _SONAR_CALLING_RE.search(line)
                        if m_call:
                            sonar_calling += 1
                            model_counter[m_call.group(1).strip()] += 1
                            if pending_traj_len is not None:
                                traj_lengths.append(pending_traj_len)
                                pending_traj_len = None
                        elif _SONAR_SKIPPED_RE.search(line):
                            sonar_skipped += 1
                    if _HTTP_429_RE.search(line):
                        monitor_429 += 1
                elif "llm_monitor.go" in line or "runner.go" in line:
                    if _HTTP_429_RE.search(line):
                        monitor_429 += 1
    except OSError as exc:
        return {
            "log_file": log_path.name,
            "date": date_tag,
            "pid": pid,
            "error": str(exc),
        }

    measured_chars = sum(traj_lengths)
    max_chars = max(traj_lengths) if traj_lengths else 0
    avg_chars = int(round(measured_chars / len(traj_lengths))) if traj_lengths else 0
    est_tokens_div4 = measured_chars // 4
    over_threshold_calls = sum(1 for n in traj_lengths if n >= threshold_chars)
    quadratic_alert = max_chars >= threshold_chars and sonar_calling >= 2

    severity = "GREEN"
    recommendation = "ok"
    if quadratic_alert and max_chars >= 200_000:
        severity = "RED"
        recommendation = "cut_new_thread_with_mnemosyne_capsule"
    elif quadratic_alert:
        severity = "AMBER"
        recommendation = "batch_ops_via_chimera_mcp_and_prepare_handoff"
    elif sonar_calling >= 5:
        severity = "AMBER"
        recommendation = "collapse_shell_loops_into_chimera_xray_batch"

    return {
        "log_file": log_path.name,
        "date": date_tag,
        "started_hhmmss": time_tag,
        "pid": pid,
        "file_bytes": log_path.stat().st_size,
        "sir_flash_lite": {
            "calling_llm": sir_calling,
            "triggered_true": sir_trig_true,
            "triggered_false": sir_trig_false,
            "skipped": sir_skipped,
        },
        "severe_internal_risks_agy": {
            "calling_llm": sonar_calling,
            "skipped": sonar_skipped,
            "trajectory_samples": len(traj_lengths),
            "measured_trajectory_chars": measured_chars,
            "measured_trajectory_mib": round(measured_chars / 1_048_576, 3),
            "max_trajectory_chars": max_chars,
            "avg_trajectory_chars": avg_chars,
            "over_threshold_calls": over_threshold_calls,
            "est_tokens_div4": est_tokens_div4,
        },
        "monitor_429_errors": monitor_429,
        "quadratic_alert": quadratic_alert,
        "severity": severity,
        "recommendation": recommendation,
        "last_trigger_reason": last_trigger_reason,
    }


def scan_t3_burn_radar(
    *,
    log_dir: str | Path | None = None,
    date_filter: str | None = None,
    threshold_chars: int = 120_000,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    dirs = discover_acp_log_dirs(log_dir)
    if date_filter is None:
        date_filter = _dt.datetime.now().strftime("%Y%m%d")
    elif date_filter.lower() == "all":
        date_filter = ""

    pattern = f"acp-server-{date_filter}*.log" if date_filter else "acp-server-*.log"
    files: list[Path] = []
    for d in dirs:
        files.extend(sorted(d.glob(pattern)))

    reason_counter: Counter[str] = Counter()
    model_counter: Counter[str] = Counter()
    sessions: list[dict[str, Any]] = []
    for lf in files:
        sessions.append(
            _scan_single_log(
                lf,
                threshold_chars=threshold_chars,
                reason_counter=reason_counter,
                model_counter=model_counter,
            )
        )

    valid = [s for s in sessions if "error" not in s]
    tot_sir_call = sum(s["sir_flash_lite"]["calling_llm"] for s in valid)
    tot_sir_true = sum(s["sir_flash_lite"]["triggered_true"] for s in valid)
    tot_sir_false = sum(s["sir_flash_lite"]["triggered_false"] for s in valid)
    tot_sir_skip = sum(s["sir_flash_lite"]["skipped"] for s in valid)

    tot_sonar_call = sum(s["severe_internal_risks_agy"]["calling_llm"] for s in valid)
    tot_sonar_skip = sum(s["severe_internal_risks_agy"]["skipped"] for s in valid)
    tot_chars = sum(s["severe_internal_risks_agy"]["measured_trajectory_chars"] for s in valid)
    tot_samples = sum(s["severe_internal_risks_agy"]["trajectory_samples"] for s in valid)
    tot_over = sum(s["severe_internal_risks_agy"]["over_threshold_calls"] for s in valid)
    tot_429 = sum(s["monitor_429_errors"] for s in valid)
    max_traj = max((s["severe_internal_risks_agy"]["max_trajectory_chars"] for s in valid), default=0)

    alerts = [
        {
            "log_file": s["log_file"],
            "pid": s["pid"],
            "severity": s["severity"],
            "sonar_calls": s["severe_internal_risks_agy"]["calling_llm"],
            "max_trajectory_chars": s["severe_internal_risks_agy"]["max_trajectory_chars"],
            "measured_trajectory_mib": s["severe_internal_risks_agy"]["measured_trajectory_mib"],
            "est_tokens_div4": s["severe_internal_risks_agy"]["est_tokens_div4"],
            "recommendation": s["recommendation"],
        }
        for s in sorted(
            valid,
            key=lambda x: (
                x["severe_internal_risks_agy"]["measured_trajectory_chars"],
                x["severe_internal_risks_agy"]["calling_llm"],
            ),
            reverse=True,
        )
        if s["severity"] in ("RED", "AMBER")
    ]

    overall_posture = "GREEN"
    if any(a["severity"] == "RED" for a in alerts):
        overall_posture = "RED"
    elif alerts:
        overall_posture = "AMBER"

    return {
        "ok": True,
        "schema": "chimera.t3_burn_radar.v1",
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "google_tokens_used": 0,
        "codex_tokens_used": 0,
        "network_calls": 0,
        "delivery_channels": ["local_json", "local_cli", "os_toast_optional_zero_llm"],
        "date_filter": date_filter or "all",
        "threshold_chars": int(threshold_chars),
        "log_dirs_scanned": len(dirs),
        "logs_scanned": len(files),
        "posture": overall_posture,
        "totals": {
            "sir_flash_lite_calling_llm": tot_sir_call,
            "sir_flash_lite_triggered_true": tot_sir_true,
            "sir_flash_lite_triggered_false": tot_sir_false,
            "sir_flash_lite_skipped": tot_sir_skip,
            "severe_internal_risks_calling_llm": tot_sonar_call,
            "severe_internal_risks_skipped": tot_sonar_skip,
            "monitor_429_errors": tot_429,
            "models": dict(model_counter),
            "measured_trajectory_samples": tot_samples,
            "measured_trajectory_chars": tot_chars,
            "measured_trajectory_mib": round(tot_chars / 1_048_576, 3),
            "max_trajectory_chars": max_traj,
            "avg_trajectory_chars": int(round(tot_chars / tot_samples)) if tot_samples else 0,
            "over_threshold_sonar_calls": tot_over,
            "est_tokens_div4_note": "Heuristic estimate (measured_trajectory_chars // 4); acp-server logs do not emit official inputToken counts.",
            "est_tokens_div4": tot_chars // 4,
            "triggered_to_sonar_ratio_pct": round((tot_sir_true / max(1, tot_sonar_call)) * 100.0, 1) if tot_sonar_call else 0.0,
        },
        "alerts": alerts[:12],
        "top_trigger_reasons": [
            {"reason": r, "count": c} for r, c in reason_counter.most_common(8)
        ],
        "sessions": sorted(
            valid,
            key=lambda x: x["severe_internal_risks_agy"]["measured_trajectory_chars"],
            reverse=True,
        ),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def send_local_os_notification(title: str, body: str) -> bool:
    """Emit a strictly local Windows balloon/toast alert (0 LLM tokens, 0 network)."""
    if os.name != "nt":
        return False
    safe_t = scrub_text(title).replace("'", "")[:80]
    safe_b = scrub_text(body).replace("'", "")[:200]
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Warning; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(5000, '{safe_t}', '{safe_b}', [System.Windows.Forms.ToolTipIcon]::Warning); "
        "Start-Sleep -Milliseconds 1500; $n.Dispose()"
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            check=False,
            timeout=8,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T3 Antigravity Monitor Burn Radar (0 LLM tokens)")
    ap.add_argument("--log-dir", default=None, help="Explicit directory containing acp-server-*.log")
    ap.add_argument("--date", default=None, help="YYYYMMDD filter, or 'all' (default: today)")
    ap.add_argument("--threshold-chars", type=int, default=120_000, help="O(N^2) trajectory alert threshold in chars")
    ap.add_argument(
        "--out",
        default=str(Path.home() / ".chimera" / "telemetry" / "t3_burn_radar.json"),
        help="Primary JSON snapshot output path",
    )
    ap.add_argument("--evidence", default=None, help="Optional second evidence JSON output path")
    ap.add_argument("--notify", action="store_true", help="Emit local Windows balloon alert if posture != GREEN")
    ap.add_argument("--summary-only", action="store_true", help="Print compact summary instead of full JSON")
    args = ap.parse_args(argv)

    report = scan_t3_burn_radar(
        log_dir=args.log_dir,
        date_filter=args.date,
        threshold_chars=args.threshold_chars,
    )

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    for target in [args.out, args.evidence]:
        if not target:
            continue
        p = Path(target).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(payload + "\n", encoding="utf-8")
        tmp.replace(p)

    if args.notify and report["posture"] != "GREEN" and report["alerts"]:
        top = report["alerts"][0]
        send_local_os_notification(
            f"CHIMERA T3 Burn Radar [{report['posture']}]",
            f"sonar={report['totals']['severe_internal_risks_calling_llm']} calls, "
            f"{report['totals']['measured_trajectory_mib']} MiB measured "
            f"(peak {top['max_trajectory_chars']:,} chars on {top['log_file']})",
        )

    if args.summary_only:
        t = report["totals"]
        print(
            f"[T3 Burn Radar] date={report['date_filter']} logs={report['logs_scanned']} "
            f"posture={report['posture']} elapsed={report['elapsed_ms']}ms\n"
            f"  sir_flash_lite: calling={t['sir_flash_lite_calling_llm']} "
            f"triggered_true={t['sir_flash_lite_triggered_true']} "
            f"triggered_false={t['sir_flash_lite_triggered_false']} skipped={t['sir_flash_lite_skipped']}\n"
            f"  severe_internal_risks_agy: calling={t['severe_internal_risks_calling_llm']} "
            f"skipped={t['severe_internal_risks_skipped']} 429={t['monitor_429_errors']} "
            f"models={t['models']}\n"
            f"  measured_trajectory: {t['measured_trajectory_chars']:,} chars "
            f"({t['measured_trajectory_mib']} MiB) across {t['measured_trajectory_samples']} samples "
            f"| max={t['max_trajectory_chars']:,} avg={t['avg_trajectory_chars']:,} "
            f"| over_{report['threshold_chars']}={t['over_threshold_sonar_calls']}\n"
            f"  est_tokens_div4 (heuristic): ~{t['est_tokens_div4']:,}\n"
            f"  alerts: {len(report['alerts'])} | out={args.out}"
        )
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
