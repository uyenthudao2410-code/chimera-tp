"""Ultra-lightweight pure Win32 ctypes System Tray & Dark Control Flyout for CHIMERA-TP.

Design invariants:
- 100% Python stdlib + native Win32 DLLs (`user32`, `gdi32`, `shell32`, `kernel32`, `msimg32`, `dwmapi`).
- Zero third-party GUI/image dependencies (no PowerShell, no WinForms/.NET, no Pillow, no Tk).
- Law 7 compliant (`~1.7-2.2 MiB` WS delta in-process, `0%` idle CPU via blocking `GetMessageW`).
- Zero-Console-Popup invariant: never spawns `powershell.exe`; all helper spawns pass `CREATE_NO_WINDOW`.
- Automatic `TaskbarCreated` recovery when `explorer.exe` restarts + single-instance named Mutex.
- Works both embedded inside `ChimeraDaemon` (direct in-memory telemetry, 0 HTTP overhead) and
  standalone (`chimera-tp tray`) polling loopback `/api/pulse`.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Color Palette & Status Theme (Matched to Tquota Dark Obsidian-Slate Craft)
# ---------------------------------------------------------------------------

STATUS_THEMES: dict[str, tuple[str, str, str]] = {
    # status -> (dot_hex, ring_hex, vietnamese_label)
    "healthy": ("#10B981", "#A7F3D0", "Ổn định"),
    "degraded": ("#F59E0B", "#FDE68A", "Cảnh báo"),
    "busy": ("#3B82F6", "#BFDBFE", "Đang xử lý"),
    "stopped": ("#EF4444", "#FECACA", "Đã dừng"),
    "alert": ("#EF4444", "#FECACA", "Cảnh báo đỏ"),
    "starting": ("#64748B", "#CBD5E1", "Đang khởi tạo"),
}

PALETTE = {
    "bg": "#0F172A",
    "header_bg": "#131F36",
    "border": "#334155",
    "separator": "#243249",
    "hover_bg": "#1E293B",
    "hover_accent": "#10B981",
    "danger_hover_bg": "#2B1622",
    "danger_accent": "#F87171",
    "text_primary": "#F8FAFC",
    "text_item": "#E2E8F0",
    "text_sub": "#94A3B8",
    "text_muted": "#64748B",
    "text_disabled": "#475569",
    "text_danger": "#F87171",
    "badge_bg": "#1E293B",
    "badge_border": "#334155",
    "badge_text": "#38BDF8",
    "pill_text": "#64748B",
    "bar_track": "#1E293B",
    "accent_cyan": "#22D3EE",
    "accent_sky": "#38BDF8",
    "accent_emerald": "#10B981",
    "accent_teal": "#2DD4BF",
    "accent_amber": "#F59E0B",
    "accent_slate": "#94A3B8",
    "accent_muted": "#64748B",
    "accent_red": "#F87171",
}


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hex_to_colorref(hex_color: str) -> int:
    r, g, b = _hex_to_rgb(hex_color)
    return (b << 16) | (g << 8) | r


def truncate_tray_tip(text: str, max_len: int = 127) -> str:
    """Truncate tooltip text safely within NOTIFYICONDATAW.szTip (127 chars + NUL)."""
    clean = " ".join(str(text or "").split())
    if not clean:
        return "CHIMERA-TP"
    if len(clean) <= max_len:
        return clean
    return clean[: max(1, max_len - 3)] + "..."


# ---------------------------------------------------------------------------
# Pure-Python 2x Supersampled Anti-Aliased Software Rasterizer (0 third-party)
# ---------------------------------------------------------------------------


def _blend_px(buf: bytearray, w: int, h: int, x: int, y: int, r: int, g: int, b: int, a: float) -> None:
    if x < 0 or y < 0 or x >= w or y >= h or a <= 0.0:
        return
    if a > 1.0:
        a = 1.0
    idx = (y * w + x) * 4
    da = buf[idx + 3] / 255.0
    out_a = a + da * (1.0 - a)
    if out_a <= 1e-6:
        return
    # Stored as straight BGRA
    inv = da * (1.0 - a)
    buf[idx + 0] = min(255, int(round((b * a + buf[idx + 0] * inv) / out_a)))
    buf[idx + 1] = min(255, int(round((g * a + buf[idx + 1] * inv) / out_a)))
    buf[idx + 2] = min(255, int(round((r * a + buf[idx + 2] * inv) / out_a)))
    buf[idx + 3] = min(255, int(round(out_a * 255.0)))


def _draw_circle_aa(
    buf: bytearray,
    w: int,
    h: int,
    cx: float,
    cy: float,
    radius: float,
    rgb: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    r, g, b = rgb
    x0 = max(0, int(math.floor(cx - radius - 1.5)))
    x1 = min(w - 1, int(math.ceil(cx + radius + 1.5)))
    y0 = max(0, int(math.floor(cy - radius - 1.5)))
    y1 = min(h - 1, int(math.ceil(cy + radius + 1.5)))
    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx
            dist = math.hypot(dx, dy)
            cov = max(0.0, min(1.0, radius + 0.5 - dist))
            if cov > 0.0:
                _blend_px(buf, w, h, x, y, r, g, b, cov * alpha)


def _draw_ring_aa(
    buf: bytearray,
    w: int,
    h: int,
    cx: float,
    cy: float,
    radius: float,
    thickness: float,
    rgb: tuple[int, int, int],
    *,
    alpha: float = 1.0,
    start_deg: float = 0.0,
    sweep_deg: float = 360.0,
) -> None:
    r, g, b = rgb
    half_t = thickness * 0.5
    outer = radius + half_t
    x0 = max(0, int(math.floor(cx - outer - 1.5)))
    x1 = min(w - 1, int(math.ceil(cx + outer + 1.5)))
    y0 = max(0, int(math.floor(cy - outer - 1.5)))
    y1 = min(h - 1, int(math.ceil(cy + outer + 1.5)))
    full = sweep_deg >= 359.5
    end_deg = start_deg + sweep_deg
    # Round endcaps for open arcs
    if not full:
        for deg in (start_deg, end_deg):
            rad = math.radians(deg)
            _draw_circle_aa(
                buf,
                w,
                h,
                cx + math.cos(rad) * radius,
                cy + math.sin(rad) * radius,
                half_t,
                rgb,
                alpha=alpha,
            )
    for y in range(y0, y1 + 1):
        dy = (y + 0.5) - cy
        for x in range(x0, x1 + 1):
            dx = (x + 0.5) - cx
            dist = math.hypot(dx, dy)
            delta = abs(dist - radius)
            cov = max(0.0, min(1.0, half_t + 0.5 - delta))
            if cov <= 0.0:
                continue
            if not full:
                ang = math.degrees(math.atan2(dy, dx)) % 360.0
                rel = (ang - (start_deg % 360.0)) % 360.0
                if rel > sweep_deg:
                    continue
            _blend_px(buf, w, h, x, y, r, g, b, cov * alpha)


def _draw_line_aa(
    buf: bytearray,
    w: int,
    h: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    thickness: float,
    rgb: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    r, g, b = rgb
    half_t = thickness * 0.5
    min_x = max(0, int(math.floor(min(x0, x1) - half_t - 1.5)))
    max_x = min(w - 1, int(math.ceil(max(x0, x1) + half_t + 1.5)))
    min_y = max(0, int(math.floor(min(y0, y1) - half_t - 1.5)))
    max_y = min(h - 1, int(math.ceil(max(y0, y1) + half_t + 1.5)))
    vx = x1 - x0
    vy = y1 - y0
    seg_len2 = vx * vx + vy * vy
    for y in range(min_y, max_y + 1):
        py = y + 0.5
        for x in range(min_x, max_x + 1):
            px = x + 0.5
            if seg_len2 <= 1e-6:
                dist = math.hypot(px - x0, py - y0)
            else:
                t = max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / seg_len2))
                dist = math.hypot(px - (x0 + t * vx), py - (y0 + t * vy))
            cov = max(0.0, min(1.0, half_t + 0.5 - dist))
            if cov > 0.0:
                _blend_px(buf, w, h, x, y, r, g, b, cov * alpha)


def _draw_rect_outline_aa(
    buf: bytearray,
    w: int,
    h: int,
    x: float,
    y: float,
    rw: float,
    rh: float,
    thickness: float,
    rgb: tuple[int, int, int],
) -> None:
    _draw_line_aa(buf, w, h, x, y, x + rw, y, thickness, rgb)
    _draw_line_aa(buf, w, h, x + rw, y, x + rw, y + rh, thickness, rgb)
    _draw_line_aa(buf, w, h, x + rw, y + rh, x, y + rh, thickness, rgb)
    _draw_line_aa(buf, w, h, x, y + rh, x, y, thickness, rgb)


def _draw_triangle_aa(
    buf: bytearray,
    w: int,
    h: int,
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    rgb: tuple[int, int, int],
) -> None:
    r, g, b = rgb
    xs = (p0[0], p1[0], p2[0])
    ys = (p0[1], p1[1], p2[1])
    x0 = max(0, int(math.floor(min(xs) - 1)))
    x1 = min(w - 1, int(math.ceil(max(xs) + 1)))
    y0 = max(0, int(math.floor(min(ys) - 1)))
    y1 = min(h - 1, int(math.ceil(max(ys) + 1)))

    def _edge(ax: float, ay: float, bx: float, by: float, px: float, py: float) -> float:
        return (px - ax) * (by - ay) - (py - ay) * (bx - ax)

    area = _edge(p0[0], p0[1], p1[0], p1[1], p2[0], p2[1])
    if abs(area) < 1e-6:
        return
    sgn = 1.0 if area > 0 else -1.0
    for y in range(y0, y1 + 1):
        py = y + 0.5
        for x in range(x0, x1 + 1):
            px = x + 0.5
            e0 = _edge(p0[0], p0[1], p1[0], p1[1], px, py) * sgn
            e1 = _edge(p1[0], p1[1], p2[0], p2[1], px, py) * sgn
            e2 = _edge(p2[0], p2[1], p0[0], p0[1], px, py) * sgn
            if e0 >= 0 and e1 >= 0 and e2 >= 0:
                _blend_px(buf, w, h, x, y, r, g, b, 1.0)


def _downsample_2x_bgra(buf2x: bytearray, size: int, *, premultiply: bool = False) -> bytes:
    """Box-filter 2x supersampled straight BGRA buffer down to `size x size`."""
    w2 = size * 2
    out = bytearray(size * size * 4)
    for y in range(size):
        sy = y * 2
        for x in range(size):
            sx = x * 2
            tb = tg = tr = ta = 0.0
            for oy in (0, 1):
                row_off = (sy + oy) * w2 * 4
                for ox in (0, 1):
                    idx = row_off + (sx + ox) * 4
                    a = buf2x[idx + 3] / 255.0
                    ta += a
                    tb += buf2x[idx + 0] * a
                    tg += buf2x[idx + 1] * a
                    tr += buf2x[idx + 2] * a
            out_idx = (y * size + x) * 4
            avg_a = ta * 0.25
            if avg_a <= 1e-6:
                continue
            if premultiply:
                out[out_idx + 0] = min(255, int(round(tb * 0.25)))
                out[out_idx + 1] = min(255, int(round(tg * 0.25)))
                out[out_idx + 2] = min(255, int(round(tr * 0.25)))
                out[out_idx + 3] = min(255, int(round(avg_a * 255.0)))
            else:
                out[out_idx + 0] = min(255, int(round(tb / ta)))
                out[out_idx + 1] = min(255, int(round(tg / ta)))
                out[out_idx + 2] = min(255, int(round(tr / ta)))
                out[out_idx + 3] = min(255, int(round(avg_a * 255.0)))
    return bytes(out)


def render_chimera_icon_bgra(status: str = "healthy", size: int = 32) -> bytes:
    """Render a crisp 2x-supersampled CHIMERA sovereign emblem with status badge dot."""
    dot_hex, ring_hex, _ = STATUS_THEMES.get(status, STATUS_THEMES["starting"])
    s = size * 2
    scale = s / 64.0
    buf = bytearray(s * s * 4)

    # 1) Deep obsidian circular shield with subtle slate gradient + crisp cyan outer rim
    cx = cy = 30.0 * scale
    _draw_circle_aa(buf, s, s, cx, cy, 28.5 * scale, _hex_to_rgb("#0B1324"))
    _draw_circle_aa(buf, s, s, cx, cy - 2.0 * scale, 24.0 * scale, _hex_to_rgb("#162544"), alpha=0.55)
    _draw_ring_aa(buf, s, s, cx, cy, 27.2 * scale, 2.2 * scale, _hex_to_rgb("#0EA5E9"), alpha=0.92)

    # 2) Stylized CHIMERA open C-ring + inner emerald neural arc + radiant core node
    _draw_ring_aa(
        buf,
        s,
        s,
        cx,
        cy,
        16.8 * scale,
        5.2 * scale,
        _hex_to_rgb("#22D3EE"),
        start_deg=42.0,
        sweep_deg=276.0,
    )
    _draw_ring_aa(
        buf,
        s,
        s,
        cx,
        cy,
        10.2 * scale,
        2.6 * scale,
        _hex_to_rgb("#10B981"),
        alpha=0.90,
        start_deg=110.0,
        sweep_deg=140.0,
    )
    # Bright cyan-white core node + bridge line
    _draw_line_aa(buf, s, s, cx, cy, cx + 11.5 * scale, cy, 2.8 * scale, _hex_to_rgb("#38BDF8"), alpha=0.85)
    _draw_circle_aa(buf, s, s, cx, cy, 5.4 * scale, _hex_to_rgb("#38BDF8"), alpha=0.45)
    _draw_circle_aa(buf, s, s, cx, cy, 3.6 * scale, _hex_to_rgb("#E0F2FE"))

    # 3) High-contrast bottom-right status badge dot (Tquota-matched visual language)
    dx = 49.5 * scale
    dy = 49.5 * scale
    _draw_circle_aa(buf, s, s, dx, dy, 12.6 * scale, _hex_to_rgb("#090E1A"))
    _draw_circle_aa(buf, s, s, dx, dy, 9.2 * scale, _hex_to_rgb(dot_hex))
    _draw_ring_aa(buf, s, s, dx, dy, 9.2 * scale, 2.2 * scale, _hex_to_rgb(ring_hex))

    return _downsample_2x_bgra(buf, size, premultiply=False)


def render_menu_glyph_bgra(shape: str, hex_color: str, size: int = 16, *, premultiply: bool = True) -> bytes:
    """Render crisp 2x-supersampled 16x16 menu action vector glyphs (pure Python)."""
    s = size * 2
    scale = s / 32.0
    buf = bytearray(s * s * 4)
    rgb = _hex_to_rgb(hex_color)
    stroke = 3.0 * scale

    if shape == "dot":
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 11.5 * scale, rgb, alpha=0.25)
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 7.6 * scale, rgb)
    elif shape == "dash":
        _draw_rect_outline_aa(buf, s, s, 5 * scale, 6 * scale, 22 * scale, 18 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 5 * scale, 12 * scale, 27 * scale, 12 * scale, 2.4 * scale, rgb)
        _draw_line_aa(buf, s, s, 12 * scale, 26 * scale, 20 * scale, 26 * scale, stroke, rgb)
    elif shape == "bios":
        _draw_ring_aa(buf, s, s, 16 * scale, 16 * scale, 10.2 * scale, 2.4 * scale, rgb, start_deg=25, sweep_deg=310)
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 4.2 * scale, rgb)
        _draw_circle_aa(buf, s, s, 25 * scale, 10 * scale, 2.4 * scale, rgb)
    elif shape == "tunnel":
        # Stylized lightning / 5ms fast bridge
        _draw_line_aa(buf, s, s, 18 * scale, 5 * scale, 9 * scale, 17 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 9 * scale, 17 * scale, 17 * scale, 17 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 17 * scale, 17 * scale, 13 * scale, 27 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 13 * scale, 27 * scale, 23 * scale, 15 * scale, 2.4 * scale, rgb)
    elif shape == "trim":
        # Four-point sparkle clean glyph
        _draw_line_aa(buf, s, s, 16 * scale, 5 * scale, 16 * scale, 27 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 5 * scale, 16 * scale, 27 * scale, 16 * scale, stroke, rgb)
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 4.5 * scale, rgb)
        _draw_circle_aa(buf, s, s, 24 * scale, 8 * scale, 2.4 * scale, rgb)
    elif shape == "reload":
        _draw_ring_aa(buf, s, s, 16 * scale, 16 * scale, 9.5 * scale, stroke, rgb, start_deg=35, sweep_deg=285)
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 3.0 * scale, rgb)
    elif shape == "restart":
        _draw_ring_aa(buf, s, s, 16 * scale, 16 * scale, 9.5 * scale, stroke, rgb, start_deg=0, sweep_deg=270)
        _draw_line_aa(buf, s, s, 25.5 * scale, 16 * scale, 21.0 * scale, 11.5 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 25.5 * scale, 16 * scale, 29.0 * scale, 12.0 * scale, 2.4 * scale, rgb)
    elif shape == "play":
        _draw_triangle_aa(
            buf,
            s,
            s,
            (9.0 * scale, 6.0 * scale),
            (25.0 * scale, 16.0 * scale),
            (9.0 * scale, 26.0 * scale),
            rgb,
        )
    elif shape == "folder":
        _draw_rect_outline_aa(buf, s, s, 6 * scale, 5 * scale, 20 * scale, 22 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 10.5 * scale, 12 * scale, 21.5 * scale, 12 * scale, 2.4 * scale, rgb)
        _draw_line_aa(buf, s, s, 10.5 * scale, 17 * scale, 21.5 * scale, 17 * scale, 2.4 * scale, rgb)
        _draw_line_aa(buf, s, s, 10.5 * scale, 22 * scale, 17.5 * scale, 22 * scale, 2.4 * scale, rgb)
    elif shape == "hide":
        _draw_line_aa(buf, s, s, 7 * scale, 16 * scale, 25 * scale, 16 * scale, 3.4 * scale, rgb)
    elif shape == "exit":
        _draw_line_aa(buf, s, s, 8 * scale, 8 * scale, 24 * scale, 24 * scale, stroke, rgb)
        _draw_line_aa(buf, s, s, 24 * scale, 8 * scale, 8 * scale, 24 * scale, stroke, rgb)
    else:
        _draw_circle_aa(buf, s, s, 16 * scale, 16 * scale, 6 * scale, rgb)

    return _downsample_2x_bgra(buf, size, premultiply=premultiply)


def encode_bgra_png(bgra: bytes, width: int, height: int, *, force_opaque: bool = False) -> bytes:
    """Minimal stdlib PNG encoder (RGBA) for headless visual verification & icon inspection."""
    import struct
    import zlib

    rows = bytearray()
    stride = width * 4
    for y in range(height):
        rows.append(0)  # Filter type 0 (None)
        row = bgra[y * stride : (y + 1) * stride]
        for x in range(0, stride, 4):
            b, g, r, a = row[x], row[x + 1], row[x + 2], (255 if force_opaque else row[x + 3])
            rows.extend((r, g, b, a))

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(rows), level=6))
        + _chunk(b"IEND", b"")
    )


# ---------------------------------------------------------------------------
# Telemetry Snapshot & Menu Model (OS-Independent, 100% Unit-Testable)
# ---------------------------------------------------------------------------


@dataclass
class TrayMenuItem:
    item_id: str
    label: str
    glyph: str = ""
    color: str = "#E2E8F0"
    badge: str = ""
    kind: str = "action"  # "action" | "separator"
    danger: bool = False
    enabled: bool = True


@dataclass
class TraySnapshot:
    status: str = "starting"
    summary: str = "CHIMERA-TP · Đang khởi tạo..."
    version: str = "v18.0"
    pid: int | None = None
    ram_mb: float = 0.0
    ram_budget_mb: float = 80.0
    detail_line1: str = "Đang kết nối tới daemon..."
    detail_line2: str = "PHANTOM · Peer · Apps"
    detail_line3: str = ":9780 / :9781"
    tooltip: str = "CHIMERA-TP: Đang khởi tạo..."
    running: bool = False
    phantom_available: bool = False
    kill_switch: bool = False
    anchor_port: int = 9780
    egress_port: int = 9781
    updated_at: float = field(default_factory=time.time)
    ram_advisory_only: bool = False


@dataclass
class _RamNotifications:
    """One notification per sustained incident, independent of the displayed MiB."""

    high_since: float | None = None
    low_since: float | None = None
    last_sample: float | None = None
    last_sent: float = float("-inf")
    notified: bool = False
    alert_requests: int = 0

    def observe(self, snap: TraySnapshot, now: float, max_gap: float, cooldown: float) -> bool:
        # A menu refresh is also a poll. Count elapsed time, never UI events.
        if self.last_sample is not None and now - self.last_sample > max_gap:
            self.high_since = self.low_since = None
        self.last_sample = now
        if snap.status == "stopped":
            self.notified = False
        if snap.kill_switch or snap.ram_mb <= 0 or snap.status in ("busy", "starting", "stopped"):
            self.high_since = self.low_since = None
            return False
        if snap.status == "alert":
            self.low_since = None
            if self.high_since is None:
                self.high_since = now
            if self.notified or now - self.high_since < 10.0 or now - self.last_sent < cooldown:
                return False
            self.notified = True
            self.last_sent = now
            self.alert_requests += 1
            return True

        self.high_since = None
        # Require stable headroom before announcing recovery or rearming.
        if not self.notified or snap.ram_mb > 0.95 * snap.ram_budget_mb:
            self.low_since = None
            return False
        if self.low_since is None:
            self.low_since = now
        if now - self.low_since < 10.0:
            return False
        self.notified = False
        self.low_since = None
        return snap.status == "healthy"


def build_snapshot_from_pulse(
    pulse: dict[str, Any] | None,
    *,
    anchor_port: int = 9780,
    egress_port: int = 9781,
    pid: int | None = None,
    version: str = "18.0.0",
    transition_label: str = "",
) -> TraySnapshot:
    """Convert a `/api/pulse` or in-memory daemon dict into a clean TraySnapshot."""
    short_ver = f"v{'.'.join(str(version).split('.')[:2])}" if version else "v18.0"
    if transition_label:
        return TraySnapshot(
            status="busy",
            summary=f"CHIMERA-TP · {transition_label}",
            version=short_ver,
            pid=pid,
            ram_mb=0.0,
            ram_budget_mb=80.0,
            detail_line1=f"PID {pid or '—'} · Cổng :{anchor_port} / :{egress_port}",
            detail_line2=transition_label,
            detail_line3=f"127.0.0.1:{anchor_port}",
            tooltip=truncate_tray_tip(f"CHIMERA-TP: {transition_label} (:{anchor_port})"),
            running=True,
            phantom_available=False,
            anchor_port=anchor_port,
            egress_port=egress_port,
        )

    if not pulse or not isinstance(pulse, dict):
        return TraySnapshot(
            status="stopped",
            summary="CHIMERA-TP · Đã dừng",
            version=short_ver,
            pid=None,
            ram_mb=0.0,
            ram_budget_mb=80.0,
            detail_line1=f"Không kết nối được 127.0.0.1:{anchor_port}",
            detail_line2="Chọn Bật Chimera Daemon để khởi động lại",
            detail_line3=f"Cổng mặc định :{anchor_port} / :{egress_port}",
            tooltip=truncate_tray_tip(f"CHIMERA-TP: Đã dừng (:{anchor_port})"),
            running=False,
            phantom_available=False,
            anchor_port=anchor_port,
            egress_port=egress_port,
        )

    zw = pulse.get("zero_weight") or {}
    ram_mb = float(zw.get("daemon_ram_mb") or 0.0)
    budget_mb = float(zw.get("ram_budget_mb") or 80.0)
    # A high-water mark cannot fall until the PID exits. Show it as history.
    peak_mb = float(zw.get("daemon_peak_rss_bytes") or 0) / (1024 * 1024)
    rss_bytes = int(zw.get("daemon_rss_bytes") or 0)
    ram_high = rss_bytes >= budget_mb * 1024**2 if rss_bytes else ram_mb >= budget_mb
    http_shield = pulse.get("http_shield") or {}
    unhandled_http = int(http_shield.get("unhandled_errors") or 0) if isinstance(http_shield, dict) else 0

    ph_wrap = pulse.get("phantom") or {}
    ph_cli = ph_wrap.get("client") if isinstance(ph_wrap, dict) else None
    ph_connected = bool(isinstance(ph_cli, dict) and ph_cli.get("connected"))
    ph_rtt = float(ph_cli.get("direct_rtt_ms") or 0.0) if isinstance(ph_cli, dict) else 0.0
    ph_available = isinstance(ph_cli, dict)

    peer = pulse.get("peer") or {}
    peer_online = bool(isinstance(peer, dict) and peer.get("online"))
    peer_name = str(peer.get("node_name") or "peer") if isinstance(peer, dict) else "peer"

    plat = pulse.get("platform") or {}
    apps_online = plat.get("apps_online") or []
    apps_total = int(plat.get("apps_total") or len(apps_online) or 0)
    apps_on_count = len(apps_online) if isinstance(apps_online, list) else int(apps_online or 0)
    cpu_pct = float(plat.get("host_cpu_pct") or 0.0)
    gpu_temp = float(plat.get("gpu_temp_c") or 0.0)

    trinity = pulse.get("trinity") or {}
    kill_switch = bool(trinity.get("kill_switch", False))

    issues: list[str] = []
    if kill_switch:
        issues.append("Kill-Switch")
    if ram_high:
        issues.append(f"RAM {ram_mb:.1f}M")
    if unhandled_http > 0:
        issues.append(f"HTTP err {unhandled_http}")
    if ph_available and not ph_connected:
        issues.append("PHANTOM ngắt")
    if isinstance(peer, dict) and peer.get("node_name") and not peer_online:
        issues.append(f"{peer_name} offline")

    ram_advisory_only = not issues and ram_mb >= budget_mb * 0.9
    if ram_advisory_only:
        issues.append(f"RAM cao {ram_mb:.0f}M")
    if kill_switch or ram_high:
        status = "alert"
        summary = f"CHIMERA-TP · Cảnh báo ({', '.join(issues[:2])})"
    elif issues:
        status = "degraded"
        summary = f"CHIMERA-TP · Cảnh báo ({', '.join(issues[:2])})"
    else:
        status = "healthy"
        summary = "CHIMERA-TP · Ổn định"

    pid_txt = f"PID {pid}" if pid else f":{anchor_port}"
    detail1 = f"RAM {ram_mb:.1f} / {budget_mb:.0f} MiB · {pid_txt}"

    parts2: list[str] = []
    if ph_connected:
        parts2.append(f"PHANTOM {ph_rtt:.1f}ms" if ph_rtt > 0 else "PHANTOM OK")
    elif ph_available:
        parts2.append("PHANTOM ngắt")
    if isinstance(peer, dict) and peer.get("node_name"):
        parts2.append(f"{peer_name} {'OK' if peer_online else 'OFF'}")
    if apps_total > 0:
        parts2.append(f"{apps_on_count}/{apps_total} apps")
    detail2 = " · ".join(parts2) if parts2 else f"Đang chạy trên 127.0.0.1:{anchor_port}"

    parts3: list[str] = []
    if cpu_pct > 0:
        parts3.append(f"CPU {cpu_pct:.0f}%")
    if gpu_temp > 0:
        parts3.append(f"GPU {gpu_temp:.0f}°C")
    parts3.append(f":{anchor_port} / :{egress_port}")
    detail3 = " · ".join(parts3)

    _, _, label_vi = STATUS_THEMES.get(status, STATUS_THEMES["healthy"])
    tip_parts = [f"CHIMERA-TP: {label_vi}", f"RAM {ram_mb:.1f}/{budget_mb:.0f}M"]
    if peak_mb >= budget_mb:
        tip_parts.append(f"Đỉnh {peak_mb:.1f}M")
    if ph_connected and ph_rtt > 0:
        tip_parts.append(f"PHANTOM {ph_rtt:.1f}ms")
    if pid:
        tip_parts.append(f"PID {pid}")
    tooltip = truncate_tray_tip(" | ".join(tip_parts))

    return TraySnapshot(
        status=status,
        summary=summary,
        version=short_ver,
        pid=pid,
        ram_mb=ram_mb,
        ram_budget_mb=budget_mb,
        detail_line1=detail1,
        detail_line2=detail2,
        detail_line3=detail3,
        tooltip=tooltip,
        running=True,
        phantom_available=ph_available,
        kill_switch=kill_switch,
        ram_advisory_only=ram_advisory_only,
        anchor_port=anchor_port,
        egress_port=egress_port,
    )


def build_menu_items(snap: TraySnapshot) -> list[TrayMenuItem]:
    """Build ordered menu action rows reflecting current daemon state."""
    items: list[TrayMenuItem] = [
        TrayMenuItem(
            "dashboard",
            "Mở Mission-Control Dashboard",
            glyph="dash",
            color=PALETTE["accent_sky"],
            badge=f":{snap.anchor_port}",
            enabled=snap.running,
        ),
        TrayMenuItem(
            "bios",
            "Mở BIOS Spore & Telemetry",
            glyph="bios",
            color=PALETTE["accent_cyan"],
            badge="/bios",
            enabled=snap.running,
        ),
        TrayMenuItem(
            "phantom",
            "Kết nối lại PHANTOM Tunnel",
            glyph="tunnel",
            color=PALETTE["accent_emerald"],
            badge="5ms",
            enabled=snap.running,
        ),
        TrayMenuItem(
            "trim",
            "Dọn RAM ngay (Cryo Trim)",
            glyph="trim",
            color=PALETTE["accent_teal"],
            badge=f"<{int(snap.ram_budget_mb)}M",
            enabled=snap.running,
        ),
        TrayMenuItem(
            "hot_reload",
            "Hot-Reload Omega-Spine",
            glyph="reload",
            color=PALETTE["accent_amber"],
            badge="0-down",
            enabled=snap.running,
        ),
        TrayMenuItem("sep1", "", kind="separator"),
    ]
    if snap.running:
        items.append(
            TrayMenuItem(
                "restart",
                "Khởi động lại Chimera Daemon",
                glyph="restart",
                color=PALETTE["accent_amber"],
            )
        )
    else:
        items.append(
            TrayMenuItem(
                "start",
                "Bật Chimera Daemon",
                glyph="play",
                color=PALETTE["accent_emerald"],
            )
        )
    items.extend(
        [
            TrayMenuItem(
                "logs",
                "Mở thư mục Ops & Nhật ký",
                glyph="folder",
                color=PALETTE["accent_slate"],
            ),
            TrayMenuItem("sep2", "", kind="separator"),
            TrayMenuItem(
                "hide_tray",
                "Ẩn khay (Giữ Chimera chạy)",
                glyph="hide",
                color=PALETTE["accent_muted"],
            ),
            TrayMenuItem(
                "stop_all",
                "Dừng Chimera & Thoát",
                glyph="exit",
                color=PALETTE["accent_red"],
                danger=True,
                enabled=snap.running,
            ),
        ]
    )
    return items


# ---------------------------------------------------------------------------
# Win32 ctypes Bindings & Custom Dark Flyout Renderer (Windows Only)
# ---------------------------------------------------------------------------

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_ERASEBKGND = 0x0014
WM_ACTIVATE = 0x0006
WM_KILLFOCUS = 0x0008
WM_KEYDOWN = 0x0100
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_CONTEXTMENU = 0x007B
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_APP_REFRESH = WM_USER + 21
WM_APP_BALLOON = WM_USER + 22
WM_APP_STOP = WM_USER + 23

WA_INACTIVE = 0
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_UP = 0x26
VK_DOWN = 0x28

CS_HREDRAW = 0x0002
CS_VREDRAW = 0x0001
CS_DROPSHADOW = 0x00020000

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080

SW_HIDE = 0
SW_SHOW = 5
SW_SHOWNORMAL = 1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = wt.HWND(-1)

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_NONE = 0x00000000
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002
NIIF_ERROR = 0x00000003

DIB_RGB_COLORS = 0
BI_RGB = 0
SRCCOPY = 0x00CC0020
TRANSPARENT = 1
CLEARTYPE_QUALITY = 5
FW_NORMAL = 400
FW_SEMIBOLD = 600
FW_BOLD = 700
DEFAULT_CHARSET = 1
OUT_DEFAULT_PRECIS = 0
CLIP_DEFAULT_PRECIS = 0
DEFAULT_PITCH = 0
PS_SOLID = 0
NULL_PEN = 8
DT_LEFT = 0x00000000
DT_RIGHT = 0x00000002
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
DT_END_ELLIPSIS = 0x00008000
DT_NOPREFIX = 0x00000800

TME_LEAVE = 0x00000002
MONITOR_DEFAULTTONEAREST = 2
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
IDC_ARROW = 32512
IDC_HAND = 32649
ERROR_ALREADY_EXISTS = 183


if os.name == "nt":
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.UINT),
            ("style", wt.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HBRUSH),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
            ("hIconSm", wt.HICON),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("hWnd", wt.HWND),
            ("uID", wt.UINT),
            ("uFlags", wt.UINT),
            ("uCallbackMessage", wt.UINT),
            ("hIcon", wt.HICON),
            ("szTip", wt.WCHAR * 128),
            ("dwState", wt.DWORD),
            ("dwStateMask", wt.DWORD),
            ("szInfo", wt.WCHAR * 256),
            ("uTimeoutOrVersion", wt.UINT),
            ("szInfoTitle", wt.WCHAR * 64),
            ("dwInfoFlags", wt.DWORD),
            ("guidItem", _GUID),
            ("hBalloonIcon", wt.HICON),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD),
            ("biWidth", wt.LONG),
            ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD),
            ("biBitCount", wt.WORD),
            ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD),
            ("biXPelsPerMeter", wt.LONG),
            ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD),
            ("biClrImportant", wt.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    class _ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wt.BOOL),
            ("xHotspot", wt.DWORD),
            ("yHotspot", wt.DWORD),
            ("hbmMask", wt.HBITMAP),
            ("hbmColor", wt.HBITMAP),
        ]

    class _PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wt.HDC),
            ("fErase", wt.BOOL),
            ("rcPaint", wt.RECT),
            ("fRestore", wt.BOOL),
            ("fIncUpdate", wt.BOOL),
            ("rgbReserved", ctypes.c_byte * 32),
        ]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class _TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("hwndTrack", wt.HWND),
            ("dwHoverTime", wt.DWORD),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
        ]

    class _Win32Api:
        """Lazily bound Win32 DLL functions with explicit 64-bit-safe argtypes/restype."""

        def __init__(self) -> None:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._msimg32: Any = None
            self._dwmapi: Any = None
            self._dwmapi_checked = False
            self._bind()

        @property
        def msimg32(self) -> Any:
            if self._msimg32 is None:
                m = ctypes.WinDLL("msimg32", use_last_error=True)
                m.AlphaBlend.argtypes = [
                    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    _BLENDFUNCTION,
                ]
                m.AlphaBlend.restype = wt.BOOL
                self._msimg32 = m
            return self._msimg32

        @property
        def dwmapi(self) -> Any:
            if not self._dwmapi_checked:
                self._dwmapi_checked = True
                try:
                    d = ctypes.WinDLL("dwmapi", use_last_error=True)
                    if hasattr(d, "DwmSetWindowAttribute"):
                        d.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, wt.LPVOID, wt.DWORD]
                        d.DwmSetWindowAttribute.restype = ctypes.c_long
                    self._dwmapi = d
                except OSError:
                    self._dwmapi = None
            return self._dwmapi

        def _bind(self) -> None:
            u = self.user32
            g = self.gdi32
            s = self.shell32
            k = self.kernel32

            k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
            k.GetModuleHandleW.restype = wt.HMODULE
            k.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
            k.CreateMutexW.restype = wt.HANDLE
            k.ReleaseMutex.argtypes = [wt.HANDLE]
            k.ReleaseMutex.restype = wt.BOOL
            k.CloseHandle.argtypes = [wt.HANDLE]
            k.CloseHandle.restype = wt.BOOL

            u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
            u.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
            u.RegisterClassExW.restype = wt.ATOM
            u.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
            u.UnregisterClassW.restype = wt.BOOL
            u.CreateWindowExW.argtypes = [
                wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
            ]
            u.CreateWindowExW.restype = wt.HWND
            u.DestroyWindow.argtypes = [wt.HWND]
            u.DestroyWindow.restype = wt.BOOL
            u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
            u.FindWindowW.restype = wt.HWND
            u.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
            u.RegisterWindowMessageW.restype = wt.UINT
            u.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
            u.GetMessageW.restype = wt.BOOL
            u.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
            u.TranslateMessage.restype = wt.BOOL
            u.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
            u.DispatchMessageW.restype = ctypes.c_ssize_t
            u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            u.PostMessageW.restype = wt.BOOL
            u.PostQuitMessage.argtypes = [ctypes.c_int]
            u.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
            u.SetTimer.restype = ctypes.c_size_t
            u.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
            u.KillTimer.restype = wt.BOOL
            u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
            u.ShowWindow.restype = wt.BOOL
            u.IsWindowVisible.argtypes = [wt.HWND]
            u.IsWindowVisible.restype = wt.BOOL
            u.SetForegroundWindow.argtypes = [wt.HWND]
            u.SetForegroundWindow.restype = wt.BOOL
            u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
            u.SetWindowPos.restype = wt.BOOL
            u.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
            u.InvalidateRect.restype = wt.BOOL
            u.UpdateWindow.argtypes = [wt.HWND]
            u.UpdateWindow.restype = wt.BOOL
            u.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u.BeginPaint.restype = wt.HDC
            u.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u.EndPaint.restype = wt.BOOL
            u.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
            u.GetCursorPos.restype = wt.BOOL
            u.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
            u.MonitorFromPoint.restype = wt.HANDLE
            u.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
            u.GetMonitorInfoW.restype = wt.BOOL
            u.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
            u.TrackMouseEvent.restype = wt.BOOL
            u.LoadCursorW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
            u.LoadCursorW.restype = wt.HANDLE
            u.SetCursor.argtypes = [wt.HANDLE]
            u.SetCursor.restype = wt.HANDLE
            u.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
            u.CreateIconIndirect.restype = wt.HICON
            u.DestroyIcon.argtypes = [wt.HICON]
            u.DestroyIcon.restype = wt.BOOL
            u.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
            u.FillRect.restype = ctypes.c_int
            u.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]
            u.DrawTextW.restype = ctypes.c_int
            if hasattr(u, "GetDpiForWindow"):
                u.GetDpiForWindow.argtypes = [wt.HWND]
                u.GetDpiForWindow.restype = wt.UINT

            s.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
            s.Shell_NotifyIconW.restype = wt.BOOL

            g.CreateCompatibleDC.argtypes = [wt.HDC]
            g.CreateCompatibleDC.restype = wt.HDC
            g.DeleteDC.argtypes = [wt.HDC]
            g.DeleteDC.restype = wt.BOOL
            g.CreateDIBSection.argtypes = [
                wt.HDC, ctypes.POINTER(_BITMAPINFO), wt.UINT,
                ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
            ]
            g.CreateDIBSection.restype = wt.HBITMAP
            g.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, wt.LPVOID]
            g.CreateBitmap.restype = wt.HBITMAP
            g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
            g.SelectObject.restype = wt.HGDIOBJ
            g.DeleteObject.argtypes = [wt.HGDIOBJ]
            g.DeleteObject.restype = wt.BOOL
            g.CreateSolidBrush.argtypes = [wt.DWORD]
            g.CreateSolidBrush.restype = wt.HBRUSH
            g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.DWORD]
            g.CreatePen.restype = wt.HPEN
            g.GetStockObject.argtypes = [ctypes.c_int]
            g.GetStockObject.restype = wt.HGDIOBJ
            g.RoundRect.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            g.RoundRect.restype = wt.BOOL
            g.MoveToEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, wt.LPVOID]
            g.MoveToEx.restype = wt.BOOL
            g.LineTo.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
            g.LineTo.restype = wt.BOOL
            g.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
            g.SetBkMode.restype = ctypes.c_int
            g.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
            g.SetTextColor.restype = wt.DWORD
            g.BitBlt.argtypes = [
                wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
            ]
            g.BitBlt.restype = wt.BOOL
            g.CreateFontW.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR,
            ]
            g.CreateFontW.restype = wt.HFONT

        def create_hicon_from_bgra(self, bgra: bytes, size: int = 32) -> wt.HICON:
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = size
            bmi.bmiHeader.biHeight = -size  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbm_color = self.gdi32.CreateDIBSection(None, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if not hbm_color or not bits.value:
                return None
            ctypes.memmove(bits.value, bgra, len(bgra))
            mask_bytes = bytes(((size + 15) // 16) * 2 * size)
            hbm_mask = self.gdi32.CreateBitmap(size, size, 1, 1, mask_bytes)
            ii = _ICONINFO()
            ii.fIcon = 1
            ii.hbmMask = hbm_mask
            ii.hbmColor = hbm_color
            hicon = self.user32.CreateIconIndirect(ctypes.byref(ii))
            self.gdi32.DeleteObject(hbm_color)
            if hbm_mask:
                self.gdi32.DeleteObject(hbm_mask)
            return hicon

        def create_dib_from_bgra(self, bgra: bytes, width: int, height: int) -> tuple[wt.HBITMAP, ctypes.c_void_p]:
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbm = self.gdi32.CreateDIBSection(None, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if hbm and bits.value and bgra:
                ctypes.memmove(bits.value, bgra, len(bgra))
            return hbm, bits


    class _PopupRenderer:
        """Double-buffered GDI renderer for the sleek dark CHIMERA control flyout card."""

        def __init__(self, api: _Win32Api, dpi_scale: float = 1.0) -> None:
            self.api = api
            self.scale = max(1.0, min(2.5, float(dpi_scale)))
            self._fonts: dict[str, wt.HFONT] = {}
            self._glyph_bmps: dict[tuple[str, str, int], wt.HBITMAP] = {}
            self._init_fonts()

        def s(self, px: float) -> int:
            return max(1, int(round(px * self.scale)))

        def _init_fonts(self) -> None:
            g = self.api.gdi32
            specs = {
                "title": (-self.s(14.5), FW_SEMIBOLD, "Segoe UI Semibold"),
                "badge": (-self.s(10.5), FW_SEMIBOLD, "Segoe UI Semibold"),
                "sub": (-self.s(11.5), FW_NORMAL, "Segoe UI"),
                "sub_bold": (-self.s(11.5), FW_SEMIBOLD, "Segoe UI Semibold"),
                "micro": (-self.s(10.5), FW_NORMAL, "Segoe UI"),
                "item": (-self.s(13.0), FW_NORMAL, "Segoe UI"),
                "item_bold": (-self.s(13.0), FW_SEMIBOLD, "Segoe UI Semibold"),
                "pill": (-self.s(10.5), FW_NORMAL, "Consolas"),
            }
            for key, (height, weight, face) in specs.items():
                self._fonts[key] = g.CreateFontW(
                    height, 0, 0, 0, weight, 0, 0, 0,
                    DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                    CLEARTYPE_QUALITY, DEFAULT_PITCH, face,
                )

        def _get_glyph_bmp(self, shape: str, color_hex: str, size: int) -> wt.HBITMAP:
            key = (shape, color_hex, size)
            bmp = self._glyph_bmps.get(key)
            if bmp:
                return bmp
            bgra = render_menu_glyph_bgra(shape, color_hex, size=size, premultiply=True)
            hbm, _ = self.api.create_dib_from_bgra(bgra, size, size)
            self._glyph_bmps[key] = hbm
            return hbm

        def compute_layout(self, items: list[TrayMenuItem]) -> tuple[int, int, int, list[tuple[int, int, int]]]:
            """Return (width, height, header_h, [(item_index, top_y, bottom_y), ...])."""
            width = self.s(334)
            header_h = self.s(98)
            y = header_h + self.s(6)
            rects: list[tuple[int, int, int]] = []
            for idx, it in enumerate(items):
                if it.kind == "separator":
                    h = self.s(11)
                    rects.append((idx, y, y + h))
                    y += h
                else:
                    h = self.s(33)
                    rects.append((idx, y, y + h))
                    y += h
            total_h = y + self.s(8)
            return width, total_h, header_h, rects

        def _fill_rect(self, hdc: wt.HDC, x0: int, y0: int, x1: int, y1: int, color_hex: str) -> None:
            br = self.api.gdi32.CreateSolidBrush(_hex_to_colorref(color_hex))
            rc = wt.RECT(x0, y0, x1, y1)
            self.api.user32.FillRect(hdc, ctypes.byref(rc), br)
            self.api.gdi32.DeleteObject(br)

        def _fill_round_rect(
            self,
            hdc: wt.HDC,
            x0: int,
            y0: int,
            x1: int,
            y1: int,
            radius: int,
            fill_hex: str,
            border_hex: str | None = None,
        ) -> None:
            g = self.api.gdi32
            br = g.CreateSolidBrush(_hex_to_colorref(fill_hex))
            pen = g.CreatePen(PS_SOLID, 1, _hex_to_colorref(border_hex)) if border_hex else g.GetStockObject(NULL_PEN)
            old_br = g.SelectObject(hdc, br)
            old_pen = g.SelectObject(hdc, pen)
            g.RoundRect(hdc, x0, y0, x1, y1, radius * 2, radius * 2)
            g.SelectObject(hdc, old_br)
            g.SelectObject(hdc, old_pen)
            g.DeleteObject(br)
            if border_hex:
                g.DeleteObject(pen)

        def _draw_text(
            self,
            hdc: wt.HDC,
            text: str,
            x0: int,
            y0: int,
            x1: int,
            y1: int,
            font_key: str,
            color_hex: str,
            flags: int = DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX,
        ) -> None:
            g = self.api.gdi32
            old_f = g.SelectObject(hdc, self._fonts[font_key])
            g.SetBkMode(hdc, TRANSPARENT)
            g.SetTextColor(hdc, _hex_to_colorref(color_hex))
            rc = wt.RECT(x0, y0, x1, y1)
            self.api.user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), flags)
            g.SelectObject(hdc, old_f)

        def _blit_glyph(self, dst_dc: wt.HDC, shape: str, color_hex: str, x: int, y: int, size: int) -> None:
            hbm = self._get_glyph_bmp(shape, color_hex, size)
            if not hbm:
                return
            g = self.api.gdi32
            src_dc = g.CreateCompatibleDC(dst_dc)
            old = g.SelectObject(src_dc, hbm)
            bf = _BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            self.api.msimg32.AlphaBlend(dst_dc, x, y, size, size, src_dc, 0, 0, size, size, bf)
            g.SelectObject(src_dc, old)
            g.DeleteDC(src_dc)

        def render_to_dib(
            self,
            snap: TraySnapshot,
            items: list[TrayMenuItem],
            hover_index: int = -1,
        ) -> tuple[wt.HBITMAP, ctypes.c_void_p, int, int]:
            """Render full dark control flyout into a 32-bit top-down DIB."""
            width, height, header_h, rects = self.compute_layout(items)
            hbm, bits = self.api.create_dib_from_bgra(b"", width, height)
            mem_dc = self.api.gdi32.CreateCompatibleDC(None)
            old_bm = self.api.gdi32.SelectObject(mem_dc, hbm)
            try:
                self._paint(mem_dc, snap, items, hover_index, width, height, header_h, rects)
            finally:
                self.api.gdi32.SelectObject(mem_dc, old_bm)
                self.api.gdi32.DeleteDC(mem_dc)
            return hbm, bits, width, height

        def _paint(
            self,
            hdc: wt.HDC,
            snap: TraySnapshot,
            items: list[TrayMenuItem],
            hover_index: int,
            width: int,
            height: int,
            header_h: int,
            rects: list[tuple[int, int, int]],
        ) -> None:
            g = self.api.gdi32
            # 1) Main obsidian-slate background
            self._fill_rect(hdc, 0, 0, width, height, PALETTE["bg"])

            # 2) Sleek Header Card with 2px dual-tone top accent stripe (cyan -> emerald)
            self._fill_rect(hdc, 1, 1, width - 1, header_h, PALETTE["header_bg"])
            dot_hex, _, _ = STATUS_THEMES.get(snap.status, STATUS_THEMES["starting"])
            mid_x = width // 2
            self._fill_rect(hdc, 1, 1, mid_x, self.s(3), PALETTE["accent_cyan"])
            self._fill_rect(hdc, mid_x, 1, width - 1, self.s(3), dot_hex)

            # Header Row 1: Status orb + title + version pill
            orb_sz = self.s(16)
            self._blit_glyph(hdc, "dot", dot_hex, self.s(13), self.s(13), orb_sz)
            ver_w = self.s(46)
            ver_x0 = width - self.s(14) - ver_w
            self._fill_round_rect(
                hdc, ver_x0, self.s(12), ver_x0 + ver_w, self.s(30),
                self.s(4), PALETTE["badge_bg"], PALETTE["badge_border"],
            )
            self._draw_text(
                hdc, snap.version, ver_x0, self.s(12), ver_x0 + ver_w, self.s(30),
                "badge", PALETTE["badge_text"],
                DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
            )
            self._draw_text(
                hdc, snap.summary, self.s(34), self.s(11), ver_x0 - self.s(8), self.s(31),
                "title", PALETTE["text_primary"],
            )

            # Header Row 2: Live RAM label + inline visual Law 7 budget bar
            ram_ratio = 0.0
            if snap.ram_budget_mb > 0 and snap.running:
                ram_ratio = max(0.0, min(1.0, snap.ram_mb / snap.ram_budget_mb))
            bar_color = (
                PALETTE["accent_red"]
                if ram_ratio >= 0.90
                else (PALETTE["accent_amber"] if ram_ratio >= 0.75 else PALETTE["accent_emerald"])
            )
            bar_w = self.s(88)
            bar_h = self.s(7)
            bar_x0 = width - self.s(14) - bar_w
            bar_y0 = self.s(42)
            self._draw_text(
                hdc, snap.detail_line1, self.s(15), self.s(36), bar_x0 - self.s(8), self.s(54),
                "sub_bold", PALETTE["text_item"] if snap.running else PALETTE["text_sub"],
            )
            self._fill_round_rect(
                hdc, bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + bar_h, self.s(2), PALETTE["bar_track"]
            )
            if ram_ratio > 0.01:
                fill_w = max(self.s(6), int(round(bar_w * ram_ratio)))
                self._fill_round_rect(
                    hdc, bar_x0, bar_y0, bar_x0 + fill_w, bar_y0 + bar_h, self.s(2), bar_color
                )

            # Header Row 3 & 4: Mesh / PHANTOM / Host telemetry
            self._draw_text(
                hdc, snap.detail_line2, self.s(15), self.s(56), width - self.s(14), self.s(73),
                "sub", PALETTE["text_sub"],
            )
            self._draw_text(
                hdc, snap.detail_line3, self.s(15), self.s(73), width - self.s(14), self.s(90),
                "micro", PALETTE["text_muted"],
            )

            # Header bottom divider
            self._fill_rect(hdc, 1, header_h, width - 1, header_h + 1, PALETTE["separator"])

            # 3) Action Items
            glyph_sz = self.s(16)
            for idx, y0, y1 in rects:
                it = items[idx]
                if it.kind == "separator":
                    mid_y = (y0 + y1) // 2
                    self._fill_rect(hdc, self.s(12), mid_y, width - self.s(12), mid_y + 1, PALETTE["separator"])
                    continue

                is_hover = idx == hover_index and it.enabled
                if is_hover:
                    bg_h = PALETTE["danger_hover_bg"] if it.danger else PALETTE["hover_bg"]
                    acc_h = PALETTE["danger_accent"] if it.danger else PALETTE["hover_accent"]
                    self._fill_round_rect(
                        hdc, self.s(7), y0 + self.s(1), width - self.s(7), y1 - self.s(1), self.s(5), bg_h
                    )
                    self._fill_rect(
                        hdc, self.s(8), y0 + self.s(6), self.s(11), y1 - self.s(6), acc_h
                    )

                icon_color = it.color if it.enabled else PALETTE["text_disabled"]
                if it.glyph:
                    gx = self.s(17)
                    gy = y0 + (y1 - y0 - glyph_sz) // 2
                    self._blit_glyph(hdc, it.glyph, icon_color, gx, gy, glyph_sz)

                right_x = width - self.s(15)
                if it.badge:
                    badge_w = self.s(48)
                    bx0 = right_x - badge_w
                    self._draw_text(
                        hdc, it.badge, bx0, y0, right_x, y1, "pill",
                        PALETTE["text_sub"] if is_hover else PALETTE["pill_text"],
                        DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
                    )
                    text_right = bx0 - self.s(6)
                else:
                    text_right = right_x

                if not it.enabled:
                    txt_color = PALETTE["text_disabled"]
                elif it.danger:
                    txt_color = PALETTE["text_danger"]
                elif is_hover:
                    txt_color = PALETTE["text_primary"]
                else:
                    txt_color = PALETTE["text_item"]

                self._draw_text(
                    hdc, it.label, self.s(42), y0, text_right, y1,
                    "item_bold" if (is_hover or it.danger) else "item",
                    txt_color,
                )

            # 4) Outer 1px crisp slate border
            pen = g.CreatePen(PS_SOLID, 1, _hex_to_colorref(PALETTE["border"]))
            old_p = g.SelectObject(hdc, pen)
            g.MoveToEx(hdc, 0, 0, None)
            g.LineTo(hdc, width - 1, 0)
            g.LineTo(hdc, width - 1, height - 1)
            g.LineTo(hdc, 0, height - 1)
            g.LineTo(hdc, 0, 0)
            g.SelectObject(hdc, old_p)
            g.DeleteObject(pen)

        def close(self) -> None:
            g = self.api.gdi32
            for hf in self._fonts.values():
                if hf:
                    g.DeleteObject(hf)
            self._fonts.clear()
            for hb in self._glyph_bmps.values():
                if hb:
                    g.DeleteObject(hb)
            self._glyph_bmps.clear()


def render_preview_png(
    output_path: Path | str,
    snap: TraySnapshot | None = None,
    *,
    hover_index: int = 0,
    dpi_scale: float = 1.0,
) -> dict[str, Any]:
    """Render a crisp PNG preview of the CHIMERA tray control flyout + 5 status tray icons."""
    if snap is None:
        snap = TraySnapshot(
            status="healthy",
            summary="CHIMERA-TP · Ổn định",
            version="v18.0",
            pid=os.getpid(),
            ram_mb=26.4,
            ram_budget_mb=80.0,
            detail_line1=f"RAM 26.4 / 80 MiB · PID {os.getpid()}",
            detail_line2="PHANTOM 6.4ms · svhome OK · 9/11 apps",
            detail_line3="CPU 32% · GPU 49°C · :9780 / :9781",
            tooltip="CHIMERA-TP: Ổn định | RAM 26.4/80M",
            running=True,
            phantom_available=True,
        )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    # Always render a strip of the 5 status 32x32 icons alongside the flyout if on Windows
    if os.name == "nt":
        api = _Win32Api()
        renderer = _PopupRenderer(api, dpi_scale=dpi_scale)
        items = build_menu_items(snap)
        hbm, bits, w, h = renderer.render_to_dib(snap, items, hover_index=hover_index)
        try:
            menu_bgra = ctypes.string_at(bits.value, w * h * 4)
        finally:
            api.gdi32.DeleteObject(hbm)
            renderer.close()

        # Compose showcase canvas: dark backdrop + flyout + 5 tray status icons along bottom
        pad = 16
        icon_strip_h = 56
        cw = w + pad * 2
        ch = h + pad * 2 + icon_strip_h
        canvas = bytearray(cw * ch * 4)
        bg_r, bg_g, bg_b = _hex_to_rgb("#070B14")
        for i in range(0, len(canvas), 4):
            canvas[i] = bg_b
            canvas[i + 1] = bg_g
            canvas[i + 2] = bg_r
            canvas[i + 3] = 255

        # Copy popup card onto canvas
        for y in range(h):
            dst_off = ((y + pad) * cw + pad) * 4
            src_off = y * w * 4
            for x in range(0, w * 4, 4):
                canvas[dst_off + x + 0] = menu_bgra[src_off + x + 0]
                canvas[dst_off + x + 1] = menu_bgra[src_off + x + 1]
                canvas[dst_off + x + 2] = menu_bgra[src_off + x + 2]
                canvas[dst_off + x + 3] = 255

        # Stamp the 5 status tray icons (32x32) neatly centered under the popup
        statuses = ("healthy", "degraded", "busy", "alert", "starting")
        ic_sz = 32
        gap = 20
        total_ic_w = len(statuses) * ic_sz + (len(statuses) - 1) * gap
        start_x = (cw - total_ic_w) // 2
        start_y = pad + h + 14
        for idx, st in enumerate(statuses):
            ic_bgra = render_chimera_icon_bgra(st, size=ic_sz)
            ox = start_x + idx * (ic_sz + gap)
            for iy in range(ic_sz):
                for ix in range(ic_sz):
                    si = (iy * ic_sz + ix) * 4
                    a = ic_bgra[si + 3] / 255.0
                    if a <= 0:
                        continue
                    di = ((start_y + iy) * cw + (ox + ix)) * 4
                    canvas[di + 0] = int(ic_bgra[si + 0] * a + canvas[di + 0] * (1.0 - a))
                    canvas[di + 1] = int(ic_bgra[si + 1] * a + canvas[di + 1] * (1.0 - a))
                    canvas[di + 2] = int(ic_bgra[si + 2] * a + canvas[di + 2] * (1.0 - a))
                    canvas[di + 3] = 255

        png = encode_bgra_png(bytes(canvas), cw, ch, force_opaque=True)
        out.write_bytes(png)
        return {"ok": True, "path": str(out), "width": cw, "height": ch, "bytes": len(png)}

    # Non-Windows fallback: export the 5 status icons strip
    statuses = ("healthy", "degraded", "busy", "alert", "starting")
    ic_sz = 32
    cw = len(statuses) * (ic_sz + 8) + 8
    ch = ic_sz + 16
    canvas = bytearray(cw * ch * 4)
    for idx, st in enumerate(statuses):
        ic_bgra = render_chimera_icon_bgra(st, size=ic_sz)
        ox = 8 + idx * (ic_sz + 8)
        for iy in range(ic_sz):
            for ix in range(ic_sz):
                si = (iy * ic_sz + ix) * 4
                di = ((8 + iy) * cw + (ox + ix)) * 4
                canvas[di : di + 4] = ic_bgra[si : si + 4]
    png = encode_bgra_png(bytes(canvas), cw, ch, force_opaque=False)
    out.write_bytes(png)
    return {"ok": True, "path": str(out), "width": cw, "height": ch, "bytes": len(png)}


# ---------------------------------------------------------------------------
# Live Telemetry Providers & Action Executors (Embedded & Standalone)
# ---------------------------------------------------------------------------


def _win_creationflags(*, detached: bool = False) -> int:
    if os.name != "nt":
        return 0
    flags = 0x08000000  # CREATE_NO_WINDOW
    if detached:
        flags |= 0x00000008  # DETACHED_PROCESS
        flags |= 0x00000200  # CREATE_NEW_PROCESS_GROUP
    return flags


def _preferred_pythonw() -> str:
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def _open_path_or_url(target: str) -> bool:
    try:
        if os.name == "nt" and hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
    except Exception:
        return False
    return False


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, timeout: float = 3.0) -> tuple[bool, Any]:
    import json
    import urllib.request

    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        return False, {"error": str(exc)}


def _spawn_detached_daemon_restart(
    *,
    wait_pid: int | None,
    ops_dir: Path | None,
    bind: str = "",
    no_seed: bool = False,
    scheduled_tasks: tuple[str, ...] = ("ChimeraHyperDashboard", "ChimeraTP-Daemon"),
) -> None:
    """Spawn a tiny detached pythonw helper that waits for old PID exit, then restarts daemon.

    Strictly obeys Zero-Console-Popup invariant (CREATE_NO_WINDOW, zero shell popup).
    """
    import subprocess

    pyw = _preferred_pythonw()
    daemon_cmd = [pyw, "-m", "chimera_tp", "daemon"]
    if ops_dir:
        daemon_cmd.extend(["--ops-dir", str(ops_dir)])
    if bind:
        daemon_cmd.extend(["--bind", bind])
    if no_seed:
        daemon_cmd.append("--no-seed")

    helper = (
        "import ctypes, os, subprocess, time\n"
        f"wait_pid = {int(wait_pid or 0)}\n"
        f"task_names = {list(scheduled_tasks)!r}\n"
        f"cmd = {daemon_cmd!r}\n"
        "flags = 0x08000000\n"
        "if wait_pid > 0:\n"
        "    k32 = ctypes.WinDLL('kernel32')\n"
        "    h = k32.OpenProcess(0x00100000, False, wait_pid)\n"
        "    if h:\n"
        "        k32.WaitForSingleObject(h, 12000)\n"
        "        k32.CloseHandle(h)\n"
        "    else:\n"
        "        time.sleep(0.8)\n"
        "time.sleep(0.35)\n"
        "started = False\n"
        "for tn in task_names:\n"
        "    if not tn:\n"
        "        continue\n"
        "    try:\n"
        "        q = subprocess.run(['schtasks.exe', '/Query', '/TN', tn], capture_output=True, timeout=5, creationflags=flags)\n"
        "        if q.returncode == 0:\n"
        "            r = subprocess.run(['schtasks.exe', '/Run', '/TN', tn], capture_output=True, timeout=6, creationflags=flags)\n"
        "            if r.returncode == 0:\n"
        "                started = True\n"
        "                break\n"
        "    except Exception:\n"
        "        pass\n"
        "if not started:\n"
        "    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags | 0x00000208)\n"
    )
    subprocess.Popen(
        [pyw, "-I", "-B", "-S", "-c", helper],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_win_creationflags(detached=True),
    )


def collect_daemon_snapshot(
    daemon: Any,
    *,
    version: str = "18.0.0",
    transition_label: str = "",
) -> TraySnapshot:
    """Read live daemon state directly in-memory (0 HTTP sockets, 0 subprocesses)."""
    from ..autopilot import get_zero_weight_status

    anchor_port = int(getattr(daemon, "http_addr", ("127.0.0.1", 9780))[1] or 9780)
    egress_port = int(getattr(getattr(daemon, "config", None), "egress_proxy_port", 9781) or 9781)
    if transition_label:
        return build_snapshot_from_pulse(
            None,
            anchor_port=anchor_port,
            egress_port=egress_port,
            pid=os.getpid(),
            version=version,
            transition_label=transition_label,
        )

    pulse: dict[str, Any] = {}
    try:
        pulse["zero_weight"] = get_zero_weight_status()
    except Exception:
        pulse["zero_weight"] = {}
    try:
        pulse["phantom"] = daemon.phantom_status()
    except Exception:
        pulse["phantom"] = {}
    try:
        pulse["peer"] = daemon.get_cached_peer_health()
    except Exception:
        pulse["peer"] = {}
    try:
        pulse["trinity"] = daemon.trinity.pulse_summary()
    except Exception:
        pulse["trinity"] = {}
    try:
        # A full dashboard refresh may block the Win32 thread on peer or GPU probes.
        pulse["platform"] = daemon.platform.tray_summary()
    except Exception:
        pulse["platform"] = {}

    return build_snapshot_from_pulse(
        pulse,
        anchor_port=anchor_port,
        egress_port=egress_port,
        pid=os.getpid(),
        version=version,
    )


# ---------------------------------------------------------------------------
# Main Win32 Tray Controller (Embedded Daemon Thread OR Standalone Process)
# ---------------------------------------------------------------------------


class ChimeraTrayController:
    """Ultra-lightweight pure Win32 ctypes tray icon + dark control flyout."""

    def __init__(
        self,
        *,
        daemon: Any = None,
        anchor_url: str = "http://127.0.0.1:9780",
        ops_dir: Path | None = None,
        on_stop_daemon: Callable[[], None] | None = None,
        bind: str = "",
        no_seed: bool = False,
        notify_ready: bool = False,
        poll_interval_ms: int = 5000,
    ) -> None:
        self.daemon = daemon
        self.anchor_url = anchor_url.rstrip("/")
        self.ops_dir = Path(ops_dir) if ops_dir else (getattr(daemon, "ops_dir", None) or Path.home() / ".chimera_ops")
        self.on_stop_daemon = on_stop_daemon
        self.bind = bind
        self.no_seed = no_seed
        self.notify_ready = notify_ready
        self.poll_interval_ms = max(1500, int(poll_interval_ms))

        self._version = self._resolve_version()
        self._anchor_port = self._extract_port(self.anchor_url, 9780)
        self._egress_port = 9781
        if daemon is not None:
            self._anchor_port = int(getattr(daemon, "http_addr", ("127.0.0.1", 9780))[1] or 9780)
            self._egress_port = int(getattr(getattr(daemon, "config", None), "egress_proxy_port", 9781) or 9781)
            self.anchor_url = f"http://127.0.0.1:{self._anchor_port}"

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False
        self._transition_label = ""
        self._transition_until = 0.0
        self._last_status = "starting"
        self._last_tip = ""
        self._first_notify_done = not notify_ready
        self._last_balloon: tuple[str, str, int] | None = None
        self._balloon_cooldown_s = 600.0
        self._last_balloon_at: dict[str, float] = {}
        self._ram_notifications = _RamNotifications()
        self._tray_started_at: float | None = None
        self._kill_active = False
        self._ram_advisory = False

        self._snap = TraySnapshot(
            anchor_port=self._anchor_port,
            egress_port=self._egress_port,
            version=f"v{'.'.join(self._version.split('.')[:2])}",
        )
        self._items: list[TrayMenuItem] = build_menu_items(self._snap)
        self._item_rects: list[tuple[int, int, int]] = []
        self._hover_idx = -1
        self._tracking_mouse = False

        # Win32 handles (created & destroyed strictly on the tray UI thread)
        self._api: Any = None
        self._renderer: Any = None
        self._mutex: Any = None
        self._hwnd_tray: Any = None
        self._hwnd_popup: Any = None
        self._icons: dict[str, Any] = {}
        self._icon_added = False
        self._taskbar_created_msg = 0
        self._wndproc_tray: Any = None
        self._wndproc_popup: Any = None
        self._cls_tray = f"ChimeraTrayHost_{os.getpid()}_{id(self) & 0xFFFF:x}"
        self._cls_popup = f"ChimeraTrayPopup_{os.getpid()}_{id(self) & 0xFFFF:x}"

    @staticmethod
    def _resolve_version() -> str:
        try:
            from .. import __version__

            return str(__version__)
        except Exception:
            return "18.0.0"

    @staticmethod
    def _extract_port(url: str, default: int) -> int:
        try:
            host_port = url.split("://", 1)[-1].split("/", 1)[0]
            if ":" in host_port:
                return int(host_port.rsplit(":", 1)[1])
        except Exception:
            pass
        return default

    @property
    def active(self) -> bool:
        return self._active

    def start(self, *, blocking: bool = False) -> bool:
        """Start the tray UI thread (or run blocking for standalone `chimera-tp tray`)."""
        if os.name != "nt":
            return False
        if blocking:
            self._run_loop()
            return True
        if self._thread is not None and self._thread.is_alive():
            return self._active
        self._thread = threading.Thread(target=self._run_loop, name="chimera-win-tray", daemon=True)
        self._thread.start()
        self._started_event.wait(timeout=3.0)
        return self._active

    def stop(self) -> None:
        self._stop_event.set()
        if os.name == "nt" and self._api is not None and self._hwnd_tray:
            try:
                self._api.user32.PostMessageW(self._hwnd_tray, WM_APP_STOP, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.5)

    def _set_transition(self, label: str, seconds: float = 12.0) -> None:
        with self._lock:
            self._transition_label = label
            self._transition_until = time.monotonic() + seconds
        self._post_refresh()

    def _clear_transition(self) -> None:
        with self._lock:
            self._transition_label = ""
            self._transition_until = 0.0
        self._post_refresh()

    def _post_refresh(self) -> None:
        if self._api is not None and self._hwnd_tray:
            try:
                self._api.user32.PostMessageW(self._hwnd_tray, WM_APP_REFRESH, 0, 0)
            except Exception:
                pass

    def _notify_balloon(self, title: str, message: str, flags: int = NIIF_INFO) -> None:
        with self._lock:
            self._last_balloon = (title[:63], message[:255], int(flags))
        if self._api is not None and self._hwnd_tray:
            try:
                self._api.user32.PostMessageW(self._hwnd_tray, WM_APP_BALLOON, 0, 0)
            except Exception:
                pass

    def _poll_snapshot(self) -> TraySnapshot:
        with self._lock:
            trans = self._transition_label if time.monotonic() < self._transition_until else ""
            if not trans:
                self._transition_label = ""
        if self.daemon is not None:
            return collect_daemon_snapshot(self.daemon, version=self._version, transition_label=trans)
        if trans:
            return build_snapshot_from_pulse(
                None,
                anchor_port=self._anchor_port,
                egress_port=self._egress_port,
                version=self._version,
                transition_label=trans,
            )
        ok, data = _http_json(f"{self.anchor_url}/api/pulse", timeout=2.5)
        if not ok or not isinstance(data, dict):
            return build_snapshot_from_pulse(
                None,
                anchor_port=self._anchor_port,
                egress_port=self._egress_port,
                version=self._version,
            )
        # Also pull PID from /.well-known/chimera.json once if missing
        pid = self._snap.pid
        if pid is None:
            ok_wk, wk = _http_json(f"{self.anchor_url}/.well-known/chimera.json", timeout=1.5)
            if ok_wk and isinstance(wk, dict):
                pid = int(wk.get("pid") or 0) or None
                if wk.get("egress_proxy_port"):
                    self._egress_port = int(wk["egress_proxy_port"])
                if wk.get("version"):
                    self._version = str(wk["version"])
        return build_snapshot_from_pulse(
            data,
            anchor_port=self._anchor_port,
            egress_port=self._egress_port,
            pid=pid,
            version=self._version,
        )

    def _run_loop(self) -> None:
        if os.name != "nt":
            self._started_event.set()
            return
        api = _Win32Api()
        self._api = api
        u = api.user32
        k = api.kernel32

        # Register deterministic AUMID so Windows displays a clean app identity
        # instead of a generated NotifyIconGeneratedAumid_<hash> header.
        try:
            set_aumid = getattr(api.shell32, "SetCurrentProcessExplicitAppUserModelID", None)
            if set_aumid is not None:
                set_aumid.argtypes = [wt.LPCWSTR]
                set_aumid.restype = ctypes.c_long
                set_aumid("CHIMERA.TP.Daemon")
        except Exception:
            pass

        # Abort cleanly if running in a headless / non-interactive desktop (no Shell_TrayWnd)
        if not u.FindWindowW("Shell_TrayWnd", None):
            self._active = False
            self._started_event.set()
            return

        # Single-instance named mutex per anchor port
        mutex_name = f"Local\\ChimeraTpTray_{self._anchor_port}"
        self._mutex = k.CreateMutexW(None, True, mutex_name)
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            if self._mutex:
                k.CloseHandle(self._mutex)
                self._mutex = None
            self._active = False
            self._started_event.set()
            return

        hinst = k.GetModuleHandleW(None)
        try:
            self._taskbar_created_msg = u.RegisterWindowMessageW("TaskbarCreated")
            self._wndproc_tray = WNDPROC(self._on_tray_wndproc)
            self._wndproc_popup = WNDPROC(self._on_popup_wndproc)

            wc_tray = _WNDCLASSEXW()
            wc_tray.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc_tray.lpfnWndProc = self._wndproc_tray
            wc_tray.hInstance = hinst
            wc_tray.lpszClassName = self._cls_tray
            u.RegisterClassExW(ctypes.byref(wc_tray))

            wc_pop = _WNDCLASSEXW()
            wc_pop.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc_pop.style = CS_HREDRAW | CS_VREDRAW | CS_DROPSHADOW
            wc_pop.lpfnWndProc = self._wndproc_popup
            wc_pop.hInstance = hinst
            wc_pop.hCursor = u.LoadCursorW(None, ctypes.cast(IDC_ARROW, wt.LPCWSTR))
            wc_pop.lpszClassName = self._cls_popup
            u.RegisterClassExW(ctypes.byref(wc_pop))

            self._hwnd_tray = u.CreateWindowExW(
                0, self._cls_tray, "CHIMERA-TP Tray", 0, 0, 0, 0, 0, None, None, hinst, None
            )
            if not self._hwnd_tray:
                self._started_event.set()
                return

            # Pre-render the 5 crisp 32x32 CHIMERA status icons (~20 KB total in memory)
            for st in ("healthy", "degraded", "busy", "alert", "stopped", "starting"):
                bgra = render_chimera_icon_bgra(st, size=32)
                self._icons[st] = api.create_hicon_from_bgra(bgra, size=32)

            self._snap = self._poll_snapshot()
            self._items = build_menu_items(self._snap)
            self._icon_added = self._shell_notify(NIM_ADD, include_icon=True, include_tip=True)
            if not self._icon_added:
                self._started_event.set()
                return

            self._active = True
            self._write_tray_state(active=True)
            self._started_event.set()
            u.SetTimer(self._hwnd_tray, 1, self.poll_interval_ms, None)

            if self.notify_ready:
                self._first_notify_done = True
                self._show_balloon_now("CHIMERA-TP", f"{self._snap.summary}\n{self._snap.detail_line1}", NIIF_INFO)

            msg = wt.MSG()
            while not self._stop_event.is_set():
                ret = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._cleanup(hinst)

    def _write_tray_state(self, *, active: bool) -> None:
        try:
            import json

            self.ops_dir.mkdir(parents=True, exist_ok=True)
            state_path = self.ops_dir / "tray_state.json"
            if not active:
                if state_path.is_file():
                    try:
                        cur = json.loads(state_path.read_text(encoding="utf-8"))
                        if int(cur.get("pid") or 0) == os.getpid():
                            state_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                return
            now = round(time.time(), 3)
            if self._tray_started_at is None:
                self._tray_started_at = now
            payload = {
                "active": True,
                "pid": os.getpid(),
                "mode": "embedded" if self.daemon is not None else "standalone",
                "port": self._anchor_port,
                "icon_added": bool(self._icon_added),
                "hwnd": int(self._hwnd_tray or 0),
                "status": self._snap.status,
                "started_at": self._tray_started_at,
                "updated_at": now,
                "ram_alert_requests": self._ram_notifications.alert_requests,
            }
            tmp = state_path.with_name(f".tray_state.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, state_path)
        except Exception:
            pass

    def _cleanup(self, hinst: wt.HINSTANCE) -> None:
        self._active = False
        self._write_tray_state(active=False)
        api = self._api
        if api is not None:
            u = api.user32
            if self._icon_added and self._hwnd_tray:
                self._shell_notify(NIM_DELETE)
                self._icon_added = False
            if self._hwnd_popup:
                try:
                    u.KillTimer(self._hwnd_popup, 2)
                    u.DestroyWindow(self._hwnd_popup)
                except Exception:
                    pass
                self._hwnd_popup = None
            if self._hwnd_tray:
                try:
                    u.KillTimer(self._hwnd_tray, 1)
                    u.DestroyWindow(self._hwnd_tray)
                except Exception:
                    pass
                self._hwnd_tray = None
            if self._renderer is not None:
                self._renderer.close()
                self._renderer = None
            for hicon in self._icons.values():
                if hicon:
                    u.DestroyIcon(hicon)
            self._icons.clear()
            try:
                u.UnregisterClassW(self._cls_popup, hinst)
                u.UnregisterClassW(self._cls_tray, hinst)
            except Exception:
                pass
            if self._mutex:
                try:
                    api.kernel32.ReleaseMutex(self._mutex)
                    api.kernel32.CloseHandle(self._mutex)
                except Exception:
                    pass
                self._mutex = None
        self._started_event.set()

    def _shell_notify(
        self,
        msg_code: int,
        *,
        include_icon: bool = False,
        include_tip: bool = False,
        balloon: tuple[str, str, int] | None = None,
    ) -> bool:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self._hwnd_tray
        nid.uID = 1
        flags = 0
        if msg_code == NIM_ADD:
            flags |= NIF_MESSAGE
            nid.uCallbackMessage = WM_TRAYICON
        if include_icon:
            flags |= NIF_ICON
            nid.hIcon = self._icons.get(self._snap.status) or self._icons.get("starting")
        if include_tip:
            flags |= NIF_TIP
            nid.szTip = truncate_tray_tip(self._snap.tooltip, 127)
        if balloon is not None:
            flags |= NIF_INFO
            nid.szInfoTitle = balloon[0][:63]
            nid.szInfo = balloon[1][:255]
            nid.dwInfoFlags = balloon[2]
        nid.uFlags = flags
        return bool(self._api.shell32.Shell_NotifyIconW(msg_code, ctypes.byref(nid)))

    def _show_balloon_now(self, title: str, message: str, flags: int = NIIF_INFO) -> None:
        if self._icon_added and self._hwnd_tray:
            self._shell_notify(NIM_MODIFY, balloon=(title, message, flags))

    def _should_emit_transition_balloon(self, prev_status: str, new_snap: TraySnapshot, *, now_mono: float | None = None) -> bool:
        """Confirm RAM on every poll, including consecutive red icons."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        kill_was_active, self._kill_active = self._kill_active, new_snap.kill_switch
        was_advisory, self._ram_advisory = self._ram_advisory, new_snap.ram_advisory_only
        ram_event = self._ram_notifications.observe(
            new_snap, now, max(12.0, 2.5 * self.poll_interval_ms / 1000.0), self._balloon_cooldown_s
        )
        if new_snap.kill_switch:
            return not kill_was_active
        if ram_event or (new_snap.status == "alert" and new_snap.ram_mb > 0):
            return ram_event
        if new_snap.ram_advisory_only or new_snap.status in ("starting", "busy"):
            return False
        if prev_status == "starting" or (prev_status == new_snap.status and not was_advisory):
            return False
        if new_snap.status == "degraded" and prev_status == "alert":
            return False
        if new_snap.status == "healthy":
            # No recovery balloon for a spike that never raised a warning.
            if was_advisory or self._ram_notifications.notified:
                return False
            if prev_status not in ("degraded", "stopped") and not kill_was_active:
                return False
        sig = f"{new_snap.status}|{new_snap.summary}"
        cooldown = self._balloon_cooldown_s if new_snap.status == "degraded" else 60.0
        last_ts = self._last_balloon_at.get(sig, float("-inf"))
        if (now - last_ts) < cooldown:
            return False
        self._last_balloon_at[sig] = now
        if len(self._last_balloon_at) > 16:
            oldest_k = min(self._last_balloon_at, key=self._last_balloon_at.get)
            self._last_balloon_at.pop(oldest_k, None)
        return True

    def _refresh_state_ui(self) -> None:
        new_snap = self._poll_snapshot()
        prev_status = self._snap.status
        prev_tip = self._last_tip
        self._snap = new_snap
        self._items = build_menu_items(new_snap)

        icon_changed = new_snap.status != prev_status
        tip_changed = new_snap.tooltip != prev_tip
        if self._icon_added and (icon_changed or tip_changed):
            self._shell_notify(NIM_MODIFY, include_icon=icon_changed, include_tip=tip_changed)
            self._last_tip = new_snap.tooltip

        if new_snap.status != "starting":
            emit = self._should_emit_transition_balloon(self._last_status, new_snap)
            # Keep diagnostics current without a disk write for every tooltip
            # change. A confirmed alert can arrive several polls after red.
            if self._active and (icon_changed or emit):
                self._write_tray_state(active=True)
            if emit:
                if new_snap.status in ("alert", "stopped"):
                    self._show_balloon_now("CHIMERA-TP", f"{new_snap.summary}\n{new_snap.detail_line1}", NIIF_ERROR)
                elif new_snap.status == "degraded":
                    self._show_balloon_now("CHIMERA-TP", f"{new_snap.summary}\n{new_snap.detail_line2}", NIIF_WARNING)
                elif new_snap.status == "healthy":
                    self._show_balloon_now("CHIMERA-TP", f"{new_snap.summary}\n{new_snap.detail_line2}", NIIF_INFO)
            self._last_status = new_snap.status

        if self._hwnd_popup and self._api.user32.IsWindowVisible(self._hwnd_popup):
            self._api.user32.InvalidateRect(self._hwnd_popup, None, False)

    def _ensure_popup_window(self) -> None:
        if self._hwnd_popup:
            return
        u = self._api.user32
        hinst = self._api.kernel32.GetModuleHandleW(None)
        self._hwnd_popup = u.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            self._cls_popup,
            "CHIMERA Control",
            WS_POPUP,
            0, 0, 320, 420,
            None, None, hinst, None,
        )
        dpi = 96
        if hasattr(u, "GetDpiForWindow") and self._hwnd_popup:
            dpi = int(u.GetDpiForWindow(self._hwnd_popup) or 96)
        self._renderer = _PopupRenderer(self._api, dpi_scale=dpi / 96.0)
        # Enable native Windows 11 rounded corners when supported
        if self._api.dwmapi is not None and self._hwnd_popup:
            try:
                pref = wt.DWORD(DWMWCP_ROUND)
                self._api.dwmapi.DwmSetWindowAttribute(
                    self._hwnd_popup, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
                )
            except Exception:
                pass

    def _show_popup(self) -> None:
        self._refresh_state_ui()
        self._ensure_popup_window()
        if not self._hwnd_popup or self._renderer is None:
            return
        u = self._api.user32
        w, h, _, rects = self._renderer.compute_layout(self._items)
        self._item_rects = rects
        self._hover_idx = -1

        pt = wt.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        hmon = u.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            work = mi.rcWork
            margin = self._renderer.s(8)
            x = pt.x - (w // 2)
            x = max(work.left + margin, min(work.right - w - margin, x))
            # Prefer opening cleanly above the taskbar when cursor is in bottom half
            if pt.y >= (work.top + work.bottom) // 2:
                y = min(work.bottom - h - margin, pt.y - h - margin)
            else:
                y = max(work.top + margin, pt.y + margin)
            y = max(work.top + margin, min(work.bottom - h - margin, y))
        else:
            x = max(0, pt.x - w)
            y = max(0, pt.y - h)

        u.SetWindowPos(self._hwnd_popup, HWND_TOPMOST, x, y, w, h, SWP_SHOWWINDOW)
        u.ShowWindow(self._hwnd_popup, SW_SHOWNORMAL)
        u.SetForegroundWindow(self._hwnd_popup)
        u.InvalidateRect(self._hwnd_popup, None, False)
        u.UpdateWindow(self._hwnd_popup)
        u.SetTimer(self._hwnd_popup, 2, 1200, None)

    def _hide_popup(self) -> None:
        if self._hwnd_popup:
            u = self._api.user32
            u.KillTimer(self._hwnd_popup, 2)
            u.ShowWindow(self._hwnd_popup, SW_HIDE)
            self._hover_idx = -1
            self._tracking_mouse = False

    def _hit_test(self, py: int) -> int:
        for idx, y0, y1 in self._item_rects:
            if y0 <= py < y1:
                it = self._items[idx]
                return idx if (it.kind == "action" and it.enabled) else -1
        return -1

    def _move_hover(self, delta: int) -> None:
        action_idxs = [i for i, it in enumerate(self._items) if it.kind == "action" and it.enabled]
        if not action_idxs:
            return
        if self._hover_idx not in action_idxs:
            self._hover_idx = action_idxs[0] if delta > 0 else action_idxs[-1]
        else:
            pos = action_idxs.index(self._hover_idx)
            self._hover_idx = action_idxs[(pos + delta) % len(action_idxs)]
        self._api.user32.InvalidateRect(self._hwnd_popup, None, False)

    def _trigger_action(self, item_id: str) -> None:
        self._hide_popup()
        if item_id == "dashboard":
            _open_path_or_url(self.anchor_url)
            return
        if item_id == "bios":
            _open_path_or_url(f"{self.anchor_url}/v1/bios/spore")
            return
        if item_id == "logs":
            log_file = self.ops_dir / "daemon.log"
            target = str(log_file if log_file.is_file() else self.ops_dir)
            _open_path_or_url(target)
            return
        if item_id == "hide_tray":
            self._stop_event.set()
            self._api.user32.PostQuitMessage(0)
            return
        if item_id == "stop_all":
            self._handle_stop_all()
            return
        # Run heavier actions asynchronously so Win32 UI loop stays 100% fluid
        threading.Thread(target=self._run_async_action, args=(item_id,), daemon=True).start()

    def _handle_stop_all(self) -> None:
        self._show_balloon_now("CHIMERA-TP", "Đang dừng Chimera Daemon an toàn...", NIIF_INFO)
        if self.daemon is not None and self.on_stop_daemon is not None:
            self.on_stop_daemon()
        elif self._snap.pid:
            # Standalone tray: terminate target daemon PID cleanly if running
            try:
                k32 = self._api.kernel32
                h = k32.OpenProcess(0x0001, False, int(self._snap.pid))
                if h:
                    k32.TerminateProcess(h, 0)
                    k32.CloseHandle(h)
            except Exception:
                pass
        self._stop_event.set()
        self._api.user32.PostQuitMessage(0)

    def _run_async_action(self, item_id: str) -> None:
        if item_id == "trim":
            self._set_transition("Đang dọn RAM...", 6.0)
            if self.daemon is not None:
                from ..autopilot import get_zero_weight_status

                before = float(get_zero_weight_status().get("daemon_ram_mb") or 0.0)
                try:
                    self.daemon._trim_daemon_memory(aggressive=True)
                except Exception:
                    pass
                after = float(get_zero_weight_status().get("daemon_ram_mb") or 0.0)
                self._clear_transition()
                self._notify_balloon(
                    "CHIMERA-TP · Cryo Trim",
                    f"Đã giải phóng RAM: {before:.1f} -> {after:.1f} MiB (trần 80 MiB).",
                    NIIF_INFO,
                )
            else:
                ok, res = _http_json(f"{self.anchor_url}/v1/hyperdesk/cryo", method="POST", body={}, timeout=8.0)
                self._clear_transition()
                msg = "Đã kích hoạt Cryo Trim thành công." if ok else f"Cryo Trim thất bại: {res.get('error', '')}"
                self._notify_balloon("CHIMERA-TP · Cryo Trim", msg, NIIF_INFO if ok else NIIF_WARNING)
            return

        if item_id == "phantom":
            self._set_transition("Đang kết nối PHANTOM...", 10.0)
            if self.daemon is not None:
                pc = getattr(self.daemon, "_phantom_client", None)
                if pc is None:
                    self._clear_transition()
                    self._notify_balloon("CHIMERA-TP · PHANTOM", "Node hiện tại không có PHANTOM client.", NIIF_WARNING)
                    return
                try:
                    res = pc.connect()
                    self.daemon.invalidate_status_cache()
                    self._clear_transition()
                    self._notify_balloon(
                        "CHIMERA-TP · PHANTOM",
                        f"Đã kết nối: {res.get('mode', 'OK')} | RTT {res.get('direct_rtt_ms', '?')} ms.",
                        NIIF_INFO,
                    )
                except Exception as exc:
                    self._clear_transition()
                    self._notify_balloon("CHIMERA-TP · PHANTOM", f"Kết nối thất bại: {exc}", NIIF_WARNING)
            else:
                ok, res = _http_json(f"{self.anchor_url}/api/phantom/connect", method="POST", body={}, timeout=10.0)
                self._clear_transition()
                if ok and isinstance(res, dict):
                    self._notify_balloon(
                        "CHIMERA-TP · PHANTOM",
                        f"Đã kết nối: {res.get('mode', 'OK')} | RTT {res.get('direct_rtt_ms', '?')} ms.",
                        NIIF_INFO,
                    )
                else:
                    self._notify_balloon("CHIMERA-TP · PHANTOM", f"Không thể kết nối: {res}", NIIF_WARNING)
            return

        if item_id == "hot_reload":
            self._set_transition("Đang Hot-Reload...", 8.0)
            if self.daemon is not None:
                try:
                    res = self.daemon.hot_reload_omega_spine(dry_run=False)
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
            else:
                _, res = _http_json(f"{self.anchor_url}/v1/omega/hot-reload", method="POST", body={"dry_run": False}, timeout=10.0)
            self._clear_transition()
            if isinstance(res, dict) and res.get("ok"):
                n_files = len(res.get("verified_files") or [])
                ms = res.get("elapsed_ms", 0)
                self._notify_balloon(
                    "CHIMERA-TP · Hot-Reload",
                    f"Nạp nóng Omega-Spine thành công ({n_files} module, {ms} ms, 0 downtime).",
                    NIIF_INFO,
                )
            else:
                self._notify_balloon(
                    "CHIMERA-TP · Hot-Reload",
                    f"Hot-Reload chưa thành công: {res}",
                    NIIF_WARNING,
                )
            return

        if item_id == "start":
            self._set_transition("Đang bật Daemon...", 15.0)
            _spawn_detached_daemon_restart(
                wait_pid=None,
                ops_dir=self.ops_dir,
                bind=self.bind,
                no_seed=self.no_seed,
            )
            time.sleep(2.5)
            self._clear_transition()
            return

        if item_id == "restart":
            self._set_transition("Đang khởi động lại...", 15.0)
            self._notify_balloon("CHIMERA-TP", "Đang khởi động lại Chimera Daemon an toàn...", NIIF_INFO)
            target_pid = os.getpid() if self.daemon is not None else self._snap.pid
            _spawn_detached_daemon_restart(
                wait_pid=target_pid,
                ops_dir=self.ops_dir,
                bind=self.bind,
                no_seed=self.no_seed,
            )
            if self.daemon is not None and self.on_stop_daemon is not None:
                time.sleep(0.25)
                self.on_stop_daemon()
                self._stop_event.set()
                self._api.user32.PostMessageW(self._hwnd_tray, WM_APP_STOP, 0, 0)
            elif target_pid:
                try:
                    k32 = self._api.kernel32
                    h = k32.OpenProcess(0x0001, False, int(target_pid))
                    if h:
                        k32.TerminateProcess(h, 0)
                        k32.CloseHandle(h)
                except Exception:
                    pass
                time.sleep(2.5)
                self._clear_transition()
            return

    def _on_tray_wndproc(self, hwnd: wt.HWND, msg: int, wparam: int, lparam: int) -> int:
        if self._taskbar_created_msg and msg == self._taskbar_created_msg:
            self._icon_added = self._shell_notify(NIM_ADD, include_icon=True, include_tip=True)
            return 0
        if msg == WM_TRAYICON:
            ev = lparam & 0xFFFF
            if ev in (WM_LBUTTONUP, WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_popup()
                return 0
            if ev == WM_LBUTTONDBLCLK:
                self._hide_popup()
                _open_path_or_url(self.anchor_url)
                return 0
        elif msg == WM_TIMER and wparam == 1:
            self._refresh_state_ui()
            return 0
        elif msg == WM_APP_REFRESH:
            self._refresh_state_ui()
            return 0
        elif msg == WM_APP_BALLOON:
            with self._lock:
                bal = self._last_balloon
                self._last_balloon = None
            if bal is not None:
                self._show_balloon_now(*bal)
            return 0
        elif msg == WM_APP_STOP or msg == WM_CLOSE:
            self._hide_popup()
            self._api.user32.PostQuitMessage(0)
            return 0
        return self._api.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_popup_wndproc(self, hwnd: wt.HWND, msg: int, wparam: int, lparam: int) -> int:
        u = self._api.user32
        g = self._api.gdi32
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_ACTIVATE:
            if (wparam & 0xFFFF) == WA_INACTIVE:
                self._hide_popup()
            return 0
        if msg == WM_KILLFOCUS:
            self._hide_popup()
            return 0
        if msg == WM_TIMER and wparam == 2:
            self._refresh_state_ui()
            return 0
        if msg == WM_MOUSEMOVE:
            py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            idx = self._hit_test(py)
            if not self._tracking_mouse:
                tme = _TRACKMOUSEEVENT(ctypes.sizeof(_TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0)
                u.TrackMouseEvent(ctypes.byref(tme))
                self._tracking_mouse = True
            u.SetCursor(u.LoadCursorW(None, ctypes.cast(IDC_HAND if idx >= 0 else IDC_ARROW, wt.LPCWSTR)))
            if idx != self._hover_idx:
                self._hover_idx = idx
                u.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSELEAVE:
            self._tracking_mouse = False
            if self._hover_idx != -1:
                self._hover_idx = -1
                u.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONUP:
            py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            idx = self._hit_test(py)
            if idx >= 0:
                self._trigger_action(self._items[idx].item_id)
            return 0
        if msg == WM_KEYDOWN:
            if wparam == VK_ESCAPE:
                self._hide_popup()
            elif wparam == VK_DOWN:
                self._move_hover(+1)
            elif wparam == VK_UP:
                self._move_hover(-1)
            elif wparam == VK_RETURN and 0 <= self._hover_idx < len(self._items):
                it = self._items[self._hover_idx]
                if it.kind == "action" and it.enabled:
                    self._trigger_action(it.item_id)
            return 0
        if msg == WM_PAINT:
            ps = _PAINTSTRUCT()
            hdc = u.BeginPaint(hwnd, ctypes.byref(ps))
            if hdc and self._renderer is not None:
                hbm, _, w, h = self._renderer.render_to_dib(self._snap, self._items, hover_index=self._hover_idx)
                mem_dc = g.CreateCompatibleDC(hdc)
                old_bm = g.SelectObject(mem_dc, hbm)
                g.BitBlt(hdc, 0, 0, w, h, mem_dc, 0, 0, SRCCOPY)
                g.SelectObject(mem_dc, old_bm)
                g.DeleteDC(mem_dc)
                g.DeleteObject(hbm)
            u.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)


__all__ = [
    "ChimeraTrayController",
    "STATUS_THEMES",
    "TrayMenuItem",
    "TraySnapshot",
    "build_menu_items",
    "build_snapshot_from_pulse",
    "collect_daemon_snapshot",
    "encode_bgra_png",
    "render_chimera_icon_bgra",
    "render_menu_glyph_bgra",
    "render_preview_png",
    "truncate_tray_tip",
]
