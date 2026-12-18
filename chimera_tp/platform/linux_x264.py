"""Optional zero-delay H.264 for a single Linux viewer worker.

Direct access avoids a rawvideo pipe and FLV demuxing. The bundled encoder
keeps 4:4:4 on desktop. For simple scenes with sufficient bandwidth it may
use full-range GBR after checking every reconstructed sample. A failed
check restarts the same picture in limited-range BT.709, which is also
the format used for mobile 4:2:0. The input remains packed BGRX.
The shared object links against the system libx264. Neither library is
imported by the resident daemon or required for the FFmpeg fallback.
"""
from __future__ import annotations

import ctypes
import os

from .linux_pipewire import _sidecar


def _library():
    if os.getenv("CHIMERA_X264_NATIVE") == "0":
        raise OSError("native x264 disabled")
    lib = _sidecar("_chimera_x264.so")
    pointer = ctypes.c_void_p
    try:
        lib.chimera_x264_abi.argtypes = []
        lib.chimera_x264_abi.restype = ctypes.c_uint32
        if lib.chimera_x264_abi() != 0x10001:
            raise OSError("x264 sidecar ABI mismatch")
        lib.chimera_x264_open.argtypes = [ctypes.c_uint32] * 5
        lib.chimera_x264_open.restype = pointer
        lib.chimera_x264_encode.argtypes = [
            pointer, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.POINTER(pointer), ctypes.POINTER(ctypes.c_int),
        ]
        lib.chimera_x264_encode.restype = ctypes.c_int
        lib.chimera_x264_close.argtypes = [pointer]
        lib.chimera_x264_close.restype = None
    except AttributeError as exc:
        raise OSError("incomplete x264 sidecar") from exc
    return lib


def _independent_picture(unit: bytes) -> bool:
    """Check actual Annex B bytes at each x264 configuration boundary.

    A mid-stream color change can retain the same size and codec name.
    The browser must see new parameter sets before the first IDR slice.
    Only scan the short x264 header, leaving the slice payload untouched.
    """
    boundary = b"\0\0\x01"
    start = unit.find(boundary, 0, 4)
    expected = iter((7, 8, 5))
    for _ in range(8):
        if start < 0 or start + 4 >= len(unit):
            return False
        header = unit[start + 3]
        if header & 0x80:
            return False
        kind = header & 31
        if kind not in (6, 9):  # SEI and access-unit delimiters
            if kind != next(expected):
                return False
            if kind == 5:
                return True
        start = unit.find(boundary, start + 4, 4096)
    return False


class NativeEncoder:
    """The capture thread owns this encoder and all returned byte strings."""

    def __init__(
        self, width: int, height: int, kbps: int, fps: int, *,
        threads: int = 1, chroma444: bool = True,
    ):
        if (type(chroma444) is not bool
                or any(type(x) is not int for x in (width, height, kbps, fps, threads))
                or not 16 <= width <= 3840 or not 16 <= height <= 4320
                or width * height > 2_500_000 or (width | height) & 1
                or not 800 <= kbps <= 24000 or not 5 <= fps <= 60 or not 1 <= threads <= 4):
            raise ValueError("unsupported native x264 format")
        if not chroma444 and os.getenv("CHIMERA_X264_MOBILE") == "0":
            raise OSError("mobile x264 disabled")
        self._dll = _library()
        if chroma444:
            create = self._dll.chimera_x264_open
        else:
            # The optional symbol extends the original ABI. Older RGB-only
            # libraries remain usable, with FFmpeg handling mobile sessions.
            try:
                create = self._dll.chimera_x264_open420
            except AttributeError as exc:
                raise OSError("missing native 4:2:0 encoder") from exc
            create.argtypes = [ctypes.c_uint32] * 5
            create.restype = ctypes.c_void_p
        self._handle = create(width, height, kbps, fps, threads)
        if not self._handle:
            raise OSError("native x264 could not open")
        self._length = width * height * 4
        self._first = True

    def encode(self, raw: bytes) -> tuple[bytes, bool]:
        if not self._handle:
            raise OSError("native encoder closed")
        if not isinstance(raw, bytes) or len(raw) != self._length:
            raise ValueError("invalid BGRX image")
        output = ctypes.c_void_p()
        key = ctypes.c_int()
        size = self._dll.chimera_x264_encode(
            self._handle, raw, len(raw), ctypes.byref(output), ctypes.byref(key),
        )
        if not 5 <= size <= 6 * 1024 * 1024 - 25 or not output or (self._first and not key.value):
            raise OSError("invalid native access unit")
        unit = ctypes.string_at(output, size)
        if not unit.startswith((b"\x00\x00\x00\x01", b"\x00\x00\x01")):
            raise OSError("native encoder did not return Annex B")
        if key.value and not _independent_picture(unit):
            raise OSError("incomplete native keyframe")
        self._first = False
        return unit, bool(key.value)

    def close(self):
        if self._handle:
            handle, self._handle = self._handle, None
            self._dll.chimera_x264_close(handle)
