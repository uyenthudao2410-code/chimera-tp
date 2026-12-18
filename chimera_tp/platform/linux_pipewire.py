"""Optional CPU-mappable PipeWire consumer for a worker-owned Mutter node.

No libpipewire or GStreamer dependency is required at daemon import time. Only
load the trusted sidecar shipped beside this module. A client cannot supply
the node, shared object, path, display, or media graph.
"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import os
import sys
from pathlib import Path

from .remote_damage import FrameBand, capture_band


class _Frame(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.c_void_p),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("stride", ctypes.c_uint32),
        ("size", ctypes.c_uint32),
    ]


@lru_cache(maxsize=2)
def _sidecar(name: str):
    if (not sys.platform.startswith("linux")
            or name not in ("_chimera_pipewire.so", "_chimera_x264.so")):
        raise OSError("unsupported video sidecar")
    source = Path(__file__).with_name(name)
    if source.is_file() and not source.is_symlink():
        return ctypes.CDLL(str(source.resolve()))

    # A packaged worker already has a ZIP index. Read just the sibling
    # library through that loader without reopening the archive as a tree.
    from zipimport import zipimporter

    loader = getattr(__spec__, "loader", None)
    if not isinstance(loader, zipimporter) or source.parent != Path(loader.archive) / "chimera_tp" / "platform":
        raise OSError("video sidecar missing")
    payload = loader.get_data(str(source))
    if not 0 < len(payload) <= 4 * 1024 * 1024:
        raise OSError("invalid video sidecar size")
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix="chimera-video-") as private:
        target = Path(private) / name
        with target.open("xb") as output:
            output.write(payload)
        return ctypes.CDLL(str(target))


def _library():
    if os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0":
        raise OSError("native capture unavailable")
    dll = _sidecar("_chimera_pipewire.so")
    pointer = ctypes.c_void_p
    try:
        dll.chimera_pw_abi.argtypes = []
        dll.chimera_pw_abi.restype = ctypes.c_uint32
        if dll.chimera_pw_abi() != 0x10000 + ctypes.sizeof(_Frame):
            raise OSError("PipeWire sidecar ABI mismatch")
        dll.chimera_pw_open.argtypes = [ctypes.c_uint32]
        dll.chimera_pw_open.restype = pointer
        dll.chimera_pw_acquire.argtypes = [pointer, ctypes.POINTER(_Frame), ctypes.c_int]
        dll.chimera_pw_acquire.restype = ctypes.c_int
        dll.chimera_pw_release.argtypes = [pointer]
        dll.chimera_pw_release.restype = None
        dll.chimera_pw_close.argtypes = [pointer]
        dll.chimera_pw_close.restype = None
    except AttributeError as exc:
        raise OSError("incomplete PipeWire sidecar") from exc
    return dll


@lru_cache(maxsize=1)
def _packer():
    """Older capture libraries may lack the independent RGB conversion entry point."""
    try:
        lib = _library()
        fn = lib.chimera_pw_pack_rgb
        fn.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
            *([ctypes.c_uint32] * 6),
        ]
        fn.restype = ctypes.c_int
        return fn
    except (AttributeError, OSError, ImportError):
        return None


def pack_rgb(current: bytes, pitch: int, rect: tuple[int, int, int, int],
             scan: bytearray, *, predict: bool = False) -> bool:
    """Convert an owned BGRX crop into RGB scanlines, with optional adaptive PNG Up."""
    if (not isinstance(current, bytes) or not isinstance(scan, bytearray)
            or os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0"
            or os.getenv("CHIMERA_PNG_NATIVE") == "0"):
        return False
    x, y, w, h = rect
    if (not all(type(v) is int for v in (pitch, x, y, w, h)) or not 4 <= pitch <= 65536
            or min(x, y) < 0 or min(w, h) < 1 or max(w, h) > 8192 or w * h > 2_500_000
            or (x + w) * 4 > pitch or (y + h) * pitch > len(current) or y > 0xffffffff
            or len(scan) != (w * 3 + 1) * h):
        return False
    fn = _packer()
    if fn is None:
        return False
    dst = (ctypes.c_ubyte * len(scan)).from_buffer(scan)
    # UINT32_MAX chooses between PNG None and Up by sampling the crop.
    mode = 0xffffffff if predict else 0
    return fn(current, len(current), dst, len(scan), pitch, x, y, w, h, mode) == 0


@lru_cache(maxsize=1)
def _preview_encoder():
    """Capture-only builds and older releases need no JPEG symbols."""
    try:
        fn = _library().chimera_pw_jpeg_bgrx
        fn.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_size_t,
        ]
        fn.restype = ctypes.c_int
        return fn
    except (AttributeError, OSError, ImportError):
        return None


def jpeg_preview(current: bytes, width: int, height: int, quality: int) -> bytes | None:
    """Encode one transient 4:4:4 image, bounded even for a noisy screen.

    No partial results. On a miss the existing strip encoder can still use
    the owned BGRX input, with unchanged geometry, quality and subsampling.
    """
    if (not isinstance(current, bytes)
            or not all(type(v) is int for v in (width, height, quality))
            or not 1 <= width <= 8192 or not 1 <= height <= 8192
            or width * height > 1_400_000 or len(current) != width * height * 4
            or not 35 <= quality <= 94
            or os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0"
            or os.getenv("CHIMERA_JPEG_NATIVE") == "0"):
        return None
    fn = _preview_encoder()
    if fn is None:
        return None
    try:
        # JPEG pads narrow strips to 8x8 blocks. Reserve up to the
        # packed input size for small, high-entropy and odd-sized images.
        output = ctypes.create_string_buffer(min(512 * 1024, len(current) + 4096))
        size = fn(current, len(current), width, height, quality, output, len(output))
    except (MemoryError, OSError, ctypes.ArgumentError):
        return None
    if (4 <= size <= len(output) and output[:2] == b"\xff\xd8"
            and output[size - 2:size] == b"\xff\xd9"):
        return output[:size]
    return None


@lru_cache(maxsize=1)
def _motion_tools():
    """New video helpers are optional even when a capture library is present."""
    try:
        lib = _library()
        src = [ctypes.c_char_p, ctypes.c_size_t] * 2
        vote = lib.chimera_pw_row_shift
        vote.argtypes = [*src, *([ctypes.c_uint32] * 6)]
        vote.restype = ctypes.c_int
        compare = lib.chimera_pw_changed_spans
        compare.argtypes = [*src, *([ctypes.c_uint32] * 5),
                            ctypes.POINTER(ctypes.c_uint16), ctypes.c_size_t]
        compare.restype = ctypes.c_int
        return vote, compare
    except (AttributeError, ImportError, OSError):
        return None


def _motion_available(current, previous):
    if (not isinstance(current, bytes) or not isinstance(previous, bytes)
            or os.getenv("CHIMERA_MOTION_NATIVE") == "0" or os.getenv("CHIMERA_PIPEWIRE_NATIVE") == "0"):
        return None
    return _motion_tools()


def row_shift(current: bytes, previous: bytes, height: int, pitch: int, start: int,
              span: int, step: int, threshold: int) -> int | None:
    """Return a verified hint, zero for no match, or None to rerun in Python."""
    values = height, pitch, start, span, step, threshold
    if not all(type(v) is int and 0 <= v <= 65536 for v in values):
        return None
    tools = _motion_available(current, previous)
    if not tools:
        return None
    value = tools[0](current, len(current), previous, len(previous), *values)
    if value == -(1 << 31):
        return 0
    return value if 0 < abs(value) <= height // 5 else None


def changed_spans(current: bytes, previous: bytes, pitch: int, dest: int,
                  source: int, width: int, rows: int) -> list[tuple[int, int, int]] | None:
    """Compare all visible bytes. None asks the caller to use the full Python verifier."""
    values = pitch, dest, source, width, rows
    if (not all(type(v) is int and 0 <= v < 2**32 for v in values)
            or not 1 <= rows <= 8192 or not 1 <= width <= 8192):
        return None
    tools = _motion_available(current, previous)
    if not tools:
        return None
    limit = min(rows, 320)
    out = (ctypes.c_uint16 * (3 * limit))()
    count = tools[1](current, len(current), previous, len(previous), *values, out, len(out))
    if not 0 <= count <= limit:
        return None
    edits = []
    for i in range(0, count * 3, 3):
        row, left, right = out[i:i + 3]
        if row >= rows or (edits and row <= edits[-1][0]) or not 0 <= left < right <= width:
            return None
        edits.append((row, left, right))
    return edits


def _copy(
    frame: _Frame, previous: tuple[int, int, bytes | FrameBand] | None = None,
) -> tuple[int, int, bytes | FrameBand]:
    w, h, pitch = frame.width, frame.height, frame.stride
    line = w * 4
    if (not frame.data or not (2 <= w <= 8192 and 2 <= h <= 8192)
            or w * h > 8192 * 4320 or not line <= pitch <= 65536
            or frame.size < (h - 1) * pitch + line):
        raise OSError("invalid PipeWire video buffer")
    if pitch == line:
        if (previous is not None and previous[:2] == (w, h) and 160 < h and w * h <= 2_500_000
                and os.getenv("CHIMERA_CAPTURE_BANDS") != "0"):
            # This view is valid strictly within the acquire/release interval.
            # capture_band returns only immutable, owned data.
            with memoryview((ctypes.c_ubyte * (line * h)).from_address(frame.data)).cast("B") as pixels:
                compact = capture_band(pixels, previous[2], w, h)
            if compact is not None:
                return w, h, compact
        raw = ctypes.string_at(frame.data, h * line)
    else:
        # Join borrowed slices directly into one immutable result. Creating
        # a Python bytes object per row would briefly double the pixel store.
        span = (h - 1) * pitch + line
        with memoryview((ctypes.c_ubyte * span).from_address(frame.data)).cast("B") as rows:
            raw = b"".join(rows[y * pitch:y * pitch + line] for y in range(h))
    return w, h, raw


class PipeWireCapture:
    """The opening thread owns all acquisitions, releases and shutdown."""

    def __init__(self, node: int):
        if type(node) is not int or not 0 < node < 0xffffffff:
            raise ValueError("invalid Mutter node")
        self._dll = _library()
        self._handle = self._dll.chimera_pw_open(node)
        if not self._handle:
            raise OSError("PipeWire connection failed")

    def pull(self, timeout_ms: int, *, previous: tuple[int, int, bytes | FrameBand] | None = None):
        if not self._handle:
            raise OSError("PipeWire capture closed")
        frame = _Frame()
        code = self._dll.chimera_pw_acquire(
            self._handle, ctypes.byref(frame), max(0, min(5000, int(timeout_ms))),
        )
        if code < 0:
            raise OSError(-code, "PipeWire capture disconnected")
        if not code:
            return None
        try:
            return _copy(frame, previous)
        finally:
            self._dll.chimera_pw_release(self._handle)

    def close(self):
        if self._handle:
            handle, self._handle = self._handle, None
            self._dll.chimera_pw_close(handle)
