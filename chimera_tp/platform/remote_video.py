"""Per-viewer flow control for the existing Phantom WebSocket video protocol.

The single producer must wait for a credit before capture/encode and register the
packet before writing it. Only the input thread acknowledges, using 0x14 + u16.
A cumulative ACK can retire a superseded frame, but never a future frame.
"""
from __future__ import annotations

import os
import struct
import threading
import time
from collections import deque
from typing import Any, Callable, NamedTuple


# Prefer a single write for control traffic and small patches. Records
# larger than PIPE_BUF can still be split by the OS, hence the shared lock.
_INLINE_RECORD_BYTES = 16 * 1024
MAX_WORKER_PAYLOAD = 6 * 1024 * 1024


def write_worker_message(stream: Any, lock: threading.Lock, payload: bytes) -> bool:
    """Write one length-prefixed record, including on a short pipe write.

    Keep a command, ACK or small text patch together in the first pipe write.
    Large video frames never need a second contiguous copy here. Writers
    share the same lock through the flush, even if a write makes no progress.
    """
    if not 0 < len(payload) <= MAX_WORKER_PAYLOAD:
        return False
    header = struct.pack("!I", len(payload))
    parts = (header + payload,) if len(payload) + len(header) <= _INLINE_RECORD_BYTES else (header, payload)
    try:
        with lock:
            for part in parts:
                written = stream.write(part)
                if written == len(part):
                    continue
                if not written or not 0 < written < len(part):
                    return False
                tail = memoryview(part)[written:]
                while tail:
                    n = stream.write(tail)
                    if not n or not 0 < n <= len(tail):
                        return False
                    tail = tail[n:]
            stream.flush()
        return True
    except (OSError, ValueError):
        return False


def read_worker_bytes(stream: Any, size: int) -> bytes | None:
    """Return an owned command or length field, never a truncated prefix."""
    if not 0 <= size <= MAX_WORKER_PAYLOAD:
        return None
    first = stream.read(size)
    if not first or len(first) == size:
        return first if first or size == 0 else None
    buf = bytearray(first)
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf) if len(buf) == size else None


def avc_decoder_config(packet: bytes | memoryview) -> bytes | None:
    """Extract a small, optional High 4:4:4 decoder configuration from an IDR.

    The original Annex B access unit still follows in full. Bound both the
    header scan and the copied metadata independently of the picture size.
    A missing delimiter, a different profile or a long preamble costs no
    extra round trip and leaves ordinary in-band configuration in charge.
    """
    if len(packet) < 41 or packet[0] != 0x48 or not (packet[1] & 1):
        return None
    width, height = struct.unpack_from(">HH", packet, 8)
    if min(width, height) < 2 or max(width, height) > 8192 or width * height > 16_777_216:
        return None
    prefix = bytes(packet[25:25 + 2048])
    boundary = b"\0\0\x01"
    start = prefix.find(boundary)
    if start not in (0, 1) or (start == 1 and prefix[0] != 0):
        return None
    sps = None
    for _ in range(8):
        begin = start + 3
        start = prefix.find(boundary, begin)
        if start <= begin:
            return None
        end = start - int(prefix[start - 1] == 0)
        if end <= begin or prefix[begin] & 0x80:
            return None
        kind = prefix[begin] & 31
        if kind == 7:
            if sps is not None or not 5 <= end - begin <= 512 or prefix[begin + 1] != 244:
                return None
            sps = prefix[begin:end]
        elif kind == 8:
            if sps is None or not 2 <= end - begin <= 256 or start + 3 >= len(prefix):
                return None
            pps = prefix[begin:end]
            head = struct.pack(">BBHHHH", 0x58, 1, width, height, len(sps), len(pps))
            return head + sps + pps
        elif kind not in (6, 9):
            return None
    return None


