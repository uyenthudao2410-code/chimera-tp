"""DXGI and GDI streaming with exact BGRX comparisons and PNG/JPEG regions.

Keep one immutable previous buffer per stream. Skip RGB conversion when only
the pointer moved and retain a decoded image only for a pending sharp pass.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import time
from typing import Any, Iterator

from . import remote_control as rc
from .remote_tiles import encode_tile_packet


if os.name == "nt":
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "_GUID":
            parts = s.strip("{}").split("-")
            d4 = bytes.fromhex(parts[3] + parts[4])
            return cls(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16), (ctypes.c_ubyte * 8)(*d4))

    _IID_IDXGIDevice = _GUID.from_str("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
    _IID_IDXGIOutput1 = _GUID.from_str("00cddea8-939b-4b83-a340-a685226666cc")
    _IID_ID3D11Texture2D = _GUID.from_str("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

    class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
        _fields_ = [
            ("Width", ctypes.c_uint),
            ("Height", ctypes.c_uint),
            ("MipLevels", ctypes.c_uint),
            ("ArraySize", ctypes.c_uint),
            ("Format", ctypes.c_uint),
            ("SampleCount", ctypes.c_uint),
            ("SampleQuality", ctypes.c_uint),
            ("Usage", ctypes.c_uint),
            ("BindFlags", ctypes.c_uint),
            ("CPUAccessFlags", ctypes.c_uint),
            ("MiscFlags", ctypes.c_uint),
        ]

    class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
        _fields_ = [
            ("pData", ctypes.c_void_p),
            ("RowPitch", ctypes.c_uint),
            ("DepthPitch", ctypes.c_uint),
        ]

    class _DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
        _fields_ = [
            ("LastPresentTime", ctypes.c_longlong),
            ("LastMouseUpdateTime", ctypes.c_longlong),
            ("AccumulatedFrames", ctypes.c_uint),
            ("RectsCoalesced", ctypes.c_int),
            ("ProtectedContentMaskedOut", ctypes.c_int),
            ("PointerPosition_x", ctypes.c_long),
            ("PointerPosition_y", ctypes.c_long),
            ("PointerPosition_Visible", ctypes.c_int),
            ("TotalMetadataBufferSize", ctypes.c_uint),
            ("PointerShapeBufferSize", ctypes.c_uint),
        ]

    class _DXGI_OUTPUT_DESC(ctypes.Structure):
        _fields_ = [
            ("DeviceName", ctypes.c_wchar * 32),
            ("DesktopCoordinates", wt.RECT),
            ("AttachedToDesktop", ctypes.c_int),
            ("Rotation", ctypes.c_uint),
            ("Monitor", ctypes.c_void_p),
        ]

    _d3d11 = ctypes.windll.d3d11
    _d3d11.D3D11CreateDevice.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_void_p),
    ]
    _d3d11.D3D11CreateDevice.restype = ctypes.c_long
    rc._gdi32.CreateDIBSection.argtypes = [
        wt.HDC, ctypes.c_void_p, wt.UINT,
        ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
    ]
    rc._gdi32.CreateDIBSection.restype = wt.HBITMAP


def _vcall(obj_ptr: int, index: int, restype: Any, argtypes: list[Any], *args: Any) -> Any:
    vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_ptr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_ptr)
    return fn(obj_ptr, *args)


def _com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            _vcall(ptr.value, 2, ctypes.c_ulong, [])
        except Exception:
            pass
        ptr.value = None


def _merge_dirty_rects(
    rects: list[tuple[int, int, int, int]],
    full_w: int,
    full_h: int,
    *,
    pad: int = 8,
    max_rects: int = 8,
) -> list[tuple[int, int, int, int]]:
    """Clamp, pad (to 8px JPEG MCU boundary), and merge overlapping dirty rects into clean strips."""
    cleaned: list[list[int]] = []
    for x1, y1, x2, y2 in rects:
        nx1 = max(0, ((x1 - pad) // 8) * 8)
        ny1 = max(0, ((y1 - pad) // 8) * 8)
        nx2 = min(full_w, ((x2 + pad + 7) // 8) * 8)
        ny2 = min(full_h, ((y2 + pad + 7) // 8) * 8)
        if nx2 > nx1 and ny2 > ny1:
            cleaned.append([nx1, ny1, nx2, ny2])
    if not cleaned:
        return []
    cleaned.sort(key=lambda r: (r[1], r[0]))
    merged: list[list[int]] = []
    for r in cleaned:
        did = False
        for m in merged:
            # Merge if overlapping or separated by <= 24px
            if not (r[0] > m[2] + 24 or r[2] + 24 < m[0] or r[1] > m[3] + 24 or r[3] + 24 < m[1]):
                m[0] = min(m[0], r[0])
                m[1] = min(m[1], r[1])
                m[2] = max(m[2], r[2])
                m[3] = max(m[3], r[3])
                did = True
                break
        if not did:
            merged.append(r)
    # If too fragmented, collapse into a single tight bounding box
    if len(merged) > max_rects:
        bx1 = min(m[0] for m in merged)
        by1 = min(m[1] for m in merged)
        bx2 = max(m[2] for m in merged)
        by2 = max(m[3] for m in merged)
        return [(bx1, by1, bx2 - bx1, by2 - by1)]
    return [(m[0], m[1], m[2] - m[0], m[3] - m[1]) for m in merged]


def _tile_dirty_rects(
    current: bytes,
    previous: bytes,
    full_w: int,
    full_h: int,
    pitch: int,
    *,
    cols: int = 16,
    rows: int = 9,
) -> list[tuple[int, int, int, int]]:
    """Compare immutable BGRX buffers exactly, including odd and trailing pixels.

    bytes equality and startswith use native comparisons. Scan only changed
    bands and stop inspecting a tile after its first difference. Ignore padding
    at the end of a DXGI scanline, which may change between identical frames.
    """
    width = 4 * full_w
    if pitch < width or min(full_w, full_h, cols, rows) <= 0:
        raise ValueError("invalid frame geometry")
    if len(current) != pitch * full_h or len(previous) != len(current):
        raise ValueError("invalid frame length")
    if current == previous:
        return []

    tw = (full_w + cols - 1) // cols
    th = (full_h + rows - 1) // rows
    count = (full_w + tw - 1) // tw
    raw_rects = []
    step = 4 * tw
    for top in range(0, full_h, th):
        bottom = min(top + th, full_h)
        dirty = [False] * count
        # Compare whole runs of still-clean tiles, splitting a run only on a hit.
        clean = [(0, count)]
        for offset in range(top * pitch, bottom * pitch, pitch):
            next_clean = None
            for a, b in clean:
                start = offset + a * step
                if current.startswith(previous[start:offset + min(width, b * step)], start):
                    continue
                if next_clean is None:
                    next_clean = clean.copy()
                next_clean.remove((a, b))
                first = a
                for i in range(a, b):
                    start = offset + i * step
                    end = min(start + step, offset + width)
                    if not current.startswith(previous[start:end], start):
                        dirty[i] = True
                        if first < i:
                            next_clean.append((first, i))
                        first = i + 1
                if first < b:
                    next_clean.append((first, b))
            if next_clean is not None:
                clean = next_clean
                if not clean:
                    break
        begin = None
        for i, changed in enumerate(dirty + [False]):
            if changed and begin is None:
                begin = i * tw
            elif not changed and begin is not None:
                raw_rects.append((begin, top, min(i * tw, full_w), bottom))
                begin = None
    return _merge_dirty_rects(raw_rects, full_w, full_h, pad=0, max_rects=10)


class _DxgiCapturer:
    """Hardware DXGI Desktop Duplication capturer for a single Windows monitor (~5-8 ms/frame)."""

    def __init__(self, target_left: int, target_top: int, target_w: int, target_h: int) -> None:
        self.left = target_left
        self.top = target_top
        self.width = target_w
        self.height = target_h
        self.dev = ctypes.c_void_p()
        self.ctx = ctypes.c_void_p()
        self.dupl = ctypes.c_void_p()
        self.staging = ctypes.c_void_p()
        self._rects_buf = (wt.RECT * 64)()
        self._open()

    def _open(self) -> None:
        fl = ctypes.c_uint()
        hr = _d3d11.D3D11CreateDevice(
            None, 1, None, 0, None, 0, 7,
            ctypes.byref(self.dev), ctypes.byref(fl), ctypes.byref(self.ctx),
        )
        if hr < 0 or not self.dev.value:
            raise RuntimeError(f"d3d11_create_failed:0x{hr & 0xFFFFFFFF:08x}")

        dxgi_dev = ctypes.c_void_p()
        adapter = ctypes.c_void_p()
        matched_out = ctypes.c_void_p()
        out1 = ctypes.c_void_p()
        try:
            hr = _vcall(
                self.dev.value, 0, ctypes.c_long,
                [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(_IID_IDXGIDevice), ctypes.byref(dxgi_dev),
            )
            if hr < 0:
                raise RuntimeError("qi_dxgi_device_failed")
            hr = _vcall(dxgi_dev.value, 7, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(adapter))
            if hr < 0:
                raise RuntimeError("get_adapter_failed")

            idx = 0
            fallback_out = ctypes.c_void_p()
            while idx < 8:
                cand = ctypes.c_void_p()
                hr_o = _vcall(
                    adapter.value, 7, ctypes.c_long,
                    [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                    idx, ctypes.byref(cand),
                )
                if hr_o < 0 or not cand.value:
                    break
                desc = _DXGI_OUTPUT_DESC()
                _vcall(cand.value, 7, ctypes.c_long, [ctypes.POINTER(_DXGI_OUTPUT_DESC)], ctypes.byref(desc))
                rc_o = desc.DesktopCoordinates
                if rc_o.left == self.left and rc_o.top == self.top:
                    matched_out = cand
                    self.width = max(1, rc_o.right - rc_o.left)
                    self.height = max(1, rc_o.bottom - rc_o.top)
                    break
                if not fallback_out.value:
                    fallback_out = cand
                else:
                    _com_release(cand)
                idx += 1

            if not matched_out.value:
                if fallback_out.value:
                    matched_out = fallback_out
                    fallback_out = ctypes.c_void_p()
                else:
                    raise RuntimeError("no_dxgi_output")
            else:
                _com_release(fallback_out)

            hr = _vcall(
                matched_out.value, 0, ctypes.c_long,
                [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(_IID_IDXGIOutput1), ctypes.byref(out1),
            )
            if hr < 0:
                raise RuntimeError("qi_output1_failed")

            hr = _vcall(
                out1.value, 22, ctypes.c_long,
                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                self.dev.value, ctypes.byref(self.dupl),
            )
            if hr < 0:
                raise RuntimeError(f"duplicate_output_failed:0x{hr & 0xFFFFFFFF:08x}")

            tdesc = _D3D11_TEXTURE2D_DESC(
                Width=self.width,
                Height=self.height,
                MipLevels=1,
                ArraySize=1,
                Format=87,  # DXGI_FORMAT_B8G8R8A8_UNORM
                SampleCount=1,
                SampleQuality=0,
                Usage=3,  # D3D11_USAGE_STAGING
                BindFlags=0,
                CPUAccessFlags=0x20000,  # D3D11_CPU_ACCESS_READ
                MiscFlags=0,
            )
            hr = _vcall(
                self.dev.value, 5, ctypes.c_long,
                [ctypes.POINTER(_D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(tdesc), None, ctypes.byref(self.staging),
            )
            if hr < 0:
                raise RuntimeError("create_staging_failed")
        except Exception:
            self.close()
            raise
        finally:
            _com_release(out1)
            _com_release(matched_out)
            _com_release(adapter)
            _com_release(dxgi_dev)

    def grab(self, timeout_ms: int = 22) -> tuple[bytes | None, int, list[tuple[int, int, int, int]] | None]:
        """Return (bgra_buffer_or_None_on_timeout, row_pitch, hw_dirty_rects_or_None)."""
        finfo = _DXGI_OUTDUPL_FRAME_INFO()
        res = ctypes.c_void_p()
        hr = _vcall(
            self.dupl.value, 8, ctypes.c_long,
            [ctypes.c_uint, ctypes.POINTER(_DXGI_OUTDUPL_FRAME_INFO), ctypes.POINTER(ctypes.c_void_p)],
            int(timeout_ms), ctypes.byref(finfo), ctypes.byref(res),
        )
        u_hr = hr & 0xFFFFFFFF
        if u_hr == 0x887A0027:  # DXGI_ERROR_WAIT_TIMEOUT (nothing changed on GPU!)
            return None, 0, None
        if hr < 0:
            raise RuntimeError(f"dxgi_acquire_failed:0x{u_hr:08x}")

        tex = ctypes.c_void_p()
        try:
            # Extract hardware dirty rectangles directly from Windows DWM
            hw_rects: list[tuple[int, int, int, int]] | None = None
            if finfo.TotalMetadataBufferSize > 0 and not finfo.RectsCoalesced:
                req_sz = ctypes.c_uint()
                hr_r = _vcall(
                    self.dupl.value, 9, ctypes.c_long,
                    [ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)],
                    ctypes.sizeof(self._rects_buf), ctypes.byref(self._rects_buf), ctypes.byref(req_sz),
                )
                if hr_r == 0 and req_sz.value > 0:
                    cnt = req_sz.value // ctypes.sizeof(wt.RECT)
                    hw_rects = [
                        (int(self._rects_buf[i].left), int(self._rects_buf[i].top), int(self._rects_buf[i].right), int(self._rects_buf[i].bottom))
                        for i in range(cnt)
                    ]

            # If only pointer moved with zero desktop surface changes (AccumulatedFrames == 0), skip texture copy!
            if finfo.AccumulatedFrames == 0 and finfo.LastPresentTime == 0:
                return None, 0, []

            hr_q = _vcall(
                res.value, 0, ctypes.c_long,
                [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(_IID_ID3D11Texture2D), ctypes.byref(tex),
            )
            if hr_q < 0 or not tex.value:
                return None, 0, None

            _vcall(self.ctx.value, 47, None, [ctypes.c_void_p, ctypes.c_void_p], self.staging.value, tex.value)
            mapped = _D3D11_MAPPED_SUBRESOURCE()
            hr_m = _vcall(
                self.ctx.value, 14, ctypes.c_long,
                [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE)],
                self.staging.value, 0, 1, 0, ctypes.byref(mapped),
            )
            if hr_m < 0 or not mapped.pData:
                return None, 0, None
            try:
                total_bytes = int(mapped.RowPitch) * self.height
                raw = ctypes.string_at(mapped.pData, total_bytes)
                return raw, int(mapped.RowPitch), hw_rects
            finally:
                _vcall(self.ctx.value, 15, None, [ctypes.c_void_p, ctypes.c_uint], self.staging.value, 0)
        finally:
            _com_release(tex)
            _com_release(res)
            try:
                _vcall(self.dupl.value, 14, ctypes.c_long, [])  # ReleaseFrame
            except Exception:
                pass

    def close(self) -> None:
        _com_release(self.staging)
        _com_release(self.dupl)
        _com_release(self.ctx)
        _com_release(self.dev)


class _GdiDibCapturer:
    """Fast CreateDIBSection fallback capturer (used for multi-monitor or UAC/Lock-Screen)."""

    def __init__(self, left: int, top: int, src_w: int, src_h: int, out_w: int, out_h: int) -> None:
        self.left = left
        self.top = top
        self.src_w = src_w
        self.src_h = src_h
        self.width = out_w
        self.height = out_h
        self.exact = (src_w == out_w and src_h == out_h)
        scr = rc._user32.GetDC(0)
        if not scr:
            raise RuntimeError("get_dc_failed")
        try:
            self.mem_dc = rc._gdi32.CreateCompatibleDC(scr)
            bmi = rc._BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(rc._BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = out_w
            bmi.bmiHeader.biHeight = -out_h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            self.bits = ctypes.c_void_p()
            self.hbmp = rc._gdi32.CreateDIBSection(
                self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0
            )
            if not self.mem_dc or not self.hbmp or not self.bits.value:
                self.close()
                raise RuntimeError("create_dib_section_failed")
            self.old_obj = rc._gdi32.SelectObject(self.mem_dc, self.hbmp)
            if not self.exact:
                rc._gdi32.SetStretchBltMode(self.mem_dc, 4)  # HALFTONE
                rc._gdi32.SetBrushOrgEx(self.mem_dc, 0, 0, None)
        finally:
            rc._user32.ReleaseDC(0, scr)

    def grab(self) -> bytes:
        scr = rc._user32.GetDC(0)
        if not scr:
            raise RuntimeError("get_dc_failed")
        try:
            if self.exact:
                ok = rc._gdi32.BitBlt(self.mem_dc, 0, 0, self.width, self.height, scr, self.left, self.top, 0x00CC0020)
            else:
                ok = rc._gdi32.StretchBlt(
                    self.mem_dc, 0, 0, self.width, self.height,
                    scr, self.left, self.top, self.src_w, self.src_h, 0x00CC0020,
                )
            if not ok:
                raise RuntimeError("gdi_blt_failed")
            return ctypes.string_at(self.bits.value, self.width * self.height * 4)
        finally:
            rc._user32.ReleaseDC(0, scr)

    def close(self) -> None:
        if getattr(self, "mem_dc", None) and getattr(self, "old_obj", None):
            try:
                rc._gdi32.SelectObject(self.mem_dc, self.old_obj)
            except Exception:
                pass
            self.old_obj = None
        if getattr(self, "hbmp", None):
            try:
                rc._gdi32.DeleteObject(self.hbmp)
            except Exception:
                pass
            self.hbmp = None
        if getattr(self, "mem_dc", None):
            try:
                rc._gdi32.DeleteDC(self.mem_dc)
            except Exception:
                pass
            self.mem_dc = None


def encode_cursor_packet(cur_x: int, cur_y: int, mon_count: int) -> bytes:
    """9-byte zero-overhead cursor-sync packet (magic 0x43 'C')."""
    return struct.pack(
        ">BhhBB",
        0x43,
        max(-32768, min(32767, cur_x)),
        max(-32768, min(32767, cur_y)),
        mon_count & 0xFF,
        0,
    )


def native_idle_repaint(
    left: int, top: int, width: int, height: int, mon_count: int, seq: int,
) -> Iterator[bytes]:
    """Optional still-image pass in the isolated native Windows video worker.

    Only a single snapshot is held. The NVENC loop polls the desktop before
    asking for the next strip and cancels the rest on a fresh video frame.
    Avoid GDI reads entirely when ownership of the active desktop is changing.
    """
    if not 0 < width * height <= 2_500_000:
        return
    from . import win_secure_desktop
    from .remote_scroll import HYBRID
    from .remote_tiles import idle_bands

    try:
        if win_secure_desktop.should_use_secure_helper("capture"):
            return
        snapshot = _GdiDibCapturer(left, top, width, height, width, height)
        try:
            raw = snapshot.grab()
        finally:
            snapshot.close()
        for flags, tiles in idle_bands(raw, width, height):
            if win_secure_desktop.should_use_secure_helper("capture"):
                return
            seq = (seq + 1) & 0xFFFF
            x, y = rc._win_get_cursor_pos()
            yield encode_tile_packet(
                seq=seq, flags=flags | HYBRID, full_w=width, full_h=height,
                mon_left=left, mon_top=top, mon_w=width, mon_h=height,
                cur_x=x, cur_y=y, mon_count=mon_count, tiles=tiles,
            )
    except (ImportError, OSError, RuntimeError, ValueError):
        # A failed optional pass must not interrupt the native video stream.
        return


def stream_phantom_frames(
    cfg_box: dict[str, Any],
    stop_event: Any,
    ack_state: dict[str, Any],
) -> Iterator[bytes]:
    """Yield binary Phantom-Stream frames (0x54 tiles / 0x43 cursor) at 30-60 FPS until stop_event is set."""
    if os.name != "nt":
        return

    from PIL import Image  # type: ignore
    from .remote_tiles import FULL, PNG, SHARP, tile_batches
    from .remote_scroll import COPY, scroll_tiles

    dxgi: _DxgiCapturer | None = None
    gdi: _GdiDibCapturer | None = None
    active_key: tuple[int, ...] | None = None
    previous: bytes | None = None
    last_img: Any = None
    seq = int(ack_state.get("wire_seq", 0))
    window = ack_state.get("window")
    last_cur = (-99999, -99999)
    last_sent_ts = 0.0
    needs_sharp_refine = False
    last_motion_ts = 0.0
    dxgi_retry_after = 0.0

    def _cleanup_cap() -> None:
        nonlocal dxgi, gdi, previous, last_img, needs_sharp_refine
        if dxgi is not None:
            dxgi.close()
            dxgi = None
        if gdi is not None:
            gdi.close()
            gdi = None
        previous = None
        last_img = None
        needs_sharp_refine = False

    def packets(image: Any, rects: list[tuple[int, int, int, int]], flags: int, q: int, sub: int) -> Iterator[bytes]:
        nonlocal seq, last_sent_ts
        for bits, tiles in tile_batches(image, rects, flags=flags, quality=q, subsampling=sub):
            if window is not None and not window.wait(stop_event):
                return
            seq = (seq + 1) & 0xFFFF
            ack_state["wire_seq"] = seq
            last_sent_ts = time.monotonic()
            pkt = encode_tile_packet(
                seq=seq, flags=bits, full_w=out_w, full_h=out_h,
                mon_left=left, mon_top=top, mon_w=mon_w, mon_h=mon_h,
                cur_x=cur_x, cur_y=cur_y, mon_count=mon_count, tiles=tiles,
            )
            if window is not None:
                window.sent(seq, sample=False)
            yield pkt

    try:
        while not stop_event.is_set():
            if window is not None and not window.wait(stop_event):
                break
            mon_i = int(cfg_box.get("monitor", 1))
            max_w = max(480, min(3840, int(cfg_box.get("max_width", 1920))))
            base_q = max(35, min(94, int(cfg_box.get("quality", 86))))
            target_fps = max(5.0, min(60.0, float(cfg_box.get("fps", 35.0))))
            draw_cur = bool(cfg_box.get("cursor", False))

            lossless = bool(cfg_box.get("lossless", False))
            if lossless:
                # 1:1 means native pixels; the explicit video width limit is for H.264.
                max_w = 65535

            left, top, mon_w, mon_h, mon_count = rc._resolve_monitor_rect(mon_i)
            out_w = min(mon_w, max_w) if mon_i == 0 else (mon_w if max_w >= mon_w else max_w)
            out_h = max(1, int(round(mon_h * (out_w / max(1, mon_w)))))
            want_key = (mon_i, left, top, mon_w, mon_h, out_w, out_h)
            force_full = bool(cfg_box.pop("force_full", False))

            if active_key != want_key or (dxgi is None and gdi is None):
                _cleanup_cap()
                active_key = want_key
                force_full = True
                # Use hardware DXGI for single monitor native 1:1 capture!
                use_dxgi = (mon_i >= 1) and (out_w == mon_w) and (time.monotonic() >= dxgi_retry_after)
                if use_dxgi:
                    try:
                        dxgi = _DxgiCapturer(left, top, mon_w, mon_h)
                    except Exception:
                        dxgi = None
                        dxgi_retry_after = time.monotonic() + 5.0
                if dxgi is None:
                    gdi = _GdiDibCapturer(left, top, mon_w, mon_h, out_w, out_h)

            t_loop = time.monotonic()
            raw: bytes | None = None
            row_pitch = out_w * 4
            sd_cur: tuple[int, int] | None = None
            sd_used = False
            try:
                from . import win_secure_desktop as _wsd

                if _wsd.should_use_secure_helper("capture"):
                    res_sd = _wsd.get_client().capture_frame(
                        monitor=mon_i,
                        max_width=out_w,
                        out_w=out_w,
                        out_h=out_h,
                        draw_cursor=False,
                        raw_bgra=True,
                    )
                    if res_sd is not None:
                        hdr_sd, body_sd = res_sd
                        if hdr_sd.get("ok") and len(body_sd) == out_w * out_h * 4:
                            raw = body_sd
                            row_pitch = out_w * 4
                            sd_cur = (int(hdr_sd.get("cur_x") or 0), int(hdr_sd.get("cur_y") or 0))
                            sd_used = True
                            if dxgi is not None:
                                _cleanup_cap()
                                dxgi_retry_after = time.monotonic() + 2.0
            except Exception:
                pass

            if not sd_used:
                if dxgi is not None:
                    try:
                        raw, row_pitch, _ = dxgi.grab(timeout_ms=22)
                    except Exception:
                        # DXGI_ERROR_ACCESS_LOST (UAC / lock screen / mode change) -> seamless helper or GDI fallback
                        _cleanup_cap()
                        dxgi_retry_after = time.monotonic() + 3.0
                        try:
                            from . import win_secure_desktop as _wsd_fb

                            res_fb = _wsd_fb.get_client().capture_frame(
                                monitor=mon_i,
                                max_width=out_w,
                                out_w=out_w,
                                out_h=out_h,
                                draw_cursor=False,
                                raw_bgra=True,
                            )
                            if res_fb is not None and res_fb[0].get("ok") and len(res_fb[1]) == out_w * out_h * 4:
                                raw = res_fb[1]
                                row_pitch = out_w * 4
                                sd_cur = (int(res_fb[0].get("cur_x") or 0), int(res_fb[0].get("cur_y") or 0))
                                force_full = True
                        except Exception:
                            pass
                        if raw is None:
                            gdi = _GdiDibCapturer(left, top, mon_w, mon_h, out_w, out_h)
                            raw = gdi.grab()
                            row_pitch = out_w * 4
                            force_full = True
                elif gdi is not None:
                    raw = gdi.grab()
                    row_pitch = out_w * 4

            cur_x, cur_y = sd_cur if sd_cur is not None else rc._win_get_cursor_pos()
            now = time.monotonic()

            # Nothing changed on screen: either grab initial keyframe on static desktop, emit sharp pass, or tiny cursor sync
            if raw is None:
                if force_full or (previous is None and (now - last_sent_ts) >= 0.06):
                    # Static desktop right at connect: grab 1 immediate GDI keyframe so screen appears instantly!
                    try:
                        tmp_gdi = _GdiDibCapturer(left, top, mon_w, mon_h, out_w, out_h)
                        try:
                            raw = tmp_gdi.grab()
                            row_pitch = out_w * 4
                            force_full = True
                        finally:
                            tmp_gdi.close()
                    except Exception:
                        raw = None
            dirty_rects = []
            if raw is not None and (previous is None or len(previous) != len(raw)):
                force_full = True
            if raw is not None:
                if force_full:
                    dirty_rects = [(0, 0, out_w, out_h)]
                else:
                    assert previous is not None
                    if (lossless and cfg_box.get("copyrect") and not draw_cur
                            and not needs_sharp_refine and raw != previous):
                        scroll = scroll_tiles(raw, previous, out_w, out_h, row_pitch)
                        if scroll:
                            previous = raw
                            last_cur = (cur_x, cur_y)
                            seq = (seq + 1) & 0xFFFF
                            ack_state["wire_seq"] = seq
                            last_sent_ts = time.monotonic()
                            pkt = encode_tile_packet(
                                seq=seq, flags=COPY | SHARP | PNG, full_w=out_w, full_h=out_h,
                                mon_left=left, mon_top=top, mon_w=mon_w, mon_h=mon_h,
                                cur_x=cur_x, cur_y=cur_y, mon_count=mon_count, tiles=scroll,
                            )
                            if window is not None:
                                window.sent(seq, sample=False)
                            yield pkt
                            stop_event.wait(max(0, 1 / target_fps - (time.monotonic() - t_loop)))
                            continue
                    dirty_rects = _tile_dirty_rects(raw, previous, out_w, out_h, row_pitch)
                previous = raw

            if not dirty_rects:
                if needs_sharp_refine and last_img is not None and (now - last_motion_ts) >= 0.12:
                    needs_sharp_refine = False
                    flags = FULL | SHARP | (PNG if lossless else 0)
                    yield from packets(last_img, [(0, 0, out_w, out_h)], flags, min(92, max(84, base_q)), 0)
                    last_img = None
                elif (cur_x, cur_y) != last_cur:
                    last_cur = (cur_x, cur_y)
                    yield encode_cursor_packet(cur_x, cur_y, mon_count)
                if gdi is not None:
                    time.sleep(max(0.008, (1.0 / target_fps) - (time.monotonic() - t_loop)))
                continue

            # BGRX -> RGB creates a writable image. Drop the previous decoded
            # buffer before conversion so two RGB frames never overlap.
            last_img = None
            img = Image.frombytes("RGB", (out_w, out_h), raw, "raw", "BGRX", row_pitch, 1)
            if draw_cur and (left <= cur_x < left + mon_w) and (top <= cur_y < top + mon_h):
                rc._draw_cursor_on_pil(
                    img,
                    int((cur_x - left) * out_w / max(1, mon_w)),
                    int((cur_y - top) * out_h / max(1, mon_h)),
                )

            dirty_area = sum(rw * rh for _, _, rw, rh in dirty_rects)
            area_ratio = dirty_area / max(1, out_w * out_h)
            is_heavy_motion = (not force_full) and area_ratio >= 0.45

            if is_heavy_motion:
                q_use = 86 if lossless else min(base_q, 56)
                sub_use = 0 if lossless else 1
                needs_sharp_refine = True
                last_motion_ts = now
            else:
                q_use = min(base_q, 80) if force_full else base_q
                sub_use = 0 if q_use >= 72 else 1  # 4:4:4 razor-sharp text!
                if force_full or area_ratio >= 0.85:
                    needs_sharp_refine = False
            if needs_sharp_refine:
                last_img = img

            last_cur = (cur_x, cur_y)
            flags = (FULL if force_full else 0) | (0 if is_heavy_motion else SHARP)
            if lossless and not is_heavy_motion:
                flags |= PNG
            yield from packets(img, dirty_rects, flags, q_use, sub_use)
            del img

            elapsed = time.monotonic() - t_loop
            min_dt = 1.0 / target_fps
            if elapsed < min_dt:
                time.sleep(min_dt - elapsed)
    finally:
        _cleanup_cap()
