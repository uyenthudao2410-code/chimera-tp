"""Run Windows capture on demand without loading graphics drivers into the daemon.

stdin only carries size-bounded video acknowledgements, IDR requests and quality
changes. stdout carries the existing binary video packets, with a private length
prefix. No clipboard, desktop input, network listener or persistent files.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import threading
import time
from typing import Any, BinaryIO, Iterator

from .remote_video import (
    MAX_WORKER_PAYLOAD,
    FrameWindow,
    read_worker_bytes as _read,
    update_video_config,
    write_worker_message,
)

MAX_PACKET = MAX_WORKER_PAYLOAD
MAX_CONTROL = 2048
VIDEO_TAGS = (0x43, 0x48, 0x54)


def isolate_capture() -> bool:
    """Only an explicit host opt-out may put the GPU driver in the daemon."""
    return os.environ.get("CHIMERA_WS_CAPTURE_WORKER") != "0"


def _write(pipe: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = pipe.write(view)
        if not n:
            raise BrokenPipeError("inactive capture pipe")
        view = view[n:]


def handle_control(packet: bytes, cfg: dict[str, Any], ack: dict[str, Any]) -> None:
    """Keep ACK handling identical in the direct and isolated capture paths."""
    if not packet or len(packet) > MAX_CONTROL:
        return
    tag = packet[0]
    if tag == 0x14 and len(packet) == 3:
        seq = int.from_bytes(packet[1:], "big")
        window = ack.get("window")
        if window is None or window.acknowledge(seq):
            ack["ack_seq"] = seq
            ack["ack_ts"] = time.monotonic()
    elif tag == 0x15:
        cfg["force_full"] = True
    elif tag == 0x11:
        try:
            obj = json.loads(packet[1:].decode("utf-8"))
        except (ValueError, RecursionError):
            return
        update_video_config(cfg, obj)


def frames(
    codec: str, cfg: dict[str, Any], stop: threading.Event, ack: dict[str, Any],
) -> Iterator[bytes]:
    """A hardware or FFmpeg failure can fall back to a full tile repaint."""
    if codec == "h264":
        from .h264_stream import stream_windows_h264

        try:
            yield from stream_windows_h264(cfg, stop, ack)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
        if stop.is_set():
            return
        window = ack.get("window")
        if window is not None and not window.wait(stop, drain=True):
            return
        cfg["force_full"] = True
    from .dxgi_stream import stream_phantom_frames

    yield from stream_phantom_frames(cfg, stop, ack)


class CaptureProcess:
    """Single-reader, single-controller session. Closing stdin requests a graceful exit."""

    def __init__(self, codec: str, cfg: dict[str, Any]):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.proc = subprocess.Popen(
            [sys.executable, "-m", __name__, "h264" if codec == "h264" else "tile",
             json.dumps(cfg, separators=(",", ":"))],
            cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def control(self, data: bytes) -> None:
        if not data or data[0] not in (0x11, 0x14, 0x15) or len(data) > MAX_CONTROL:
            return
        assert self.proc.stdin is not None
        _write(self.proc.stdin, struct.pack("!H", len(data)) + data)

    @property
    def output(self) -> BinaryIO:
        """Expose the length-prefixed stream to the shared WebSocket writer."""
        assert self.proc.stdout is not None
        return self.proc.stdout

    def finish(self) -> None:
        proc = self.proc
        if proc.stdin is not None:
            proc.stdin.close()
        # Allow driver release and FFmpeg shutdown. Drain is performed by the
        # pusher until the WebSocket stops; an interrupted write may need a kill.
        try:
            proc.wait(timeout=1.75)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()


def _child(codec: str, cfg: dict[str, Any]) -> None:
    stop = threading.Event()
    ack: dict[str, Any] = {
        "ack_seq": 0, "window": FrameWindow(adaptive=cfg.get("adaptive", False)), "isolated": True,
    }
    # A daemon reader can be waiting at interpreter shutdown. Use raw pipe I/O
    # to avoid a buffered-reader lock on stdin during Python finalization.
    pipe_in = getattr(sys.stdin.buffer, "raw", sys.stdin.buffer)
    pipe_out = sys.stdout.buffer

    def input_loop() -> None:
        try:
            while not stop.is_set():
                header = _read(pipe_in, 2)
                if not header:
                    break
                length = int.from_bytes(header, "big")
                if not 1 <= length <= MAX_CONTROL:
                    break
                data = _read(pipe_in, length)
                if not data:
                    break
                handle_control(data, cfg, ack)
        except (OSError, ValueError):
            pass
        finally:
            stop.set()

    threading.Thread(target=input_loop, name="chimera-video-control", daemon=True).start()
    stream = frames(codec, cfg, stop, ack)
    output_lock = threading.Lock()
    try:
        for packet in stream:
            if stop.is_set() or not packet or packet[0] not in VIDEO_TAGS:
                break
            if not write_worker_message(pipe_out, output_lock, packet):
                break
    finally:
        stop.set()
        stream.close()


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) != 3:
        raise SystemExit(2)
    _child(sys.argv[1], json.loads(sys.argv[2]))