def encode_h264_packet(
    *,
    seq: int,
    is_key: bool,
    pts_ms: int,
    full_w: int,
    full_h: int,
    mon_left: int,
    mon_top: int,
    mon_w: int,
    mon_h: int,
    cur_x: int,
    cur_y: int,
    mon_count: int,
    au_bytes: bytes,
    is_text_cursor: bool = False,
    cursor_flags: int = 0,
    adaptive_level: int | None = None,
) -> bytes:
    """25-byte CHIMERA Hyper-Video H.264 packet header (magic 0x48 'H') + raw Annex-B Access Unit.

    flags bit 0 (0x01): IDR keyframe
    flags bit 1 (0x02): remote OS cursor is text I-Beam (IDC_IBEAM)
    flags bit 2 (0x04): remote OS cursor is clickable Hand (IDC_HAND)
    flags bit 3 (0x08): remote OS cursor is Resize / Busy
    bit 4: host manages quality; bits 5-6: current reduction level (0-3)
    """
    flags = (0x01 if is_key else 0x00) | (0x02 if is_text_cursor else 0x00) | (cursor_flags & 0x0E)
    if adaptive_level is not None:
        flags |= 0x10 | ((adaptive_level & 3) << 5)
    hdr = struct.pack(
        ">BBHIHHhhHHhhB",
        0x48,  # magic 'H'
        flags,
        seq & 0xFFFF,
        pts_ms & 0xFFFFFFFF,
        full_w & 0xFFFF,
        full_h & 0xFFFF,
        max(-32768, min(32767, mon_left)),
        max(-32768, min(32767, mon_top)),
        mon_w & 0xFFFF,
        mon_h & 0xFFFF,
        max(-32768, min(32767, cur_x)),
        max(-32768, min(32767, cur_y)),
        mon_count & 0xFF,
    )
    return hdr + au_bytes


class StreamProfile(NamedTuple):
    width: int
    fps: int
    bitrate_kbps: int
    chroma444: bool


