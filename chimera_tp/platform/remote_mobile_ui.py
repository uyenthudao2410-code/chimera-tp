"""CHIMERA iPhone-Native Standalone PWA Remote Control Suite (/remote).

5-tab iPhone 15 Plus standalone app with full TeamViewer-style Live Remote Desktop:
- Tab 1 (Nguồn):    Wake, Sleep S3 (2-tap), Lock, RDP (:33890), giant "Live Screen" launch button
- Tab 2 (Màn hình): TRUE TeamViewer-style Live Remote Desktop (10-20 FPS binary stream + MJPEG,
                    Direct Touch / Trackpad cursor, Drag & Drop, 2-finger Scroll, Long-press Right-Click,
                    Monitor 1/2/All switcher, Fullscreen Landscape mode, live Vietnamese keyboard & hotkeys)
- Tab 3 (Cửa sổ):   Live windows list, PrintWindow Peek (through occluded windows), UI-Tree chips,
                    Focus, Hyper-Stasis (Freeze/Thaw RAM), Kill (2-tap)
- Tab 4 (Chuyển):   Bidirectional Clipboard (PC <-> iPhone + auto Ctrl+V) & Zero-Cloud Drop-Teleport
- Tab 5 (Lệnh):     Voice/Text Agent (live Tqouta LLM + Vitals) & Quick CLI Console + Macros + Hotkeys
"""

from __future__ import annotations

import json
import math
import os
import struct
import zlib

_ICON_PNG_CACHE: bytes | None = None

_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">'
    '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#0d1520"/><stop offset="100%" stop-color="#07090e"/>'
    '</linearGradient><linearGradient id="ring" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#34d399"/><stop offset="100%" stop-color="#22d3ee"/>'
    '</linearGradient></defs>'
    '<rect width="180" height="180" rx="40" fill="url(#bg)"/>'
    '<path d="M62 56 A44 44 0 1 0 118 56" fill="none" stroke="url(#ring)" '
    'stroke-width="14" stroke-linecap="round"/>'
    '<line x1="90" y1="36" x2="90" y2="86" stroke="url(#ring)" '
    'stroke-width="14" stroke-linecap="round"/>'
    '</svg>'
)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


def render_apple_touch_icon_png(size: int = 180) -> bytes:
    """Generate a crisp 180x180 RGBA PNG power-glyph icon using pure stdlib."""
    global _ICON_PNG_CACHE
    if size == 180 and _ICON_PNG_CACHE is not None:
        return _ICON_PNG_CACHE

    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    r_outer = size * 0.30
    r_inner = size * 0.21
    stem_hw = size * 0.044
    stem_top = cy - size * 0.31
    stem_bot = cy - size * 0.02

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        dy = y - cy
        bg_t = y / max(1, size - 1)
        bg_r = int(14 - 7 * bg_t)
        bg_g = int(22 - 13 * bg_t)
        bg_b = int(34 - 20 * bg_t)
        for x in range(size):
            dx = x - cx
            dist = math.hypot(dx, dy)
            r, g, b = bg_r, bg_g, bg_b
            halo = max(0.0, 1.0 - dist / (size * 0.46))
            if halo > 0.0:
                h2 = halo * halo * 0.24
                r = min(255, int(r + 20 * h2))
                g = min(255, int(g + 185 * h2))
                b = min(255, int(b + 155 * h2))
            ang = math.degrees(math.atan2(dx, -dy))
            in_arc = (r_inner <= dist <= r_outer) and (abs(ang) >= 34.0)
            cap_rad = (r_outer - r_inner) / 2.0
            mid_r = (r_outer + r_inner) / 2.0
            for sign in (-1.0, 1.0):
                ang_rad = math.radians(34.0 * sign)
                cap_x = cx + math.sin(ang_rad) * mid_r
                cap_y = cy - math.cos(ang_rad) * mid_r
                if math.hypot(x - cap_x, y - cap_y) <= cap_rad:
                    in_arc = True
            in_stem = abs(dx) <= stem_hw and stem_top <= y <= stem_bot
            if math.hypot(dx, y - stem_top) <= stem_hw or math.hypot(dx, y - stem_bot) <= stem_hw:
                in_stem = True
            if in_arc or in_stem:
                gt = (x + y) / (2.0 * size)
                r = int(52 * (1.0 - gt) + 34 * gt)
                g = int(211 * (1.0 - gt) + 211 * gt)
                b = int(153 * (1.0 - gt) + 238 * gt)
            rows.extend((r, g, b, 255))

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    if size == 180:
        _ICON_PNG_CACHE = png
    return png


def render_icon_svg() -> bytes:
    return _ICON_SVG.encode("utf-8")


def render_manifest_json() -> bytes:
    manifest = {
        "name": "CHIMERA Forge Remote",
        "short_name": "Forge",
        "description": "Zero-Click Wake, TeamViewer-Live Screen, UI-Tree, Drop-Teleport & Voice Agent",
        "start_url": "/remote",
        "scope": "/remote",
        "display": "standalone",
        "background_color": "#07090e",
        "theme_color": "#07090e",
        "icons": [
            {"src": "/remote/apple-touch-icon.png", "sizes": "180x180", "type": "image/png", "purpose": "any maskable"},
            {"src": "/remote/icon.svg", "sizes": "any", "type": "image/svg+xml"},
        ],
    }
    return json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def render_remote_html(
    *,
    default_peer: str = "DaoChienThang",
    rdp_target: str = "100.116.112.22:33890",
    rdp_targets: dict[str, str] | None = None,
    ssh_target: str = "100.116.112.22:2222",
    hub_name: str = "svhome",
    peers: list[str] | None = None,
) -> bytes:
    from .remote_video_ui import VIDEO_SESSION_JS
    from .remote_touch_ui import TOUCH_LAYOUT_CSS, TOUCH_MOTION_JS

    peer_list = [p for p in (peers or [default_peer]) if p]
    if default_peer not in peer_list:
        peer_list.insert(0, default_peer)

    def _esc_opt(val: str) -> str:
        return val.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    peer_opts = "".join(f'<option value="{_esc_opt(p)}">{_esc_opt(p)}</option>' for p in peer_list)

    boot_cfg = json.dumps(
        {
            "defaultPeer": default_peer,
            "peers": peer_list,
            "rdpTarget": rdp_target,
            "rdpTargets": dict(rdp_targets or {default_peer: rdp_target}),
            "sshTarget": ssh_target,
            "hubName": hub_name,
            "hostOs": ("windows" if os.name == "nt" else "linux"),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")

    html = f"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Forge">
<meta name="theme-color" content="#07090e">
<link rel="manifest" href="/remote/manifest.webmanifest">
<link rel="apple-touch-icon" sizes="180x180" href="/remote/apple-touch-icon.png">
<link rel="icon" type="image/svg+xml" href="/remote/icon.svg">
<title>CHIMERA Forge Remote</title>
<style>
:root {{
  --bg: #060911;
  --card: rgba(15, 21, 34, 0.78);
  --card-solid: #0f1522;
  --card-hi: rgba(24, 34, 54, 0.88);
  --line: rgba(255, 255, 255, 0.088);
  --line-hi: rgba(255, 255, 255, 0.16);
  --txt: #f1f5f9;
  --muted: #8b9bb4;
  --green: #10b981;
  --red: #ef4444;
  --amber: #f59e0b;
  --cyan: #22d3ee;
  --blue: #3b82f6;
  --indigo: #6366f1;
  --ease: cubic-bezier(0.22, 1, 0.36, 1);
}}
* {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
::-webkit-scrollbar {{ width: 6px; height: 6px; }}
::-webkit-scrollbar-track {{ background: transparent; }}
::-webkit-scrollbar-thumb {{ background: rgba(148,163,184,0.22); border-radius: 999px; }}
::-webkit-scrollbar-thumb:hover {{ background: rgba(148,163,184,0.38); }}
html, body {{
  margin: 0; padding: 0; min-height: 100dvh;
  background: var(--bg);
  color: var(--txt);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif;
  overscroll-behavior: none;
  -webkit-font-smoothing: antialiased;
}}
body::before, body::after {{
  content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 0;
}}
body::before {{
  background:
    radial-gradient(620px 380px at 14% -4%, rgba(16, 185, 129, 0.14), transparent 68%),
    radial-gradient(560px 360px at 88% 6%, rgba(34, 211, 238, 0.13), transparent 70%),
    radial-gradient(520px 340px at 50% 106%, rgba(99, 102, 241, 0.11), transparent 70%);
  animation: auroraDrift 18s ease-in-out infinite alternate;
  will-change: transform, opacity;
}}
body::after {{
  background-image: radial-gradient(rgba(255,255,255,0.032) 1px, transparent 1px);
  background-size: 26px 26px;
  mask-image: linear-gradient(180deg, rgba(0,0,0,0.65), transparent 85%);
  -webkit-mask-image: linear-gradient(180deg, rgba(0,0,0,0.65), transparent 85%);
}}
@keyframes auroraDrift {{
  0% {{ transform: translate3d(0, 0, 0) scale(1); opacity: 0.92; }}
  100% {{ transform: translate3d(0, 14px, 0) scale(1.045); opacity: 1; }}
}}
body.live-full::before, body.live-full::after {{ display: none; }}
.wrap {{
  position: relative; z-index: 1;
  max-width: 540px; margin: 0 auto;
  padding: calc(env(safe-area-inset-top, 10px) + 8px) 13px calc(env(safe-area-inset-bottom, 12px) + 84px);
  display: flex; flex-direction: column; gap: 10px; min-height: 100dvh;
}}
body.live-full {{
  overflow: hidden; background: #000;
}}
body.live-full .wrap {{
  max-width: 100vw; padding: 0; gap: 0; min-height: 100dvh;
}}
body.live-full .topbar-row, body.live-full .hdr, body.live-full .telemetry, body.live-full #toast, body.live-full .tabbar,
body.live-full .tv-inline-bar, body.live-full .tv-ctx-bar, body.live-full .tv-pad-hint, body.live-full .tv-inline-keys {{
  display: none !important;
}}
body.tab-live .telemetry {{ display: none; }}
body.tab-live #toast {{
  position: fixed; left: 50%; bottom: calc(env(safe-area-inset-bottom, 6px) + 78px);
  transform: translate(-50%, 10px); z-index: 45;
  width: min(420px, calc(100vw - 26px));
  opacity: 0; pointer-events: none;
  box-shadow: 0 10px 28px rgba(0,0,0,0.52);
  backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  transition: opacity .26s var(--ease), transform .26s var(--ease);
}}
body.tab-live #toast.toast-pop {{
  opacity: 0.96; transform: translate(-50%, 0); pointer-events: auto;
}}
.topbar-row {{ display: block; }}
.hdr {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  background: rgba(13, 19, 32, 0.76);
  border: 1px solid var(--line); border-radius: 18px; padding: 9px 11px;
  backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 8px 24px rgba(0,0,0,0.28), inset 0 1px 0 rgba(255,255,255,0.07);
}}
.brand {{ display: flex; align-items: center; gap: 10px; min-width: 0; }}
.dot-wrap {{ position: relative; width: 18px; height: 18px; display: grid; place-items: center; flex-shrink: 0; }}
.dot {{
  position: relative; width: 11px; height: 11px; border-radius: 50%;
  background: var(--amber); box-shadow: 0 0 12px var(--amber); transition: background .25s, box-shadow .25s;
}}
.dot::after {{
  content: ""; position: absolute; inset: -4px; border-radius: 50%;
  border: 1.5px solid currentColor; opacity: 0; pointer-events: none;
}}
.dot.online {{ background: var(--green); color: var(--green); box-shadow: 0 0 14px var(--green); }}
.dot.online::after {{ animation: radarPing 2.4s cubic-bezier(0, 0, 0.2, 1) infinite; }}
.dot.offline {{ background: var(--red); color: var(--red); box-shadow: 0 0 12px var(--red); }}
.dot.waking {{ background: var(--amber); color: var(--amber); animation: pulse 1s infinite; }}
.dot.waking::after {{ animation: radarPing 1.2s cubic-bezier(0, 0, 0.2, 1) infinite; }}
@keyframes pulse {{ 0%,100% {{ transform: scale(1); opacity: 1; }} 50% {{ transform: scale(1.32); opacity: .58; }} }}
@keyframes radarPing {{
  0% {{ transform: scale(0.75); opacity: 0.78; }}
  75%, 100% {{ transform: scale(2.15); opacity: 0; }}
}}
.title {{ font-size: 16.5px; font-weight: 700; letter-spacing: -0.02em; line-height: 1.26; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.sub {{ font-size: 11px; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.hdr-acts {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
.peer-pills {{ display: none; align-items: center; gap: 4px; background: rgba(255,255,255,0.035); border: 1px solid var(--line); border-radius: 12px; padding: 3px; }}
.peer-pill {{
  background: transparent; color: var(--muted); border: 1px solid transparent;
  border-radius: 9px; padding: 5px 10px; font-size: 11.5px; font-weight: 700; cursor: pointer;
  white-space: nowrap; transition: all .18s var(--ease); display: inline-flex; align-items: center; gap: 5px;
}}
.peer-pill:hover {{ color: var(--txt); background: rgba(255,255,255,0.06); }}
.peer-pill.active {{
  color: #ecfdf5; background: linear-gradient(135deg, rgba(16,185,129,0.26), rgba(34,211,238,0.18));
  border-color: rgba(16,185,129,0.48); box-shadow: 0 2px 10px rgba(16,185,129,0.2);
}}
.peer-pill i {{ width: 6px; height: 6px; border-radius: 50%; background: currentColor; opacity: 0.45; transition: background .2s, box-shadow .2s, opacity .2s; }}
.peer-pill.active i {{ background: #34d399; opacity: 1; box-shadow: 0 0 6px #34d399; }}
.peer-pill.st-online i {{ background: #34d399; opacity: 1; box-shadow: 0 0 6px rgba(52,211,153,0.85); }}
.peer-pill.st-lock i {{ background: #fbbf24; opacity: 1; box-shadow: 0 0 6px rgba(251,191,36,0.85); }}
.peer-pill.st-offline i {{ background: #f43f5e; opacity: 0.78; box-shadow: none; }}
.peer-pill.st-offline:not(.active) {{ opacity: 0.72; }}
.peer-sel {{
  background: rgba(19, 27, 43, 0.9); color: var(--txt); border: 1px solid var(--line);
  border-radius: 11px; padding: 6px 9px; font-size: 12px; font-weight: 600; outline: none;
  transition: border-color .18s, background .18s; max-width: 142px;
}}
.peer-sel:hover, .peer-sel:focus {{ border-color: rgba(34,211,238,0.45); }}
.hub-link {{
  display: inline-flex; align-items: center; gap: 5px; text-decoration: none;
  color: #e0f2fe; font-size: 11.5px; font-weight: 700; letter-spacing: 0.01em;
  padding: 6px 10px; border-radius: 11px; white-space: nowrap; flex-shrink: 0;
  background: linear-gradient(135deg, rgba(14,165,233,0.22), rgba(99,102,241,0.22));
  border: 1px solid rgba(56,189,248,0.36);
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.12);
  transition: transform .18s var(--ease), box-shadow .18s var(--ease), border-color .18s;
}}
.hub-link svg {{ width: 13px; height: 13px; color: #38bdf8; flex-shrink: 0; }}
.hub-link:hover {{ transform: translateY(-1px); border-color: rgba(56,189,248,0.68); box-shadow: 0 6px 18px rgba(14,165,233,0.25); }}
.hub-link:active {{ transform: scale(0.95); }}
.telemetry {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }}
.pill {{
  position: relative; overflow: hidden;
  background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 9px 8px; text-align: center;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.06);
  transition: border-color .2s var(--ease), transform .2s var(--ease);
}}
.pill:hover {{ border-color: var(--line-hi); transform: translateY(-1px); }}
.pill-k {{ font-size: 9.5px; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; font-weight: 600; }}
.pill-v {{ font-size: 13.5px; font-weight: 700; margin-top: 3px; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.power-grid {{ display: flex; flex-direction: column; gap: 11px; }}
.power-col-main {{ display: contents; }}
.hero-live {{
  position: relative; overflow: hidden; order: 1;
  width: 100%; border-radius: 20px; padding: 15px 16px; border: 1px solid rgba(34,211,238,0.44);
  background:
    radial-gradient(280px 120px at 0% 0%, rgba(16,185,129,0.28), transparent 70%),
    radial-gradient(280px 140px at 100% 100%, rgba(59,130,246,0.28), transparent 72%),
    linear-gradient(135deg, rgba(14, 30, 44, 0.94), rgba(15, 23, 42, 0.92));
  color: #f8fafc; text-align: left; cursor: pointer;
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  box-shadow: 0 12px 30px rgba(16,185,129,0.18), inset 0 1px 0 rgba(255,255,255,0.14);
  transition: transform .22s var(--ease), box-shadow .22s var(--ease), border-color .22s;
}}
.hero-live::after {{
  content: ""; position: absolute; inset: 0; width: 45%;
  background: linear-gradient(105deg, transparent 20%, rgba(255,255,255,0.11) 50%, transparent 80%);
  transform: translateX(-160%) skewX(-18deg);
  animation: sheenSweep 6s var(--ease) infinite;
  pointer-events: none;
}}
@keyframes sheenSweep {{
  0%, 62% {{ transform: translateX(-160%) skewX(-18deg); }}
  100% {{ transform: translateX(340%) skewX(-18deg); }}
}}
.hero-live:hover {{ transform: translateY(-2px); border-color: rgba(52,211,153,0.72); box-shadow: 0 16px 38px rgba(16,185,129,0.26), inset 0 1px 0 rgba(255,255,255,0.2); }}
.hero-live:active {{ transform: scale(0.98); }}
.hero-live-l {{ display: flex; flex-direction: column; gap: 4px; min-width: 0; }}
.hero-badge {{
  display: inline-flex; align-items: center; gap: 5px; width: fit-content;
  font-size: 10px; font-weight: 800; letter-spacing: .05em; text-transform: uppercase;
  color: #6ee7b7; background: rgba(16,185,129,0.16); border: 1px solid rgba(16,185,129,0.38);
  padding: 2.5px 8px; border-radius: 999px;
}}
.live-pulse-dot {{ width: 6px; height: 6px; border-radius: 50%; background: #34d399; box-shadow: 0 0 8px #34d399; animation: pulse 1.8s infinite; }}
.hero-title {{ font-size: 15.5px; font-weight: 800; letter-spacing: -0.015em; color: #f8fafc; }}
.hero-sub {{ font-size: 11.5px; color: #94a3b8; line-height: 1.3; }}
.hero-cta {{
  flex-shrink: 0; font-size: 12px; font-weight: 800; color: #042f2e;
  background: linear-gradient(135deg, #34d399, #22d3ee);
  padding: 8px 13px; border-radius: 12px; box-shadow: 0 4px 16px rgba(34,211,238,0.34);
  transition: transform .18s var(--ease);
}}
.hero-live:hover .hero-cta {{ transform: translateX(2px); }}
.grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 11px; }}
.power-col-tiles {{ order: 2; }}
.rdp-card {{ order: 3; }}
#pwaTip {{ order: 4; }}
.btn {{
  position: relative; overflow: hidden;
  border: 1px solid var(--line); border-radius: 20px; min-height: 122px; padding: 14px 14px;
  display: flex; flex-direction: column; align-items: flex-start; justify-content: space-between;
  background: var(--card); color: var(--txt); text-align: left; cursor: pointer;
  backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
  transition: transform .2s var(--ease), border-color .22s, box-shadow .22s var(--ease);
  box-shadow: 0 10px 26px rgba(0,0,0,0.32), inset 0 1px 0 rgba(255,255,255,0.08);
  user-select: none;
}}
.btn:hover {{ transform: translateY(-3px); box-shadow: 0 16px 34px rgba(0,0,0,0.44), inset 0 1px 0 rgba(255,255,255,0.13); }}
.btn:active {{ transform: scale(0.96); }}
.btn:disabled {{ opacity: 0.52; pointer-events: none; }}
.btn-ico {{ width: 40px; height: 40px; border-radius: 13px; display: grid; place-items: center; transition: transform .22s var(--ease); }}
.btn:hover .btn-ico {{ transform: scale(1.07); }}
.btn-ico svg {{ width: 20px; height: 20px; }}
.btn-lbl {{ font-size: 16px; font-weight: 700; letter-spacing: -0.015em; }}
.btn-desc {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}
.btn-wake {{ background: linear-gradient(155deg, rgba(16,185,129,0.22), rgba(15,21,34,0.92) 66%); border-color: rgba(16,185,129,0.36); }}
.btn-wake:hover {{ border-color: rgba(52,211,153,0.68); }}
.btn-wake .btn-ico {{ background: rgba(16,185,129,0.2); color: #34d399; box-shadow: 0 0 18px rgba(16,185,129,0.2); }}
.btn-sleep {{ background: linear-gradient(155deg, rgba(99,102,241,0.21), rgba(15,21,34,0.92) 66%); border-color: rgba(99,102,241,0.34); }}
.btn-sleep:hover {{ border-color: rgba(129,140,248,0.68); }}
.btn-sleep .btn-ico {{ background: rgba(99,102,241,0.22); color: #a5b4fc; }}
.btn-sleep.arm {{ background: linear-gradient(155deg, rgba(245,158,11,0.38), rgba(24,18,12,0.96) 68%); border-color: rgba(245,158,11,0.85); animation: pulse 1.2s infinite; }}
.btn-lock {{ background: linear-gradient(155deg, rgba(34,211,238,0.18), rgba(15,21,34,0.92) 66%); border-color: rgba(34,211,238,0.3); }}
.btn-lock:hover {{ border-color: rgba(34,211,238,0.65); }}
.btn-lock .btn-ico {{ background: rgba(34,211,238,0.18); color: #67e8f9; }}
.btn-lock.arm {{ background: linear-gradient(155deg, rgba(245,158,11,0.38), rgba(24,18,12,0.96) 68%); border-color: rgba(245,158,11,0.85); animation: pulse 1.2s infinite; }}
.btn-mon {{
  grid-column: 1 / -1; min-height: 70px !important; padding: 12px 15px !important;
  flex-direction: row !important; align-items: center !important; justify-content: flex-start !important; gap: 12px;
  background: linear-gradient(135deg, rgba(16,185,129,0.14), rgba(14,165,233,0.14), rgba(15,21,34,0.92));
  border-color: rgba(52,211,153,0.34);
}}
.btn-mon:hover {{ border-color: rgba(52,211,153,0.7); }}
.btn-mon .btn-ico {{ background: rgba(52,211,153,0.18); color: #6ee7b7; flex-shrink: 0; }}
.fleet-grid {{
  display: grid; grid-template-columns: 1fr; gap: 8px;
}}
@media (min-width: 720px) {{
  .fleet-grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }}
}}
.fleet-card {{
  background: rgba(13, 19, 32, 0.78); border: 1px solid var(--line); border-radius: 15px;
  padding: 10px 12px; display: flex; align-items: center; justify-content: space-between; gap: 8px;
  cursor: pointer; transition: border-color .16s, background .16s, transform .16s;
}}
.fleet-card:hover {{ border-color: rgba(56,189,248,0.45); transform: translateY(-1px); }}
.fleet-card.active {{
  border-color: rgba(16,185,129,0.58);
  background: linear-gradient(135deg, rgba(16,185,129,0.12), rgba(14,165,233,0.08));
  box-shadow: 0 4px 18px rgba(16,185,129,0.14);
}}
.fleet-info {{ display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }}
.fleet-name {{ font-size: 13px; font-weight: 800; color: #f8fafc; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.fleet-meta {{ font-size: 10.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.fleet-acts {{ display: flex; align-items: center; gap: 4px; flex-shrink: 0; }}
.btn-rdp {{ background: linear-gradient(155deg, rgba(59,130,246,0.22), rgba(15,21,34,0.92) 66%); border-color: rgba(59,130,246,0.36); }}
.btn-rdp:hover {{ border-color: rgba(96,165,250,0.68); }}
.btn-rdp .btn-ico {{ background: rgba(59,130,246,0.2); color: #93c5fd; }}
.card {{
  background: var(--card); border: 1px solid var(--line); border-radius: 18px; padding: 13px;
  display: flex; flex-direction: column; gap: 10px;
  backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
  box-shadow: 0 10px 28px rgba(0,0,0,0.26), inset 0 1px 0 rgba(255,255,255,0.06);
}}
.row {{ display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; }}
.sec-t {{ font-size: 13.5px; font-weight: 700; color: var(--txt); letter-spacing: -0.01em; }}
.mini-btn {{
  background: var(--card-hi); color: var(--txt); border: 1px solid var(--line);
  border-radius: 10px; padding: 6px 10px; font-size: 11.5px; font-weight: 600; cursor: pointer;
  user-select: none; white-space: nowrap;
  transition: transform .15s var(--ease), background .16s, border-color .16s, color .16s;
}}
.mini-btn:hover {{ background: rgba(36, 49, 76, 0.95); border-color: var(--line-hi); }}
.mini-btn:active {{ transform: scale(0.94); }}
.mini-btn.on {{ background: rgba(16,185,129,0.22); border-color: rgba(16,185,129,0.52); color: #6ee7b7; }}
.mini-btn.on:hover {{ background: rgba(16,185,129,0.32); }}
.mini-btn.warn {{ background: rgba(245,158,11,0.2); border-color: rgba(245,158,11,0.48); color: #fde68a; }}
.mini-btn.danger {{ background: rgba(239,68,68,0.2); border-color: rgba(239,68,68,0.48); color: #fecaca; }}
.mini-btn.pri {{ background: rgba(59,130,246,0.22); border-color: rgba(59,130,246,0.5); color: #bfdbfe; }}
.mini-btn.pri:hover {{ background: rgba(59,130,246,0.32); }}
/* Live TeamViewer Pro Viewport (Cinema Fullscreen + 60fps Pinch-Zoom + 0ms Cursor) */
.tv-inline-bar {{
  background: rgba(13, 19, 32, 0.72); border: 1px solid var(--line); border-radius: 14px;
  padding: 6px 8px; backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
}}
@media (max-width: 640px) {{
  .tv-inline-bar {{
    flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
    gap: 6px; padding: 6px 7px;
  }}
  .tv-inline-bar::-webkit-scrollbar {{ display: none; }}
  .tv-inline-bar > div {{ flex-wrap: nowrap !important; flex-shrink: 0; }}
  .tv-inline-bar .mini-btn, .tv-inline-bar .peer-sel {{
    height: 32px; flex-shrink: 0; font-size: 11.5px; padding: 0 9px;
  }}
}}
.tv-stage {{
  position: relative; width: 100%; background: #020408; border-radius: 16px; overflow: hidden;
  border: 1px solid rgba(34,211,238,0.3); touch-action: none; user-select: none; -webkit-user-select: none;
  min-height: 260px; height: calc(100dvh - 248px); display: flex; align-items: center; justify-content: center;
  outline: none;
  box-shadow: 0 18px 46px rgba(0,0,0,0.56), 0 0 0 1px rgba(34,211,238,0.08);
}}
body.live-full .tv-stage {{
  position: fixed; inset: 0; width: 100vw; height: 100dvh; z-index: 60;
  border: none; border-radius: 0; min-height: 100dvh;
}}
.tv-stage.desktop-active {{ cursor: default; }}
.tv-stage:focus-within {{ border-color: rgba(34,211,238,0.45); }}
.tv-stage.kb-armed {{ box-shadow: inset 0 0 0 1.5px rgba(34,211,238,0.42); }}
.tv-ime-proxy {{
  position: fixed; left: -9999px; top: 0; width: 1px; height: 1px; opacity: 0;
  font-size: 16px; border: 0; padding: 0; margin: 0; pointer-events: none; resize: none;
}}
.tv-ime-badge {{
  position: absolute; top: calc(env(safe-area-inset-top, 4px) + 46px); left: 50%;
  transform: translateX(-50%); z-index: 84; pointer-events: none;
  background: rgba(8,14,26,0.92); color: #67e8f9; border: 1px solid rgba(34,211,238,0.45);
  border-radius: 999px; padding: 4px 12px; font-size: 12px; font-weight: 700;
  backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  box-shadow: 0 6px 20px rgba(0,0,0,0.45); max-width: calc(100vw - 24px);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.tv-zoom-layer {{
  position: relative; width: 100%; height: 100%;
  display: flex; align-items: center; justify-content: center;
  transform-origin: 0 0; will-change: transform;
}}
.tv-canvas, .tv-img {{
  width: 100%; height: 100%; object-fit: contain; display: block;
  pointer-events: none; -webkit-user-drag: none; image-rendering: auto;
}}
.tv-canvas.crisp-video {{
  filter: url(#chimeraCrispFilter) contrast(1.02);
}}
.tv-viewonly-pill {{
  position: absolute; top: 52px; left: 50%; transform: translateX(-50%);
  z-index: 64; pointer-events: none;
  padding: 4px 11px; border-radius: 999px;
  background: rgba(6,182,212,0.22); border: 1px solid rgba(34,211,238,0.62);
  color: #cffafe; font-size: 11px; font-weight: 700; letter-spacing: 0.4px;
  backdrop-filter: blur(8px);
}}
.awake-card {{
  margin-top: 8px; padding: 10px 12px; display: flex; flex-direction: column; gap: 7px;
}}
.awake-row {{
  display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;
}}
.tv-spark-box {{
  margin-top: 6px; padding: 7px 8px; border-radius: 10px;
  background: rgba(2,6,23,0.65); border: 1px solid rgba(148,163,184,0.18);
}}
.tv-spark-canvas {{ width: 100%; height: 48px; display: block; border-radius: 6px; }}
.tv-doc-out {{
  margin-top: 5px; font-size: 10.5px; line-height: 1.45; color: #cbd5e1;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: pre-wrap; word-break: break-word; max-height: 130px; overflow-y: auto;
}}
.tv-sharp-canvas {{
  position: absolute; inset: 0; width: 100%; height: 100%;
  display: block; pointer-events: none; z-index: 4;
}}
.tv-cursor {{
  position: absolute; top: 0; left: 0; width: 28px; height: 28px; z-index: 76;
  pointer-events: none; will-change: transform; display: none;
  filter: drop-shadow(0 2px 5px rgba(0,0,0,0.88));
}}
.tv-cursor.show {{ display: block; }}
.tv-cursor .cur-halo {{
  position: absolute; top: -13px; left: -13px; width: 26px; height: 26px; border-radius: 50%;
  border: 2px solid rgba(34,211,238,0.68); background: rgba(34,211,238,0.14);
  transform: scale(0.65); opacity: 0; transition: opacity .15s ease, transform .15s ease, border-color .15s;
}}
.tv-cursor .cur-tip-dot {{
  position: absolute; top: -2.5px; left: -2.5px; width: 5px; height: 5px; border-radius: 50%;
  background: #22d3ee; box-shadow: 0 0 8px #22d3ee; opacity: 0.72; transition: transform .14s, background .14s;
}}
.tv-cursor .cur-svg {{ position: absolute; top: 0; left: 0; display: none; transition: transform .12s var(--ease); }}
.tv-cursor .cur-svg-arrow {{ display: block; top: -1px; left: -1px; }}
.tv-cursor .cur-svg-hand {{ top: -2px; left: -7px; }}
.tv-cursor .cur-svg-ibeam {{ top: -11px; left: -11px; }}
.tv-cursor .cur-svg-grab {{ top: -11px; left: -11px; }}
.tv-cursor.hand .cur-svg-arrow {{ display: none; }}
.tv-cursor.hand .cur-svg-hand {{ display: block; }}
.tv-cursor.hand .cur-halo {{ opacity: 0.92; transform: scale(1.02); border-color: #22d3ee; background: rgba(34,211,238,0.18); }}
.tv-cursor.hand .cur-tip-dot {{ background: #34d399; box-shadow: 0 0 10px #34d399; transform: scale(1.25); }}
.tv-cursor.ibeam .cur-svg-arrow, .tv-cursor.ibeam .cur-svg-hand {{ display: none; }}
.tv-cursor.ibeam .cur-svg-ibeam {{ display: block; }}
.tv-cursor.ibeam .cur-halo {{ opacity: 0.92; transform: scale(1.05); border-color: #38bdf8; background: rgba(56,189,248,0.2); }}
.tv-cursor.ibeam .cur-tip-dot {{ background: #38bdf8; box-shadow: 0 0 10px #38bdf8; }}
.tv-cursor.active .cur-halo {{ opacity: 1; transform: scale(1); }}
.tv-cursor.dragging .cur-svg-arrow, .tv-cursor.dragging .cur-svg-hand, .tv-cursor.dragging .cur-svg-ibeam {{ display: none; }}
.tv-cursor.dragging .cur-svg-grab {{ display: block; }}
.tv-cursor.dragging .cur-halo {{
  opacity: 1; transform: scale(1.24); border-color: #34d399; background: rgba(16,185,129,0.28);
}}
.tv-cursor.tapping .cur-svg {{ transform: scale(0.84); }}
.tv-long-ring {{
  position: absolute; top: 0; left: 0; width: 52px; height: 52px; margin: -26px 0 0 -26px;
  z-index: 79; pointer-events: none; display: none;
}}
.tv-long-ring.show {{ display: block; }}
.tv-long-ring circle {{
  fill: rgba(245,158,11,0.12); stroke: #f59e0b; stroke-width: 3.5; stroke-linecap: round;
  stroke-dasharray: 132; stroke-dashoffset: 132; transform: rotate(-90deg); transform-origin: 50% 50%;
}}
.tv-long-ring.anim circle {{
  animation: tvCharge .41s linear forwards;
}}
@keyframes tvCharge {{ from {{ stroke-dashoffset: 132; }} to {{ stroke-dashoffset: 0; }} }}
.tv-float-bar {{
  position: absolute; top: calc(env(safe-area-inset-top, 4px) + 6px); left: 50%;
  transform: translateX(-50%); z-index: 80;
  display: flex; align-items: center; gap: 4px; flex-wrap: nowrap;
  background: rgba(9,13,22,0.82); border: 1px solid rgba(255,255,255,0.16);
  border-radius: 999px; padding: 4px 6px; backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  box-shadow: 0 6px 24px rgba(0,0,0,0.45);
  max-width: calc(100% - 12px); overflow-x: auto; scrollbar-width: none;
  transition: opacity .25s ease, transform .2s ease;
}}
.tv-float-bar::-webkit-scrollbar {{ display: none; }}
body.live-full .tv-float-bar.idle {{ opacity: 0.85; }}
body.live-full .tv-float-bar.edge-hidden {{
  transform: translate(-50%, -145%) !important; opacity: 0 !important; pointer-events: none;
}}
.tv-edge-notch {{
  position: absolute; top: 0; left: 50%; transform: translateX(-50%);
  z-index: 81; display: none; align-items: flex-start; justify-content: center;
  width: 96px; height: 18px; padding-top: 3px; cursor: pointer; background: transparent; border: 0;
}}
.tv-edge-notch span {{
  width: 52px; height: 4px; border-radius: 999px;
  background: rgba(56, 189, 248, 0.52);
  box-shadow: 0 0 12px rgba(34, 211, 238, 0.48);
  transition: width .18s var(--ease), background .18s;
}}
.tv-edge-notch:hover span {{ width: 68px; background: rgba(52, 211, 153, 0.95); }}
body.live-full .tv-edge-notch.show {{ display: flex; }}
.tv-float-bar:hover, .tv-float-bar:active, .tv-float-bar.open {{ opacity: 1 !important; }}
.tv-float-bar.collapsed > *:not(#btnFloatCollapse):not(#tvFloatStat) {{ display: none !important; }}
.tv-pill-btn {{
  background: rgba(255,255,255,0.08); color: #f1f5f9; border: 1px solid rgba(255,255,255,0.12);
  border-radius: 999px; padding: 4px 8px; font-size: 11px; font-weight: 700; cursor: pointer;
  white-space: nowrap; flex-shrink: 0; line-height: 1.2;
}}
.tv-pill-btn:active {{ transform: scale(0.93); }}
.tv-pill-btn.on {{ background: rgba(16,185,129,0.28); border-color: rgba(16,185,129,0.6); color: #6ee7b7; }}
.tv-pill-btn.pri {{ background: rgba(59,130,246,0.28); border-color: rgba(59,130,246,0.55); color: #bfdbfe; }}
.tv-pill-btn.warn {{ background: rgba(245,158,11,0.28); border-color: rgba(245,158,11,0.55); color: #fde68a; }}
.tv-pill-stat {{
  font-size: 10.5px; font-weight: 700; color: #a7f3d0; padding: 3px 7px; white-space: nowrap;
  font-variant-numeric: tabular-nums; flex-shrink: 0;
}}
.tv-popover {{
  position: absolute; top: calc(env(safe-area-inset-top, 4px) + 46px); right: 16px; z-index: 88;
  width: min(300px, calc(100vw - 32px)); max-height: calc(100dvh - 76px); overflow-y: auto;
  background: rgba(11,16,28,0.95); border: 1px solid rgba(255,255,255,0.16); border-radius: 16px;
  padding: 12px; backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
  box-shadow: 0 14px 36px rgba(0,0,0,0.65); display: flex; flex-direction: column; gap: 9px;
}}
.tv-pop-row {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; }}
.tv-pop-adv {{
  border-top: 1px solid rgba(255,255,255,0.1); padding-top: 7px; margin-top: 2px;
  display: flex; flex-direction: column; gap: 8px;
}}
.tv-pop-adv > summary {{
  cursor: pointer; list-style: none; font-size: 11.5px; font-weight: 700; color: #94a3b8;
  display: flex; align-items: center; justify-content: space-between; user-select: none;
  padding: 2px 0;
}}
.tv-pop-adv > summary::-webkit-details-marker {{ display: none; }}
.tv-pop-adv[open] > summary {{ color: #67e8f9; margin-bottom: 4px; }}
#liveQuality, #btnLiveStreamMode {{ display: none !important; }}
.autopilot-pill {{
  background: linear-gradient(135deg, rgba(16,185,129,0.26), rgba(14,165,233,0.22)) !important;
  border-color: rgba(52,211,153,0.58) !important; color: #a7f3d0 !important;
  font-variant-numeric: tabular-nums;
}}
.autopilot-pill.eco {{
  background: linear-gradient(135deg, rgba(245,158,11,0.26), rgba(234,88,12,0.2)) !important;
  border-color: rgba(251,191,36,0.58) !important; color: #fde68a !important;
}}
.tv-spotlight {{
  position: absolute; inset: 0; z-index: 120;
  background: rgba(4, 8, 16, 0.56); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  display: flex; align-items: flex-start; justify-content: center; padding: 52px 14px 14px;
}}
.tv-spot-card {{
  width: min(560px, 100%); max-height: calc(100% - 20px); overflow-y: auto;
  background: rgba(11, 17, 30, 0.96); border: 1px solid rgba(56,189,248,0.38);
  border-radius: 20px; padding: 14px; display: flex; flex-direction: column; gap: 11px;
  box-shadow: 0 24px 64px rgba(0,0,0,0.72), inset 0 1px 0 rgba(255,255,255,0.1);
  animation: chipPop .16s var(--ease);
}}
.tv-spot-head {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
.tv-spot-title {{ font-size: 13.5px; font-weight: 800; color: #e0f2fe; letter-spacing: .01em; }}
.tv-spot-health {{
  font-size: 11px; font-weight: 700; color: #6ee7b7;
  background: rgba(16,185,129,0.12); border: 1px solid rgba(16,185,129,0.32);
  border-radius: 10px; padding: 6px 10px; font-variant-numeric: tabular-nums;
}}
.tv-spot-sec {{ font-size: 10.5px; font-weight: 800; text-transform: uppercase; letter-spacing: .06em; color: #64748b; }}
.tv-spot-peers {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.tv-spot-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(122px, 1fr)); gap: 6px; }}
.tv-spot-btn {{
  background: rgba(255,255,255,0.06); color: #f1f5f9; border: 1px solid rgba(255,255,255,0.11);
  border-radius: 11px; padding: 8px 9px; font-size: 11.5px; font-weight: 700; cursor: pointer;
  text-align: left; display: flex; align-items: center; gap: 6px;
  transition: transform .12s var(--ease), background .14s, border-color .14s;
}}
.tv-spot-btn:hover {{ background: rgba(56,189,248,0.16); border-color: rgba(56,189,248,0.45); }}
.tv-spot-btn:active {{ transform: scale(0.96); }}
.tv-spot-btn.on {{ background: rgba(16,185,129,0.24); border-color: rgba(52,211,153,0.6); color: #a7f3d0; }}
.tv-spot-btn.warn {{ background: rgba(245,158,11,0.16); border-color: rgba(245,158,11,0.42); color: #fde68a; }}
.tv-key-drawer {{
  position: fixed; left: 50%; bottom: calc(env(safe-area-inset-bottom, 6px) + 6px);
  transform: translateX(-50%); z-index: 160; width: min(680px, calc(100vw - 12px));
  background: rgba(11,16,28,0.90); border: 1px solid rgba(255,255,255,0.16); border-radius: 16px;
  padding: 6px 7px; backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
  box-shadow: 0 10px 28px rgba(0,0,0,0.58); display: flex; flex-direction: column; gap: 5px;
}}
.tv-key-drawer.kb-docked {{
  width: min(720px, 100vw); border-radius: 14px 14px 0 0; border-bottom: 0;
  background: rgba(13,18,30,0.94); box-shadow: 0 -4px 20px rgba(0,0,0,0.45);
}}
.tv-kb-strip {{
  display: flex; align-items: center; gap: 5px; flex-wrap: nowrap;
  overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
}}
.tv-kb-strip::-webkit-scrollbar {{ display: none; }}
.tv-kb-strip .mini-btn {{
  flex-shrink: 0; white-space: nowrap; min-height: 32px; padding: 5px 9px; font-size: 11.5px;
  background: rgba(255,255,255,0.085); border-color: rgba(255,255,255,0.13); border-radius: 10px;
}}
.tv-kb-hint-chip {{
  position: absolute; right: calc(env(safe-area-inset-right, 4px) + 12px);
  bottom: calc(env(safe-area-inset-bottom, 6px) + 64px); z-index: 86;
  background: linear-gradient(135deg, rgba(14,165,233,0.95), rgba(16,185,129,0.92));
  color: #ffffff; border: 1px solid rgba(224,242,254,0.6);
  border-radius: 999px; padding: 9px 16px; font-size: 13px; font-weight: 800;
  display: inline-flex; align-items: center; gap: 6px;
  box-shadow: 0 8px 24px rgba(14,165,233,0.48), inset 0 1px 0 rgba(255,255,255,0.28);
  cursor: pointer; touch-action: manipulation;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  animation: chipPop .22s var(--ease);
}}
.tv-kb-hint-chip:active {{ transform: scale(0.94); }}
@keyframes chipPop {{ from {{ opacity: 0; transform: translateY(10px) scale(0.9); }} to {{ opacity: 1; transform: translateY(0) scale(1); }} }}
.mini-btn.mod-key.held {{
  background: rgba(34,211,238,0.34); border-color: #22d3ee; color: #ecfeff;
}}
.tv-key-drawer.auto-prompt {{
  border-color: #22d3ee;
  box-shadow: 0 0 0 2px rgba(34,211,238,0.35), 0 12px 34px rgba(0,0,0,0.72);
}}
.tv-photo-tray {{
  display: flex; align-items: center; gap: 8px; padding: 6px 8px;
  border-radius: 12px; background: rgba(15,23,42,0.92);
  border: 1px solid rgba(56,189,248,0.32); flex-wrap: wrap;
}}
.tv-photo-thumb {{
  width: 44px; height: 44px; object-fit: cover; border-radius: 8px;
  border: 1px solid rgba(255,255,255,0.2); flex-shrink: 0;
}}
.tv-photo-meta {{ font-size: 11.5px; color: #cbd5e1; flex: 1; min-width: 90px; }}
#tvKeyInp {{ font-size: 16px; padding: 8px 11px; border-radius: 12px; }}
.tv-thumb-dock {{
  position: absolute; right: calc(env(safe-area-inset-right, 4px) + 10px);
  bottom: calc(env(safe-area-inset-bottom, 6px) + 12px); z-index: 82;
  display: flex; align-items: center; gap: 5px;
  background: rgba(10,15,26,0.82); border: 1px solid rgba(255,255,255,0.16);
  border-radius: 999px; padding: 5px 6px;
  backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 10px 28px rgba(0,0,0,0.52), inset 0 1px 0 rgba(255,255,255,0.1);
}}
.tv-dock-btn {{
  min-width: 38px; height: 36px; border-radius: 999px; border: 1px solid rgba(255,255,255,0.12);
  background: rgba(255,255,255,0.08); color: #f8fafc; font-size: 11.5px; font-weight: 700;
  padding: 0 9px; cursor: pointer; user-select: none; touch-action: manipulation;
  display: inline-flex; align-items: center; justify-content: center; gap: 4px;
  transition: transform .14s var(--ease), background .16s, border-color .16s, box-shadow .18s;
}}
.tv-dock-btn svg {{ width: 15px; height: 15px; flex-shrink: 0; }}
.tv-dock-btn:active {{ transform: scale(0.9); }}
.tv-dock-btn.held {{ background: rgba(16,185,129,0.34); border-color: #34d399; color: #ecfdf5; box-shadow: 0 0 14px rgba(16,185,129,0.35); }}
.tv-dock-btn.text-ready {{
  background: rgba(14,165,233,0.34); border-color: #38bdf8; color: #e0f2fe;
  box-shadow: 0 0 16px rgba(56,189,248,0.5); animation: pulse 1.6s infinite;
}}
/* v36 CHIMERA APEX: Context Smart Bar, Magnetic UIA Snap, 3x Touch Loupe, 8-Way Radial Wheel, Native Composer */
.tv-ctx-bar {{
  display: flex; align-items: center; gap: 5px; flex-wrap: nowrap;
  overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
  background: rgba(10, 16, 28, 0.78); border: 1px solid rgba(56,189,248,0.18);
  border-radius: 13px; padding: 5px 7px; backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
}}
.tv-ctx-bar::-webkit-scrollbar {{ display: none; }}
.tv-ctx-tag {{
  font-size: 10px; font-weight: 800; letter-spacing: .04em; text-transform: uppercase;
  color: #67e8f9; background: rgba(34,211,238,0.14); border: 1px solid rgba(34,211,238,0.3);
  border-radius: 999px; padding: 3px 8px; flex-shrink: 0; white-space: nowrap;
}}
.tv-ctx-btn {{
  background: rgba(255,255,255,0.075); color: #f1f5f9; border: 1px solid rgba(255,255,255,0.12);
  border-radius: 9px; padding: 5px 10px; font-size: 11.5px; font-weight: 700; cursor: pointer;
  white-space: nowrap; flex-shrink: 0; transition: transform .13s var(--ease), background .15s;
}}
.tv-ctx-btn:active {{ transform: scale(0.93); }}
.tv-ctx-btn.pri {{ background: rgba(16,185,129,0.22); border-color: rgba(16,185,129,0.48); color: #a7f3d0; }}
.tv-snap-box {{
  position: absolute; top: 0; left: 0; z-index: 74; pointer-events: none;
  border: 2px solid #22d3ee; border-radius: 7px;
  background: rgba(34,211,238,0.12);
  box-shadow: 0 0 16px rgba(34,211,238,0.42), inset 0 0 8px rgba(34,211,238,0.16);
  transition: transform .08s ease-out, width .08s ease-out, height .08s ease-out, opacity .12s;
}}
.tv-snap-lbl {{
  position: absolute; left: 0; bottom: calc(100% + 4px);
  background: rgba(8,14,26,0.92); color: #67e8f9; border: 1px solid rgba(34,211,238,0.5);
  border-radius: 6px; padding: 2px 7px; font-size: 10.5px; font-weight: 800;
  white-space: nowrap; max-width: 180px; overflow: hidden; text-overflow: ellipsis;
}}
.tv-loupe {{
  position: absolute; top: 0; left: 0; width: 122px; height: 122px; margin: -61px 0 0 -61px;
  border-radius: 50%; z-index: 85; pointer-events: none; overflow: hidden;
  border: 2.5px solid #22d3ee; background: #020617;
  box-shadow: 0 14px 36px rgba(0,0,0,0.72), 0 0 0 3px rgba(34,211,238,0.22);
}}
.tv-loupe canvas {{ width: 100%; height: 100%; display: block; }}
.tv-loupe::before, .tv-loupe::after {{
  content: ""; position: absolute; left: 50%; top: 50%; pointer-events: none;
  background: rgba(34,211,238,0.88); box-shadow: 0 0 4px #000;
}}
.tv-loupe::before {{ width: 18px; height: 1.5px; transform: translate(-50%, -50%); }}
.tv-loupe::after {{ width: 1.5px; height: 18px; transform: translate(-50%, -50%); }}
.tv-radial-orb {{
  position: absolute; left: 10px; bottom: 14px; z-index: 83;
  width: 44px; height: 44px; border-radius: 50%;
  background: radial-gradient(circle at 35% 30%, rgba(56,189,248,0.42), rgba(15,23,42,0.88));
  border: 1.5px solid rgba(56,189,248,0.58); color: #e0f2fe;
  box-shadow: 0 8px 24px rgba(0,0,0,0.55), 0 0 14px rgba(56,189,248,0.28);
  display: grid; place-items: center; cursor: pointer; touch-action: none; user-select: none;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  transition: transform .16s var(--ease), border-color .16s;
}}
.tv-radial-orb.open {{ transform: scale(1.08); border-color: #34d399; }}
.tv-radial-orb svg {{ width: 20px; height: 20px; pointer-events: none; }}
.tv-radial-wheel {{
  position: absolute; left: 50%; top: 50%; width: 224px; height: 224px;
  margin: -112px 0 0 -112px; z-index: 90; pointer-events: none;
  border-radius: 50%;
  background: radial-gradient(circle, rgba(10,16,30,0.82) 22%, rgba(12,20,38,0.92) 100%);
  border: 1.5px solid rgba(56,189,248,0.45);
  box-shadow: 0 18px 48px rgba(0,0,0,0.72), inset 0 0 24px rgba(34,211,238,0.12);
  backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  animation: chipPop .16s var(--ease);
}}
.tv-rw-item {{
  position: absolute; left: 50%; top: 50%; width: 66px; margin-left: -33px; margin-top: -15px;
  text-align: center; font-size: 11px; font-weight: 800; color: #cbd5e1;
  padding: 5px 4px; border-radius: 999px; border: 1px solid transparent;
  transition: background .1s, color .1s, transform .1s;
}}
.tv-rw-item.active {{
  background: linear-gradient(135deg, rgba(16,185,129,0.42), rgba(34,211,238,0.34));
  border-color: #34d399; color: #ffffff; transform: scale(1.12);
  box-shadow: 0 4px 14px rgba(16,185,129,0.35);
}}
.tv-rw-center {{
  position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
  width: 58px; height: 58px; border-radius: 50%;
  background: rgba(15,23,42,0.95); border: 1px solid rgba(255,255,255,0.18);
  display: grid; place-items: center; font-size: 10px; font-weight: 800; color: #67e8f9; text-align: center;
}}
.tv-composer-modal {{
  position: fixed; inset: 0; z-index: 190;
  background: rgba(3, 6, 14, 0.72); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  display: flex; align-items: flex-end; justify-content: center; padding: 10px;
}}
.tv-comp-sheet {{
  width: min(560px, 100%); background: rgba(13, 19, 34, 0.97);
  border: 1px solid rgba(56,189,248,0.34); border-radius: 22px;
  padding: 13px; display: flex; flex-direction: column; gap: 9px;
  box-shadow: 0 20px 52px rgba(0,0,0,0.75), inset 0 1px 0 rgba(255,255,255,0.1);
  animation: chipPop .2s var(--ease);
}}
.tv-comp-ta {{
  width: 100%; min-height: 112px; max-height: 36dvh; resize: vertical;
  background: rgba(6, 10, 18, 0.94); color: #f8fafc;
  border: 1px solid rgba(255,255,255,0.14); border-radius: 14px;
  padding: 11px 12px; font-size: 16px; line-height: 1.45; font-family: inherit; outline: none;
}}
.tv-comp-ta:focus {{ border-color: #22d3ee; }}
.tv-ripple {{
  position: absolute; width: 28px; height: 28px; margin: -14px 0 0 -14px; border-radius: 50%;
  border: 2px solid #22d3ee; background: rgba(34,211,238,0.25); pointer-events: none; z-index: 78;
  animation: rip .34s ease-out forwards;
}}
.tv-ripple.rclick {{ border-color: #f59e0b; background: rgba(245,158,11,0.3); }}
.tv-ripple.mclick {{ border-color: #a855f7; background: rgba(168,85,247,0.3); }}
@keyframes rip {{ from {{ transform: scale(0.4); opacity: 1; }} to {{ transform: scale(1.65); opacity: 0; }} }}
/* v37 TACTILE MOUSE & SENSOR ENGINE: Magic Mouse Capsule, Edge Scroll Rail, Taptic Bridge, Gyro Badge */
.tv-haptic-bridge {{
  position: fixed; left: -9999px; top: -9999px; width: 1px; height: 1px;
  opacity: 0; overflow: hidden; pointer-events: none;
}}
.tv-mouse-capsule {{
  position: absolute; left: 50%; transform: translateX(-50%); bottom: calc(env(safe-area-inset-bottom, 6px) + 10px);
  z-index: 84; display: flex; align-items: center; gap: 3px;
  background: rgba(10, 16, 28, 0.86); border: 1px solid rgba(56,189,248,0.34);
  border-radius: 999px; padding: 4px 5px; touch-action: none; user-select: none;
  backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 10px 28px rgba(0,0,0,0.58), inset 0 1px 0 rgba(255,255,255,0.12);
  transition: opacity .18s var(--ease), border-color .18s;
}}
.tv-mouse-capsule.folded .tv-cap-body {{ display: none; }}
.tv-mouse-capsule.folded {{ padding: 4px; }}
.tv-cap-body {{ display: flex; align-items: center; gap: 3px; }}
.tv-cap-grip {{
  width: 22px; height: 36px; border-radius: 999px; border: none;
  background: transparent; color: rgba(148,163,184,0.82);
  display: grid; place-items: center; cursor: grab; touch-action: none; padding: 0;
  font-size: 13px; letter-spacing: -1px;
}}
.tv-cap-grip:active {{ color: #67e8f9; cursor: grabbing; }}
.tv-cap-btn {{
  min-width: 44px; height: 36px; border-radius: 999px;
  border: 1px solid rgba(255,255,255,0.14);
  background: rgba(255,255,255,0.08); color: #f8fafc;
  font-size: 12px; font-weight: 800; letter-spacing: .02em;
  display: inline-flex; align-items: center; justify-content: center;
  padding: 0 8px; cursor: pointer; touch-action: none; user-select: none;
  transition: transform .1s var(--ease), background .14s, border-color .14s, box-shadow .14s;
}}
.tv-cap-btn.held-l {{
  background: rgba(34,211,238,0.34); border-color: #22d3ee; color: #ecfeff;
  transform: scale(0.94); box-shadow: 0 0 14px rgba(34,211,238,0.45);
}}
.tv-cap-btn.held-r {{
  background: rgba(245,158,11,0.34); border-color: #f59e0b; color: #fef3c7;
  transform: scale(0.94); box-shadow: 0 0 14px rgba(245,158,11,0.45);
}}
.tv-cap-btn.held-drag {{
  background: rgba(16,185,129,0.34); border-color: #34d399; color: #ecfdf5;
  box-shadow: 0 0 14px rgba(16,185,129,0.5);
}}
.tv-cap-btn.held-scroll {{
  background: rgba(56,189,248,0.34); border-color: #38bdf8; color: #e0f2fe;
  box-shadow: 0 0 14px rgba(56,189,248,0.48);
}}
.tv-cap-btn.scr-step {{
  min-width: 32px; padding: 0 6px; font-size: 11px;
}}
.tv-cap-wheel {{
  position: relative; width: 40px; height: 36px; border-radius: 11px;
  border: 1px solid rgba(56,189,248,0.42);
  background: linear-gradient(180deg, rgba(15,23,42,0.96), rgba(30,41,59,0.92), rgba(15,23,42,0.96));
  overflow: hidden; touch-action: none; user-select: none; cursor: ns-resize;
  display: grid; place-items: center;
  box-shadow: inset 0 4px 8px rgba(0,0,0,0.6), inset 0 -4px 8px rgba(0,0,0,0.6);
}}
.tv-cap-wheel.active {{
  border-color: #22d3ee;
  box-shadow: inset 0 4px 8px rgba(0,0,0,0.6), 0 0 14px rgba(34,211,238,0.48);
}}
.tv-cap-wheel-grooves {{
  position: absolute; inset: 2px 5px; border-radius: 7px; opacity: 0.72;
  background-image: repeating-linear-gradient(
    to bottom,
    rgba(103,232,249,0.52) 0px,
    rgba(103,232,249,0.52) 2px,
    transparent 2px,
    transparent 7px
  );
  background-size: 100% 24px;
  pointer-events: none;
}}
.tv-cap-wheel-ico {{
  position: relative; z-index: 2; font-size: 11px; font-weight: 900;
  color: #e0f2fe; text-shadow: 0 1px 4px rgba(0,0,0,0.95); pointer-events: none;
}}
.tv-cap-fold {{
  width: 24px; height: 34px; border-radius: 999px; border: none;
  background: rgba(255,255,255,0.05); color: #94a3b8; font-size: 13px; font-weight: 800;
  display: grid; place-items: center; cursor: pointer; touch-action: manipulation; padding: 0;
}}
.tv-cap-fold:active {{ color: #f8fafc; background: rgba(255,255,255,0.14); }}
.tv-edge-scroll-rail {{
  position: absolute; right: 0; top: 56px; bottom: 72px; width: 24px; z-index: 44;
  touch-action: none; user-select: none;
  display: flex; align-items: center; justify-content: flex-end; padding-right: 3px;
}}
.tv-edge-scroll-track {{
  width: 4px; height: 68%; border-radius: 999px;
  background: rgba(148,163,184,0.16);
  position: relative; overflow: visible;
  transition: width .15s var(--ease), background .15s;
}}
.tv-edge-scroll-rail.active .tv-edge-scroll-track {{
  width: 7px; background: rgba(34,211,238,0.24);
  box-shadow: 0 0 12px rgba(34,211,238,0.35);
}}
.tv-edge-scroll-thumb {{
  position: absolute; left: -1px; right: -1px; top: 50%; height: 34px; margin-top: -17px;
  border-radius: 999px; background: rgba(56,189,248,0.52);
  box-shadow: 0 0 8px rgba(56,189,248,0.45);
  transition: background .12s, transform .08s linear;
}}
.tv-edge-scroll-rail.active .tv-edge-scroll-thumb {{
  background: #22d3ee; box-shadow: 0 0 14px rgba(34,211,238,0.85);
}}
.tv-gyro-badge {{
  position: absolute; left: 10px; bottom: 64px; z-index: 84;
  display: inline-flex; align-items: center; gap: 6px;
  background: rgba(10,16,30,0.9); border: 1px solid rgba(52,211,153,0.5);
  color: #a7f3d0; border-radius: 999px; padding: 5px 10px;
  font-size: 11px; font-weight: 800; cursor: pointer; touch-action: manipulation;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  box-shadow: 0 8px 22px rgba(0,0,0,0.52);
}}
.tv-gyro-badge.tilting {{ border-color: #22d3ee; color: #e0f2fe; box-shadow: 0 0 16px rgba(34,211,238,0.45); }}
/* v38 CHIMERA BEAM: Dual-Machine Visual File Commander, Streaming Progress & Live Screen Drag-Drop */
.tv-stage-drop-mask {{
  position: absolute; inset: 8px; z-index: 95; border-radius: 14px;
  border: 2.5px dashed #22d3ee; background: rgba(6, 15, 30, 0.86);
  backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px;
  color: #ecfeff; font-size: 14px; font-weight: 800; text-align: center; padding: 18px;
  pointer-events: none; box-shadow: inset 0 0 36px rgba(34,211,238,0.22);
}}
.sr-file-inp {{
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}}
.beam-dot {{
  width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; display: inline-block;
  background: #64748b; transition: background .2s, box-shadow .2s;
}}
.beam-dot.online {{ background: #34d399; box-shadow: 0 0 8px rgba(52,211,153,0.85); }}
.beam-dot.lock {{ background: #fbbf24; box-shadow: 0 0 8px rgba(251,191,36,0.8); }}
.beam-dot.offline {{ background: #f43f5e; box-shadow: 0 0 6px rgba(244,63,94,0.45); }}
.beam-dot.loading {{ background: #38bdf8; animation: pulse 1.1s infinite; }}
.beam-route-bar {{
  display: flex; flex-direction: column; justify-content: center; gap: 8px;
  background: linear-gradient(135deg, rgba(14,165,233,0.10), rgba(16,185,129,0.09));
  border: 1px solid rgba(56,189,248,0.22); border-radius: 16px; padding: 12px 14px;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
}}
.beam-route-flow {{
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
}}
.beam-node-pill {{
  display: inline-flex; align-items: center; gap: 6px; flex: 1 1 130px; min-width: 0;
  background: rgba(8,13,24,0.84); border: 1px solid rgba(255,255,255,0.11);
  border-radius: 12px; padding: 6px 10px; font-size: 11px; font-weight: 800; color: #94a3b8;
  transition: border-color .16s, background .16s;
}}
.beam-node-lbl {{ flex-shrink: 0; letter-spacing: 0.02em; }}
.beam-node-pill.pane-a-pill {{ border-color: rgba(56,189,248,0.26); }}
.beam-node-pill.pane-b-pill {{ border-color: rgba(16,185,129,0.26); }}
.beam-node-pill select {{
  background: transparent; border: none; color: #f1f5f9; font-weight: 800; font-size: 12.5px;
  outline: none; cursor: pointer; flex: 1; min-width: 0;
}}
.beam-node-pill select option {{ background: #0f172a; color: #f8fafc; }}
.beam-swap-btn {{
  width: 34px; height: 34px; padding: 0; border-radius: 11px; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center; font-size: 14px;
}}
.beam-route-sub {{
  display: flex; align-items: center; gap: 6px; font-size: 11px; color: #94a3b8; font-weight: 600;
}}
.beam-dropzone {{
  position: relative;
  border: 1.5px dashed rgba(56,189,248,0.38); border-radius: 16px;
  background: radial-gradient(circle at top right, rgba(16,185,129,0.10), rgba(11,18,32,0.82) 64%);
  padding: 12px 14px; display: flex; flex-direction: column; justify-content: center; gap: 9px;
  transition: border-color .18s var(--ease), background .18s var(--ease), box-shadow .18s var(--ease);
}}
.beam-dropzone.over {{
  border-color: #34d399; background: rgba(16,185,129,0.16);
  box-shadow: 0 0 26px rgba(16,185,129,0.28);
}}
.beam-drop-top {{
  display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
}}
.beam-drop-info {{ display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1; }}
.beam-drop-path {{
  font-size: 11.5px; color: #cbd5e1; font-family: ui-monospace, Consolas, monospace;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}}
.beam-drop-controls {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
}}
.beam-tgt-seg {{
  display: inline-flex; align-items: center; gap: 3px; padding: 3px;
  background: rgba(6,10,18,0.78); border: 1px solid rgba(255,255,255,0.1); border-radius: 11px;
}}
.beam-tgt-pill {{
  display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px; border-radius: 8px;
  border: 1px solid transparent; background: transparent; color: #94a3b8;
  font-size: 11.5px; font-weight: 700; cursor: pointer; white-space: nowrap;
  transition: all .16s var(--ease);
}}
.beam-tgt-pill:hover {{ color: #f1f5f9; background: rgba(255,255,255,0.05); }}
.beam-tgt-pill.on.side-a {{
  background: rgba(56,189,248,0.18); border-color: rgba(56,189,248,0.45); color: #e0f2fe;
}}
.beam-tgt-pill.on.side-b {{
  background: rgba(16,185,129,0.20); border-color: rgba(16,185,129,0.48); color: #d1fae5;
}}
.beam-cta-btn {{
  display: inline-flex; align-items: center; gap: 6px; padding: 7px 14px; border-radius: 11px;
  border: 1px solid rgba(52,211,153,0.52); cursor: pointer; font-size: 12px; font-weight: 800;
  color: #ecfdf5; white-space: nowrap;
  background: linear-gradient(135deg, rgba(16,185,129,0.34), rgba(14,165,233,0.28));
  box-shadow: 0 4px 16px rgba(16,185,129,0.20), inset 0 1px 0 rgba(255,255,255,0.16);
  transition: transform .14s var(--ease), box-shadow .16s, border-color .16s;
}}
.beam-cta-btn:hover {{
  transform: translateY(-1px); border-color: #34d399;
  box-shadow: 0 6px 20px rgba(16,185,129,0.32);
}}
.beam-cta-btn:active {{ transform: scale(0.97); }}
.beam-offline-banner {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  padding: 6px 10px; border-radius: 10px; font-size: 11px; font-weight: 600;
  background: rgba(244,63,94,0.11); border: 1px solid rgba(244,63,94,0.30); color: #fecdd3;
}}
.beam-dual-grid {{
  display: grid; grid-template-columns: 1fr; gap: 12px;
}}
.beam-pane {{
  position: relative; overflow: hidden;
  background: rgba(12,18,31,0.82); border: 1px solid var(--line); border-radius: 16px;
  padding: 12px; display: flex; flex-direction: column; gap: 9px; min-width: 0;
  transition: border-color .18s var(--ease), box-shadow .18s var(--ease), background .18s;
}}
.beam-pane.pane-a {{ border-color: rgba(56,189,248,0.22); }}
.beam-pane.pane-b {{ border-color: rgba(16,185,129,0.22); }}
.beam-pane.pane-a.is-target {{
  border-color: rgba(56,189,248,0.58);
  box-shadow: 0 0 0 1px rgba(56,189,248,0.18), 0 10px 28px rgba(14,165,233,0.12);
}}
.beam-pane.pane-b.is-target {{
  border-color: rgba(16,185,129,0.58);
  box-shadow: 0 0 0 1px rgba(16,185,129,0.18), 0 10px 28px rgba(16,185,129,0.12);
}}
.beam-pane-hdr {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
}}
.beam-pane-title-wrap {{
  display: flex; align-items: center; gap: 7px; min-width: 150px; flex: 1 1 auto;
}}
.beam-pane-tools {{ display: flex; align-items: center; gap: 4px; flex-shrink: 0; }}
@media (max-width: 560px) {{
  .beam-node-lbl {{ display: none; }}
  .beam-node-pill {{ padding: 6px 8px; flex: 1 1 110px; }}
  .beam-pane-hdr {{ flex-direction: column; align-items: stretch; gap: 7px; }}
  .beam-pane-title-wrap {{ min-width: 0; width: 100%; }}
  .beam-pane-tools {{ width: 100%; justify-content: flex-end; }}
  .beam-pane-tools .beam-up-btn {{ margin-right: auto; }}
}}
.beam-st-badge {{
  font-size: 10px; font-weight: 800; letter-spacing: 0.02em; padding: 2px 7px;
  border-radius: 999px; white-space: nowrap; border: 1px solid transparent;
}}
.beam-st-badge.online {{ background: rgba(16,185,129,0.16); border-color: rgba(16,185,129,0.38); color: #6ee7b7; }}
.beam-st-badge.offline {{ background: rgba(244,63,94,0.14); border-color: rgba(244,63,94,0.34); color: #fda4af; }}
.beam-st-badge.lock {{ background: rgba(245,158,11,0.16); border-color: rgba(245,158,11,0.38); color: #fcd34d; }}
.beam-st-badge.loading {{ background: rgba(56,189,248,0.14); border-color: rgba(56,189,248,0.34); color: #7dd3fc; }}
.beam-tgt-tag {{
  font-size: 10px; font-weight: 800; padding: 2px 7px; border-radius: 999px; white-space: nowrap;
  background: rgba(56,189,248,0.16); border: 1px solid rgba(56,189,248,0.38); color: #bae6fd;
  display: none;
}}
.beam-pane.pane-b .beam-tgt-tag {{
  background: rgba(16,185,129,0.16); border-color: rgba(16,185,129,0.40); color: #a7f3d0;
}}
.beam-pane.is-target .beam-tgt-tag {{ display: inline-flex; align-items: center; gap: 4px; }}
.beam-up-btn {{
  display: inline-flex; align-items: center; gap: 4px; padding: 4px 10px; border-radius: 9px;
  border: 1px solid rgba(56,189,248,0.40); background: rgba(14,165,233,0.18); color: #e0f2fe;
  font-size: 11px; font-weight: 800; cursor: pointer; white-space: nowrap;
  transition: transform .12s, background .16s, border-color .16s;
}}
.beam-pane.pane-b .beam-up-btn {{
  border-color: rgba(16,185,129,0.42); background: rgba(16,185,129,0.18); color: #d1fae5;
}}
.beam-up-btn:hover {{ transform: translateY(-1px); filter: brightness(1.14); }}
.beam-up-btn:active {{ transform: scale(0.96); }}
.beam-pane-dropmask {{
  position: absolute; inset: 0; z-index: 6; display: none; pointer-events: none;
  flex-direction: column; align-items: center; justify-content: center; gap: 6px;
  background: rgba(6, 14, 26, 0.84); backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
  border: 2px dashed #34d399; border-radius: 16px; color: #ecfdf5;
  text-align: center; padding: 16px; font-size: 13px; font-weight: 800;
}}
.beam-pane.drag-over .beam-pane-dropmask {{ display: flex; }}
.beam-roots {{
  display: flex; gap: 5px; overflow-x: auto; scrollbar-width: none; padding-bottom: 2px;
}}
.beam-roots:empty {{ display: none; }}
.beam-roots::-webkit-scrollbar {{ display: none; }}
.beam-root-chip {{
  background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.10);
  color: #cbd5e1; border-radius: 999px; padding: 4px 10px; font-size: 11px; font-weight: 700;
  white-space: nowrap; flex-shrink: 0; cursor: pointer; transition: all .14s;
}}
.beam-root-chip:hover, .beam-root-chip.on {{
  background: rgba(56,189,248,0.20); border-color: rgba(56,189,248,0.5); color: #e0f2fe;
}}
.beam-pane.pane-b .beam-root-chip:hover, .beam-pane.pane-b .beam-root-chip.on {{
  background: rgba(16,185,129,0.20); border-color: rgba(16,185,129,0.5); color: #d1fae5;
}}
.beam-path-row {{
  display: flex; align-items: center; gap: 6px;
}}
.beam-path-inp {{
  flex: 1; min-width: 0; background: rgba(6,10,18,0.88); color: #cbd5e1;
  border: 1px solid rgba(255,255,255,0.10); border-radius: 10px; padding: 6px 9px;
  font-size: 11.5px; font-family: ui-monospace, Consolas, monospace; outline: none;
  transition: border-color .16s;
}}
.beam-path-inp:focus {{ border-color: #22d3ee; color: #f8fafc; }}
.beam-list {{
  display: flex; flex-direction: column; gap: 4px; min-height: 150px; max-height: 360px;
  overflow-y: auto; padding-right: 2px;
}}
.beam-empty-state {{
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px;
  text-align: center; padding: 24px 14px; border-radius: 12px;
  background: rgba(255,255,255,0.025); border: 1px dashed rgba(255,255,255,0.10);
  color: var(--muted); font-size: 12px;
}}
.beam-empty-state.offline {{
  background: rgba(244,63,94,0.06); border-color: rgba(244,63,94,0.24);
}}
.beam-empty-title {{ font-size: 13px; font-weight: 800; color: #f1f5f9; }}
.beam-empty-state.offline .beam-empty-title {{ color: #fecdd3; }}
.beam-empty-sub {{ font-size: 11.5px; color: var(--muted); max-width: 340px; line-height: 1.45; }}
.beam-empty-acts {{ display: flex; align-items: center; justify-content: center; gap: 7px; flex-wrap: wrap; margin-top: 2px; }}
.beam-row {{
  display: flex; align-items: center; gap: 9px; padding: 7px 10px;
  border-radius: 11px; background: rgba(255,255,255,0.03);
  border: 1px solid rgba(255,255,255,0.055); font-size: 12px;
  transition: background .12s, border-color .12s, transform .12s;
}}
.beam-row:hover {{ background: rgba(56,189,248,0.09); border-color: rgba(56,189,248,0.24); }}
.beam-row.is-dir {{ cursor: pointer; }}
.beam-ico {{ font-size: 15px; flex-shrink: 0; width: 20px; text-align: center; }}
.beam-meta {{ flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }}
.beam-name {{ font-weight: 700; color: #f1f5f9; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.beam-sub {{ font-size: 10.5px; color: var(--muted); font-variant-numeric: tabular-nums; }}
.beam-acts {{ display: flex; align-items: center; gap: 5px; flex-shrink: 0; }}
.beam-job-card {{
  background: rgba(10,16,28,0.86); border: 1px solid rgba(56,189,248,0.24);
  border-radius: 12px; padding: 9px 11px; display: flex; flex-direction: column; gap: 6px;
}}
.beam-job-card.done {{ border-color: rgba(16,185,129,0.40); }}
.beam-job-card.err {{ border-color: rgba(244,63,94,0.44); background: rgba(34,12,20,0.48); }}
.beam-prog-track {{
  width: 100%; height: 5px; border-radius: 999px; background: rgba(255,255,255,0.09); overflow: hidden;
}}
.beam-prog-fill {{
  height: 100%; border-radius: 999px; width: 0%;
  background: linear-gradient(90deg, #0ea5e9, #22d3ee, #34d399);
  transition: width .16s linear;
}}
.beam-job-card.err .beam-prog-fill {{ background: linear-gradient(90deg, #f43f5e, #fb7185); }}
.beam-job-foot {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
}}
.tv-pad-hint {{
  font-size: 11px; color: var(--muted); text-align: center;
}}
.win-list {{ display: flex; flex-direction: column; gap: 8px; max-height: 48dvh; overflow-y: auto; }}
.win-item {{
  background: rgba(20, 28, 46, 0.72); border: 1px solid var(--line); border-radius: 14px; padding: 11px;
  display: flex; flex-direction: column; gap: 8px;
  transition: transform .18s var(--ease), border-color .18s;
}}
.win-item:hover {{ transform: translateY(-1px); border-color: rgba(56,189,248,0.34); }}
.win-top {{ display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }}
.win-name {{ font-size: 13px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.win-meta {{ font-size: 11px; color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; }}
.win-acts {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.peek-box {{ position: relative; border-radius: 12px; overflow: hidden; border: 1px solid rgba(34,211,238,0.35); background: #000; }}
.peek-img {{ width: 100%; height: auto; display: block; cursor: crosshair; }}
.chip-wrap {{ display: flex; flex-wrap: wrap; gap: 6px; max-height: 220px; overflow-y: auto; }}
.chip {{
  background: rgba(34,211,238,0.12); border: 1px solid rgba(34,211,238,0.3); color: #cffafe;
  border-radius: 999px; padding: 6px 11px; font-size: 12px; font-weight: 600; cursor: pointer;
  transition: transform .14s var(--ease), background .16s;
}}
.chip:hover {{ background: rgba(34,211,238,0.22); transform: translateY(-1px); }}
.ta {{
  width: 100%; min-height: 82px; resize: vertical; background: rgba(7, 11, 20, 0.88); color: var(--txt);
  border: 1px solid var(--line); border-radius: 12px; padding: 10px 11px; font-size: 14px;
  font-family: inherit; outline: none; transition: border-color .18s;
}}
.ta:focus, .inp-line:focus {{ border-color: rgba(34,211,238,0.52); }}
.inp-line {{
  flex: 1; min-width: 0; background: rgba(7, 11, 20, 0.88); color: var(--txt); border: 1px solid var(--line);
  border-radius: 10px; padding: 8px 10px; font-size: 13px; outline: none; transition: border-color .18s;
}}
.out-pre {{
  margin: 0; background: rgba(5, 8, 15, 0.92); border: 1px solid var(--line); border-radius: 12px;
  padding: 11px; font-size: 11.5px; line-height: 1.5; color: #cbd5e1;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  white-space: pre-wrap; word-break: break-word; max-height: 36dvh; overflow-y: auto;
}}
.file-item {{
  display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 10px;
  border-radius: 11px; background: rgba(20, 28, 46, 0.65); border: 1px solid var(--line); font-size: 12px;
  transition: border-color .16s;
}}
.file-item:hover {{ border-color: var(--line-hi); }}
.toast {{
  background: rgba(13, 19, 32, 0.88); border: 1px solid var(--line); border-radius: 13px;
  padding: 8px 12px; font-size: 11.5px; color: var(--muted);
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  transition: border-color .22s, color .22s;
}}
.toast.ok {{ border-color: rgba(16,185,129,0.45); color: #a7f3d0; }}
.toast.err {{ border-color: rgba(239,68,68,0.45); color: #fecaca; }}
.toast.busy {{ border-color: rgba(245,158,11,0.45); color: #fde68a; }}
.pwa-tip {{ text-align: center; font-size: 11px; color: var(--muted); }}
/* Floating Translucent Apple-Style Dock on Mobile */
.tabbar {{
  position: fixed; left: 10px; right: 10px; bottom: calc(env(safe-area-inset-bottom, 4px) + 8px);
  background: rgba(10, 14, 24, 0.86); backdrop-filter: blur(22px); -webkit-backdrop-filter: blur(22px);
  border: 1px solid rgba(255,255,255,0.12); border-radius: 22px;
  box-shadow: 0 12px 32px rgba(0,0,0,0.56), inset 0 1px 0 rgba(255,255,255,0.08);
  padding: 5px 6px;
  display: grid; grid-template-columns: repeat(5, 1fr); gap: 4px;
  max-width: 520px; margin: 0 auto; z-index: 40;
}}
.tbtn {{
  background: transparent; border: 1px solid transparent; color: var(--muted); border-radius: 15px;
  padding: 6px 2px; font-size: 10.5px; font-weight: 700; cursor: pointer;
  display: flex; flex-direction: column; align-items: center; gap: 2px;
  transition: color .18s var(--ease), background .18s var(--ease), transform .18s var(--ease), border-color .18s;
}}
.tbtn:hover {{ color: #e2e8f0; background: rgba(255,255,255,0.05); }}
.tbtn.active {{
  color: #34d399;
  background: linear-gradient(135deg, rgba(16,185,129,0.2), rgba(34,211,238,0.12));
  border-color: rgba(16,185,129,0.34);
  box-shadow: 0 4px 14px rgba(16,185,129,0.16);
}}
.tbtn svg {{ width: 18px; height: 18px; transition: transform .2s var(--ease); }}
.tbtn.active svg {{ transform: scale(1.08); }}
.pane {{ display: none; flex-direction: column; gap: 11px; }}
.pane.active {{ display: flex; animation: paneIn .24s var(--ease); }}
@keyframes paneIn {{
  from {{ opacity: 0; transform: translate3d(0, 7px, 0); }}
  to {{ opacity: 1; transform: translate3d(0, 0, 0); }}
}}
.hidden {{ display: none !important; }}
@media (max-width: 520px) {{
  .tv-inline-bar {{
    gap: 4px; padding: 5px 6px; justify-content: space-between; overflow-x: hidden;
  }}
  .tv-inline-bar > div {{ gap: 4px !important; }}
  .tv-inline-bar .mini-btn, .tv-inline-bar .peer-sel {{
    height: 30px; padding: 0 7px; font-size: 11px;
  }}
  .tv-inline-bar #btnCodeLossless,
  .tv-inline-bar #liveInputMode,
  .tv-inline-bar #liveQuality,
  .tv-inline-bar #btnClipQuick,
  .tv-inline-bar #btnLiveBeam,
  .tv-inline-bar #btnFitApp,
  .tv-inline-bar #btnLiveAudio,
  .tv-inline-bar #btnLivePip,
  .tv-inline-bar #btnLiveViewOnly,
  .tv-inline-bar #btnLiveStreamMode,
  .tv-inline-bar #btnInlineGear {{ display: none !important; }}
  .tv-float-bar {{ gap: 3px; padding: 3px 5px; max-width: calc(100% - 8px); }}
  .tv-pill-btn {{ padding: 3px 6px; font-size: 10.5px; }}
  .tv-pill-stat {{ font-size: 10px; padding: 2px 5px; max-width: 118px; overflow: hidden; text-overflow: ellipsis; }}
  #tvFloatBar #btnFloatRetina,
  #tvFloatBar #btnFloatCapsule,
  #tvFloatBar #btnFloatAudio,
  #tvFloatBar #btnFloatPip,
  #tvFloatBar #btnFloatCam,
  #tvFloatBar #btnFloatKeys {{ display: none; }}
  #tvMouseCapsule #btnCapScrUp,
  #tvMouseCapsule #btnCapScrDn {{ display: none; }}
  .tv-mouse-capsule {{ padding: 3px 4px; gap: 2px; }}
  .tv-cap-btn {{ min-width: 38px; height: 34px; padding: 0 6px; font-size: 11.5px; }}
  .tv-cap-btn.scr-step {{ min-width: 31px; padding: 0 5px; }}
  .tv-cap-wheel {{ width: 36px; height: 34px; }}
}}
@media (max-width: 400px) {{
  .hub-link span {{ display: none; }}
  .hub-link {{ padding: 6px 8px; }}
}}
/* Desktop Studio Adaptive Layout (>= 900px) */
@media (min-width: 900px) {{
  body.tab-live:not(.touch-ui) #btnFitApp,
  body.tab-live:not(.touch-ui) #liveInputMode,
  body.tab-live:not(.touch-ui) #tvContextBar,
  body.tab-live:not(.touch-ui) #btnLivePip,
  body.tab-live:not(.touch-ui) #btnLiveViewOnly {{ display: none; }}
  body.tab-live:not(.live-full):not(.touch-ui) #tvFloatBar {{ display: none !important; }}
  .wrap {{
    max-width: 1320px; padding: 14px 24px 22px; gap: 12px;
  }}
  .topbar-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    background: rgba(12, 18, 30, 0.8);
    border: 1px solid rgba(255, 255, 255, 0.095); border-radius: 20px;
    padding: 8px 12px 8px 16px;
    backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
    box-shadow: 0 10px 30px rgba(0,0,0,0.34), inset 0 1px 0 rgba(255,255,255,0.08);
  }}
  .hdr {{
    display: contents; background: none; border: none; padding: 0; box-shadow: none; backdrop-filter: none;
  }}
  .brand {{ order: 1; flex: 0 1 250px; }}
  .tabbar {{
    order: 2; position: static; left: auto; right: auto; bottom: auto; margin: 0; max-width: none;
    background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.075);
    border-radius: 14px; padding: 3px; box-shadow: none; backdrop-filter: none;
    display: inline-flex; align-items: center; gap: 3px; width: auto; flex-shrink: 0;
  }}
  .tbtn {{
    flex-direction: row; gap: 6px; padding: 7px 12px; font-size: 12px; border-radius: 11px; white-space: nowrap;
  }}
  .tbtn svg {{ width: 15px; height: 15px; }}
  .hdr-acts {{ order: 3; gap: 8px; }}
  .telemetry {{ gap: 12px; }}
  .pill {{ padding: 11px 14px; border-radius: 16px; display: flex; align-items: center; justify-content: space-between; text-align: left; }}
  .pill-k {{ font-size: 10.5px; }}
  .pill-v {{ font-size: 15px; margin-top: 0; }}
  .power-grid {{
    display: grid; grid-template-columns: 1.12fr 1fr; gap: 16px; align-items: stretch;
  }}
  .power-col-main {{
    display: flex; flex-direction: column; gap: 14px; order: 1;
  }}
  .power-col-tiles {{
    order: 2; gap: 14px;
  }}
  .hero-live {{
    flex: 1; min-height: 178px; padding: 22px 24px; border-radius: 22px;
  }}
  .hero-title {{ font-size: 20px; }}
  .hero-sub {{ font-size: 12.5px; }}
  .hero-cta {{ padding: 11px 18px; font-size: 13px; border-radius: 14px; }}
  .btn {{ min-height: 138px; padding: 18px; border-radius: 22px; }}
  .btn-lbl {{ font-size: 17px; }}
  .pwa-tip {{ display: none; }}
  .beam-dual-grid {{ grid-template-columns: 1fr 1fr; }}
  body:not(.live-full) .tv-stage {{
    height: calc(100dvh - 152px); min-height: 460px; border-radius: 18px;
  }}
  body.tab-live {{ overflow: hidden; }}
  body.tab-live .wrap {{
    max-width: 100%; width: 100%; height: 100dvh; box-sizing: border-box;
    padding: 6px 8px 6px; gap: 5px; overflow: hidden;
  }}
  body.tab-live .topbar-row {{
    padding: 4px 10px 4px 12px; border-radius: 13px; gap: 8px; flex-shrink: 0;
  }}
  body.tab-live .tbtn {{ padding: 5px 10px; font-size: 11.5px; }}
  body.tab-live .tv-inline-bar {{
    padding: 4px 8px; border-radius: 11px; gap: 5px; flex-shrink: 0;
  }}
  body.tab-live .tv-inline-bar .mini-btn, body.tab-live .tv-inline-bar .peer-sel {{
    height: 28px; padding: 0 8px; font-size: 11.5px; white-space: nowrap;
  }}
  body.tab-live #tvContextBar {{
    padding: 3px 8px; border-radius: 10px; flex-shrink: 0;
  }}
  body.tab-live #pane-live.active {{
    flex: 1 1 auto; min-height: 0; gap: 5px; overflow: hidden;
  }}
  body.tab-live:not(.live-full) .tv-stage {{
    flex: 1 1 auto; min-height: 0; height: auto; border-radius: 12px;
  }}
  body.tab-live #tvHint {{ display: none; }}
  body.tab-live #toast {{
    left: 24px; bottom: 18px; transform: translateY(10px); width: auto; max-width: 400px;
  }}
  body.tab-live #toast.toast-pop {{ transform: translateY(0); }}
  .win-list {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; max-height: 58dvh;
  }}
  #pane-drop.active {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 14px; align-items: stretch;
  }}
  #beamDualGrid {{ grid-column: 1 / -1; order: 3; }}
  #beamQueueCard {{ order: 4; }}
  #pane-drop > .card:last-child {{ order: 5; }}
  .out-pre {{ max-height: 44dvh; font-size: 12px; }}
}}
@media (min-width: 1120px) {{
  .peer-pills {{ display: flex; }}
  #peerSelect {{ display: none; }}
}}
/* Keep the video surface off the animated page background in the desktop
   Lab. Blur and pane transitions can block Chrome's first few video draws.
   A flat outline preserves the keyboard focus cue without an inset shadow. */
body.video-lab-desktop.tab-live::before,
body.video-lab-desktop.tab-live::after {{
  display: none;
}}
body.video-lab-desktop.tab-live #pane-live.active {{
  animation: none;
}}
body.video-lab-desktop.tab-live .topbar-row,
body.video-lab-desktop.tab-live #toast,
body.video-lab-desktop.tab-live .tv-inline-bar {{
  -webkit-backdrop-filter: none;
  backdrop-filter: none;
  box-shadow: none;
}}
body.video-lab-desktop.tab-live .topbar-row *,
body.video-lab-desktop.tab-live .tv-inline-bar *,
body.video-lab-desktop.tab-live #toast {{
  transition: none;
  box-shadow: none;
}}
body.video-lab-desktop.tab-live .tv-stage {{
  box-shadow: none;
}}
body.video-lab-desktop.tab-live .tv-stage.kb-armed {{
  outline: 2px solid rgba(34,211,238,0.54);
  outline-offset: -2px;
}}
{TOUCH_LAYOUT_CSS}
@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0.01ms !important; }}
  /* The first frame must use the same transform as touch hit testing. */
  #tvZoomLayer {{ transition: none !important; }}
}}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar-row">
    <header class="hdr">
      <div class="brand">
        <div class="dot-wrap"><span id="statusDot" class="dot"></span></div>
        <div style="min-width:0;">
          <div class="title" id="peerTitle">DaoChienThang</div>
          <div class="sub" id="statusText">Đang kiểm tra trạng thái...</div>
        </div>
      </div>
      <div class="hdr-acts">
        <div id="peerPills" class="peer-pills" role="group" aria-label="Chọn nhanh máy"></div>
        <select id="peerSelect" class="peer-sel" aria-label="Chọn máy"></select>
        <a id="btnBackHub" class="hub-link" href="/" title="Mở CHIMERA Tổng">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
          <span>CHIMERA</span>
        </a>
      </div>
    </header>

    <nav class="tabbar" aria-label="Điều hướng chính">
      <button class="tbtn active" data-tab="power" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg>
        <span>Nguồn</span>
      </button>
      <button class="tbtn" data-tab="live" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
        <span>Màn hình</span>
      </button>
      <button class="tbtn" data-tab="win" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><line x1="3" y1="9" x2="21" y2="9"/></svg>
        <span>Cửa sổ</span>
      </button>
      <button class="tbtn" data-tab="drop" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><path d="M9 14l3-3 3 3"/><path d="M12 11v6"/></svg>
        <span>File</span>
      </button>
      <button class="tbtn" data-tab="cmd" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
        <span>Lệnh</span>
      </button>
    </nav>
  </div>

  <section class="telemetry">
    <div class="pill"><div class="pill-k">Trạng thái</div><div class="pill-v" id="tState">--</div></div>
    <div class="pill"><div class="pill-k">SSH / RDP</div><div class="pill-v" id="tSess">--</div></div>
    <div class="pill"><div class="pill-k">Proxy Hub</div><div class="pill-v" id="tProxy">--</div></div>
  </section>

  <div id="toast" class="toast">
    <span id="toastMsg">Sẵn sàng điều khiển qua {hub_name}</span>
    <span id="toastTime"></span>
  </div>

  <!-- TAB 1: NGUỒN (POWER & LIVE 3-NODE FLEET COMMAND) -->
  <section id="pane-power" class="pane active">
    <div id="fleetGrid" class="fleet-grid" aria-label="Trạng thái nhanh toàn cụm máy"></div>
    <div class="power-grid">
      <div class="power-col-main">
        <button id="btnOpenLiveHero" class="hero-live" type="button">
          <span class="hero-live-l">
            <span class="hero-badge"><i class="live-pulse-dot"></i>LIVE · CHẤT LƯỢNG TỰ ĐỘNG</span>
            <span class="hero-title" id="heroTitle">Điều khiển màn hình trực tiếp</span>
            <span class="hero-sub">Chạm, cuộn và nhập tiếng Việt · Âm thanh · Truyền tệp</span>
          </span>
          <span class="hero-cta">Mở Live →</span>
        </button>
        <div class="card rdp-card">
          <div class="row">
            <span style="font-size:12px;color:var(--muted);">RDP: <b id="rdpAddr" style="color:var(--txt);">100.116.112.22:33890</b></span>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button id="btnDlRdp" class="mini-btn pri" type="button" title="Tải file .rdp mở ngay Windows Remote Desktop">⬇ .RDP</button>
              <button id="btnCopyRdp" class="mini-btn" type="button">Copy</button>
              <button id="btnAutoSleep" class="mini-btn" type="button">Auto-S3: --</button>
              <button id="btnRefresh" class="mini-btn" type="button">↻</button>
            </div>
          </div>
        </div>
        <div class="card awake-card">
          <div class="awake-row">
            <span style="font-size:12px;font-weight:700;color:#e2e8f0;">☕ Giữ thức (Awake) <span id="awakeStateLbl" style="font-weight:500;color:var(--muted);margin-left:4px;">Tắt</span></span>
            <div style="display:flex;gap:5px;flex-wrap:wrap;">
              <button class="mini-btn awake-btn" data-mins="0" type="button">Tắt</button>
              <button class="mini-btn awake-btn" data-mins="120" type="button">2h</button>
              <button class="mini-btn awake-btn" data-mins="240" type="button">4h</button>
              <button class="mini-btn awake-btn" data-mins="-1" type="button">Luôn thức</button>
              <button id="btnAwakeDark" class="mini-btn" type="button" title="Giữ máy thức 4h đồng thời tắt đèn màn hình">🌙 4h+Tắt màn</button>
            </div>
          </div>
        </div>
        <div id="pwaTip" class="pwa-tip">Mở nhanh bằng cách thêm Chimera vào màn hình chính.</div>
      </div>
      <main class="grid power-col-tiles">
        <button id="btnMonOff" class="btn btn-mon" type="button" title="Tắt đen đèn màn hình để riêng tư/tiết kiệm điện — KHÔNG khóa Windows, vẫn xem Live 120 FPS bình thường">
          <div class="btn-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><line x1="1" y1="1" x2="23" y2="23"/></svg></div>
          <div><div class="btn-lbl" style="font-size:14.5px;">Tắt đèn màn hình (Riêng tư)</div><div class="btn-desc">Tắt màn vật lý · không khóa phiên · vẫn mở Live 120 FPS bình thường</div></div>
        </button>
        <button id="btnWake" class="btn btn-wake" type="button">
          <div class="btn-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg></div>
          <div><div class="btn-lbl" id="wakeLbl">Bật máy</div><div class="btn-desc" id="wakeDesc">Bắn WoL · tự chờ dậy</div></div>
        </button>
        <button id="btnSleep" class="btn btn-sleep" type="button">
          <div class="btn-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg></div>
          <div><div class="btn-lbl" id="sleepLbl">Ngủ S3</div><div class="btn-desc" id="sleepDesc">Chạm 2 lần để ngủ</div></div>
        </button>
        <button id="btnLock" class="btn btn-lock" type="button">
          <div class="btn-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg></div>
          <div><div class="btn-lbl" id="lockLbl">Khóa màn</div><div class="btn-desc" id="lockDesc">Chạm 2 lần · mở bằng SYSTEM/RDP</div></div>
        </button>
        <button id="btnRdp" class="btn btn-rdp" type="button">
          <div class="btn-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg></div>
          <div><div class="btn-lbl">Mở RDP</div><div class="btn-desc" id="rdpDesc">Mở khóa / Desktop chuẩn</div></div>
        </button>
      </main>
    </div>
  </section>

  <!-- TAB 2: MÀN HÌNH TRỰC TIẾP (TEAMVIEWER PRO LIVE MODE) -->
  <section id="pane-live" class="pane">
    <div class="row tv-inline-bar" style="gap:5px;">
      <div style="display:flex;gap:5px;flex-wrap:wrap;">
        <button id="btnLiveToggle" class="mini-btn on" type="button">⏸ Live</button>
        <select id="liveMonitor" class="peer-sel" style="padding:5px 7px;font-size:11.5px;">
          <option value="1">Màn 1</option>
          <option value="2">Màn 2</option>
          <option value="0">Cả 2 màn</option>
        </select>
        <button id="btnAutoPilot" class="mini-btn on autopilot-pill" type="button" title="Thông minh 1 chạm: tự chọn luồng Silicon/4:4:4 nét và tối ưu nhất · Bấm để chuyển 4G tiết kiệm">✨ Siêu nét · Auto</button>
        <button id="btnCodeLossless" class="mini-btn" type="button" title="Gửi vùng chữ bằng PNG ở độ phân giải gốc. Dùng JPEG khi cuộn nhanh rồi vẽ lại bằng PNG.">💎 Code 1:1</button>
        <select id="liveInputMode" class="peer-sel" style="padding:5px 7px;font-size:11.5px;">
          <option value="trackpad">Trackpad</option>
          <option value="touch">Chạm thẳng</option>
        </select>
        <select id="liveQuality" class="peer-sel" style="padding:5px 7px;font-size:11.5px;">
          <option value="1920:120:16000">🚀 120 FPS Siêu Nét (16M)</option>
          <option value="1280:120:8000">⚡ 120 FPS Nhanh (8M)</option>
          <option value="1920:60:12000" selected>60 FPS Siêu Nét (12M)</option>
          <option value="1920:60:18000">60 FPS Cực Nét (18M)</option>
          <option value="1920:60:5500">60 FPS Tiết Kiệm (5.5M)</option>
          <option value="1280:60:3200">4G 60 FPS (3.2M)</option>
          <option value="2560:30:10000">2K / 2 Màn (10M)</option>
        </select>
      </div>
      <div style="display:flex;gap:5px;align-items:center;">
        <button id="btnClipQuick" class="mini-btn on" type="button" title="Đồng bộ Clipboard 2 chiều (chữ &amp; ảnh) giữa 2 máy">📋 Sync</button>
        <button id="btnLiveBeam" class="mini-btn" type="button" title="Mở trình chuyển file giữa các máy (hoặc kéo thả file thẳng vào màn hình)">📁 File</button>
        <button id="btnFitApp" class="mini-btn" type="button" title="Co cửa sổ app đang mở vừa khít màn điện thoại">📱 Khớp ĐT</button>
        <button id="btnLiveAudio" class="mini-btn" type="button" title="Bật/tắt âm thanh hệ thống trực tiếp (Opus 10ms)">🔇</button>
        <button id="btnLivePip" class="mini-btn" type="button" title="Thu nhỏ màn hình thành cửa sổ nổi PiP (iOS 18+ / PC)">🪟 PiP</button>
        <button id="btnLiveViewOnly" class="mini-btn" type="button" title="Chế độ Chỉ xem — khóa chuột & bàn phím để không bấm nhầm">👁</button>
        <button id="btnLiveStreamMode" class="mini-btn on" type="button">WebRTC P2P</button>
        <button id="btnSpotlight" class="mini-btn pri" type="button" title="Bảng lệnh nhanh 1 chạm CHIMERA Spotlight (Ctrl+Alt+Space)">⚡ Lệnh</button>
        <button id="btnInlineGear" class="mini-btn" type="button" title="Cài đặt nâng cao">⚙</button>
        <button id="btnLiveFull" class="mini-btn pri" type="button" title="Toàn màn hình thật (Ctrl+Alt+F)">⛶ Full</button>
      </div>
    </div>

    <!-- Context-Aware Smart Bar (auto-adapts 5 instant 1-tap actions to active Windows/Linux app!) -->
    <div id="tvContextBar" class="tv-ctx-bar">
      <span id="tvCtxApp" class="tv-ctx-tag">Desktop</span>
      <div id="tvCtxBtns" style="display:flex;gap:5px;flex-wrap:nowrap;"></div>
      <button id="btnClipCopyChip" class="tv-ctx-btn pri hidden" type="button" style="flex-shrink:0;" title="Chạm để chép nội dung mới nhận từ máy xa vào clipboard trình duyệt">📋 Chép mới</button>
      <button id="btnClipSyncToggle" class="tv-ctx-btn on" type="button" style="margin-left:auto;flex-shrink:0;" title="Tự động đồng bộ Clipboard 2 chiều (chữ &amp; ảnh PNG) giữa 2 máy">📋 Sync: BẬT</button>
    </div>

    <div id="tvStage" class="tv-stage" tabindex="0">
      <svg width="0" height="0" style="position:absolute;pointer-events:none;" aria-hidden="true">
        <defs>
          <filter id="chimeraCrispFilter" color-interpolation-filters="sRGB">
            <feConvolveMatrix order="3" kernelMatrix="0 -0.16 0 -0.16 1.64 -0.16 0 -0.16 0" preserveAlpha="true"/>
          </filter>
        </defs>
      </svg>
      <textarea id="tvImeProxy" class="tv-ime-proxy" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" aria-label="Gõ trực tiếp máy xa"></textarea>
      <div id="tvImeBadge" class="tv-ime-badge hidden"></div>
      <div id="tvZoomLayer" class="tv-zoom-layer">
        <video id="tvVideo" class="tv-canvas crisp-video hidden" autoplay playsinline muted></video>
        <canvas id="tvCanvas" class="tv-canvas" width="1920" height="1080"></canvas>
        <canvas id="tvGlCanvas" class="tv-canvas hidden" width="1920" height="1080"></canvas>
        <img id="tvImg" class="tv-img hidden" alt="Live remote desktop">
      </div>
      <!-- Screen-space Native-DPR Lossless PNG Crystal 1x & Retina Zoom Canvas -->
      <canvas id="tvSharpCanvas" class="tv-sharp-canvas hidden" width="1" height="1"></canvas>
      <!-- View-Only Safety Indicator Pill -->
      <div id="tvViewOnlyPill" class="tv-viewonly-pill hidden">👁 CHỈ XEM · ĐÃ KHÓA CHUỘT/PHÍM</div>
      <!-- Magnetic UIA Smart Snap Highlight Box -->
      <div id="tvSnapBox" class="tv-snap-box hidden"><span id="tvSnapLbl" class="tv-snap-lbl"></span></div>
      <!-- Precision 3x HD Touch Magnifier Loupe -->
      <div id="tvLoupe" class="tv-loupe hidden"><canvas id="tvLoupeCanvas" width="160" height="160"></canvas></div>
      <!-- TeamViewer-Style Fullscreen Top Edge Pull Handle -->
      <button id="tvEdgeNotch" class="tv-edge-notch" type="button" title="Đưa thanh điều khiển xuống"><span></span></button>

      <!-- 0ms 4-State Precision OS-Mirrored Cursor (Arrow / Clickable Hand / Text I-Beam / Drag) -->
      <div id="tvCursor" class="tv-cursor" aria-hidden="true">
        <div class="cur-halo"></div>
        <div class="cur-tip-dot"></div>
        <svg class="cur-svg cur-svg-arrow" viewBox="0 0 24 24" width="24" height="24">
          <path d="M1 1 L1 18.8 L6.2 14.3 L9.9 21.8 L13.1 20.2 L9.4 12.7 L16.2 12.7 Z" fill="#ffffff" stroke="#020617" stroke-width="1.85" stroke-linejoin="round"/>
        </svg>
        <svg class="cur-svg cur-svg-hand" viewBox="0 0 24 24" width="24" height="24">
          <path d="M8 2.5 C8 1.4 9.7 1.4 9.7 2.5 L9.7 10.2 L10.9 10.2 L10.9 7.8 C10.9 6.8 12.6 6.8 12.6 7.8 L12.6 10.4 L13.8 10.4 L13.8 8.4 C13.8 7.4 15.5 7.4 15.5 8.4 L15.5 10.8 L16.6 10.8 C16.6 9.9 18.2 9.9 18.2 10.9 L18.2 15.6 C18.2 19.2 15.5 21.5 11.8 21.5 C8.5 21.5 6.8 19.4 5.2 16.4 L3.5 13.6 C2.9 12.6 4.1 11.4 5.1 12.2 L7.8 14.2 L8 2.5 Z" fill="#67e8f9" stroke="#020617" stroke-width="1.65" stroke-linejoin="round"/>
        </svg>
        <svg class="cur-svg cur-svg-ibeam" viewBox="0 0 22 22" width="22" height="22">
          <path d="M7 2.5 H15 M11 2.5 V19.5 M7 19.5 H15" fill="none" stroke="#020617" stroke-width="4.2" stroke-linecap="round"/>
          <path d="M7 2.5 H15 M11 2.5 V19.5 M7 19.5 H15" fill="none" stroke="#7dd3fc" stroke-width="2.1" stroke-linecap="round"/>
        </svg>
        <svg class="cur-svg cur-svg-grab" viewBox="0 0 24 24" width="22" height="22">
          <circle cx="12" cy="12" r="8.5" fill="rgba(16,185,129,0.28)" stroke="#34d399" stroke-width="2.1"/>
          <path d="M12 6.5 V17.5 M6.5 12 H17.5" stroke="#ecfdf5" stroke-width="2" stroke-linecap="round"/>
        </svg>
      </div>
      <!-- Animated Long-Press Radial Right-Click Indicator -->
      <svg id="tvLongRing" class="tv-long-ring" viewBox="0 0 52 52" aria-hidden="true">
        <circle cx="26" cy="26" r="21"></circle>
      </svg>

      <!-- Compact Floating Top Pill (always available in Fullscreen, zero wasted space) -->
      <div id="tvFloatBar" class="tv-float-bar">
        <span id="tvFloatStat" class="tv-pill-stat">Đang kết nối...</span>
        <button id="btnFloatMon" class="tv-pill-btn" type="button">Màn 1</button>
        <button id="btnFloatMode" class="tv-pill-btn" type="button">🖱 Trackpad</button>
        <button id="btnFloatCapsule" class="tv-pill-btn" type="button" title="Hiện/ẩn thanh Chuột &amp; Cuộn trang kiểu TeamViewer">🎛</button>
        <button id="btnFloatZoom" class="tv-pill-btn" type="button">1×</button>
        <button id="btnFloatRetina" class="tv-pill-btn on hidden" type="button" title="Làm nét 4:4:4 khi phóng to">✨ 4:4:4</button>
        <button id="btnFloatAudio" class="tv-pill-btn" type="button" title="Âm thanh trực tiếp (Opus 10ms)">🔇</button>
        <button id="btnFloatPip" class="tv-pill-btn" type="button" title="Cửa sổ nổi PiP (iPhone iOS 18+ / PC)">🪟</button>
        <button id="btnFloatKeys" class="tv-pill-btn" type="button">⌨</button>
        <button id="btnFloatCam" class="tv-pill-btn" type="button" title="Chụp/chọn ảnh dán vào ô chat">📷</button>
        <button id="btnFloatGear" class="tv-pill-btn" type="button">⚙</button>
        <button id="btnFloatPin" class="tv-pill-btn hidden" type="button" title="Ghim / Tự ẩn thanh khi Fullscreen">📌</button>
        <button id="btnFloatFull" class="tv-pill-btn pri" type="button" title="Toàn màn hình thật (Ctrl+Alt+F)">⛶</button>
        <button id="btnFloatCollapse" class="tv-pill-btn" type="button" title="Thu gọn thanh">▴</button>
      </div>

      <!-- Floating Compact Settings Popover (1-Tap Autopilot First, Manual Pickers Tucked in Advanced) -->
      <div id="tvPopover" class="tv-popover hidden">
        <div class="tv-pop-row">
          <span>Máy điều khiển</span>
          <select id="tvPopPeer" class="peer-sel" style="padding:4px 7px;font-size:11.5px;"></select>
        </div>
        <div class="tv-pop-row hidden" id="tvTouchProfile">
          <span>Cảm ứng nâng cao</span>
          <button id="btnTouchProfile" class="mini-btn" type="button" disabled>Bật</button>
        </div>
        <div class="tv-pop-row hidden" id="tvScrollUnitsRow">
          <label for="tvScrollUnits">Cách cuộn</label>
          <select id="tvScrollUnits" class="peer-sel" disabled>
            <option value="text">Văn bản (GTK 3)</option>
            <option value="gtk4">Ứng dụng GTK 4</option>
            <option value="pixels">Theo pixel</option>
            <option value="legacy">Kiểu cũ</option>
          </select>
        </div>
        <div class="tv-pop-row">
          <span>Chế độ hình thông minh</span>
          <button id="btnPopAutoPilot" class="mini-btn on" type="button">✨ Siêu nét · Auto</button>
        </div>
        <div class="tv-pop-row">
          <span>Đồng bộ Clipboard 2 máy</span>
          <button id="btnPopClipSync" class="mini-btn on" type="button">BẬT</button>
        </div>
        <div class="tv-pop-row">
          <span>Độ nhạy Trackpad (<b id="tvSensLbl">1.2×</b>)</span>
          <input id="tvSensRange" type="range" min="0.6" max="2.4" step="0.1" value="1.2" style="width:110px;">
        </div>
        <div class="tv-pop-row">
          <span>Chế độ Chỉ xem (khóa chuột/phím)</span>
          <button id="btnPopViewOnly" class="mini-btn" type="button">TẮT</button>
        </div>
        <details class="tv-pop-adv">
          <summary><span>⋯ Tùy chỉnh thủ công &amp; Cảm biến</span><span>▾</span></summary>
          <div class="tv-pop-row">
            <span>Màu 4:4:4 thuần GPU (PC)</span>
            <button id="btnPopChroma444" class="mini-btn on" type="button">Tự động</button>
          </div>
          <div class="tv-pop-row">
            <span>Chuột ảo nổi [L | ⬍ | R]</span>
            <button id="btnPopCapsule" class="mini-btn on" type="button">Hiện</button>
          </div>
          <div class="tv-pop-row">
            <span>Độ nét thủ công</span>
            <select id="tvPopQuality" class="peer-sel" style="padding:4px 7px;font-size:11.5px;">
              <option value="1920:120:16000">🚀 120 FPS Siêu Nét (16M)</option>
              <option value="1280:120:8000">⚡ 120 FPS Nhanh (8M)</option>
              <option value="1920:60:12000">60 FPS Siêu Nét (12M)</option>
              <option value="1920:60:18000">60 FPS Cực Nét (18M)</option>
              <option value="1920:60:5500">60 FPS Tiết Kiệm (5.5M)</option>
              <option value="1280:60:3200">4G 60 FPS (3.2M)</option>
              <option value="2560:30:10000">2K / 2 Màn (10M)</option>
            </select>
          </div>
          <div class="tv-pop-row">
            <span>Luồng hình thủ công</span>
            <button id="btnPopStream" class="mini-btn on" type="button">H.264 (WebCodecs)</button>
          </div>
          <div class="tv-pop-row">
            <span>Phím PC trực tiếp</span>
            <button id="btnPopDirectKeys" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Gợi ý nút Gõ khi chạm chữ</span>
            <button id="btnPopAutoKb" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Làm nét 4:4:4 khi Zoom</span>
            <button id="btnPopRetina" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Làm nét GPU (CAS Shader)</span>
            <button id="btnPopCas" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Siêu nét chữ 1× (Crystal PNG)</span>
            <button id="btnPopCrystal" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Hiện con trỏ cục bộ (PC)</span>
            <button id="btnPopLocalCursor" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Nam châm hút nút (UIA Snap)</span>
            <button id="btnPopSnap" class="mini-btn" type="button">TẮT</button>
          </div>
          <div class="tv-pop-row">
            <span>Thanh cuộn 1 ngón mép phải</span>
            <button id="btnPopEdgeRail" class="mini-btn" type="button">TẮT</button>
          </div>
          <div class="tv-pop-row">
            <span>Nút bấm ngón cái (Dock phụ)</span>
            <button id="btnPopDock" class="mini-btn" type="button">Ẩn</button>
          </div>
          <div class="tv-pop-row">
            <span>Nút quẹt nhanh 8 hướng</span>
            <button id="btnPopRadial" class="mini-btn" type="button">Ẩn</button>
          </div>
          <div class="tv-pop-row">
            <span>Rung khi chạm nếu máy hỗ trợ</span>
            <button id="btnPopHaptic" class="mini-btn on" type="button">BẬT</button>
          </div>
          <div class="tv-pop-row">
            <span>Codec Video</span>
            <select id="tvPopCodec" class="peer-sel" style="padding:4px 7px;font-size:11.5px;">
              <option value="h264" selected>H.264</option>
              <option value="auto">Tự động, ưu tiên H.265</option>
            </select>
          </div>
          <div class="tv-pop-row">
            <span>Tắt loa máy xa (riêng tư)</span>
            <button id="btnPopHostMute" class="mini-btn" type="button">🔇 Tắt/Bật loa</button>
          </div>
          <div class="tv-pop-row">
            <span>Màn dọc theo điện thoại (tự khôi phục)</span>
            <button id="btnPopVDisp" class="mini-btn" type="button">TẮT</button>
          </div>
          <div class="tv-pop-row">
            <span>Cảm biến nghiêng (Gyro)</span>
            <button id="btnPopGyro" class="mini-btn" type="button">TẮT</button>
          </div>
          <div class="tv-spark-box">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px;">
              <span style="font-size:10.5px;color:#94a3b8;font-weight:700;white-space:nowrap;">📈 60s (<span style="color:#38bdf8;">RTT</span>·<span id="tvDelayLegend" style="color:#fbbf24;">JB</span>·<span style="color:#34d399;">FPS</span>)</span>
              <button id="btnPopDoctor" class="mini-btn" type="button" style="padding:2px 7px;font-size:10.5px;white-space:nowrap;flex-shrink:0;">🩺 Quét cổ chai</button>
            </div>
            <canvas id="tvDiagSpark" class="tv-spark-canvas" width="248" height="48"></canvas>
            <div id="tvWsMetrics" class="tv-doc-out" hidden></div>
            <div id="tvDoctorOut" class="tv-doc-out hidden"></div>
          </div>
        </details>
        <div class="tv-pop-row">
          <button id="btnPopResetZoom" class="mini-btn pri" type="button" style="flex:1;">Về 100% (1×)</button>
          <button id="btnPopClose" class="mini-btn" type="button">Đóng</button>
        </div>
      </div>

      <!-- Floating Above-Keyboard Omni-Typing, Camera-to-Chat & Sticky Modifier Drawer -->
      <div id="tvKeyDrawer" class="tv-key-drawer hidden">
        <div id="tvPhotoTray" class="tv-photo-tray hidden">
          <div id="tvPhotoPickRow" class="row" style="gap:6px;width:100%;align-items:center;">
            <button id="btnCamSnap" class="mini-btn pri" type="button" style="flex:1;">📸 Chụp ảnh</button>
            <button id="btnPhotoPick" class="mini-btn on" type="button" style="flex:1;">🖼 Chọn ảnh</button>
            <button id="btnPhotoTrayClose" class="mini-btn" type="button">✕</button>
          </div>
          <div id="tvPhotoPrevRow" class="row hidden" style="gap:7px;width:100%;align-items:center;">
            <img id="tvPhotoThumb" class="tv-photo-thumb" alt="Ảnh sắp dán">
            <div id="tvPhotoMeta" class="tv-photo-meta">Ảnh sẵn sàng</div>
            <button id="btnPhotoPaste" class="mini-btn on" type="button" title="Dán ảnh (+ chữ nếu có) vào ô chat">📤 Dán ảnh</button>
            <button id="btnPhotoPasteSend" class="mini-btn pri" type="button" title="Dán ảnh + chữ và bấm Enter gửi luôn">🚀 Gửi ↵</button>
            <button id="btnPhotoClear" class="mini-btn" type="button">✕</button>
          </div>
        </div>
        <input id="tvCamInp" type="file" accept="image/*" capture="environment" class="hidden">
        <input id="tvPhotoInp" type="file" accept="image/*" class="hidden">
        <div class="row" style="gap:5px;flex-wrap:nowrap;align-items:center;">
          <button id="btnTvKeyMode" class="mini-btn on" type="button" title="Đổi chế độ gõ Trực tiếp / Soạn câu">⚡ Trực tiếp</button>
          <input id="tvKeyInp" class="inp-line" type="text" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" enterkeyhint="send" placeholder="Gõ trực tiếp tiếng Việt (Telex / Giọng nói)...">
          <button id="btnTvSendTxt" class="mini-btn on hidden" type="button">Gửi</button>
          <button id="btnTvCam" class="mini-btn" type="button" title="Chụp/chọn ảnh dán thẳng vào ô chat">📷</button>
          <button id="btnTvPaste" class="mini-btn" type="button" title="Dán clipboard máy này vào máy xa">📋</button>
          <button id="btnTvSendEnter" class="mini-btn pri" type="button" title="Enter">↵</button>
          <button id="btnTvDrawerClose" class="mini-btn" type="button" title="Đóng bàn phím">✕</button>
        </div>
        <div class="tv-kb-strip">
          <button class="mini-btn hk-fast" data-keys="backspace" type="button">⌫</button>
          <button class="mini-btn hk-fast" data-keys="left" type="button">←</button>
          <button class="mini-btn hk-fast" data-keys="up" type="button">↑</button>
          <button class="mini-btn hk-fast" data-keys="down" type="button">↓</button>
          <button class="mini-btn hk-fast" data-keys="right" type="button">→</button>
          <button class="mini-btn hk-fast" data-keys="esc" type="button">Esc</button>
          <button class="mini-btn hk-fast" data-keys="tab" type="button">Tab</button>
          <button class="mini-btn hk-fast" data-keys="ctrl,c" type="button">Copy</button>
          <button class="mini-btn hk-fast" data-keys="ctrl,v" type="button">Paste</button>
          <button class="mini-btn hk-fast" data-keys="ctrl,a" type="button">All</button>
          <button class="mini-btn hk-fast" data-keys="ctrl,z" type="button">Undo</button>
          <button id="btnKbMore" class="mini-btn pri" type="button" title="Mở thêm phím Ctrl/Alt/Win & chuột">⋯ Thêm</button>
        </div>
        <div id="tvKbExtra" class="tv-kb-strip hidden">
          <button class="mini-btn mod-key" data-mod="ctrl" type="button">Ctrl</button>
          <button class="mini-btn mod-key" data-mod="alt" type="button">Alt</button>
          <button class="mini-btn mod-key" data-mod="shift" type="button">Shift</button>
          <button class="mini-btn mod-key" data-mod="win" type="button">Win</button>
          <button class="mini-btn hk-fast" data-keys="delete" type="button">Del</button>
          <button class="mini-btn hk-fast" data-keys="alt,tab" type="button">Alt+Tab</button>
          <button class="mini-btn hk-fast" data-keys="win,d" type="button">Win+D</button>
          <button class="mini-btn hk-fast" data-keys="ctrl,shift,esc" type="button">TaskMgr</button>
          <button class="mini-btn warn hk-fast" data-keys="ctrl,alt,delete" type="button" title="Gửi Ctrl+Alt+Del (Secure Attention Sequence) mở màn hình đăng nhập Windows">Ctrl+Alt+Del</button>
          <button id="btnTvWakeLock" class="mini-btn pri" type="button" title="Kéo rèm Lock Screen Windows để hiện ô nhập mật khẩu/PIN">🔓 Mở khóa</button>
          <button id="btnTvRClick" class="mini-btn warn" type="button">Chuột phải</button>
          <button id="btnTvDblClick" class="mini-btn" type="button">Click đúp</button>
          <button id="btnTvScrollUp" class="mini-btn" type="button">▲ Cuộn</button>
          <button id="btnTvScrollDn" class="mini-btn" type="button">▼ Cuộn</button>
        </div>
      </div>

      <!-- Smart 1-Tap Context Typing Pill (tappable, inside isOverlayControl, auto-pans input above keyboard!) -->
      <button id="tvKbHintChip" class="tv-kb-hint-chip hidden" type="button">⌨ Chạm để gõ</button>

      <!-- Ergonomic SVG Icon Thumb Dock for Phone (1-thumb Precision Mouse + Keyboard + Camera!) -->
      <div id="tvThumbDock" class="tv-thumb-dock hidden">
        <button id="btnDockLeft" class="tv-dock-btn" type="button" title="Click trái">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3l14 9-6.5 1.5L10 20z"/></svg>
        </button>
        <button id="btnDockRight" class="tv-dock-btn" type="button" title="Chuột phải">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="3"/><line x1="8" y1="9" x2="16" y2="9"/><line x1="8" y1="13" x2="14" y2="13"/><line x1="8" y1="17" x2="12" y2="17"/></svg>
        </button>
        <button id="btnDockDrag" class="tv-dock-btn" type="button" title="Giữ kéo thả">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 9 2 12 5 15"/><polyline points="9 5 12 2 15 5"/><polyline points="15 19 12 22 9 19"/><polyline points="19 9 22 12 19 15"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="12" y1="2" x2="12" y2="22"/></svg>
        </button>
        <button id="btnDockKey" class="tv-dock-btn" type="button" title="Mở bàn phím thông minh">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="20" height="14" rx="2.5"/><line x1="6" y1="9" x2="6.01" y2="9"/><line x1="10" y1="9" x2="10.01" y2="9"/><line x1="14" y1="9" x2="14.01" y2="9"/><line x1="18" y1="9" x2="18.01" y2="9"/><line x1="7" y1="15" x2="17" y2="15"/></svg>
        </button>
        <button id="btnDockCam" class="tv-dock-btn" type="button" title="Chụp / gửi ảnh vào ô chat">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg>
        </button>
        <button id="btnDockFit" class="tv-dock-btn hidden" type="button" title="Về 100%">1:1</button>
      </div>

      <!-- Floating 1-Thumb 8-Way Radial Action Orb (Flick for Copy/Paste/Undo/Enter/Alt+Tab/Photo/Esc/Compose!) -->
      <button id="tvRadialOrb" class="tv-radial-orb hidden" type="button" title="Chạm giữ & quẹt 8 hướng lệnh nhanh">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.93 4.93l2.12 2.12M16.95 16.95l2.12 2.12M2 12h3M19 12h3M4.93 19.07l2.12-2.12M16.95 7.05l2.12-2.12"/></svg>
      </button>
      <div id="tvRadialWheel" class="tv-radial-wheel hidden" aria-hidden="true">
        <div class="tv-rw-center" id="tvRwCenter">Quẹt<br>lệnh</div>
      </div>

      <!-- TeamViewer-Style Floating Mouse & Liquid Scroll Bar [ L | Giữ/Nhả | ▲ | ⬍ | ▼ | Cuộn 1 ngón | R ] -->
      <div id="tvMouseCapsule" class="tv-mouse-capsule hidden" role="toolbar" aria-label="Thanh chuột và cuộn trang kiểu TeamViewer">
        <button id="tvCapGrip" class="tv-cap-grip" type="button" title="Kéo đặt vị trí thanh chuột">⋮⋮</button>
        <div class="tv-cap-body">
          <button id="btnCapLeft" class="tv-cap-btn" type="button" title="Chuột trái (ấn nhả = click · giữ + rê tay kia = kéo thả)">L</button>
          <button id="btnCapHold" class="tv-cap-btn scr-step" type="button" title="Giữ / Nhả chuột trái (bấm 1 cái để cầm kéo / bôi chữ bằng 1 ngón, bấm lại để nhả)">✊</button>
          <button id="btnCapScrUp" class="tv-cap-btn scr-step" type="button" title="Cuộn lên (chạm = 1 nhịp · giữ lì = cuộn mượt liên tục)">▲</button>
          <div id="tvCapWheel" class="tv-cap-wheel" role="slider" aria-label="Con lăn cuộn" tabindex="0" title="Vuốt lên hoặc xuống để cuộn · Chạm để nhấn chuột giữa">
            <div id="tvCapWheelGrooves" class="tv-cap-wheel-grooves"></div>
            <span class="tv-cap-wheel-ico">⬍</span>
          </div>
          <button id="btnCapScrDn" class="tv-cap-btn scr-step" type="button" title="Cuộn xuống (chạm = 1 nhịp · giữ lì = cuộn mượt liên tục)">▼</button>
          <button id="btnCapScrollMode" class="tv-cap-btn scr-step" type="button" title="Vuốt một ngón để cuộn · Chạm để dừng trượt">📜</button>
          <button id="btnCapRight" class="tv-cap-btn" type="button" title="Chuột phải tức thì (giữ + rê = kéo chuột phải)">R</button>
          <button id="btnCapKey" class="tv-cap-btn scr-step" type="button" title="Mở bàn phím gõ trực tiếp tiếng Việt">⌨</button>
        </div>
        <button id="btnCapFold" class="tv-cap-fold" type="button" title="Thu gọn / mở thanh chuột">−</button>
      </div>

      <!-- v37 1-Handed Right-Edge Inertial Scroll Rail (works at ANY zoom 1x-5x!) -->
      <div id="tvEdgeScrollRail" class="tv-edge-scroll-rail hidden" aria-label="Thanh cuộn 1 ngón mép phải">
        <div class="tv-edge-scroll-track">
          <div id="tvEdgeScrollThumb" class="tv-edge-scroll-thumb"></div>
        </div>
      </div>

      <!-- v37 Live Gyroscope Status & 1-Tap Re-Zero Badge -->
      <button id="tvGyroBadge" class="tv-gyro-badge hidden" type="button" title="Chạm để đặt lại góc 0° · Giữ để tắt">🧭 Gyro · 0°</button>

      <!-- v64b CHIMERA Spotlight 1-Tap Command Deck (Ctrl+Alt+Space or ⚡ Lệnh) -->
      <div id="tvSpotlight" class="tv-spotlight hidden" role="dialog" aria-label="CHIMERA Spotlight Lệnh Nhanh">
        <div class="tv-spot-card">
          <div class="tv-spot-head">
            <span class="tv-spot-title">⚡ CHIMERA Spotlight · Điều khiển 1 chạm</span>
            <button id="btnSpotClose" class="mini-btn" type="button">Esc ✕</button>
          </div>
          <div id="tvSpotHealth" class="tv-spot-health">⚡ Tự động siêu nét · Đang đồng bộ luồng...</div>
          <div class="tv-spot-sec">Chuyển máy tức thì</div>
          <div id="tvSpotPeers" class="tv-spot-peers"></div>
          <div class="tv-spot-sec">Thao tác 1 chạm (Vượt TeamViewer + RDP)</div>
          <div class="tv-spot-grid">
            <button class="tv-spot-btn" data-spot="paste" type="button">📋 Dán Clipboard</button>
            <button class="tv-spot-btn" data-spot="shot" type="button">📸 Lưu ảnh màn hình</button>
            <button class="tv-spot-btn" data-spot="photo" type="button">📷 Gửi ảnh vào chat</button>
            <button class="tv-spot-btn" data-spot="compose" type="button">💬 Soạn / Giọng nói</button>
            <button class="tv-spot-btn" data-spot="alttab" type="button">⇄ Alt + Tab</button>
            <button class="tv-spot-btn" data-spot="wind" type="button">🖥 Hiện Desktop</button>
            <button class="tv-spot-btn" data-spot="taskmgr" type="button">📊 Task Manager</button>
            <button class="tv-spot-btn warn" data-spot="cad" type="button">🔐 Ctrl+Alt+Del</button>
            <button class="tv-spot-btn" data-spot="unlock" type="button">🔓 Mở Lock Screen</button>
            <button class="tv-spot-btn" data-spot="pip" type="button">🪟 Cửa sổ nổi PiP</button>
            <button class="tv-spot-btn" data-spot="viewonly" type="button">👁 Chế độ Chỉ xem</button>
            <button class="tv-spot-btn" data-spot="hostmute" type="button">🔇 Tắt loa máy xa</button>
            <button class="tv-spot-btn" data-spot="awake4h" type="button">☕ Giữ thức 4h</button>
            <button class="tv-spot-btn" data-spot="monoff" type="button">🌙 Tắt đèn màn hình</button>
            <button class="tv-spot-btn" data-spot="doctor" type="button">🩺 Quét cổ chai</button>
            <button class="tv-spot-btn" data-spot="eco" type="button">⚡ Đổi Siêu nét / 4G</button>
          </div>
        </div>
      </div>

      <!-- v38 Live-Screen Drag-and-Drop File Teleport Mask -->
      <div id="tvStageDropMask" class="tv-stage-drop-mask hidden">
        <div style="font-size:32px;">📤</div>
        <div id="tvStageDropTxt">Thả file để gửi thẳng vào máy đích</div>
        <div style="font-size:11.5px;color:#94a3b8;font-weight:600;">Truyền nhị phân streaming (tới 4 GB · SHA-256 · tự chép đường dẫn)</div>
      </div>
    </div>

    <!-- v37 Hidden iOS 17.4+/18+ Hardware Taptic Engine Switch Bridge -->
    <label id="tvHapticLabel" class="tv-haptic-bridge" for="tvHapticSwitch" aria-hidden="true"><input id="tvHapticSwitch" type="checkbox" switch></label>

    <!-- Native iOS Multi-Line Vietnamese Prompt / Voice / Photo Composer Sheet -->
    <div id="tvComposerModal" class="tv-composer-modal hidden">
      <div class="tv-comp-sheet">
        <div class="row">
          <span class="sec-t">💬 Soạn tin (Telex · Giọng nói · Ảnh)</span>
          <button id="btnCompClose" class="mini-btn" type="button">✕ Đóng</button>
        </div>
        <textarea id="tvCompText" class="tv-comp-ta" placeholder="Gõ tiếng Việt, bấm Micro đọc cả đoạn dài, hoặc dán nội dung rồi bấm Gửi..."></textarea>
        <div id="tvCompPhotoPrev" class="tv-photo-tray hidden">
          <img id="tvCompThumb" class="tv-photo-thumb" alt="Ảnh đính kèm">
          <span id="tvCompPhotoMeta" class="tv-photo-meta">Ảnh sẵn sàng</span>
          <button id="btnCompPhotoClr" class="mini-btn" type="button">✕</button>
        </div>
        <div class="row" style="gap:6px;">
          <div style="display:flex;gap:5px;">
            <button id="btnCompCam" class="mini-btn pri" type="button">📸 Chụp</button>
            <button id="btnCompPick" class="mini-btn" type="button">🖼 Ảnh</button>
            <button id="btnCompGetClip" class="mini-btn" type="button">📋 Từ PC</button>
          </div>
          <div style="display:flex;gap:6px;">
            <button id="btnCompPasteOnly" class="mini-btn" type="button">Chỉ dán</button>
            <button id="btnCompSendEnter" class="mini-btn on" type="button" style="padding:7px 14px;">🚀 Gửi ↵</button>
          </div>
        </div>
      </div>
    </div>

    <div id="tvHint" class="tv-pad-hint">Trên máy tính, nhấp vào màn hình để gõ tiếng Việt, Ctrl+Shift+V để dán. Trên điện thoại, chạm ⌨ để gõ, dùng hai ngón để thu phóng.</div>
  </section>

  <!-- TAB 3: CỬA SỔ + PEEK + UI-TREE + STASIS -->
  <section id="pane-win" class="pane">
    <div class="card">
      <div class="row">
        <span class="sec-t">Cửa sổ &amp; Peek xuyên lớp</span>
        <div style="display:flex;gap:6px;">
          <button id="btnPeekDesk" class="mini-btn pri" type="button">Chụp màn hình</button>
          <button id="btnReloadWin" class="mini-btn" type="button">↻ Làm mới</button>
        </div>
      </div>
      <div id="peekWrap" class="hidden" style="display:flex;flex-direction:column;gap:7px;">
        <div class="row">
          <span id="peekMeta" style="font-size:11.5px;color:#67e8f9;">Chạm thẳng lên ảnh để Click chuột thật</span>
          <div style="display:flex;gap:5px;">
            <select id="peekClickMode" class="peer-sel" style="padding:4px 7px;font-size:11.5px;">
              <option value="left">Click</option>
              <option value="double">Click đúp</option>
              <option value="right">Chuột phải</option>
            </select>
            <button id="btnRePeek" class="mini-btn" type="button">↻</button>
            <button id="btnClosePeek" class="mini-btn" type="button">✕</button>
          </div>
        </div>
        <div class="peek-box"><img id="peekImg" class="peek-img" alt="Peek preview"></div>
        <div class="row" style="gap:6px;flex-wrap:nowrap;">
          <input id="peekTypeInp" class="inp-line" type="text" placeholder="Gõ chữ + Enter vào chỗ vừa click...">
          <button id="btnPeekType" class="mini-btn on" type="button">Gửi ↵</button>
        </div>
      </div>
      <div id="uiTreeWrap" class="hidden" style="display:flex;flex-direction:column;gap:6px;">
        <div class="row">
          <span id="uiTreeMeta" style="font-size:11.5px;color:#a5b4fc;">Nút bấm UI-Tree (chạm để bấm)</span>
          <button id="btnCloseTree" class="mini-btn" type="button">Ẩn</button>
        </div>
        <div id="uiTreeChips" class="chip-wrap"></div>
      </div>
      <div id="winList" class="win-list"><div style="font-size:12px;color:var(--muted);">Chạm Làm mới để tải cửa sổ trên PC...</div></div>
    </div>
  </section>

  <!-- TAB 4: CHIMERA BEAM — 1-TAP VISUAL FILE HUB & 2-WAY TRANSFER + CLIPBOARD -->
  <section id="pane-drop" class="pane">
    <!-- 1) Thanh chọn 2 máy gọn 1 hàng với đèn trạng thái live -->
    <div class="beam-route-bar">
      <div class="beam-route-flow">
        <span class="beam-node-pill pane-a-pill">
          <span id="beamDotA" class="beam-dot"></span>
          <span class="beam-node-lbl" style="color:#38bdf8;">MÁY A</span>
          <select id="beamPeerA" aria-label="Chọn Máy A">{peer_opts}</select>
        </span>
        <button id="btnBeamSwap" class="mini-btn pri beam-swap-btn" type="button" title="Đảo chiều Máy A ⇄ Máy B">⇄</button>
        <span class="beam-node-pill pane-b-pill">
          <span id="beamDotB" class="beam-dot"></span>
          <span class="beam-node-lbl" style="color:#34d399;">MÁY B</span>
          <select id="beamPeerB" aria-label="Chọn Máy B">{peer_opts}</select>
        </span>
      </div>
      <div class="beam-route-sub">⚡ Truyền trực tiếp Tailscale/LAN · Tự chuyển tiếp qua Hub · Streaming tới 4 GB · SHA-256</div>
    </div>

    <!-- 2) Vùng gửi nhanh 1 chạm: chọn file là gửi ngay hoặc kéo thả trực tiếp vào khung máy -->
    <div id="beamDropZone" class="beam-dropzone">
      <div class="beam-drop-top">
        <div class="beam-drop-info">
          <div style="font-size:12.5px;font-weight:800;color:#e0f2fe;">📤 Gửi nhanh 1 chạm (chọn file là gửi ngay)</div>
          <div id="beamDropTargetLbl" class="beam-drop-path">Đích gửi: đang tải...</div>
        </div>
        <input id="dropFileInput" class="sr-file-inp" type="file" multiple>
        <button id="btnDropUpload" class="beam-cta-btn" type="button" title="Chọn file để gửi ngay vào thư mục đang mở">⬆ Chọn &amp; Gửi ngay</button>
      </div>
      <div class="beam-drop-controls">
        <div class="beam-tgt-seg" role="group" aria-label="Chọn máy nhận nhanh">
          <button id="beamTargetBtnA" class="beam-tgt-pill side-a on" type="button"><span id="beamTgtDotA" class="beam-dot"></span><span id="beamTgtTxtA">Máy A</span></button>
          <button id="beamTargetBtnB" class="beam-tgt-pill side-b" type="button"><span id="beamTgtDotB" class="beam-dot"></span><span id="beamTgtTxtB">Máy B</span></button>
        </div>
        <select id="beamUploadTarget" class="hidden" aria-hidden="true">
          <option value="A">→ Thư mục Máy A</option>
          <option value="B">→ Thư mục Máy B</option>
        </select>
        <span style="font-size:10.5px;color:var(--muted);">Hoặc kéo thả file trực tiếp vào khung Máy A / Máy B bên dưới</span>
      </div>
      <div id="beamOfflineWarn" class="beam-offline-banner hidden"></div>
    </div>

    <!-- 3) Hàng đợi tiến trình & lịch sử truyền file trực tiếp (Live % · MB/s · SHA-256) -->
    <div id="beamQueueCard" class="card">
      <div class="row">
        <span class="sec-t">⚡ Tiến trình &amp; Lịch sử chuyển file</span>
        <button id="btnBeamRefreshJobs" class="mini-btn" type="button">↻ Cập nhật</button>
      </div>
      <div id="beamJobsList" style="display:flex;flex-direction:column;gap:6px;">
        <div style="font-size:11.5px;color:var(--muted);">Chưa có lượt truyền nào — bấm <b>⬆ Tải lên</b> ngay trên khung máy hoặc kéo thả file vào thư mục đích.</div>
      </div>
    </div>

    <!-- 4) Trình duyệt file 2 khung song song — mỗi khung hỗ trợ 1 chạm tải lên & kéo thả riêng -->
    <div id="beamDualGrid" class="beam-dual-grid">
      <div id="beamPaneA" class="beam-pane pane-a is-target">
        <div id="beamDropMaskA" class="beam-pane-dropmask"><span>⬆ Thả file để gửi thẳng vào Máy A</span></div>
        <div class="beam-pane-hdr">
          <div class="beam-pane-title-wrap">
            <span id="beamPaneDotA" class="beam-dot"></span>
            <span class="sec-t" style="color:#67e8f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">📁 <span id="beamTitleA">Máy A</span></span>
            <span id="beamBadgeA" class="beam-st-badge loading">Đang tải</span>
            <span class="beam-tgt-tag">Đích gửi</span>
          </div>
          <div class="beam-pane-tools">
            <input id="beamPaneFileA" class="sr-file-inp" type="file" multiple>
            <button id="btnBeamQuickUpA" class="beam-up-btn" type="button" title="Chọn file và gửi thẳng vào thư mục đang mở trên Máy A">⬆ Tải lên</button>
            <button id="btnBeamUpA" class="mini-btn" type="button" title="Lên thư mục cha">↑</button>
            <button id="btnBeamMkdirA" class="mini-btn" type="button" title="Tạo thư mục mới">+📁</button>
            <button id="btnBeamOpenA" class="mini-btn" type="button" title="Mở thư mục trên màn hình máy này">📂</button>
            <button id="btnBeamReloadA" class="mini-btn" type="button" title="Làm mới">↻</button>
          </div>
        </div>
        <div id="beamRootsA" class="beam-roots"></div>
        <div class="beam-path-row">
          <input id="beamPathA" class="beam-path-inp" type="text" placeholder="Đường dẫn thư mục Máy A...">
          <button id="btnBeamGoA" class="mini-btn pri" type="button">Đi</button>
        </div>
        <div id="beamListA" class="beam-list"><div style="font-size:12px;color:var(--muted);padding:8px;">Đang tải danh sách file...</div></div>
      </div>

      <div id="beamPaneB" class="beam-pane pane-b">
        <div id="beamDropMaskB" class="beam-pane-dropmask"><span>⬆ Thả file để gửi thẳng vào Máy B</span></div>
        <div class="beam-pane-hdr">
          <div class="beam-pane-title-wrap">
            <span id="beamPaneDotB" class="beam-dot"></span>
            <span class="sec-t" style="color:#6ee7b7;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">📁 <span id="beamTitleB">Máy B</span></span>
            <span id="beamBadgeB" class="beam-st-badge loading">Đang tải</span>
            <span class="beam-tgt-tag">Đích gửi</span>
          </div>
          <div class="beam-pane-tools">
            <input id="beamPaneFileB" class="sr-file-inp" type="file" multiple>
            <button id="btnBeamQuickUpB" class="beam-up-btn" type="button" title="Chọn file và gửi thẳng vào thư mục đang mở trên Máy B">⬆ Tải lên</button>
            <button id="btnBeamUpB" class="mini-btn" type="button" title="Lên thư mục cha">↑</button>
            <button id="btnBeamMkdirB" class="mini-btn" type="button" title="Tạo thư mục mới">+📁</button>
            <button id="btnBeamOpenB" class="mini-btn" type="button" title="Mở thư mục trên màn hình máy này">📂</button>
            <button id="btnBeamReloadB" class="mini-btn" type="button" title="Làm mới">↻</button>
          </div>
        </div>
        <div id="beamRootsB" class="beam-roots"></div>
        <div class="beam-path-row">
          <input id="beamPathB" class="beam-path-inp" type="text" placeholder="Đường dẫn thư mục Máy B...">
          <button id="btnBeamGoB" class="mini-btn pri" type="button">Đi</button>
        </div>
        <div id="beamListB" class="beam-list"><div style="font-size:12px;color:var(--muted);padding:8px;">Đang tải danh sách file...</div></div>
      </div>
    </div>

    <!-- 5) Clipboard 2 chiều & Inbox nhanh -->
    <div class="card">
      <div class="row">
        <span class="sec-t">Clipboard 2 chiều (Zero-Cloud)</span>
        <button id="btnClipRead" class="mini-btn pri" type="button">Đọc từ PC</button>
      </div>
      <textarea id="clipInput" class="ta" placeholder="Dán chữ để gửi sang Clipboard máy đang chọn (hoặc bấm Đọc từ PC)..."></textarea>
      <div class="row">
        <button id="btnClipSend" class="mini-btn on" type="button">Gửi → Clipboard PC</button>
        <button id="btnClipPaste" class="mini-btn warn" type="button">Gửi + Ctrl+V</button>
        <button id="btnClipCopyLocal" class="mini-btn" type="button">Copy vào máy này</button>
        <button id="btnReloadInbox" class="mini-btn" type="button" title="Làm mới ChimeraInbox">↻ Inbox</button>
      </div>
      <div id="inboxList" class="hidden" style="display:flex;flex-direction:column;gap:6px;"></div>
    </div>
  </section>

  <!-- TAB 5: VOICE / AGENT / QUICK CONSOLE & HOTKEYS -->
  <section id="pane-cmd" class="pane">
    <div class="card">
      <div class="row">
        <span class="sec-t">Ra lệnh bằng Giọng nói / Agent / CLI</span>
        <select id="cmdMode" class="peer-sel" style="padding:5px 8px;font-size:12px;">
          <option value="agent">Agent (Tqouta LLM + Vitals)</option>
          <option value="cmd">PowerShell / CLI nhanh</option>
          <option value="type">Gõ chữ trực tiếp vào PC</option>
        </select>
      </div>
      <textarea id="cmdInput" class="ta" placeholder="Đọc lệnh bằng mic của bàn phím hoặc nhập lệnh PowerShell…"></textarea>
      <div class="row">
        <button id="btnRunCmd" class="mini-btn on" type="button" style="flex:1;padding:10px;">Thực thi ngay</button>
        <button id="btnClearCmd" class="mini-btn" type="button">Xóa</button>
      </div>
      <div class="row" style="gap:6px;">
        <button class="mini-btn pri mac" data-mode="agent" data-prompt="Tóm tắt ngắn gọn tình trạng máy hiện tại, RAM còn lại và các cửa sổ đang mở." type="button">✨ Tình trạng (Agent)</button>
        <button class="mini-btn mac" data-mode="cmd" data-prompt="Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 8 Name, @{{N='MB';E={{[math]::Round($_.WorkingSet64/1MB,1)}}}}, CPU | Format-Table -AutoSize" type="button">Top RAM</button>
        <button class="mini-btn mac" data-mode="cmd" data-prompt="Invoke-RestMethod http://127.0.0.1:9780/.well-known/chimera.json | Select-Object version,runtime_source_dir,zero_weight | ConvertTo-Json -Depth 3" type="button">Vitals</button>
        <button class="mini-btn mac" data-mode="cmd" data-prompt="Start-Process explorer.exe (Join-Path $env:USERPROFILE 'Desktop\\ChimeraInbox'); 'OPENED_INBOX'" type="button">Mở Inbox</button>
      </div>
      <div class="row" style="gap:6px;">
        <button class="mini-btn hk" data-keys="ctrl,s" type="button">Ctrl+S</button>
        <button class="mini-btn hk" data-keys="ctrl,v" type="button">Ctrl+V</button>
        <button class="mini-btn hk" data-keys="ctrl,z" type="button">Ctrl+Z</button>
        <button class="mini-btn hk" data-keys="alt,tab" type="button">Alt+Tab</button>
        <button class="mini-btn hk" data-keys="win,d" type="button">Win+D</button>
        <button class="mini-btn hk" data-keys="enter" type="button">Enter</button>
        <button class="mini-btn hk" data-keys="esc" type="button">Esc</button>
        <button class="mini-btn warn hk" data-keys="ctrl,alt,delete" type="button" title="Gửi Ctrl+Alt+Del tới Windows">Ctrl+Alt+Del</button>
      </div>
      <pre id="cmdOut" class="out-pre">Kết quả sẽ hiển thị tại đây...</pre>
    </div>
  </section>
</div>

<script>
(() => {{
  const CFG = {boot_cfg};
  const $ = (id) => document.getElementById(id);

  let currentPeer = CFG.defaultPeer;
  let sleepArmTimer = null;
  let sleepArmed = false;
  let lockArmTimer = null;
  let lockArmed = false;
  const fleetStatusMap = {{}};
  let autoSleepState = false;
  let busy = false;
  let activeTab = 'power';
  let lastPeekHwnd = 0;
  let lastPeekRect = null;
  let killArmedPid = 0;

  // Live CHIMERA APEX v36 state (Direct P2P WebRTC UDP + 60FPS WebCodecs H.264 + Crystal 1x PNG + Smart Mobile UX)
  const isTouchDevice = (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) || ('ontouchstart' in window && navigator.maxTouchPoints > 0);
  const hasWebRtc = (typeof window.RTCPeerConnection === 'function');
  const hasWebCodecs = (typeof window.VideoDecoder === 'function' && typeof window.EncodedVideoChunk === 'function');
  let liveRunning = false;
  // User intent survives switching panels, switching peers and OS backgrounding.
  // A network interruption keeps liveRunning true and can reconnect as usual.
  let pausedByUser = false;
  let liveMode = hasWebRtc ? 'rtc' : (hasWebCodecs ? 'h264' : 'ws'); // 'rtc' (Direct P2P UDP) | 'h264' | 'ws' | 'turbo' | 'mjpeg'
  let liveWs = null;
  let rtcPc = null;
  let rtcInputDc = null;
  let rtcCtrlDc = null;
  let rtcStatsTimer = null;
  let rtcFallbackTimer = null;
  let rtcLastBytes = 0;
  let rtcLastBytesTs = 0;
  let rtcConnected = false;
  let videoHighMotion = false;
  let motionTimer = null;
  let stillMotionTicks = 0;
  let _motionPrev = null;
  const _motionCvs = document.createElement('canvas');
  _motionCvs.width = 64; _motionCvs.height = 36;
  const _motionCtx = _motionCvs.getContext('2d', {{ willReadFrequently: true }});
  let crystal1xEnabled = (localStorage.getItem('ch_tv_crystal1x') !== '0');
  let localCursorEnabled = (localStorage.getItem('ch_tv_local_cur') !== '0');
  let snapEnabled = (localStorage.getItem('ch_tv_snap') === '1');
  let clipSyncEnabled = (localStorage.getItem('ch_tv_clipsync') !== '0');
  let lastSyncedClipHash = '';
  let localClipSeq = -1;
  let localClipPollTimer = null;
  let localClipPollBusy = false;
  let clipSessionGen = 0;
  let clipAckSeq = 0;
  const clipPendingAcks = new Map();
  let lastRemoteClipTs = 0;
  let pendingLocalCopyObj = null;
  let pasteSyncBusy = false;
  let remoteClipDirtyByTypeText = false;
  let roiUseWsForPeer = '';
  const rtcUnsupportedPeers = new Set();
  let wsReconnectAttempt = 0;
  let wsMoveTailTimer = null;
  let lastGlFrameTs = 0;
  let lastMotionSampleTs = 0;
  let pcTypeBs = 0;
  let pcTypeTxt = '';
  let pcTypeTimer = null;
  let imeCompActive = false;
  let lastImeCommitTxt = '';
  let lastImeCommitTs = 0;
  let smartCtx = {{ profile: 'desktop', process: '', title: '', elements: [], rect: null }};
  let smartCtxTimer = null;
  let activeSnapEl = null;
  let mobileFitOn = false;
  let h264Decoder = null;
  let h264DecW = 0, h264DecH = 0, h264ActiveConfig = null;
  let h264GotKey = false;
  let pendingVideoFrame = null;
  let h264LastPliTs = 0;
  let _avccBuf = new Uint8Array(262144);
  let _avccDv = new DataView(_avccBuf.buffer);
  const _ackBuf = new ArrayBuffer(3), _ackDv = new DataView(_ackBuf); _ackDv.setUint8(0, 0x14);
  const _pliBuf = new Uint8Array([0x15]);
  const _pingBuf = new ArrayBuffer(9), _pingDv = new DataView(_pingBuf); _pingDv.setUint8(0, 0x12);
  const _moveBuf = new ArrayBuffer(5), _moveDv = new DataView(_moveBuf); _moveDv.setUint8(0, 0x01);
  const _scrollBuf = new ArrayBuffer(9), _scrollDv = new DataView(_scrollBuf); _scrollDv.setUint8(0, 0x04);
  const _roiBuf = new ArrayBuffer(10), _roiDv = new DataView(_roiBuf); _roiDv.setUint8(0, 0x16);
  let autoKbEnabled = (localStorage.getItem('ch_tv_autokb') !== '0');
  let retinaZoomEnabled = (localStorage.getItem('ch_tv_retina') !== '0');
  let remoteIsTextCursor = false;
  let lastTouchTapTs = 0;
  let roiTimer = null;
  let roiRefreshIv = null;
  let roiActive = false;
  let roiPaintRevision = 0;
  let roiLastHash = '0';
  let roiLastBoxKey = '';
  let roiAbort = null;
  let roiInFlight = false;
  // v64a PHANTOM-SURFACE: 48-Tile (8x6) Persistent Zero-Blink Crystal 4:4:4 Compositor + 0x47 Silicon Telemetry
  const CRYSTAL_COLS = 8, CRYSTAL_ROWS = 6, CRYSTAL_N = 48;
  const crystalTileState = new Uint8Array(CRYSTAL_N);
  const crystalTileDirtyTs = new Float64Array(CRYSTAL_N);
  let crystalCrispCount = 0;
  let rtcBweKbps = 0, rtcEncKbps = 0, rtcNackTx = 0, rtcSwaps = 0, rtcTxFps = 0, rtcSiliconFlags = 0;
  let scrollPredY = 0;
  let autoPilotMode = (localStorage.getItem('ch_tv_autopilot') === 'eco') ? 'eco' : 'auto';
  let chroma444Supported = false;
  let chroma444Enabled = (localStorage.getItem('ch_tv_chroma444') !== '0');
  let h264Is444 = false;
  let tileLosslessActive = false;
  let prevVideoModeBeforeCode = hasWebRtc ? 'rtc' : (hasWebCodecs ? 'h264' : 'ws');
  let kbHintTimer = null;
  const chroma444ReadyPromise = (hasWebCodecs && !isTouchDevice && typeof window.VideoDecoder.isConfigSupported === 'function')
    ? window.VideoDecoder.isConfigSupported({{ codec: 'avc1.F4002A', codedWidth: 1920, codedHeight: 1080 }})
        .then((res) => {{ chroma444Supported = Boolean(res && res.supported); syncToolbarLabels(); return chroma444Supported; }})
        .catch(() => {{ chroma444Supported = false; return false; }})
    : Promise.resolve(false);
  let abrStep = 0;
  let abrHighStreak = 0;
  let abrLowStreak = 0;
  let pendingPhoto = null;
  let wsPingTimer = null;
  let wsReconnectTimer = null;
  let wsRttMs = 0;
  let liveAbort = null;
  let liveBlobUrl = '';
  let livePrevSig = '';
  let liveRect = {{ left: 0, top: 0, width: 1920, height: 1080 }};
  let liveMonitors = 2;
  let liveFrameCount = 0;
  let liveFpsTs = Date.now();
  let liveFpsVal = 0;
  let lastFrameKb = 0;
  let lastFrameRtt = 0;

  // 120Hz Zero-Reflow Viewport Physics & Cached Metrics
  let mStageLeft = 0, mStageTop = 0, mStageW = 1, mStageH = 1;
  let mBaseLeft = 0, mBaseTop = 0, mBaseW = 1, mBaseH = 1;
  let viewZoom = 1.0, viewPanX = 0, viewPanY = 0;
  let velPanX = 0, velPanY = 0;
  let animTarget = null; // {{ zoom, panX, panY }} for smooth spring zoom
  let rafPending = false;
  let viewDirty = true;
  let cursorDirty = true;
  let cursorX = 960;
  let cursorY = 540;
  let cursorXf = 960;
  let cursorYf = 540;
  let lastInputWasTouch = isTouchDevice;
  let trackSmoothV = 0;
  let touchScrollMode = false;
  let lastPhysicsTs = 0;
  let smoothScrAccV = 0;
  let smoothScrAccH = 0;
  let smoothScrPt = null;
  let smoothScrTimer = null;
  let lastSmoothScrTs = 0;
  let lastScrollRoiTs = 0;
  let cursorActiveTimer = null;
  let lastLocalInputTs = 0;
  let directKeysEnabled = true;
  let dockEnabled = (localStorage.getItem('ch_tv_dock') === '1');
  let capsulePref = localStorage.getItem('ch_tv_capsule');
  let capsuleEnabled = capsulePref === null ? (isTouchDevice || window.innerWidth <= 540) : (capsulePref !== '0');
  let capsuleFolded = (localStorage.getItem('ch_tv_cap_fold') === '1');
  let edgeRailEnabled = (localStorage.getItem('ch_tv_edge_rail') === '1');
  let radialOrbEnabled = (localStorage.getItem('ch_tv_radial') === '1');
  let hapticEnabled = (localStorage.getItem('ch_tv_haptic') !== '0');
  let gyroMode = 'off'; // 'off' | 'aim' | 'scroll'
  let gyroAimBase = null;
  let gyroScrollBaseBeta = null;
  let gyroLastScrollTs = 0;
  let gyroCurTilt = 0;
  let scrollVelV = 0, scrollVelH = 0, scrollTickAcc = 0, wheelVisualPos = 0;
  const overlayTouchIds = new Set();
  let dragLocked = false;
  let floatIdleTimer = null;

  const savedMode = localStorage.getItem('ch_tv_mode');
  if (savedMode === 'trackpad' || savedMode === 'touch') {{
    $('liveInputMode').value = savedMode;
  }} else {{
    $('liveInputMode').value = 'trackpad';
  }}
  const savedQual = localStorage.getItem('ch_tv_qual');
  if (autoPilotMode === 'eco') {{
    $('liveQuality').value = '1280:60:3200';
  }} else if (savedQual && Array.from($('liveQuality').options).some((o) => o.value === savedQual)) {{
    $('liveQuality').value = savedQual;
  }} else {{
    // Autopilot default: always pick crispest native 1080p 60FPS High (GCC + NVENC dynamically paces!)
    $('liveQuality').value = isTouchDevice ? '1920:60:5500' : '1920:60:12000';
  }}
  let trackSens = Number(localStorage.getItem('ch_tv_sens') || '1.2');
  if (!Number.isFinite(trackSens) || trackSens < 0.6 || trackSens > 2.4) trackSens = 1.2;
  $('tvSensRange').value = String(trackSens);
  $('tvSensLbl').textContent = trackSens.toFixed(1) + '×';

  const bootQs = new URLSearchParams(window.location.search || '');
  // The verified adaptive path is the default. Old lab links remain valid.
  // Opt out per tab, without overriding saved quality or touch preferences.
  const requestedVideo = bootQs.get('video');
  const startInCode = requestedVideo === 'code';
  const videoLab = requestedVideo === null || requestedVideo === 'lab' ||
    requestedVideo === 'adaptive' || startInCode;
  document.body.classList.toggle('video-lab-desktop', videoLab && !isTouchDevice);
{TOUCH_MOTION_JS}
  if (videoLab) {{
    // A Code link must never open the failing AVC stream first. Keep the
    // normal choice for the toolbar's return action, scoped to this tab.
    prevVideoModeBeforeCode = hasWebCodecs ? 'h264' : 'ws';
    liveMode = startInCode ? 'ws' : prevVideoModeBeforeCode;
  }}
  const qsPeer = (bootQs.get('peer') || '').trim();
  const qsTab = (bootQs.get('tab') || '').trim().toLowerCase();
  let userPickedPeer = Boolean(qsPeer);
  let autoSwitchedOfflinePeer = false;
  let _autoPeerSwitch = false;
  let wsSessionGen = 0;
  if (qsPeer) {{
    const hitPeer = CFG.peers.find((p) => p.toLowerCase() === qsPeer.toLowerCase());
    if (hitPeer) currentPeer = hitPeer;
  }}

  const sel = $('peerSelect');
  const popSel = $('tvPopPeer');
  const peerPills = $('peerPills');
  function syncPeerPills() {{
    if (!peerPills) return;
    peerPills.querySelectorAll('.peer-pill').forEach((b) => {{
      const pn = b.getAttribute('data-peer') || '';
      const fst = fleetStatusMap[pn];
      b.classList.toggle('active', pn === currentPeer);
      b.classList.toggle('st-online', Boolean(fst && fst.state === 'online'));
      b.classList.toggle('st-lock', Boolean(fst && fst.state === 'lock'));
      b.classList.toggle('st-offline', Boolean(fst && fst.state === 'offline'));
      b.title = fst ? (pn + ' · ' + fst.meta) : pn;
    }});
  }}
  CFG.peers.forEach((p) => {{
    const opt = document.createElement('option');
    opt.value = p;
    opt.textContent = p;
    sel.appendChild(opt);
    const opt2 = opt.cloneNode(true);
    popSel.appendChild(opt2);
    if (peerPills) {{
      const pill = document.createElement('button');
      pill.type = 'button';
      pill.className = 'peer-pill' + (p === currentPeer ? ' active' : '');
      pill.setAttribute('data-peer', p);
      const pdot = document.createElement('i');
      pill.append(pdot, document.createTextNode(p));
      pill.addEventListener('click', () => {{
        if (sel.value === p) return;
        sel.value = p;
        sel.dispatchEvent(new Event('change'));
      }});
      peerPills.appendChild(pill);
    }}
  }});
  sel.value = currentPeer;
  popSel.value = currentPeer;
  syncPeerPills();
  $('peerTitle').textContent = currentPeer;
  function currentRdpTarget() {{
    return (CFG.rdpTargets && CFG.rdpTargets[currentPeer]) || CFG.rdpTarget;
  }}
  $('rdpAddr').textContent = currentRdpTarget();

  if (window.navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches) {{
    $('pwaTip').classList.add('hidden');
  }} else if (/Android/i.test(navigator.userAgent)) {{
    $('pwaTip').textContent = 'Trong Chrome, mở trình đơn ⋮ rồi chọn Thêm vào màn hình chính.';
  }} else if (/iPhone|iPad|iPod/.test(navigator.userAgent) ||
             (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)) {{
    $('pwaTip').textContent = 'Trong Safari, chọn Chia sẻ rồi chọn Thêm vào Màn hình chính.';
  }} else if (!isTouchDevice) {{
    $('pwaTip').classList.add('hidden');
  }}

  let toastPopTimer = null;
  function setToast(msg, kind = '') {{
    const t = $('toast');
    t.className = 'toast' + (kind ? ' ' + kind : '') + ' toast-pop';
    $('toastMsg').textContent = msg;
    $('toastTime').textContent = new Date().toTimeString().slice(0, 8);
    if (toastPopTimer) clearTimeout(toastPopTimer);
    toastPopTimer = setTimeout(() => {{ t.classList.remove('toast-pop'); }}, 2600);
  }}

  async function postJson(url, payload, timeoutMs = 18000) {{
    const ctrl = new AbortController();
    const tid = setTimeout(() => ctrl.abort(), timeoutMs);
    try {{
      const res = await fetch(url, {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(payload),
        signal: ctrl.signal,
      }});
      const data = await res.json().catch(() => ({{ ok: false, error: 'invalid_json' }}));
      return {{ status: res.status, data }};
    }} finally {{
      clearTimeout(tid);
    }}
  }}

  async function rcCall(op, extra = {{}}, timeoutMs = 20000) {{
    const {{ data }} = await postJson(
      '/v1/topology/remote-control',
      Object.assign({{ target_peer: currentPeer, op }}, extra),
      timeoutMs
    );
    if (data && data.body && typeof data.body === 'object') return data.body;
    return data || {{ ok: false, error: 'empty_response' }};
  }}

  async function rcCallLocal(op, extra = {{}}, timeoutMs = 8000) {{
    const {{ data }} = await postJson(
      '/v1/topology/remote-control',
      Object.assign({{ target_peer: '', op }}, extra),
      timeoutMs
    );
    if (data && data.body && typeof data.body === 'object') return data.body;
    return data || {{ ok: false, error: 'empty_response' }};
  }}

  function fmtIdle(s) {{
    if (s == null || !Number.isFinite(Number(s))) return '';
    const v = Math.round(Number(s));
    if (v < 60) return v + 's';
    if (v < 3600) return Math.floor(v / 60) + 'm';
    return (v / 3600).toFixed(1) + 'h';
  }}

  function fmtBytes(n) {{
    const v = Number(n || 0);
    if (v < 1024) return v + ' B';
    if (v < 1048576) return (v / 1024).toFixed(1) + ' KB';
    return (v / 1048576).toFixed(2) + ' MB';
  }}

  function switchTab(tab) {{
    activeTab = tab;
    document.body.classList.toggle('tab-live', tab === 'live');
    document.querySelectorAll('.tbtn').forEach((b) => b.classList.toggle('active', b.getAttribute('data-tab') === tab));
    document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.id === 'pane-' + tab));
    if (tab === 'live') {{
      if (typeof maybeAutoSwitchOnlinePeer === 'function' && maybeAutoSwitchOnlinePeer(false)) {{
        requestAnimationFrame(() => refreshStageMetrics());
        return;
      }}
      startLive();
      requestAnimationFrame(() => refreshStageMetrics());
    }} else {{
      stopLive();
      if (dragLocked) {{
        dragLocked = false;
        $('btnDockDrag').classList.remove('held');
        tvCursor.classList.remove('dragging');
        sendInputFast({{ op: 'mouse_up', use_current: true, button: 'left' }});
      }}
      toggleFullscreen(false);
    }}
    if (tab === 'win') loadWindows();
    if (tab === 'drop') initBeamTab();
  }}

  document.querySelectorAll('.tbtn').forEach((btn) => {{
    btn.addEventListener('click', () => switchTab(btn.getAttribute('data-tab')));
  }});
  $('btnOpenLiveHero').addEventListener('click', () => switchTab('live'));

  // --- TeamViewer Phantom-Stream v22: DXGI WebSocket + Canvas + 120Hz Physics Engine ---
  const tvStage = $('tvStage');
  const tvImeProxy = $('tvImeProxy');
  const tvImeBadge = $('tvImeBadge');
  const tvZoomLayer = $('tvZoomLayer');
  const tvVideo = $('tvVideo');
  const tvCanvas = $('tvCanvas');
  // Both Lab viewers use overlapping copies from the previous canvas when
  // scrolling text. The AVC WebGL surface and regular links stay independent.
  const desktop2d = {{ alpha: false, desynchronized: false }};
  if (videoLab) desktop2d.willReadFrequently = true;
  const tvCtx = tvCanvas.getContext('2d', desktop2d) || tvCanvas.getContext('2d');
  const tvGlCanvas = $('tvGlCanvas');
  const tvSharpCanvas = $('tvSharpCanvas');
  const tvSharpCtx = tvSharpCanvas.getContext('2d');
  const tvSnapBox = $('tvSnapBox');
  const tvSnapLbl = $('tvSnapLbl');
  const tvLoupe = $('tvLoupe');
  const tvLoupeCanvas = $('tvLoupeCanvas');
  const tvLoupeCtx = tvLoupeCanvas.getContext('2d');
  const tvRadialOrb = $('tvRadialOrb');
  const tvRadialWheel = $('tvRadialWheel');
  const tvImg = $('tvImg');
  const tvCursor = $('tvCursor');
  const tvLongRing = $('tvLongRing');
  const tvFloatBar = $('tvFloatBar');
  const tvEdgeNotch = $('tvEdgeNotch');

  // --- WebGL2 Zero-Copy VideoFrame + AMD FidelityFX CAS-Inspired 5-Tap Adaptive Sharpening ---
  let casEnabled = (localStorage.getItem('ch_tv_cas') !== '0');
  let viewOnlyMode = false;
  let rtcActiveCodec = 'h264';
  let vdispActive = false;
  let sparkHistory = [];
  let floatBarPinned = false;
  let glCtx = null, glProg = null, glTex = null, glLocTexel = null, glLocSharp = null;
  let glActive = false, glHasFrame = false, glFrameW = 0, glFrameH = 0;

  function snapshotGlTo2d() {{
    try {{
      if (!glActive || !glHasFrame || tvGlCanvas.width < 2 || tvGlCanvas.height < 2) return;
      if (tvCanvas.width !== tvGlCanvas.width || tvCanvas.height !== tvGlCanvas.height) {{
        tvCanvas.width = tvGlCanvas.width;
        tvCanvas.height = tvGlCanvas.height;
      }}
      tvCtx.drawImage(tvGlCanvas, 0, 0);
    }} catch (_) {{}}
  }}

  function redrawLastGlFrame() {{
    if (!glCtx || !glProg || !glTex || !glActive || !glHasFrame || glFrameW < 2 || glFrameH < 2) return;
    try {{
      glCtx.viewport(0, 0, glFrameW, glFrameH);
      glCtx.useProgram(glProg);
      glCtx.bindTexture(glCtx.TEXTURE_2D, glTex);
      glCtx.uniform2f(glLocTexel, 1.0 / Math.max(1, glFrameW), 1.0 / Math.max(1, glFrameH));
      glCtx.uniform1f(glLocSharp, (casEnabled && !h264Is444) ? 0.48 : 0.0);
      glCtx.drawArrays(glCtx.TRIANGLES, 0, 3);
    }} catch (_) {{}}
  }}

  function initGlRenderer() {{
    if (glCtx) return true;
    try {{
      const gl = tvGlCanvas.getContext('webgl2', {{
        alpha: false, antialias: false, depth: false, stencil: false,
        desynchronized: false, preserveDrawingBuffer: true, powerPreference: 'high-performance',
      }});
      if (!gl) return false;
      const vsSrc = '#version 300 es\\n'
        + 'out vec2 vUv;\\n'
        + 'void main(){{\\n'
        + '  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);\\n'
        + '  vUv = vec2(p.x, 1.0 - p.y);\\n'
        + '  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);\\n'
        + '}}';
      const fsSrc = '#version 300 es\\n'
        + 'precision highp float;\\n'
        + 'in vec2 vUv;\\n'
        + 'uniform sampler2D uTex;\\n'
        + 'uniform vec2 uTexel;\\n'
        + 'uniform float uSharp;\\n'
        + 'out vec4 oCol;\\n'
        + 'void main(){{\\n'
        + '  vec3 e = texture(uTex, vUv).rgb;\\n'
        + '  if (uSharp <= 0.001) {{ oCol = vec4(e, 1.0); return; }}\\n'
        + '  vec3 b = texture(uTex, vUv + vec2(0.0, -uTexel.y)).rgb;\\n'
        + '  vec3 d = texture(uTex, vUv + vec2(-uTexel.x, 0.0)).rgb;\\n'
        + '  vec3 f = texture(uTex, vUv + vec2(uTexel.x, 0.0)).rgb;\\n'
        + '  vec3 h = texture(uTex, vUv + vec2(0.0, uTexel.y)).rgb;\\n'
        + '  vec3 mn = min(e, min(min(b, h), min(d, f)));\\n'
        + '  vec3 mx = max(e, max(max(b, h), max(d, f)));\\n'
        + '  vec3 amp = clamp(min(mn, 1.0 - mx) / max(mx, vec3(0.001)), 0.0, 1.0);\\n'
        + '  vec3 w = -sqrt(amp) * (uSharp * 0.24);\\n'
        + '  vec3 outC = (e + (b + d + f + h) * w) / (1.0 + 4.0 * w);\\n'
        + '  oCol = vec4(clamp(outC, mn, mx), 1.0);\\n'
        + '}}';
      const compile = (type, src) => {{
        const sh = gl.createShader(type);
        gl.shaderSource(sh, src);
        gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {{
          gl.deleteShader(sh);
          return null;
        }}
        return sh;
      }};
      const vs = compile(gl.VERTEX_SHADER, vsSrc);
      const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
      if (!vs || !fs) return false;
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return false;
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.useProgram(prog);
      glCtx = gl;
      glProg = prog;
      glTex = tex;
      glLocTexel = gl.getUniformLocation(prog, 'uTexel');
      glLocSharp = gl.getUniformLocation(prog, 'uSharp');
      tvGlCanvas.addEventListener('webglcontextlost', (ev) => {{
        ev.preventDefault();
        snapshotGlTo2d();
        glCtx = null; glActive = false; glHasFrame = false;
        tvGlCanvas.classList.add('hidden');
        tvCanvas.classList.remove('hidden');
      }});
      tvGlCanvas.addEventListener('webglcontextrestored', () => {{
        if (liveRunning && liveMode === 'h264') wsSendPli();
      }});
      return true;
    }} catch (_) {{
      return false;
    }}
  }}

  function renderVideoFrameGl(vf, dw, dh) {{
    if (!initGlRenderer()) return false;
    try {{
      let resized = false;
      if (tvGlCanvas.width !== dw || tvGlCanvas.height !== dh) {{
        tvGlCanvas.width = dw;
        tvGlCanvas.height = dh;
        glCtx.viewport(0, 0, dw, dh);
        resized = true;
      }}
      if (!glActive) {{
        glActive = true;
        tvGlCanvas.classList.remove('hidden');
        tvCanvas.classList.add('hidden');
        resized = true;
      }}
      if (resized) refreshStageMetrics();
      glCtx.bindTexture(glCtx.TEXTURE_2D, glTex);
      glCtx.texImage2D(glCtx.TEXTURE_2D, 0, glCtx.RGBA, glCtx.RGBA, glCtx.UNSIGNED_BYTE, vf);
      glCtx.uniform2f(glLocTexel, 1.0 / Math.max(1, dw), 1.0 / Math.max(1, dh));
      // Empirically verified: CAS sharpening degrades native High 4:4:4 text by -4.75 dB (halos),
      // so bypass CAS automatically when decoding true 4:4:4 (avc1.F4...) and keep CAS for 4:2:0 only!
      glCtx.uniform1f(glLocSharp, (casEnabled && !h264Is444) ? 0.48 : 0.0);
      glCtx.drawArrays(glCtx.TRIANGLES, 0, 3);
      glHasFrame = true;
      glFrameW = dw;
      glFrameH = dh;
      return true;
    }} catch (_) {{
      snapshotGlTo2d();
      glCtx = null; glActive = false; glHasFrame = false;
      tvGlCanvas.classList.add('hidden');
      tvCanvas.classList.remove('hidden');
      return false;
    }}
  }}

  // --- Ultra-Low-Latency AudioWorklet + WebCodecs Opus 10ms (with PCM16 fallback) ---
  let audioEnabled = false;
  let audioWs = null;
  let audioCtx = null;
  let audioNode = null;
  let audioWorkletUrl = '';
  let audioDecoder = null;
  let audioFormat = 'opus';
  let audioPktsRx = 0;

  function syncAudioButtons() {{
    const on = audioEnabled;
    const lbl = on ? '🔊' : '🔇';
    if ($('btnLiveAudio')) {{
      $('btnLiveAudio').textContent = lbl;
      $('btnLiveAudio').classList.toggle('on', on);
    }}
    if ($('btnFloatAudio')) {{
      $('btnFloatAudio').textContent = on ? '🔊' : '🔇';
      $('btnFloatAudio').classList.toggle('on', on);
    }}
  }}

  function stopAudioStream() {{
    audioEnabled = false;
    if (audioWs) {{ try {{ audioWs.close(); }} catch (_) {{}} audioWs = null; }}
    if (audioDecoder) {{ try {{ audioDecoder.close(); }} catch (_) {{}} audioDecoder = null; }}
    if (audioNode) {{ try {{ audioNode.disconnect(); }} catch (_) {{}} audioNode = null; }}
    if (audioCtx) {{ try {{ audioCtx.close(); }} catch (_) {{}} audioCtx = null; }}
    if (audioWorkletUrl) {{ try {{ URL.revokeObjectURL(audioWorkletUrl); }} catch (_) {{}} audioWorkletUrl = ''; }}
    syncAudioButtons();
  }}

  async function startAudioStream() {{
    stopAudioStream();
    audioEnabled = true;
    audioPktsRx = 0;
    syncAudioButtons();
    try {{
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) {{ setToast('Trình duyệt không hỗ trợ Web Audio', 'err'); stopAudioStream(); return; }}
      audioCtx = new AC({{ sampleRate: 48000, latencyHint: 'interactive' }});
      await audioCtx.resume();

      let useOpus = false;
      if (typeof window.AudioDecoder === 'function' && typeof window.EncodedAudioChunk === 'function') {{
        try {{
          const sup = await window.AudioDecoder.isConfigSupported({{ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 }});
          useOpus = Boolean(sup && sup.supported);
        }} catch (_) {{ useOpus = false; }}
      }}
      audioFormat = useOpus ? 'opus' : 'pcm';

      if (audioCtx.audioWorklet && typeof audioCtx.audioWorklet.addModule === 'function') {{
        const procCode = 'class ChimeraAudioProc extends AudioWorkletProcessor {{\\n'
          + '  constructor() {{\\n'
          + '    super();\\n'
          + '    this.cap = 16384;\\n'
          + '    this.mask = this.cap - 1;\\n'
          + '    this.bufL = new Float32Array(this.cap);\\n'
          + '    this.bufR = new Float32Array(this.cap);\\n'
          + '    this.r = 0; this.w = 0; this.avail = 0; this.primed = false; this.lastL = 0; this.lastR = 0;\\n'
          + '    this.port.onmessage = (e) => {{\\n'
          + '      const d = e.data;\\n'
          + '      if (!d || !d.l) return;\\n'
          + '      const l = d.l, r = d.r || d.l, n = l.length;\\n'
          + '      for (let i = 0; i < n; i++) {{\\n'
          + '        this.bufL[this.w] = l[i];\\n'
          + '        this.bufR[this.w] = r[i];\\n'
          + '        this.w = (this.w + 1) & this.mask;\\n'
          + '      }}\\n'
          + '      this.avail = Math.min(this.cap, this.avail + n);\\n'
          + '      // Auto-drift trim: if >90ms queued (4320 @ 48kHz), jump cleanly to 25ms (1200)\\n'
          + '      if (this.avail > 4320) {{\\n'
          + '        const drop = this.avail - 1200;\\n'
          + '        this.r = (this.r + drop) & this.mask;\\n'
          + '        this.avail = 1200;\\n'
          + '      }}\\n'
          + '      if (!this.primed && this.avail >= 960) this.primed = true;\\n'
          + '    }};\\n'
          + '  }}\\n'
          + '  process(inputs, outputs) {{\\n'
          + '    const out = outputs[0];\\n'
          + '    if (!out || !out.length) return true;\\n'
          + '    const oL = out[0], oR = out[1] || out[0], n = oL.length;\\n'
          + '    if (!this.primed || this.avail < n) {{\\n'
          + '      for (let i = 0; i < n; i++) {{\\n'
          + '        this.lastL *= 0.85; this.lastR *= 0.85;\\n'
          + '        oL[i] = this.lastL; if (out[1]) oR[i] = this.lastR;\\n'
          + '      }}\\n'
          + '      if (this.avail === 0) this.primed = false;\\n'
          + '      return true;\\n'
          + '    }}\\n'
          + '    for (let i = 0; i < n; i++) {{\\n'
          + '      const vL = this.bufL[this.r], vR = this.bufR[this.r];\\n'
          + '      this.r = (this.r + 1) & this.mask;\\n'
          + '      oL[i] = vL; if (out[1]) oR[i] = vR;\\n'
          + '      this.lastL = vL; this.lastR = vR;\\n'
          + '    }}\\n'
          + '    this.avail -= n;\\n'
          + '    return true;\\n'
          + '  }}\\n'
          + '}}\\n'
          + 'registerProcessor("chimera-audio-proc", ChimeraAudioProc);';
        audioWorkletUrl = URL.createObjectURL(new Blob([procCode], {{ type: 'application/javascript' }}));
        await audioCtx.audioWorklet.addModule(audioWorkletUrl);
        if (!audioEnabled || !audioCtx) return;
        audioNode = new AudioWorkletNode(audioCtx, 'chimera-audio-proc', {{ numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [2] }});
        audioNode.connect(audioCtx.destination);
      }}

      const pushFloatPlanar = (l, r) => {{
        if (audioNode) {{
          audioNode.port.postMessage({{ l, r }}, [l.buffer, r.buffer]);
        }} else if (audioCtx) {{
          const abuf = audioCtx.createBuffer(2, l.length, audioCtx.sampleRate);
          abuf.copyToChannel(l, 0);
          abuf.copyToChannel(r, 1);
          const src = audioCtx.createBufferSource();
          src.buffer = abuf;
          src.connect(audioCtx.destination);
          src.start();
        }}
      }};

      if (useOpus) {{
        audioDecoder = new window.AudioDecoder({{
          output: (ad) => {{
            try {{
              const n = ad.numberOfFrames;
              const l = new Float32Array(n);
              const r = new Float32Array(n);
              if (ad.format && ad.format.endsWith('-planar')) {{
                ad.copyTo(l, {{ planeIndex: 0, format: 'f32-planar' }});
                ad.copyTo(r, {{ planeIndex: Math.min(1, ad.numberOfChannels - 1), format: 'f32-planar' }});
              }} else {{
                const inter = new Float32Array(n * ad.numberOfChannels);
                ad.copyTo(inter, {{ planeIndex: 0, format: 'f32' }});
                const chs = Math.max(1, ad.numberOfChannels);
                for (let i = 0; i < n; i++) {{
                  l[i] = inter[i * chs];
                  r[i] = chs > 1 ? inter[i * chs + 1] : l[i];
                }}
              }}
              pushFloatPlanar(l, r);
            }} catch (_) {{}}
            try {{ ad.close(); }} catch (_) {{}}
          }},
          error: (e) => console.warn('CHIMERA AudioDecoder err:', e),
        }});
        audioDecoder.configure({{ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 }});
      }}

      const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
      const url = proto + location.host + '/remote/audio-ws?peer=' + encodeURIComponent(currentPeer) + '&fmt=' + audioFormat + '&br=96';
      const ws = new WebSocket(url);
      ws.binaryType = 'arraybuffer';
      audioWs = ws;
      ws.onopen = () => {{
        if (audioWs !== ws) return;
        setToast('🔊 Âm thanh trực tiếp (' + (useOpus ? 'Opus 10ms 48kHz' : 'PCM 24kHz') + ')', 'ok');
      }};
      ws.onmessage = (ev) => {{
        if (!audioEnabled || audioWs !== ws || !(ev.data instanceof ArrayBuffer)) return;
        const ab = ev.data;
        if (ab.byteLength < 2) return;
        const dv = new DataView(ab);
        const tag = dv.getUint8(0);
        if (tag === 0x41 && ab.byteLength > 7 && audioDecoder && audioDecoder.state === 'configured') {{
          const ptsMs = dv.getUint32(3, false);
          audioPktsRx++;
          try {{
            audioDecoder.decode(new window.EncodedAudioChunk({{
              type: 'key',
              timestamp: ptsMs * 1000,
              data: new Uint8Array(ab, 7),
            }}));
          }} catch (_) {{}}
        }} else if (tag === 0x42 && ab.byteLength > 6) {{
          const sr = dv.getUint16(3, false) || 24000;
          const chs = dv.getUint8(5) || 2;
          const s16 = new Int16Array(ab, 6);
          const inFrames = Math.floor(s16.length / chs);
          const ratio = Math.max(1, Math.round((audioCtx ? audioCtx.sampleRate : 48000) / sr));
          const outN = inFrames * ratio;
          const l = new Float32Array(outN);
          const r = new Float32Array(outN);
          for (let i = 0; i < inFrames; i++) {{
            const vL = s16[i * chs] / 32768.0;
            const vR = (chs > 1 ? s16[i * chs + 1] : s16[i * chs]) / 32768.0;
            for (let k = 0; k < ratio; k++) {{
              l[i * ratio + k] = vL;
              r[i * ratio + k] = vR;
            }}
          }}
          audioPktsRx++;
          pushFloatPlanar(l, r);
        }}
      }};
      ws.onclose = () => {{
        if (audioWs === ws && audioEnabled) {{
          stopAudioStream();
        }}
      }};
    }} catch (err) {{
      console.warn('CHIMERA Audio start error:', err);
      setToast('Không bật được âm thanh: ' + (err && err.message ? err.message : 'failed'), 'err');
      stopAudioStream();
    }}
  }}

  function toggleAudio() {{
    if (liveMode === 'rtc' && rtcPc && rtcConnected) {{
      audioEnabled = !audioEnabled;
      tvVideo.muted = !audioEnabled;
      if (audioEnabled) {{
        tvVideo.play().catch(() => {{}});
        setToast('🔊 Âm thanh WebRTC P2P (Opus 10ms lip-sync)', 'ok');
      }} else {{
        setToast('🔇 Đã tắt âm thanh', '');
      }}
      wsSendJsonTagged(0x11, {{ audio: audioEnabled }});
      syncAudioButtons();
      return;
    }}
    if (audioEnabled) {{
      stopAudioStream();
      setToast('🔇 Đã tắt âm thanh', '');
    }} else {{
      startAudioStream();
    }}
  }}

  function refreshStageMetrics() {{
    const sb = tvStage.getBoundingClientRect();
    if (sb.width < 10 || sb.height < 10) return;
    const focus = touchLab ? currentViewportFocus() : null;
    mStageLeft = sb.left;
    mStageTop = sb.top;
    mStageW = sb.width;
    mStageH = sb.height;
    let nw = 1920, nh = 1080;
    if (liveMode === 'rtc') {{
      nw = tvVideo.videoWidth || liveRect.width || 1920;
      nh = tvVideo.videoHeight || liveRect.height || 1080;
    }} else if (liveMode === 'h264' || liveMode === 'ws') {{
      const activeCanv = (liveMode === 'h264' && glActive) ? tvGlCanvas : tvCanvas;
      nw = activeCanv.width || 1920;
      nh = activeCanv.height || 1080;
    }} else {{
      nw = tvImg.naturalWidth || liveRect.width || 1920;
      nh = tvImg.naturalHeight || liveRect.height || 1080;
    }}
    const imgRatio = nw / Math.max(1, nh);
    const boxRatio = mStageW / Math.max(1, mStageH);
    if (boxRatio > imgRatio) {{
      mBaseH = mStageH;
      mBaseW = mBaseH * imgRatio;
      mBaseLeft = (mStageW - mBaseW) / 2;
      mBaseTop = 0;
    }} else {{
      mBaseW = mStageW;
      mBaseH = mBaseW / imgRatio;
      mBaseLeft = 0;
      mBaseTop = (mStageH - mBaseH) / 2;
    }}
    if (focus) restoreViewportFocus(focus);
    if (touchLab) {{
      if (touchControlPage) {{
        const aspect = edgeRailEnabled ? '2' : String(nh / Math.max(1, nw));
        if (tvStage.style.getPropertyValue('--touch-source-aspect') !== aspect) {{
          tvStage.style.setProperty('--touch-source-aspect', aspect);
        }}
      }}
      tvStage.classList.toggle('touch-flanks', !edgeRailEnabled && mBaseLeft >= 49 && mStageH >= 289);
    }}
    viewDirty = true;
    cursorDirty = true;
    scheduleRaf();
  }}

  function syncStageBoxFast() {{
    const sb = tvStage.getBoundingClientRect();
    if (sb.width < 10 || sb.height < 10) return;
    if (Math.abs(sb.width - mStageW) > 0.5 || Math.abs(sb.height - mStageH) > 0.5 || mBaseW < 10 || mBaseH < 10) {{
      refreshStageMetrics();
      return;
    }}
    mStageLeft = sb.left;
    mStageTop = sb.top;
  }}

  function syncClipboardControls() {{
    // A temporary viewing lock must not overwrite the user's saved choice.
    const locked = viewOnlyMode || document.documentElement.hasAttribute('data-view-preview');
    const enabled = !locked && clipSyncEnabled;
    for (const [id, yes, no] of [
      ['btnClipSyncToggle', '📋 Sync: BẬT', '📋 Sync: TẮT'],
      ['btnClipQuick', '📋 Sync', '📋 Tắt'],
      ['btnPopClipSync', 'BẬT', 'TẮT'],
    ]) {{
      const button = $(id);
      if (!button) continue;
      button.disabled = locked;
      button.textContent = enabled ? yes : no;
      button.classList.toggle('on', enabled);
    }}
  }}

  function syncToolbarLabels() {{
    const mon = $('liveMonitor').value;
    const narrow = window.innerWidth <= 520;
    $('btnFloatMon').textContent = mon === '0' ? (narrow ? '2M' : '2 Màn') : ((narrow ? 'M' : 'Màn ') + mon);
    const isTp = $('liveInputMode').value === 'trackpad';
    $('btnFloatMode').textContent = narrow
      ? (isTp ? '🖱' : '👆')
      : (isTouchDevice ? (isTp ? '🖱 Trackpad' : '👆 Chạm') : (isTp ? '🖱 Chuột' : '👆 Chạm'));
    if (touchLab) {{
      const mode = $('btnFloatMode');
      mode.textContent = isTp ? 'Rê' : 'Chạm';
      mode.setAttribute('aria-label', isTp ? 'Đang dùng bàn di chuột. Đổi sang chạm trực tiếp'
                                         : 'Đang chạm trực tiếp. Đổi sang bàn di chuột');
      mode.classList.toggle('on', !isTp);
      const scrollButton = $('btnCapScrollMode');
      scrollButton.textContent = 'Cuộn';
      scrollButton.setAttribute('aria-pressed', String(touchScrollMode));
      const scrollLabel = isTp ? 'Cuộn bằng một ngón' : 'Chạm để chọn, vuốt một ngón để cuộn';
      scrollButton.setAttribute('aria-label', scrollLabel);
      scrollButton.title = scrollLabel;
      $('btnCapHold').setAttribute('aria-pressed', String(dragLocked));
      $('btnFloatZoom').setAttribute('aria-label', 'Đổi mức phóng to');
      $('btnFloatGear').setAttribute('aria-label', 'Cài đặt điều khiển');
      $('btnFloatKeys').setAttribute('aria-label', 'Bàn phím');
    }}
    $('btnFloatZoom').textContent = viewZoom <= 1.02 ? '1×' : (viewZoom.toFixed(1) + '×');
    $('btnFloatZoom').classList.toggle('on', viewZoom > 1.02);
    $('btnDockFit').classList.toggle('hidden', viewZoom <= 1.02);
    const mobileUi = isTouchDevice || lastInputWasTouch || window.innerWidth <= 540;
    document.body.classList.toggle('touch-ui', mobileUi);
    const capWant = (capsulePref === null) ? mobileUi : capsuleEnabled;
    const capVisible = capWant && !isKeyDrawerOpen();
    if ($('tvMouseCapsule')) {{
      $('tvMouseCapsule').classList.toggle('hidden', !capVisible);
      $('tvMouseCapsule').classList.toggle('folded', capsuleFolded);
    }}
    if ($('btnFloatCapsule')) $('btnFloatCapsule').classList.toggle('on', capVisible);
    if ($('btnCapHold')) $('btnCapHold').classList.toggle('held-drag', dragLocked);
    if ($('btnCapScrollMode')) $('btnCapScrollMode').classList.toggle('held-scroll', touchScrollMode);
    if ($('btnCapKey')) $('btnCapKey').classList.toggle('held-scroll', isKeyDrawerOpen());
    if ($('btnCapFold')) $('btnCapFold').textContent = capsuleFolded ? '🖱' : '−';
    if ($('tvEdgeScrollRail')) {{
      $('tvEdgeScrollRail').classList.toggle('hidden', !(edgeRailEnabled && mobileUi) || isKeyDrawerOpen());
    }}
    if ($('tvGyroBadge')) {{
      $('tvGyroBadge').classList.toggle('hidden', gyroMode === 'off' || isKeyDrawerOpen());
    }}
    $('tvThumbDock').classList.toggle('hidden', !(dockEnabled && mobileUi) || isKeyDrawerOpen());
    const showLegacyMouseBtns = isTp && !capVisible;
    $('btnDockLeft').classList.toggle('hidden', !showLegacyMouseBtns);
    $('btnDockRight').classList.toggle('hidden', !showLegacyMouseBtns);
    $('btnDockDrag').classList.toggle('hidden', !showLegacyMouseBtns);
    $('tvCursor').classList.toggle('show', mobileUi || capVisible);
    $('btnPopDock').textContent = dockEnabled ? 'Hiện' : 'Ẩn';
    $('btnPopDock').classList.toggle('on', dockEnabled);
    if ($('btnPopCapsule')) {{
      $('btnPopCapsule').textContent = capWant ? 'Hiện' : 'Ẩn';
      $('btnPopCapsule').classList.toggle('on', capWant);
    }}
    if ($('btnPopEdgeRail')) {{
      $('btnPopEdgeRail').textContent = edgeRailEnabled ? 'BẬT' : 'TẮT';
      $('btnPopEdgeRail').classList.toggle('on', edgeRailEnabled);
    }}
    if ($('btnPopHaptic')) {{
      $('btnPopHaptic').textContent = hapticEnabled ? 'BẬT' : 'TẮT';
      $('btnPopHaptic').classList.toggle('on', hapticEnabled);
    }}
    if ($('btnPopGyro')) {{
      const gMap = {{ off: 'TẮT', aim: '🎯 Ngắm Loupe', scroll: '📜 Nghiêng cuộn' }};
      $('btnPopGyro').textContent = gMap[gyroMode] || 'TẮT';
      $('btnPopGyro').classList.toggle('on', gyroMode !== 'off');
    }}
    $('btnPopDirectKeys').textContent = directKeysEnabled ? 'BẬT' : 'TẮT';
    $('btnPopDirectKeys').classList.toggle('on', directKeysEnabled);
    syncClipboardControls();
    if ($('btnAutoPilot')) {{
      const isEco = autoPilotMode === 'eco';
      $('btnAutoPilot').classList.toggle('eco', isEco);
      $('btnAutoPilot').classList.toggle('on', !isEco);
      const isSil = Boolean(rtcSiliconFlags & 0x04);
      const rttS = wsRttMs ? (' · ' + wsRttMs + 'ms') : '';
      let modeLbl = isSil ? '✨ NVENC' : '✨ Siêu nét';
      if (isEco) modeLbl = '⚡ 4G';
      if (liveMode === 'ws') modeLbl = tileLosslessActive ? '💎 PNG 1:1' : 'Code · vùng';
      if (liveMode === 'h264' && !isEco) {{
        modeLbl = tileLosslessActive ? '💎 PNG 1:1' : (h264Is444 ? '✨ 4:4:4' : 'H.264');
      }}
      const fitted = touchControlPage && (window.innerWidth < 382 ||
        (window.innerWidth > window.innerHeight && window.innerHeight <= 540));
      const quality = $('btnAutoPilot');
      const compactQuality = modeLbl.replace(/^(?:💎|✨|⚡) /, '');
      quality.textContent = fitted ? compactQuality :
        ((touchControlPage && narrow && wsRttMs >= 100 ? compactQuality : modeLbl) + rttS);
      if (touchControlPage) quality.setAttribute('aria-label', 'Chất lượng hình ' + modeLbl + rttS);
      if (liveMode !== 'h264' && liveMode !== 'ws') $('btnAutoPilot').title = 'Đổi chất lượng truyền hình';
    }}
    if ($('btnCodeLossless')) {{
      const isCode = liveMode === 'ws';
      $('btnCodeLossless').classList.toggle('on', isCode);
      const code = $('btnCodeLossless');
      if (touchControlPage) {{
        code.textContent = 'Code 1:1';
        code.setAttribute('aria-pressed', String(isCode));
        code.setAttribute('aria-label', isCode ? 'Đang ở Code 1:1, quay lại video' : 'Bật Code 1:1');
      }} else {{
        code.textContent = isCode ? '💎 Code 1:1 · BẬT' : '💎 Code 1:1';
      }}
    }}
    if ($('btnPopAutoPilot')) {{
      $('btnPopAutoPilot').textContent = autoPilotMode === 'eco' ? '⚡ Tiết kiệm 4G' : '✨ Siêu nét · Auto';
      $('btnPopAutoPilot').classList.toggle('on', autoPilotMode !== 'eco');
    }}
    if ($('btnPopChroma444')) {{
      const on444 = chroma444Enabled && chroma444Supported && !avoid444.has(currentPeer);
      $('btnPopChroma444').textContent = !chroma444Enabled ? 'TẮT' : (h264Is444 ? 'BẬT (4:4:4)' : 'Tự động');
      $('btnPopChroma444').classList.toggle('on', chroma444Enabled);
      $('btnPopChroma444').title = on444 ? 'Trình duyệt báo hỗ trợ giải mã H.264 High 4:4:4' : 'Tự bật khi trình duyệt hỗ trợ avc1.F4002A';
    }}
    $('btnPopAutoKb').textContent = autoKbEnabled ? 'BẬT' : 'TẮT';
    $('btnPopAutoKb').classList.toggle('on', autoKbEnabled);
    $('btnPopRetina').textContent = retinaZoomEnabled ? 'BẬT' : 'TẮT';
    $('btnPopRetina').classList.toggle('on', retinaZoomEnabled);
    if ($('btnPopCas')) {{
      $('btnPopCas').textContent = casEnabled ? 'BẬT' : 'TẮT';
      $('btnPopCas').classList.toggle('on', casEnabled);
    }}
    if (tvVideo) tvVideo.classList.toggle('crisp-video', casEnabled);
    if ($('btnPopCrystal')) {{
      $('btnPopCrystal').textContent = crystal1xEnabled ? 'BẬT' : 'TẮT';
      $('btnPopCrystal').classList.toggle('on', crystal1xEnabled);
    }}
    if ($('btnPopLocalCursor')) {{
      $('btnPopLocalCursor').textContent = localCursorEnabled ? 'BẬT' : 'TẮT';
      $('btnPopLocalCursor').classList.toggle('on', localCursorEnabled);
    }}
    if ($('btnPopSnap')) {{
      $('btnPopSnap').textContent = snapEnabled ? 'BẬT' : 'TẮT';
      $('btnPopSnap').classList.toggle('on', snapEnabled);
    }}
    if ($('btnFitApp')) {{
      $('btnFitApp').classList.toggle('on', mobileFitOn);
      $('btnFitApp').textContent = mobileFitOn ? '📱 Trả về' : '📱 Khớp ĐT';
    }}
    if ($('btnPopRadial')) {{
      $('btnPopRadial').textContent = radialOrbEnabled ? 'Hiện' : 'Ẩn';
      $('btnPopRadial').classList.toggle('on', radialOrbEnabled);
    }}
    if (tvRadialOrb) {{
      tvRadialOrb.classList.toggle('hidden', !(radialOrbEnabled && mobileUi) || isKeyDrawerOpen());
    }}
    if ($('btnFloatPin')) {{
      $('btnFloatPin').classList.toggle('hidden', !document.body.classList.contains('live-full'));
      $('btnFloatPin').classList.toggle('on', floatBarPinned);
    }}
    syncAudioButtons();
    const showCrystalBadge = (viewZoom >= 1.38) || (crystal1xEnabled && roiActive);
    $('btnFloatRetina').classList.toggle('hidden', !showCrystalBadge);
    $('btnFloatRetina').classList.toggle('on', (retinaZoomEnabled || crystal1xEnabled) && roiActive);
    $('btnFloatRetina').textContent = roiActive
      ? (viewZoom >= 1.38 ? (narrow ? '✨HD' : '✨ Retina') : (narrow ? '✨1:1' : '✨ Crystal 1:1'))
      : '✨ Nét';
    $('tvPopQuality').value = $('liveQuality').value;
    $('tvPopPeer').value = currentPeer;
    const lblMap = {{ rtc: 'WebRTC', h264: 'H.264', ws: 'Vùng ảnh', turbo: 'Turbo', mjpeg: 'MJPEG' }};
    const popMap = {{ rtc: 'WebRTC P2P', h264: 'H.264 (WebCodecs)', ws: 'Vùng ảnh (WS)', turbo: 'Turbo (HTTP)', mjpeg: 'MJPEG Stream' }};
    const isRtc = (liveMode === 'rtc');
    const isCanvasMode = (liveMode === 'h264' || liveMode === 'ws');
    $('btnLiveStreamMode').textContent = lblMap[liveMode] || 'WebRTC P2P';
    $('btnLiveStreamMode').classList.toggle('on', isRtc || isCanvasMode);
    $('btnPopStream').textContent = popMap[liveMode] || 'WebRTC P2P (UDP 1-Hop)';
    $('btnPopStream').classList.toggle('on', isRtc || isCanvasMode);
    tvVideo.classList.toggle('hidden', !isRtc);
    if (isRtc) {{
      tvGlCanvas.classList.add('hidden');
      tvCanvas.classList.add('hidden');
    }} else if (liveMode === 'h264' && glActive) {{
      tvGlCanvas.classList.remove('hidden');
      tvCanvas.classList.add('hidden');
    }} else {{
      tvGlCanvas.classList.add('hidden');
      tvCanvas.classList.toggle('hidden', !isCanvasMode);
    }}
    tvImg.classList.toggle('hidden', isRtc || isCanvasMode);
  }}

  function wakeFloatBar(keepVisibleMs = 2400) {{
    tvFloatBar.classList.remove('idle', 'edge-hidden');
    tvEdgeNotch.classList.remove('show');
    if (floatIdleTimer) clearTimeout(floatIdleTimer);
    floatIdleTimer = setTimeout(() => {{
      const isFull = document.body.classList.contains('live-full');
      const popHidden = $('tvPopover').classList.contains('hidden');
      const kbClosed = !isKeyDrawerOpen();
      if (isFull && popHidden && kbClosed && !floatBarPinned) {{
        tvFloatBar.classList.add('edge-hidden');
        tvEdgeNotch.classList.add('show');
      }} else if (isFull && popHidden) {{
        tvFloatBar.classList.add('idle');
      }}
    }}, keepVisibleMs);
  }}

  function clampPanFor(z, px, py) {{
    if (z <= 1.01) return {{ z: 1.0, px: 0, py: 0 }};
    const cz = Math.min(5.0, z);
    if (touchLab && mBaseW > 0 && mBaseH > 0) {{
      return {{
        z: cz,
        px: stagePan(px, mStageW, mBaseLeft, mBaseW, cz),
        py: stagePan(py, mStageH, mBaseTop, mBaseH, cz),
      }};
    }}
    const minX = mStageW - mStageW * cz;
    const minY = mStageH - mStageH * cz;
    return {{
      z: cz,
      px: Math.max(minX, Math.min(0, px)),
      py: Math.max(minY, Math.min(0, py)),
    }};
  }}

  // Pure O(1) math (ZERO DOM reads, ZERO layout reflow during 120Hz gestures!)
  function desktopToStageFast(dx, dy) {{
    const rx = (dx - liveRect.left) / Math.max(1, liveRect.width);
    const ry = (dy - liveRect.top) / Math.max(1, liveRect.height);
    const bx = mBaseLeft + rx * mBaseW;
    const by = mBaseTop + ry * mBaseH;
    return {{
      x: viewPanX + bx * viewZoom,
      y: viewPanY + by * viewZoom,
    }};
  }}

  function clientToDesktop(clientX, clientY) {{
    if (mBaseW < 10 || mBaseH < 10) refreshStageMetrics();
    const sx = clientX - mStageLeft;
    const sy = clientY - mStageTop;
    const bx = (sx - viewPanX) / Math.max(1, viewZoom);
    const by = (sy - viewPanY) / Math.max(1, viewZoom);
    const rx = Math.max(0, Math.min(1, (bx - mBaseLeft) / Math.max(1, mBaseW)));
    const ry = Math.max(0, Math.min(1, (by - mBaseTop) / Math.max(1, mBaseH)));
    return {{
      x: liveRect.left + Math.min(liveRect.width - 1, Math.round(rx * liveRect.width)),
      y: liveRect.top + Math.min(liveRect.height - 1, Math.round(ry * liveRect.height)),
    }};
  }}

  function pulseCursorHalo() {{
    tvCursor.classList.add('active');
    if (cursorActiveTimer) clearTimeout(cursorActiveTimer);
    cursorActiveTimer = setTimeout(() => tvCursor.classList.remove('active'), 420);
  }}

  function showLongRing(stageX, stageY) {{
    tvLongRing.style.transform = 'translate3d(' + stageX.toFixed(1) + 'px,' + stageY.toFixed(1) + 'px,0)';
    tvLongRing.classList.remove('anim');
    void tvLongRing.offsetWidth;
    tvLongRing.classList.add('show', 'anim');
  }}

  function hideLongRing() {{
    tvLongRing.classList.remove('show', 'anim');
  }}

  function scheduleRaf() {{
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(physicsFrame);
  }}

  function drawPendingVideoFrame() {{
    // Release the cumulative credit only after a draw command, not at decode().
    if (pendingVideoFrame) {{
      const vf = pendingVideoFrame;
      pendingVideoFrame = null;
      const session = videoSession;
      const meta = session && session.pending;
      if (session) session.pending = null;
      try {{
        const dw = vf.displayWidth || vf.codedWidth || h264DecW || 1920;
        const dh = vf.displayHeight || vf.codedHeight || h264DecH || 1080;
        // High 4:4:4 needs no sharpening pass. Its decoded pixels and the
        // negotiated scroll repairs must share a single, persistent surface.
        const drewGl = liveMode === 'h264' && !h264Is444 && renderVideoFrameGl(vf, dw, dh);
        if (!drewGl) {{
          if (glActive) {{
            glActive = false;
            tvGlCanvas.classList.add('hidden');
            tvCanvas.classList.remove('hidden');
          }}
          if (tvCanvas.width !== dw || tvCanvas.height !== dh) {{
            tvCanvas.width = dw;
            tvCanvas.height = dh;
            refreshStageMetrics();
          }}
          tvCtx.drawImage(vf, 0, 0);
        }}
        const pfNow = performance.now();
        lastGlFrameTs = pfNow;
        if (session) session.presented(meta, dw, dh, h264Is444 ? 'H.264 4:4:4' : 'H.264');
        const sampleIv = (roiActive && viewZoom < 1.38) ? 32 : 95;
        if (!_singleSurfaceCrispActive() && (pfNow - lastMotionSampleTs) >= sampleIv) {{
          lastMotionSampleTs = pfNow;
          sampleMotionFromSource(vf);
        }}
      }} catch (err) {{
        if (meta && session) session.corrupt(meta.seq);
      }} finally {{
        vf.close();
      }}
    }}
  }}

  function advanceScroll(dtFactor) {{
    if (Math.abs(scrollVelV) > 0.18 || Math.abs(scrollVelH) > 0.18) {{
      let duration = dtFactor;
      if (touchLab) {{
        // Finish at the same velocity threshold even when only a fraction
        // of the last frame remains. Integrate both axes over that interval.
        const rest = (v, base) => Math.abs(v) <= .18 ? 0 : Math.log(.18 / Math.abs(v)) / Math.log(base);
        duration = Math.min(duration, Math.max(rest(scrollVelV, .935), rest(scrollVelH, .92)));
      }}
      const dampV = Math.pow(.935, duration), dampH = Math.pow(.92, duration);
      const factorV = touchLab ? (1 - dampV) / .065 : dtFactor;
      const factorH = touchLab ? (1 - dampH) / .08 : dtFactor;
      const stepV = scrollVelV * factorV;
      const stepH = scrollVelH * factorH;
      queueFingerScroll(stepV, stepH, touchLab ? momentumTarget : null);
      wheelVisualPos = (wheelVisualPos + stepV * 1.15) % 240;
      // Visibility is already tracked by the toolbar. Avoid mutating
      // hidden styles on every frame or forcing a layout read to check.
      if (tvCapWheelGrooves && stepV && !capsuleFolded &&
          !tvMouseCapsule.classList.contains('hidden')) {{
        tvCapWheelGrooves.style.backgroundPosition = '0 ' + wheelVisualPos.toFixed(1) + 'px';
      }}
      scrollTickAcc += Math.abs(stepV);
      if (!touchLab && scrollTickAcc >= 34) {{
        scrollTickAcc = 0;
        triggerHaptic(4);
      }}
      if (touchLab && duration < dtFactor) return false;
      scrollVelV *= dampV;
      scrollVelH *= dampH;
      return true;
    }}
    scrollVelV = scrollVelH = 0;
    return false;
  }}

  function physicsFrame(rafTs) {{
    rafPending = false;
    const nowFrame = (typeof rafTs === 'number' && rafTs > 0) ? rafTs : performance.now();
    const rawDt = lastPhysicsTs > 0 ? (nowFrame - lastPhysicsTs) : 16.67;
    const dtMs = (rawDt > 120 || rawDt <= 0) ? 16.67 : Math.max(4, Math.min(48, rawDt));
    lastPhysicsTs = nowFrame;
    const dtFactor = touchLab ? Math.max(0, Math.min(rawDt, 48)) / touchFrameMs : dtMs / 16.67;
    if (touchLab && !momentumSession && rawDt > 120) stopTouchMotion();
    let keepRunning = false;

    drawPendingVideoFrame();

    // 1) Spring animation to target zoom/pan (for 1x/2x/3x button or 2-finger double-tap)
    if (animTarget) {{
      const from = animTarget.from;
      if (from) {{
        const elapsed = Math.max(0, performance.now() - animTarget.started);
        const ratio = animTarget.duration ? Math.min(1, elapsed / animTarget.duration) : 1;
        const remaining = Math.pow(1 - ratio, 3);
        viewZoom = animTarget.z + (from.z - animTarget.z) * remaining;
        viewPanX = animTarget.px + (from.px - animTarget.px) * remaining;
        viewPanY = animTarget.py + (from.py - animTarget.py) * remaining;
      }} else {{
        const k = touchLab ? 1 - Math.pow(0.76, dtFactor) : 0.24;
        viewZoom += (animTarget.z - viewZoom) * k;
        viewPanX += (animTarget.px - viewPanX) * k;
        viewPanY += (animTarget.py - viewPanY) * k;
      }}
      viewDirty = true;
      cursorDirty = true;
      if (
        Math.abs(animTarget.z - viewZoom) < 0.008 &&
        Math.abs(animTarget.px - viewPanX) < 0.6 &&
        Math.abs(animTarget.py - viewPanY) < 0.6
      ) {{
        viewZoom = animTarget.z;
        viewPanX = animTarget.px;
        viewPanY = animTarget.py;
        animTarget = null;
        syncToolbarLabels();
        if (viewZoom >= 1.38) scheduleRetinaRoi(120, true);
        else clearRetinaOverlay();
      }} else {{
        keepRunning = true;
      }}
    }}

    // 2) Inertial iOS-style momentum pan decay after releasing 2-finger glide
    if (!animTarget && (Math.abs(velPanX) > 0.35 || Math.abs(velPanY) > 0.35)) {{
      const damp = touchLab ? Math.pow(0.90, dtFactor) : 0.90;
      const travel = touchLab ? (1 - damp) / 0.10 : 1;
      const c = clampPanFor(viewZoom, viewPanX + velPanX * travel, viewPanY + velPanY * travel);
      if (c.px === viewPanX) velPanX = 0;
      if (c.py === viewPanY) velPanY = 0;
      viewZoom = c.z; viewPanX = c.px; viewPanY = c.py;
      velPanX *= damp;
      velPanY *= damp;
      viewDirty = true;
      cursorDirty = true;
      if (Math.abs(velPanX) > 0.35 || Math.abs(velPanY) > 0.35) keepRunning = true;
      else if (viewZoom >= 1.38) scheduleRetinaRoi(120, true);
    }}

    // 3) The touch watchdog and rAF share one scroll integrator.
    if (touchLab ? (momentumSession && advanceTouchFling(nowFrame)) : advanceScroll(dtFactor)) {{
      keepRunning = true;
    }}

    // 4) v64a Client-Side 120Hz Predictive Scroll Micro-Glide (0.0ms visual response on touch scroll before RTT!)
    if (Math.abs(scrollPredY) > 0.15) {{
      scrollPredY *= Math.pow(0.74, dtFactor);
      if (Math.abs(scrollPredY) <= 0.15) scrollPredY = 0;
      viewDirty = true;
      if (scrollPredY !== 0) keepRunning = true;
    }}

    if (viewDirty) {{
      viewDirty = false;
      const c = clampPanFor(viewZoom, viewPanX, viewPanY);
      const moved = (Math.abs(c.z - viewZoom) > 0.001 || Math.abs(c.px - viewPanX) > 0.3 || Math.abs(c.py - viewPanY) > 0.3);
      viewZoom = c.z; viewPanX = c.px; viewPanY = c.py;
      if (roiActive && (moved || animTarget || Math.abs(velPanX) > 0.35 || Math.abs(velPanY) > 0.35)) {{
        clearRetinaOverlay();
      }}
      const effPanY = viewPanY + (viewZoom <= 1.02 ? scrollPredY : 0);
      tvZoomLayer.style.transform = 'translate3d(' + viewPanX.toFixed(1) + 'px,' + effPanY.toFixed(1) + 'px,0) scale(' + viewZoom.toFixed(4) + ')';
    }}

    if (cursorDirty) {{
      cursorDirty = false;
      const pt = desktopToStageFast(cursorX, cursorY);
      tvCursor.style.transform = 'translate3d(' + pt.x.toFixed(1) + 'px,' + pt.y.toFixed(1) + 'px,0)';
    }}

    if (keepRunning) scheduleRaf();
    else lastPhysicsTs = 0;
  }}

  function resetCrystalTiles() {{
    crystalTileState.fill(0);
    crystalTileDirtyTs.fill(0);
    crystalCrispCount = 0;
  }}

  function hasDirtyCrystalTiles() {{
    for (let i = 0; i < CRYSTAL_N; i++) {{
      if (crystalTileState[i] === 2) return true;
    }}
    return false;
  }}

  function invalidateCrystalTile(tx, ty) {{
    if (tx < 0 || tx >= CRYSTAL_COLS || ty < 0 || ty >= CRYSTAL_ROWS) return;
    const ti = ty * CRYSTAL_COLS + tx;
    crystalTileDirtyTs[ti] = performance.now();
    if (crystalTileState[ti] !== 1) {{
      if (roiActive && viewZoom < 1.38) crystalTileState[ti] = 2;
      return;
    }}
    crystalTileState[ti] = 2;
    crystalCrispCount = Math.max(0, crystalCrispCount - 1);
    if (roiActive && viewZoom < 1.38 && tvSharpCanvas.width > 1 && tvSharpCanvas.height > 1) {{
      const dpr = Math.min(3, window.devicePixelRatio || 1);
      const tw = liveRect.width / CRYSTAL_COLS;
      const th = liveRect.height / CRYSTAL_ROWS;
      const rx0 = liveRect.left + tx * tw;
      const ry0 = liveRect.top + ty * th;
      const p0 = desktopToStageFast(rx0, ry0);
      const p1 = desktopToStageFast(rx0 + tw, ry0 + th);
      tvSharpCtx.clearRect(
        Math.floor(p0.x * dpr) - 1,
        Math.floor(p0.y * dpr) - 1,
        Math.ceil((p1.x - p0.x) * dpr) + 2,
        Math.ceil((p1.y - p0.y) * dpr) + 2
      );
      if (crystalCrispCount <= 0) {{
        roiActive = false;
        tvSharpCanvas.classList.add('hidden');
      }}
    }}
  }}

  function invalidateCrystalRect(rx, ry, rw, rh) {{
    if (!roiActive || viewZoom >= 1.38 || liveRect.width < 10 || liveRect.height < 10) return;
    const areaRatio = (rw * rh) / Math.max(1, liveRect.width * liveRect.height);
    if (areaRatio >= 0.48) {{
      videoHighMotion = true;
      stillMotionTicks = 0;
      clearRetinaOverlay();
      return;
    }}
    const tw = liveRect.width / CRYSTAL_COLS;
    const th = liveRect.height / CRYSTAL_ROWS;
    const minTx = Math.max(0, Math.floor((rx - liveRect.left) / tw));
    const maxTx = Math.min(CRYSTAL_COLS - 1, Math.floor((rx + rw - liveRect.left) / tw));
    const minTy = Math.max(0, Math.floor((ry - liveRect.top) / th));
    const maxTy = Math.min(CRYSTAL_ROWS - 1, Math.floor((ry + rh - liveRect.top) / th));
    for (let ty = minTy; ty <= maxTy; ty++) {{
      for (let tx = minTx; tx <= maxTx; tx++) {{
        invalidateCrystalTile(tx, ty);
      }}
    }}
    stillMotionTicks = 0;
    if (!roiTimer) scheduleRetinaRoi(190, true);
  }}

  function invalidateCrystalAroundPoint(dx, dy, rad = 1) {{
    if (!roiActive || viewZoom >= 1.38 || liveRect.width < 10 || liveRect.height < 10) return;
    const rx = Math.max(0, Math.min(0.999, (dx - liveRect.left) / liveRect.width));
    const ry = Math.max(0, Math.min(0.999, (dy - liveRect.top) / liveRect.height));
    const cx = Math.floor(rx * CRYSTAL_COLS);
    const cy = Math.floor(ry * CRYSTAL_ROWS);
    for (let ty = Math.max(0, cy - 1); ty <= Math.min(CRYSTAL_ROWS - 1, cy + 1); ty++) {{
      for (let tx = Math.max(0, cx - rad); tx <= Math.min(CRYSTAL_COLS - 1, cx + rad); tx++) {{
        invalidateCrystalTile(tx, ty);
      }}
    }}
  }}

  function markCrystalTilesForBox(rx, ry, rw, rh) {{
    if (liveRect.width < 10 || liveRect.height < 10) return;
    const tw = liveRect.width / CRYSTAL_COLS;
    const th = liveRect.height / CRYSTAL_ROWS;
    const minTx = Math.max(0, Math.floor((rx - liveRect.left + 2) / tw));
    const maxTx = Math.min(CRYSTAL_COLS - 1, Math.floor((rx + rw - liveRect.left - 2) / tw));
    const minTy = Math.max(0, Math.floor((ry - liveRect.top + 2) / th));
    const maxTy = Math.min(CRYSTAL_ROWS - 1, Math.floor((ry + rh - liveRect.top - 2) / th));
    for (let ty = minTy; ty <= maxTy; ty++) {{
      for (let tx = minTx; tx <= maxTx; tx++) {{
        crystalTileState[ty * CRYSTAL_COLS + tx] = 1;
      }}
    }}
    let cnt = 0;
    for (let i = 0; i < CRYSTAL_N; i++) if (crystalTileState[i] === 1) cnt++;
    crystalCrispCount = cnt;
  }}

  function clearRetinaOverlay() {{
    roiPaintRevision++;
    if (roiTimer) {{ clearTimeout(roiTimer); roiTimer = null; }}
    if (roiAbort) {{ try {{ roiAbort.abort(); }} catch (_) {{}} roiAbort = null; }}
    roiActive = false;
    roiLastHash = '0';
    roiLastBoxKey = '';
    resetCrystalTiles();
    tvSharpCanvas.classList.add('hidden');
    try {{ tvSharpCtx.clearRect(0, 0, tvSharpCanvas.width, tvSharpCanvas.height); }} catch (_) {{}}
    $('btnFloatRetina').classList.toggle('hidden', viewZoom < 1.38);
    $('btnFloatRetina').classList.remove('on');
  }}

  async function renderRetinaBlobAtDpr(blob, rx, ry, rw, rh, snapZ, snapPx, snapPy, isPartial = false) {{
    const revision = ++roiPaintRevision;
    const generation = wsSessionGen;
    const peer = currentPeer;
    const drawAtDpr = (srcImg) => {{
      if (!liveRunning || peer !== currentPeer || generation !== wsSessionGen || revision !== roiPaintRevision) return;
      const allow1x = crystal1xEnabled && !videoHighMotion;
      const allow1xEff = allow1x && !_singleSurfaceCrispActive();
      if ((!retinaZoomEnabled && !allow1xEff) || (viewZoom < 1.35 && !allow1xEff) || twoState || animTarget) return;
      if (Math.abs(viewZoom - snapZ) > 0.01 || Math.abs(viewPanX - snapPx) > 1.5 || Math.abs(viewPanY - snapPy) > 1.5) return;
      if (mBaseW < 10 || mBaseH < 10) refreshStageMetrics();
      const dpr = Math.min(3, window.devicePixelRatio || 1);
      const sw = Math.max(1, Math.round(mStageW * dpr));
      const sh = Math.max(1, Math.round(mStageH * dpr));
      const keepExisting = Boolean(isPartial && roiActive && viewZoom < 1.38 && tvSharpCanvas.width === sw && tvSharpCanvas.height === sh);
      if (tvSharpCanvas.width !== sw || tvSharpCanvas.height !== sh) {{
        tvSharpCanvas.width = sw;
        tvSharpCanvas.height = sh;
      }}
      const p0 = desktopToStageFast(rx, ry);
      const p1 = desktopToStageFast(rx + rw, ry + rh);
      const dx = p0.x * dpr;
      const dy = p0.y * dpr;
      const dw = Math.max(1, (p1.x - p0.x) * dpr);
      const dh = Math.max(1, (p1.y - p0.y) * dpr);
      if (keepExisting) {{
        // Surgical dirty-tile composite: update ONLY the changed patch while 40+ crisp tiles NEVER blink!
        tvSharpCtx.clearRect(Math.floor(dx), Math.floor(dy), Math.ceil(dw), Math.ceil(dh));
      }} else {{
        tvSharpCtx.clearRect(0, 0, sw, sh);
        if (viewZoom < 1.38) resetCrystalTiles();
      }}
      tvSharpCtx.imageSmoothingEnabled = true;
      try {{ tvSharpCtx.imageSmoothingQuality = 'high'; }} catch (_) {{}}
      tvSharpCtx.drawImage(srcImg, dx, dy, dw, dh);
      if (viewZoom < 1.38) markCrystalTilesForBox(rx, ry, rw, rh);
      tvSharpCanvas.classList.remove('hidden');
      roiActive = true;
      syncToolbarLabels();
    }};
    try {{
      if (typeof createImageBitmap === 'function') {{
        const bmp = await createImageBitmap(blob);
        drawAtDpr(bmp);
        if (bmp.close) bmp.close();
      }} else {{
        const u = URL.createObjectURL(blob);
        const im = new Image();
        im.onload = () => {{ drawAtDpr(im); URL.revokeObjectURL(u); }};
        im.onerror = () => URL.revokeObjectURL(u);
        im.src = u;
      }}
    }} catch (_) {{}}
  }}

  function computeVisibleDesktopRoi() {{
    if (mBaseW < 10 || mBaseH < 10 || liveRect.width < 10 || liveRect.height < 10) return null;
    if (viewZoom < 1.38) {{
      // v64a Persistent 48-Tile Dirty-Rect ROI: if most tiles are already crisp 4:4:4, fetch ONLY the settled dirty patch (~10-25 KB)!
      if (roiActive && crystalCrispCount > 0 && crystalCrispCount < CRYSTAL_N) {{
        const now = performance.now();
        let minTx = CRYSTAL_COLS, maxTx = -1, minTy = CRYSTAL_ROWS, maxTy = -1, dCnt = 0;
        for (let ty = 0; ty < CRYSTAL_ROWS; ty++) {{
          for (let tx = 0; tx < CRYSTAL_COLS; tx++) {{
            const ti = ty * CRYSTAL_COLS + tx;
            if (crystalTileState[ti] === 2 && (now - crystalTileDirtyTs[ti]) >= 150) {{
              dCnt++;
              if (tx < minTx) minTx = tx;
              if (tx > maxTx) maxTx = tx;
              if (ty < minTy) minTy = ty;
              if (ty > maxTy) maxTy = ty;
            }}
          }}
        }}
        if (dCnt > 0 && dCnt < 26) {{
          const tw = liveRect.width / CRYSTAL_COLS;
          const th = liveRect.height / CRYSTAL_ROWS;
          const x = Math.max(liveRect.left, Math.floor(liveRect.left + minTx * tw));
          const y = Math.max(liveRect.top, Math.floor(liveRect.top + minTy * th));
          const x2 = Math.min(liveRect.left + liveRect.width, Math.ceil(liveRect.left + (maxTx + 1) * tw));
          const y2 = Math.min(liveRect.top + liveRect.height, Math.ceil(liveRect.top + (maxTy + 1) * th));
          const w = Math.max(32, x2 - x);
          const h = Math.max(32, y2 - y);
          return {{ x, y, w, h, full: false, partial: true }};
        }}
      }}
      // Crystal 1x full-monitor lossless PNG (100% bit-exact text even without zooming!)
      return {{
        x: liveRect.left,
        y: liveRect.top,
        w: Math.min(2560, liveRect.width),
        h: Math.min(1600, liveRect.height),
        full: true,
        partial: false,
      }};
    }}
    const z = Math.max(1.0, viewZoom);
    const bx0 = (0 - viewPanX) / z;
    const by0 = (0 - viewPanY) / z;
    const bx1 = (mStageW - viewPanX) / z;
    const by1 = (mStageH - viewPanY) / z;
    let rx0 = (bx0 - mBaseLeft) / mBaseW;
    let ry0 = (by0 - mBaseTop) / mBaseH;
    let rx1 = (bx1 - mBaseLeft) / mBaseW;
    let ry1 = (by1 - mBaseTop) / mBaseH;
    const padX = (rx1 - rx0) * 0.06;
    const padY = (ry1 - ry0) * 0.06;
    rx0 = Math.max(0, Math.min(1, rx0 - padX));
    ry0 = Math.max(0, Math.min(1, ry0 - padY));
    rx1 = Math.max(0, Math.min(1, rx1 + padX));
    ry1 = Math.max(0, Math.min(1, ry1 + padY));
    let x = Math.round(liveRect.left + rx0 * liveRect.width);
    let y = Math.round(liveRect.top + ry0 * liveRect.height);
    let w = Math.max(64, Math.round((rx1 - rx0) * liveRect.width));
    let h = Math.max(64, Math.round((ry1 - ry0) * liveRect.height));
    if (w > 1120) {{ x += Math.round((w - 1120) / 2); w = 1120; }}
    if (h > 1120) {{ y += Math.round((h - 1120) / 2); h = 1120; }}
    x = Math.max(liveRect.left, Math.min(liveRect.left + liveRect.width - 32, x));
    y = Math.max(liveRect.top, Math.min(liveRect.top + liveRect.height - 32, y));
    w = Math.min(w, liveRect.left + liveRect.width - x);
    h = Math.min(h, liveRect.top + liveRect.height - y);
    if (w < 32 || h < 32) return null;
    return {{ x, y, w, h, full: false }};
  }}

  function _singleSurfaceCrispActive() {{
    // High 4:4:4 and tile updates share one canvas. Avoid a second 1x
    // overlay that can hide scrolling underneath an old, async ROI.
    if (liveMode === 'ws') return true;
    if (liveMode !== 'h264') return false;
    if (h264Is444 || videoSession?.desktopBase) return true;
    // At fit scale the phone can already have more source samples than
    // physical display pixels. Do not poll a second full desktop over HTTP
    // in that case. Zoomed regions still use the dedicated detail path.
    if (!videoSession?.tiles420 || viewZoom >= 1.38 || mBaseW < 1 || mBaseH < 1) return false;
    const scale = viewZoom * (window.devicePixelRatio || 1);
    return 1.25 * mBaseW * scale <= h264DecW && 1.25 * mBaseH * scale <= h264DecH;
  }}

  async function requestRetinaRoi(force = false) {{
    const isZoomed = viewZoom >= 1.38;
    const want1x = !isZoomed && crystal1xEnabled && !_singleSurfaceCrispActive() && !videoHighMotion && (Date.now() - lastLocalInputTs) >= 180;
    if (!liveRunning || twoState || animTarget) return;
    if (liveMode === 'h264' && lastGlFrameTs <= 0) return;
    if (isZoomed && !retinaZoomEnabled) return;
    if (!isZoomed && !want1x) return;
    if (roiInFlight && !force) return;
    const roi = computeVisibleDesktopRoi();
    if (!roi) return;
    if (roiUseWsForPeer === currentPeer || rtcUnsupportedPeers.has(currentPeer)) {{
      roiUseWsForPeer = currentPeer;
      if (roi.w <= 2560 && roi.h <= 1600 && _liveWsOpen()) {{
        _roiDv.setInt16(1, Math.max(-32768, Math.min(32767, roi.x)), false);
        _roiDv.setInt16(3, Math.max(-32768, Math.min(32767, roi.y)), false);
        _roiDv.setUint16(5, roi.w & 0xFFFF, false);
        _roiDv.setUint16(7, roi.h & 0xFFFF, false);
        _roiDv.setUint8(9, force ? 1 : 0);
        liveWs.send(_roiBuf);
      }}
      return;
    }}
    const boxKey = roi.x + ',' + roi.y + ',' + roi.w + ',' + roi.h + ':' + (roi.full ? 'F' : (roi.partial ? 'P' : 'Z'));
    if (roiInFlight && roi.full && boxKey === roiLastBoxKey) return;
    const prevParam = (force || roi.partial || boxKey !== roiLastBoxKey) ? '0' : roiLastHash;
    const snapZ = viewZoom, snapPx = viewPanX, snapPy = viewPanY;
    if (roiAbort) {{ try {{ roiAbort.abort(); }} catch (_) {{}} }}
    const ctrl = new AbortController();
    roiAbort = ctrl;
    roiInFlight = true;
    try {{
      const url = '/remote/roi?peer=' + encodeURIComponent(currentPeer)
        + '&x=' + roi.x + '&y=' + roi.y + '&w=' + roi.w + '&h=' + roi.h
        + (roi.full ? '&full=1' : '&full=0')
        + '&prev=' + encodeURIComponent(prevParam) + '&_=' + Date.now();
      const res = await fetch(url, {{ cache: 'no-store', signal: ctrl.signal }});
      if (ctrl.signal.aborted || roiAbort !== ctrl) return;
      if (res.status === 204) {{
        if (res.headers.get('X-Chimera-Roi-Fallback') === 'ws') {{
          roiUseWsForPeer = currentPeer;
          if (roi.w <= 2560 && roi.h <= 1600 && _liveWsOpen()) {{
            _roiDv.setInt16(1, Math.max(-32768, Math.min(32767, roi.x)), false);
            _roiDv.setInt16(3, Math.max(-32768, Math.min(32767, roi.y)), false);
            _roiDv.setUint16(5, roi.w & 0xFFFF, false);
            _roiDv.setUint16(7, roi.h & 0xFFFF, false);
            _roiDv.setUint8(9, force ? 1 : 0);
            liveWs.send(_roiBuf);
          }}
        }}
        return;
      }}
      if (!res.ok) return;
      const boxHdr = (res.headers.get('X-Chimera-Roi-Box') || '').split(',').map(Number);
      const ax = (boxHdr.length === 4 && Number.isFinite(boxHdr[0])) ? boxHdr[0] : roi.x;
      const ay = (boxHdr.length === 4 && Number.isFinite(boxHdr[1])) ? boxHdr[1] : roi.y;
      const aw = (boxHdr.length === 4 && boxHdr[2] > 0) ? boxHdr[2] : roi.w;
      const ah = (boxHdr.length === 4 && boxHdr[3] > 0) ? boxHdr[3] : roi.h;
      roiLastHash = res.headers.get('X-Chimera-Roi-Hash') || '0';
      roiLastBoxKey = boxKey;
      const blob = await res.blob();
      if (ctrl.signal.aborted || roiAbort !== ctrl) return;
      await renderRetinaBlobAtDpr(blob, ax, ay, aw, ah, snapZ, snapPx, snapPy, Boolean(roi.partial));
    }} catch (_) {{
    }} finally {{
      roiInFlight = false;
      if (roiAbort === ctrl) roiAbort = null;
    }}
  }}

  function scheduleRetinaRoi(delayMs = 170, force = false) {{
    if (roiTimer) {{ clearTimeout(roiTimer); roiTimer = null; }}
    const allow = (viewZoom >= 1.38 && retinaZoomEnabled) || (viewZoom < 1.38 && crystal1xEnabled && !_singleSurfaceCrispActive() && !videoHighMotion);
    if (!allow) {{
      clearRetinaOverlay();
      return;
    }}
    roiTimer = setTimeout(() => {{
      roiTimer = null;
      requestRetinaRoi(force);
    }}, delayMs);
  }}

  function setZoomTarget(target) {{
    if (touchLab) {{
      // A zoom is a bounded local transition. It should finish on the next
      // presented frame after its deadline even if rendering was suspended.
      // Scroll and drag momentum retain their separate braking rules.
      target.from = {{z: viewZoom, px: viewPanX, py: viewPanY}};
      target.started = performance.now();
      target.duration = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 240;
    }}
    animTarget = target;
    scheduleRaf();
  }}

  function resetZoom(smooth = true) {{
    velPanX = 0; velPanY = 0;
    clearRetinaOverlay();
    if (smooth) {{
      setZoomTarget({{ z: 1.0, px: 0, py: 0 }});
    }} else {{
      animTarget = null;
      viewZoom = 1.0; viewPanX = 0; viewPanY = 0;
      viewDirty = true; cursorDirty = true;
      scheduleRaf();
      syncToolbarLabels();
    }}
  }}

  function zoomAroundStagePoint(newZoom, stageX, stageY, smooth = false) {{
    velPanX = 0; velPanY = 0;
    const z = Math.max(1.0, Math.min(5.0, newZoom));
    if (z <= 1.01) {{ resetZoom(smooth); return; }}
    const ratio = z / Math.max(1.0, viewZoom);
    const c = clampPanFor(z, stageX - (stageX - viewPanX) * ratio, stageY - (stageY - viewPanY) * ratio);
    if (smooth) {{
      setZoomTarget(c);
    }} else {{
      animTarget = null;
      viewZoom = c.z; viewPanX = c.px; viewPanY = c.py;
      viewDirty = true; cursorDirty = true;
      scheduleRaf();
      if (viewZoom >= 1.38) scheduleRetinaRoi(160, true);
      else clearRetinaOverlay();
    }}
  }}

  function edgePanForCursor() {{
    if (viewZoom <= 1.04) return;
    const pt = desktopToStageFast(cursorX, cursorY);
    const mx = mStageW * 0.14;
    const my = mStageH * 0.14;
    let dx = 0, dy = 0;
    if (pt.x < mx) dx = (mx - pt.x) * 0.42;
    else if (pt.x > mStageW - mx) dx = -(pt.x - (mStageW - mx)) * 0.42;
    if (pt.y < my) dy = (my - pt.y) * 0.42;
    else if (pt.y > mStageH - my) dy = -(pt.y - (mStageH - my)) * 0.42;
    if (dx !== 0 || dy !== 0) {{
      const c = clampPanFor(viewZoom, viewPanX + dx, viewPanY + dy);
      viewPanX = c.px; viewPanY = c.py;
      if (roiActive) clearRetinaOverlay();
      viewDirty = true; cursorDirty = true;
      scheduleRaf();
      if (viewZoom >= 1.38) scheduleRetinaRoi(180, true);
    }}
  }}

  function parseQuality() {{
    const mon = $('liveMonitor').value || '1';
    const parts = ($('liveQuality').value || '1920:60:12000').split(':');
    let w = Number(parts[0]) || 1920;
    const fps = Number(parts[1]) || 60;
    const br = Number(parts[2]) || 12000;
    if (mon === '0' && w < 2560 && br >= 5000) w = 2560;
    const q = br >= 8000 ? 90 : (br >= 4500 ? 82 : (br >= 3000 ? 74 : 64));
    const sub = q >= 72 ? '0' : '1';
    return {{ w, fps, br, q, sub }};
  }}

  function parseRectHeader(hdr) {{
    if (!hdr) return;
    const a = hdr.split(',').map(Number);
    if (a.length === 4 && a.every(Number.isFinite) && a[2] > 0 && a[3] > 0) {{
      liveRect = {{ left: a[0], top: a[1], width: a[2], height: a[3] }};
    }}
  }}

  function parseCursorHeader(hdr) {{
    if (!hdr || (Date.now() - lastLocalInputTs) < 550) return;
    const a = hdr.split(',').map(Number);
    if (a.length === 2 && a.every(Number.isFinite)) {{
      cursorX = a[0]; cursorY = a[1];
      cursorDirty = true; scheduleRaf();
    }}
  }}

  function updateMonitorOptions(monCount) {{
    if (!Number.isFinite(monCount) || monCount < 1 || monCount === liveMonitors) return;
    liveMonitors = monCount;
    const selMon = $('liveMonitor');
    const curVal = selMon.value;
    selMon.innerHTML = '';
    for (let i = 1; i <= monCount; i++) {{
      const o = document.createElement('option');
      o.value = String(i);
      o.textContent = 'Màn ' + i;
      selMon.appendChild(o);
    }}
    if (monCount > 1) {{
      const oAll = document.createElement('option');
      oAll.value = '0';
      oAll.textContent = 'Cả ' + monCount + ' màn';
      selMon.appendChild(oAll);
    }}
    selMon.value = Array.from(selMon.options).some(o => o.value === curVal) ? curVal : '1';
    syncToolbarLabels();
  }}

  function closeH264Decoder() {{
    if (videoSession) videoSession.clearDecoder();
    h264GotKey = false;
    h264Is444 = false;
    videoSession?.disposePrepared();
    h264DecW = 0; h264DecH = 0; h264ActiveConfig = null;
    if (pendingVideoFrame) {{
      try {{ pendingVideoFrame.close(); }} catch (_) {{}}
      pendingVideoFrame = null;
    }}
    if (h264Decoder) {{
      try {{ h264Decoder.close(); }} catch (_) {{}}
      h264Decoder = null;
    }}
  }}

  // v64a PHANTOM-SURFACE 48-Tile (8x6) Zero-Blink Motion Radar:
  // Only invalidates the exact 1/48th tiles that actually moved (typing/spinner/cursor),
  // keeping 90% of the screen permanently 4:4:4 lossless — NEVER blinks the whole desktop!
  function _advanceStillMotionTick() {{
    stillMotionTicks++;
    if (stillMotionTicks >= 3) {{
      const wasMotion = videoHighMotion;
      videoHighMotion = false;
      if (crystal1xEnabled && !_singleSurfaceCrispActive() && viewZoom < 1.38 && !twoState && !animTarget && (Date.now() - lastLocalInputTs) >= 240) {{
        if (!roiActive || wasMotion || hasDirtyCrystalTiles()) requestRetinaRoi(true);
      }}
    }}
  }}

  function sampleMotionFromSource(src) {{
    if (!liveRunning || !_motionCtx || !src) return;
    try {{
      const MW = 64, MH = 36;
      _motionCtx.drawImage(src, 0, 0, MW, MH);
      const cur = _motionCtx.getImageData(0, 0, MW, MH).data;
      if (_motionPrev && _motionPrev.length === cur.length) {{
        const activeOverlay = Boolean(roiActive && viewZoom < 1.38);
        let dirtyTiles = 0;
        let maxTileMad = 0;
        let changedPx = 0;
        for (let ty = 0; ty < CRYSTAL_ROWS; ty++) {{
          for (let tx = 0; tx < CRYSTAL_COLS; tx++) {{
            let tSum = 0;
            let tChanged = 0;
            for (let py = ty * 6; py < ty * 6 + 6; py++) {{
              const rowOff = py * MW;
              for (let px = tx * 8; px < tx * 8 + 8; px++) {{
                const idx = (rowOff + px) * 4;
                const d = (Math.abs(cur[idx] - _motionPrev[idx]) + Math.abs(cur[idx + 1] - _motionPrev[idx + 1]) + Math.abs(cur[idx + 2] - _motionPrev[idx + 2])) / 3;
                if (d > 4) tSum += d;
                if (d > 14) {{ changedPx++; tChanged++; }}
              }}
            }}
            const tMad = tSum / 48;
            if (tMad > maxTileMad) maxTileMad = tMad;
            if (tMad > 5.2 || tChanged >= 3) {{
              dirtyTiles++;
              if (activeOverlay) invalidateCrystalTile(tx, ty);
            }}
          }}
        }}
        if (dirtyTiles >= 22 || (maxTileMad > 12.0 && changedPx >= 180)) {{
          // True full-screen motion (video playback / full-page scroll) -> yield cleanly to 60-120FPS video
          videoHighMotion = true;
          stillMotionTicks = 0;
          if (activeOverlay) clearRetinaOverlay();
        }} else if (dirtyTiles > 0) {{
          // Localized motion (typing / chat streaming / spinner) -> ONLY those tiles fade to video; rest stays 4:4:4!
          videoHighMotion = false;
          stillMotionTicks = 0;
          if (activeOverlay && !roiTimer) scheduleRetinaRoi(220, true);
        }} else {{
          _advanceStillMotionTick();
        }}
      }}
      _motionPrev = new Uint8ClampedArray(cur);
    }} catch (_) {{}}
  }}

  function sampleVideoMotion() {{
    if (!liveRunning || !_motionCtx || _singleSurfaceCrispActive()) return;
    if (liveMode === 'h264' && glActive) {{
      // WebGL2 preserves the last displayed frame; active VideoFrames are sampled inside physicsFrame().
      // When PipeWire/DXGI sends no new frame for >=200ms, the remote desktop is genuinely static.
      if (lastGlFrameTs > 0 && (performance.now() - lastGlFrameTs) >= 200) {{
        _advanceStillMotionTick();
      }}
      return;
    }}
    let src = null;
    if (liveMode === 'rtc' && tvVideo.videoWidth > 0 && tvVideo.readyState >= 2) src = tvVideo;
    else if (tvCanvas.width > 0) src = tvCanvas;
    if (!src) return;
    sampleMotionFromSource(src);
  }}

  function closeRtcStream() {{
    rtcConnected = false;
    videoHighMotion = false;
    stillMotionTicks = 0;
    _motionPrev = null;
    if (motionTimer) {{ clearInterval(motionTimer); motionTimer = null; }}
    if (rtcStatsTimer) {{ clearInterval(rtcStatsTimer); rtcStatsTimer = null; }}
    if (rtcFallbackTimer) {{ clearTimeout(rtcFallbackTimer); rtcFallbackTimer = null; }}
    if (rtcInputDc) {{ try {{ rtcInputDc.close(); }} catch (_) {{}} rtcInputDc = null; }}
    if (rtcCtrlDc) {{ try {{ rtcCtrlDc.close(); }} catch (_) {{}} rtcCtrlDc = null; }}
    if (rtcPc) {{ try {{ rtcPc.close(); }} catch (_) {{}} rtcPc = null; }}
    try {{ tvVideo.pause(); tvVideo.srcObject = null; }} catch (_) {{}}
  }}

  function stopLive() {{
    if (touchLab) {{
      stopTouchSession();
      setAxisSocket(null);
    }}
    cancelMobileKeyboard();
    liveRunning = false;
    ++wsSessionGen;
    resetVideoSession();
    clearPcTypeBuffer();
    if (dragLocked) {{
      dragLocked = false;
      tvCursor.classList.remove('dragging');
      if ($('btnDockDrag')) $('btnDockDrag').classList.remove('held');
      if ($('btnCapHold')) $('btnCapHold').classList.remove('held-drag');
    }}
    if (wsMoveTailTimer) {{ clearTimeout(wsMoveTailTimer); wsMoveTailTimer = null; }}
    if (smoothScrTimer) {{ clearTimeout(smoothScrTimer); smoothScrTimer = null; }}
    smoothScrAccV = 0; smoothScrAccH = 0; smoothScrPt = null;
    lastGlFrameTs = 0;
    lastMotionSampleTs = 0;
    stopClipSyncSession(true);
    roiUseWsForPeer = '';
    closeRtcStream();
    stopAudioStream();
    if (smartCtxTimer) {{ clearInterval(smartCtxTimer); smartCtxTimer = null; }}
    if (motionTimer) {{ clearInterval(motionTimer); motionTimer = null; }}
    _motionPrev = null; videoHighMotion = false; stillMotionTicks = 0;
    if (wsPingTimer) {{ clearInterval(wsPingTimer); wsPingTimer = null; }}
    if (roiRefreshIv) {{ clearInterval(roiRefreshIv); roiRefreshIv = null; }}
    clearRetinaOverlay();
    if (tvSnapBox) tvSnapBox.classList.add('hidden');
    if (wsReconnectTimer) {{ clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }}
    if (liveWs) {{ try {{ liveWs.close(); }} catch (_) {{}} liveWs = null; }}
    closeH264Decoder();
    if (liveAbort) {{ try {{ liveAbort.abort(); }} catch (_) {{}} liveAbort = null; }}
    // liveMode may already have been changed by the stream picker.
    tvImg.removeAttribute('src');
    if (liveBlobUrl) {{
      URL.revokeObjectURL(liveBlobUrl);
      liveBlobUrl = '';
    }}
    $('btnLiveToggle').textContent = '▶ Live';
    $('btnLiveToggle').classList.remove('on');
    $('btnLiveToggle').setAttribute('aria-label', 'Tiếp tục xem màn hình');
    if (pausedByUser) $('tvFloatStat').textContent = 'Đã tạm dừng';
  }}

  // --- Unified Direct P2P UDP WebRTC DataChannel + WebSocket Binary Transport ---
  const _btnToIdx = (b) => (b === 'right' ? 2 : (b === 'middle' ? 1 : 0));
  const _rtcInReady = () => Boolean(rtcInputDc && rtcInputDc.readyState === 'open');
  const _rtcCtrlReady = () => Boolean(rtcCtrlDc && rtcCtrlDc.readyState === 'open');
  const _wsReady = () => Boolean((liveWs && liveWs.readyState === 1) || _rtcCtrlReady() || _rtcInReady());

  function _sendFastBin(buf, unordered = false, expectFrame = false) {{
    if (unordered && _rtcInReady()) {{ rtcInputDc.send(buf); return true; }}
    if (_rtcCtrlReady()) {{ rtcCtrlDc.send(buf); return true; }}
    if (liveWs && liveWs.readyState === 1) {{
      liveWs.send(buf);
      if (expectFrame) videoSession?.expectInputFrame(new DataView(buf).getUint8(0) === 0x10);
      return true;
    }}
    return false;
  }}

  function wsSendMoveBin(x, y) {{
    if (viewOnlyMode || !_wsReady()) return false;
    _moveDv.setInt16(1, Math.max(-32768, Math.min(32767, Math.round(x))), false);
    _moveDv.setInt16(3, Math.max(-32768, Math.min(32767, Math.round(y))), false);
    return _sendFastBin(_moveBuf, true);
  }}

  function wsSendBtnBin(btn, isDown, x, y) {{
    if (viewOnlyMode || !_wsReady()) return false;
    const buf = new ArrayBuffer(7);
    const dv = new DataView(buf);
    dv.setUint8(0, 0x02);
    dv.setUint8(1, _btnToIdx(btn));
    dv.setUint8(2, isDown ? 1 : 0);
    dv.setInt16(3, Math.max(-32768, Math.min(32767, Math.round(x))), false);
    dv.setInt16(5, Math.max(-32768, Math.min(32767, Math.round(y))), false);
    return _sendFastBin(buf, false, true);
  }}

  function wsSendClickBin(btn, isDbl, x, y) {{
    if (viewOnlyMode || !_wsReady()) return false;
    const buf = new ArrayBuffer(7);
    const dv = new DataView(buf);
    dv.setUint8(0, 0x03);
    dv.setUint8(1, _btnToIdx(btn));
    dv.setUint8(2, isDbl ? 1 : 0);
    dv.setInt16(3, Math.max(-32768, Math.min(32767, Math.round(x))), false);
    dv.setInt16(5, Math.max(-32768, Math.min(32767, Math.round(y))), false);
    return _sendFastBin(buf, false, true);
  }}

  function wsSendScrollBin(dx, dy, pt, unordered = false) {{
    if (viewOnlyMode || !_wsReady()) return false;
    _scrollDv.setInt16(1, Math.max(-32768, Math.min(32767, Math.round(dx))), false);
    _scrollDv.setInt16(3, Math.max(-32768, Math.min(32767, Math.round(dy))), false);
    _scrollDv.setInt16(5, pt ? Math.max(-32767, Math.min(32767, Math.round(pt.x))) : -32768, false);
    _scrollDv.setInt16(7, pt ? Math.max(-32767, Math.min(32767, Math.round(pt.y))) : -32768, false);
    return _sendFastBin(_scrollBuf, unordered);
  }}

  function wsSendJsonTagged(tag, obj) {{
    if (viewOnlyMode && tag === 0x10) return false;
    if (!_wsReady()) return false;
    const enc = new TextEncoder().encode(JSON.stringify(obj));
    const out = new Uint8Array(1 + enc.length);
    out[0] = tag;
    out.set(enc, 1);
    const expectFrame = tag === 0x10 && (obj.op === 'type_text' || obj.op === 'hotkey');
    return _sendFastBin(out.buffer, false, expectFrame);
  }}

  // --- Bidirectional Dual-Machine Clipboard Sync (Dedicated WS 0x17 + Native Local Loopback / Browser API) ---
  const _liveWsOpen = () => Boolean(liveWs && liveWs.readyState === 1);

  function wsSendClipJson(obj) {{
    if (!_liveWsOpen()) return false;
    if (viewOnlyMode && !(obj.type === 'enable' && obj.enabled === false)) return false;
    const enc = new TextEncoder().encode(JSON.stringify(obj));
    const out = new Uint8Array(1 + enc.length);
    out[0] = 0x17;
    out.set(enc, 1);
    try {{
      liveWs.send(out.buffer);
      return true;
    }} catch (_) {{
      return false;
    }}
  }}

  function isLocalController() {{
    const host = String(location.hostname || '').toLowerCase();
    const isLoopback = (host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]');
    if (!isLoopback) return false;
    const hub = String(CFG.hubName || '').trim().toLowerCase();
    const peer = String(currentPeer || '').trim().toLowerCase();
    if (!hub || !peer || hub === peer) return false;
    const ua = String(navigator.userAgent || '').toLowerCase();
    const hostOs = String(CFG.hostOs || '').toLowerCase();
    if (hostOs === 'windows') return ua.includes('windows');
    if (hostOs === 'linux') return ua.includes('linux') && !ua.includes('android');
    return false;
  }}

  function cancelPendingClipAcks(reason = 'reset') {{
    clipPendingAcks.forEach((entry) => {{
      try {{ clearTimeout(entry.timer); }} catch (_) {{}}
      try {{ entry.resolve({{ ok: false, error: reason }}); }} catch (_) {{}}
    }});
    clipPendingAcks.clear();
  }}

  function stopClipSyncSession(notifyRemote = false) {{
    clipSessionGen++;
    if (localClipPollTimer) {{ clearInterval(localClipPollTimer); localClipPollTimer = null; }}
    localClipPollBusy = false;
    pasteSyncBusy = false;
    lastRemoteClipTs = 0;
    localClipSeq = -1;
    lastSyncedClipHash = '';
    remoteClipDirtyByTypeText = false;
    cancelPendingClipAcks('session_stopped');
    pendingLocalCopyObj = null;
    if ($('btnClipCopyChip')) $('btnClipCopyChip').classList.add('hidden');
    if (notifyRemote && _liveWsOpen()) {{
      wsSendClipJson({{ type: 'enable', enabled: false }});
    }}
  }}

  async function startClipSyncSession() {{
    stopClipSyncSession(false);
    if (viewOnlyMode || !liveRunning || activeTab !== 'live') return;
    const gen = clipSessionGen;
    if (!clipSyncEnabled) {{
      if (_liveWsOpen()) wsSendClipJson({{ type: 'enable', enabled: false }});
      return;
    }}
    if (_liveWsOpen()) {{
      wsSendClipJson({{ type: 'enable', enabled: true }});
    }}
    if (!isLocalController()) return;
    try {{
      const base = await rcCallLocal('clipboard_poll', {{ last_seq: -1, last_hash: '', baseline_only: true, include_image: true }}, 4500);
      if (gen !== clipSessionGen || !liveRunning || !clipSyncEnabled) return;
      if (base && base.ok) {{
        if (typeof base.seq === 'number' && base.seq >= 0) localClipSeq = base.seq;
        if (base.sha256) lastSyncedClipHash = String(base.sha256);
      }}
    }} catch (_) {{}}
    if (gen !== clipSessionGen || !liveRunning || !clipSyncEnabled) return;
    if (localClipPollTimer) clearInterval(localClipPollTimer);
    localClipPollTimer = setInterval(() => {{
      if (document.visibilityState === 'visible' && activeTab === 'live' && liveRunning && clipSyncEnabled) {{
        pollLocalClipAndPush(false, 0);
      }}
    }}, 500);
  }}

  function setClipSyncEnabled(on) {{
    if (viewOnlyMode) return;
    clipSyncEnabled = Boolean(on);
    try {{ localStorage.setItem('ch_tv_clipsync', clipSyncEnabled ? '1' : '0'); }} catch (_) {{}}
    syncToolbarLabels();
    if (liveRunning && activeTab === 'live') {{
      if (clipSyncEnabled) {{
        startClipSyncSession();
        setToast('📋 Đã BẬT đồng bộ Clipboard 2 chiều', 'ok');
      }} else {{
        stopClipSyncSession(true);
        setToast('📋 Đã TẮT đồng bộ Clipboard 2 chiều', '');
      }}
    }}
  }}

  function b64ToPngBlob(b64) {{
    const bin = atob(b64);
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return new Blob([u8], {{ type: 'image/png' }});
  }}

  async function blobToPngBase64(blob) {{
    if (!blob) return null;
    if (blob.type === 'image/png' && blob.size > 0 && blob.size <= 3500000) {{
      const ab = await blob.arrayBuffer();
      const u8 = new Uint8Array(ab);
      let bin = '';
      for (let i = 0; i < u8.length; i += 8192) {{
        bin += String.fromCharCode.apply(null, u8.subarray(i, i + 8192));
      }}
      return {{ data_b64: btoa(bin), bytes: u8.length }};
    }}
    const url = URL.createObjectURL(blob);
    try {{
      const im = await new Promise((res, rej) => {{
        const el = new Image();
        el.onload = () => res(el);
        el.onerror = rej;
        el.src = url;
      }});
      const maxDim = 2048;
      const scale = Math.min(1, maxDim / Math.max(1, im.naturalWidth, im.naturalHeight));
      const tw = Math.max(1, Math.round(im.naturalWidth * scale));
      const th = Math.max(1, Math.round(im.naturalHeight * scale));
      const cv = document.createElement('canvas');
      cv.width = tw; cv.height = th;
      cv.getContext('2d').drawImage(im, 0, 0, tw, th);
      const dataUrl = cv.toDataURL('image/png');
      const b64 = (dataUrl.split(',')[1] || '');
      const approx = Math.round(b64.length * 0.75);
      if (!b64 || approx > 3500000) return null;
      return {{ data_b64: b64, bytes: approx }};
    }} finally {{
      URL.revokeObjectURL(url);
    }}
  }}

  async function pushClipToRemote(item, waitAckMs = 0) {{
    if (viewOnlyMode || !item || !liveRunning) return {{ ok: false, error: 'blocked' }};
    const gen = clipSessionGen;
    const kind = item.kind === 'image' ? 'image' : 'text';
    if (_liveWsOpen() && clipSyncEnabled) {{
      const reqId = ++clipAckSeq;
      const msg = {{ type: 'set', id: reqId, kind, sha256: item.sha256 || '' }};
      if (kind === 'text') msg.text = String(item.text || '');
      else msg.data_b64 = String(item.data_b64 || '');
      const timeoutMs = waitAckMs > 0 ? waitAckMs : 2500;
      const ackPromise = new Promise((resolve) => {{
        const timer = setTimeout(() => {{
          clipPendingAcks.delete(reqId);
          resolve({{ ok: false, error: 'ack_timeout' }});
        }}, timeoutMs);
        clipPendingAcks.set(reqId, {{ resolve, timer }});
      }});
      if (wsSendClipJson(msg)) {{
        const onAck = (ack) => {{
          if (gen === clipSessionGen && ack && ack.ok) {{
            const digest = String(ack.sha256 || item.sha256 || '');
            if (digest) lastSyncedClipHash = digest;
            remoteClipDirtyByTypeText = false;
          }}
          return ack;
        }};
        if (waitAckMs <= 0) {{
          ackPromise.then(onAck);
          return {{ ok: true, pending: true }};
        }}
        const ack = onAck(await ackPromise);
        if (ack && ack.ok) return ack;
        if (ack && ack.error === 'clip_sync_disabled') return ack;
      }} else {{
        const pending = clipPendingAcks.get(reqId);
        if (pending) {{ clearTimeout(pending.timer); clipPendingAcks.delete(reqId); }}
      }}
    }}
    // A cancelled WS acknowledgement must never fall back to an HTTP
    // write after a view lock, monitor change or peer switch.
    if (gen !== clipSessionGen || viewOnlyMode || !liveRunning) return {{ ok: false, stale: true }};
    try {{
      const r = (kind === 'image')
        ? await rcCall('clipboard_set_image', {{ data_b64: String(item.data_b64 || ''), auto_paste: false }}, 12000)
        : await rcCall('clipboard_set', {{ text: String(item.text || ''), auto_paste: false }}, 8000);
      if (gen === clipSessionGen && r && r.ok) {{
        const digest = String(r.sha256 || item.sha256 || '');
        if (digest) lastSyncedClipHash = digest;
        remoteClipDirtyByTypeText = false;
      }}
      return r || {{ ok: false, error: 'clipboard_set_failed' }};
    }} catch (err) {{
      return {{ ok: false, error: (err && err.message) || 'clipboard_set_error' }};
    }}
  }}

  async function pollLocalClipAndPush(forcePush = false, waitAckMs = 0) {{
    if (!isLocalController() || !clipSyncEnabled || !liveRunning || viewOnlyMode) {{
      return {{ ok: false, skipped: true }};
    }}
    const gen = clipSessionGen;
    if (localClipPollBusy) {{
      if (!forcePush) return {{ ok: false, busy: true }};
      const t0 = Date.now();
      while (localClipPollBusy && (Date.now() - t0) < 250) {{
        await new Promise((r) => setTimeout(r, 25));
      }}
      if (localClipPollBusy) return {{ ok: false, busy: true }};
    }}
    if (gen !== clipSessionGen || viewOnlyMode || !liveRunning) return {{ ok: false, stale: true }};
    localClipPollBusy = true;
    try {{
      const reqSeq = forcePush ? -1 : localClipSeq;
      const reqHash = (forcePush && remoteClipDirtyByTypeText) ? '' : lastSyncedClipHash;
      const r = await rcCallLocal('clipboard_poll', {{
        last_seq: reqSeq,
        last_hash: reqHash,
        include_image: true,
        baseline_only: false,
      }}, 4500);
      if (gen !== clipSessionGen || !liveRunning || !clipSyncEnabled) return {{ ok: false, stale: true }};
      if (!r || !r.ok) return {{ ok: false, error: (r && r.error) || 'local_poll_failed' }};
      if (typeof r.seq === 'number' && r.seq >= 0) localClipSeq = r.seq;
      if (!r.changed) return {{ ok: true, changed: false, kind: r.kind || 'unchanged' }};
      if (r.kind === 'text' && r.text) {{
        return await pushClipToRemote({{ kind: 'text', text: r.text, sha256: r.sha256 || '' }}, waitAckMs);
      }}
      if (r.kind === 'image' && r.data_b64) {{
        return await pushClipToRemote({{ kind: 'image', data_b64: r.data_b64, bytes: r.bytes || 0, sha256: r.sha256 || '' }}, waitAckMs);
      }}
      return {{ ok: true, changed: false }};
    }} catch (err) {{
      return {{ ok: false, error: (err && err.message) || 'local_poll_error' }};
    }} finally {{
      if (gen === clipSessionGen) localClipPollBusy = false;
    }}
  }}

  async function applyRemoteClipLocally(msg) {{
    if (viewOnlyMode || !clipSyncEnabled || !liveRunning || !msg) return;
    const kind = msg.kind === 'image' ? 'image' : 'text';
    const sha = String(msg.sha256 || '');
    if (sha && sha === lastSyncedClipHash) return;
    lastRemoteClipTs = Date.now();
    const gen = clipSessionGen;
    if (isLocalController()) {{
      try {{
        const r = (kind === 'image')
          ? await rcCallLocal('clipboard_set_image', {{ data_b64: String(msg.data_b64 || ''), auto_paste: false }}, 12000)
          : await rcCallLocal('clipboard_set', {{ text: String(msg.text || ''), auto_paste: false }}, 6000);
        if (gen !== clipSessionGen) return;
        if (r && r.ok) {{
          if (typeof r.seq === 'number' && r.seq >= 0) localClipSeq = r.seq;
          lastSyncedClipHash = String(r.sha256 || sha || '');
          remoteClipDirtyByTypeText = false;
          showImeBadge(
            kind === 'image'
              ? ('📋 Nhận ảnh từ ' + currentPeer + ' (' + fmtBytes(msg.bytes || 0) + ')')
              : ('📋 Đồng bộ ' + (msg.chars || String(msg.text || '').length) + ' ký tự từ ' + currentPeer),
            1500
          );
        }}
      }} catch (_) {{}}
      return;
    }}
    let wrote = false;
    try {{
      if (kind === 'text' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {{
        await navigator.clipboard.writeText(String(msg.text || ''));
        wrote = true;
      }} else if (kind === 'image' && navigator.clipboard && typeof navigator.clipboard.write === 'function' && typeof window.ClipboardItem === 'function') {{
        const blob = b64ToPngBlob(String(msg.data_b64 || ''));
        await navigator.clipboard.write([new window.ClipboardItem({{ 'image/png': blob }})]);
        wrote = true;
      }}
    }} catch (_) {{
      wrote = false;
    }}
    if (gen !== clipSessionGen) return;
    if (wrote) {{
      if (sha) lastSyncedClipHash = sha;
      pendingLocalCopyObj = null;
      if ($('btnClipCopyChip')) $('btnClipCopyChip').classList.add('hidden');
      showImeBadge(kind === 'image' ? ('📋 Đã nhận ảnh từ ' + currentPeer) : ('📋 Đã chép từ ' + currentPeer), 1500);
    }} else {{
      pendingLocalCopyObj = msg;
      if ($('btnClipCopyChip')) {{
        $('btnClipCopyChip').textContent = kind === 'image' ? '📋 Chép ảnh mới' : '📋 Chép chữ mới';
        $('btnClipCopyChip').classList.remove('hidden');
      }}
    }}
  }}

  function handleClipWsMessage(ab) {{
    if (viewOnlyMode || !clipSyncEnabled || !liveRunning) return;
    try {{
      const txt = new TextDecoder().decode(new Uint8Array(ab, 1));
      const msg = JSON.parse(txt);
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'ack') {{
        const entry = clipPendingAcks.get(msg.id);
        if (entry) {{
          clearTimeout(entry.timer);
          clipPendingAcks.delete(msg.id);
          entry.resolve(msg);
        }}
        return;
      }}
      if (msg.type === 'clip') {{
        applyRemoteClipLocally(msg);
      }}
    }} catch (_) {{}}
  }}

  function syncAndCopyRemote(keys = ['ctrl', 'c']) {{
    if (viewOnlyMode || !liveRunning) return;
    flushPcTypeBuffer();
    const beforeTs = lastRemoteClipTs;
    const gen = clipSessionGen;
    sendInputFast({{ op: 'hotkey', keys }});
    if (!clipSyncEnabled || !liveRunning) return;
    setTimeout(async () => {{
      if (gen !== clipSessionGen || !liveRunning || !clipSyncEnabled) return;
      if (lastRemoteClipTs > beforeTs) return;
      try {{
        const r = await rcCall('clipboard_poll', {{
          last_seq: -1,
          last_hash: lastSyncedClipHash,
          include_image: true,
          baseline_only: false,
        }}, 4500);
        if (gen !== clipSessionGen || !liveRunning || !clipSyncEnabled) return;
        if (r && r.ok && r.changed) {{
          applyRemoteClipLocally(r);
        }}
      }} catch (_) {{}}
    }}, 200);
  }}

  async function syncLocalThenPaste(keys = ['ctrl', 'v']) {{
    flushPcTypeBuffer();
    if (viewOnlyMode) return;
    if (!clipSyncEnabled) {{
      sendInputFast({{ op: 'hotkey', keys }});
      return;
    }}
    if (pasteSyncBusy || !liveRunning) return;
    const gen = clipSessionGen;
    const current = () => gen === clipSessionGen && !viewOnlyMode && liveRunning && clipSyncEnabled;
    pasteSyncBusy = true;
    try {{
      if (isLocalController()) {{
        const r = await pollLocalClipAndPush(true, 650);
        if (!current()) return;
        if (r && r.ok === false && r.error && r.error !== 'skipped' && r.error !== 'busy') {{
          showImeBadge('⚠ Chưa đồng bộ được clipboard: ' + r.error, 2000);
          return;
        }}
        await sendInputFast({{ op: 'hotkey', keys }});
        return;
      }}
      let synced = false;
      try {{
        if (navigator.clipboard && typeof navigator.clipboard.read === 'function') {{
          const items = await navigator.clipboard.read();
          if (!current()) return;
          for (const ci of items) {{
            const imgType = (ci.types || []).find((t) => t.startsWith('image/'));
            if (imgType) {{
              const blob = await ci.getType(imgType);
              if (!current()) return;
              const enc = await blobToPngBase64(blob);
              if (!current()) return;
              if (enc) {{
                const pr = await pushClipToRemote({{ kind: 'image', data_b64: enc.data_b64, bytes: enc.bytes }}, 650);
                if (!current()) return;
                if (pr && pr.ok) {{
                  await sendInputFast({{ op: 'hotkey', keys }});
                  return;
                }}
                showImeBadge('⚠ Không đẩy được ảnh clipboard', 2000);
                return;
              }}
            }}
          }}
        }}
        if (navigator.clipboard && typeof navigator.clipboard.readText === 'function') {{
          const txt = await navigator.clipboard.readText();
          if (!current()) return;
          if (txt) {{
            const norm = txt.normalize('NFC');
            const pr = await pushClipToRemote({{ kind: 'text', text: norm }}, 650);
            if (!current()) return;
            if (pr && pr.ok) {{
              await sendInputFast({{ op: 'hotkey', keys }});
              synced = true;
            }} else {{
              await sendInputFast({{ op: 'type_text', text: norm, press_enter: false }});
              synced = true;
            }}
          }}
        }}
      }} catch (_) {{
        synced = false;
      }}
      if (!synced && current()) {{
        await sendInputFast({{ op: 'hotkey', keys }});
      }}
    }} finally {{
      if (gen === clipSessionGen) pasteSyncBusy = false;
    }}
  }}

  // --- Direct 1-Hop P2P WebRTC UDP Engine (/remote/rtc/offer -> chimera-rtc Go Pion sidecar) ---
  async function startRtcStream() {{
    closeRtcStream();
    if (!hasWebRtc || rtcUnsupportedPeers.has(currentPeer)) {{
      liveMode = hasWebCodecs ? 'h264' : 'ws';
      syncToolbarLabels();
      startWsStream();
      return;
    }}
    $('tvFloatStat').textContent = '⚡ Bắt tay P2P UDP...';
    const mon = Number($('liveMonitor').value || '1');
    const {{ w, fps, br }} = parseQuality();
    const pc = new window.RTCPeerConnection({{ iceServers: [] }});
    rtcPc = pc;
    pc.addTransceiver('video', {{ direction: 'recvonly' }});
    pc.addTransceiver('audio', {{ direction: 'recvonly' }});
    const inDc = pc.createDataChannel('input', {{ ordered: false, maxRetransmits: 0 }});
    const ctrlDc = pc.createDataChannel('ctrl', {{ ordered: true }});
    inDc.binaryType = 'arraybuffer';
    ctrlDc.binaryType = 'arraybuffer';
    rtcInputDc = inDc;
    rtcCtrlDc = ctrlDc;

    const fallbackToWs = (reason) => {{
      if (rtcPc !== pc || !liveRunning) return;
      closeRtcStream();
      liveMode = hasWebCodecs ? 'h264' : 'ws';
      syncToolbarLabels();
      startWsStream();
    }};

    ctrlDc.onmessage = (ev) => {{
      if (rtcPc !== pc || !(ev.data instanceof ArrayBuffer)) return;
      const ab = ev.data;
      if (ab.byteLength < 2) return;
      const dv = new DataView(ab);
      const tag = dv.getUint8(0);
      if (tag === 0x13 && ab.byteLength >= 9) {{
        wsRttMs = Math.max(1, Math.round(performance.now() - dv.getFloat64(1, false)));
      }} else if (tag === 0x45 && ab.byteLength >= 2) {{
        decodeAndBlitTiles(ab);
      }} else if (tag === 0x46 && ab.byteLength >= 15) {{
        const cf = dv.getUint8(1);
        const cx = dv.getInt16(2, false);
        const cy = dv.getInt16(4, false);
        const ml = dv.getInt16(6, false);
        const mt = dv.getInt16(8, false);
        const mw = dv.getUint16(10, false);
        const mh = dv.getUint16(12, false);
        const mc = dv.getUint8(14);
        if (mw > 0 && mh > 0) liveRect = {{ left: ml, top: mt, width: mw, height: mh }};
        if (mc > 0) updateMonitorOptions(mc);
        const isTxt = Boolean(cf & 0x02);
        const isHand = Boolean(cf & 0x04);
        const isRes = Boolean(cf & 0x08);
        remoteIsTextCursor = isTxt;
        tvCursor.classList.toggle('ibeam', isTxt);
        tvCursor.classList.toggle('hand', !isTxt && isHand);
        // v39 0.0ms Local Hardware Cursor Decoupling: morph PC's actual GPU cursor at 60Hz!
        if (!isTouchDevice) {{
          tvStage.style.cursor = localCursorEnabled
            ? (isTxt ? 'text' : (isHand ? 'pointer' : (isRes ? 'nwse-resize' : 'default')))
            : 'default';
        }}
        if ($('btnDockKey')) $('btnDockKey').classList.toggle('text-ready', isTxt && !isKeyDrawerOpen());
        if ((Date.now() - lastLocalInputTs) >= 450) {{
          cursorX = cx; cursorY = cy;
          cursorDirty = true; scheduleRaf();
        }}
      }} else if (tag === 0x47 && ab.byteLength >= 12) {{
        // v64b 12B Silicon/NACK/GCC/Shadow-Swap Telemetry from chimera-rtc.exe
        rtcBweKbps = dv.getUint16(1, false);
        rtcEncKbps = dv.getUint16(3, false);
        rtcNackTx = dv.getUint16(5, false);
        rtcSwaps = dv.getUint16(7, false);
        rtcTxFps = dv.getUint16(9, false);
        rtcSiliconFlags = dv.getUint8(11);
        syncToolbarLabels();
        updateSpotlightHealth();
      }} else if (tag === 0x4A && ab.byteLength >= 10) {{
        // v64b 10B Hardware DXGI GetFrameDirtyRects hint -> <1ms surgical 48-Tile Crystal invalidation!
        const dx = dv.getInt16(1, false);
        const dy = dv.getInt16(3, false);
        const dw = dv.getUint16(5, false);
        const dh = dv.getUint16(7, false);
        if (dw > 0 && dh > 0) invalidateCrystalRect(dx, dy, dw, dh);
      }}
    }};

    pc.ontrack = (ev) => {{
      if (rtcPc !== pc) return;
      // v64a PHANTOM-SURFACE: Smooth 16ms adaptive jitter target (matches [10..40ms] RTP playout-delay -> 0 Wi-Fi drops!)
      if (ev.receiver) {{
        try {{ if ('playoutDelayHint' in ev.receiver) ev.receiver.playoutDelayHint = 0.016; }} catch (_) {{}}
        try {{ if ('jitterBufferTarget' in ev.receiver) ev.receiver.jitterBufferTarget = 16; }} catch (_) {{}}
      }}
      if (ev.streams && ev.streams[0]) {{
        tvVideo.srcObject = ev.streams[0];
        tvVideo.muted = !audioEnabled;
        tvVideo.play().catch(() => {{}});
        syncToolbarLabels();
        tvVideo.onloadedmetadata = () => refreshStageMetrics();
        tvVideo.onplaying = () => {{
          refreshStageMetrics();
          if (crystal1xEnabled && viewZoom < 1.38 && !videoHighMotion) scheduleRetinaRoi(320, true);
        }};
      }}
    }};

    pc.onconnectionstatechange = () => {{
      if (rtcPc !== pc) return;
      const st = pc.connectionState;
      if (st === 'connected') {{
        rtcConnected = true;
        if (rtcFallbackTimer) {{ clearTimeout(rtcFallbackTimer); rtcFallbackTimer = null; }}
        syncToolbarLabels();
        refreshStageMetrics();
        if (wsPingTimer) clearInterval(wsPingTimer);
        wsPingTimer = setInterval(() => {{
          if (_rtcCtrlReady()) {{
            _pingDv.setFloat64(1, performance.now(), false);
            rtcCtrlDc.send(_pingBuf);
          }}
        }}, 1200);
        if (rtcStatsTimer) clearInterval(rtcStatsTimer);
        rtcLastBytes = 0; rtcLastBytesTs = performance.now();
        let lastJbDelay = 0, lastJbCnt = 0, lastDecTime = 0, lastDecCnt = 0, lastDropCnt = 0, hevcBadStreak = 0;
        rtcStatsTimer = setInterval(async () => {{
          if (!rtcPc || rtcPc !== pc || !liveRunning) return;
          try {{
            // Maintain smooth 16ms adaptive jitter target (zero Wi-Fi jitter frame drops + zero bufferbloat!)
            if (pc.getReceivers) {{
              pc.getReceivers().forEach((rc) => {{
                try {{ if ('playoutDelayHint' in rc) rc.playoutDelayHint = 0.016; }} catch (_) {{}}
                try {{ if ('jitterBufferTarget' in rc) rc.jitterBufferTarget = 16; }} catch (_) {{}}
              }});
            }}
            const stats = await pc.getStats();
            if (rtcPc !== pc || !liveRunning) return;
            let fpsV = 0, bytesV = 0, rttMs = wsRttMs, jbMs = -1, decMs = -1;
            let pkLost = 0, fDropped = 0, nackCnt = 0, pliCnt = 0, frameW = 0, frameH = 0, totDec = 0, dDec = 0;
            stats.forEach((r) => {{
              if (r.type === 'inbound-rtp' && r.kind === 'video') {{
                if (typeof r.framesPerSecond === 'number') fpsV = Math.round(r.framesPerSecond);
                if (typeof r.bytesReceived === 'number') bytesV = r.bytesReceived;
                if (typeof r.framesDecoded === 'number') totDec = r.framesDecoded;
                if (typeof r.packetsLost === 'number') pkLost = r.packetsLost;
                if (typeof r.framesDropped === 'number') fDropped = r.framesDropped;
                if (typeof r.nackCount === 'number') nackCnt = r.nackCount;
                if (typeof r.pliCount === 'number') pliCnt = r.pliCount;
                if (typeof r.frameWidth === 'number') frameW = r.frameWidth;
                if (typeof r.frameHeight === 'number') frameH = r.frameHeight;
                if (typeof r.jitterBufferDelay === 'number' && typeof r.jitterBufferEmittedCount === 'number') {{
                  const dCnt = r.jitterBufferEmittedCount - lastJbCnt;
                  const dDel = r.jitterBufferDelay - lastJbDelay;
                  if (dCnt > 0 && dDel >= 0) jbMs = Math.round((dDel / dCnt) * 1000);
                  lastJbDelay = r.jitterBufferDelay;
                  lastJbCnt = r.jitterBufferEmittedCount;
                }}
                if (typeof r.totalDecodeTime === 'number' && typeof r.framesDecoded === 'number') {{
                  const dF = r.framesDecoded - lastDecCnt;
                  const dT = r.totalDecodeTime - lastDecTime;
                  dDec = Math.max(0, dF);
                  if (dF > 0 && dT >= 0) decMs = Math.round((dT / dF) * 1000);
                  lastDecTime = r.totalDecodeTime;
                  lastDecCnt = r.framesDecoded;
                }}
              }}
              if (r.type === 'candidate-pair' && r.state === 'succeeded' && typeof r.currentRoundTripTime === 'number') {{
                rttMs = Math.max(1, Math.round(r.currentRoundTripTime * 1000));
              }}
            }});
            const nowP = performance.now();
            const dtS = Math.max(0.2, (nowP - rtcLastBytesTs) / 1000);
            const kbps = rtcLastBytes > 0 ? Math.round(((bytesV - rtcLastBytes) * 8) / (dtS * 1000)) : 0;
            const dDrop = Math.max(0, fDropped - lastDropCnt);
            lastDropCnt = fDropped;
            rtcLastBytes = bytesV; rtcLastBytesTs = nowP;
            // v56c HEVC Delta-Drop Self-Healing Watchdog:
            // Catches both initial 0-decode AND mid-stream HEVC decoder collapse (dDec==0 while dDrop>=25)!
            if (rtcActiveCodec === 'hevc' && ((dDec === 0 && dDrop >= 25) || (totDec === 0 && bytesV >= 150000))) {{
              hevcBadStreak++;
              if (hevcBadStreak >= 2) {{
                try {{ localStorage.setItem('ch_hevc_bad', '1'); }} catch (_) {{}}
                if ($('tvPopCodec')) $('tvPopCodec').value = 'h264';
                rtcActiveCodec = 'h264';
                setToast('H.265 bị rớt khung. Đang chuyển sang H.264…', 'busy');
                startLive();
                return;
              }}
            }} else {{
              hevcBadStreak = 0;
            }}
            const isCry = Boolean(roiActive && !tvSharpCanvas.classList.contains('hidden'));
            const rate = fpsV || (dDec ? Math.round(dDec / dtS) : 0);
            window.__chimeraRtcDiag = {{
              peer: currentPeer, codec: rtcActiveCodec, fps: rate, kbps, rttMs, jbMs, decMs,
              packetsLost: pkLost, framesDropped: fDropped, nackCount: nackCnt, pliCount: pliCnt,
              width: frameW, height: frameH, crystalActive: isCry,
              crystalTiles: crystalCrispCount + '/' + CRYSTAL_N,
              bweKbps: rtcBweKbps, encKbps: rtcEncKbps, nackTx: rtcNackTx, shadowSwaps: rtcSwaps, txFps: rtcTxFps,
              nativeNvenc: Boolean(rtcSiliconFlags & 0x04), rpiActive: Boolean(rtcSiliconFlags & 0x08),
              yuv444Active: Boolean(rtcSiliconFlags & 0x10),
              ts: Date.now(),
            }};
            syncToolbarLabels();
            updateSpotlightHealth();
            sparkHistory.push({{ rtt: rttMs, jb: Math.max(0, jbMs), fps: rate }});
            if (sparkHistory.length > 60) sparkHistory.shift();
            drawDiagSparkline();
            const stEl = $('tvFloatStat');
            if (stEl && stEl.dataset) {{
              stEl.dataset.codec = rtcActiveCodec;
              stEl.dataset.fps = String(rate);
              stEl.dataset.kbps = String(kbps);
              stEl.dataset.jb = String(jbMs);
              stEl.dataset.dec = String(decMs);
              stEl.dataset.drop = String(fDropped);
              stEl.dataset.lost = String(pkLost);
              stEl.dataset.nack = String(nackCnt);
              stEl.dataset.pli = String(pliCnt);
              stEl.dataset.crystal = isCry ? '1' : '0';
            }}
            const jbTxt = (jbMs >= 0) ? (' · JB ' + jbMs + 'ms') : '';
            const decTxt = (decMs >= 0) ? (' · Dec ' + decMs + 'ms') : '';
            const dropTxt = (fDropped > 0) ? (' · Drop ' + fDropped) : '';
            const cTag = (rtcActiveCodec === 'hevc') ? 'H.265 ' : '';
            const latency = rttMs > 0 ? ' · RTT ' + rttMs + ' ms' : '';
            const rateLabel = rate > 0 ? rate + ' FPS' : 'Tĩnh';
            if (window.innerWidth <= 520) {{
              $('tvFloatStat').textContent = '⚡' + cTag + 'UDP ' + rateLabel + latency;
            }} else {{
              $('tvFloatStat').textContent = '⚡ ' + cTag + 'P2P UDP · ' + rateLabel + ' · ' + kbps + ' kbps' + latency + jbTxt + decTxt + dropTxt;
            }}
          }} catch (_) {{}}
        }}, 1000);
        if (motionTimer) clearInterval(motionTimer);
        _motionPrev = null; videoHighMotion = false; stillMotionTicks = 0;
        motionTimer = setInterval(sampleVideoMotion, 100);
        if (roiRefreshIv) clearInterval(roiRefreshIv);
        roiRefreshIv = setInterval(() => {{
          if (!liveRunning || twoState || animTarget) return;
          if ((viewZoom >= 1.38 && retinaZoomEnabled) || (viewZoom < 1.38 && crystal1xEnabled && !videoHighMotion)) {{
            requestRetinaRoi(false);
          }}
        }}, 2500);
        scheduleRetinaRoi(380, true);
      }} else if (st === 'failed' || st === 'closed') {{
        fallbackToWs('rtc_' + st);
      }}
    }};

    rtcFallbackTimer = setTimeout(() => {{
      if (!rtcConnected && rtcPc === pc) fallbackToWs('rtc_timeout');
    }}, 3600);

    try {{
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await new Promise((resolve) => {{
        if (pc.iceGatheringState === 'complete') {{ resolve(); return; }}
        const tid = setTimeout(resolve, 900);
        pc.onicegatheringstatechange = () => {{
          if (pc.iceGatheringState === 'complete') {{ clearTimeout(tid); resolve(); }}
        }};
      }});
      if (rtcPc !== pc || !liveRunning) return;
      let codecPref = ($('tvPopCodec') && $('tvPopCodec').value) || 'h264';
      if (codecPref === 'auto') {{
        let hevcOk = (localStorage.getItem('ch_hevc_bad') !== '1');
        if (hevcOk && navigator.mediaCapabilities && typeof navigator.mediaCapabilities.decodingInfo === 'function') {{
          try {{
            const info = await navigator.mediaCapabilities.decodingInfo({{
              type: 'webrtc',
              video: {{ contentType: 'video/H265', width: 1920, height: 1080, bitrate: 12000000, framerate: 60 }},
            }});
            if (!info || !info.supported || !info.powerEfficient) hevcOk = false;
          }} catch (_) {{}}
        }}
        if (!hevcOk) codecPref = 'h264';
      }}
      if (rtcPc !== pc || !liveRunning) return;
      const {{ status: rtcStatus, data }} = await postJson('/remote/rtc/offer', {{
        peer: currentPeer,
        sdp: pc.localDescription.sdp,
        type: pc.localDescription.type,
        monitor: mon,
        fps,
        bitrate_kbps: Math.max(br, fps >= 100 ? 16000 : 12000),
        max_width: w,
        audio: audioEnabled,
        cursor: !localCursorEnabled,
        codec: codecPref,
      }}, 7000);
      if (rtcPc !== pc || !liveRunning) return;
      if (!data || !data.ok || !data.sdp) {{
        const errCode = String((data && data.error) || 'rtc_rejected').toLowerCase();
        if (rtcStatus === 503 || errCode.includes('use_ws') || errCode.includes('windows') || errCode.includes('unsupported') || errCode.includes('unavailable') || errCode.includes('rtc_rejected') || errCode.includes('not_supported')) {{
          rtcUnsupportedPeers.add(currentPeer);
          roiUseWsForPeer = currentPeer;
        }}
        fallbackToWs((data && data.error) || 'rtc_rejected');
        return;
      }}
      rtcActiveCodec = String(data.codec || 'h264').toLowerCase();
      if (data.mon_rect && data.mon_rect.width > 0) {{
        liveRect = {{ left: data.mon_rect.left, top: data.mon_rect.top, width: data.mon_rect.width, height: data.mon_rect.height }};
        if (data.mon_rect.count > 0) updateMonitorOptions(data.mon_rect.count);
      }}
      if (rtcPc !== pc || !liveRunning) return;
      await pc.setRemoteDescription({{ type: data.type || 'answer', sdp: data.sdp }});
    }} catch (err) {{
      fallbackToWs('rtc_err');
    }}
  }}

{VIDEO_SESSION_JS}

  function wsSendAck(seq) {{
    if (!_liveWsOpen()) return;
    _ackDv.setUint16(1, seq & 0xFFFF, false);
    liveWs.send(_ackBuf);
  }}

  function wsSendPli() {{
    if (!_liveWsOpen()) return;
    const now = Date.now();
    if (now - h264LastPliTs < 1500) return;
    h264LastPliTs = now;
    liveWs.send(_pliBuf);
  }}

  function splitAnnexBNals(u8) {{
    const nals = [];
    let i = 0;
    const n = u8.length;
    const findSc = (from) => {{
      for (let p = from; p < n - 2; p++) {{
        if (u8[p] === 0 && u8[p + 1] === 0) {{
          if (u8[p + 2] === 1) return {{ pos: p, len: 3 }};
          if (p + 3 < n && u8[p + 2] === 0 && u8[p + 3] === 1) return {{ pos: p, len: 4 }};
        }}
      }}
      return null;
    }};
    let cur = findSc(0);
    while (cur) {{
      const start = cur.pos + cur.len;
      const nxt = findSc(start);
      const end = nxt ? nxt.pos : n;
      if (end > start) nals.push(u8.subarray(start, end));
      cur = nxt;
    }}
    return nals;
  }}

  function buildAvcC(sps, pps) {{
    const prof = sps[1] || 0x42;
    const needExt = (prof === 100 || prof === 110 || prof === 122 || prof === 244);
    const avcC = new Uint8Array(11 + sps.length + pps.length + (needExt ? 4 : 0));
    avcC[0] = 1;
    avcC[1] = prof;
    avcC[2] = sps[2] || 0x00;
    avcC[3] = sps[3] || 0x2A;
    avcC[4] = 0xFF; // 4-byte NALU length prefix
    avcC[5] = 0xE1; // 1 SPS
    avcC[6] = (sps.length >> 8) & 0xFF;
    avcC[7] = sps.length & 0xFF;
    avcC.set(sps, 8);
    let pOff = 8 + sps.length;
    avcC[pOff++] = 1; // 1 PPS
    avcC[pOff++] = (pps.length >> 8) & 0xFF;
    avcC[pOff++] = pps.length & 0xFF;
    avcC.set(pps, pOff);
    pOff += pps.length;
    if (needExt) {{
      // ISO/IEC 14496-15 §5.3.3.1.2 High/4:4:4 chroma & bit-depth extension (chroma_format_idc=3 for High 4:4:4)
      avcC[pOff++] = 0xFC | (prof === 244 ? 3 : 1);
      avcC[pOff++] = 0xF8;
      avcC[pOff++] = 0xF8;
      avcC[pOff++] = 0x00;
    }}
    return avcC;
  }}

  function packAvccChunk(nals) {{
    let total = 0;
    for (let i = 0; i < nals.length; i++) total += 4 + nals[i].length;
    if (total > _avccBuf.byteLength) {{
      _avccBuf = new Uint8Array(Math.max(total, _avccBuf.byteLength * 2));
      _avccDv = new DataView(_avccBuf.buffer);
    }}
    let off = 0;
    for (let i = 0; i < nals.length; i++) {{
      const nal = nals[i];
      _avccDv.setUint32(off, nal.length, false);
      _avccBuf.set(nal, off + 4);
      off += 4 + nal.length;
    }}
    return _avccBuf.subarray(0, off);
  }}

  function avcConfig(w, h, sps, pps) {{
    const hex = v => (v || 0).toString(16).padStart(2, '0').toUpperCase();
    return {{
      codec: 'avc1.' + hex(sps[1]) + hex(sps[2]) + hex(sps[3]),
      codedWidth: w, codedHeight: h,
      description: buildAvcC(sps, pps),
      optimizeForLatency: true,
    }};
  }}

  function sameAvcConfig(a, b) {{
    // A changed SPS or PPS can keep the same dimensions and codec name.
    return a && a.codec === b.codec && a.codedWidth === b.codedWidth &&
      a.codedHeight === b.codedHeight && a.description.length === b.description.length &&
      a.description.every((byte, i) => byte === b.description[i]);
  }}

  function createAvcDecoder(session, config) {{
    const decoder = new window.VideoDecoder({{
      output: frame => {{
        if (!session || decoder !== h264Decoder || session !== videoSession) {{
          frame.close();
          return;
        }}
        session.output(frame);
      }},
      error: err => {{
        if (session?.prepared?.decoder === decoder) {{
          session.disposePrepared();
          return;
        }}
        if (decoder !== h264Decoder || session !== videoSession) return;
        console.warn('CHIMERA H.264 VideoDecoder error:', err);
        if (session?.useTileDecoder(false)) return;
        closeH264Decoder();
        videoFallback();
      }},
    }});
    try {{
      decoder.configure(config);
    }} catch (err) {{
      try {{ decoder.close(); }} catch (_) {{}}
      throw err;
    }}
    return decoder;
  }}

  // A stationary host may send just one IDR. Some AVC decoders retain it
  // until more data arrives, while a moving host may already have used both
  // initial credits. Retry the outstanding key and optional second picture
  // together. No new sequence number, PTS, credit or connection is created.
  function watchAvcStartup(session, decoder, meta, chunk, bytes) {{
    if (!session.tiles420 || session.canSwitch || session.drawn ||
        session.received > 2 || bytes > 2097152) return;
    if (session.received === 2) {{
      if (session.frames.size === 2) meta.startupChunk = chunk;
      return;
    }}
    if (session.received !== 1 || chunk.type !== 'key') return;
    const retry = () => {{
      if (!session.current() || videoSession !== session || decoder !== h264Decoder ||
          decoder.state !== 'configured' || session.drawn || session.pending ||
          session.canSwitch || liveMode !== 'h264' || document.hidden ||
          session.frames.get(chunk.timestamp) !== meta ||
          session.received > 2 || session.frames.size !== session.received) return;
      const second = session.frames.size === 2
        ? Array.from(session.frames.values())[1] : null;
      if (second && !second.startupChunk) return;
      if (decoder.decodeQueueSize > 0) {{
        // Give active decoding time to finish. Stay below the 850 ms
        // recovery deadline and never retry a replaced decoder.
        if (performance.now() - meta.start < 600) setTimeout(retry, 60);
        return;
      }}
      let fresh;
      try {{
        fresh = createAvcDecoder(session, {{...h264ActiveConfig, hardwareAcceleration:'prefer-software'}});
      }} catch (_) {{
        return;
      }}
      h264Decoder = fresh;
      try {{ decoder.close(); }} catch (_) {{}}
      try {{
        fresh.decode(chunk);
        if (second && fresh === h264Decoder && session.current()) {{
          fresh.decode(second.startupChunk);
          delete second.startupChunk;
        }}
      }} catch (_) {{
        if (fresh === h264Decoder && session.current()) session.corrupt(session.lastSeq);
      }}
    }};
    setTimeout(retry, 220);
  }}

  function ensureH264Decoder(w, h, sps, pps) {{
    const config = avcConfig(w, h, sps, pps);
    if (h264Decoder?.state === 'configured' && sameAvcConfig(h264ActiveConfig, config)) {{
      return h264Decoder;
    }}
    const session = videoSession;
    const prepared = session?.takePrepared(config);
    closeH264Decoder();
    try {{
      h264Decoder = prepared || createAvcDecoder(session, config);
      h264ActiveConfig = config;
      h264DecW = w;
      h264DecH = h;
      h264Is444 = sps[1] === 244;
      if (h264Is444 && viewZoom < 1.38 && roiActive) clearRetinaOverlay();
      syncToolbarLabels();
      return h264Decoder;
    }} catch (err) {{
      console.warn('CHIMERA H.264 VideoDecoder configure error:', err);
      if (session?.useTileDecoder(false)) return null;
      closeH264Decoder();
      videoFallback();
      return null;
    }}
  }}

  function decodeH264Packet(ab, dv) {{
    const session = videoSession;
    if (!session || !session.current()) return;
    session.sawAvc = true;
    if (ab.byteLength <= 25) return session.truncated(dv);
    const flags = dv.getUint8(1);
    session.hostLevel = flags & 0x10 ? ((flags >> 5) & 3) : null;
    const isKey = Boolean(flags & 0x01);
    const curShape = flags & 0x0E;
    const isTxtCur = Boolean(curShape & 0x02);
    const isHandCur = Boolean(curShape & 0x04);
    const isResCur = Boolean(curShape & 0x08);
    if (isTxtCur !== remoteIsTextCursor || tvCursor.classList.contains('hand') !== isHandCur) {{
      remoteIsTextCursor = isTxtCur;
      tvCursor.classList.toggle('ibeam', isTxtCur);
      tvCursor.classList.toggle('hand', !isTxtCur && isHandCur);
      if (!isTouchDevice) {{
        tvStage.style.cursor = localCursorEnabled
          ? (isTxtCur ? 'text' : (isHandCur ? 'pointer' : (isResCur ? 'nwse-resize' : 'default')))
          : 'default';
      }}
      if ($('btnDockKey')) $('btnDockKey').classList.toggle('text-ready', isTxtCur && !isKeyDrawerOpen());
    }}
    const seq = dv.getUint16(2, false);
    const gap = session.lastSeq !== null && seq !== ((session.lastSeq + 1) & 0xffff);
    const meta = session.receive(seq, ab.byteLength);
    if (session.retireDelta(meta)) return;
    if (gap && !isKey) {{
      session.corrupt(seq);
      return;
    }}
    const ptsMs = dv.getUint32(4, false);
    const fullW = dv.getUint16(8, false);
    const fullH = dv.getUint16(10, false);
    const mLeft = dv.getInt16(12, false);
    const mTop = dv.getInt16(14, false);
    const mW = dv.getUint16(16, false);
    const mH = dv.getUint16(18, false);
    const cx = dv.getInt16(20, false);
    const cy = dv.getInt16(22, false);
    const monCount = dv.getUint8(24);

    liveRect = {{ left: mLeft, top: mTop, width: Math.max(1, mW), height: Math.max(1, mH) }};
    if (monCount > 0) updateMonitorOptions(monCount);
    if ((Date.now() - lastLocalInputTs) >= 500) {{
      cursorX = cx; cursorY = cy;
      cursorDirty = true; scheduleRaf();
    }}

    const rawAu = new Uint8Array(ab, 25);
    const nals = splitAnnexBNals(rawAu);
    let sps = null, pps = null;
    const vcl = [];
    for (let i = 0; i < nals.length; i++) {{
      const nt = nals[i][0] & 0x1F;
      if (nt === 7 && !sps) sps = nals[i];
      else if (nt === 8 && !pps) pps = nals[i];
      else if (nt === 1 || nt === 5) vcl.push(nals[i]);
    }}
    if (!vcl.length || !fullW || !fullH) {{
      session.corrupt(seq);
      return;
    }}
    if (isKey && sps && pps) {{
      if (!ensureH264Decoder(fullW, fullH, sps, pps)) return;
      h264GotKey = true;
    }}
    if (!h264GotKey || !h264Decoder || h264Decoder.state !== 'configured' ||
        h264DecW !== fullW || h264DecH !== fullH || h264Decoder.decodeQueueSize > 5 ||
        session.frames.size >= 6) {{
      session.corrupt(seq);
      return;
    }}
    lastFrameKb = ab.byteLength;
    try {{
      const avccData = packAvccChunk(vcl);
      const chunk = new window.EncodedVideoChunk({{
        type: isKey ? 'key' : 'delta',
        timestamp: session.submit(meta, ptsMs),
        data: avccData,
      }});
      const decoder = h264Decoder;
      decoder.decode(chunk);
      if (session.tiles420) {{
        watchAvcStartup(session, decoder, meta, chunk, avccData.byteLength);
        session.checkMobileDecoder();
      }}
    }} catch (err) {{
      console.warn('CHIMERA H.264 decode chunk err:', err);
      if (!session.useTileDecoder(false)) session.corrupt(seq);
    }}
  }}

  async function decodeAndBlitTiles(ab) {{
    const dv = new DataView(ab);
    if (ab.byteLength < 1) return;
    const magic = dv.getUint8(0);
    if (magic === 0x48) {{
      decodeH264Packet(ab, dv);
      return;
    }}
    if (magic === 0x13 && ab.byteLength >= 9) {{
      if (ab.byteLength !== 9 || !videoSession?.acceptPong(dv.getFloat64(1, false))) return;
      wsRttMs = videoSession.rttMs;
      if ($('btnAutoPilot')) {{
        syncToolbarLabels();
      }}
      // Legacy hosts do not advertise a delivery-based controller in the frame header.
      if (liveRunning && liveMode === 'h264' && autoPilotMode === 'auto' &&
          _liveWsOpen() && videoSession && videoSession.hostLevel === null) {{
        if (wsRttMs > 210) {{
          abrHighStreak++; abrLowStreak = 0;
          if (abrHighStreak >= 4 && abrStep < 2) {{
            abrStep++; abrHighStreak = 0;
            const {{ w, fps, br, q }} = parseQuality();
            const factor = abrStep === 1 ? 0.68 : 0.45;
            const adjBr = Math.max(1600, Math.round(br * factor));
            const adjW = (abrStep === 2 && w > 1280) ? 1280 : w;
            wsSendJsonTagged(0x11, {{ monitor: Number($('liveMonitor').value || '1'), max_width: adjW, quality: q, fps, bitrate_kbps: adjBr, cursor: !localCursorEnabled }});
          }}
        }} else if (wsRttMs < 55) {{
          abrLowStreak++; abrHighStreak = 0;
          if (abrLowStreak >= 8 && abrStep > 0) {{
            abrStep--; abrLowStreak = 0;
            const {{ w, fps, br, q }} = parseQuality();
            const factor = abrStep === 1 ? 0.68 : 1.0;
            const adjBr = Math.max(2000, Math.round(br * factor));
            wsSendJsonTagged(0x11, {{ monitor: Number($('liveMonitor').value || '1'), max_width: w, quality: q, fps, bitrate_kbps: adjBr, cursor: !localCursorEnabled }});
          }}
        }} else {{
          abrHighStreak = 0; abrLowStreak = 0;
        }}
      }}
      return;
    }}
    if (magic === 0x45 && ab.byteLength >= 2) {{
      // 2-byte Smart Text-Input hint (2=confirmed caret, 1=soft I-beam, 0=none)
      const code = dv.getUint8(1);
      const isTxt = code >= 1;
      remoteIsTextCursor = isTxt;
      tvCursor.classList.toggle('ibeam', isTxt);
      if ($('btnDockKey')) $('btnDockKey').classList.toggle('text-ready', isTxt && !isKeyDrawerOpen());
      if (isTxt && autoKbEnabled && isTouchDevice && !isKeyDrawerOpen() && (Date.now() - lastTouchTapTs) < 1500) {{
        $('tvKbHintChip').textContent = (code === 2) ? '⌨ Gõ vào ô này' : '⌨ Chạm để gõ';
        showKbHintChip();
      }} else if (!isTxt) {{
        hideKbHintChip();
      }}
      return;
    }}
    if (magic === 0x49 && ab.byteLength > 10) {{
      // Screen-space Native-DPR Lossless PNG / 4:4:4 Crystal 1x & Retina Zoom overlay (WS fallback for Linux svhome)
      const allow1x = crystal1xEnabled && !videoHighMotion;
      const allow1xEff = allow1x && !_singleSurfaceCrispActive();
      if ((!retinaZoomEnabled && !allow1xEff) || (viewZoom < 1.35 && !allow1xEff) || twoState || animTarget) return;
      const rx = dv.getInt16(1, false);
      const ry = dv.getInt16(3, false);
      const rw = dv.getUint16(5, false);
      const rh = dv.getUint16(7, false);
      const fmt = dv.getUint8(9);
      const mime = (fmt === 2) ? 'image/png' : 'image/jpeg';
      const blob = new Blob([new Uint8Array(ab, 10)], {{ type: mime }});
      const isPartialWs = Boolean(roiActive && viewZoom < 1.38 && (rw < liveRect.width * 0.92 || rh < liveRect.height * 0.92));
      await renderRetinaBlobAtDpr(blob, rx, ry, rw, rh, viewZoom, viewPanX, viewPanY, isPartialWs);
      return;
    }}
    if (magic === 0x43 && ab.byteLength >= 7) {{
      // 7-byte Cursor Sync packet when screen is idle
      if ((Date.now() - lastLocalInputTs) >= 500) {{
        cursorX = dv.getInt16(1, false);
        cursorY = dv.getInt16(3, false);
        cursorDirty = true; scheduleRaf();
      }}
      const mc = dv.getUint8(5);
      if (mc > 0) updateMonitorOptions(mc);
      return;
    }}
    if (magic !== 0x54 || !videoSession) return;
    if (ab.byteLength < 22) return videoSession.truncated(dv);
    // Retire the old video surface only after the next base decodes.
    videoSession.queueTiles(ab, dv);
  }}

  async function startWsStream() {{
    resetVideoSession();
    const myGen = ++wsSessionGen;
    if (wsReconnectTimer) {{ clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }}
    if (wsPingTimer) {{ clearInterval(wsPingTimer); wsPingTimer = null; }}
    if (liveWs) {{
      const prevWs = liveWs;
      liveWs = null;
      try {{ prevWs.onopen = null; prevWs.onmessage = null; prevWs.onerror = null; prevWs.onclose = null; prevWs.close(); }} catch (_) {{}}
    }}
    const mon = $('liveMonitor').value || '1';
    const {{ w, fps, br, q }} = parseQuality();
    const wantCodec = (liveMode === 'h264' && hasWebCodecs) ? 'h264' : 'tile';
    if (wantCodec === 'h264' && !chroma444Supported && !isTouchDevice) {{
      await Promise.race([chroma444ReadyPromise, new Promise((r) => setTimeout(r, 160))]);
      if (!liveRunning || myGen !== wsSessionGen) return;
    }}
    if (wantCodec === 'tile') {{
      if (glActive) {{
        snapshotGlTo2d();
        glActive = false;
        tvGlCanvas.classList.add('hidden');
        tvCanvas.classList.remove('hidden');
      }}
      clearRetinaOverlay();
    }}
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    const want444 = Boolean(wantCodec === 'h264' && !isTouchDevice && chroma444Enabled
      && chroma444Supported && !avoid444.has(currentPeer) && autoPilotMode !== 'eco');
    const wantLossless = wantCodec === 'tile';
    const wantDesktop = videoLab && want444 && autoPilotMode === 'auto';
    const allowSwitch = videoLab && wantCodec === 'h264';
    const wantTiles420 = touchLab && allowSwitch && !want444 && autoPilotMode === 'auto';
    const tileSurface = (touchLab || startInCode) && wantLossless && autoPilotMode === 'auto';
    const repeatRows = tileSurface || (allowSwitch && (wantDesktop || wantTiles420));
    const wantAtlas = repeatRows;
    const wantAxis = touchLab && !viewOnlyMode && !document.documentElement.hasAttribute('data-view-preview')
      && (allowSwitch || tileSurface);
    if (touchLab) setAxisSocket(null);
    const url = proto + location.host + '/remote/ws?peer=' + encodeURIComponent(currentPeer)
      + '&codec=' + wantCodec
      + '&monitor=' + encodeURIComponent(mon) + '&w=' + w + '&q=' + q + '&fps=' + fps + '&br=' + br
      + '&cursor=' + (localCursorEnabled ? '0' : '1')
      + (want444 ? '&chroma444=1' : '')
      + (videoLab && wantCodec === 'h264' && autoPilotMode === 'auto' ? '&adaptive=1' : '')
      + (videoLab ? '&copyrect=1' : '')
      + (wantDesktop ? '&desktop=1&avcinit=1' : '')
      + (allowSwitch ? '&switch=1' : '')
      + (wantTiles420 ? '&tiles420=1' : '')
      + (tileSurface ? '&surface=1' : '')
      + (wantDesktop || wantTiles420 || tileSurface ? '&columns=1' : '')
      + (repeatRows ? '&repeat=1' : '')
      + (wantAtlas ? '&atlas=1' : '')
      + (wantAxis ? '&axis=1' : '')
      + (wantLossless ? '&lossless=1' : '');
    let gotFirstFrame = false;
    let lastWsRxTs = performance.now();
    if (wsReconnectTimer) {{ clearTimeout(wsReconnectTimer); wsReconnectTimer = null; }}
    closeH264Decoder();
    tileLosslessActive = false;
    wsRttMs = 0;
    h264LastPliTs = 0;
    const prevWs = liveWs;
    const ws = new WebSocket(url);
    ws.binaryType = 'arraybuffer';
    liveWs = ws;
    videoSession = new VideoSession(ws, want444, wantDesktop, allowSwitch, wantTiles420, repeatRows,
      tileSurface, wantAtlas);
    if (prevWs && prevWs !== ws) {{ try {{ prevWs.close(); }} catch (_) {{}} }}
    liveFrameCount = 0;
    liveFpsTs = Date.now();
    $('tvFloatStat').textContent = wantCodec === 'h264'
      ? (want444 ? 'Mở H.264 4:4:4…' : 'Mở H.264…') : 'Mở Code 1:1…';

    ws.onopen = () => {{
      if (liveWs !== ws) return;
      videoSession.opened = performance.now();
      $('tvFloatStat').textContent = 'Đang nhận hình…';
      refreshStageMetrics();
      if (clipSyncEnabled && !viewOnlyMode) wsSendClipJson({{ type: 'enable', enabled: true }});
      lastWsRxTs = performance.now();
      const sendPing = () => {{
        if (liveWs !== ws || ws.readyState !== 1) return;
        if (performance.now() - lastWsRxTs > 9500) {{
          try {{ ws.close(); }} catch (_) {{}}
          return;
        }}
        videoSession?.ping();
      }};
      sendPing();
      wsPingTimer = setInterval(sendPing, 1500);
      abrStep = 0; abrHighStreak = 0; abrLowStreak = 0;
      if (motionTimer) clearInterval(motionTimer);
      _motionPrev = null; videoHighMotion = false; stillMotionTicks = 0;
      motionTimer = setInterval(sampleVideoMotion, 100);
      if (roiRefreshIv) clearInterval(roiRefreshIv);
      roiRefreshIv = setInterval(() => {{
        if (!liveRunning || twoState || animTarget) return;
        if ((viewZoom >= 1.38 && retinaZoomEnabled) || (viewZoom < 1.38 && crystal1xEnabled && !_singleSurfaceCrispActive() && !videoHighMotion)) {{
          requestRetinaRoi(false);
        }}
      }}, 900);
      if (!_singleSurfaceCrispActive()) scheduleRetinaRoi(520, true);
    }};

    ws.onmessage = (ev) => {{
      if (liveWs !== ws) return;
      lastWsRxTs = performance.now();
      if (ev.data instanceof ArrayBuffer) {{
        const dv = new DataView(ev.data);
        if (ev.data.byteLength > 1 && dv.getUint8(0) === 0x17) {{
          handleClipWsMessage(ev.data);
          return;
        }}
        if (!ev.data.byteLength) return;
        const kind = dv.getUint8(0);
        if (kind === 0x58) {{
          if (wantDesktop) videoSession?.prepareAvc(dv);
          return;
        }}
        if (kind === 0x57) {{
          if (wantAxis && !gotFirstFrame && !axisSocket && dv.byteLength === 3 &&
              dv.getUint8(1) === 1 && dv.getUint8(2) === 1) setAxisSocket(ws);
          return;
        }}
        if (kind === 0x56) {{
          if (videoSession) videoSession.acceptMode(dv);
          return;
        }}
        if ((kind === 0x48 && ev.data.byteLength > 25) ||
            (kind === 0x54 && ev.data.byteLength >= 22)) {{
          gotFirstFrame = true;
          wsReconnectAttempt = 0;
        }}
        if (ev.data.byteLength > 25 && kind === 0x48) {{
          decodeH264Packet(ev.data, dv);
        }} else {{
          decodeAndBlitTiles(ev.data);
        }}
      }}
    }};

    ws.onerror = () => {{
      if (liveWs !== ws) return;
      // Never permanently downgrade WS to HTTP 'turbo' (kills Linux mouse/scroll/keyboard input!).
      // ws.onclose handles clean backoff reconnect right after onerror.
      if (!gotFirstFrame && liveRunning) {{
        $('tvFloatStat').textContent = 'Đang nối lại WS...';
      }}
    }};

    ws.onclose = (event) => {{
      if (liveWs !== ws) return;
      if (touchLab) {{
        stopTouchSession(false);
        setAxisSocket(null);
      }}
      cancelMobileKeyboard();
      if (wsPingTimer) {{ clearInterval(wsPingTimer); wsPingTimer = null; }}
      cancelPendingClipAcks('ws_closed');
      resetVideoSession();
      closeH264Decoder();
      liveWs = null;
      if (!document.hidden && liveRunning && activeTab === 'live' && (liveMode === 'h264' || liveMode === 'ws')) {{
        wsReconnectAttempt = Math.min(8, wsReconnectAttempt + 1);
        const busy = event && event.code === 1013;
        const delayMs = busy ? Math.min(5000, 1000 + wsReconnectAttempt * 650)
          : Math.min(2500, 500 + wsReconnectAttempt * 400);
        $('tvFloatStat').textContent = busy
          ? 'Máy đích đang bận, tự thử lại sau ' + Math.ceil(delayMs / 1000) + ' giây…'
          : 'Đang nối lại WS...';
        wsReconnectTimer = setTimeout(() => {{
          if (!document.hidden && liveRunning && (liveMode === 'h264' || liveMode === 'ws')) startWsStream();
        }}, delayMs);
      }}
    }};
  }}

  function isCurrentHttpStream(generation, peer, mode) {{
    return liveRunning && activeTab === 'live' && !pausedByUser &&
      wsSessionGen === generation && currentPeer === peer && liveMode === mode;
  }}

  async function runTurboLoop() {{
    const generation = wsSessionGen, peer = currentPeer;
    const current = () => isCurrentHttpStream(generation, peer, 'turbo');
    liveFrameCount = 0;
    liveFpsTs = Date.now();
    livePrevSig = '';
    while (current()) {{
      if (document.visibilityState !== 'visible') {{
        await new Promise((r) => setTimeout(r, 300));
        continue;
      }}
      const mon = $('liveMonitor').value || '1';
      let {{ w, q, sub }} = parseQuality();
      const inMotion = (Date.now() - lastLocalInputTs) < 380 && (mouseDownBtn || tDirectDragging || tDoubleHoldDragging || dragLocked);
      if (inMotion && w >= 1920) {{
        w = mon === '0' ? 1920 : 1280;
        q = 70;
        sub = '1';
      }}
      const url = '/remote/frame.jpg?peer=' + encodeURIComponent(currentPeer)
        + '&monitor=' + encodeURIComponent(mon)
        + '&w=' + w + '&q=' + q + '&sub=' + sub + '&cursor=0'
        + (livePrevSig ? ('&prev=' + encodeURIComponent(livePrevSig)) : '')
        + '&_=' + Date.now();
      const t0 = performance.now();
      liveAbort = new AbortController();
      try {{
        const res = await fetch(url, {{ cache: 'no-store', signal: liveAbort.signal }});
        if (!current()) break;
        const rtt = Math.round(performance.now() - t0);
        if (res.status === 204) {{
          parseRectHeader(res.headers.get('X-Chimera-Rect'));
          parseCursorHeader(res.headers.get('X-Chimera-Cursor'));
          lastFrameRtt = rtt;
          $('tvFloatStat').textContent = (liveFpsVal ? liveFpsVal + ' FPS' : '1:1') + ' · ' + rtt + 'ms · Tĩnh';
          await new Promise((r) => setTimeout(r, 28));
          continue;
        }}
        if (!res.ok) {{
          $('tvFloatStat').textContent = 'Offline ' + res.status;
          livePrevSig = '';
          await new Promise((r) => setTimeout(r, 1000));
          continue;
        }}
        parseRectHeader(res.headers.get('X-Chimera-Rect'));
        parseCursorHeader(res.headers.get('X-Chimera-Cursor'));
        const mc = Number(res.headers.get('X-Chimera-Monitors') || '0');
        if (mc > 0) updateMonitorOptions(mc);
        const sig = res.headers.get('X-Chimera-Sig') || '';
        const blob = await res.blob();
        if (!current()) break;
        const nextUrl = URL.createObjectURL(blob);
        await new Promise((resolve) => {{
          const pre = new Image();
          pre.onload = () => resolve();
          pre.onerror = () => resolve();
          pre.src = nextUrl;
        }});
        if (!current()) {{ URL.revokeObjectURL(nextUrl); break; }}
        const oldUrl = liveBlobUrl;
        liveBlobUrl = nextUrl;
        tvImg.src = nextUrl;
        livePrevSig = sig;
        if (oldUrl) setTimeout(() => URL.revokeObjectURL(oldUrl), 120);
        refreshStageMetrics();

        liveFrameCount++;
        lastFrameKb = blob.size;
        lastFrameRtt = rtt;
        const now = Date.now();
        if (now - liveFpsTs >= 1000) {{
          liveFpsVal = Math.round((liveFrameCount * 1000) / (now - liveFpsTs));
          liveFrameCount = 0;
          liveFpsTs = now;
        }}
        $('tvFloatStat').textContent = Math.max(1, liveFpsVal) + ' FPS · ' + fmtBytes(lastFrameKb) + ' · ' + rtt + 'ms';
        await new Promise((r) => setTimeout(r, 6));
      }} catch (err) {{
        if (!current()) break;
        livePrevSig = '';
        $('tvFloatStat').textContent = 'Kết nối lại...';
        await new Promise((r) => setTimeout(r, 700));
      }}
    }}
  }}

  async function startLive() {{
    if (pausedByUser || activeTab !== 'live') return;
    stopLive();
    liveRunning = true;
    livePrevSig = '';
    $('btnLiveToggle').textContent = '⏸ Live';
    $('btnLiveToggle').classList.add('on');
    $('btnLiveToggle').setAttribute('aria-label', 'Tạm dừng xem màn hình');
    syncToolbarLabels();
    setTimeout(refreshStageMetrics, 30);
    const mon = $('liveMonitor').value || '1';
    const {{ w, q }} = parseQuality();
    if (liveMode === 'rtc') {{
      startRtcStream();
    }} else if (liveMode === 'h264' || liveMode === 'ws') {{
      startWsStream();
    }} else if (liveMode === 'mjpeg') {{
      const generation = wsSessionGen, peer = currentPeer;
      liveAbort = new AbortController();
      try {{
        const metaRes = await fetch('/remote/frame.jpg?peer=' + encodeURIComponent(peer) +
          '&monitor=' + mon + '&w=320&q=30', {{ cache: 'no-store', signal: liveAbort.signal }});
        if (!isCurrentHttpStream(generation, peer, 'mjpeg')) return;
        if (metaRes.ok) {{
          parseRectHeader(metaRes.headers.get('X-Chimera-Rect'));
          parseCursorHeader(metaRes.headers.get('X-Chimera-Cursor'));
        }}
      }} catch (_) {{}}
      if (!isCurrentHttpStream(generation, peer, 'mjpeg')) return;
      tvImg.src = '/remote/stream?peer=' + encodeURIComponent(peer)
        + '&monitor=' + encodeURIComponent(mon) + '&w=' + w + '&q=' + q + '&fps=20&cursor=0&_=' + Date.now();
      $('tvFloatStat').textContent = 'MJPEG · Màn ' + mon;
    }} else {{
      runTurboLoop();
    }}
    pollSmartContext();
    startClipSyncSession();
    if (smartCtxTimer) clearInterval(smartCtxTimer);
    smartCtxTimer = setInterval(() => {{
      if (liveRunning && activeTab === 'live' && document.visibilityState === 'visible') pollSmartContext();
    }}, 1600);
    if (!isTouchDevice) setTimeout(focusRemoteKeyboard, 80);
  }}

  // --- v36 APEX: Context Smart Bar + Magnetic UIA Snap + 3x Touch Loupe + Radial Wheel + Native Composer + Fit-App ---
  const CTX_PROFILES = {{
    browser: {{
      label: 'Chrome / Web',
      btns: [
        {{ t: '← Lùi', hk: ['alt', 'left'] }},
        {{ t: '↻ Tải lại', hk: ['ctrl', 'r'] }},
        {{ t: '+ Tab', hk: ['ctrl', 't'] }},
        {{ t: '✕ Tab', hk: ['ctrl', 'w'] }},
        {{ t: '🔍 URL', act: 'url' }},
      ],
    }},
    ide: {{
      label: 'IDE / AI',
      btns: [
        {{ t: '💬 Soạn Prompt', pri: true, act: 'compose' }},
        {{ t: '📷 Gửi ảnh', act: 'photo' }},
        {{ t: '⏎ Gửi', hk: ['enter'] }},
        {{ t: 'Lưu', hk: ['ctrl', 's'] }},
        {{ t: 'Alt+Tab', hk: ['alt', 'tab'] }},
      ],
    }},
    chat: {{
      label: 'Chat',
      btns: [
        {{ t: '💬 Nhắn tin', pri: true, act: 'compose' }},
        {{ t: '📷 Ảnh', act: 'photo' }},
        {{ t: '📋 Dán', act: 'paste' }},
        {{ t: '⏎ Gửi', hk: ['enter'] }},
        {{ t: 'Esc', hk: ['esc'] }},
      ],
    }},
    terminal: {{
      label: 'Terminal',
      btns: [
        {{ t: '💬 Lệnh', pri: true, act: 'compose' }},
        {{ t: 'Ctrl+C', hk: ['ctrl', 'c'] }},
        {{ t: '↑ Cũ', hk: ['up'] }},
        {{ t: 'Tab', hk: ['tab'] }},
        {{ t: '⏎', hk: ['enter'] }},
      ],
    }},
    explorer: {{
      label: 'Thư mục',
      btns: [
        {{ t: '← Lên', hk: ['alt', 'up'] }},
        {{ t: 'Copy', hk: ['ctrl', 'c'] }},
        {{ t: 'Paste', hk: ['ctrl', 'v'] }},
        {{ t: 'Đổi tên', hk: ['f2'] }},
        {{ t: 'Alt+Tab', hk: ['alt', 'tab'] }},
      ],
    }},
    desktop: {{
      label: 'Desktop',
      btns: [
        {{ t: '💬 Soạn chữ', pri: true, act: 'compose' }},
        {{ t: '📷 Gửi ảnh', act: 'photo' }},
        {{ t: 'Alt+Tab', hk: ['alt', 'tab'] }},
        {{ t: 'Copy', hk: ['ctrl', 'c'] }},
        {{ t: 'Paste', hk: ['ctrl', 'v'] }},
      ],
    }},
  }};
  let lastCtxProfileRendered = '';

  function renderContextBar(profile, procName) {{
    const key = CTX_PROFILES[profile] ? profile : 'desktop';
    const def = CTX_PROFILES[key];
    const shortProc = (procName || '').replace(/\\.exe$/i, '').slice(0, 14);
    $('tvCtxApp').textContent = shortProc || def.label;
    if (touchControlPage) $('tvCtxApp').title = shortProc || def.label;
    if (key === lastCtxProfileRendered) return;
    lastCtxProfileRendered = key;
    const host = $('tvCtxBtns');
    host.innerHTML = '';
    def.btns.forEach((b) => {{
      const el = document.createElement('button');
      el.type = 'button';
      el.className = 'tv-ctx-btn' + (b.pri ? ' pri' : '');
      el.textContent = b.t;
      if (touchControlPage) el.title = b.t;
      el.addEventListener('click', () => {{
        if (b.hk) {{
          const kStr = b.hk.join(',');
          if (kStr === 'ctrl,c' || kStr === 'ctrl,shift,c') {{
            syncAndCopyRemote(b.hk);
          }} else if (kStr === 'ctrl,v' || kStr === 'ctrl,shift,v') {{
            syncLocalThenPaste(b.hk);
          }} else {{
            sendInputFast({{ op: 'hotkey', keys: b.hk }});
          }}
        }} else if (b.act === 'compose') {{
          openNativeComposer();
        }} else if (b.act === 'photo') {{
          openPhotoTray();
        }} else if (b.act === 'paste') {{
          syncLocalThenPaste(['ctrl', 'v']);
        }} else if (b.act === 'url') {{
          sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'l'] }});
          setTimeout(() => openNativeComposer(), 90);
        }}
      }});
      host.appendChild(el);
    }});
  }}
  renderContextBar('desktop', '');

  async function pollSmartContext() {{
    if (viewOnlyMode || !liveRunning || activeTab !== 'live') return;
    const generation = wsSessionGen, peer = currentPeer;
    try {{
      const r = await rcCall('smart_context', {{ max_elements: 24 }}, 4500);
      if (viewOnlyMode || !liveRunning || peer !== currentPeer || generation !== wsSessionGen) return;
      if (r && r.ok) {{
        smartCtx = r;
        mobileFitOn = Boolean(r.mobile_fit_active);
        renderContextBar(r.profile || 'desktop', r.process || '');
        if ($('btnFitApp')) {{
          $('btnFitApp').classList.toggle('on', mobileFitOn);
          $('btnFitApp').textContent = mobileFitOn ? '📱 Trả về' : '📱 Khớp ĐT';
        }}
      }}
    }} catch (_) {{}}
  }}

  function updateMagneticSnap(dx, dy) {{
    if (!snapEnabled || !isTouchDevice || !smartCtx || !(smartCtx.elements || []).length) {{
      activeSnapEl = null;
      tvSnapBox.classList.add('hidden');
      return null;
    }}
    let best = null, bestScore = 1e9;
    const els = smartCtx.elements;
    for (let i = 0; i < els.length; i++) {{
      const e = els[i];
      const pad = 22;
      if (dx >= e.x - pad && dx <= e.x + e.w + pad && dy >= e.y - pad && dy <= e.y + e.h + pad) {{
        const dist = Math.hypot(dx - e.cx, dy - e.cy);
        const areaPenalty = (e.w * e.h) * 0.00015;
        const sc = dist + areaPenalty;
        if (sc < bestScore) {{ bestScore = sc; best = e; }}
      }}
    }}
    activeSnapEl = best;
    if (!best) {{
      tvSnapBox.classList.add('hidden');
      return null;
    }}
    const p0 = desktopToStageFast(best.x, best.y);
    const p1 = desktopToStageFast(best.x + best.w, best.y + best.h);
    tvSnapBox.style.transform = 'translate3d(' + p0.x.toFixed(1) + 'px,' + p0.y.toFixed(1) + 'px,0)';
    tvSnapBox.style.width = Math.max(12, p1.x - p0.x).toFixed(1) + 'px';
    tvSnapBox.style.height = Math.max(12, p1.y - p0.y).toFixed(1) + 'px';
    tvSnapLbl.textContent = best.name || best.role || 'Nút';
    tvSnapBox.classList.remove('hidden');
    return best;
  }}

  // Precision 3x HD Touch Loupe (renders live from sharpest active video/canvas surface!)
  function showTouchLoupe(stageX, stageY, deskX, deskY) {{
    const lx = Math.max(66, Math.min(mStageW - 66, stageX));
    const ly = (stageY > 148) ? (stageY - 84) : (stageY + 84);
    tvLoupe.style.transform = 'translate3d(' + lx.toFixed(1) + 'px,' + ly.toFixed(1) + 'px,0)';
    tvLoupe.classList.remove('hidden');
    let src = null, sw = 0, sh = 0;
    if (liveMode === 'rtc' && tvVideo.videoWidth > 0) {{
      src = tvVideo; sw = tvVideo.videoWidth; sh = tvVideo.videoHeight;
    }} else if (liveMode === 'h264' && glActive && tvGlCanvas.width > 0) {{
      src = tvGlCanvas; sw = tvGlCanvas.width; sh = tvGlCanvas.height;
    }} else if (tvCanvas.width > 0) {{
      src = tvCanvas; sw = tvCanvas.width; sh = tvCanvas.height;
    }}
    if (!src || !sw || !sh) return;
    const rx = (deskX - liveRect.left) / Math.max(1, liveRect.width);
    const ry = (deskY - liveRect.top) / Math.max(1, liveRect.height);
    const cx = rx * sw;
    const cy = ry * sh;
    const crop = Math.max(48, Math.round(sw / 13));
    tvLoupeCtx.clearRect(0, 0, 160, 160);
    tvLoupeCtx.imageSmoothingEnabled = true;
    try {{
      tvLoupeCtx.drawImage(src, cx - crop / 2, cy - crop / 2, crop, crop, 0, 0, 160, 160);
    }} catch (_) {{}}
  }}
  function hideTouchLoupe() {{
    tvLoupe.classList.add('hidden');
  }}

  // Floating 8-Way Radial Action Wheel (1-thumb 0.2s flick for Copy/Paste/Undo/Enter/Alt+Tab/Photo/Esc/Compose!)
  const RADIAL_DIRS = [
    {{ lbl: 'Copy', ang: -90, act: () => syncAndCopyRemote(['ctrl', 'c']) }},
    {{ lbl: '📷 Ảnh', ang: -45, act: () => openPhotoTray() }},
    {{ lbl: 'Enter ↵', ang: 0, act: () => sendInputFast({{ op: 'hotkey', keys: ['enter'] }}) }},
    {{ lbl: '💬 Soạn', ang: 45, act: () => openNativeComposer() }},
    {{ lbl: 'Paste', ang: 90, act: () => syncLocalThenPaste(['ctrl', 'v']) }},
    {{ lbl: 'Esc', ang: 135, act: () => sendInputFast({{ op: 'hotkey', keys: ['esc'] }}) }},
    {{ lbl: 'Undo', ang: 180, act: () => sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'z'] }}) }},
    {{ lbl: 'Alt+Tab', ang: -135, act: () => sendInputFast({{ op: 'hotkey', keys: ['alt', 'tab'] }}) }},
  ];
  const radialEls = [];
  RADIAL_DIRS.forEach((d, idx) => {{
    const el = document.createElement('div');
    el.className = 'tv-rw-item';
    const rad = (d.ang * Math.PI) / 180;
    el.style.transform = 'translate(' + Math.round(Math.cos(rad) * 76) + 'px,' + Math.round(Math.sin(rad) * 76) + 'px)';
    el.textContent = d.lbl;
    tvRadialWheel.appendChild(el);
    radialEls.push(el);
  }});
  let radialOrigin = null;
  let radialActiveIdx = -1;
  tvRadialOrb.addEventListener('touchstart', (ev) => {{
    ev.stopPropagation(); ev.preventDefault();
    const t = ev.touches[0];
    radialOrigin = {{ x: t.clientX, y: t.clientY }};
    radialActiveIdx = -1;
    tvRadialOrb.classList.add('open');
    tvRadialWheel.classList.remove('hidden');
    $('tvRwCenter').innerHTML = 'Quẹt<br>lệnh';
    radialEls.forEach((e) => e.classList.remove('active'));
  }}, {{ passive: false }});
  tvRadialOrb.addEventListener('touchmove', (ev) => {{
    if (!radialOrigin) return;
    ev.stopPropagation(); ev.preventDefault();
    const t = ev.touches[0];
    const dx = t.clientX - radialOrigin.x;
    const dy = t.clientY - radialOrigin.y;
    const dist = Math.hypot(dx, dy);
    if (dist < 22) {{
      radialActiveIdx = -1;
      $('tvRwCenter').innerHTML = 'Quẹt<br>lệnh';
      radialEls.forEach((e) => e.classList.remove('active'));
      return;
    }}
    let deg = Math.atan2(dy, dx) * (180 / Math.PI);
    let bestI = 0, bestDiff = 999;
    RADIAL_DIRS.forEach((d, idx) => {{
      let df = Math.abs(deg - d.ang);
      if (df > 180) df = 360 - df;
      if (df < bestDiff) {{ bestDiff = df; bestI = idx; }}
    }});
    if (bestI !== radialActiveIdx) {{
      radialActiveIdx = bestI;
      try {{ if (navigator.vibrate) navigator.vibrate(6); }} catch (_) {{}}
    }}
    $('tvRwCenter').textContent = RADIAL_DIRS[bestI].lbl;
    radialEls.forEach((e, idx) => e.classList.toggle('active', idx === bestI));
  }}, {{ passive: false }});
  tvRadialOrb.addEventListener('touchend', (ev) => {{
    ev.stopPropagation(); ev.preventDefault();
    const pick = radialActiveIdx;
    radialOrigin = null; radialActiveIdx = -1;
    tvRadialOrb.classList.remove('open');
    tvRadialWheel.classList.add('hidden');
    if (pick >= 0 && RADIAL_DIRS[pick]) {{
      showImeBadge('🎡 ' + RADIAL_DIRS[pick].lbl, 1100);
      RADIAL_DIRS[pick].act();
    }}
  }}, {{ passive: false }});
  tvRadialOrb.addEventListener('click', (ev) => {{
    ev.stopPropagation();
    openNativeComposer();
  }});

  // Native iOS Multi-Line Text/Voice/Photo Composer Modal
  function openNativeComposer() {{
    hideKbHintChip();
    closeMobileKeyboard();
    $('tvComposerModal').classList.remove('hidden');
    if (pendingPhoto) {{
      $('tvCompThumb').src = $('tvPhotoThumb').src;
      $('tvCompPhotoMeta').textContent = $('tvPhotoMeta').textContent;
      $('tvCompPhotoPrev').classList.remove('hidden');
    }} else {{
      $('tvCompPhotoPrev').classList.add('hidden');
    }}
    try {{ $('tvCompText').focus({{ preventScroll: true }}); }} catch (_) {{}}
  }}
  function closeNativeComposer() {{
    $('tvComposerModal').classList.add('hidden');
    try {{ $('tvCompText').blur(); }} catch (_) {{}}
  }}
  async function submitNativeComposer(pressEnter) {{
    const txt = ($('tvCompText').value || '').normalize('NFC');
    if (pendingPhoto) {{
      tvKeyInp.value = txt;
      closeNativeComposer();
      await sendPendingPhoto(pressEnter);
      $('tvCompText').value = '';
      return;
    }}
    if (!txt && !pressEnter) {{ closeNativeComposer(); return; }}
    if (txt) {{
      await sendInputFast({{ op: 'type_text', text: txt, press_enter: pressEnter }});
    }} else if (pressEnter) {{
      await sendInputFast({{ op: 'hotkey', keys: ['enter'] }});
    }}
    $('tvCompText').value = '';
    closeNativeComposer();
    showImeBadge(pressEnter ? '🚀 Đã gửi vào ' + currentPeer : '✅ Đã dán chữ vào ' + currentPeer, 1500);
  }}
  $('btnCompClose').addEventListener('click', closeNativeComposer);
  $('tvComposerModal').addEventListener('click', (ev) => {{ if (ev.target === $('tvComposerModal')) closeNativeComposer(); }});
  $('btnCompSendEnter').addEventListener('click', () => submitNativeComposer(true));
  $('btnCompPasteOnly').addEventListener('click', () => submitNativeComposer(false));
  $('btnCompCam').addEventListener('click', () => $('tvCamInp').click());
  $('btnCompPick').addEventListener('click', () => $('tvPhotoInp').click());
  $('btnCompPhotoClr').addEventListener('click', () => {{ closePhotoTray(true); $('tvCompPhotoPrev').classList.add('hidden'); }});
  $('btnCompGetClip').addEventListener('click', async () => {{
    const r = await rcCall('clipboard_get');
    if (r && r.ok && r.text) {{ $('tvCompText').value = r.text; }}
  }});

  // Mobile Fit-App Mode (resizes active PC window to portrait ratio & zooms cleanly onto it!)
  $('btnFitApp').addEventListener('click', async (ev) => {{
    const want = !mobileFitOn;
    const r = await rcCall('fit_window_mobile', {{ enable: want, target_w: 540, target_h: 940 }});
    if (!r || !r.ok) {{
      setToast('Không khớp cửa sổ: ' + ((r && r.error) || 'failed'), 'err');
      return;
    }}
    mobileFitOn = Boolean(r.active);
    syncToolbarLabels();
    if (mobileFitOn && r.rect && r.rect.width > 100) {{
      const wRect = r.rect;
      const targetZ = Math.min(3.4, Math.max(1.4, (liveRect.width / wRect.width) * 0.92));
      const cx = wRect.left + wRect.width / 2;
      const cy = wRect.top + wRect.height / 2;
      const rx = (cx - liveRect.left) / Math.max(1, liveRect.width);
      const ry = (cy - liveRect.top) / Math.max(1, liveRect.height);
      const bx = mBaseLeft + rx * mBaseW;
      const by = mBaseTop + ry * mBaseH;
      const c = clampPanFor(targetZ, mStageW / 2 - bx * targetZ, mStageH / 2 - by * targetZ);
      animTarget = {{ z: c.z, px: c.px, py: c.py }};
      scheduleRaf();
      setToast('📱 Đã co cửa sổ vừa khít màn điện thoại', 'ok');
    }} else {{
      resetZoom(true);
      setToast('Đã trả cửa sổ về kích thước gốc', 'ok');
    }}
    blurAndRearmKb(ev.currentTarget);
  }});

  // --- Unified 120Hz Binary WS + HTTP Fallback Input Engine ---
  let pendingMove = null;
  let moveInFlight = false;
  let lastWsMoveTs = 0;
  let pendingScrollV = 0;
  let pendingScrollH = 0;
  let scrollFlushTimer = null;

  async function sendInputFast(payload) {{
    if (viewOnlyMode) return {{ ok: true, blocked: 'view_only' }};
    if (pausedByUser && !liveRunning && activeTab === 'live') return {{ ok: false, blocked: 'paused' }};
    if (touchLab && ['move', 'mouse_down', 'mouse_up', 'click', 'scroll', 'type_text', 'hotkey'].includes(payload.op) &&
        !canSendTouchPointer(payload.op === 'mouse_up')) return {{ok: false, blocked: 'inactive'}};
    if (touchLab && (payload.op === 'mouse_down' || payload.op === 'mouse_up' || payload.op === 'click')) {{
      // Button packets already carry the exact pointer position. A coalesced
      // move must never overtake them, even on a quick down/move/up sequence.
      cancelMoveTail();
      cancelContextTap();
    }}
    if (payload.op === 'type_text' && /[^\\x00-\\x7F]/.test(String(payload.text || ''))) {{
      remoteClipDirtyByTypeText = true;
    }}
    lastLocalInputTs = Date.now();
    if (payload.op !== 'move') {{
      stillMotionTicks = 0;
      if (roiActive && viewZoom < 1.38) {{
        if (payload.op === 'scroll') {{
          clearRetinaOverlay();
        }} else {{
          // Zero-Blink 48-Tile Invalidation: clear ONLY tiles around cursor/typing caret; 85%+ of screen stays 4:4:4!
          const tx = payload.use_current ? cursorX : (typeof payload.x === 'number' ? payload.x : cursorX);
          const ty = payload.use_current ? cursorY : (typeof payload.y === 'number' ? payload.y : cursorY);
          invalidateCrystalAroundPoint(tx, ty, payload.op === 'type_text' ? 2 : 1);
        }}
      }}
      if ((viewZoom >= 1.38 && retinaZoomEnabled) || (viewZoom < 1.38 && crystal1xEnabled)) {{
        const settleMs = (payload.op === 'scroll') ? 190 : (viewZoom >= 1.38 ? 140 : 220);
        scheduleRetinaRoi(settleMs, true);
      }}
    }} else if (!localCursorEnabled && roiActive && viewZoom < 1.38) {{
      stillMotionTicks = 0;
      invalidateCrystalAroundPoint(typeof payload.x === 'number' ? payload.x : cursorX, typeof payload.y === 'number' ? payload.y : cursorY, 0);
    }}
    if (_wsReady()) {{
      const op = payload.op;
      if (op === 'move') {{ wsSendMoveBin(payload.x, payload.y); return {{ ok: true }}; }}
      if (op === 'mouse_down' || op === 'mouse_up') {{
        const tx = payload.use_current ? cursorX : payload.x;
        const ty = payload.use_current ? cursorY : payload.y;
        wsSendBtnBin(payload.button || 'left', op === 'mouse_down', tx, ty);
        return {{ ok: true }};
      }}
      if (op === 'click') {{
        const tx = payload.use_current ? cursorX : payload.x;
        const ty = payload.use_current ? cursorY : payload.y;
        wsSendClickBin(payload.button || 'left', Boolean(payload.double), tx, ty);
        return {{ ok: true }};
      }}
      if (op === 'scroll') {{
        wsSendScrollBin(payload.hdelta || 0, payload.delta || 0, payload.use_current ? null : {{ x: payload.x, y: payload.y }});
        return {{ ok: true }};
      }}
      wsSendJsonTagged(0x10, payload);
      return {{ ok: true }};
    }}
    try {{
      const res = await fetch('/remote/input', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(Object.assign({{ peer: currentPeer }}, payload)),
      }});
      return await res.json().catch(() => ({{ ok: false }}));
    }} catch (_) {{
      return {{ ok: false }};
    }}
  }}

  function queueCursorMove(x, y, preserveFloat = false) {{
    const minX = liveRect.left;
    const maxX = liveRect.left + liveRect.width - 1;
    const minY = liveRect.top;
    const maxY = liveRect.top + liveRect.height - 1;
    const cxF = Math.max(minX, Math.min(maxX, x));
    const cyF = Math.max(minY, Math.min(maxY, y));
    if (preserveFloat) {{
      cursorXf = cxF;
      cursorYf = cyF;
    }} else {{
      cursorXf = Math.round(cxF);
      cursorYf = Math.round(cyF);
    }}
    cursorX = Math.round(cursorXf);
    cursorY = Math.round(cursorYf);
    lastLocalInputTs = Date.now();
    cursorDirty = true;
    scheduleRaf();
    if (_wsReady()) {{
      const now = performance.now();
      const minIv = _rtcInReady() ? 4 : (touchLab ? 8 : 12);
      if (now - lastWsMoveTs >= minIv) {{
        lastWsMoveTs = now;
        if (wsMoveTailTimer) {{ clearTimeout(wsMoveTailTimer); wsMoveTailTimer = null; }}
        wsSendMoveBin(cursorX, cursorY);
      }} else if (!wsMoveTailTimer) {{
        wsMoveTailTimer = setTimeout(() => {{
          wsMoveTailTimer = null;
          if (_wsReady()) {{
            lastWsMoveTs = performance.now();
            wsSendMoveBin(cursorX, cursorY);
          }}
        }}, touchLab ? Math.max(1, Math.ceil(minIv - (now - lastWsMoveTs))) : minIv + 4);
      }}
      return;
    }}
    pendingMove = {{ x: cursorX, y: cursorY }};
    flushQueuedMove();
  }}

  function queueCursorMoveDelta(dx, dy) {{
    if (Math.abs(cursorXf - cursorX) > 2) cursorXf = cursorX;
    if (Math.abs(cursorYf - cursorY) > 2) cursorYf = cursorY;
    queueCursorMove(cursorXf + dx, cursorYf + dy, true);
  }}

  async function flushQueuedMove() {{
    if (moveInFlight || !pendingMove) return;
    moveInFlight = true;
    const target = pendingMove;
    pendingMove = null;
    try {{
      await sendInputFast({{ op: 'move', x: target.x, y: target.y }});
    }} finally {{
      moveInFlight = false;
      if (pendingMove) flushQueuedMove();
    }}
  }}

  function _scrollGain() {{
    const hRatio = (liveRect.height || 1080) / Math.max(180, mBaseH * Math.max(1.0, viewZoom));
    return Math.max(1.6, Math.min(6.4, hRatio * 1.25));
  }}

  function _toSmoothScrollUnits(val) {{
    let v = Math.round(val);
    if (v === 0) return 0;
    // Mutter scales smooth detents by .65 and clips at 180 axis units.
    // Reserve multiples of 120 for physical wheel and step-button input.
    const limit = touchLab ? 276 : 420;
    v = Math.max(-limit, Math.min(limit, v));
    if (Math.abs(v) % 120 === 0) v += Math.sign(v) * (touchLab ? -1 : 1);
    return v;
  }}

  function _flushSmoothScrollNow() {{
    const rawV = smoothScrAccV;
    const rawH = smoothScrAccH;
    const usePt = smoothScrPt;
    if (!touchLab) smoothScrPt = null;
    // Emit at the nearest whole unit. Retained fractions compensate the
    // next sample in either direction, including the last half-speed frame.
    const threshold = touchLab ? .5 : 1;
    const pixelMode = smoothPixelMode;
    const convert = pixelMode >= 0
      ? value => Math.max(-2880, Math.min(2880, Math.round(value)))
      : _toSmoothScrollUnits;
    const sendV = Math.abs(rawV) >= threshold ? convert(rawV) : 0;
    const sendH = Math.abs(rawH) >= threshold ? convert(rawH) : 0;
    if (sendV !== 0) smoothScrAccV -= touchLab ? sendV : rawV;
    if (sendH !== 0) smoothScrAccH -= touchLab ? sendH : rawH;
    if (sendV === 0 && sendH === 0) return;
    if (viewOnlyMode || (touchLab && (!liveRunning || document.hidden))) return;
    if (touchLab) {{
      if (Math.abs(smoothScrAccV) >= 1 || Math.abs(smoothScrAccH) >= 1) {{
        armScrollFlush(8);
      }} else {{
        smoothScrPt = null;
      }}
    }}
    lastLocalInputTs = Date.now();
    stillMotionTicks = 0;
    if (roiActive && viewZoom < 1.38) clearRetinaOverlay();
    // Keep the image and its hit-test transform registered on direct touch.
    if (!touchLab && (isTouchDevice || lastInputWasTouch) && viewZoom <= 1.02 && sendV !== 0) {{
      scrollPredY = Math.max(-10, Math.min(10, scrollPredY + (sendV / 42)));
      viewDirty = true;
      scheduleRaf();
    }}
    const nowRoi = performance.now();
    if (((viewZoom >= 1.38 && retinaZoomEnabled) || (viewZoom < 1.38 && crystal1xEnabled)) && (nowRoi - lastScrollRoiTs) >= 85) {{
      lastScrollRoiTs = nowRoi;
      scheduleRetinaRoi(220, true);
    }}
    if (pixelMode >= 0) {{
      if (canSendTouchPointer()) sendPixelScroll(sendH, sendV, usePt, pixelMode);
      return;
    }}
    if (_wsReady()) {{
      wsSendScrollBin(sendH, sendV, usePt, true);
      return;
    }}
    const body = {{ op: 'scroll', delta: sendV, hdelta: sendH, use_current: !usePt }};
    if (usePt) {{ body.x = usePt.x; body.y = usePt.y; }}
    sendInputFast(body);
  }}

  function armScrollFlush(delay) {{
    if (smoothScrTimer) return;
    smoothScrTimer = setTimeout(() => {{
      smoothScrTimer = null;
      lastSmoothScrTs = performance.now();
      _flushSmoothScrollNow();
    }}, Math.max(1, Math.ceil(delay)));
  }}

  function queueSmoothScroll(vUnits, hUnits = 0, pt = null, pixelMode = -1) {{
    if (touchLab) {{
      if (viewOnlyMode || !liveRunning || document.hidden) return;
      // Bound outstanding motion to eight packets, even if a suspended tab
      // delivers a burst. Preserve sub-unit remainders in both directions.
      if (smoothPixelMode !== pixelMode) {{
        if (smoothScrTimer) clearTimeout(smoothScrTimer);
        smoothScrTimer = null;
        smoothScrAccV = smoothScrAccH = 0;
        smoothPixelMode = pixelMode;
        lastSmoothScrTs = -Infinity;
      }}
      const maxUnits = 8 * (pixelMode >= 0 ? 2880 : 276);
      const add = (total, delta) => Math.max(-maxUnits, Math.min(maxUnits, total + delta));
      smoothScrAccV = add(smoothScrAccV, vUnits);
      smoothScrAccH = add(smoothScrAccH, hUnits);
      smoothScrPt = pt;
    }} else {{
      smoothScrAccV += vUnits;
      smoothScrAccH += hUnits;
      if (pt) smoothScrPt = pt;
    }}
    const now = performance.now();
    const minIv = touchLab || _rtcInReady() ? 8 : 12;
    const remaining = minIv - (now - lastSmoothScrTs);
    if (remaining <= 0) {{
      lastSmoothScrTs = now;
      if (smoothScrTimer) {{ clearTimeout(smoothScrTimer); smoothScrTimer = null; }}
      _flushSmoothScrollNow();
    }} else {{
      armScrollFlush(touchLab ? remaining : minIv + 2);
    }}
  }}

  function queueScroll(vDelta, hDelta = 0, pt = null) {{
    pendingScrollV += vDelta;
    pendingScrollH += hDelta;
    if (scrollFlushTimer) return;
    scrollFlushTimer = setTimeout(() => {{
      scrollFlushTimer = null;
      const v = Math.round(pendingScrollV);
      const h = Math.round(pendingScrollH);
      pendingScrollV = 0;
      pendingScrollH = 0;
      if (v === 0 && h === 0) return;
      const body = {{ op: 'scroll', delta: v, hdelta: h, use_current: !pt }};
      if (pt) {{ body.x = pt.x; body.y = pt.y; }}
      sendInputFast(body);
    }}, 14);
  }}

  let _lastHapticTs = 0;
  function triggerHaptic(ms = 8) {{
    if (!hapticEnabled) return;
    const now = performance.now();
    if (now - _lastHapticTs < 38) return;
    _lastHapticTs = now;
    try {{ if (ms && navigator.vibrate) navigator.vibrate(ms); }} catch (_) {{}}
    // iOS 17.4+/18+ hardware Taptic Engine pulse via hidden native <input type="checkbox" switch>
    try {{
      const lbl = $('tvHapticLabel');
      if (lbl && isTouchDevice && !isKeyDrawerOpen()) lbl.click();
    }} catch (_) {{}}
  }}

  function showRipple(stageX, stageY, isRight = false) {{
    const d = document.createElement('div');
    const cls = (isRight === 'middle') ? ' mclick' : (isRight ? ' rclick' : '');
    d.className = 'tv-ripple' + cls;
    d.style.left = stageX.toFixed(1) + 'px';
    d.style.top = stageY.toFixed(1) + 'px';
    tvStage.appendChild(d);
    setTimeout(() => d.remove(), 350);
  }}

  function isOverlayControl(target) {{
    return Boolean(target && target.closest && target.closest('.tv-float-bar, .tv-edge-notch, .tv-popover, .tv-spotlight, .tv-key-drawer, .tv-thumb-dock, .tv-kb-hint-chip, .tv-radial-orb, .tv-radial-wheel, .tv-composer-modal, .tv-mouse-capsule, .tv-edge-scroll-rail, .tv-gyro-badge'));
  }}

  function pulseCursorTap(hapticMs = 8) {{
    tvCursor.classList.add('tapping');
    setTimeout(() => tvCursor.classList.remove('tapping'), 130);
    if (hapticMs) triggerHaptic(hapticMs);
  }}

  // --- 1) Desktop Native Mouse & Wheel (Zero-Latency Hover, Live Drag, L/M/R Click, Scroll, Ctrl+Zoom) ---
  let mouseDownBtn = null;
  const isDesktopPointer = (ev) => (ev && (ev.pointerType === 'mouse' || ev.pointerType === 'pen'));

  tvStage.addEventListener('pointerdown', (ev) => {{
    if (!isDesktopPointer(ev) || isOverlayControl(ev.target)) return;
    ev.preventDefault();
    syncStageBoxFast();
    flushPcTypeBuffer();
    focusRemoteKeyboard();
    tvStage.classList.add('desktop-active');
    wakeFloatBar();
    const pt = clientToDesktop(ev.clientX, ev.clientY);
    if (!pt) return;
    cursorX = pt.x; cursorY = pt.y;
    pendingMove = null;
    if (wsMoveTailTimer) {{ clearTimeout(wsMoveTailTimer); wsMoveTailTimer = null; }}
    const btn = ev.button === 2 ? 'right' : (ev.button === 1 ? 'middle' : 'left');
    mouseDownBtn = btn;
    try {{ tvStage.setPointerCapture(ev.pointerId); }} catch (_) {{}}
    showRipple(ev.clientX - mStageLeft, ev.clientY - mStageTop, btn === 'right');
    sendInputFast({{ op: 'mouse_down', x: pt.x, y: pt.y, button: btn }});
  }});

  let _sawRawMouse = false;
  function handleDesktopMouseMove(ev) {{
    if (!isDesktopPointer(ev) || isOverlayControl(ev.target) || isTouchHover(ev)) return;
    if (ev.pointerType === 'mouse' && lastInputWasTouch && !isTouchDevice) {{
      lastInputWasTouch = false;
      syncToolbarLabels();
    }}
    if (document.body.classList.contains('live-full') && ev.clientY <= 10) {{
      wakeFloatBar(2800);
    }}
    const pt = clientToDesktop(ev.clientX, ev.clientY);
    if (!pt) return;
    queueCursorMove(pt.x, pt.y);
  }}
  if ('onpointerrawupdate' in window) {{
    tvStage.addEventListener('pointerrawupdate', (ev) => {{
      if (!isDesktopPointer(ev) || !_rtcInReady()) return;
      _sawRawMouse = true;
      handleDesktopMouseMove(ev);
    }});
  }}
  tvStage.addEventListener('pointermove', (ev) => {{
    if (_sawRawMouse && _rtcInReady() && isDesktopPointer(ev)) {{
      if (document.body.classList.contains('live-full') && ev.clientY <= 10) wakeFloatBar(2800);
      return;
    }}
    handleDesktopMouseMove(ev);
  }});

  tvStage.addEventListener('pointerup', (ev) => {{
    if (!isDesktopPointer(ev) || !mouseDownBtn) return;
    ev.preventDefault();
    syncStageBoxFast();
    const pt = clientToDesktop(ev.clientX, ev.clientY) || {{ x: cursorX, y: cursorY }};
    const btn = mouseDownBtn;
    mouseDownBtn = null;
    try {{ tvStage.releasePointerCapture(ev.pointerId); }} catch (_) {{}}
    pendingMove = null;
    if (wsMoveTailTimer) {{ clearTimeout(wsMoveTailTimer); wsMoveTailTimer = null; }}
    sendInputFast({{ op: 'mouse_up', x: pt.x, y: pt.y, button: btn }});
  }});

  tvStage.addEventListener('pointercancel', (ev) => {{
    if (isDesktopPointer(ev) && mouseDownBtn) {{
      const btn = mouseDownBtn;
      mouseDownBtn = null;
      sendInputFast({{ op: 'mouse_up', use_current: true, button: btn }});
    }}
  }});

  tvStage.addEventListener('contextmenu', (ev) => {{
    if (!isOverlayControl(ev.target)) ev.preventDefault();
  }});

  tvStage.addEventListener('wheel', (ev) => {{
    if (isOverlayControl(ev.target)) return;
    ev.preventDefault();
    syncStageBoxFast();
    const dmScale = ev.deltaMode === 1 ? 40 : (ev.deltaMode === 2 ? 480 : 1);
    const dyPx = ev.deltaY * dmScale;
    const dxPx = ev.deltaX * dmScale;
    if (ev.ctrlKey) {{
      const factor = dyPx < 0 ? 1.18 : 0.85;
      zoomAroundStagePoint(viewZoom * factor, ev.clientX - mStageLeft, ev.clientY - mStageTop, false);
      syncToolbarLabels();
      return;
    }}
    const pt = clientToDesktop(ev.clientX, ev.clientY);
    // Smooth Precision Touchpad / MacBook trackpad (pixel deltaMode=0 with small smooth steps) -> 60FPS liquid scroll!
    const isSmoothPad = (ev.deltaMode === 0) && (Math.abs(dyPx) < 48) && (Math.abs(dxPx) < 48);
    if (isSmoothPad) {{
      queueSmoothScroll(-dyPx * 1.45, dxPx * 1.25, pt);
      return;
    }}
    const vSteps = dyPx ? Math.max(1, Math.min(4, Math.round(Math.abs(dyPx) / 95))) : 0;
    const hSteps = dxPx ? Math.max(1, Math.min(3, Math.round(Math.abs(dxPx) / 95))) : 0;
    const vDelta = vSteps ? -Math.sign(dyPx) * (vSteps * 120) : 0;
    const hDelta = hSteps ? Math.sign(dxPx) * (hSteps * 120) : 0;
    queueScroll(vDelta, hDelta, pt);
  }}, {{ passive: false }});

  // --- 2) CHIMERA Omni-Keyboard v28 (PC IME/UniKey Proxy + iPhone Live Telex Prefix-Diff + Sticky Modifiers) ---
  const SPECIAL_KEY_MAP = {{
    Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc',
    Delete: 'delete', Insert: 'insert', Home: 'home', End: 'end',
    PageUp: 'pageup', PageDown: 'pagedown',
    ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
    ' ': 'space',
  }};
  for (let fi = 1; fi <= 12; fi++) SPECIAL_KEY_MAP['F' + fi] = 'f' + fi;

  const KB_SENTINEL = '\\u200B';
  let kbLiveMode = true;
  let kbPrevRaw = '';
  let imeBadgeTimer = null;
  const stickyMods = new Set();

  function showImeBadge(msg, autoHideMs = 0) {{
    if (imeBadgeTimer) {{ clearTimeout(imeBadgeTimer); imeBadgeTimer = null; }}
    if (!msg) {{ tvImeBadge.classList.add('hidden'); return; }}
    tvImeBadge.textContent = msg;
    tvImeBadge.classList.remove('hidden');
    if (autoHideMs > 0) {{
      imeBadgeTimer = setTimeout(() => tvImeBadge.classList.add('hidden'), autoHideMs);
    }}
  }}

  function renderStickyMods() {{
    document.querySelectorAll('.mod-key').forEach((b) => {{
      b.classList.toggle('held', stickyMods.has(b.getAttribute('data-mod')));
    }});
  }}

  function clearStickyMods() {{
    if (!stickyMods.size) return;
    stickyMods.clear();
    renderStickyMods();
  }}

  function isKeyDrawerOpen() {{
    return !$('tvKeyDrawer').classList.contains('hidden');
  }}

  function focusRemoteKeyboard() {{
    if (isTouchDevice || activeTab !== 'live' || !liveRunning || !directKeysEnabled || isKeyDrawerOpen()) return;
    try {{
      if (document.activeElement && document.activeElement !== tvImeProxy && typeof document.activeElement.blur === 'function') {{
        document.activeElement.blur();
      }}
      tvImeProxy.value = '';
      tvImeProxy.focus({{ preventScroll: true }});
      tvStage.classList.add('kb-armed');
    }} catch (_) {{}}
  }}

  function blurAndRearmKb(el) {{
    try {{ if (el && typeof el.blur === 'function') el.blur(); }} catch (_) {{}}
    if (!isTouchDevice && activeTab === 'live' && liveRunning && !isKeyDrawerOpen()) {{
      setTimeout(focusRemoteKeyboard, 10);
    }}
  }}

  tvImeProxy.addEventListener('focus', () => tvStage.classList.add('kb-armed'));
  tvImeProxy.addEventListener('blur', () => tvStage.classList.remove('kb-armed'));

  // 14ms Atomic PC Typing & Backspace Micro-Coalescer (state hoisted to top block):
  // Groups UniKey/EVKey `BS+BS+ơ+i` bursts (<1ms apart) into ONE atomic `type_text` (backspaces + text)
  // packet so Wayland Ctrl+V paste NEVER races with subsequent Backspace or ASCII keys!
  function clearPcTypeBuffer() {{
    if (pcTypeTimer) {{ clearTimeout(pcTypeTimer); pcTypeTimer = null; }}
    pcTypeBs = 0;
    pcTypeTxt = '';
  }}

  function flushPcTypeBuffer() {{
    if (pcTypeTimer) {{ clearTimeout(pcTypeTimer); pcTypeTimer = null; }}
    const bs = pcTypeBs;
    const txt = pcTypeTxt;
    pcTypeBs = 0;
    pcTypeTxt = '';
    if (!bs && !txt) return;
    if (bs > 0 && !txt) {{
      sendInputFast({{ op: 'type_text', backspaces: bs, text: '', press_enter: false }});
      return;
    }}
    sendInputFast({{ op: 'type_text', backspaces: bs, text: txt, press_enter: false }});
  }}

  function schedulePcTypeFlush(delayMs = 14) {{
    if (pcTypeTimer) clearTimeout(pcTypeTimer);
    pcTypeTimer = setTimeout(flushPcTypeBuffer, delayMs);
  }}

  function queuePcBackspace() {{
    if (viewOnlyMode) return;
    if (pcTypeTxt.length > 0) {{
      const cps = Array.from(pcTypeTxt);
      cps.pop();
      pcTypeTxt = cps.join('');
      if (!pcTypeTxt && !pcTypeBs && pcTypeTimer) {{
        clearTimeout(pcTypeTimer);
        pcTypeTimer = null;
        return;
      }}
      schedulePcTypeFlush(14);
      return;
    }}
    pcTypeBs = Math.min(64, pcTypeBs + 1);
    schedulePcTypeFlush(14);
  }}

  function queuePcText(str, directKey = false) {{
    if (viewOnlyMode || !str) return;
    // Only a single printable keydown with an empty rewrite buffer can
    // bypass the timer. Keep injected input, composition commits, repeat
    // bursts and any pending backspace + replacement in one ordered edit.
    if (videoLab && directKey && !imeCompActive && !pcTypeBs && !pcTypeTxt &&
        _liveWsOpen() && liveWs.bufferedAmount < 4096 &&
        str.length === 1 && str.charCodeAt(0) >= 32 && str.charCodeAt(0) <= 126) {{
      sendInputFast({{ op: 'type_text', backspaces: 0, text: str, press_enter: false }});
      return;
    }}
    pcTypeTxt += str;
    if (pcTypeTxt.length >= 64) {{
      flushPcTypeBuffer();
      return;
    }}
    schedulePcTypeFlush(14);
  }}

  async function pasteLocalClipboardToRemote() {{
    if (viewOnlyMode || !liveRunning) return;
    const gen = clipSessionGen;
    if (clipSyncEnabled && isLocalController()) {{
      await syncLocalThenPaste(['ctrl', 'v']);
      return;
    }}
    try {{
      const txt = await navigator.clipboard.readText();
      if (gen !== clipSessionGen || viewOnlyMode || !liveRunning) return;
      if (!txt) {{ showImeBadge('📋 Clipboard trống', 1400); return; }}
      const norm = txt.normalize('NFC');
      if (clipSyncEnabled) {{
        const pr = await pushClipToRemote({{ kind: 'text', text: norm }}, 650);
        if (gen !== clipSessionGen || viewOnlyMode || !liveRunning) return;
        if (pr && pr.ok) {{
          await sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'v'] }});
          showImeBadge('📋 Đã dán ' + norm.length + ' ký tự vào ' + currentPeer, 1600);
          return;
        }}
      }}
      await sendInputFast({{ op: 'type_text', text: norm, press_enter: false }});
      showImeBadge('📋 Đã dán ' + norm.length + ' ký tự vào ' + currentPeer, 1600);
    }} catch (_) {{
      if (gen !== clipSessionGen || viewOnlyMode || !liveRunning) return;
      // Fallback: open drawer & ask user to paste natively if Safari denies clipboard.readText
      openMobileKeyboard();
      showImeBadge('Chạm giữ ô nhập rồi chọn Dán', 2200);
    }}
  }}

  function handleDirectKeydown(ev) {{
    if (activeTab !== 'live' || !liveRunning || !directKeysEnabled) return;
    const ae = document.activeElement;
    if (ae && ae !== tvImeProxy && ae !== tvStage && ae !== document.body && ae !== document.documentElement) {{
      const tag = (ae.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || ae.isContentEditable) return;
    }}
    // Re-arm tvImeProxy immediately if focus drifted so UniKey/EVKey VK_PACKET (key='Process') never drops!
    if (!isTouchDevice && document.activeElement !== tvImeProxy && !isKeyDrawerOpen()) {{
      focusRemoteKeyboard();
    }}
    // Allow OS IME composition (Windows/macOS Telex) & UniKey/EVKey injected Unicode to flow into tvImeProxy
    if (ev.isComposing || imeCompActive || ev.keyCode === 229 || ev.key === 'Process' || ev.key === 'Unidentified') return;
    if (ev.key === 'Control' || ev.key === 'Shift' || ev.key === 'Alt' || ev.key === 'Meta' || ev.key === 'Dead') return;

    // Ctrl+Alt+Space -> 1-Tap CHIMERA Spotlight Command Deck
    if (ev.ctrlKey && ev.altKey && !ev.metaKey && (ev.code === 'Space' || ev.key === ' ')) {{
      ev.preventDefault();
      flushPcTypeBuffer();
      toggleSpotlight();
      return;
    }}
    if (ev.key === 'Escape' && $('tvSpotlight') && !$('tvSpotlight').classList.contains('hidden')) {{
      ev.preventDefault();
      closeSpotlight();
      return;
    }}
    // Ctrl+Alt+F -> instant Native OS Fullscreen toggle (like Parsec / TeamViewer)
    if (ev.ctrlKey && ev.altKey && !ev.metaKey && ev.key.toLowerCase() === 'f') {{
      ev.preventDefault();
      flushPcTypeBuffer();
      toggleFullscreen();
      return;
    }}
    const kl = (ev.key || '').toLowerCase();
    // Ctrl+C / Ctrl+Shift+C -> send to remote AND pull into local clipboard when sync enabled
    if (ev.ctrlKey && !ev.altKey && !ev.metaKey && kl === 'c' && clipSyncEnabled) {{
      ev.preventDefault();
      clearStickyMods();
      syncAndCopyRemote(ev.shiftKey ? ['ctrl', 'shift', 'c'] : ['ctrl', 'c']);
      return;
    }}
    // Ctrl+V / Ctrl+Shift+V (or Cmd+V / Cmd+Shift+V) -> bidirectional clipboard sync + paste
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && kl === 'v') {{
      if (ev.shiftKey) {{
        ev.preventDefault();
        clearStickyMods();
        const pasteKeys = (smartCtx && smartCtx.profile === 'terminal') ? ['ctrl', 'shift', 'v'] : ['ctrl', 'shift', 'v'];
        if (clipSyncEnabled) syncLocalThenPaste(pasteKeys);
        else pasteLocalClipboardToRemote();
        return;
      }}
      if (clipSyncEnabled) {{
        if (!isLocalController() && document.activeElement === tvImeProxy) {{
          // Let browser deliver native `paste` event on tvImeProxy (works with text + images even on HTTP!)
          flushPcTypeBuffer();
          clearStickyMods();
          return;
        }}
        ev.preventDefault();
        clearStickyMods();
        syncLocalThenPaste(['ctrl', 'v']);
        return;
      }}
    }}

    const mods = Array.from(stickyMods);
    if (ev.ctrlKey && !mods.includes('ctrl')) mods.push('ctrl');
    if (ev.altKey && !mods.includes('alt')) mods.push('alt');
    if (ev.metaKey && !mods.includes('win')) mods.push('win');
    const mapped = SPECIAL_KEY_MAP[ev.key];
    if (ev.shiftKey && (mods.length > 0 || mapped) && !mods.includes('shift')) mods.push('shift');

    if (mods.length > 0) {{
      const k = mapped || (ev.key.length === 1 ? ev.key.toLowerCase() : '');
      if (!k) return;
      ev.preventDefault();
      flushPcTypeBuffer();
      clearStickyMods();
      sendInputFast({{ op: 'hotkey', keys: mods.concat([k]) }});
      return;
    }}
    if (mapped === 'backspace') {{
      ev.preventDefault();
      queuePcBackspace();
      return;
    }}
    if (mapped === 'space') {{
      ev.preventDefault();
      queuePcText(' ', !ev.repeat);
      return;
    }}
    if (mapped) {{
      ev.preventDefault();
      flushPcTypeBuffer();
      sendInputFast({{ op: 'hotkey', keys: [mapped] }});
      return;
    }}
    if (ev.key.length === 1) {{
      ev.preventDefault();
      queuePcText(ev.key.normalize('NFC'), !ev.repeat);
    }}
  }}

  tvImeProxy.addEventListener('keydown', handleDirectKeydown);
  window.addEventListener('keydown', (ev) => {{
    // Input may have blurred while the event was being dispatched, e.g.
    // when the keyboard drawer closes during a navigation or reconnect.
    if (ev.target === tvImeProxy || ev.target?.closest?.('.tv-key-drawer, .tv-composer-modal')) return;
    if (document.activeElement === tvImeProxy) return;
    handleDirectKeydown(ev);
  }});

  tvImeProxy.addEventListener('compositionstart', () => {{
    imeCompActive = true;
    showImeBadge('⌨ đang gõ tiếng Việt...');
  }});
  tvImeProxy.addEventListener('compositionupdate', (ev) => {{
    if (ev.data) showImeBadge('⌨ ' + ev.data);
  }});
  tvImeProxy.addEventListener('compositionend', (ev) => {{
    imeCompActive = false;
    showImeBadge('');
    const txt = (tvImeProxy.value || ev.data || '').normalize('NFC');
    tvImeProxy.value = '';
    if (txt && activeTab === 'live' && liveRunning) {{
      lastImeCommitTxt = txt;
      lastImeCommitTs = performance.now();
      queuePcText(txt);
    }}
  }});
  tvImeProxy.addEventListener('input', (ev) => {{
    if (ev.isComposing || imeCompActive) return;
    const txt = (tvImeProxy.value || '').normalize('NFC');
    tvImeProxy.value = '';
    if (!txt || activeTab !== 'live' || !liveRunning) return;
    if (txt === lastImeCommitTxt && (performance.now() - lastImeCommitTs) < 40) return;
    queuePcText(txt);
  }});
  tvImeProxy.addEventListener('paste', async (ev) => {{
    ev.preventDefault();
    tvImeProxy.value = '';
    if (viewOnlyMode || activeTab !== 'live' || !liveRunning) return;
    const cd = ev.clipboardData;
    if (cd && cd.items && cd.items.length) {{
      for (let i = 0; i < cd.items.length; i++) {{
        const it = cd.items[i];
        if (it && it.type && it.type.startsWith('image/')) {{
          const blob = it.getAsFile();
          if (blob) {{
            try {{
              const enc = await blobToPngBase64(blob);
              if (enc) {{
                const pr = await pushClipToRemote({{ kind: 'image', data_b64: enc.data_b64, bytes: enc.bytes }}, 650);
                if (pr && pr.ok) {{
                  await sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'v'] }});
                  showImeBadge('📋 Đã dán ảnh (' + fmtBytes(enc.bytes) + ')', 1600);
                }} else {{
                  showImeBadge('⚠ Không dán được ảnh: ' + ((pr && pr.error) || 'err'), 2000);
                }}
              }}
            }} catch (_) {{}}
            return;
          }}
        }}
      }}
    }}
    const txt = ((cd && (cd.getData('text/plain') || cd.getData('text'))) || '').normalize('NFC');
    if (txt) {{
      if (clipSyncEnabled) {{
        const pr = await pushClipToRemote({{ kind: 'text', text: txt }}, 650);
        if (pr && pr.ok) {{
          await sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'v'] }});
          showImeBadge('📋 Đã dán ' + txt.length + ' ký tự', 1400);
          return;
        }}
      }}
      sendInputFast({{ op: 'type_text', text: txt, press_enter: false }});
      showImeBadge('📋 Đã dán ' + txt.length + ' ký tự', 1400);
    }}
  }});

  // --- iPhone / Mobile VisualViewport Floating Keyboard & Live Telex Prefix-Diff Engine ---
  const tvKeyInp = $('tvKeyInp');
  const tvKeyDrawer = $('tvKeyDrawer');

  function showKbHintChip() {{
    const chip = $('tvKbHintChip');
    chip.classList.remove('hidden');
    if (kbHintTimer) clearTimeout(kbHintTimer);
    kbHintTimer = setTimeout(() => chip.classList.add('hidden'), 3600);
  }}

  function hideKbHintChip() {{
    if (kbHintTimer) {{ clearTimeout(kbHintTimer); kbHintTimer = null; }}
    $('tvKbHintChip').classList.add('hidden');
  }}

  let preKbView = null;
  let kbDiffTimer = null;
  let kbPendingVal = null;
  let kbComposing = false;
  let kbSession = null;

  function mobileKeyboardReady(session = kbSession) {{
    return session && session === kbSession && session.peer === currentPeer &&
      session.generation === wsSessionGen && isKeyDrawerOpen() &&
      !viewOnlyMode && (!touchLab || canSendTouchPointer());
  }}

  function clearKeyboardWork() {{
    if (kbDiffTimer !== null) clearTimeout(kbDiffTimer);
    kbDiffTimer = null;
    kbPendingVal = null;
    kbComposing = false;
  }}

  function beginKeyboardSession() {{
    clearKeyboardWork();
    kbSession = {{
      peer: currentPeer, generation: wsSessionGen,
      width: window.innerWidth, height: window.innerHeight,
      view: touchLab ? captureKeyboardView() : null,
    }};
  }}

  function cancelMobileKeyboard() {{
    if (isKeyDrawerOpen()) closeMobileKeyboard(false);
    else {{
      clearKeyboardWork();
      kbSession = null;
    }}
    hideKbHintChip();
  }}

  function ensureCursorVisibleAboveKeyboard(drawerTopPx) {{
    if (!isTouchDevice || !isKeyDrawerOpen()) return;
    refreshStageMetrics();
    const visBottom = (drawerTopPx - mStageTop) - 22;
    if (visBottom < 90) return;
    const curPt = desktopToStageFast(cursorX, cursorY);
    if (curPt.y <= visBottom && curPt.y >= 44) return;
    if (!preKbView) {{
      preKbView = {{ z: viewZoom, px: viewPanX, py: viewPanY }};
    }}
    const targetZ = Math.max(viewZoom, 1.75);
    const rx = (cursorX - liveRect.left) / Math.max(1, liveRect.width);
    const ry = (cursorY - liveRect.top) / Math.max(1, liveRect.height);
    const bx = mBaseLeft + rx * mBaseW;
    const by = mBaseTop + ry * mBaseH;
    const wantX = mStageW * 0.5;
    const wantY = Math.max(64, visBottom * 0.62);
    const c = clampPanFor(targetZ, wantX - bx * targetZ, wantY - by * targetZ);
    animTarget = {{ z: c.z, px: c.px, py: c.py }};
    scheduleRaf();
  }}

  function syncKeyboardViewport() {{
    if (!isKeyDrawerOpen()) return;
    const vv = window.visualViewport;
    const offset = vv?.offsetTop || 0;
    const available = vv?.height || window.innerHeight;
    const height = touchLab ? visibleKeyboardHeight(available, offset) : available;
    // Chrome may resize both viewports. Compare against the layout before
    // focus in the same orientation. Safari usually shrinks only the visual one.
    const resized = touchLab && kbSession && Math.abs(kbSession.width - window.innerWidth) < 40 &&
      height < kbSession.height - 90;
    const docked = resized || height < window.innerHeight - 90;
    if (touchLab) positionKeyTools(docked && window.innerWidth >= 640 && height < 340);
    tvKeyDrawer.classList.toggle('kb-docked', docked);
    if (docked) {{
      const dh = tvKeyDrawer.offsetHeight || 86;
      const topPx = Math.max(0, Math.round(offset + height - dh));
      tvKeyDrawer.style.top = topPx + 'px';
      tvKeyDrawer.style.bottom = 'auto';
      if (touchLab) fitKeyboardStage(Math.round(offset), topPx);
      else ensureCursorVisibleAboveKeyboard(topPx);
    }} else {{
      restoreKeyboardStage();
      tvKeyDrawer.style.top = 'auto';
      tvKeyDrawer.style.bottom = 'calc(env(safe-area-inset-bottom, 6px) + 6px)';
    }}
  }}
  if (touchLab) {{
    window.addEventListener('resize', syncKeyboardViewport);
    navigator.virtualKeyboard?.addEventListener?.('geometrychange', syncKeyboardViewport);
  }}
  if (window.visualViewport) {{
    window.visualViewport.addEventListener('resize', syncKeyboardViewport);
    window.visualViewport.addEventListener('scroll', syncKeyboardViewport);
  }}

  function resetMobileLiveBuffer() {{
    kbPrevRaw = '';
    if (kbLiveMode) {{
      tvKeyInp.value = KB_SENTINEL;
      try {{ tvKeyInp.setSelectionRange(1, 1); }} catch (_) {{}}
    }} else {{
      tvKeyInp.value = '';
    }}
  }}

  function syncKbModeUi() {{
    const narrow = window.innerWidth <= 520;
    $('btnTvKeyMode').textContent = kbLiveMode ? (narrow ? '⚡ Live' : '⚡ Gõ live') : (narrow ? '💬 Soạn' : '💬 Soạn & Gửi');
    $('btnTvKeyMode').classList.toggle('on', kbLiveMode);
    $('btnTvSendTxt').classList.toggle('hidden', kbLiveMode);
    tvKeyInp.placeholder = kbLiveMode
      ? 'Gõ trực tiếp Telex / Giọng nói...'
      : 'Soạn cả câu / đọc giọng nói rồi bấm ↵...';
    resetMobileLiveBuffer();
  }}

  function openMobileKeyboard() {{
    if (touchLab && !canSendTouchPointer()) return;
    beginKeyboardSession();
    hideKbHintChip();
    tvKeyDrawer.classList.remove('hidden');
    $('btnFloatKeys').classList.add('on');
    $('btnDockKey').classList.add('held');
    $('btnDockKey').classList.remove('text-ready');
    syncKbModeUi();
    syncToolbarLabels();
    syncKeyboardViewport();
    // MUST call .focus() SYNCHRONOUSLY inside direct tap gesture for iOS Safari/Chrome keyboard to pop up!
    try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}}
    if (kbLiveMode) {{
      try {{ tvKeyInp.setSelectionRange(1, 1); }} catch (_) {{}}
    }}
    setTimeout(syncKeyboardViewport, 140);
    setTimeout(syncKeyboardViewport, 380);
  }}

  function closeMobileKeyboard(commit = true) {{
    if (commit && !kbComposing) flushMobileLiveDiff();
    kbSession = null;
    clearKeyboardWork();
    tvKeyDrawer.classList.add('hidden');
    restoreKeyboardStage();
    if (touchLab && document.body.classList.contains('live-full')) wakeFloatBar();
    if (kbLiveMode || !commit) resetMobileLiveBuffer();
    tvKeyDrawer.classList.remove('kb-docked');
    tvKeyDrawer.style.top = '';
    tvKeyDrawer.style.bottom = '';
    $('btnFloatKeys').classList.remove('on');
    $('btnDockKey').classList.remove('held');
    clearStickyMods();
    syncToolbarLabels();
    try {{ tvKeyInp.blur(); }} catch (_) {{}}
    if (preKbView) {{
      animTarget = {{ z: preKbView.z, px: preKbView.px, py: preKbView.py }};
      preKbView = null;
      scheduleRaf();
    }}
    if (!isTouchDevice) setTimeout(focusRemoteKeyboard, 20);
  }}

  function applyMobileLiveDiff(rawVal) {{
    const cur = rawVal.replace(/\\u200B/g, '').normalize('NFC');
    // Sentinel deleted while buffer was empty -> immediate remote Backspace!
    if (rawVal === '' && kbPrevRaw === '') {{
      sendInputFast({{ op: 'hotkey', keys: ['backspace'] }});
      resetMobileLiveBuffer();
      return;
    }}
    // Sticky modifier + single typed character -> fire combo hotkey (e.g. Ctrl+C) & release modifier
    if (stickyMods.size > 0 && cur.length > kbPrevRaw.length) {{
      const added = Array.from(cur).slice(Array.from(kbPrevRaw).length).join('');
      const ch = added.trim().slice(-1).toLowerCase();
      if (ch) {{
        const combo = Array.from(stickyMods).concat([ch]);
        clearStickyMods();
        sendInputFast({{ op: 'hotkey', keys: combo }});
        showImeBadge('⌨ ' + combo.join('+').toUpperCase(), 1100);
        resetMobileLiveBuffer();
        return;
      }}
    }}
    const prevArr = Array.from(kbPrevRaw);
    const curArr = Array.from(cur);
    let cp = 0;
    const minL = Math.min(prevArr.length, curArr.length);
    while (cp < minL && prevArr[cp] === curArr[cp]) cp++;
    const bsCount = prevArr.length - cp;
    const addTxt = curArr.slice(cp).join('');
    if (bsCount > 0 || addTxt.length > 0) {{
      sendInputFast({{ op: 'type_text', backspaces: bsCount, text: addTxt, press_enter: false }});
    }}
    kbPrevRaw = cur;
    // Keep iOS Telex/Voice buffer intact across normal words; only trim gently at >=48 chars on space!
    if (curArr.length >= 48 && /\\s$/.test(cur)) {{
      resetMobileLiveBuffer();
    }}
  }}

  function flushMobileLiveDiff() {{
    if (kbDiffTimer !== null) clearTimeout(kbDiffTimer);
    kbDiffTimer = null;
    const raw = kbPendingVal;
    kbPendingVal = null;
    if (raw !== null && mobileKeyboardReady() && kbLiveMode && !pendingPhoto && !kbComposing) {{
      applyMobileLiveDiff(raw);
    }}
  }}

  tvKeyInp.addEventListener('compositionstart', () => {{
    if (!mobileKeyboardReady()) return;
    flushMobileLiveDiff();
    kbComposing = true;
  }});
  tvKeyInp.addEventListener('input', (ev) => {{
    if (!mobileKeyboardReady() || !kbLiveMode || pendingPhoto) return;
    // Keep marked text in the device IME. Some engines emit the final input
    // immediately before compositionend, some immediately after it.
    if (ev.isComposing || kbComposing) return;
    const raw = tvKeyInp.value;
    if (kbDiffTimer === null && Math.abs(raw.length - kbPrevRaw.length) <= 4) {{
      applyMobileLiveDiff(raw);
      return;
    }}
    kbPendingVal = raw;
    if (kbDiffTimer !== null) return;
    const session = kbSession;
    kbDiffTimer = setTimeout(() => {{
      if (session === kbSession) flushMobileLiveDiff();
    }}, 10);
  }});
  tvKeyInp.addEventListener('compositionend', () => {{
    if (!kbComposing || !mobileKeyboardReady()) return;
    kbComposing = false;
    if (!kbLiveMode || pendingPhoto) return;
    const raw = tvKeyInp.value;
    // Cancelling an empty inline candidate must not erase a remote character.
    if (!raw && !kbPrevRaw) resetMobileLiveBuffer();
    else applyMobileLiveDiff(raw);
  }});
  tvKeyInp.addEventListener('keydown', (ev) => {{
    if (!mobileKeyboardReady() || kbComposing || ev.isComposing || ev.keyCode === 229) return;
    if (ev.key === 'Enter') {{
      ev.preventDefault();
      if (pendingPhoto) {{
        sendPendingPhoto(true);
        return;
      }}
      if (kbLiveMode) {{
        flushMobileLiveDiff();
        sendInputFast({{ op: 'hotkey', keys: ['enter'] }});
        resetMobileLiveBuffer();
      }} else {{
        $('btnTvSendEnter').click();
      }}
      return;
    }}
    if (kbLiveMode && ev.key === 'Backspace' && (tvKeyInp.value === '' || tvKeyInp.value === KB_SENTINEL)) {{
      ev.preventDefault();
      sendInputFast({{ op: 'hotkey', keys: ['backspace'] }});
      resetMobileLiveBuffer();
    }}
  }});
  tvKeyInp.addEventListener('focus', () => {{
    syncKeyboardViewport();
    setTimeout(syncKeyboardViewport, 250);
  }});

  // --- 3) iPhone 120Hz Smart Touch Sensor v37 (Split-Hand Multi-Touch, Zero-Conflict Loupe/RMB, 3-Finger Scroll, Inertial Wheel) ---
  let tStart = null;
  let tMoved = false;
  let tLongTimer = null;
  let tLongFired = false;
  let tDirectDragging = false;
  let tPendingDoubleDrag = false;
  let tDoubleHoldDragging = false;
  let lastTapTs = 0;
  let lastTwoTapTs = 0;
  let trackPrev = null;
  let trackPrevTs = 0;
  let twoState = null;
  let threeState = null;

  function getStageTouches(list) {{
    const out = [];
    for (let i = 0; i < list.length; i++) {{
      const touch = list[i];
      if (overlayTouchIds.has(touch.identifier)) continue;
      if (touchLab && touch.target && (!tvStage.contains(touch.target) || isOverlayControl(touch.target))) continue;
      out.push(touch);
    }}
    return out;
  }}

  function abortActiveTouch(sendRelease = true) {{
    if (touchLab) {{
      stageTap = null;
      cancelMoveTail();
      stopTouchMotion();
      cancelContextTap();
      lastTapTs = 0;
    }}
    if (tStart && tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
    if (tStart && tStart.loupeTid) {{ clearTimeout(tStart.loupeTid); tStart.loupeTid = null; }}
    if (tStart && tStart.holdDragTid) {{ clearTimeout(tStart.holdDragTid); tStart.holdDragTid = null; }}
    if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
    hideLongRing();
    hideTouchLoupe();
    gyroAimBase = null;
    if (tDirectDragging || tDoubleHoldDragging) {{
      tDirectDragging = false;
      tDoubleHoldDragging = false;
      tvCursor.classList.remove('dragging');
      pendingMove = null;
      if (sendRelease) sendInputFast({{ op: 'mouse_up', x: cursorX, y: cursorY, button: 'left' }});
    }}
    tPendingDoubleDrag = false;
    tStart = null;
    trackPrev = null;
    twoState = null;
    threeState = null;
  }}

  tvStage.addEventListener('touchstart', (ev) => {{
    if (isOverlayControl(ev.target)) return;
    ev.preventDefault();
    if (!lastInputWasTouch) {{
      lastInputWasTouch = true;
      syncToolbarLabels();
    }}
    if (touchLab && !viewOnlyMode && !canSendTouchPointer()) return;
    // Always sync fresh stage bounds on touchstart -> ZERO tap drift when iOS Safari/Chrome URL bar shifts!
    const sb = tvStage.getBoundingClientRect();
    if (sb.width >= 10 && sb.height >= 10) {{
      if (Math.abs(sb.width - mStageW) > 1 || Math.abs(sb.height - mStageH) > 1) {{
        refreshStageMetrics();
      }} else {{
        mStageLeft = sb.left;
        mStageTop = sb.top;
      }}
    }}
    const brakeScroll = touchLab && (Math.abs(scrollVelV) > .18 || Math.abs(scrollVelH) > .18);
    const brakePan = touchLab && (Math.abs(velPanX) > .35 || Math.abs(velPanY) > .35);
    velPanX = 0; velPanY = 0; scrollVelV = 0; scrollVelH = 0; animTarget = null;
    const st = getStageTouches(ev.touches);
    if (touchLab) {{
      if (st.length > 3 || suppressUntilLift) {{
        abortActiveTouch();
        suppressUntilLift = true;
        return;
      }}
      beginStageTap(st, touchTime(ev), brakeScroll || brakePan);
      stopTouchMotion();
      if (st.length > 1) {{
        cancelMoveTail();
        lastTapTs = 0;
      }}
      if (st.length === 3) cancelContextTap();
    }}
    wakeFloatBar();
    if (st.length === 3) {{
      if (touchLab && (tDirectDragging || tDoubleHoldDragging)) abortActiveTouch();
      if (tStart && tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
      if (tStart && tStart.loupeTid) {{ clearTimeout(tStart.loupeTid); tStart.loupeTid = null; }}
      if (tStart && tStart.holdDragTid) {{ clearTimeout(tStart.holdDragTid); tStart.holdDragTid = null; }}
      if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
      hideLongRing(); hideTouchLoupe();
      twoState = null; tStart = null; tPendingDoubleDrag = false;
      const mx = ((st[0].clientX + st[1].clientX + st[2].clientX) / 3) - mStageLeft;
      const my = ((st[0].clientY + st[1].clientY + st[2].clientY) / 3) - mStageTop;
      threeState = {{ mx, my, startMx: mx, startMy: my, vx: 0, vy: 0, moved: false, ts: Date.now(), lastTs: performance.now() }};
      if (touchLab) {{
        trackContacts(threeState, st);
        threeState.motion = newGesture(mx, my, touchTime(ev));
        threeState.target = touchTarget(mx, my);
      }}
      return;
    }}
    if (st.length === 2) {{
      if (tStart && tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
      if (tStart && tStart.loupeTid) {{ clearTimeout(tStart.loupeTid); tStart.loupeTid = null; }}
      if (tStart && tStart.holdDragTid) {{ clearTimeout(tStart.holdDragTid); tStart.holdDragTid = null; }}
      if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
      hideLongRing(); hideTouchLoupe();
      if (tDirectDragging || tDoubleHoldDragging) {{
        tDirectDragging = false;
        tDoubleHoldDragging = false;
        tvCursor.classList.remove('dragging');
        sendInputFast({{ op: 'mouse_up', x: cursorX, y: cursorY, button: 'left' }});
      }}
      tPendingDoubleDrag = false;
      threeState = null;
      const a = st[0], b = st[1];
      const mx = ((a.clientX + b.clientX) / 2) - mStageLeft;
      const my = ((a.clientY + b.clientY) / 2) - mStageTop;
      twoState = {{
        mx, my, startMx: mx, startMy: my, prevMx: mx, prevMy: my,
        vx: 0, vy: 0, svx: 0, svy: 0,
        dist: Math.max(12, Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)),
        zoom0: viewZoom, panX0: viewPanX, panY0: viewPanY,
        mode: 'detect',
        moved: false, ts: Date.now(), lastTs: performance.now(),
      }};
      if (touchLab) {{
        trackContacts(twoState, st);
        twoState.motion = newGesture(mx, my, touchTime(ev));
        twoState.target = touchTarget(mx, my);
      }}
      tStart = null;
      return;
    }}
    if (st.length !== 1) return;
    const t = st[0];
    const now = Date.now();
    const mode = $('liveInputMode').value;
    if (touchLab && (viewOnlyMode || brakePan)) {{
      if (viewZoom > 1.01) beginLocalPan(t, touchTime(ev));
      else tStart = null;
      return;
    }}
    if (touchLab && mode === 'touch' && !touchScrollMode && !brakeScroll && !touchPointInImage(t.clientX, t.clientY)) {{
      tStart = null;
      return;
    }}
    tStart = {{ x: t.clientX, y: t.clientY, curX: t.clientX, curY: t.clientY, ts: now, id: t.identifier, svx: 0, svy: 0 }};
    trackPrev = {{ x: t.clientX, y: t.clientY }};
    trackPrevTs = touchLab ? touchTime(ev) : performance.now();
    if (touchLab) {{
      tStart.pointerTs = trackPrevTs;
      tStart.generation = wsSessionGen;
      tStart.peer = currentPeer;
      tStart.mode = mode;
    }}
    trackSmoothV = 0;
    tMoved = false;
    tLongFired = false;
    tDirectDragging = false;
    tDoubleHoldDragging = false;
    // A touch which brakes a fling can immediately start a new swipe, but
    // lifting that finger is never a click (including on the trackpad).
    const holding = touchLab && (heldTouchButtons.size || dragLocked);
    if (!holding && (touchScrollMode || brakeScroll)) {{
      tStart.scrollOnly = true;
      if (touchLab) {{
        tPendingDoubleDrag = false;
        lastTapTs = 0;
        tStart.motion = newGesture(t.clientX, t.clientY, trackPrevTs);
        tStart.target = touchTarget(t.clientX - mStageLeft, t.clientY - mStageTop);
        tStart.selectable = touchControlPage && !brakeScroll && mode === 'touch';
      }}
      return;
    }}
    if (holding) {{
      // The control holding the button owns the down/up pair. Only move
      // the pointer with the second thumb, even in absolute-input mode.
      tStart.buttonMove = true;
      tPendingDoubleDrag = false;
      return;
    }}
    tPendingDoubleDrag = (mode === 'trackpad' && !dragLocked && (now - lastTapTs) < 420);
    pulseCursorHalo();

    if (mode === 'touch') {{
      const p0 = clientToDesktop(t.clientX, t.clientY);
      if (p0) {{ cursorX = p0.x; cursorY = p0.y; cursorXf = p0.x; cursorYf = p0.y; cursorDirty = true; scheduleRaf(); }}
      if (gyroMode === 'aim') {{
        // Gyro Sniper Aim mode: pop 3x Loupe on hold
        tStart.loupeTid = setTimeout(() => {{
          if (tStart && !tDirectDragging && !tLongFired) {{
            tStart.loupeActive = true;
            gyroAimBase = null;
            if (tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
            if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
            hideLongRing();
            triggerHaptic(6);
            const lp = clientToDesktop(tStart.curX || tStart.x, tStart.curY || tStart.y);
            if (lp) {{
              updateMagneticSnap(lp.x, lp.y);
              showTouchLoupe((tStart.curX || tStart.x) - mStageLeft, (tStart.curY || tStart.y) - mStageTop, lp.x, lp.y);
            }}
          }}
        }}, 180);
      }} else {{
        // TeamViewer Direct Touch: stationary long-press = Right-Click (slide >5px immediately drags!)
        const rx0 = t.clientX - mStageLeft;
        const ry0 = t.clientY - mStageTop;
        tStart.ringTid = setTimeout(() => {{
          if (tStart && !tMoved && !tDirectDragging) showLongRing(rx0, ry0);
        }}, 170);
        tLongTimer = setTimeout(() => {{
          hideLongRing();
          if (!tStart || tMoved || tDirectDragging) return;
          tLongFired = true;
          const rp = clientToDesktop(tStart.x, tStart.y);
          if (rp) {{
            cursorX = rp.x; cursorY = rp.y; cursorXf = rp.x; cursorYf = rp.y; cursorDirty = true; scheduleRaf();
            pulseCursorTap(14);
            showRipple(tStart.x - mStageLeft, tStart.y - mStageTop, true);
            sendInputFast({{ op: 'click', x: rp.x, y: rp.y, button: 'right' }});
          }}
        }}, 460);
      }}
    }} else {{
      // TeamViewer Trackpad: if second tap within 420ms is held >=170ms, smoothly engage Pick/Drag (mouse_down)!
      if (tPendingDoubleDrag) {{
        tStart.holdDragTid = setTimeout(() => {{
          if (tStart && tPendingDoubleDrag && !tDoubleHoldDragging && !tLongFired) {{
            tPendingDoubleDrag = false;
            tDoubleHoldDragging = true;
            tvCursor.classList.add('dragging');
            pulseCursorTap(10);
            showImeBadge('✊ Đang giữ chuột trái — kéo rồi thả tay để nhả', 1600);
            sendInputFast({{ op: 'mouse_down', x: cursorX, y: cursorY, button: 'left' }});
          }}
        }}, 170);
      }} else if (!dragLocked) {{
        // Stationary long-press = Right-Click (instant 0ms RMB also available via 2-finger tap or Capsule R!)
        const ringPt = desktopToStageFast(cursorX, cursorY);
        const showRingTid = setTimeout(() => {{
          if (tStart && !tMoved && !tDoubleHoldDragging && !tPendingDoubleDrag) showLongRing(ringPt.x, ringPt.y);
        }}, 160);

        tLongTimer = setTimeout(() => {{
          clearTimeout(showRingTid);
          hideLongRing();
          if (!tStart || tMoved || tDoubleHoldDragging) return;
          tLongFired = true;
          tPendingDoubleDrag = false;
          pulseCursorTap(16);
          const cPt = desktopToStageFast(cursorX, cursorY);
          showRipple(cPt.x, cPt.y, true);
          sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'right' }});
        }}, 480);
        tStart.ringTid = showRingTid;
      }}
    }}
  }}, {{ passive: false }});

  tvStage.addEventListener('touchmove', (ev) => {{
    if (isOverlayControl(ev.target)) return;
    ev.preventDefault();
    const st = getStageTouches(ev.touches);
    if (touchLab && suppressUntilLift) return;
    if (touchLab) watchTapPositions(st);
    const group = twoState || threeState;
    if (touchLab && group && (!matchingContacts(group, st) ||
        (group.lifted && !group.moved && shiftedAfterLift(group, st)))) {{
      abortActiveTouch();
      suppressUntilLift = st.length > 0;
      return;
    }}
    if (touchLab && st.length === 1 && twoState?.remaining) {{
      const t = st[0];
      if (t.identifier !== twoState.remaining.id) return;
      const delta = sampleGesture(twoState.motion, t.clientX, t.clientY, touchTime(ev));
      if (delta) {{
        twoState.mode = 'pan';
        localPan(delta.dx, delta.dy);
      }}
      return;
    }}
    if (st.length === 3 && threeState) {{
      const mx = ((st[0].clientX + st[1].clientX + st[2].clientX) / 3) - mStageLeft;
      const my = ((st[0].clientY + st[1].clientY + st[2].clientY) / 3) - mStageTop;
      if (touchLab) {{
        if (Math.hypot(mx - threeState.startMx, my - threeState.startMy) >= 4) threeState.moved = true;
        if (threeState.moved) applyScrollMotion(threeState.motion, mx, my, touchTime(ev), threeState.target);
        return;
      }}
      const stepY = my - threeState.my;
      const stepX = mx - threeState.mx;
      if (Math.hypot(mx - threeState.startMx, my - threeState.startMy) >= 5) threeState.moved = true;
      if (Math.abs(stepY) >= 0.3 || Math.abs(stepX) >= 0.45) {{
        const nowMs = performance.now();
        const vNorm = 16.67 / Math.max(4, Math.min(36, nowMs - (threeState.lastTs || nowMs - 16.67)));
        threeState.lastTs = nowMs;
        threeState.my = my; threeState.mx = mx;
        threeState.vy = (stepY * vNorm) * 0.68 + threeState.vy * 0.32;
        threeState.vx = (stepX * vNorm) * 0.68 + threeState.vx * 0.32;
        const sg = _scrollGain();
        queueSmoothScroll(stepY * sg, -stepX * (sg * 0.85), null);
      }}
      return;
    }}
    if (st.length === 2 && twoState) {{
      const a = st[0], b = st[1];
      const mx = ((a.clientX + b.clientX) / 2) - mStageLeft;
      const my = ((a.clientY + b.clientY) / 2) - mStageTop;
      const dist = Math.max(12, Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY));
      if (touchLab) {{
        handlePairMotion(twoState, mx, my, dist, touchTime(ev));
        return;
      }}
      const dDist = Math.abs(dist - twoState.dist);
      const totalShift = Math.hypot(mx - twoState.startMx, my - twoState.startMy);

      // Smart 3-way 2-finger intent classifier: Pinch-Zoom vs Zoom-Pan vs iPhone-Smooth 120Hz Scroll
      if (twoState.mode === 'detect') {{
        if (dDist >= 16 && dDist >= totalShift * 0.55) {{
          twoState.mode = 'pinch';
        }} else if (totalShift >= 5) {{
          twoState.mode = (viewZoom > 1.06) ? 'pan' : 'scroll';
          twoState.mx = mx; twoState.my = my; twoState.lastTs = performance.now();
        }}
      }}
      if (twoState.mode === 'pinch') {{
        twoState.moved = true;
        if (roiActive) clearRetinaOverlay();
        twoState.vx = (mx - twoState.prevMx) * 0.72 + twoState.vx * 0.28;
        twoState.vy = (my - twoState.prevMy) * 0.72 + twoState.vy * 0.28;
        twoState.prevMx = mx; twoState.prevMy = my;
        const newZ = Math.max(1.0, Math.min(5.0, twoState.zoom0 * (dist / twoState.dist)));
        const ratio = newZ / Math.max(1.0, twoState.zoom0);
        const c = clampPanFor(
          newZ,
          mx - (twoState.startMx - twoState.panX0) * ratio,
          my - (twoState.startMy - twoState.panY0) * ratio
        );
        viewZoom = c.z; viewPanX = c.px; viewPanY = c.py;
        viewDirty = true; cursorDirty = true;
        scheduleRaf();
      }} else if (twoState.mode === 'pan') {{
        twoState.moved = true;
        if (roiActive) clearRetinaOverlay();
        const dx = mx - twoState.prevMx;
        const dy = my - twoState.prevMy;
        twoState.vx = dx * 0.75 + twoState.vx * 0.25;
        twoState.vy = dy * 0.75 + twoState.vy * 0.25;
        twoState.prevMx = mx; twoState.prevMy = my;
        const c = clampPanFor(viewZoom, viewPanX + dx, viewPanY + dy);
        viewZoom = c.z; viewPanX = c.px; viewPanY = c.py;
        viewDirty = true; cursorDirty = true;
        scheduleRaf();
      }} else if (twoState.mode === 'scroll') {{
        // Zero-stutter 1:1 finger-glued scrolling (like native iPhone UIScrollView!)
        const stepY = my - twoState.my;
        const stepX = mx - twoState.mx;
        if (Math.abs(stepY) >= 0.3 || Math.abs(stepX) >= 0.45) {{
          const nowMs = performance.now();
          const vNorm = 16.67 / Math.max(4, Math.min(36, nowMs - (twoState.lastTs || nowMs - 16.67)));
          twoState.lastTs = nowMs;
          twoState.moved = true;
          twoState.my = my;
          twoState.mx = mx;
          twoState.svy = (stepY * vNorm) * 0.65 + twoState.svy * 0.35;
          twoState.svx = (stepX * vNorm) * 0.65 + twoState.svx * 0.35;
          const sg = _scrollGain();
          queueSmoothScroll(stepY * sg, -stepX * (sg * 0.85), null);
        }}
      }} else if (totalShift > 10) {{
        twoState.moved = true;
      }}
      return;
    }}

    if (st.length !== 1 || !tStart) return;
    const t = st[0];
    const stamp = touchLab ? touchTime(ev) : performance.now();
    if (touchLab && !acceptPointerContact(tStart, t, stamp)) {{
      abortActiveTouch(samePointerSession(tStart));
      suppressUntilLift = true;
      return;
    }}
    if (touchLab && tLongFired) return;
    const dist = Math.hypot(t.clientX - tStart.x, t.clientY - tStart.y);

    // 1-Finger iPhone Liquid Scroll Mode (toggled via 📜 button on TeamViewer bar)
    if (tStart.scrollOnly && trackPrev) {{
      if (touchLab) {{
        if (dist >= 3) tMoved = true;
        if (tMoved) applyScrollMotion(tStart.motion, t.clientX, t.clientY, stamp, tStart.target);
        return;
      }}
      const stepY = t.clientY - trackPrev.y;
      const stepX = t.clientX - trackPrev.x;
      const nowMs = performance.now();
      const vNorm = 16.67 / Math.max(4, Math.min(36, nowMs - trackPrevTs));
      trackPrev = {{ x: t.clientX, y: t.clientY }};
      trackPrevTs = nowMs;
      if (dist > 4) tMoved = true;
      if (Math.abs(stepY) >= 0.25 || Math.abs(stepX) >= 0.4) {{
        tStart.svy = (stepY * vNorm) * 0.65 + tStart.svy * 0.35;
        tStart.svx = (stepX * vNorm) * 0.65 + tStart.svx * 0.35;
        const sg = _scrollGain();
        queueSmoothScroll(stepY * sg, -stepX * (sg * 0.85), null);
      }}
      return;
    }}

    moveTouchPointer(t, stamp, dist);
  }}, {{ passive: false }});

  function moveTouchPointer(t, stamp, dist) {{
    const mode = $('liveInputMode').value;
    if (dist > 4.5) {{
      tMoved = true;
      if (tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
      if (tStart.holdDragTid) {{ clearTimeout(tStart.holdDragTid); tStart.holdDragTid = null; }}
      if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
      hideLongRing();
    }}

    if (touchLab && tMoved) cancelContextTap();
    if (mode === 'trackpad' && trackPrev && tMoved) {{
      // TeamViewer Tap-and-a-Half Drag: sliding on 2nd tap within 420ms engages mouse_down immediately!
      if (tPendingDoubleDrag && !tDoubleHoldDragging) {{
        tPendingDoubleDrag = false;
        tDoubleHoldDragging = true;
        tvCursor.classList.add('dragging');
        pulseCursorTap(9);
        sendInputFast({{ op: 'mouse_down', x: cursorX, y: cursorY, button: 'left' }});
      }}
      const nowMs = stamp;
      const dt = Math.max(4, Math.min(touchLab ? 120 : 48, nowMs - trackPrevTs));
      const rawDx = t.clientX - trackPrev.x;
      const rawDy = t.clientY - trackPrev.y;
      trackPrev = {{ x: t.clientX, y: t.clientY }};
      trackPrevTs = nowMs;
      // Natural Mouse S-Curve Ballistics + 1-pole velocity smoothing + sub-pixel accumulator (NEVER freezes on slow aim!)
      const instSpeed = Math.hypot(rawDx, rawDy) / dt;
      const smoothing = touchLab ? Math.exp(-dt / 18) : .28;
      trackSmoothV = trackSmoothV > 0 ? instSpeed * (1 - smoothing) + trackSmoothV * smoothing : instSpeed;
      const zoomComp = 1 / Math.sqrt(Math.max(1.0, viewZoom));
      let curve = 1.0;
      if (trackSmoothV < 0.22) {{
        curve = 0.82 + (trackSmoothV / 0.22) * 0.18;
      }} else if (trackSmoothV < 0.95) {{
        curve = 1.0 + ((trackSmoothV - 0.22) / 0.73) * 0.48;
      }} else {{
        curve = Math.min(2.35, 1.48 + (trackSmoothV - 0.95) * 0.58);
      }}
      const gain = trackSens * zoomComp * curve;
      const scaleX = liveRect.width / Math.max(180, mBaseW);
      const scaleY = liveRect.height / Math.max(120, mBaseH);
      pulseCursorHalo();
      queueCursorMoveDelta(rawDx * gain * scaleX * 0.86, rawDy * gain * scaleY * 0.86);
      updateMagneticSnap(cursorX, cursorY);
      edgePanForCursor();
    }} else if (mode === 'touch') {{
      tStart.curX = t.clientX; tStart.curY = t.clientY;
      if (tStart.loupeActive) {{
        const lp = clientToDesktop(t.clientX, t.clientY);
        if (lp) {{
          cursorX = lp.x; cursorY = lp.y; cursorXf = lp.x; cursorYf = lp.y; cursorDirty = true; scheduleRaf();
          gyroAimBase = null;
          updateMagneticSnap(lp.x, lp.y);
          showTouchLoupe(t.clientX - mStageLeft, t.clientY - mStageTop, lp.x, lp.y);
        }}
      }} else if (touchLab ? tMoved || tDirectDragging : dist > 5) {{
        if (tStart.loupeTid) {{ clearTimeout(tStart.loupeTid); tStart.loupeTid = null; }}
        const pt = clientToDesktop(t.clientX, t.clientY);
        if (!pt) return;
        if (touchLab && tStart.buttonMove) {{
          queueCursorMove(pt.x, pt.y);
          return;
        }}
        if (!tDirectDragging) {{
          tDirectDragging = true;
          tvCursor.classList.add('dragging');
          const p0 = clientToDesktop(tStart.x, tStart.y) || pt;
          sendInputFast({{ op: 'mouse_down', x: p0.x, y: p0.y, button: 'left' }});
        }}
        pulseCursorHalo();
        queueCursorMove(pt.x, pt.y);
      }}
    }}
  }}

  tvStage.addEventListener('touchend', (ev) => {{
    if (isOverlayControl(ev.target)) return;
    ev.preventDefault();
    if (tStart && tStart.ringTid) {{ clearTimeout(tStart.ringTid); tStart.ringTid = null; }}
    if (tStart && tStart.loupeTid) {{ clearTimeout(tStart.loupeTid); tStart.loupeTid = null; }}
    if (tStart && tStart.holdDragTid) {{ clearTimeout(tStart.holdDragTid); tStart.holdDragTid = null; }}
    if (tLongTimer) {{ clearTimeout(tLongTimer); tLongTimer = null; }}
    hideLongRing();
    hideTouchLoupe();
    gyroAimBase = null;
    const st = getStageTouches(ev.touches);
    if (touchLab) {{
      if (suppressUntilLift) {{
        if (!st.length) suppressUntilLift = false;
        return;
      }}
      const group = twoState || threeState;
      endStageTap(st, ev);
      if (group && !finishContacts(group, st, ev)) {{
        abortActiveTouch();
        suppressUntilLift = st.length > 0;
        return;
      }}
      if (st.length) {{
        if (twoState?.moved && viewZoom > 1.04 && st.length === 1) {{
          const finger = st[0];
          twoState.remaining = {{id: finger.identifier}};
          twoState.motion = newGesture(finger.clientX, finger.clientY, touchTime(ev));
        }}
        return;
      }}
      if (twoState) {{
        finishPair(twoState, touchTime(ev));
        twoState = null;
        return;
      }}
      if (threeState?.moved) {{
        startTouchFling(threeState.motion, touchTime(ev), threeState.target);
        threeState = null;
        return;
      }}
    }}
    if (threeState && st.length === 0) {{
      const tap = touchLab ? isGroupTap(threeState, touchTime(ev)) : Date.now() - threeState.ts < 280;
      if (!threeState.moved && tap) {{
        const cPt = desktopToStageFast(cursorX, cursorY);
        pulseCursorTap(12);
        showRipple(cPt.x, cPt.y, 'middle');
        sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'middle' }});
      }} else if (Math.abs(threeState.vy) > 0.9 || Math.abs(threeState.vx) > 0.9) {{
        scrollVelV = Math.max(-52, Math.min(52, threeState.vy * 1.05));
        scrollVelH = Math.max(-36, Math.min(36, threeState.vx * 0.85));
        scheduleRaf();
      }}
      threeState = null;
      return;
    }}
    if (twoState && st.length === 0) {{
      if ((twoState.mode === 'pinch' || twoState.mode === 'pan') && viewZoom > 1.04) {{
        // Launch buttery iOS inertial momentum glide!
        velPanX = twoState.vx;
        velPanY = twoState.vy;
        scheduleRaf();
        if (viewZoom >= 1.38 && Math.abs(velPanX) <= 0.35 && Math.abs(velPanY) <= 0.35) {{
          scheduleRetinaRoi(140, true);
        }}
      }} else if (twoState.mode === 'scroll' && (Math.abs(twoState.svy) > 0.85 || Math.abs(twoState.svx) > 0.85)) {{
        scrollVelV = Math.max(-52, Math.min(52, twoState.svy * 1.05));
        scrollVelH = Math.max(-36, Math.min(36, twoState.svx * 0.85));
        scheduleRaf();
      }}
      if (!twoState.moved && (Date.now() - twoState.ts) < 280) {{
        const now = Date.now();
        if (now - lastTwoTapTs < 340) {{
          // 2-finger double-tap toggles crisp 2.4x Retina zoom / 1x fit!
          lastTwoTapTs = 0;
          zoomAroundStagePoint(viewZoom > 1.2 ? 1.0 : 2.4, twoState.startMx, twoState.startMy, true);
        }} else {{
          lastTwoTapTs = now;
          const mode = $('liveInputMode').value;
          if (mode === 'touch') {{
            const dp = clientToDesktop(twoState.startMx + mStageLeft, twoState.startMy + mStageTop);
            const rx = dp ? dp.x : cursorX, ry = dp ? dp.y : cursorY;
            cursorX = rx; cursorY = ry; cursorXf = rx; cursorYf = ry; cursorDirty = true; scheduleRaf();
            pulseCursorTap(12);
            showRipple(twoState.startMx, twoState.startMy, true);
            sendInputFast({{ op: 'click', x: rx, y: ry, button: 'right' }});
          }} else {{
            const cPt = desktopToStageFast(cursorX, cursorY);
            pulseCursorTap(12);
            showRipple(cPt.x, cPt.y, true);
            sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'right' }});
          }}
        }}
      }}
      syncToolbarLabels();
      twoState = null;
      return;
    }}
    if (touchLab && tStart && !tStart.scrollOnly && !finishPointerContact(tStart, ev)) {{
      abortActiveTouch(samePointerSession(tStart));
      return;
    }}
    if (touchLab && tStart?.buttonMove) {{
      if (dragLocked && !tMoved) setDragLock(false, true);
      tStart = null;
      trackPrev = null;
      tPendingDoubleDrag = false;
      lastTapTs = 0;
      return;
    }}
    if (tStart?.scrollOnly) {{
      if (touchLab && finishFingerScroll(tStart, ev, tMoved)) {{
        // The successful tap owns its hit point. Never snap this gesture to
        // an older cursor target that was highlighted before the swipe.
        tStart.scrollOnly = false;
        tStart.tapPoint = tStart.target;
        activeSnapEl = null;
        tvSnapBox.classList.add('hidden');
      }} else {{
        if (!touchLab && tMoved && (Math.abs(tStart.svy) > 0.85 || Math.abs(tStart.svx) > 0.85)) {{
          scrollVelV = Math.max(-52, Math.min(52, tStart.svy * 1.05));
          scrollVelH = Math.max(-36, Math.min(36, tStart.svx * 0.85));
          scheduleRaf();
        }}
        tStart = null;
        trackPrev = null;
        return;
      }}
    }}
    if (tDoubleHoldDragging) {{
      tDoubleHoldDragging = false;
      tPendingDoubleDrag = false;
      lastTapTs = 0;
      tvCursor.classList.remove('dragging');
      pendingMove = null;
      sendInputFast({{ op: 'mouse_up', x: cursorX, y: cursorY, button: 'left' }});
      tStart = null; trackPrev = null;
      return;
    }}
    if (tDirectDragging) {{
      tDirectDragging = false;
      tvCursor.classList.remove('dragging');
      const endT = Array.from(ev.changedTouches).find(t => t.identifier === tStart?.id);
      const pt = endT ? clientToDesktop(endT.clientX, endT.clientY) : {{ x: cursorX, y: cursorY }};
      if (touchLab) {{
        cursorX = cursorXf = pt.x;
        cursorY = cursorYf = pt.y;
        cursorDirty = true;
        scheduleRaf();
      }}
      pendingMove = null;
      sendInputFast({{ op: 'mouse_up', x: pt.x, y: pt.y, button: 'left' }});
      tStart = null; trackPrev = null;
      return;
    }}
    if (!tStart || tLongFired) {{ tPendingDoubleDrag = false; tStart = null; trackPrev = null; return; }}
    const mode = $('liveInputMode').value;
    if (!tMoved || (tStart && tStart.loupeActive)) {{
      // If Pick/Drag Lock (✊) is active, a quick tap cleanly RELEASES mouse_up!
      if (dragLocked && mode === 'trackpad') {{
        setDragLock(false, true);
        tPendingDoubleDrag = false;
        tStart = null; trackPrev = null;
        return;
      }}
      const now = Date.now();
      lastTouchTapTs = now;
      // The first tap already sent one click. On the touch Lab let the
      // remote OS group successive clicks according to its own settings.
      const repeated = !tStart.loupeActive && (tPendingDoubleDrag || (now - lastTapTs) < 340);
      const isDbl = !touchLab && repeated;
      if (touchLab) cancelContextTap();
      lastTapTs = repeated ? 0 : now;
      tPendingDoubleDrag = false;
      pulseCursorTap(8);
      if (mode === 'trackpad') {{
        const tx = activeSnapEl ? activeSnapEl.cx : cursorX;
        const ty = activeSnapEl ? activeSnapEl.cy : cursorY;
        const cPt = desktopToStageFast(tx, ty);
        showRipple(cPt.x, cPt.y, false);
        sendInputFast({{ op: 'click', x: tx, y: ty, double: isDbl, button: 'left' }});
      }} else {{
        const pickX = tStart.loupeActive ? (tStart.curX || tStart.x) : tStart.x;
        const pickY = tStart.loupeActive ? (tStart.curY || tStart.y) : tStart.y;
        const p2 = tStart.tapPoint || clientToDesktop(pickX, pickY);
        if (p2) {{
          const tx = activeSnapEl ? activeSnapEl.cx : p2.x;
          const ty = activeSnapEl ? activeSnapEl.cy : p2.y;
          cursorX = tx; cursorY = ty; cursorXf = tx; cursorYf = ty;
          cursorDirty = true; scheduleRaf();
          const sp = desktopToStageFast(tx, ty);
          showRipple(sp.x, sp.y, false);
          sendInputFast({{ op: 'click', x: tx, y: ty, double: isDbl, button: 'left' }});
        }}
      }}
      setTimeout(pollSmartContext, 380);
    }}
    tPendingDoubleDrag = false;
    tStart = null;
    trackPrev = null;
  }}, {{ passive: false }});

  tvStage.addEventListener('touchcancel', (ev) => {{
    abortActiveTouch();
    if (touchLab) suppressUntilLift = getStageTouches(ev.touches || []).length > 0;
  }});
  if (touchLab) {{
    document.addEventListener('visibilitychange', () => {{
      if (document.hidden) {{
        stopTouchSession();
        cancelMobileKeyboard();
      }}
    }});
    window.addEventListener('pagehide', () => {{
      stopTouchSession();
      cancelMobileKeyboard();
    }});
    window.addEventListener('blur', () => stopTouchSession());
  }}

  // --- Floating Pill, Native OS Fullscreen + Keyboard Lock + Edge Auto-Hide ---
  function acquireKeyboardLock() {{
    try {{
      if (navigator.keyboard && typeof navigator.keyboard.lock === 'function') {{
        navigator.keyboard.lock(['Escape', 'AltLeft', 'AltRight', 'Tab', 'MetaLeft', 'MetaRight', 'F11']).catch(() => {{}});
      }}
    }} catch (_) {{}}
  }}
  function releaseKeyboardLock() {{
    try {{
      if (navigator.keyboard && typeof navigator.keyboard.unlock === 'function') {{
        navigator.keyboard.unlock();
      }}
    }} catch (_) {{}}
  }}
  function applyFullscreenVisuals(full) {{
    document.body.classList.toggle('live-full', full);
    $('btnLiveFull').textContent = full ? '✕ Thu nhỏ' : '⛶ Full';
    $('btnFloatFull').textContent = full ? '✕' : '⛶';
    if (!full) {{
      tvFloatBar.classList.remove('idle', 'collapsed', 'edge-hidden');
      tvEdgeNotch.classList.remove('show');
      $('btnFloatCollapse').textContent = '▴';
      releaseKeyboardLock();
    }} else {{
      acquireKeyboardLock();
      wakeFloatBar(2200);
      if (!isTouchDevice) {{
        showImeBadge('Toàn màn hình thật · Alt+Tab/Win gửi máy xa · Giữ Esc hoặc đưa chuột lên mép trên để thoát', 3000);
      }}
    }}
    syncToolbarLabels();
    setTimeout(refreshStageMetrics, 80);
    setTimeout(refreshStageMetrics, 260);
  }}
  function toggleFullscreen(forceState = null) {{
    const wantFull = forceState === null ? !document.body.classList.contains('live-full') : Boolean(forceState);
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (wantFull) {{
      applyFullscreenVisuals(true);
      const docEl = document.documentElement;
      try {{
        if (!fsEl && docEl.requestFullscreen) {{
          docEl.requestFullscreen({{ navigationUI: 'hide' }}).catch(() => {{}});
        }} else if (!fsEl && docEl.webkitRequestFullscreen) {{
          docEl.webkitRequestFullscreen();
        }}
      }} catch (_) {{}}
    }} else {{
      applyFullscreenVisuals(false);
      try {{
        if (fsEl && document.exitFullscreen) {{
          document.exitFullscreen().catch(() => {{}});
        }} else if (fsEl && document.webkitExitFullscreen) {{
          document.webkitExitFullscreen();
        }}
      }} catch (_) {{}}
    }}
  }}
  const onNativeFsChange = () => {{
    const isFs = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    if (!isFs && document.body.classList.contains('live-full') && !isTouchDevice) {{
      applyFullscreenVisuals(false);
    }} else if (isFs && !document.body.classList.contains('live-full')) {{
      applyFullscreenVisuals(true);
    }}
  }};
  document.addEventListener('fullscreenchange', onNativeFsChange);
  document.addEventListener('webkitfullscreenchange', onNativeFsChange);
  tvEdgeNotch.addEventListener('mouseenter', () => wakeFloatBar(3200));
  tvEdgeNotch.addEventListener('click', (ev) => {{ ev.stopPropagation(); wakeFloatBar(3600); }});
  tvFloatBar.addEventListener('mouseenter', () => {{ if (floatIdleTimer) clearTimeout(floatIdleTimer); tvFloatBar.classList.remove('idle', 'edge-hidden'); }});
  tvFloatBar.addEventListener('mouseleave', () => {{ if (document.body.classList.contains('live-full')) wakeFloatBar(1600); }});

  function pushWsConfigUpdate() {{
    if (liveMode === 'rtc' || !_wsReady()) return false;
    if (videoSession?.current() && videoSession.modeRequest) {{
      // Multiple changes while the previous codec drains need only the
      // last selection. The new surface sends its own ACK before applying it.
      videoSession.deferredProfile = true;
      return true;
    }}
    const mon = Number($('liveMonitor').value || '1');
    const {{ w, fps, br, q }} = parseQuality();
    const chroma444 = !isTouchDevice && chroma444Enabled && chroma444Supported &&
      !avoid444.has(currentPeer) && autoPilotMode !== 'eco';
    return wsSendJsonTagged(0x11, {{
      monitor: mon, max_width: w, quality: q, fps, bitrate_kbps: br, chroma444,
      cursor: !localCursorEnabled, force_full: true
    }});
  }}

  function installTouchProfile() {{
    if (!isTouchDevice || document.documentElement.hasAttribute('data-view-preview')) return;
    const button = $('btnTouchProfile');
    $('tvTouchProfile').classList.remove('hidden');
    button.disabled = false;
    button.classList.toggle('on', touchLab);
    button.textContent = touchLab ? 'Dùng kiểu cũ' : 'Bật nâng cao';
    button.setAttribute('aria-label', touchLab ? 'Mở lại với cảm ứng kiểu cũ' : 'Mở lại với cảm ứng nâng cao');
    button.addEventListener('click', () => {{
      // Installing the gesture handlers requires a fresh document. Never
      // move text, photos or clipboard contents into a URL or web storage.
      const draft = (!kbLiveMode && tvKeyInp.value && tvKeyInp.value !== KB_SENTINEL) ||
        $('tvCompText').value || pendingPhoto || kbComposing || kbPendingVal !== null;
      if (draft || isKeyDrawerOpen() || !$('tvComposerModal').classList.contains('hidden')) {{
        setToast('Hãy giữ lại nội dung đang soạn và đóng bàn phím trước khi chuyển.', 'busy');
        return;
      }}
      const next = new URL(location.href);
      const params = next.searchParams;
      params.set('tab', 'live');
      params.set('peer', currentPeer);
      params.set('monitor', $('liveMonitor').value || '1');
      if (touchLab) params.set('video', 'legacy');
      else params.delete('video');
      if (pausedByUser) params.set('paused', '1');
      else params.delete('paused');
      if (viewOnlyMode) params.set('view', 'only');
      else params.delete('view');
      if (touchLab) stopTouchSession();
      location.replace(next.href);
    }});
    const monitor = bootQs.get('monitor');
    if (/^(?:0|[1-9][0-9]?)$/.test(monitor || '')) {{
      const select = $('liveMonitor');
      if (!Array.from(select.options).some(o => o.value === monitor)) {{
        select.add(new Option('Màn ' + monitor, monitor));
      }}
      select.value = monitor;
    }}
  }}

  $('btnLiveToggle').addEventListener('click', () => {{
    pausedByUser = liveRunning;
    if (pausedByUser) stopLive();
    else startLive();
  }});
  $('liveMonitor').addEventListener('change', (ev) => {{
    syncToolbarLabels();
    resetZoom(false);
    // PipeWire binds a single monitor for the lifetime of its capture session.
    if (liveRunning) startLive();
    blurAndRearmKb(ev.target);
  }});
  $('liveQuality').addEventListener('change', (ev) => {{
    localStorage.setItem('ch_tv_qual', $('liveQuality').value);
    abrStep = 0; abrHighStreak = 0; abrLowStreak = 0;
    syncToolbarLabels();
    if (liveRunning && !pushWsConfigUpdate()) startLive();
    blurAndRearmKb(ev.target);
  }});
  $('liveInputMode').addEventListener('change', (ev) => {{
    if (touchLab) {{
      stopTouchSession();
      touchScrollMode = touchControlPage && $('liveInputMode').value === 'touch' &&
        localStorage.getItem('ch_tv_finger_scroll') === '1';
    }}
    localStorage.setItem('ch_tv_mode', $('liveInputMode').value);
    syncToolbarLabels();
    blurAndRearmKb(ev.target);
  }});
  $('btnLiveStreamMode').addEventListener('click', (ev) => {{
    const order = [];
    if (hasWebRtc) order.push('rtc');
    if (hasWebCodecs) order.push('h264');
    order.push('ws', 'turbo', 'mjpeg');
    liveMode = order[(order.indexOf(liveMode) + 1) % order.length];
    syncToolbarLabels();
    if (liveRunning) startLive();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnPopStream').addEventListener('click', () => $('btnLiveStreamMode').click());
  $('btnPopCrystal').addEventListener('click', (ev) => {{
    crystal1xEnabled = !crystal1xEnabled;
    localStorage.setItem('ch_tv_crystal1x', crystal1xEnabled ? '1' : '0');
    if (!crystal1xEnabled && viewZoom < 1.38) clearRetinaOverlay();
    else scheduleRetinaRoi(120, true);
    syncToolbarLabels();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnPopSnap').addEventListener('click', (ev) => {{
    snapEnabled = !snapEnabled;
    localStorage.setItem('ch_tv_snap', snapEnabled ? '1' : '0');
    if (!snapEnabled) {{ activeSnapEl = null; tvSnapBox.classList.add('hidden'); }}
    syncToolbarLabels();
    blurAndRearmKb(ev.currentTarget);
  }});
  function drawDiagSparkline() {{
    const cv = $('tvDiagSpark');
    if (!cv || sparkHistory.length < 2) return;
    const ctx = cv.getContext('2d');
    if (!ctx) return;
    const w = cv.width, h = cv.height;
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = 'rgba(148,163,184,0.14)';
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, h * 0.5); ctx.lineTo(w, h * 0.5); ctx.stroke();
    const plot = (fn, maxV, col) => {{
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      const n = sparkHistory.length;
      for (let i = 0; i < n; i++) {{
        const x = (i / Math.max(1, n - 1)) * w;
        const v = Math.max(0, Math.min(maxV, fn(sparkHistory[i])));
        const y = h - 3 - (v / maxV) * (h - 6);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }}
      ctx.stroke();
    }};
    plot((s) => s.fps, 144, '#34d399');
    plot((s) => s.jb, 40, '#fbbf24');
    plot((s) => s.rtt, 80, '#38bdf8');
  }}

  async function togglePipMode() {{
    if (!tvVideo || liveMode !== 'rtc' || tvVideo.readyState < 2) {{
      setToast('PiP hoạt động khi luồng WebRTC P2P đang chạy', 'busy');
      return;
    }}
    try {{
      if (document.pictureInPictureElement) {{
        await document.exitPictureInPicture();
        return;
      }}
      if (typeof tvVideo.requestPictureInPicture === 'function') {{
        await tvVideo.requestPictureInPicture();
        setToast('Đã thu nhỏ ' + currentPeer + ' ra cửa sổ nổi PiP', 'ok');
        return;
      }}
      if (typeof tvVideo.webkitSetPresentationMode === 'function') {{
        const nxt = tvVideo.webkitPresentationMode === 'picture-in-picture' ? 'inline' : 'picture-in-picture';
        tvVideo.webkitSetPresentationMode(nxt);
        return;
      }}
      setToast('Trình duyệt này chưa bật Picture-in-Picture', 'err');
    }} catch (err) {{
      setToast('PiP lỗi: ' + (err && err.message ? err.message : 'blocked'), 'err');
    }}
  }}

  function setViewOnly(on) {{
    if (touchLab && Boolean(on) !== viewOnlyMode) stopTouchSession();
    if (on) cancelMobileKeyboard();
    const changed = viewOnlyMode !== Boolean(on);
    viewOnlyMode = Boolean(on);
    if (touchLab) setAxisSocket(axisSocket);
    if (viewOnlyMode) clearPcTypeBuffer();
    if (changed) {{
      if (viewOnlyMode) {{
        stopClipSyncSession(clipSyncEnabled);
        smartCtx = {{ profile: 'desktop', process: '', title: '', elements: [], rect: null }};
        renderContextBar('desktop', '');
      }} else if (liveRunning && activeTab === 'live') {{
        if (clipSyncEnabled) startClipSyncSession();
        pollSmartContext();
      }}
    }}
    syncClipboardControls();
    if ($('btnLiveViewOnly')) $('btnLiveViewOnly').classList.toggle('on', viewOnlyMode);
    if ($('btnPopViewOnly')) {{
      $('btnPopViewOnly').textContent = viewOnlyMode ? 'BẬT' : 'TẮT';
      $('btnPopViewOnly').classList.toggle('on', viewOnlyMode);
    }}
    if ($('tvViewOnlyPill')) $('tvViewOnlyPill').classList.toggle('hidden', !viewOnlyMode);
    setToast(viewOnlyMode ? '👁 Chế độ Chỉ xem: đã khóa toàn bộ chuột & phím' : 'Đã mở lại quyền điều khiển chuột/phím', 'ok');
  }}

  async function toggleHostMute() {{
    try {{
      const {{ data }} = await postJson('/v1/topology/remote-control', {{ target_peer: currentPeer, op: 'host_mute' }}, 7000);
      const b = (data && data.body) || data || {{}};
      if (b.ok) setToast('🔇 Đã đảo trạng thái tắt/bật loa vật lý trên ' + currentPeer, 'ok');
      else setToast('Không chỉnh được loa: ' + (b.error || 'err'), 'err');
    }} catch (err) {{
      setToast('Lỗi tắt loa: ' + err.message, 'err');
    }}
  }}

  async function toggleVDisplay() {{
    try {{
      if (!vdispActive) {{
        const {{ data }} = await postJson('/v1/topology/remote-control', {{
          target_peer: currentPeer, op: 'vdisplay_apply', portrait: true, watchdog_s: 900,
        }}, 8000);
        const b = (data && data.body) || data || {{}};
        if (b.ok) {{
          vdispActive = true;
          if ($('btnPopVDisp')) {{ $('btnPopVDisp').textContent = 'BẬT'; $('btnPopVDisp').classList.add('on'); }}
          setToast('📱 Đã xoay màn ' + currentPeer + ' sang dọc theo điện thoại (tự khôi phục sau 15 phút hoặc khi tắt)', 'ok');
          if (liveRunning) startLive();
        }} else {{
          setToast('Màn dọc chưa hỗ trợ trên driver này (' + (b.error || b.cds_rc || 'err') + ') — dùng nút Khớp ĐT', 'busy');
        }}
      }} else {{
        await postJson('/v1/topology/remote-control', {{ target_peer: currentPeer, op: 'vdisplay_restore' }}, 8000);
        vdispActive = false;
        if ($('btnPopVDisp')) {{ $('btnPopVDisp').textContent = 'TẮT'; $('btnPopVDisp').classList.remove('on'); }}
        setToast('Đã trả lại độ phân giải ngang gốc cho ' + currentPeer, 'ok');
        if (liveRunning) startLive();
      }}
    }} catch (err) {{
      setToast('Lỗi màn ảo: ' + err.message, 'err');
    }}
  }}

  async function runBottleneckDoctor() {{
    const outEl = $('tvDoctorOut');
    if (outEl) {{ outEl.classList.remove('hidden'); outEl.textContent = 'Đang quét Tailscale, GPU HEVC/H.264, NIC & VDD trên ' + currentPeer + '...'; }}
    try {{
      const {{ data }} = await postJson('/v1/topology/remote-control', {{ target_peer: currentPeer, op: 'net_doctor' }}, 10000);
      const b = (data && data.body) || data || {{}};
      if (!b.ok) {{
        if (outEl) outEl.textContent = 'Lỗi quét: ' + (b.error || 'timeout');
        return;
      }}
      const enc = b.encoders || {{}};
      const ts = b.tailscale || {{}};
      const peers = (ts.peers || []).filter((p) => p.online).map((p) => p.host + ':' + p.path).join(', ') || (ts.available ? 'online' : 'n/a');
      const vd = b.vdisplay || {{}};
      const nicWarn = (b.nic_power_warnings || []).length ? ('⚠ NIC EEE: ' + b.nic_power_warnings.join('; ')) : '✅ NIC Power-Saving: OK';
      const lines = [
        'Host: ' + (b.host || currentPeer) + ' (' + (b.elapsed_ms || 0) + 'ms)',
        'GPU: H.264=' + (enc.h264 || '?') + ' | HEVC=' + (enc.hevc || 'n/a') + ' | Codec=' + rtcActiveCodec.toUpperCase() + ((rtcSiliconFlags & 0x04) ? ' · SILICON NVENC' : '') + ((rtcSiliconFlags & 0x08) ? ' · RPI' : ''),
        'PHANTOM: Crystal=' + crystalCrispCount + '/' + CRYSTAL_N + ' ô | BWE=' + (rtcBweKbps || '--') + 'k | Enc=' + (rtcEncKbps || '--') + 'k | NACK=' + rtcNackTx + ' | Swaps=' + rtcSwaps,
        'Tailscale: ' + peers,
        nicWarn,
        'VDD: ' + (vd.vdd_installed ? 'Sẵn sàng' : 'Chưa cài')
          + ' | Lock/UAC Helper: ' + (vd.uac_helper_live ? (vd.uac_helper_system ? 'SYSTEM LIVE' : 'LIVE') : (vd.uac_helper_ready ? 'Đã cài (chưa chạy)' : 'Chưa cài'))
          + (vd.session_locked ? ' | Session: LOCKED' : '')
          + (vd.input_desktop ? (' | Desktop: ' + vd.input_desktop) : '')
          + (vd.sas_enabled ? ' | SAS: ON' : ''),
      ];
      if (outEl) outEl.textContent = lines.join('\\n');
    }} catch (err) {{
      if (outEl) outEl.textContent = 'Lỗi quét: ' + err.message;
    }}
  }}

  function renderAwakeBadge(aw) {{
    const lbl = $('awakeStateLbl');
    if (!lbl) return;
    if (!aw || !aw.active) {{
      lbl.textContent = 'Tắt';
      lbl.style.color = 'var(--muted)';
    }} else if (aw.mode === 'indefinite') {{
      lbl.textContent = 'BẬT · Luôn thức';
      lbl.style.color = '#34d399';
    }} else {{
      const m = Math.max(1, Math.ceil((aw.remaining_s || 0) / 60));
      lbl.textContent = 'BẬT · còn ' + (m >= 60 ? (Math.floor(m / 60) + 'h ' + (m % 60) + 'm') : (m + 'm'));
      lbl.style.color = '#34d399';
    }}
    document.querySelectorAll('.awake-btn').forEach((btn) => {{
      const bm = Number(btn.getAttribute('data-mins') || '0');
      const act = (!aw || !aw.active) ? (bm === 0) : (aw.mode === 'indefinite' ? bm < 0 : (bm > 0 && Math.abs((aw.remaining_s || 0) / 60 - bm) <= 120));
      btn.classList.toggle('on', act);
    }});
  }}

  async function setAwakeMode(minutes, monOff = false) {{
    try {{
      const {{ data }} = await postJson('/v1/topology/remote-power', {{
        target_peer: currentPeer, action: 'awake', awake_minutes: Number(minutes), monitor_off: Boolean(monOff),
      }}, 8000);
      const b = (data && data.body) || data || {{}};
      if (b.ok) {{
        renderAwakeBadge(b);
        const msg = minutes === 0 ? 'Đã tắt Giữ thức trên ' + currentPeer
          : (minutes < 0 ? '☕ ' + currentPeer + ' sẽ luôn thức không tự ngủ' : ('☕ Giữ thức ' + currentPeer + ' ' + Math.round(minutes / 60) + 'h' + (monOff ? ' + tắt đèn màn hình' : '')));
        setToast(msg, 'ok');
      }} else {{
        setToast('Lỗi Giữ thức: ' + (b.error || 'err'), 'err');
      }}
    }} catch (err) {{
      setToast('Lỗi Giữ thức: ' + err.message, 'err');
    }}
  }}

  if ($('btnLivePip')) $('btnLivePip').addEventListener('click', (ev) => {{ togglePipMode(); blurAndRearmKb(ev.currentTarget); }});
  if ($('btnFloatPip')) $('btnFloatPip').addEventListener('click', (ev) => {{ ev.stopPropagation(); togglePipMode(); }});
  if ($('btnLiveViewOnly')) $('btnLiveViewOnly').addEventListener('click', (ev) => {{ setViewOnly(!viewOnlyMode); blurAndRearmKb(ev.currentTarget); }});
  if ($('btnPopViewOnly')) $('btnPopViewOnly').addEventListener('click', (ev) => {{ ev.stopPropagation(); setViewOnly(!viewOnlyMode); }});
  if ($('btnPopHostMute')) $('btnPopHostMute').addEventListener('click', (ev) => {{ ev.stopPropagation(); toggleHostMute(); }});
  if ($('btnPopVDisp')) $('btnPopVDisp').addEventListener('click', (ev) => {{ ev.stopPropagation(); toggleVDisplay(); }});
  if ($('btnPopDoctor')) $('btnPopDoctor').addEventListener('click', (ev) => {{ ev.stopPropagation(); runBottleneckDoctor(); }});
  if ($('tvPopCodec')) $('tvPopCodec').addEventListener('change', () => {{ if (liveRunning && liveMode === 'rtc') startLive(); }});
  document.querySelectorAll('.awake-btn').forEach((btn) => {{
    btn.addEventListener('click', () => setAwakeMode(Number(btn.getAttribute('data-mins') || '0'), false));
  }});
  if ($('btnAwakeDark')) $('btnAwakeDark').addEventListener('click', () => setAwakeMode(240, true));
  window.addEventListener('beforeunload', () => {{
    if (vdispActive && navigator.sendBeacon) {{
      try {{ navigator.sendBeacon('/v1/topology/remote-control', new Blob([JSON.stringify({{ target_peer: currentPeer, op: 'vdisplay_restore' }})], {{ type: 'application/json' }})); }} catch (_) {{}}
    }}
  }});

  $('btnLiveFull').addEventListener('click', (ev) => {{ toggleFullscreen(); blurAndRearmKb(ev.currentTarget); }});
  if ($('btnLiveBeam')) {{
    $('btnLiveBeam').addEventListener('click', () => {{
      if ($('beamPeerA')) $('beamPeerA').value = currentPeer;
      if (typeof beamState !== 'undefined') {{
        if (beamState.A.peer !== currentPeer) {{
          beamState.A.peer = currentPeer;
          beamState.A.path = '';
          beamState.A.parent = '';
          beamState.A.roots = [];
          beamState.A.entries = [];
        }}
        beamState.uploadSide = 'A';
      }}
      switchTab('drop');
    }});
  }}
  // Live-Screen Drag-and-Drop File Teleport straight onto remote desktop (#tvStage)!
  let _stageDragDepth = 0;
  tvStage.addEventListener('dragenter', (ev) => {{
    if (!ev.dataTransfer || !ev.dataTransfer.types || !Array.from(ev.dataTransfer.types).includes('Files')) return;
    ev.preventDefault();
    _stageDragDepth++;
    if ($('tvStageDropTxt')) $('tvStageDropTxt').textContent = 'Thả file để gửi thẳng vào ' + currentPeer + ' (ChimeraInbox)';
    if ($('tvStageDropMask')) $('tvStageDropMask').classList.remove('hidden');
  }});
  tvStage.addEventListener('dragover', (ev) => {{
    if (!ev.dataTransfer || !ev.dataTransfer.types || !Array.from(ev.dataTransfer.types).includes('Files')) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'copy';
  }});
  tvStage.addEventListener('dragleave', () => {{
    _stageDragDepth = Math.max(0, _stageDragDepth - 1);
    if (_stageDragDepth === 0 && $('tvStageDropMask')) $('tvStageDropMask').classList.add('hidden');
  }});
  tvStage.addEventListener('drop', async (ev) => {{
    _stageDragDepth = 0;
    if ($('tvStageDropMask')) $('tvStageDropMask').classList.add('hidden');
    const files = ev.dataTransfer && ev.dataTransfer.files;
    if (!files || !files.length) return;
    ev.preventDefault();
    await uploadFilesStreaming(files, currentPeer, '', true);
  }});
  $('btnFloatFull').addEventListener('click', (ev) => {{ toggleFullscreen(); blurAndRearmKb(ev.currentTarget); }});
  $('btnLiveAudio').addEventListener('click', (ev) => {{ toggleAudio(); blurAndRearmKb(ev.currentTarget); }});
  $('btnFloatAudio').addEventListener('click', (ev) => {{ toggleAudio(); wakeFloatBar(2400); blurAndRearmKb(ev.currentTarget); }});
  $('btnFloatPin').addEventListener('click', (ev) => {{
    floatBarPinned = !floatBarPinned;
    syncToolbarLabels();
    if (!floatBarPinned) wakeFloatBar(1800);
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnPopCas').addEventListener('click', (ev) => {{
    casEnabled = !casEnabled;
    localStorage.setItem('ch_tv_cas', casEnabled ? '1' : '0');
    syncToolbarLabels();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnFloatCollapse').addEventListener('click', (ev) => {{
    const c = tvFloatBar.classList.toggle('collapsed');
    $('btnFloatCollapse').textContent = c ? '▾' : '▴';
    wakeFloatBar();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnFloatMon').addEventListener('click', (ev) => {{
    const selM = $('liveMonitor');
    selM.selectedIndex = (selM.selectedIndex + 1) % selM.options.length;
    selM.dispatchEvent(new Event('change'));
    wakeFloatBar();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnFloatMode').addEventListener('click', (ev) => {{
    $('liveInputMode').value = ($('liveInputMode').value === 'trackpad') ? 'touch' : 'trackpad';
    $('liveInputMode').dispatchEvent(new Event('change'));
    wakeFloatBar();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnFloatZoom').addEventListener('click', (ev) => {{
    const nextZ = viewZoom < 1.4 ? 2.2 : (viewZoom < 2.8 ? 3.5 : 1.0);
    const cPt = desktopToStageFast(cursorX, cursorY);
    zoomAroundStagePoint(nextZ, cPt.x || mStageW / 2, cPt.y || mStageH / 2, true);
    wakeFloatBar();
    blurAndRearmKb(ev.currentTarget);
  }});
  $('btnFloatKeys').addEventListener('click', () => {{
    if (isKeyDrawerOpen()) closeMobileKeyboard();
    else openMobileKeyboard();
    wakeFloatBar();
  }});
  $('btnDockKey').addEventListener('click', () => {{
    if (isKeyDrawerOpen()) closeMobileKeyboard();
    else openMobileKeyboard();
  }});
  $('tvKbHintChip').addEventListener('click', () => openMobileKeyboard());
  $('btnTvDrawerClose').addEventListener('click', closeMobileKeyboard);
  $('btnTvKeyMode').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnTvKeyMode').addEventListener('click', () => {{
    if (!mobileKeyboardReady() || kbComposing) return;
    flushMobileLiveDiff();
    kbLiveMode = !kbLiveMode;
    syncKbModeUi();
    syncKeyboardViewport();
    try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}}
  }});
  $('btnTvPaste').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnTvPaste').addEventListener('click', () => pasteLocalClipboardToRemote());
  document.querySelectorAll('.mod-key').forEach((b) => {{
    b.addEventListener('mousedown', (ev) => ev.preventDefault());
    b.addEventListener('click', () => {{
      const m = b.getAttribute('data-mod');
      if (stickyMods.has(m)) stickyMods.delete(m);
      else stickyMods.add(m);
      renderStickyMods();
      if (isKeyDrawerOpen()) {{ try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}} }}
    }});
  }});
  document.querySelectorAll('.hk-fast').forEach((b) => {{
    b.addEventListener('mousedown', (ev) => ev.preventDefault());
    b.addEventListener('click', () => {{
      const base = (b.getAttribute('data-keys') || '').split(',').filter(Boolean);
      const combo = stickyMods.size ? Array.from(stickyMods).concat(base.filter((k) => !stickyMods.has(k))) : base;
      clearStickyMods();
      const kStr = combo.join(',');
      if (kStr === 'ctrl,c' || kStr === 'ctrl,shift,c') {{
        syncAndCopyRemote(combo);
      }} else if (kStr === 'ctrl,v' || kStr === 'ctrl,shift,v') {{
        syncLocalThenPaste(combo);
      }} else {{
        sendInputFast({{ op: 'hotkey', keys: combo }});
      }}
      if (isKeyDrawerOpen()) {{ try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}} }}
    }});
  }});
  // --- v64b 1-Tap Autopilot & CHIMERA Spotlight Command Deck ---
  function toggleAutoPilotMode(ev) {{
    autoPilotMode = (autoPilotMode === 'auto') ? 'eco' : 'auto';
    localStorage.setItem('ch_tv_autopilot', autoPilotMode);
    const targetVal = (autoPilotMode === 'eco') ? '1280:60:3200' : (isTouchDevice ? '1920:60:5500' : '1920:60:12000');
    const targetBr = (autoPilotMode === 'eco') ? 3200 : (isTouchDevice ? 5500 : 12000);
    $('liveQuality').value = targetVal;
    if ($('tvPopQuality')) $('tvPopQuality').value = targetVal;
    syncToolbarLabels();
    if (liveRunning) {{
      if (_rtcCtrlReady()) {{
        // 0.075ms live NVENC dynamic bitrate glide (0 reconnect, 0 blackout!)
        wsSendJsonTagged(0x11, {{ bitrate_kbps: targetBr }});
      }} else if (liveMode === 'h264' || liveMode === 'ws') {{
        // A verified native base proves desktop support. A touch client
        // never requests 4:4:4, so a negotiated v1 worker can keep its
        // existing 4:2:0 capture across Eco, Auto and Code transitions.
        const canSwitch = videoLab && videoSession?.current() &&
          ((liveMode === 'h264' && videoSession.desktopProfiles) ||
           (videoSession.canSwitch && (isTouchDevice || videoSession.desktop)));
        if (!canSwitch || !pushWsConfigUpdate()) startLive();
      }}
    }}
    setToast(autoPilotMode === 'eco' ? 'Đã chọn tiết kiệm dữ liệu' : 'Đã chọn chất lượng tự động', 'ok');
    if (ev && ev.currentTarget) blurAndRearmKb(ev.currentTarget);
  }}

  function updateSpotlightHealth() {{
    const el = $('tvSpotHealth');
    if (!el) return;
    const stats = window.__chimeraWSStats;
    if (stats && videoSession) {{
      const rtt = stats.rttMs === null ? '' : ' · RTT ' + stats.rttMs + ' ms';
      el.textContent = currentPeer + ' · ' + stats.codec + ' · ' + stats.width + '×' + stats.height +
        rtt + ' · P95 nhận → vẽ ' + stats.drawP95Ms + ' ms';
      return;
    }}
    const sil = (rtcSiliconFlags & 0x04) ? 'NVENC Silicon' : (liveMode === 'rtc' ? 'WebRTC P2P' : 'WebCodecs High');
    const rpi = (rtcSiliconFlags & 0x08) ? ' · RPI' : '';
    const c444 = ((rtcSiliconFlags & 0x10) || (liveMode === 'h264' && chroma444Enabled && chroma444Supported)) ? ' · 4:4:4' : '';
    const rtt = wsRttMs ? (wsRttMs + 'ms') : '--';
    el.textContent = '⚡ ' + currentPeer + ' · ' + sil + rpi + c444 + ' · Crystal ' + crystalCrispCount + '/' + CRYSTAL_N + ' ô · ' + rtt + (rtcNackTx ? (' · NACK ' + rtcNackTx) : '');
  }}

  function renderSpotlightPeers() {{
    const box = $('tvSpotPeers');
    if (!box) return;
    box.innerHTML = '';
    (CFG.peers || []).forEach((p) => {{
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'mini-btn' + (p === currentPeer ? ' on' : '');
      b.textContent = (p === currentPeer ? '● ' : '') + p;
      b.addEventListener('click', () => {{
        closeSpotlight();
        if (p !== currentPeer) {{
          sel.value = p;
          sel.dispatchEvent(new Event('change'));
        }}
      }});
      box.appendChild(b);
    }});
  }}

  function openSpotlight() {{
    const sp = $('tvSpotlight');
    if (!sp) return;
    renderSpotlightPeers();
    updateSpotlightHealth();
    sp.classList.remove('hidden');
  }}

  function closeSpotlight() {{
    const sp = $('tvSpotlight');
    if (!sp) return;
    sp.classList.add('hidden');
    if (!isTouchDevice && liveRunning) setTimeout(focusRemoteKeyboard, 20);
  }}

  function toggleSpotlight() {{
    const sp = $('tvSpotlight');
    if (!sp) return;
    if (sp.classList.contains('hidden')) openSpotlight();
    else closeSpotlight();
  }}

  function downloadLiveScreenshot() {{
    try {{
      const cv = document.createElement('canvas');
      const src = (liveMode === 'rtc' && tvVideo.videoWidth > 0) ? tvVideo : (glActive ? tvGlCanvas : tvCanvas);
      const sw = src.videoWidth || src.width || 1920;
      const sh = src.videoHeight || src.height || 1080;
      cv.width = sw; cv.height = sh;
      const ctx = cv.getContext('2d');
      ctx.drawImage(src, 0, 0, sw, sh);
      if (roiActive && tvSharpCanvas.width > 1 && !tvSharpCanvas.classList.contains('hidden')) {{
        ctx.drawImage(tvSharpCanvas, 0, 0, sw, sh);
      }}
      const a = document.createElement('a');
      a.download = 'chimera_' + currentPeer + '_' + Date.now() + '.png';
      a.href = cv.toDataURL('image/png');
      a.click();
      setToast('📸 Đã tải ảnh màn hình ' + currentPeer + ' (' + sw + '×' + sh + ')', 'ok');
    }} catch (_) {{
      setToast('Chưa có khung hình để chụp', 'err');
    }}
  }}

  if ($('btnAutoPilot')) $('btnAutoPilot').addEventListener('click', toggleAutoPilotMode);
  if ($('btnCodeLossless')) {{
    $('btnCodeLossless').addEventListener('click', (ev) => {{
      if (liveRunning && videoSession && videoSession.requestMode(liveMode !== 'ws')) {{
        blurAndRearmKb(ev.currentTarget);
        return;
      }}
      if (liveMode === 'ws') {{
        liveMode = prevVideoModeBeforeCode || (hasWebCodecs ? 'h264' : 'rtc');
        setToast('Đã trở lại chế độ video', 'ok');
      }} else {{
        prevVideoModeBeforeCode = liveMode;
        liveMode = 'ws';
        setToast('Code 1:1 · ưu tiên PNG khi dừng cuộn', 'ok');
      }}
      syncToolbarLabels();
      if (liveRunning) startLive();
      blurAndRearmKb(ev.currentTarget);
    }});
  }}
  if ($('btnPopAutoPilot')) $('btnPopAutoPilot').addEventListener('click', toggleAutoPilotMode);
  if ($('btnPopChroma444')) {{
    $('btnPopChroma444').addEventListener('click', (ev) => {{
      ev.stopPropagation();
        chroma444Enabled = !chroma444Enabled;
        avoid444.delete(currentPeer);
        localStorage.setItem('ch_tv_chroma444', chroma444Enabled ? '1' : '0');
      syncToolbarLabels();
      if (liveRunning && liveMode === 'h264') startLive();
    }});
  }}
  if ($('btnClipQuick')) {{
    $('btnClipQuick').addEventListener('click', (ev) => {{
      setClipSyncEnabled(!clipSyncEnabled);
      blurAndRearmKb(ev.currentTarget);
    }});
  }}
  if ($('btnSpotlight')) $('btnSpotlight').addEventListener('click', () => toggleSpotlight());
  if ($('btnSpotClose')) $('btnSpotClose').addEventListener('click', () => closeSpotlight());
  if ($('tvSpotlight')) {{
    $('tvSpotlight').addEventListener('click', (ev) => {{ if (ev.target === $('tvSpotlight')) closeSpotlight(); }});
    $('tvSpotlight').querySelectorAll('[data-spot]').forEach((btn) => {{
      btn.addEventListener('click', () => {{
        const act = btn.getAttribute('data-spot');
        closeSpotlight();
        if (act === 'paste') pasteLocalClipboardToRemote();
        else if (act === 'shot') downloadLiveScreenshot();
        else if (act === 'photo') openPhotoTray();
        else if (act === 'compose') openNativeComposer();
        else if (act === 'alttab') sendInputFast({{ op: 'hotkey', keys: ['alt', 'tab'] }});
        else if (act === 'wind') sendInputFast({{ op: 'hotkey', keys: ['win', 'd'] }});
        else if (act === 'taskmgr') sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'shift', 'esc'] }});
        else if (act === 'cad') sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'alt', 'delete'] }});
        else if (act === 'unlock') $('btnTvWakeLock').click();
        else if (act === 'pip') $('btnLivePip').click();
        else if (act === 'viewonly') $('btnLiveViewOnly').click();
        else if (act === 'hostmute') $('btnPopHostMute').click();
        else if (act === 'awake4h') setAwakeMode(240, false);
        else if (act === 'monoff') $('btnMonOff').click();
        else if (act === 'doctor') {{ $('tvPopover').classList.remove('hidden'); runBottleneckDoctor(); }}
        else if (act === 'eco') toggleAutoPilotMode();
      }});
    }});
  }}
  if ($('btnInlineGear')) {{
    $('btnInlineGear').addEventListener('click', (ev) => {{
      const hidden = $('tvPopover').classList.toggle('hidden');
      $('btnInlineGear').classList.toggle('on', !hidden);
      blurAndRearmKb(ev.currentTarget);
    }});
  }}

  $('btnFloatGear').addEventListener('click', () => {{
    const hidden = $('tvPopover').classList.toggle('hidden');
    $('btnFloatGear').classList.toggle('on', !hidden);
    tvFloatBar.classList.toggle('open', !hidden);
  }});
  $('btnPopClose').addEventListener('click', () => {{
    $('tvPopover').classList.add('hidden');
    $('btnFloatGear').classList.remove('on');
    tvFloatBar.classList.remove('open');
  }});
  $('tvPopPeer').addEventListener('change', () => {{
    sel.value = $('tvPopPeer').value;
    sel.dispatchEvent(new Event('change'));
  }});
  $('tvPopQuality').addEventListener('change', () => {{
    $('liveQuality').value = $('tvPopQuality').value;
    $('liveQuality').dispatchEvent(new Event('change'));
  }});
  $('tvSensRange').addEventListener('input', () => {{
    trackSens = Number($('tvSensRange').value) || 1.2;
    $('tvSensLbl').textContent = trackSens.toFixed(1) + '×';
    localStorage.setItem('ch_tv_sens', String(trackSens));
  }});
  $('btnPopDirectKeys').addEventListener('click', () => {{
    directKeysEnabled = !directKeysEnabled;
    syncToolbarLabels();
  }});
  if ($('btnClipSyncToggle')) {{
    $('btnClipSyncToggle').addEventListener('click', (ev) => {{
      setClipSyncEnabled(!clipSyncEnabled);
      blurAndRearmKb(ev.currentTarget);
    }});
  }}
  if ($('btnPopClipSync')) {{
    $('btnPopClipSync').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      setClipSyncEnabled(!clipSyncEnabled);
    }});
  }}
  if ($('btnClipCopyChip')) {{
    $('btnClipCopyChip').addEventListener('click', async (ev) => {{
      ev.stopPropagation();
      const msg = pendingLocalCopyObj;
      const gen = clipSessionGen;
      if (viewOnlyMode || !clipSyncEnabled || !liveRunning || !msg) {{ $('btnClipCopyChip').classList.add('hidden'); return; }}
      try {{
        if (msg.kind === 'image' && navigator.clipboard && typeof navigator.clipboard.write === 'function' && typeof window.ClipboardItem === 'function') {{
          await navigator.clipboard.write([new window.ClipboardItem({{ 'image/png': b64ToPngBlob(String(msg.data_b64 || '')) }})]);
        }} else if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {{
          await navigator.clipboard.writeText(String(msg.text || ''));
        }}
        if (gen !== clipSessionGen) return;
        if (msg.sha256) lastSyncedClipHash = String(msg.sha256);
        pendingLocalCopyObj = null;
        $('btnClipCopyChip').classList.add('hidden');
        setToast('📋 Đã chép vào clipboard máy này', 'ok');
      }} catch (_) {{
        setToast('Trình duyệt từ chối ghi clipboard', 'err');
      }}
      blurAndRearmKb(ev.currentTarget);
    }});
  }}
  $('btnPopAutoKb').addEventListener('click', () => {{
    autoKbEnabled = !autoKbEnabled;
    localStorage.setItem('ch_tv_autokb', autoKbEnabled ? '1' : '0');
    syncToolbarLabels();
  }});
  $('btnPopRetina').addEventListener('click', () => {{
    retinaZoomEnabled = !retinaZoomEnabled;
    localStorage.setItem('ch_tv_retina', retinaZoomEnabled ? '1' : '0');
    if (retinaZoomEnabled && viewZoom >= 1.38) scheduleRetinaRoi(80, true);
    else clearRetinaOverlay();
    syncToolbarLabels();
  }});
  if ($('btnPopLocalCursor')) {{
    $('btnPopLocalCursor').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      localCursorEnabled = !localCursorEnabled;
      localStorage.setItem('ch_tv_local_cur', localCursorEnabled ? '1' : '0');
      if (!localCursorEnabled) tvStage.style.cursor = 'default';
      syncToolbarLabels();
      if (liveRunning && (liveMode === 'rtc' || liveMode === 'h264' || liveMode === 'ws')) startLive();
    }});
  }}
  $('btnFloatRetina').addEventListener('click', (ev) => {{
    $('btnPopRetina').click();
    blurAndRearmKb(ev.currentTarget);
  }});

  // --- Mobile Camera / Photo-to-Chat Paste Engine (CF_DIB Windows + wl-copy Linux -> Ctrl+V into Antigravity/Zalo/Chrome) ---
  function openPhotoTray() {{
    if (!isKeyDrawerOpen()) {{
      if (touchLab && !canSendTouchPointer()) return;
      beginKeyboardSession();
      tvKeyDrawer.classList.remove('hidden');
      $('btnFloatKeys').classList.add('on');
      $('btnDockKey').classList.add('held');
      syncKbModeUi();
      syncKeyboardViewport();
    }}
    $('tvPhotoTray').classList.remove('hidden');
    $('tvPhotoPickRow').classList.toggle('hidden', Boolean(pendingPhoto));
    $('tvPhotoPrevRow').classList.toggle('hidden', !pendingPhoto);
    syncKeyboardViewport();
  }}

  function closePhotoTray(clearImg = false) {{
    if (clearImg) {{
      pendingPhoto = null;
      $('tvPhotoThumb').src = '';
      $('tvCamInp').value = '';
      $('tvPhotoInp').value = '';
      syncKbModeUi();
    }}
    $('tvPhotoTray').classList.add('hidden');
    syncKeyboardViewport();
  }}

  async function prepareSelectedPhoto(file) {{
    if (!file) return;
    showImeBadge('📷 Đang nén ảnh chuẩn HD...', 0);
    try {{
      const imgUrl = URL.createObjectURL(file);
      const im = await new Promise((res, rej) => {{
        const el = new Image();
        el.onload = () => res(el);
        el.onerror = rej;
        el.src = imgUrl;
      }});
      const maxSide = 1600;
      const scale = Math.min(1, maxSide / Math.max(1, im.naturalWidth, im.naturalHeight));
      const tw = Math.max(1, Math.round(im.naturalWidth * scale));
      const th = Math.max(1, Math.round(im.naturalHeight * scale));
      const cv = document.createElement('canvas');
      cv.width = tw; cv.height = th;
      const c2 = cv.getContext('2d');
      c2.drawImage(im, 0, 0, tw, th);
      URL.revokeObjectURL(imgUrl);
      const dataUrl = cv.toDataURL('image/jpeg', 0.86);
      const b64 = dataUrl.split(',')[1] || '';
      const approxBytes = Math.round(b64.length * 0.75);
      const safeBase = (file.name || ('cam_' + Date.now())).replace(/\\.[^.]+$/, '') + '.jpg';
      pendingPhoto = {{ b64, name: safeBase, w: tw, h: th, bytes: approxBytes }};
      $('tvPhotoThumb').src = dataUrl;
      $('tvPhotoMeta').textContent = tw + '×' + th + ' · ' + fmtBytes(approxBytes);
      if ($('tvComposerModal') && !$('tvComposerModal').classList.contains('hidden')) {{
        $('tvCompThumb').src = dataUrl;
        $('tvCompPhotoMeta').textContent = tw + '×' + th + ' · ' + fmtBytes(approxBytes);
        $('tvCompPhotoPrev').classList.remove('hidden');
      }}
      $('tvPhotoPickRow').classList.add('hidden');
      $('tvPhotoPrevRow').classList.remove('hidden');
      $('tvPhotoTray').classList.remove('hidden');
      tvKeyInp.value = '';
      kbPrevRaw = '';
      tvKeyInp.placeholder = 'Nhập lời nhắn kèm ảnh (tùy chọn)...';
      showImeBadge('📸 Ảnh sẵn sàng — nhập lời nhắn rồi bấm Dán ảnh', 2000);
      syncKeyboardViewport();
    }} catch (err) {{
      showImeBadge('Lỗi đọc ảnh: ' + (err && err.message ? err.message : 'không hỗ trợ'), 2200);
    }}
  }}

  async function sendPendingPhoto(pressEnter = false) {{
    if (!pendingPhoto) return;
    const cap = tvKeyInp.value.replace(/\\u200B/g, '').normalize('NFC').trim();
    const btnP = $('btnPhotoPaste');
    const btnS = $('btnPhotoPasteSend');
    btnP.disabled = true; btnS.disabled = true;
    showImeBadge('📤 Đang dán ảnh vào ' + currentPeer + '...', 0);
    try {{
      const r = await rcCall('paste_image', {{
        filename: pendingPhoto.name,
        data_b64: pendingPhoto.b64,
        caption: cap,
        auto_paste: true,
        press_enter: pressEnter,
      }}, 26000);
      if (r && r.ok) {{
        if (r.client_paste_needed) {{
          // Linux Wayland (svhome): wl-copy loaded image/png -> fire Ctrl+V + caption via live Wayland WS
          await sendInputFast({{ op: 'hotkey', keys: ['ctrl', 'v'] }});
          if (cap) {{
            setTimeout(() => sendInputFast({{ op: 'type_text', text: cap, press_enter: pressEnter }}), 260);
          }} else if (pressEnter) {{
            setTimeout(() => sendInputFast({{ op: 'hotkey', keys: ['enter'] }}), 300);
          }}
        }}
        resetMobileLiveBuffer();
        closePhotoTray(true);
        showImeBadge('📸 Đã dán ảnh vào ô chat ' + currentPeer + (pressEnter ? ' & gửi!' : '!'), 2200);
        if (viewZoom >= 1.38 && retinaZoomEnabled) scheduleRetinaRoi(350, true);
      }} else {{
        showImeBadge('Lỗi dán ảnh: ' + ((r && r.error) || 'unknown'), 2600);
      }}
    }} finally {{
      btnP.disabled = false; btnS.disabled = false;
    }}
  }}

  $('btnFloatCam').addEventListener('click', () => {{
    if (!$('tvPhotoTray').classList.contains('hidden')) closePhotoTray(false);
    else openPhotoTray();
    wakeFloatBar();
  }});
  $('btnTvCam').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnTvCam').addEventListener('click', () => {{
    if (!$('tvPhotoTray').classList.contains('hidden')) closePhotoTray(false);
    else openPhotoTray();
  }});
  $('btnCamSnap').addEventListener('click', () => $('tvCamInp').click());
  $('btnPhotoPick').addEventListener('click', () => $('tvPhotoInp').click());
  $('btnPhotoTrayClose').addEventListener('click', () => closePhotoTray(false));
  $('btnPhotoClear').addEventListener('click', () => closePhotoTray(true));
  $('tvCamInp').addEventListener('change', (ev) => {{
    const f = ev.target.files && ev.target.files[0];
    if (f) prepareSelectedPhoto(f);
  }});
  $('tvPhotoInp').addEventListener('change', (ev) => {{
    const f = ev.target.files && ev.target.files[0];
    if (f) prepareSelectedPhoto(f);
  }});
  $('btnPhotoPaste').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnPhotoPaste').addEventListener('click', () => sendPendingPhoto(false));
  $('btnPhotoPasteSend').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnPhotoPasteSend').addEventListener('click', () => sendPendingPhoto(true));
  $('btnPopDock').addEventListener('click', () => {{
    dockEnabled = !dockEnabled;
    localStorage.setItem('ch_tv_dock', dockEnabled ? '1' : '0');
    syncToolbarLabels();
  }});
  if ($('btnPopRadial')) {{
    $('btnPopRadial').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      radialOrbEnabled = !radialOrbEnabled;
      localStorage.setItem('ch_tv_radial', radialOrbEnabled ? '1' : '0');
      syncToolbarLabels();
    }});
  }}

  // --- v37 Magic Mouse Capsule [ L | Scroll Wheel / Middle | R ] + Split-Hand Multi-Touch ---
  const tvMouseCapsule = $('tvMouseCapsule');
  const tvCapWheel = $('tvCapWheel');
  const tvCapWheelGrooves = $('tvCapWheelGrooves');
  const tvEdgeScrollRail = $('tvEdgeScrollRail');
  const tvEdgeScrollThumb = $('tvEdgeScrollThumb');
  const tvGyroBadge = $('tvGyroBadge');

  function applySavedCapsulePos() {{
    if (!tvMouseCapsule) return;
    try {{
      const raw = localStorage.getItem('ch_tv_cap_pos');
      if (!raw) return;
      const p = JSON.parse(raw);
      if (typeof p.x === 'number' && typeof p.y === 'number') {{
        const maxX = Math.max(8, (mStageW || window.innerWidth) - 180);
        const maxY = Math.max(8, (mStageH || window.innerHeight) - 56);
        tvMouseCapsule.style.left = Math.max(8, Math.min(maxX, p.x)) + 'px';
        tvMouseCapsule.style.top = Math.max(52, Math.min(maxY, p.y)) + 'px';
        tvMouseCapsule.style.bottom = 'auto';
        tvMouseCapsule.style.transform = 'none';
      }}
    }} catch (_) {{}}
  }}
  applySavedCapsulePos();

  // Drag grip to place Magic Mouse Capsule anywhere on stage
  let capGripState = null;
  if ($('tvCapGrip')) {{
    const startGrip = (x, y, tid) => {{
      if (touchLab && capGripState) return;
      const r = tvMouseCapsule.getBoundingClientRect();
      const sb = tvStage.getBoundingClientRect();
      capGripState = {{ tid, ox: x - (r.left - sb.left), oy: y - (r.top - sb.top) }};
      if (tid !== null) overlayTouchIds.add(tid);
      triggerHaptic(5);
    }};
    const moveGrip = (x, y) => {{
      if (!capGripState) return;
      const sb = tvStage.getBoundingClientRect();
      const cw = tvMouseCapsule.offsetWidth || 170;
      const ch = tvMouseCapsule.offsetHeight || 44;
      const px = x - capGripState.ox, py = y - capGripState.oy;
      const {{ x: nx, y: ny }} = touchLab
        ? clampCapsule(px, py, cw, ch, sb.width, sb.height)
        : {{ x: Math.max(6, Math.min(sb.width - cw - 6, px)),
            y: Math.max(52, Math.min(sb.height - ch - 6, py)) }};
      tvMouseCapsule.style.left = nx.toFixed(0) + 'px';
      tvMouseCapsule.style.top = ny.toFixed(0) + 'px';
      tvMouseCapsule.style.bottom = 'auto';
      tvMouseCapsule.style.transform = 'none';
      capGripState.nx = nx; capGripState.ny = ny;
    }};
    const endGrip = () => {{
      if (!capGripState) return;
      if (capGripState.tid !== null) overlayTouchIds.delete(capGripState.tid);
      if (typeof capGripState.nx === 'number') {{
        try {{ localStorage.setItem('ch_tv_cap_pos', JSON.stringify({{ x: Math.round(capGripState.nx), y: Math.round(capGripState.ny) }})); }} catch (_) {{}}
      }}
      capGripState = null;
    }};
    if (touchLab) extraTouchStops.add(() => {{ capGripState = null; }});
    $('tvCapGrip').addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) startGrip(t.clientX, t.clientY, t.identifier);
    }}, {{ passive: false }});
    $('tvCapGrip').addEventListener('touchmove', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      if (!capGripState) return;
      for (let i = 0; i < ev.touches.length; i++) {{
        if (ev.touches[i].identifier === capGripState.tid) {{ moveGrip(ev.touches[i].clientX, ev.touches[i].clientY); break; }}
      }}
    }}, {{ passive: false }});
    const finishGripTouch = (ev) => {{
      if (ev.cancelable) ev.preventDefault();
      ev.stopPropagation();
      if (!capGripState) return;
      const finger = Array.from(ev.changedTouches).find(t => t.identifier === capGripState.tid);
      if (touchLab && !finger && (ev.type !== 'touchcancel' || ev.touches.length)) return;
      if (touchLab && finger && ev.type === 'touchend' && typeof capGripState.nx === 'number') {{
        moveGrip(finger.clientX, finger.clientY);
      }}
      endGrip();
    }};
    $('tvCapGrip').addEventListener('touchend', finishGripTouch, {{ passive: false }});
    $('tvCapGrip').addEventListener('touchcancel', finishGripTouch, {{ passive: false }});
    $('tvCapGrip').addEventListener('pointerdown', (ev) => {{
      if (ev.pointerType === 'touch') return;
      ev.preventDefault(); ev.stopPropagation();
      startGrip(ev.clientX, ev.clientY, null);
      const onMove = (e) => moveGrip(e.clientX, e.clientY);
      const onUp = () => {{ window.removeEventListener('pointermove', onMove); window.removeEventListener('pointerup', onUp); endGrip(); }};
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
    }});
  }}

  if ($('btnCapFold')) {{
    $('btnCapFold').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      capsuleFolded = !capsuleFolded;
      localStorage.setItem('ch_tv_cap_fold', capsuleFolded ? '1' : '0');
      triggerHaptic(6);
      syncToolbarLabels();
    }});
  }}

  // Split-Hand Left Button (L): Press = instant mouse_down left (hold + drag with other thumb!), quick tap = click/double-click!
  if ($('btnCapLeft')) {{
    let capLTid = null, capLDownTs = 0, capLLastTap = 0;
    const pressCapL = (tid) => {{
      if (capLTid !== null || (touchLab && !beginButtonMove('left'))) return;
      capLTid = tid;
      if (tid !== null) overlayTouchIds.add(tid);
      capLDownTs = Date.now();
      scrollVelV = 0; scrollVelH = 0;
      $('btnCapLeft').classList.add('held-l');
      tvCursor.classList.add('dragging');
      pulseCursorTap(9);
      const cPt = desktopToStageFast(cursorX, cursorY);
      showRipple(cPt.x, cPt.y, false);
      sendInputFast({{ op: 'mouse_down', x: cursorX, y: cursorY, button: 'left' }});
    }};
    const releaseCapL = (deliver = true) => {{
      if (capLTid === null) return;
      if (typeof capLTid === 'number') overlayTouchIds.delete(capLTid);
      capLTid = null;
      $('btnCapLeft').classList.remove('held-l');
      heldTouchButtons.delete('left');
      tvCursor.classList.remove('dragging');
      if (!deliver) return;
      sendInputFast({{ op: 'mouse_up', x: cursorX, y: cursorY, button: 'left' }});
      const now = Date.now();
      if ((now - capLDownTs) < 240) {{
        capLLastTap = now;
      }}
      setTimeout(pollSmartContext, 360);
    }};
    if (touchLab) extraTouchStops.add(releaseCapL);
    $('btnCapLeft').addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) pressCapL(t.identifier);
    }}, {{ passive: false }});
    const finishCapL = ev => finishTouchButton(capLTid, ev, releaseCapL);
    $('btnCapLeft').addEventListener('touchend', finishCapL, {{ passive: false }});
    $('btnCapLeft').addEventListener('touchcancel', finishCapL, {{ passive: false }});
    $('btnCapLeft').addEventListener('mousedown', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      pressCapL('mouse');
      if (touchLab && capLTid !== 'mouse') return;
      const up = () => {{ window.removeEventListener('mouseup', up); releaseCapL(); }};
      window.addEventListener('mouseup', up);
    }});
  }}

  // Split-Hand Right Button (R): Instant 0ms RMB on tap, OR hold + drag right button for AutoCAD / 3D!
  if ($('btnCapRight')) {{
    let capRTid = null;
    const pressCapR = (tid) => {{
      if (capRTid !== null || (touchLab && !beginButtonMove('right'))) return;
      capRTid = tid;
      if (tid !== null) overlayTouchIds.add(tid);
      scrollVelV = 0; scrollVelH = 0;
      $('btnCapRight').classList.add('held-r');
      pulseCursorTap(12);
      const cPt = desktopToStageFast(cursorX, cursorY);
      showRipple(cPt.x, cPt.y, true);
      sendInputFast({{ op: 'mouse_down', x: cursorX, y: cursorY, button: 'right' }});
    }};
    const releaseCapR = (deliver = true) => {{
      if (capRTid === null) return;
      if (typeof capRTid === 'number') overlayTouchIds.delete(capRTid);
      capRTid = null;
      $('btnCapRight').classList.remove('held-r');
      heldTouchButtons.delete('right');
      if (!deliver) return;
      sendInputFast({{ op: 'mouse_up', x: cursorX, y: cursorY, button: 'right' }});
    }};
    if (touchLab) extraTouchStops.add(releaseCapR);
    $('btnCapRight').addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) pressCapR(t.identifier);
    }}, {{ passive: false }});
    const finishCapR = ev => finishTouchButton(capRTid, ev, releaseCapR);
    $('btnCapRight').addEventListener('touchend', finishCapR, {{ passive: false }});
    $('btnCapRight').addEventListener('touchcancel', finishCapR, {{ passive: false }});
    $('btnCapRight').addEventListener('mousedown', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      pressCapR('mouse');
      if (touchLab && capRTid !== 'mouse') return;
      const up = () => {{ window.removeEventListener('mouseup', up); releaseCapR(); }};
      window.addEventListener('mouseup', up);
    }});
  }}

  // Unified TeamViewer Pick/Hold Drag Lock (synced between Capsule ✊ and Thumb Dock Drag)
  function setDragLock(on, sendRemote = true) {{
    const next = Boolean(on);
    if (next === dragLocked) return;
    if (touchLab && next && (!canSendTouchPointer() || heldTouchButtons.size ||
        tDirectDragging || tDoubleHoldDragging)) return;
    dragLocked = next;
    if (dragLocked && touchScrollMode) touchScrollMode = false;
    if ($('btnDockDrag')) $('btnDockDrag').classList.toggle('held', dragLocked);
    if ($('btnCapHold')) $('btnCapHold').classList.toggle('held-drag', dragLocked);
    tvCursor.classList.toggle('dragging', dragLocked);
    pulseCursorTap(10);
    if (sendRemote) {{
      sendInputFast({{ op: dragLocked ? 'mouse_down' : 'mouse_up', x: cursorX, y: cursorY, button: 'left' }});
    }}
    showImeBadge(dragLocked ? '✊ Đang giữ chuột trái — rê để kéo/bôi chữ, chạm lại để nhả' : '🖐 Đã nhả chuột trái', 1400);
    syncToolbarLabels();
  }}

  if ($('btnCapHold')) {{
    $('btnCapHold').addEventListener('click', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      setDragLock(!dragLocked, true);
    }});
  }}

  if ($('btnCapScrollMode')) {{
    $('btnCapScrollMode').addEventListener('click', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      if (touchLab) stopTouchSession();
      touchScrollMode = !touchScrollMode;
      if (touchScrollMode && dragLocked) setDragLock(false, true);
      triggerHaptic(8);
      rememberFingerScroll();
      const direct = touchControlPage && $('liveInputMode').value === 'touch';
      const enabled = direct ? 'Chạm để chọn, vuốt để cuộn. Tắt Cuộn để kéo thả.'
                             : 'Vuốt một ngón để cuộn. Nhấn Cuộn lần nữa để tắt.';
      showImeBadge(touchScrollMode ? enabled : direct ? 'Chạm để chọn, giữ và kéo để di chuyển.'
                                                    : 'Đã tắt cuộn một ngón', 1800);
      syncToolbarLabels();
    }});
  }}

  if ($('btnCapKey')) {{
    $('btnCapKey').addEventListener('click', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      if (isKeyDrawerOpen()) closeMobileKeyboard();
      else openMobileKeyboard();
    }});
  }}

  // TeamViewer Scroll Step / Hold-to-Glide Buttons (▲ / ▼)
  function bindCapScrollButton(btnId, dirSign) {{
    const btn = $(btnId);
    if (!btn) return;
    let holdTid = null, repIv = null, activeTid = null;
    const stopHold = () => {{
      if (holdTid) {{ clearTimeout(holdTid); holdTid = null; }}
      if (repIv) {{ clearInterval(repIv); repIv = null; }}
      if (typeof activeTid === 'number') overlayTouchIds.delete(activeTid);
      activeTid = null;
      btn.classList.remove('held-scroll');
    }};
    if (touchLab) extraTouchStops.add(stopHold);
    const startHold = (tid) => {{
      if (activeTid !== null || (touchLab && (viewOnlyMode || !liveRunning || document.hidden))) return;
      if (touchLab) {{
        cancelContextTap();
        stopTouchMotion();
      }}
      activeTid = tid;
      if (typeof tid === 'number') overlayTouchIds.add(tid);
      scrollVelV = 0; scrollVelH = 0;
      btn.classList.add('held-scroll');
      triggerHaptic(5);
      // Instant crisp 1-notch step on press
      sendInputFast({{ op: 'scroll', delta: dirSign * 120, hdelta: 0, use_current: true }});
      // Holding >200ms switches into silky 60FPS-feel smooth glide!
      holdTid = setTimeout(() => {{
        repIv = setInterval(() => {{
          if (touchLab && axisSocket === liveWs && axisSocket && axisOption.value !== 'legacy')
            queueFingerScroll(dirSign * 12, 0, null);
          else queueSmoothScroll(dirSign * 44, 0, null);
        }}, 36);
      }}, 200);
    }};
    btn.addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) startHold(t.identifier);
    }}, {{ passive: false }});
    btn.addEventListener('touchend', (ev) => {{ ev.preventDefault(); ev.stopPropagation(); stopHold(); }}, {{ passive: false }});
    btn.addEventListener('touchcancel', () => stopHold());
    btn.addEventListener('pointerdown', (ev) => {{
      if (ev.pointerType === 'touch') return;
      ev.preventDefault(); ev.stopPropagation();
      startHold('mouse');
      const up = () => {{ window.removeEventListener('pointerup', up); window.removeEventListener('pointercancel', up); stopHold(); }};
      window.addEventListener('pointerup', up);
      window.addEventListener('pointercancel', up);
    }});
  }}
  bindCapScrollButton('btnCapScrUp', 1);
  bindCapScrollButton('btnCapScrDn', -1);

  if ($('btnFloatCapsule')) {{
    $('btnFloatCapsule').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      const mobileUi = isTouchDevice || lastInputWasTouch || window.innerWidth <= 540;
      const cur = (capsulePref === null) ? mobileUi : capsuleEnabled;
      capsuleEnabled = !cur;
      capsulePref = capsuleEnabled ? '1' : '0';
      if (capsuleEnabled) capsuleFolded = false;
      localStorage.setItem('ch_tv_capsule', capsulePref);
      localStorage.setItem('ch_tv_cap_fold', capsuleFolded ? '1' : '0');
      syncToolbarLabels();
      blurAndRearmKb(ev.currentTarget);
    }});
  }}

  // Wheel drags use the inverse of a finger swipe. Only a completed tap clicks.
  if (tvCapWheel) {{
    let wState = null;
    const startWheel = (x, y, tid, stamp = performance.now()) => {{
      if (wState || (touchLab && !canSendTouchPointer())) return;
      const braking = touchLab && (Math.abs(scrollVelV) > .18 || Math.abs(scrollVelH) > .18);
      if (touchLab) {{
        cancelContextTap();
        stopTouchMotion();
      }}
      scrollVelV = 0; scrollVelH = 0;
      if (tid !== null) overlayTouchIds.add(tid);
      tvCapWheel.classList.add('active');
      wState = {{ tid, sx: x, sy: y, px: x, py: y, vx: 0, vy: 0, moved: false, notchAcc: 0, ts: Date.now(), lastTs: performance.now() }};
      if (touchLab) {{
        wState.motion = newGesture(x, y, stamp);
        wState.peer = currentPeer;
        wState.generation = wsSessionGen;
        wState.braking = braking;
      }}
    }};
    const moveWheel = (x, y, stamp = performance.now()) => {{
      if (!wState) return;
      if (touchLab && !wState.moved && Math.hypot(x - wState.sx, y - wState.sy) < 4) return;
      if (touchLab) wState.moved = true;
      const dy = y - wState.py;
      const dx = x - wState.px;
      wState.px = x;
      wState.py = y;
      if (touchLab) {{
        applyScrollMotion(wState.motion, x, y, stamp, null, -1);
      }} else {{
        const nowMs = performance.now();
        const vNorm = 16.67 / Math.max(4, Math.min(36, nowMs - (wState.lastTs || nowMs - 16.67)));
        wState.lastTs = nowMs;
        if (Math.hypot(x - wState.sx, y - wState.sy) >= 5) wState.moved = true;
        wState.vy = (dy * vNorm) * 0.68 + wState.vy * 0.32;
        wState.vx = (dx * vNorm) * 0.68 + wState.vx * 0.32;
        const sg = _scrollGain();
        queueSmoothScroll(-dy * sg, dx * (sg * 0.85), null);
      }}
      wheelVisualPos = (wheelVisualPos + dy * 1.4) % 240;
      if (tvCapWheelGrooves) tvCapWheelGrooves.style.backgroundPosition = '0 ' + wheelVisualPos.toFixed(1) + 'px';
      wState.notchAcc += Math.abs(dy) + Math.abs(dx) * 0.6;
      if (wState.notchAcc >= 22) {{
        wState.notchAcc = 0;
        triggerHaptic(4);
      }}
    }};
    const endWheel = (cancelled = false, stamp = performance.now()) => {{
      if (!wState) return;
      if (wState.tid !== null) overlayTouchIds.delete(wState.tid);
      tvCapWheel.classList.remove('active');
      if (cancelled) {{
        if (touchLab) stopTouchMotion();
      }} else if (!wState.moved && !wState.braking && (Date.now() - wState.ts) < 250) {{
        const cPt = desktopToStageFast(cursorX, cursorY);
        pulseCursorTap(12);
        showRipple(cPt.x, cPt.y, 'middle');
        sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'middle' }});
      }} else if (touchLab) {{
        if (wState.moved) startTouchFling(wState.motion, stamp, null, -1);
      }} else if (Math.abs(wState.vy) > 0.9 || Math.abs(wState.vx) > 0.9) {{
        scrollVelV = Math.max(-52, Math.min(52, -wState.vy * 1.05));
        scrollVelH = Math.max(-36, Math.min(36, -wState.vx * 0.85));
        scheduleRaf();
      }}
      wState = null;
    }};
    if (touchLab) extraTouchStops.add(() => endWheel(true));
    tvCapWheel.addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) startWheel(t.clientX, t.clientY, t.identifier, touchTime(ev));
    }}, {{ passive: false }});
    tvCapWheel.addEventListener('touchmove', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      if (!wState) return;
      for (let i = 0; i < ev.touches.length; i++) {{
        const t = ev.touches[i];
        if (t.identifier === wState.tid) {{
          moveWheel(t.clientX, t.clientY, touchTime(ev));
          break;
        }}
      }}
    }}, {{ passive: false }});
    tvCapWheel.addEventListener('touchend', (ev) => {{
      ev.preventDefault();
      ev.stopPropagation();
      finishScrollControl(wState, ev, endWheel);
    }}, {{ passive: false }});
    tvCapWheel.addEventListener('touchcancel', (ev) => {{
      ev.stopPropagation();
      endWheel(true);
    }});
    tvCapWheel.addEventListener('pointerdown', (ev) => {{
      if (ev.pointerType === 'touch') return;
      ev.preventDefault(); ev.stopPropagation();
      startWheel(ev.clientX, ev.clientY, null);
      const onMove = (e) => moveWheel(e.clientX, e.clientY);
      const onUp = (e) => {{
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onUp);
        window.removeEventListener('pointercancel', onUp);
        endWheel(e.type === 'pointercancel');
      }};
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
      window.addEventListener('pointercancel', onUp);
    }});
  }}

  // --- v37 1-Handed Right-Edge Inertial Scroll Rail (works at ANY zoom 1x-5x!) ---
  if (tvEdgeScrollRail) {{
    let railState = null;
    let railAutoTimer = null;
    const stopRailAuto = () => {{ if (railAutoTimer) {{ clearInterval(railAutoTimer); railAutoTimer = null; }} }};
    const updateRailThumb = (clientY) => {{
      const r = tvEdgeScrollRail.getBoundingClientRect();
      const frac = Math.max(0.04, Math.min(0.96, (clientY - r.top) / Math.max(40, r.height)));
      if (tvEdgeScrollThumb) tvEdgeScrollThumb.style.top = (frac * 100).toFixed(1) + '%';
      return frac;
    }};
    const startRail = (y, tid, stamp) => {{
      if (railState || (touchLab && !canSendTouchPointer())) return;
      if (touchLab) {{
        cancelContextTap();
        stopTouchMotion();
      }}
      scrollVelV = 0; scrollVelH = 0;
      if (tid !== null) overlayTouchIds.add(tid);
      tvEdgeScrollRail.classList.add('active');
      const frac = updateRailThumb(y);
      railState = {{ tid, py: y, vy: 0, notchAcc: 0, frac, lastTs: performance.now() }};
      if (touchLab) {{
        railState.motion = newGesture(0, y, stamp);
        railState.peer = currentPeer;
        railState.generation = wsSessionGen;
      }}
      triggerHaptic(5);
      stopRailAuto();
      railAutoTimer = setInterval(() => {{
        if (!railState) {{ stopRailAuto(); return; }}
        if (railState.frac < 0.14) queueFingerScroll(22, 0, null);
        else if (railState.frac > 0.86) queueFingerScroll(-22, 0, null);
      }}, 30);
    }};
    const moveRail = (y, stamp) => {{
      if (!railState) return;
      const dy = y - railState.py;
      railState.py = y;
      if (touchLab) {{
        applyScrollMotion(railState.motion, 0, y, stamp, null, -1);
      }} else {{
        const nowMs = performance.now();
        const vNorm = 16.67 / Math.max(4, Math.min(36, nowMs - (railState.lastTs || nowMs - 16.67)));
        railState.lastTs = nowMs;
        railState.vy = (dy * vNorm) * 0.68 + railState.vy * 0.32;
        queueSmoothScroll(-dy * _scrollGain(), 0, null);
      }}
      railState.frac = updateRailThumb(y);
      railState.notchAcc += Math.abs(dy);
      if (railState.notchAcc >= 24) {{
        railState.notchAcc = 0;
        triggerHaptic(4);
      }}
    }};
    const endRail = (cancelled = false, stamp = performance.now()) => {{
      stopRailAuto();
      if (!railState) return;
      if (railState.tid !== null) overlayTouchIds.delete(railState.tid);
      tvEdgeScrollRail.classList.remove('active');
      if (cancelled) {{
        if (touchLab) stopTouchMotion();
      }} else if (touchLab) {{
        startTouchFling(railState.motion, stamp, null, -1);
      }} else if (Math.abs(railState.vy) > 0.95) {{
        scrollVelV = Math.max(-52, Math.min(52, -railState.vy * 1.05));
        scheduleRaf();
      }}
      railState = null;
    }};
    if (touchLab) extraTouchStops.add(() => endRail(true));
    tvEdgeScrollRail.addEventListener('touchstart', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      const t = ev.changedTouches[0];
      if (t) startRail(t.clientY, t.identifier, touchTime(ev));
    }}, {{ passive: false }});
    tvEdgeScrollRail.addEventListener('touchmove', (ev) => {{
      ev.preventDefault(); ev.stopPropagation();
      if (!railState) return;
      for (let i = 0; i < ev.touches.length; i++) {{
        if (ev.touches[i].identifier === railState.tid) {{
          moveRail(ev.touches[i].clientY, touchTime(ev));
          break;
        }}
      }}
    }}, {{ passive: false }});
    tvEdgeScrollRail.addEventListener('touchend', (ev) => {{
      ev.preventDefault();
      ev.stopPropagation();
      finishScrollControl(railState, ev, endRail, true);
    }}, {{ passive: false }});
    tvEdgeScrollRail.addEventListener('touchcancel', (ev) => {{
      ev.stopPropagation();
      endRail(true);
    }});
  }}

  // --- v37 iPhone 15 Plus Gyroscope Sensor (Micro-Aim inside 3x Loupe + Hands-Free Tilt-to-Scroll) ---
  function onDeviceOrientation(ev) {{
    if (gyroMode === 'off' || !liveRunning) return;
    const beta = typeof ev.beta === 'number' ? ev.beta : null;
    const gamma = typeof ev.gamma === 'number' ? ev.gamma : null;
    if (beta === null || gamma === null) return;

    // 1) Gyro Micro-Aim when holding 3x HD Touch Loupe -> sniper-accurate sub-pixel aiming on tiny 8px buttons!
    if (tStart && tStart.loupeActive) {{
      if (!gyroAimBase) {{
        gyroAimBase = {{ beta, gamma, cx: cursorX, cy: cursorY }};
        return;
      }}
      const dG = Math.max(-15, Math.min(15, gamma - gyroAimBase.gamma));
      const dB = Math.max(-15, Math.min(15, beta - gyroAimBase.beta));
      if (Math.abs(dG) > 0.35 || Math.abs(dB) > 0.35) {{
        const nx = Math.max(liveRect.left, Math.min(liveRect.left + liveRect.width - 1, Math.round(gyroAimBase.cx + dG * 3.2)));
        const ny = Math.max(liveRect.top, Math.min(liveRect.top + liveRect.height - 1, Math.round(gyroAimBase.cy + dB * 3.2)));
        cursorX = nx; cursorY = ny; cursorDirty = true; scheduleRaf();
        updateMagneticSnap(nx, ny);
        showTouchLoupe((tStart.curX || tStart.x) - mStageLeft, (tStart.curY || tStart.y) - mStageTop, nx, ny);
      }}
      return;
    }}

    // 2) Hands-free Tilt-to-Scroll (pitch forward > +7° scrolls down, tilt back < -7° scrolls up!)
    if (gyroMode === 'scroll') {{
      if (gyroScrollBaseBeta === null) gyroScrollBaseBeta = beta;
      const diff = beta - gyroScrollBaseBeta;
      gyroCurTilt = Math.round(diff);
      const absD = Math.abs(diff);
      if (tvGyroBadge) {{
        tvGyroBadge.textContent = '🧭 Cuộn nghiêng · ' + (gyroCurTilt >= 0 ? '+' : '') + gyroCurTilt + '° (Chạm = 0°)';
        tvGyroBadge.classList.toggle('tilting', absD > 7);
      }}
      const now = performance.now();
      if (absD > 7 && (now - gyroLastScrollTs) >= 34 && !tDirectDragging && !tDoubleHoldDragging) {{
        gyroLastScrollTs = now;
        const speed = Math.min(20, (absD - 7) * 0.95);
        const dir = diff > 0 ? -1 : 1; // forward tilt = scroll down
        queueScroll(dir * speed * 14, 0, null);
      }}
    }} else if (tvGyroBadge) {{
      tvGyroBadge.textContent = '🎯 Gyro Ngắm Loupe · BẬT';
      tvGyroBadge.classList.remove('tilting');
    }}
  }}

  async function setGyroMode(nextMode) {{
    if (nextMode !== 'off') {{
      if (typeof DeviceOrientationEvent !== 'undefined' && typeof DeviceOrientationEvent.requestPermission === 'function') {{
        try {{
          const perm = await DeviceOrientationEvent.requestPermission();
          if (perm !== 'granted') {{
            showImeBadge('⚠️ Hãy cho phép quyền Cảm biến chuyển động trong Safari', 2600);
            gyroMode = 'off';
            syncToolbarLabels();
            return;
          }}
        }} catch (_) {{
          showImeBadge('⚠️ Không xin được quyền Gyro trên thiết bị này', 2400);
          gyroMode = 'off';
          syncToolbarLabels();
          return;
        }}
      }}
      if (gyroMode === 'off') window.addEventListener('deviceorientation', onDeviceOrientation);
      gyroScrollBaseBeta = null;
      gyroAimBase = null;
    }} else {{
      window.removeEventListener('deviceorientation', onDeviceOrientation);
      gyroScrollBaseBeta = null;
      gyroAimBase = null;
    }}
    gyroMode = nextMode;
    syncToolbarLabels();
    if (gyroMode === 'aim') showImeBadge('🎯 Gyro Ngắm Loupe BẬT — giữ ngón ngắm rồi nghiêng cổ tay chỉnh từng pixel', 2800);
    else if (gyroMode === 'scroll') showImeBadge('🧭 Cuộn nghiêng BẬT — chúi nhẹ iPhone để cuộn rảnh tay (chạm badge để đặt 0°)', 2800);
  }}

  if ($('btnPopCapsule')) {{
    $('btnPopCapsule').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      const cur = (capsulePref === null) ? (isTouchDevice || window.innerWidth <= 540) : capsuleEnabled;
      capsuleEnabled = !cur;
      capsulePref = capsuleEnabled ? '1' : '0';
      localStorage.setItem('ch_tv_capsule', capsulePref);
      syncToolbarLabels();
    }});
  }}
  if ($('btnPopEdgeRail')) {{
    $('btnPopEdgeRail').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      edgeRailEnabled = !edgeRailEnabled;
      localStorage.setItem('ch_tv_edge_rail', edgeRailEnabled ? '1' : '0');
      syncToolbarLabels();
      if (touchLab) {{
        refreshStageMetrics();
        keepControlsOnScreen();
      }}
    }});
  }}
  if ($('btnPopHaptic')) {{
    $('btnPopHaptic').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      hapticEnabled = !hapticEnabled;
      localStorage.setItem('ch_tv_haptic', hapticEnabled ? '1' : '0');
      if (hapticEnabled) triggerHaptic(10);
      syncToolbarLabels();
    }});
  }}
  if ($('btnPopGyro')) {{
    $('btnPopGyro').addEventListener('click', (ev) => {{
      ev.stopPropagation();
      const next = gyroMode === 'off' ? 'aim' : (gyroMode === 'aim' ? 'scroll' : 'off');
      setGyroMode(next);
    }});
  }}
  if (tvGyroBadge) {{
    tvGyroBadge.addEventListener('click', (ev) => {{
      ev.stopPropagation();
      if (gyroMode === 'scroll') {{
        gyroScrollBaseBeta = null;
        triggerHaptic(8);
        showImeBadge('🧭 Đã đặt lại góc nghiêng chuẩn 0°', 1400);
      }} else {{
        setGyroMode('off');
      }}
    }});
  }}
  $('btnPopResetZoom').addEventListener('click', () => resetZoom(true));

  // Thumb Dock buttons (L / R / Drag Lock / 1:1 Fit)
  $('btnDockLeft').addEventListener('click', () => {{
    const cPt = desktopToStageFast(cursorX, cursorY);
    showRipple(cPt.x, cPt.y, false);
    sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'left' }});
  }});
  $('btnDockRight').addEventListener('click', () => {{
    const cPt = desktopToStageFast(cursorX, cursorY);
    showRipple(cPt.x, cPt.y, true);
    sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'right' }});
  }});
  $('btnDockDrag').addEventListener('click', () => {{
    setDragLock(!dragLocked, true);
  }});
  $('btnDockCam').addEventListener('click', () => openPhotoTray());
  $('btnKbMore').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnKbMore').addEventListener('click', () => {{
    const ex = $('tvKbExtra');
    const nowHidden = ex.classList.toggle('hidden');
    $('btnKbMore').classList.toggle('on', !nowHidden);
    syncKeyboardViewport();
    try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}}
  }});
  $('btnDockFit').addEventListener('click', () => resetZoom(true));

  $('btnTvRClick').addEventListener('click', () => sendInputFast({{ op: 'click', x: cursorX, y: cursorY, button: 'right' }}));
  $('btnTvDblClick').addEventListener('click', () => sendInputFast({{ op: 'click', x: cursorX, y: cursorY, double: true, button: 'left' }}));
  $('btnTvScrollUp').addEventListener('click', () => sendInputFast({{ op: 'scroll', delta: 360, use_current: true }}));
  $('btnTvScrollDn').addEventListener('click', () => sendInputFast({{ op: 'scroll', delta: -360, use_current: true }}));
  $('btnTvSendTxt').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnTvSendTxt').addEventListener('click', async () => {{
    if (!mobileKeyboardReady() || kbComposing || kbLiveMode) return;
    const txt = tvKeyInp.value.replace(/\\u200B/g, '').normalize('NFC');
    if (!txt) return;
    const r = await sendInputFast({{ op: 'type_text', text: txt, press_enter: false }});
    if (r.ok) {{ tvKeyInp.value = ''; kbPrevRaw = ''; }}
  }});
  $('btnTvSendEnter').addEventListener('mousedown', (ev) => ev.preventDefault());
  $('btnTvSendEnter').addEventListener('click', async () => {{
    if (!mobileKeyboardReady() || kbComposing) return;
    if (kbLiveMode) {{
      flushMobileLiveDiff();
      await sendInputFast({{ op: 'hotkey', keys: ['enter'] }});
      resetMobileLiveBuffer();
      try {{ tvKeyInp.focus({{ preventScroll: true }}); }} catch (_) {{}}
      return;
    }}
    const txt = tvKeyInp.value.replace(/\\u200B/g, '').normalize('NFC');
    if (txt) {{
      const r = await sendInputFast({{ op: 'type_text', text: txt, press_enter: true }});
      if (r.ok) {{ tvKeyInp.value = ''; kbPrevRaw = ''; }}
    }} else {{
      await sendInputFast({{ op: 'hotkey', keys: ['enter'] }});
    }}
  }});
  watchTouchViewport();
  window.addEventListener('resize', () => {{ if (activeTab === 'live') {{ refreshStageMetrics(); redrawLastGlFrame(); syncKeyboardViewport(); }} }});
  window.addEventListener('scroll', () => {{ if (activeTab === 'live') syncStageBoxFast(); }}, {{ passive: true }});
  syncToolbarLabels();

  // --- Status Polling + Live 3-Node Fleet Command Strip ---
  function syncPowerContextLabels() {{
    const tgt = currentRdpTarget();
    if ($('rdpAddr')) $('rdpAddr').textContent = tgt;
    if ($('rdpDesc')) $('rdpDesc').textContent = tgt;
    if ($('heroTitle')) $('heroTitle').textContent = 'Điều khiển ' + currentPeer + ' trực tiếp';
  }}

  function renderFleetStrip() {{
    const grid = $('fleetGrid');
    if (!grid) return;
    grid.innerHTML = '';
    (CFG.peers || [currentPeer]).forEach((pn) => {{
      const st = fleetStatusMap[pn] || {{ state: 'checking', meta: 'Đang kiểm tra...' }};
      const card = document.createElement('div');
      card.className = 'fleet-card' + (pn === currentPeer ? ' active' : '');
      card.setAttribute('data-fleet-peer', pn);
      const info = document.createElement('div');
      info.className = 'fleet-info';
      const d = document.createElement('span');
      d.className = 'dot ' + (st.state === 'online' ? 'online' : (st.state === 'lock' ? 'waking' : 'offline'));
      d.style.cssText = 'width:9px;height:9px;';
      const tx = document.createElement('div');
      tx.style.cssText = 'min-width:0;';
      const nm = document.createElement('div');
      nm.className = 'fleet-name';
      nm.textContent = pn;
      const mt = document.createElement('div');
      mt.className = 'fleet-meta';
      mt.textContent = st.meta;
      tx.append(nm, mt);
      info.append(d, tx);
      const acts = document.createElement('div');
      acts.className = 'fleet-acts';
      const bLive = document.createElement('button');
      bLive.type = 'button';
      bLive.className = 'mini-btn on';
      bLive.textContent = '📺 Live';
      bLive.addEventListener('click', (ev) => {{
        ev.stopPropagation();
        if (pn !== currentPeer) {{ sel.value = pn; sel.dispatchEvent(new Event('change')); }}
        switchTab('live');
      }});
      const bFile = document.createElement('button');
      bFile.type = 'button';
      bFile.className = 'mini-btn';
      bFile.textContent = '📁';
      bFile.title = 'Mở trình chuyển file cho ' + pn;
      bFile.addEventListener('click', (ev) => {{
        ev.stopPropagation();
        if (pn !== currentPeer) {{ sel.value = pn; sel.dispatchEvent(new Event('change')); }}
        if (typeof beamState !== 'undefined' && beamState.inited && beamState.B.peer === pn) {{
          beamState.uploadSide = 'B';
          beamState.userPickedTarget = true;
        }} else {{
          if ($('beamPeerA')) $('beamPeerA').value = pn;
          if (typeof beamState !== 'undefined') {{
            beamState.uploadSide = 'A';
            beamState.userPickedTarget = true;
          }}
        }}
        switchTab('drop');
      }});
      acts.append(bLive, bFile);
      card.append(info, acts);
      card.addEventListener('click', () => {{
        if (pn !== currentPeer) {{ sel.value = pn; sel.dispatchEvent(new Event('change')); }}
      }});
      grid.appendChild(card);
    }});
  }}

  function pickBestOnlinePeer(excludePeer = '') {{
    const peers = CFG.peers || [];
    const online = peers.filter((pn) => {{
      if (pn === excludePeer) return false;
      const st = fleetStatusMap[pn];
      return Boolean(st && (st.state === 'online' || st.state === 'lock'));
    }});
    if (!online.length) return '';
    const pref = ['win-desktop', 'svhome'];
    for (const target of pref) {{
      const hit = online.find((pn) => pn.toLowerCase() === target);
      if (hit) return hit;
    }}
    return online[0];
  }}

  function maybeAutoSwitchOnlinePeer(allowToast = true) {{
    if (pausedByUser || userPickedPeer || autoSwitchedOfflinePeer) return false;
    const curSt = fleetStatusMap[currentPeer];
    if (!curSt || curSt.state !== 'offline') return false;
    const best = pickBestOnlinePeer(currentPeer);
    if (!best || best === currentPeer) return false;
    const prevPeer = currentPeer;
    autoSwitchedOfflinePeer = true;
    _autoPeerSwitch = true;
    try {{
      sel.value = best;
      sel.dispatchEvent(new Event('change'));
    }} finally {{
      _autoPeerSwitch = false;
    }}
    if (allowToast) setToast('⚡ ' + prevPeer + ' đang ngủ → tự chuyển sang ' + best + ' (Online)', 'ok');
    return true;
  }}

  async function refreshFleetStatuses() {{
    const peers = CFG.peers || [currentPeer];
    await Promise.allSettled(
      peers.map(async (pn) => {{
        try {{
          const res = await postJson('/v1/topology/remote-power', {{ target_peer: pn, action: 'status' }}, 3200);
          if (res && res.data && res.data.ok) {{
            const d = res.data;
            const b = d.body || d;
            const stg = b.stage || d.stage || 'chimera_ready';
            if (stg === 'os_lockscreen_rdp_ready') {{
              fleetStatusMap[pn] = {{ state: 'lock', meta: 'Lock Screen · RDP sẵn sàng' }};
            }} else if (b.prelogin_bridge || stg === 'chimera_prelogin_ready') {{
              const rtt = d.hop_rtt_ms != null ? Math.round(d.hop_rtt_ms) + 'ms' : 'Bridge';
              fleetStatusMap[pn] = {{ state: 'online', meta: 'Màn đăng nhập · Live sẵn sàng (' + rtt + ')' }};
            }} else {{
              const rtt = d.hop_rtt_ms != null ? Math.round(d.hop_rtt_ms) + 'ms' : 'Local';
              const via = d.via_hub ? (' · via ' + d.via_hub) : '';
              const idl = fmtIdle(b.user_idle_s);
              fleetStatusMap[pn] = {{ state: 'online', meta: 'Online · ' + rtt + via + (idl ? (' · idle ' + idl) : '') }};
            }}
          }} else {{
            fleetStatusMap[pn] = {{ state: 'offline', meta: 'Đang ngủ / Offline' }};
          }}
        }} catch (_) {{
          fleetStatusMap[pn] = {{ state: 'offline', meta: 'Đang ngủ / Offline' }};
        }}
        renderFleetStrip();
        syncPeerPills();
        if (typeof syncBeamLabels === 'function') syncBeamLabels();
        maybeAutoSwitchOnlinePeer(true);
      }})
    );
  }}

  async function refreshStatus(silent = true) {{
    const reqPeer = currentPeer;
    syncPowerContextLabels();
    try {{
      const [peerRes, hubRes] = await Promise.allSettled([
        postJson('/v1/topology/remote-power', {{ target_peer: reqPeer, action: 'status' }}, 3500),
        postJson('/v1/topology/remote-power', {{ action: 'status' }}, 3500),
      ]);
      if (hubRes.status === 'fulfilled' && hubRes.value.data && hubRes.value.data.ok) {{
        const px = hubRes.value.data.phantom_wake_proxy;
        $('tProxy').textContent = (px && px.running && px.stats)
          ? ('W:' + px.stats.cold_wake_hits + ' · F:' + px.stats.fast_path_hits)
          : 'Hub OK';
      }}
      if (reqPeer !== currentPeer) return;
      const dot = $('statusDot');
      if (peerRes.status === 'fulfilled' && peerRes.value.data && peerRes.value.data.ok) {{
        const d = peerRes.value.data;
        const b = d.body || d;
        const stage = b.stage || d.stage || 'chimera_ready';
        if (stage === 'os_lockscreen_rdp_ready') {{
          dot.className = 'dot waking';
          $('tState').textContent = 'LOCK SCREEN';
          $('tState').style.color = '#fbbf24';
          $('tSess').textContent = (b.ssh_ready ? 'SSH' : '-') + ' / ' + (b.rdp_ready ? 'RDP' : '-');
          $('statusText').textContent = 'OS đã dậy (Lock Screen) · bấm Mở RDP để đăng nhập';
          fleetStatusMap[reqPeer] = {{ state: 'lock', meta: 'Lock Screen · RDP sẵn sàng' }};
          if (!silent) setToast(reqPeer + ' đang ở màn Lock Screen — bấm Mở RDP!', 'busy');
        }} else if (b.prelogin_bridge || stage === 'chimera_prelogin_ready') {{
          const rtt = d.hop_rtt_ms != null ? Math.round(d.hop_rtt_ms) + 'ms' : 'Bridge';
          dot.className = 'dot online';
          $('tState').textContent = 'LOGIN LIVE';
          $('tState').style.color = '#22d3ee';
          $('tSess').textContent = 'SYSTEM / Live';
          $('statusText').textContent = 'Màn hình đăng nhập Windows · bấm Mở Live để nhập mật khẩu (' + rtt + ')';
          fleetStatusMap[reqPeer] = {{ state: 'online', meta: 'Màn đăng nhập · Live sẵn sàng (' + rtt + ')' }};
          if (!silent) setToast(reqPeer + ' sẵn sàng đăng nhập trực tiếp trên Chimera Live!', 'ok');
        }} else {{
          const sess = b.active_sessions || {{}};
          const rtt = d.hop_rtt_ms != null ? Math.round(d.hop_rtt_ms) + 'ms' : 'Local';
          const viaTxt = d.via_hub ? (' via ' + d.via_hub) : '';
          const idleTxt = fmtIdle(b.user_idle_s);
          dot.className = 'dot online';
          $('tState').textContent = 'ONLINE';
          $('tState').style.color = '#34d399';
          $('tSess').textContent = (sess['22'] || 0) + ' / ' + (sess['3389'] || 0);
          $('statusText').textContent = 'Online · ' + rtt + viaTxt + (idleTxt ? ' · idle ' + idleTxt : '');
          fleetStatusMap[reqPeer] = {{ state: 'online', meta: 'Online · ' + rtt + viaTxt + (idleTxt ? (' · idle ' + idleTxt) : '') }};
          autoSleepState = Boolean(b.elastic_auto_sleep);
          const asBtn = $('btnAutoSleep');
          asBtn.textContent = 'Auto-S3: ' + (autoSleepState ? 'BẬT' : 'TẮT');
          asBtn.classList.toggle('on', autoSleepState);
          if (b.awake) renderAwakeBadge(b.awake);
          if (!silent) setToast(reqPeer + ' đang online (' + rtt + viaTxt + ')', 'ok');
        }}
      }} else {{
        dot.className = 'dot offline';
        $('tState').textContent = 'OFFLINE';
        $('tState').style.color = '#f87171';
        $('tSess').textContent = '0 / 0';
        $('statusText').textContent = 'Đang ngủ / tắt · WoL sẵn sàng';
        fleetStatusMap[reqPeer] = {{ state: 'offline', meta: 'Đang ngủ / Offline' }};
        if (!silent) setToast(reqPeer + ' đang offline — bấm Bật máy để đánh thức', '');
        if (maybeAutoSwitchOnlinePeer(true)) return;
      }}
      renderFleetStrip();
      syncPeerPills();
      if (typeof syncBeamLabels === 'function') syncBeamLabels();
    }} catch (err) {{
      if (reqPeer !== currentPeer) return;
      $('statusDot').className = 'dot offline';
      $('statusText').textContent = 'Mất kết nối ' + (CFG.hubName || 'svhome') + ' (kiểm tra Tailscale)';
    }}
  }}

  // --- Tab 1: Power ---
  async function doWake() {{
    if (busy) return;
    busy = true;
    $('btnWake').disabled = true;
    $('statusDot').className = 'dot waking';
    const t0 = Date.now();
    const tick = setInterval(() => {{
      const s = ((Date.now() - t0) / 1000).toFixed(1);
      $('wakeLbl').textContent = 'Đang bật...';
      $('wakeDesc').textContent = 'Chờ phản hồi · ' + s + 's';
      setToast('Đang bắn WoL tới ' + currentPeer + ' (' + s + 's)...', 'busy');
    }}, 250);
    try {{
      const {{ data }} = await postJson('/v1/topology/hold-and-wake', {{ name: currentPeer, verify_timeout_s: 45 }}, 60000);
      clearInterval(tick);
      if (data && data.ok) {{
        const sec = ((Date.now() - t0) / 1000).toFixed(1);
        const stg = data.stage || (data.wake_result && data.wake_result.stage) || '';
        if (stg === 'os_lockscreen_rdp_ready') {{
          setToast(currentPeer + ' đã lên Lock Screen (' + sec + 's) — bấm Mở RDP để đăng nhập!', 'ok');
        }} else {{
          setToast(data.already_awake ? (currentPeer + ' đã bật sẵn!') : (currentPeer + ' đã dậy sau ' + sec + 's!'), 'ok');
        }}
        await refreshStatus(true);
      }} else {{
        const wr = (data && data.wake_result) || {{}};
        const pkts = (data && data.packets_transmitted) || wr.packets_transmitted || (wr.hub_relay && wr.hub_relay.packets_transmitted) || 0;
        const mac = (data && data.mac) || wr.mac || '';
        const errCode = (data && data.error) || wr.error || 'timeout';
        if (pkts > 0 && errCode === 'wol_timeout_peer_offline') {{
          setToast('Đã bắn ' + pkts + ' gói WoL' + (mac ? ' (' + mac + ')' : '') + ' nhưng ' + currentPeer + ' không dậy — kiểm tra BIOS/NIC WoL hoặc dây LAN svhome', 'err');
        }} else {{
          setToast('Không đánh thức được: ' + errCode, 'err');
        }}
        await refreshStatus(true);
      }}
    }} catch (err) {{
      clearInterval(tick);
      setToast('Lỗi đánh thức: ' + err.message, 'err');
    }} finally {{
      busy = false;
      $('btnWake').disabled = false;
      $('wakeLbl').textContent = 'Bật máy';
      $('wakeDesc').textContent = 'Bắn WoL · tự chờ dậy';
    }}
  }}

  function disarmSleep() {{
    sleepArmed = false;
    if (sleepArmTimer) {{ clearTimeout(sleepArmTimer); sleepArmTimer = null; }}
    $('btnSleep').classList.remove('arm');
    $('sleepLbl').textContent = 'Ngủ S3';
    $('sleepDesc').textContent = 'Chạm 2 lần để ngủ';
  }}

  async function doSleep() {{
    if (busy) return;
    if (!sleepArmed) {{
      sleepArmed = true;
      $('btnSleep').classList.add('arm');
      $('sleepLbl').textContent = 'Xác nhận ngủ?';
      $('sleepDesc').textContent = 'Bấm lại trong 4s';
      setToast('Chạm lại nút Ngủ S3 trong 4 giây để xác nhận', 'busy');
      sleepArmTimer = setTimeout(disarmSleep, 4000);
      return;
    }}
    disarmSleep();
    busy = true;
    $('btnSleep').disabled = true;
    try {{
      const {{ data }} = await postJson('/v1/topology/remote-power', {{ target_peer: currentPeer, action: 'sleep', force: true }}, 10000);
      if (data && data.ok) {{
        setToast(currentPeer + ' đang vào chế độ ngủ S3 (WoL vẫn bật)', 'ok');
        setTimeout(() => refreshStatus(true), 3200);
      }} else {{
        setToast('Từ chối ngủ: ' + (data && data.error ? data.error : 'lỗi'), 'err');
      }}
    }} finally {{
      busy = false;
      $('btnSleep').disabled = false;
    }}
  }}

  function disarmLock() {{
    lockArmed = false;
    if (lockArmTimer) {{ clearTimeout(lockArmTimer); lockArmTimer = null; }}
    $('btnLock').classList.remove('arm');
    if ($('lockLbl')) $('lockLbl').textContent = 'Khóa màn';
    if ($('lockDesc')) $('lockDesc').textContent = 'Chạm 2 lần · cần RDP mở lại';
  }}

  async function doLock() {{
    if (busy) return;
    if (!lockArmed) {{
      lockArmed = true;
      $('btnLock').classList.add('arm');
      if ($('lockLbl')) $('lockLbl').textContent = 'Xác nhận khóa?';
      if ($('lockDesc')) $('lockDesc').textContent = 'Bấm lại trong 4s (khóa Win)';
      setToast('Chạm lại Khóa màn trong 4s để xác nhận (hoặc dùng Tắt đèn màn để không mất phiên Live)', 'busy');
      lockArmTimer = setTimeout(disarmLock, 4000);
      return;
    }}
    disarmLock();
    setToast('Đang khóa màn hình ' + currentPeer + '...', 'busy');
    const {{ data }} = await postJson('/v1/topology/remote-power', {{ target_peer: currentPeer, action: 'lock' }}, 8000);
    setToast(data && data.ok ? ('Đã khóa màn hình ' + currentPeer + ' (dùng Mở RDP để mở khóa)') : ('Lỗi khóa màn: ' + (data && data.error || 'offline')), data && data.ok ? 'ok' : 'err');
    if (data && data.ok) setTimeout(() => refreshStatus(true), 1200);
  }}

  async function doMonitorOff() {{
    setToast('Đang tắt đèn màn hình vật lý ' + currentPeer + ' (giữ mở phiên Live)...', 'busy');
    const {{ data }} = await postJson('/v1/topology/remote-power', {{ target_peer: currentPeer, action: 'monitor_off' }}, 8000);
    setToast(data && data.ok ? ('Đã tắt đèn màn hình ' + currentPeer + ' — phiên Live 120 FPS vẫn sẵn sàng!') : ('Lỗi tắt màn: ' + (data && data.error || 'offline')), data && data.ok ? 'ok' : 'err');
  }}

  // --- Tab 3: Windows, Peek, UI-Tree, Stasis ---
  async function loadWindows() {{
    setToast('Đang quét cửa sổ trên ' + currentPeer + '...', 'busy');
    const res = await rcCall('windows', {{ limit: 20 }});
    const list = $('winList');
    list.innerHTML = '';
    if (!res.ok) {{
      list.innerHTML = '<div style="font-size:12px;color:#fecaca;">Không đọc được cửa sổ: ' + (res.error || 'offline') + '</div>';
      setToast('Lỗi tải cửa sổ: ' + (res.error || 'offline'), 'err');
      return;
    }}
    const wins = res.windows || [];
    setToast('Tìm thấy ' + wins.length + ' cửa sổ (' + res.elapsed_ms + 'ms)', 'ok');
    wins.forEach((w) => {{
      const el = document.createElement('div');
      el.className = 'win-item';
      const top = document.createElement('div');
      top.className = 'win-top';
      const nm = document.createElement('div');
      nm.className = 'win-name';
      nm.textContent = (w.focused ? '● ' : '') + w.title;
      const meta = document.createElement('div');
      meta.className = 'win-meta';
      meta.textContent = w.process + ' · ' + w.rss_mb + 'MB';
      top.append(nm, meta);
      const acts = document.createElement('div');
      acts.className = 'win-acts';
      const mkBtn = (label, cls, fn) => {{
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'mini-btn ' + cls;
        b.textContent = label;
        b.addEventListener('click', fn);
        return b;
      }};
      acts.append(
        mkBtn('Peek', 'pri', () => doPeek(w.hwnd, w.title)),
        mkBtn('UI-Tree', '', () => doUiTree(w.hwnd, w.title)),
        mkBtn('Focus', 'on', async () => {{
          const r = await rcCall('window_focus', {{ hwnd: w.hwnd }});
          setToast(r.ok ? ('Đã focus: ' + w.process) : ('Lỗi focus: ' + r.error), r.ok ? 'ok' : 'err');
        }}),
      );
      if (!w.protected) {{
        acts.append(
          mkBtn('Đóng băng', 'warn', async () => {{
            const r = await rcCall('process_stasis', {{ pid: w.pid, state: 'suspend' }});
            setToast(r.ok ? ('Đã đóng băng ' + w.process + ' (' + r.rss_before_mb + '→' + r.rss_after_mb + 'MB)') : ('Lỗi stasis: ' + r.error), r.ok ? 'ok' : 'err');
          }}),
          mkBtn('Rã đông', '', async () => {{
            const r = await rcCall('process_stasis', {{ pid: w.pid, state: 'resume' }});
            setToast(r.ok ? ('Đã rã đông ' + w.process) : ('Lỗi thaw: ' + r.error), r.ok ? 'ok' : 'err');
          }}),
          mkBtn('Kill', 'danger', async (ev) => {{
            if (killArmedPid !== w.pid) {{
              killArmedPid = w.pid;
              ev.target.textContent = 'Chắc chắn?';
              setToast('Bấm lại Kill để đóng ' + w.process + ' (PID ' + w.pid + ')', 'busy');
              setTimeout(() => {{ if (killArmedPid === w.pid) {{ killArmedPid = 0; ev.target.textContent = 'Kill'; }} }}, 4000);
              return;
            }}
            killArmedPid = 0;
            const r = await rcCall('process_kill', {{ pid: w.pid, confirm: true }});
            setToast(r.ok ? ('Đã kill ' + w.process) : ('Lỗi kill: ' + r.error), r.ok ? 'ok' : 'err');
            if (r.ok) loadWindows();
          }}),
        );
      }}
      el.append(top, acts);
      list.appendChild(el);
    }});
  }}

  async function doPeek(hwnd, label = 'Toàn màn hình') {{
    lastPeekHwnd = hwnd;
    setToast('Đang chụp ' + label + '...', 'busy');
    const r = await rcCall('window_peek', {{ hwnd, max_width: 860, prefer_jpeg: true }}, 15000);
    if (!r.ok) {{ setToast('Lỗi Peek: ' + (r.error || 'failed'), 'err'); return; }}
    lastPeekRect = r.source_rect;
    $('peekImg').src = 'data:' + r.mime + ';base64,' + r.image_b64;
    $('peekMeta').textContent = label.slice(0, 26) + ' · ' + fmtBytes(r.bytes) + ' (' + r.elapsed_ms + 'ms)';
    $('peekWrap').classList.remove('hidden');
    setToast('Chụp xong ' + fmtBytes(r.bytes) + ' trong ' + r.elapsed_ms + 'ms', 'ok');
  }}

  $('peekImg').addEventListener('click', async (ev) => {{
    if (!lastPeekRect) return;
    const img = $('peekImg');
    const box = img.getBoundingClientRect();
    const rx = (ev.clientX - box.left) / Math.max(1, box.width);
    const ry = (ev.clientY - box.top) / Math.max(1, box.height);
    const x = Math.round(lastPeekRect.left + rx * lastPeekRect.width);
    const y = Math.round(lastPeekRect.top + ry * lastPeekRect.height);
    const cm = $('peekClickMode').value;
    const r = await rcCall('ui_action', {{ ui_op: 'click', x, y, double: cm === 'double', right: cm === 'right' }});
    if (r.ok) {{
      setToast('Đã ' + cm + ' (' + x + ', ' + y + ')', 'ok');
      setTimeout(() => doPeek(lastPeekHwnd, lastPeekHwnd ? 'Cửa sổ' : 'Toàn màn hình'), 450);
    }}
  }});

  $('btnPeekType').addEventListener('click', async () => {{
    const txt = ($('peekTypeInp').value || '').trim();
    if (!txt) return;
    const r = await rcCall('ui_action', {{ ui_op: 'type_text', text: txt, press_enter: true }});
    if (r.ok) {{
      $('peekTypeInp').value = '';
      setTimeout(() => doPeek(lastPeekHwnd, lastPeekHwnd ? 'Cửa sổ' : 'Toàn màn hình'), 550);
    }}
  }});

  async function doUiTree(hwnd, title) {{
    setToast('Đang trích nút UI-Tree (0-video)...', 'busy');
    const r = await rcCall('ui_tree', {{ hwnd, max_nodes: 36, deep_uia: true }}, 10000);
    if (!r.ok) {{ setToast('Lỗi UI-Tree: ' + r.error, 'err'); return; }}
    const box = $('uiTreeChips');
    box.innerHTML = '';
    $('uiTreeMeta').textContent = title.slice(0, 24) + ' · ' + r.count + ' nút (' + r.elapsed_ms + 'ms)';
    (r.nodes || []).forEach((n) => {{
      const c = document.createElement('button');
      c.type = 'button';
      c.className = 'chip';
      c.textContent = (n.name || n.control) + ' [' + n.control + ']';
      c.addEventListener('click', async () => {{
        const actRes = n.hwnd
          ? await rcCall('ui_action', {{ ui_op: 'wm_click', hwnd: n.hwnd }})
          : await rcCall('ui_action', {{ ui_op: 'click', x: n.cx, y: n.cy }});
        setToast(actRes.ok ? ('Đã bấm nút: ' + (n.name || n.control)) : ('Lỗi bấm: ' + actRes.error), actRes.ok ? 'ok' : 'err');
      }});
      box.appendChild(c);
    }});
    $('uiTreeWrap').classList.remove('hidden');
    setToast('Đã tải ' + r.count + ' nút bấm UI-Tree', 'ok');
  }}

  // --- Tab 4: CHIMERA BEAM v38+ (1-Tap Visual Dual-Machine File Hub + Zero-RAM Streaming + Auto-Wake Recovery) ---
  const beamState = {{
    A: {{ peer: currentPeer, path: '', parent: '', roots: [], entries: [], status: 'idle', error: '', reqSeq: 0 }},
    B: {{ peer: (CFG.peers || []).find((p) => p !== currentPeer) || currentPeer, path: '', parent: '', roots: [], entries: [], status: 'idle', error: '', reqSeq: 0 }},
    uploadSide: 'A',
    userPickedTarget: false,
    inited: false,
    pollTimer: null,
    localUploads: [],
    lastServerJobs: [],
  }};

  function fileIconFor(entry) {{
    if (entry.is_dir) return '📁';
    const e = (entry.ext || '').toLowerCase();
    if (['png','jpg','jpeg','gif','webp','bmp','svg','heic'].includes(e)) return '🖼';
    if (['mp4','mkv','mov','avi','webm'].includes(e)) return '🎬';
    if (['mp3','wav','flac','ogg','m4a'].includes(e)) return '🎵';
    if (['zip','7z','rar','tar','gz','tgz'].includes(e)) return '📦';
    if (['pdf','doc','docx','txt','md','rtf'].includes(e)) return '📄';
    if (['xls','xlsx','csv'].includes(e)) return '📊';
    if (['dwg','dxf','step','stl'].includes(e)) return '📐';
    if (['exe','msi','bat','ps1','sh','py','js','ts','go','json'].includes(e)) return '⚙';
    return '📃';
  }}

  function fmtMtime(ts) {{
    if (!ts) return '';
    try {{
      const d = new Date(ts * 1000);
      const pad = (n) => String(n).padStart(2, '0');
      return pad(d.getDate()) + '/' + pad(d.getMonth() + 1) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    }} catch (_) {{ return ''; }}
  }}

  function friendlyBeamError(rawErr, peerName) {{
    const s = String(rawErr || '').trim();
    const low = s.toLowerCase();
    const pn = peerName || 'máy đích';
    if (!s || low === 'offline' || low.includes('winerror 10060') || low.includes('timed out') || low.includes('timeout') || low.includes('upload_proxy_connect_failed') || low.includes('download_proxy_failed') || low.includes('peer_unreachable') || low.includes('connect_failed') || low.includes('winerror 10061') || low.includes('connection refused')) {{
      return {{ text: pn + ' đang ngủ hoặc offline (không phản hồi)', offline: true, raw: s }};
    }}
    if (low.includes('network_error') || low.includes('failed to fetch')) {{
      return {{ text: 'Mất kết nối mạng tạm thời tới máy chủ CHIMERA', offline: false, raw: s }};
    }}
    if (low.includes('not_a_directory') || low.includes('not_found') || low.includes('file_not_found')) {{
      return {{ text: 'Không tìm thấy thư mục hoặc file đích', offline: false, raw: s }};
    }}
    if (low.includes('permission') || low.includes('access is denied')) {{
      return {{ text: 'Không có quyền ghi vào thư mục này', offline: false, raw: s }};
    }}
    return {{ text: s, offline: false, raw: s }};
  }}

  function beamPeerVisualState(side) {{
    const st = beamState[side];
    if (st.status === 'loading' || st.status === 'waking') return 'loading';
    if (st.status === 'online') return 'online';
    if (st.status === 'offline') return 'offline';
    const fst = fleetStatusMap[st.peer];
    if (fst && (fst.state === 'online' || fst.state === 'offline' || fst.state === 'lock')) return fst.state;
    return 'loading';
  }}

  function setBeamUploadSide(side, userInitiated = false) {{
    const s = side === 'B' ? 'B' : 'A';
    beamState.uploadSide = s;
    if (userInitiated) beamState.userPickedTarget = true;
    const upSel = $('beamUploadTarget');
    if (upSel) upSel.value = s;
    syncBeamLabels();
  }}

  function syncBeamLabels() {{
    const pA = $('beamPeerA') ? $('beamPeerA').value : beamState.A.peer;
    const pB = $('beamPeerB') ? $('beamPeerB').value : beamState.B.peer;
    beamState.A.peer = pA;
    beamState.B.peer = pB;
    if ($('beamTitleA')) $('beamTitleA').textContent = pA;
    if ($('beamTitleB')) $('beamTitleB').textContent = pB;

    const upSel = $('beamUploadTarget');
    const tgtSide = beamState.uploadSide === 'B' ? 'B' : 'A';
    if (upSel) {{
      if (upSel.options.length >= 2) {{
        upSel.options[0].textContent = '→ Máy A (' + pA + ')';
        upSel.options[1].textContent = '→ Máy B (' + pB + ')';
      }}
      upSel.value = tgtSide;
    }}

    ['A', 'B'].forEach((sd) => {{
      const st = beamState[sd];
      const vst = beamPeerVisualState(sd);
      const isTgt = tgtSide === sd;
      const paneEl = $('beamPane' + sd);
      if (paneEl) paneEl.classList.toggle('is-target', isTgt);
      [$('beamDot' + sd), $('beamPaneDot' + sd), $('beamTgtDot' + sd)].forEach((el) => {{
        if (el) el.className = 'beam-dot ' + vst;
      }});
      const badge = $('beamBadge' + sd);
      if (badge) {{
        badge.className = 'beam-st-badge ' + vst;
        badge.textContent = st.status === 'waking' ? 'Đang bật...'
          : (vst === 'online' ? 'Online' : (vst === 'offline' ? 'Offline' : (vst === 'lock' ? 'Lock' : 'Đang tải')));
      }}
      const tBtn = $('beamTargetBtn' + sd);
      if (tBtn) tBtn.classList.toggle('on', isTgt);
      const tTxt = $('beamTgtTxt' + sd);
      if (tTxt) tTxt.textContent = st.peer;
      const upBtn = $('btnBeamQuickUp' + sd);
      if (upBtn) {{
        upBtn.title = 'Chọn file và gửi thẳng vào ' + st.peer + (st.path ? (' → ' + st.path) : '');
      }}
      const swOff = $('beamOfflineSwitch' + sd);
      if (swOff) {{
        const oSd = sd === 'A' ? 'B' : 'A';
        const oPeer = beamState[oSd].peer;
        const showSw = beamPeerVisualState(oSd) === 'online' && oPeer !== st.peer;
        swOff.classList.toggle('hidden', !showSw);
        swOff.textContent = '→ Gửi sang ' + oPeer;
      }}
      const mask = $('beamDropMask' + sd);
      if (mask) {{
        mask.innerHTML = '<span>⬆ Thả file để gửi thẳng vào <b>' + st.peer + '</b></span><span style="font-size:11px;font-weight:600;color:#a7f3d0;">' + (st.path || 'Thư mục Inbox mặc định') + '</span>';
      }}
    }});

    const tgtSt = beamState[tgtSide];
    const tgtDir = tgtSt.path || 'Thư mục Inbox mặc định';
    if ($('beamDropTargetLbl')) {{
      $('beamDropTargetLbl').textContent = 'Đích gửi: ' + tgtSt.peer + ' → ' + tgtDir;
    }}
    const warnEl = $('beamOfflineWarn');
    if (warnEl) {{
      const tgtVst = beamPeerVisualState(tgtSide);
      if (tgtVst === 'offline') {{
        const otherSide = tgtSide === 'A' ? 'B' : 'A';
        const otherSt = beamState[otherSide];
        const otherOnline = beamPeerVisualState(otherSide) === 'online';
        warnEl.innerHTML = '';
        const msg = document.createElement('span');
        msg.textContent = '⚠ ' + tgtSt.peer + ' đang ngủ/offline — gửi lúc này sẽ timeout.';
        const acts = document.createElement('div');
        acts.style.cssText = 'display:flex;gap:5px;flex-wrap:wrap;';
        if (otherOnline && otherSt.peer !== tgtSt.peer) {{
          const swBtn = document.createElement('button');
          swBtn.type = 'button';
          swBtn.className = 'mini-btn on';
          swBtn.textContent = '→ Đổi sang ' + otherSt.peer;
          swBtn.addEventListener('click', () => setBeamUploadSide(otherSide, true));
          acts.appendChild(swBtn);
        }}
        const wkBtn = document.createElement('button');
        wkBtn.type = 'button';
        wkBtn.className = 'mini-btn warn';
        wkBtn.textContent = '⚡ Đánh thức ' + tgtSt.peer;
        wkBtn.addEventListener('click', () => wakeBeamPeer(tgtSt.peer));
        acts.appendChild(wkBtn);
        warnEl.append(msg, acts);
        warnEl.classList.remove('hidden');
      }} else {{
        warnEl.classList.add('hidden');
        warnEl.innerHTML = '';
      }}
    }}
  }}

  async function wakeBeamPeer(peerName) {{
    const pn = String(peerName || '').trim();
    if (!pn) return;
    ['A', 'B'].forEach((sd) => {{
      if (beamState[sd].peer === pn) beamState[sd].status = 'waking';
    }});
    syncBeamLabels();
    setToast('⚡ Đang gửi Wake-on-LAN tới ' + pn + '...', 'busy');
    const {{ data }} = await postJson('/v1/topology/hold-and-wake', {{ name: pn, verify_timeout_s: 45 }}, 60000);
    if (data && data.ok) {{
      fleetStatusMap[pn] = {{ state: 'online', meta: 'Online · vừa đánh thức' }};
      syncPeerPills();
      setToast('✅ ' + pn + ' đã thức dậy! Đang tải lại thư mục...', 'ok');
      ['A', 'B'].forEach((sd) => {{
        if (beamState[sd].peer === pn) loadBeamPane(sd, '', {{ clearStale: true }});
      }});
    }} else {{
      ['A', 'B'].forEach((sd) => {{
        if (beamState[sd].peer === pn) beamState[sd].status = 'offline';
      }});
      syncBeamLabels();
      setToast('Không đánh thức được ' + pn + ' — kiểm tra nguồn điện hoặc LAN', 'err');
    }}
  }}

  async function loadBeamPane(side, pathOverride = null, opts = {{}}) {{
    const st = beamState[side];
    const peerSel = $('beamPeer' + side);
    if (peerSel && peerSel.value && peerSel.value !== st.peer) {{
      st.peer = peerSel.value;
      opts = Object.assign({{}}, opts, {{ clearStale: true }});
    }}
    if (opts.focusTarget) setBeamUploadSide(side, true);
    const otherSide = side === 'A' ? 'B' : 'A';
    const listEl = $('beamList' + side);
    const rootsEl = $('beamRoots' + side);
    const pathInp = $('beamPath' + side);
    if (!listEl) return;

    const reqId = ++st.reqSeq;
    const reqPeer = st.peer;
    if (opts.clearStale) {{
      st.path = '';
      st.parent = '';
      st.roots = [];
      st.entries = [];
      if (pathInp) pathInp.value = '';
      if (rootsEl) rootsEl.innerHTML = '';
    }}
    st.status = 'loading';
    st.error = '';
    syncBeamLabels();
    listEl.innerHTML = '<div class="beam-empty-state"><div style="font-size:12px;color:#7dd3fc;font-weight:700;">⏳ Đang kết nối tới ' + reqPeer + '...</div></div>';

    const reqPath = pathOverride !== null ? pathOverride : st.path;
    const r = await rcCall('fs_list', {{ target_peer: reqPeer, path: reqPath, limit: 240 }}, 14000);
    if (reqId !== st.reqSeq || st.peer !== reqPeer) return; // Discard stale response after peer/path switch

    if (!r || !r.ok) {{
      const ferr = friendlyBeamError(r && r.error, reqPeer);
      st.status = 'offline';
      st.error = ferr.text;
      if (ferr.offline) fleetStatusMap[reqPeer] = {{ state: 'offline', meta: 'Đang ngủ / Offline' }};
      if (opts.clearStale || !st.path) {{
        st.path = '';
        st.parent = '';
        st.roots = [];
        st.entries = [];
        if (pathInp) pathInp.value = '';
        if (rootsEl) rootsEl.innerHTML = '';
      }}
      // Auto-select the other pane if this one is offline and user hasn't forced it
      if (beamState.uploadSide === side && !beamState.userPickedTarget && beamPeerVisualState(otherSide) === 'online') {{
        beamState.uploadSide = otherSide;
      }}
      syncPeerPills();
      syncBeamLabels();

      listEl.innerHTML = '';
      const box = document.createElement('div');
      box.className = 'beam-empty-state offline';
      const ico = document.createElement('div');
      ico.style.fontSize = '22px';
      ico.textContent = ferr.offline ? '🌙' : '⚠';
      const ttl = document.createElement('div');
      ttl.className = 'beam-empty-title';
      ttl.textContent = ferr.text;
      const sub = document.createElement('div');
      sub.className = 'beam-empty-sub';
      sub.textContent = ferr.offline
        ? 'Bấm Đánh thức (WoL) để bật máy từ xa, hoặc chọn máy đang Online để gửi file ngay.'
        : (ferr.raw || 'Không đọc được thư mục.');
      if (ferr.raw) sub.title = ferr.raw;
      const acts = document.createElement('div');
      acts.className = 'beam-empty-acts';
      if (ferr.offline) {{
        const wkBtn = document.createElement('button');
        wkBtn.type = 'button';
        wkBtn.className = 'mini-btn warn';
        wkBtn.textContent = '⚡ Đánh thức (WoL)';
        wkBtn.addEventListener('click', () => wakeBeamPeer(reqPeer));
        acts.appendChild(wkBtn);
      }}
      const rtBtn = document.createElement('button');
      rtBtn.type = 'button';
      rtBtn.className = 'mini-btn pri';
      rtBtn.textContent = '↻ Thử lại';
      rtBtn.addEventListener('click', () => loadBeamPane(side, '', {{ clearStale: true }}));
      acts.appendChild(rtBtn);
      const swBtn = document.createElement('button');
      swBtn.id = 'beamOfflineSwitch' + side;
      swBtn.type = 'button';
      const showSw = beamPeerVisualState(otherSide) === 'online' && beamState[otherSide].peer !== reqPeer;
      swBtn.className = 'mini-btn on' + (showSw ? '' : ' hidden');
      swBtn.textContent = '→ Gửi sang ' + beamState[otherSide].peer;
      swBtn.addEventListener('click', () => setBeamUploadSide(otherSide, true));
      acts.appendChild(swBtn);
      box.append(ico, ttl, sub, acts);
      listEl.appendChild(box);
      return;
    }}

    st.status = 'online';
    st.path = r.path || '';
    st.parent = r.parent || '';
    st.roots = r.roots || [];
    st.entries = r.entries || [];
    if (!fleetStatusMap[reqPeer] || fleetStatusMap[reqPeer].state !== 'online') {{
      fleetStatusMap[reqPeer] = {{ state: 'online', meta: 'Online' }};
    }}
    // If the currently targeted pane is offline and this pane just came online, auto-target this pane!
    if (beamState.uploadSide !== side && !beamState.userPickedTarget && beamPeerVisualState(beamState.uploadSide) === 'offline') {{
      beamState.uploadSide = side;
    }}
    if (pathInp) pathInp.value = st.path;
    syncPeerPills();
    syncBeamLabels();

    if (rootsEl) {{
      rootsEl.innerHTML = '';
      st.roots.forEach((rt) => {{
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'beam-root-chip' + (st.path.toLowerCase() === String(rt.path || '').toLowerCase() ? ' on' : '');
        chip.textContent = rt.label;
        chip.title = rt.path;
        chip.addEventListener('click', () => loadBeamPane(side, rt.path, {{ focusTarget: true }}));
        rootsEl.appendChild(chip);
      }});
    }}

    const otherPeer = beamState[otherSide].peer;
    listEl.innerHTML = '';
    if (!st.entries.length) {{
      const emp = document.createElement('div');
      emp.className = 'beam-empty-state';
      const ttl = document.createElement('div');
      ttl.className = 'beam-empty-title';
      ttl.textContent = 'Thư mục đang trống';
      const sub = document.createElement('div');
      sub.className = 'beam-empty-sub';
      sub.textContent = 'Kéo thả file trực tiếp vào đây hoặc bấm nút bên dưới để gửi file ngay vào ' + reqPeer + '.';
      const upNow = document.createElement('button');
      upNow.type = 'button';
      upNow.className = 'beam-up-btn';
      upNow.textContent = '⬆ Chọn file gửi vào đây';
      upNow.addEventListener('click', () => triggerPaneFilePicker(side));
      emp.append(ttl, sub, upNow);
      listEl.appendChild(emp);
      return;
    }}
    st.entries.forEach((ent) => {{
      const row = document.createElement('div');
      row.className = 'beam-row' + (ent.is_dir ? ' is-dir' : '');
      const ico = document.createElement('span');
      ico.className = 'beam-ico';
      ico.textContent = fileIconFor(ent);
      const meta = document.createElement('div');
      meta.className = 'beam-meta';
      const nm = document.createElement('div');
      nm.className = 'beam-name';
      nm.textContent = ent.name;
      nm.title = ent.path;
      const sub = document.createElement('div');
      sub.className = 'beam-sub';
      sub.textContent = ent.is_dir ? ('Thư mục · ' + fmtMtime(ent.mtime)) : (fmtBytes(ent.bytes) + ' · ' + fmtMtime(ent.mtime));
      meta.append(nm, sub);

      const acts = document.createElement('div');
      acts.className = 'beam-acts';
      if (ent.is_dir) {{
        row.addEventListener('click', () => loadBeamPane(side, ent.path, {{ focusTarget: true }}));
        const openBtn = document.createElement('button');
        openBtn.type = 'button';
        openBtn.className = 'mini-btn';
        openBtn.textContent = 'Mở ›';
        openBtn.addEventListener('click', (ev) => {{ ev.stopPropagation(); loadBeamPane(side, ent.path, {{ focusTarget: true }}); }});
        acts.appendChild(openBtn);
      }} else {{
        const beamBtn = document.createElement('button');
        beamBtn.type = 'button';
        beamBtn.className = 'mini-btn on';
        beamBtn.textContent = (side === 'A' ? '➡ ' : '⬅ ') + otherPeer;
        beamBtn.title = 'Chuyển trực tiếp sang ' + otherPeer + ' (' + (beamState[otherSide].path || 'Inbox') + ')';
        beamBtn.addEventListener('click', () => startBeamTransfer(st.peer, otherPeer, ent.path, beamState[otherSide].path || '', otherSide));
        const dlBtn = document.createElement('button');
        dlBtn.type = 'button';
        dlBtn.className = 'mini-btn pri';
        dlBtn.textContent = '⬇';
        dlBtn.title = 'Tải về thiết bị này';
        dlBtn.addEventListener('click', () => {{
          const url = '/remote/fs/download?peer=' + encodeURIComponent(st.peer) + '&path=' + encodeURIComponent(ent.path);
          const a = document.createElement('a');
          a.href = url;
          a.download = ent.name;
          document.body.appendChild(a);
          a.click();
          a.remove();
          setToast('⬇ Đang tải ' + ent.name + ' từ ' + st.peer, 'ok');
        }});
        acts.append(beamBtn, dlBtn);
      }}
      row.append(ico, meta, acts);
      listEl.appendChild(row);
    }});
  }}

  function renderBeamJobs(serverJobs = null) {{
    if (Array.isArray(serverJobs)) beamState.lastServerJobs = serverJobs;
    const box = $('beamJobsList');
    if (!box) return;
    const all = beamState.localUploads.concat(beamState.lastServerJobs || []);
    if (!all.length) {{
      box.innerHTML = '<div style="font-size:11.5px;color:var(--muted);">Chưa có lượt truyền nào — bấm <b>⬆ Tải lên</b> ngay trên khung máy hoặc kéo thả file vào thư mục đích.</div>';
      return;
    }}
    box.innerHTML = '';
    all.slice(0, 10).forEach((j) => {{
      const card = document.createElement('div');
      const stCls = j.status === 'done' ? ' done' : (j.status === 'error' ? ' err' : '');
      card.className = 'beam-job-card' + stCls;
      const top = document.createElement('div');
      top.className = 'row';
      const title = document.createElement('span');
      title.style.cssText = 'font-size:12px;font-weight:800;color:#f1f5f9;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:68%;';
      title.textContent = (j.src_peer || '?') + ' ➔ ' + (j.dst_peer || '?') + ' · ' + (j.filename || '');
      const stat = document.createElement('span');
      stat.style.cssText = 'font-size:11px;font-weight:800;color:' + (j.status === 'done' ? '#34d399' : (j.status === 'error' ? '#fda4af' : '#67e8f9')) + ';';
      if (j.status === 'done') {{
        stat.textContent = (j.verified ? '✅ SHA-256 · ' : '✅ Xong · ') + (j.mbps ? (j.mbps + ' MB/s') : fmtBytes(j.total_bytes || j.sent_bytes));
      }} else if (j.status === 'error') {{
        stat.textContent = '✕ Lỗi';
      }} else {{
        stat.textContent = (j.pct || 0) + '% · ' + (j.mbps || 0) + ' MB/s';
      }}
      top.append(title, stat);
      const track = document.createElement('div');
      track.className = 'beam-prog-track';
      const fill = document.createElement('div');
      fill.className = 'beam-prog-fill';
      fill.style.width = Math.max(2, Math.min(100, Number(j.pct || 0))) + '%';
      track.appendChild(fill);

      const foot = document.createElement('div');
      foot.className = 'beam-job-foot';
      const sub = document.createElement('div');
      sub.style.cssText = 'font-size:11px;color:var(--muted);word-break:break-word;flex:1;min-width:140px;';
      const actRow = document.createElement('div');
      actRow.style.cssText = 'display:flex;gap:5px;flex-shrink:0;';

      if (j.status === 'error') {{
        const ferr = friendlyBeamError(j.error, j.dst_peer);
        sub.style.color = '#fecdd3';
        sub.textContent = j.user_message || ferr.text;
        if (ferr.raw) sub.title = ferr.raw;
        if (j.offline || ferr.offline) {{
          const wk = document.createElement('button');
          wk.type = 'button';
          wk.className = 'mini-btn warn';
          wk.textContent = '⚡ Đánh thức';
          wk.addEventListener('click', () => wakeBeamPeer(j.dst_peer));
          actRow.appendChild(wk);
        }}
        if (j._file) {{
          const rt = document.createElement('button');
          rt.type = 'button';
          rt.className = 'mini-btn pri';
          rt.textContent = '↻ Thử lại';
          rt.addEventListener('click', () => uploadFilesStreaming([j._file], j.dst_peer, j._dir || '', true));
          actRow.appendChild(rt);
        }} else if (j.src_path) {{
          const rt = document.createElement('button');
          rt.type = 'button';
          rt.className = 'mini-btn pri';
          rt.textContent = '↻ Thử lại';
          rt.addEventListener('click', () => startBeamTransfer(j.src_peer, j.dst_peer, j.src_path, j.dst_dir || ''));
          actRow.appendChild(rt);
        }}
      }} else if (j.status === 'done') {{
        sub.textContent = fmtBytes(j.total_bytes || j.sent_bytes) + (j.dst_path ? (' → ' + j.dst_path) : '');
      }} else {{
        sub.textContent = fmtBytes(j.sent_bytes || 0) + ' / ' + fmtBytes(j.total_bytes || 0);
      }}
      if (j._local && j.status !== 'running') {{
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'mini-btn';
        rm.textContent = '✕';
        rm.title = 'Ẩn mục này';
        rm.addEventListener('click', () => {{
          beamState.localUploads = beamState.localUploads.filter((x) => x.id !== j.id);
          renderBeamJobs();
        }});
        actRow.appendChild(rm);
      }}
      foot.append(sub);
      if (actRow.childNodes.length) foot.append(actRow);
      card.append(top, track, foot);
      box.appendChild(card);
    }});
  }}

  async function pollBeamJobs(refreshSideOnDone = null) {{
    try {{
      const res = await fetch('/remote/fs/beam/status?_=' + Date.now(), {{ cache: 'no-store' }});
      const data = await res.json();
      if (!data || !data.ok) return;
      const jobs = data.jobs || [];
      renderBeamJobs(jobs);
      const running = jobs.some((j) => j.status === 'running');
      if (running) {{
        if (beamState.pollTimer) clearTimeout(beamState.pollTimer);
        beamState.pollTimer = setTimeout(() => pollBeamJobs(refreshSideOnDone), 400);
      }} else if (refreshSideOnDone) {{
        loadBeamPane(refreshSideOnDone);
      }}
    }} catch (_) {{}}
  }}

  async function startBeamTransfer(srcPeer, dstPeer, srcPath, dstDir, dstSide = null) {{
    setToast('⚡ Đang chuyển trực tiếp ' + srcPeer + ' ➔ ' + dstPeer + '...', 'busy');
    const {{ data }} = await postJson('/remote/fs/beam', {{
      src_peer: srcPeer,
      dst_peer: dstPeer,
      src_path: srcPath,
      dst_dir: dstDir,
      copy_clipboard: false,
    }}, 15000);
    if (!data || !data.ok) {{
      setToast('Lỗi chuyển file: ' + ((data && data.error) || 'failed'), 'err');
      return;
    }}
    pollBeamJobs(dstSide);
  }}

  function uploadOneFileStreaming(file, targetPeer, targetDir, copyClip = true) {{
    return new Promise((resolve) => {{
      const upJob = {{
        id: 'up_' + Date.now() + '_' + Math.random().toString(16).slice(2, 6),
        _local: true,
        _file: file,
        _dir: targetDir || '',
        status: 'running',
        src_peer: isTouchDevice ? '📱 Thiết bị này' : '💻 Máy này',
        dst_peer: targetPeer,
        filename: file.name,
        total_bytes: file.size || 0,
        sent_bytes: 0,
        pct: 0,
        mbps: 0,
        verified: false,
        offline: false,
        user_message: '',
        dst_path: '',
        error: '',
      }};
      beamState.localUploads.unshift(upJob);
      if (beamState.localUploads.length > 8) beamState.localUploads.pop();
      renderBeamJobs();
      const t0 = performance.now();
      const xhr = new XMLHttpRequest();
      const url = '/remote/fs/upload?peer=' + encodeURIComponent(targetPeer)
        + '&dir=' + encodeURIComponent(targetDir || '')
        + '&name=' + encodeURIComponent(file.name)
        + '&clip=' + (copyClip ? '1' : '0');
      xhr.open('POST', url, true);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.upload.onprogress = (ev) => {{
        if (!ev.lengthComputable) return;
        const dt = Math.max(0.05, (performance.now() - t0) / 1000);
        upJob.sent_bytes = ev.loaded;
        upJob.total_bytes = ev.total;
        upJob.pct = Math.round((ev.loaded * 1000) / Math.max(1, ev.total)) / 10;
        upJob.mbps = Math.round(((ev.loaded / 1048576) / dt) * 100) / 100;
        renderBeamJobs();
      }};
      xhr.onload = () => {{
        let ans = {{}};
        try {{ ans = JSON.parse(xhr.responseText || '{{}}'); }} catch (_) {{}}
        if (xhr.status === 200 && ans.ok) {{
          upJob.status = 'done';
          upJob.pct = 100;
          upJob.sent_bytes = ans.bytes || file.size;
          upJob.mbps = ans.mbps || upJob.mbps;
          upJob.verified = Boolean(ans.sha256);
          upJob.dst_path = ans.path || '';
          upJob._file = null;
          renderBeamJobs();
          resolve(ans);
        }} else {{
          upJob.status = 'error';
          upJob.error = ans.error || ('HTTP ' + xhr.status);
          upJob.offline = Boolean(ans.offline);
          upJob.user_message = ans.user_message || '';
          renderBeamJobs();
          resolve({{ ok: false, error: upJob.error, offline: upJob.offline, user_message: upJob.user_message }});
        }}
      }};
      xhr.onerror = () => {{
        upJob.status = 'error';
        upJob.error = 'network_error';
        renderBeamJobs();
        resolve({{ ok: false, error: 'network_error' }});
      }};
      xhr.send(file);
    }});
  }}

  async function uploadFilesStreaming(fileList, targetPeer, targetDir, copyClip = true) {{
    const arr = Array.from(fileList || []);
    if (!arr.length) return;
    let okCount = 0;
    let lastPath = '';
    let lastErr = '';
    for (const f of arr) {{
      setToast('⬆ Đang gửi ' + f.name + ' (' + fmtBytes(f.size) + ') → ' + targetPeer + '...', 'busy');
      const r = await uploadOneFileStreaming(f, targetPeer, targetDir, copyClip);
      if (r && r.ok) {{ okCount++; lastPath = r.path || ''; }}
      else if (r) {{ lastErr = r.user_message || friendlyBeamError(r.error, targetPeer).text; }}
    }}
    if (okCount > 0) {{
      setToast('✅ Đã gửi ' + okCount + '/' + arr.length + ' file → ' + (lastPath || targetPeer), 'ok');
      if (activeTab === 'drop') {{
        if (beamState.A.peer === targetPeer) loadBeamPane('A');
        if (beamState.B.peer === targetPeer) loadBeamPane('B');
      }}
    }} else {{
      setToast(lastErr || ('Lỗi gửi file lên ' + targetPeer), 'err');
    }}
  }}

  function triggerPaneFilePicker(side) {{
    const s = side === 'B' ? 'B' : 'A';
    setBeamUploadSide(s, true);
    const inp = $('beamPaneFile' + s);
    if (inp) {{
      inp.value = '';
      inp.click();
    }}
  }}

  function initBeamTab() {{
    if (!beamState.inited) {{
      beamState.inited = true;
      const peers = CFG.peers || [currentPeer];
      if ($('beamPeerA')) $('beamPeerA').value = currentPeer;
      const other = peers.find((p) => p !== currentPeer && fleetStatusMap[p] && fleetStatusMap[p].state === 'online')
        || peers.find((p) => p !== currentPeer)
        || currentPeer;
      if ($('beamPeerB')) $('beamPeerB').value = other;
      beamState.A.peer = currentPeer;
      beamState.B.peer = other;
      beamState.A.path = '';
      beamState.B.path = '';
      beamState.uploadSide = (fleetStatusMap[currentPeer] && fleetStatusMap[currentPeer].state === 'offline' && fleetStatusMap[other] && fleetStatusMap[other].state === 'online') ? 'B' : 'A';
    }}
    syncBeamLabels();
    loadBeamPane('A');
    loadBeamPane('B');
    pollBeamJobs();
  }}

  async function loadInbox() {{
    await loadBeamPane(beamState.uploadSide || 'A', '');
  }}

  if ($('beamPeerA')) $('beamPeerA').addEventListener('change', () => {{ loadBeamPane('A', '', {{ clearStale: true, focusTarget: true }}); }});
  if ($('beamPeerB')) $('beamPeerB').addEventListener('change', () => {{ loadBeamPane('B', '', {{ clearStale: true, focusTarget: true }}); }});
  if ($('beamUploadTarget')) $('beamUploadTarget').addEventListener('change', () => setBeamUploadSide($('beamUploadTarget').value, true));
  if ($('beamTargetBtnA')) $('beamTargetBtnA').addEventListener('click', () => setBeamUploadSide('A', true));
  if ($('beamTargetBtnB')) $('beamTargetBtnB').addEventListener('click', () => setBeamUploadSide('B', true));
  if ($('btnBeamSwap')) {{
    $('btnBeamSwap').addEventListener('click', () => {{
      const pA = $('beamPeerA').value, pB = $('beamPeerB').value;
      const pathA = beamState.A.path, pathB = beamState.B.path;
      const stA = beamState.A.status, stB = beamState.B.status;
      $('beamPeerA').value = pB; $('beamPeerB').value = pA;
      beamState.A.peer = pB; beamState.B.peer = pA;
      beamState.A.path = pathB; beamState.B.path = pathA;
      beamState.A.status = stB; beamState.B.status = stA;
      beamState.uploadSide = beamState.uploadSide === 'A' ? 'B' : 'A';
      loadBeamPane('A', pathB, {{ clearStale: !pathB }});
      loadBeamPane('B', pathA, {{ clearStale: !pathA }});
    }});
  }}
  if ($('btnBeamRefreshJobs')) $('btnBeamRefreshJobs').addEventListener('click', () => pollBeamJobs());

  ['A', 'B'].forEach((side) => {{
    const paneEl = $('beamPane' + side);
    if (paneEl) {{
      paneEl.addEventListener('pointerdown', (ev) => {{
        if (!ev.target || !ev.target.closest('button, input, select')) setBeamUploadSide(side, true);
      }});
      let _pDrag = 0;
      paneEl.addEventListener('dragenter', (ev) => {{
        if (!ev.dataTransfer || !ev.dataTransfer.types || !Array.from(ev.dataTransfer.types).includes('Files')) return;
        ev.preventDefault();
        _pDrag++;
        paneEl.classList.add('drag-over');
      }});
      paneEl.addEventListener('dragover', (ev) => {{
        if (!ev.dataTransfer || !ev.dataTransfer.types || !Array.from(ev.dataTransfer.types).includes('Files')) return;
        ev.preventDefault();
        ev.dataTransfer.dropEffect = 'copy';
      }});
      paneEl.addEventListener('dragleave', () => {{
        _pDrag = Math.max(0, _pDrag - 1);
        if (_pDrag === 0) paneEl.classList.remove('drag-over');
      }});
      paneEl.addEventListener('drop', async (ev) => {{
        _pDrag = 0;
        paneEl.classList.remove('drag-over');
        const files = ev.dataTransfer && ev.dataTransfer.files;
        if (!files || !files.length) return;
        ev.preventDefault();
        setBeamUploadSide(side, true);
        await uploadFilesStreaming(files, beamState[side].peer, beamState[side].path || '', true);
      }});
    }}
    if ($('btnBeamQuickUp' + side)) $('btnBeamQuickUp' + side).addEventListener('click', () => triggerPaneFilePicker(side));
    if ($('beamPaneFile' + side)) $('beamPaneFile' + side).addEventListener('change', async (ev) => {{
      const inp = ev.currentTarget;
      if (!inp.files || !inp.files.length) return;
      setBeamUploadSide(side, true);
      await uploadFilesStreaming(inp.files, beamState[side].peer, beamState[side].path || '', true);
      inp.value = '';
    }});
    if ($('btnBeamUp' + side)) $('btnBeamUp' + side).addEventListener('click', () => {{
      if (beamState[side].parent) loadBeamPane(side, beamState[side].parent, {{ focusTarget: true }});
    }});
    if ($('btnBeamReload' + side)) $('btnBeamReload' + side).addEventListener('click', () => loadBeamPane(side, null, {{ focusTarget: true }}));
    if ($('btnBeamGo' + side)) $('btnBeamGo' + side).addEventListener('click', () => {{
      loadBeamPane(side, ($('beamPath' + side).value || '').trim(), {{ focusTarget: true }});
    }});
    if ($('beamPath' + side)) $('beamPath' + side).addEventListener('keydown', (ev) => {{
      if (ev.key === 'Enter') loadBeamPane(side, ($('beamPath' + side).value || '').trim(), {{ focusTarget: true }});
    }});
    if ($('btnBeamOpen' + side)) $('btnBeamOpen' + side).addEventListener('click', async () => {{
      const r = await rcCall('fs_open', {{ target_peer: beamState[side].peer, path: beamState[side].path }});
      setToast(r.ok ? ('Đã mở thư mục trên ' + beamState[side].peer) : ('Lỗi: ' + r.error), r.ok ? 'ok' : 'err');
    }});
    if ($('btnBeamMkdir' + side)) $('btnBeamMkdir' + side).addEventListener('click', async () => {{
      const nm = prompt('Tên thư mục mới trên ' + beamState[side].peer + ':');
      if (!nm || !nm.trim()) return;
      const r = await rcCall('fs_mkdir', {{ target_peer: beamState[side].peer, parent: beamState[side].path, name: nm.trim() }});
      if (r.ok) {{ setToast('Đã tạo thư mục ' + r.name, 'ok'); loadBeamPane(side, null, {{ focusTarget: true }}); }}
      else setToast('Lỗi tạo thư mục: ' + r.error, 'err');
    }});
  }});

  if ($('beamDropZone')) {{
    const dz = $('beamDropZone');
    dz.addEventListener('dragover', (ev) => {{ ev.preventDefault(); dz.classList.add('over'); }});
    dz.addEventListener('dragleave', () => dz.classList.remove('over'));
    dz.addEventListener('drop', async (ev) => {{
      ev.preventDefault(); dz.classList.remove('over');
      const files = ev.dataTransfer && ev.dataTransfer.files;
      if (!files || !files.length) return;
      const side = beamState.uploadSide === 'B' ? 'B' : 'A';
      await uploadFilesStreaming(files, beamState[side].peer, beamState[side].path || '', true);
    }});
  }}

  if ($('dropFileInput')) {{
    $('dropFileInput').addEventListener('change', async (ev) => {{
      const inp = ev.currentTarget;
      if (!inp.files || !inp.files.length) return;
      const side = beamState.uploadSide === 'B' ? 'B' : 'A';
      await uploadFilesStreaming(inp.files, beamState[side].peer, beamState[side].path || '', true);
      inp.value = '';
    }});
  }}

  $('btnClipRead').addEventListener('click', async () => {{
    const r = await rcCall('clipboard_get');
    if (r.ok) {{ $('clipInput').value = r.text || ''; setToast('Đã đọc ' + r.chars + ' ký tự từ PC', 'ok'); }}
    else setToast('Lỗi đọc Clipboard: ' + r.error, 'err');
  }});
  $('btnClipSend').addEventListener('click', async () => {{
    const r = await rcCall('clipboard_set', {{ text: $('clipInput').value, auto_paste: false }});
    setToast(r.ok ? ('Đã gửi ' + r.chars + ' ký tự vào PC') : ('Lỗi: ' + r.error), r.ok ? 'ok' : 'err');
  }});
  $('btnClipPaste').addEventListener('click', async () => {{
    const r = await rcCall('clipboard_set', {{ text: $('clipInput').value, auto_paste: true }});
    setToast(r.ok ? 'Đã gửi & bấm Ctrl+V trên PC!' : ('Lỗi: ' + r.error), r.ok ? 'ok' : 'err');
  }});
  $('btnClipCopyLocal').addEventListener('click', async () => {{
    try {{ await navigator.clipboard.writeText($('clipInput').value || ''); setToast('Đã sao chép vào thiết bị này', 'ok'); }}
    catch (_) {{ setToast('Chọn text và Copy thủ công', ''); }}
  }});
  $('btnDropUpload').addEventListener('click', async () => {{
    const inp = $('dropFileInput');
    if (inp && inp.files && inp.files.length) {{
      const side = beamState.uploadSide === 'B' ? 'B' : 'A';
      await uploadFilesStreaming(inp.files, beamState[side].peer, beamState[side].path || '', true);
      inp.value = '';
      return;
    }}
    if (inp) {{
      inp.value = '';
      inp.click();
    }}
  }});

  // --- Tab 5: Voice / Agent / CLI / Macros / Hotkeys ---
  $('btnRunCmd').addEventListener('click', async () => {{
    const prompt = ($('cmdInput').value || '').trim();
    const mode = $('cmdMode').value;
    if (!prompt) {{ setToast('Nhập hoặc đọc lệnh trước', 'err'); return; }}
    if (mode === 'type') {{
      const r = await rcCall('ui_action', {{ ui_op: 'type_text', text: prompt, press_enter: false }});
      $('cmdOut').textContent = JSON.stringify(r, null, 2);
      setToast(r.ok ? ('Đã gõ ' + r.chars + ' ký tự') : ('Lỗi: ' + r.error), r.ok ? 'ok' : 'err');
      return;
    }}
    setToast('Đang chạy ' + mode + ' trên ' + currentPeer + '...', 'busy');
    $('cmdOut').textContent = 'Đang thực thi...';
    const r = await rcCall('run_intent', {{ prompt, mode, timeout_s: 18 }}, 24000);
    if (mode === 'agent') {{
      $('cmdOut').textContent = (r.reply || JSON.stringify(r, null, 2)) + '\\n\\n[' + (r.model || '') + ' · ' + (r.elapsed_ms || 0) + 'ms]';
    }} else {{
      $('cmdOut').textContent = (r.stdout || '') + (r.stderr ? '\\n[STDERR]\\n' + r.stderr : '') + '\\n[exit=' + r.exit_code + ' · ' + (r.elapsed_ms || 0) + 'ms]';
    }}
    setToast(r.ok ? ('Xong (' + (r.elapsed_ms || 0) + 'ms)') : ('Lỗi: ' + (r.error || r.exit_code)), r.ok ? 'ok' : 'err');
  }});

  document.querySelectorAll('.hk').forEach((b) => {{
    b.addEventListener('click', async () => {{
      const keys = (b.getAttribute('data-keys') || '').split(',');
      const r = await rcCall('ui_action', {{ ui_op: 'hotkey', keys }});
      setToast(r.ok ? ('Đã bấm ' + keys.join('+')) : ('Lỗi: ' + r.error), r.ok ? 'ok' : 'err');
    }});
  }});
  document.querySelectorAll('.mac').forEach((b) => {{
    b.addEventListener('click', () => {{
      $('cmdMode').value = b.getAttribute('data-mode') || 'cmd';
      $('cmdInput').value = b.getAttribute('data-prompt') || '';
      $('btnRunCmd').click();
    }});
  }});

  sel.addEventListener('change', () => {{
    if (!_autoPeerSwitch) userPickedPeer = true;
    const wasAudio = audioEnabled;
    roiUseWsForPeer = '';
    if (touchLab) stopTouchSession();
    cancelMobileKeyboard();
    currentPeer = sel.value;
    popSel.value = currentPeer;
    syncPeerPills();
    $('peerTitle').textContent = currentPeer;
    syncPowerContextLabels();
    disarmSleep();
    disarmLock();
    resetZoom(false);
    if (activeTab === 'live' && !pausedByUser) {{
      startLive();
      if (wasAudio) startAudioStream();
    }} else if (activeTab === 'drop') {{
      if (beamState.A.peer === currentPeer) {{
        setBeamUploadSide('A', true);
      }} else if (beamState.B.peer === currentPeer) {{
        setBeamUploadSide('B', true);
      }} else {{
        if ($('beamPeerA')) $('beamPeerA').value = currentPeer;
        loadBeamPane('A', '', {{ clearStale: true, focusTarget: true }});
      }}
    }}
    refreshStatus(false);
    blurAndRearmKb(sel);
  }});
  $('btnWake').addEventListener('click', doWake);
  $('btnSleep').addEventListener('click', doSleep);
  $('btnLock').addEventListener('click', doLock);
  if ($('btnTvWakeLock')) $('btnTvWakeLock').addEventListener('click', async () => {{
    const r = await sendInputFast({{ op: 'wake_lockscreen' }});
    if (r && r.secure_desktop_blocked) {{
      setToast('⚠ Cần cài ChimeraLockUacHelper (Admin 1 lần) để mở Lock Screen', 'err');
    }} else {{
      setToast('🔓 Đã gửi lệnh kéo rèm Lock Screen', 'ok');
    }}
  }});
  if ($('btnMonOff')) $('btnMonOff').addEventListener('click', doMonitorOff);
  function downloadRdpShortcut() {{
    const tgt = currentRdpTarget();
    const a = document.createElement('a');
    a.href = '/remote/rdp?peer=' + encodeURIComponent(currentPeer) + '&addr=' + encodeURIComponent(tgt);
    a.download = 'CHIMERA_' + currentPeer + '.rdp';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setToast('⬇ Đã tải CHIMERA_' + currentPeer + '.rdp (' + tgt + ') — bấm mở để vào RDP!', 'ok');
  }}
  if ($('btnDlRdp')) $('btnDlRdp').addEventListener('click', downloadRdpShortcut);
  $('btnRdp').addEventListener('click', () => {{
    const tgt = currentRdpTarget();
    if (!isTouchDevice) {{
      downloadRdpShortcut();
      return;
    }}
    setToast('Mở Windows App → ' + tgt, 'ok');
    window.location.href = 'rdp://full%20address=s:' + encodeURIComponent(tgt);
  }});
  $('btnCopyRdp').addEventListener('click', async () => {{
    const tgt = currentRdpTarget();
    try {{ await navigator.clipboard.writeText(tgt); setToast('Đã copy ' + tgt, 'ok'); }}
    catch (_) {{ setToast('RDP: ' + tgt, ''); }}
  }});
  $('btnAutoSleep').addEventListener('click', async () => {{
    const next = !autoSleepState;
    const {{ data }} = await postJson('/v1/topology/remote-power', {{ target_peer: currentPeer, action: 'idle_guard', enable_auto_sleep: next }}, 8000);
    if (data && data.ok) {{ await refreshStatus(true); setToast('Auto-S3: ' + (next ? 'BẬT' : 'TẮT'), 'ok'); }}
    else setToast('Không đổi được Auto-S3', 'err');
  }});
  $('btnRefresh').addEventListener('click', () => {{ refreshStatus(false); refreshFleetStatuses(); }});
  $('btnReloadWin').addEventListener('click', loadWindows);
  $('btnPeekDesk').addEventListener('click', () => doPeek(0, 'Toàn màn hình'));
  $('btnRePeek').addEventListener('click', () => doPeek(lastPeekHwnd, lastPeekHwnd ? 'Cửa sổ' : 'Toàn màn hình'));
  $('btnClosePeek').addEventListener('click', () => $('peekWrap').classList.add('hidden'));
  $('btnCloseTree').addEventListener('click', () => $('uiTreeWrap').classList.add('hidden'));
  $('btnReloadInbox').addEventListener('click', loadInbox);
  $('btnClearCmd').addEventListener('click', () => {{ $('cmdInput').value = ''; $('cmdOut').textContent = ''; }});

  setInterval(() => {{
    if (document.visibilityState === 'visible' && !busy && activeTab === 'power') refreshStatus(true);
  }}, 4000);
  window.addEventListener('focus', () => {{
    if (activeTab === 'live' && liveRunning) {{
      if (!isTouchDevice) setTimeout(focusRemoteKeyboard, 10);
      if (clipSyncEnabled) pollLocalClipAndPush(false, 0);
    }}
  }});
  document.addEventListener('visibilitychange', () => {{
    if (document.visibilityState === 'visible') {{
      renderFleetStrip();
      syncPowerContextLabels();
      refreshStatus(true);
      refreshFleetStatuses();
      if (activeTab === 'live' && liveRunning) {{
        refreshStageMetrics();
        redrawLastGlFrame();
        if ((liveMode === 'h264' || liveMode === 'ws') && !liveWs) startWsStream();
        else if (liveMode === 'h264' && !(videoSession && videoSession.desktopBase) &&
            (!h264GotKey || !h264Decoder || h264Decoder.state !== 'configured')) wsSendPli();
        if (!isTouchDevice) setTimeout(focusRemoteKeyboard, 10);
        if (clipSyncEnabled) pollLocalClipAndPush(false, 0);
      }}
    }}
  }});
  renderFleetStrip();
  syncPowerContextLabels();
  refreshStatus(true);
  refreshFleetStatuses();
  installTouchProfile();
  if (bootQs.get('view') === 'only') setViewOnly(true);
  if (qsTab === 'live' && bootQs.get('paused') === '1') {{
    pausedByUser = true;
    stopLive();
    syncToolbarLabels();
  }}
  if (['power', 'live', 'win', 'drop', 'cmd'].includes(qsTab) && qsTab !== 'power') {{
    switchTab(qsTab);
  }}
}})();
</script>
</body>
</html>
"""
    return html.encode("utf-8")
