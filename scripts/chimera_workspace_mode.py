"""CHIMERA-ONE 1-Click Workspace Mode Switcher, Standby RAM Pre-Warmer & Chromium Diet Launchers.

Provides instant CLI & Windows shortcut control over CHIMERA HyperDesk workstation modes:
  - mode office   : Elevates Excel/Word/PowerPoint/UniKey/HoaDonTT78, jails OneDrive/SearchIndexer & batch workers
  - mode cad      : Elevates AutoCAD/Revit/Blender, jails OneDrive/SearchIndexer & background batch workers
  - mode coding   : Elevates Antigravity/T3 Code/Codex/Terminal/Excel, jails OneDrive/SearchIndexer & headless workers
  - mode balanced : Default Law-2-safe shield
  - mode restore  : Restores original OS process priorities & I/O hints
  - prewarm       : Populates Windows Standby Page Cache with Office/AutoCAD/hot binaries (0 MiB retained Private RAM)
  - create-launchers : Generates 1-click Windows shortcuts in C:\\ChimeraHotWork\\Launchers (including svhome Stirling-PDF
                       0-MB-local-RAM web app, Chrome Single-Engine PWA shortcuts, and 1-Click Mode switchers)

Usage:
  python scripts/chimera_workspace_mode.py mode office --prewarm
  python scripts/chimera_workspace_mode.py prewarm
  python scripts/chimera_workspace_mode.py create-launchers
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ANCHOR = os.environ.get("CHIMERA_ANCHOR", "http://127.0.0.1:9780").rstrip("/")
SVHOME_STIRLING_URL = os.environ.get("CHIMERA_STIRLING_URL", "http://100.116.112.22:8085")
HOT_WORK_ROOT = Path(r"C:\ChimeraHotWork")


def _http_json(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    url = f"{ANCHOR}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def switch_mode(mode: str, *, prewarm: bool = False, dry_run: bool = False) -> dict[str, Any]:
    return _http_json(
        "POST",
        "/v1/hyperdesk/mode",
        {"mode": mode, "prewarm": bool(prewarm), "dry_run": bool(dry_run)},
    )


def run_prewarm(*, max_total_mb: float = 256.0, dry_run: bool = False) -> dict[str, Any]:
    return _http_json(
        "POST",
        "/v1/hyperdesk/prewarm",
        {"max_total_mb": float(max_total_mb), "dry_run": bool(dry_run)},
        timeout=30.0,
    )


def _find_chrome_exe() -> str:
    for p in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ):
        if p.is_file():
            return str(p)
    return ""


def _create_lnk(lnk_path: Path, target: str, arguments: str, description: str, work_dir: str = "", window_style: int = 1) -> bool:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    esc = lambda s: s.replace("'", "''")
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{esc(str(lnk_path))}'); "
        f"$sc.TargetPath = '{esc(target)}'; "
        f"$sc.Arguments = '{esc(arguments)}'; "
        f"$sc.Description = '{esc(description)}'; "
        f"$sc.WindowStyle = {int(window_style)}; "
        + (f"$sc.WorkingDirectory = '{esc(work_dir)}'; " if work_dir else "")
        + "$sc.Save()"
    )
    no_win = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15, creationflags=no_win)
    return r.returncode == 0 and lnk_path.is_file()


def create_launchers(out_dir: Path | None = None) -> dict[str, Any]:
    """Create 1-click mode switchers & Chromium Single-Engine Diet PWA shortcuts (including svhome Stirling-PDF)."""
    target_dir = out_dir or (HOT_WORK_ROOT / "Launchers")
    target_dir.mkdir(parents=True, exist_ok=True)
    script_self = str(Path(__file__).resolve())
    py_exe = sys.executable
    pyw = str(Path(py_exe).with_name("pythonw.exe")) if Path(py_exe).with_name("pythonw.exe").is_file() else py_exe
    chrome = _find_chrome_exe()
    cache_dir = r"R:\ChromeCache" if Path(r"R:\ChromeCache").is_dir() else str(HOT_WORK_ROOT / "Temp" / "ChromeCache")
    Path(cache_dir).mkdir(parents=True, exist_ok=True)

    created: list[str] = []
    mode_specs = [
        ("CHIMERA Mode - 1. Office VIP.lnk", f'"{script_self}" mode office --prewarm', "Boost Excel/Word/UniKey & Jail OneDrive I/O"),
        ("CHIMERA Mode - 2. AutoCAD Turbo.lnk", f'"{script_self}" mode cad --prewarm', "Boost AutoCAD 2027 & Jail OneDrive/Batch I/O"),
        ("CHIMERA Mode - 3. Coding Swarm.lnk", f'"{script_self}" mode coding', "Boost Antigravity/Codex/T3 Code & Jail Sync I/O"),
        ("CHIMERA Mode - 4. Restore Balanced.lnk", f'"{script_self}" mode restore', "Restore default OS process priorities"),
        ("CHIMERA Prewarm RAM Cache.lnk", f'"{script_self}" prewarm', "Warm Office & AutoCAD binaries into Windows Standby RAM"),
    ]
    for name, args_str, desc in mode_specs:
        p = target_dir / name
        if _create_lnk(p, pyw, args_str, desc, work_dir=str(Path(script_self).parent.parent), window_style=7):
            created.append(str(p))

    if chrome:
        pwa_specs = [
            (
                "Stirling-PDF (svhome 0MB Windows RAM).lnk",
                f'--app={SVHOME_STIRLING_URL} --disk-cache-dir="{cache_dir}"',
                "Stirling-PDF running on svhome Docker (zero local WebView2 RAM)",
            ),
            (
                "Chrome Diet (Single-Engine NVMe-RAM Cache).lnk",
                f'--disk-cache-dir="{cache_dir}" --enable-features=HighEfficiencyModeAvailable',
                "Chrome with fast NVMe/RAM disk cache & aggressive Memory Saver",
            ),
            (
                "Teams Web PWA (Zero WebView2 Bloat).lnk",
                f'--app=https://teams.microsoft.com --disk-cache-dir="{cache_dir}"',
                "Teams inside shared Chrome engine instead of separate 1.2GB WebView2",
            ),
            (
                "ChatGPT Web PWA (Zero Electron Bloat).lnk",
                f'--app=https://chatgpt.com --disk-cache-dir="{cache_dir}"',
                "ChatGPT inside shared Chrome engine instead of separate 1.1GB Electron",
            ),
        ]
        for name, args_str, desc in pwa_specs:
            p = target_dir / name
            if _create_lnk(p, chrome, args_str, desc):
                created.append(str(p))

    return {
        "ok": len(created) > 0,
        "launchers_dir": str(target_dir),
        "chrome_found": bool(chrome),
        "cache_dir": cache_dir,
        "stirling_url": SVHOME_STIRLING_URL,
        "created_count": len(created),
        "created": created,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="CHIMERA 1-Click Workspace Mode Switcher, Pre-Warmer & Diet Launchers")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_mode = sub.add_parser("mode", help="Switch HyperDesk workspace mode")
    p_mode.add_argument("name", choices=["office", "cad", "coding", "balanced", "restore"])
    p_mode.add_argument("--prewarm", action="store_true", help="Also warm Office/AutoCAD binaries into Standby RAM")
    p_mode.add_argument("--dry-run", action="store_true")

    p_warm = sub.add_parser("prewarm", help="Warm Office/AutoCAD binaries into Windows Standby RAM Page Cache")
    p_warm.add_argument("--max-mb", type=float, default=256.0)
    p_warm.add_argument("--dry-run", action="store_true")

    p_lnk = sub.add_parser("create-launchers", help="Create 1-click mode & Chrome Diet PWA shortcuts")
    p_lnk.add_argument("--dir", default="", help="Target folder (default C:\\ChimeraHotWork\\Launchers)")

    args = ap.parse_args()
    try:
        if args.cmd == "mode":
            res = switch_mode(args.name, prewarm=args.prewarm, dry_run=args.dry_run)
        elif args.cmd == "prewarm":
            res = run_prewarm(max_total_mb=args.max_mb, dry_run=args.dry_run)
        else:
            out_d = Path(args.dir) if args.dir else None
            res = create_launchers(out_d)
    except urllib.error.URLError as exc:
        print(json.dumps({"ok": False, "error": f"chimera_unreachable: {exc}"}, ensure_ascii=False))
        return 2

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