def stream_profile(cfg: dict[str, Any], level: int = 0, *, weak_cpu: bool = False) -> StreamProfile:
    """Keep user ceilings across congestion and recovery, including on screen resize."""
    level = max(0, min(3, level))
    width = max(480, min(3840, int(cfg["max_width"])))
    fps = max(5, min(60, round(float(cfg["fps"]))))
    kbps = max(800, min(24000, int(cfg["bitrate_kbps"])))
    chroma = bool(cfg.get("chroma444", False))
    if weak_cpu and chroma:
        fps = min(fps, 30)
    # The severe step reduces bytes per frame before sacrificing cadence.
    # At 15 fps a 2.4 Mb/s encoder can still consume 160 kbit per image.
    # Keep 24 fps when permitted and bound the peak even for a 24 Mb/s preset.
    rate = min((24000, 8000, 4200, 2200)[level], kbps * (100, 65, 38, 20)[level] // 100)
    return StreamProfile(
        min(width, (3840, 1920, 1440, 1280)[level]),
        min(fps, (60, 30, 24, 24)[level]),
        max(800, rate),
        chroma,
    )


def video_size(width: int, height: int, limit: int) -> tuple[int, int]:
    """Preserve aspect ratio for portrait and ultrawide monitors, without upscaling."""
    out_w = max(2, min(width, limit) & ~1)
    return out_w, max(2, round(height * out_w / max(1, width)) & ~1)


def update_video_config(cfg: dict[str, Any], obj: Any) -> bool:
    """Apply a bounded 0x11 update as one operation, ignoring malformed packets."""
    if not isinstance(obj, dict):
        return False
    edits: dict[str, Any] = {}
    try:
        for key, low, high in (
            ("max_width", 480, 3840),
            ("bitrate_kbps", 800, 24000),
            ("fps", 5, 60),
            ("quality", 35, 94),
            ("monitor", 0, 255),
        ):
            if key in obj:
                edits[key] = max(low, min(high, int(obj[key])))
    except (TypeError, ValueError, OverflowError):
        return False
    for key in ("cursor", "chroma444", "lossless"):
        if key in obj and isinstance(obj[key], bool):
            edits[key] = obj[key]
    if obj.get("force_full") is True:
        edits["force_full"] = True
        # A requested profile refresh is distinct from decoder failure.
        # Publish the sequence together with the new bounds so a static
        # desktop can resend its latest frame without waiting for motion.
        if "_video_epoch" in cfg:
            edits["_video_epoch"] = cfg["_video_epoch"] + 1
    cfg.update(edits)
    return bool(edits)


class CapturePacer:
    """Anchor short copies to a deadline, never accumulate catch-up credit.

    One owner calls delay before pulling the newest image and commit only
    when accepting a changed one. Encoder PTS and delivery measurements keep
    using real time. A missed period or an idle source starts a fresh schedule.
    """

    def __init__(self):
        self._last = self._due = float("-inf")
        self._correct = os.getenv("CHIMERA_CAPTURE_PACING") != "0"
        self._slack = 0.0

    def delay(self, now: float, fps: float) -> float:
        period = 1.0 / max(5, min(60, fps))
        self._due = self._last + period
        # On a 60 Hz source the guard is at most 1.67 ms. At 30 Hz it
        # covers one normal 4 MiB copy plus timer jitter, never a slow ACK.
        self._slack = min(.003, period * .10)
        return max(0.0, self._due - now)

    def commit(self, ready: float) -> None:
        slip = ready - self._due
        self._last = self._due if self._correct and 0 <= slip <= self._slack else ready
        self._due = float("-inf")


class FrameWindow:
    """Two outstanding frames, including across 65535 -> 0. Never invent an ACK.

    The optional controller samples *delivery to ACK*, including browser work.
    Sparse updates and keyframes don't indicate sustained bandwidth pressure.
    Adapt only after repeated slow deliveries. Require a longer healthy run
    before raising quality, to avoid restarting the encoder on brief jitter.
    """

    LIMIT = 2
    STALL_SECONDS = 12.0

    def __init__(self, *, adaptive: bool = False, clock: Callable[[], float] = time.perf_counter):
        self._clock = clock
        self._ready = threading.Condition()
        self._pending: deque[tuple[int, float, bool, int]] = deque()
        self._adaptive = adaptive
        self._last_sample: float | None = None
        self._last_change = float("-inf")
        self._slow = self._severe = 0
        self._fast_since: float | None = None
        self._fast = 0
        self.level = 0
        self.delivery_ms: float | None = None

    @property
    def in_flight(self) -> int:
        with self._ready:
            return len(self._pending)

    def wait(self, stop: threading.Event, *, drain: bool = False) -> bool:
        """Interruptible wait. A dead viewer must reconnect instead of building a queue."""
        with self._ready:
            # Switching between inter-predicted video and a canvas copy requires
            # a committed base. A full drain is only used at these boundaries.
            limit = 1 if drain else self.LIMIT
            while self._pending and not stop.is_set():
                if self._clock() - self._pending[0][1] >= self.STALL_SECONDS:
                    stop.set()
                    break
                if len(self._pending) < limit:
                    break
                self._ready.wait(0.05)
            return not stop.is_set()

    def sent(self, seq: int, *, sample: bool = True, size: int = 0) -> None:
        with self._ready:
            if len(self._pending) >= self.LIMIT:
                raise RuntimeError("video frame window exhausted")
            self._pending.append((seq & 0xFFFF, self._clock(), sample, size))

    def acknowledge(self, seq: int) -> bool:
        with self._ready:
            for offset, entry in enumerate(self._pending):
                if entry[0] == seq:
                    break
            else:
                return False
            for _ in range(offset + 1):
                self._pending.popleft()
            _, started, sample, size = entry
            now = self._clock()
            self.delivery_ms = (now - started) * 1000
            if sample and self._adaptive:
                self._observe(now, self.delivery_ms, size)
            self._ready.notify()
            return True

    def _observe(self, now: float, delay_ms: float, size: int) -> None:
        if self._last_sample is None or now - self._last_sample > max(0.7, delay_ms / 1000 + 0.3):
            self._slow = self._severe = self._fast = 0
            self._fast_since = None
        self._last_sample = now
        self._slow = self._slow + 1 if delay_ms >= 105 else 0
        # Large, repeatedly late inter frames are a poor time to emit a
        # succession of expensive IDRs. Skip intermediate restarts. Tiny caret
        # updates and isolated latency spikes never trigger this shortcut.
        if not self._slow:
            self._severe = 0
        elif delay_ms >= 135 and size >= 12_288:
            self._severe += 1
        if delay_ms <= 60:
            self._fast += 1
            if self._fast_since is None:
                self._fast_since = now
        else:
            self._fast = 0
            self._fast_since = None
        elapsed = now - self._last_change
        if (self._severe >= 4 or (self._slow >= 5 and self._severe >= 3)) and elapsed >= 1.8 and self.level < 3:
            self.level = 3
        elif self._slow >= 5 and elapsed >= 1.8 and self.level < 3:
            self.level += 1
        elif (
            self.level > 0 and self._fast >= 36 and self._fast_since is not None
            and now - self._fast_since >= 4 and elapsed >= 6
        ):
            self.level -= 1
        else:
            return
        self._slow = self._severe = self._fast = 0
        self._fast_since = None
        self._last_change = now
