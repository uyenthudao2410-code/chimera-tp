"""One bounded PipeWire -> rawvideo -> FLV stream per Linux viewer.

The appsink already keeps the newest sample. Wait for credit *before* pulling
from it. No compressed P frame is discarded from a prediction chain.
"""
from __future__ import annotations

import os
import queue
import threading
import time
from typing import Any, Callable

from .remote_damage import FrameBand, desktop_png, sparse_tiles
from .remote_pan import pan_tiles
from .remote_panes import pane_tiles
from .remote_scroll import COPY, EXACT, HYBRID, MotionHistory, RowCoverage, scroll_hint, scroll_tiles, text_patch
from .remote_tiles import FULL, MORE, SHARP, PNG, Tile, encode_tile_packet, idle_bands
from .remote_video import CapturePacer, FrameWindow, encode_h264_packet, stream_profile, video_size


class RawVideoEncoder:
    """Write one whole BGRX image and obtain its corresponding access unit.

    A reader drains stdout concurrently with stdin writes. Only one image can
    be in the encoder at a time. A dead or buffering encoder cannot strand the
    capture loop on a read, and an old reader never writes into the next epoch.
    """

    def __init__(self, command: list[str]):
        import subprocess

        self._stop = threading.Event()
        self._drained = False
        self._output: queue.Queue[tuple[bytes, bool] | None] = queue.Queue(maxsize=2)
        try:
            self._proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0,
            )
        except subprocess.SubprocessError as exc:
            raise OSError("FFmpeg startup failed") from exc
        self._input: queue.Queue[bytes | None] = queue.Queue(maxsize=1)
        self._writer = threading.Thread(target=self._write, name="chimera-rawvideo", daemon=True)
        self._reader = threading.Thread(target=self._read, name="chimera-flv", daemon=True)
        self._reader.start()
        self._writer.start()

    def _write(self) -> None:
        # A child can hang before it consumes stdin, e.g. during GPU probing.
        # Keep the capture thread's deadline valid for both pipes on Windows
        # and POSIX. There is still only one encode() in progress at a time.
        stream = self._proc.stdin
        assert stream is not None
        try:
            while not self._stop.is_set():
                raw = self._input.get()
                if raw is None:
                    break
                view = memoryview(raw)
                while view:
                    written = stream.write(view)
                    if not written:
                        raise BrokenPipeError("short rawvideo write")
                    view = view[written:]
                del view, raw
        except (OSError, ValueError):
            try:
                self._output.put_nowait(None)
            except queue.Full:
                pass
        finally:
            # Only the writer owns stdin. EOF wakes FFmpeg even when a
            # signal would leave its rawvideo read blocked on an idle screen.
            try:
                stream.close()
            except OSError:
                pass

    def _read(self) -> None:
        try:
            from .h264_stream import iter_flv_h264_access_units

            assert self._proc.stdout is not None
            for unit in iter_flv_h264_access_units(self._proc.stdout, self._stop):
                if self._stop.is_set():
                    break
                self._output.put_nowait(unit)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            try:
                self._output.put_nowait(None)
            except queue.Full:
                pass

    def encode(self, raw: bytes, *, timeout: float = 2.5) -> tuple[bytes, bool]:
        if self._stop.is_set():
            raise BrokenPipeError("rawvideo encoder closed")
        self._drained = False
        self._input.put_nowait(raw)
        try:
            unit = self._output.get(timeout=timeout)
        except queue.Empty as exc:
            self._stop.set()
            raise TimeoutError("no FLV access unit for input frame") from exc
        if unit is None:
            raise BrokenPipeError("FFmpeg ended before returning a frame")
        self._drained = True
        return unit

    def close(self) -> None:
        import subprocess

        self._stop.set()
        try:
            self._input.put_nowait(None)
        except queue.Full:
            pass
        proc = self._proc
        try:
            try:
                # On a busy Windows host the writer may need an extra
                # scheduling turn to deliver EOF after a completed frame.
                # An outstanding write still gets the short deadline.
                proc.wait(timeout=1.0 if self._drained and os.name == "nt" else 0.25)
            except subprocess.TimeoutExpired:
                # A wedged encoder may never read enough to let the writer
                # close the pipe. Escalate only for this instance's child.
                proc.terminate()
                proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1)
        finally:
            self._writer.join(timeout=1)
            self._reader.join(timeout=1)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    stream.close()


def motion_tiles(
    raw: bytes, previous: bytes, width: int, height: int, *, desktop: bool,
    history: MotionHistory, budget: int, repeat_rows: bool = False, atlas: bool = False,
) -> list[Tile] | None:
    """Share exact movement checks between desktop video and negotiated Code."""
    pitch = width * 4
    tiles = None
    if desktop and history.shifts:
        hint = scroll_hint(raw, previous, width, height, pitch, history.shifts)
        if hint:
            # A false hint, even after validation or compression fails, must
            # leave the original pan, scroll and pane probes available.
            tiles = scroll_tiles(raw, previous, width, height, pitch, max_bytes=budget,
                                 repeat_rows=repeat_rows, atlas=atlas, hint=hint)
    if desktop and history.panes:
        tiles = pane_tiles(raw, previous, width, height, pitch, max_bytes=budget)
    if not tiles and desktop:
        tiles = pan_tiles(raw, previous, width, height, max_bytes=budget)
    if not tiles:
        tiles = scroll_tiles(raw, previous, width, height, pitch, max_bytes=budget,
                             repeat_rows=desktop and repeat_rows, atlas=atlas)
    if not tiles and desktop and not history.panes:
        tiles = pane_tiles(raw, previous, width, height, pitch, max_bytes=budget)
    history.remember(tiles, width)
    return tiles


def stream_h264(
    session: Any,
    stop: threading.Event,
    window: FrameWindow,
    cfg: dict[str, Any],
    pli: threading.Event,
    latest: list[Any],
    emit: Callable[[bytes], bool],
    ffmpeg: str | None | Callable[[], str | None],
    build_command: Callable[..., list[str]],
    *,
    start_seq: int = 0,
    switch_requested: threading.Event | None = None,
) -> int:
    """Return the last wire sequence for a seamless tile fallback on encoder failure."""
    epoch = time.perf_counter()
    weak_cpu = (os.cpu_count() or 2) <= 4
    encoder = None
    native_encoder = False
    disable_native = False
    active = None
    previous = None
    patching = False
    coverage: RowCoverage | None = None
    scroll_misses = 0
    motion = MotionHistory()
    next_probe = 0.0
    refinement = None
    native_repaired = False
    next_refine = float("inf")
    last_refine = last_scene = float("-inf")
    pacer = CapturePacer()
    last_restart = float("-inf")
    seq = start_seq & 0xFFFF

    def send_patch(flags: int, tiles: list[Tile]) -> bool:
        nonlocal seq, patching
        if not patching and not window.wait(stop, drain=True):
            return False
        if (pli.is_set() or stop.is_set()
                or (switch_requested is not None and switch_requested.is_set())):
            return False
        seq = (seq + 1) & 0xFFFF
        packet = encode_tile_packet(
            seq=seq, flags=flags | HYBRID, full_w=fw, full_h=fh,
            mon_left=session.mon_left, mon_top=session.mon_top, mon_w=fw, mon_h=fh,
            cur_x=session.cur_x, cur_y=session.cur_y, mon_count=session.mon_count, tiles=tiles,
        )
        patching = True
        # Large scrolling updates are a sustained load too. Exclude only
        # isolated caret edits and idle repaint traffic from the controller.
        window.sent(seq, sample=bool(flags & COPY), size=len(packet))
        if not emit(packet):
            stop.set()
            return False
        return True

    def refine_if_due(*, after_edit: bool = False) -> None:
        nonlocal last_refine, next_refine, refinement, coverage, native_repaired
        nonlocal encoder, native_encoder
        # Once the old video or strip is ACKed, a fresh glyph edit may use
        # one credit. Its ordered repaint can use the other. Never queue a
        # second strip or depend on an unacknowledged video base.
        if (now < next_refine or window.in_flight > int(after_edit)
                or pli.is_set() or stop.is_set()
                or (switch_requested is not None and switch_requested.is_set())):
            return
        if refinement is None:
            last_refine = now
            # Every video packet has been acknowledged. Release
            # the native reference surfaces before allocating PNG
            # scratch space. New motion opens a fresh IDR chain.
            if native_encoder and encoder is not None:
                encoder.close()
                encoder = None
                native_encoder = False
            # On an uncongested link a compact desktop fits into
            # one ordered repaint, avoiding an RTT per small strip.
            # Leave enough headroom for input and new motion.
            if desktop and not active_level:
                fixed = desktop_png(raw, fw, fh, profile.bitrate_kbps, idle=True, columns=columns)
                if fixed:
                    if mobile and encoder is not None:
                        # Replacing WebGL retires the decoder. Any
                        # later motion must start a fresh IDR chain.
                        encoder.close()
                        encoder = None
                    if send_patch(FULL | PNG | SHARP | EXACT, fixed):
                        coverage = RowCoverage(fw, fh)
                        coverage.apply(fixed, copying=False)
                        native_repaired = True
                        next_refine = float("inf")
                    return
            if not profile.chroma444:
                # A 4:2:0 GL surface cannot be patched piecemeal.
                # Retain video when a bounded PNG would not fit.
                next_refine = float("inf")
                return
            refinement = idle_bands(
                raw, fw, fh, latest=lambda: latest[0][2],
                fast_png=bool(desktop and os.getenv("CHIMERA_PNG_NATIVE") != "0"),
            )
        part = next(refinement, None)
        if part and send_patch(*part) and not part[0] & MORE:
            # Later edits are ordered behind the final strip. A
            # rejected strip requests a full keyframe via PLI.
            coverage = RowCoverage(fw, fh)
            coverage.rows[:] = b"\x01" * fh
            native_repaired = True
        if not part or not part[0] & MORE:
            refinement = None
            next_refine = float("inf")

    pull_update = getattr(session, "pull_update", None)
    # 4:2:0 and 4:4:4 viewers share the lossless tile path, never a decoder
    # surface. Only a negotiated 4:2:0 client may return via a complete PNG.
    tile_capable = bool(cfg.get("desktop") or cfg.get("tiles420"))
    columns = tile_capable and bool(cfg.get("columns"))
    keep_base = tile_capable and os.getenv("CHIMERA_KEEP_PATCH_BASE") != "0"
    fast_scene = weak_cpu and columns and os.getenv("CHIMERA_FAST_SCENE") != "0"

    def fits_edit(tiles: list[Tile]) -> bool:
        # sparse_tiles has a fixed 16 KiB payload ceiling. A congested
        # stream may have less than that, including both wire headers.
        return not active_level or 22 + sum(12 + len(t[-1]) for t in tiles) <= budget

    def pull(timeout_ms: int):
        if (pull_update and active and previous is not None and native_repaired and patching
                and tile_capable and not pli.is_set() and refinement is None
                and next_refine == float("inf") and coverage is not None and 0 not in coverage.rows):
            # Compact edits refer only to the last ordered display command.
            return pull_update(timeout_ms, (active[0], active[1], previous))
        return session.pull_frame(timeout_ms=timeout_ms)

    try:
        while window.wait(stop):
            # A codec handoff returns the last committed wire sequence. The
            # caller drains credits and uses latest[0] even on a still screen.
            if switch_requested is not None and switch_requested.is_set():
                break
            # PipeWire and appsink each retain only the newest buffer. Pace
            # before taking ownership: copying an early 4 MiB buffer and then
            # asking again at the deadline pins two candidates plus the base.
            # Skip pacing on reconfiguration and explicit keyframe requests.
            if active is not None and not pli.is_set() and active[-1] == cfg.get("_video_epoch", 0):
                cadence = active[5]
                if weak_cpu and patching and cfg.get("desktop") and native_repaired:
                    cadence = stream_profile(cfg, window.level).fps
                wait = pacer.delay(time.perf_counter(), cadence)
                wake = switch_requested if switch_requested is not None else stop
                if wait > 0 and (wake.wait(wait) or stop.is_set()):
                    break
            # A still source can be refreshed from the owned image. Re-read
            # the profile after the wait and pull, since ACKs and configuration
            # changes can arrive on a different thread during either one.
            reuse = latest[0] is not None and (
                active is None or active[-1] != cfg.get("_video_epoch", 0)
            )
            got = pull(0 if reuse else (8 if refinement is not None else 40))
            now = time.perf_counter()
            active_level = window.level
            settings = cfg.copy()
            profile = stream_profile(settings, active_level, weak_cpu=weak_cpu)
            if got is not None:
                fw, fh, raw = got
                size = len(raw.base) if isinstance(raw, FrameBand) else len(raw)
                if fw < 2 or fh < 2 or size != fw * fh * 4:
                    continue
                latest[0] = got
            if switch_requested is not None and switch_requested.is_set():
                break
            if latest[0] is None:
                if now - epoch > 3:
                    break
                continue
            fw, fh, raw = latest[0]
            out_w, out_h = video_size(fw, fh, profile.width)
            epoch_id = settings.get("_video_epoch", 0)
            desired = (fw, fh, out_w, out_h, profile.bitrate_kbps, profile.fps, profile.chroma444, epoch_id)
            new_profile = active is None or active[-1] != epoch_id
            restart = desired != active or (pli.is_set() and now - last_restart >= 1.2)
            native_size = (fw, fh) == (out_w, out_h)
            # Keep Eco, congestion and user width ceilings on ordinary AVC.
            # The native PNG has its own encoded-byte and pixel budgets.
            mobile = bool(settings.get("tiles420") and not profile.chroma444
                          and not active_level and profile.bitrate_kbps >= 4000)
            desktop = bool(settings.get("copyrect") and settings.get("adaptive") and native_size
                           and ((settings.get("desktop") and profile.chroma444) or mobile))
            mobile = mobile and desktop
            budget = 65_536 if not active_level else min(
                65_536, max(4096, profile.bitrate_kbps * 150 // profile.fps),
            )
            # A rate or cadence change does not invalidate an exact PNG
            # canvas. Reuse it for bounded edits without opening an AVC
            # encoder and sending a keyframe on an already slow link.
            # No change to dimensions, user profile, PLI or severe fallback.
            retained = (
                keep_base and (active_level or restart) and active_level < 3
                and patching and native_repaired and encoder is None and previous is not None
                and native_size and not new_profile and active[:4] == desired[:4]
                and active[6] == profile.chroma444 and not pli.is_set()
                and settings.get("adaptive") and settings.get("copyrect")
                and (desktop or (settings.get("tiles420") and not profile.chroma444
                                 and settings["bitrate_kbps"] >= 4000))
                and refinement is None and next_refine == float("inf")
                and coverage is not None and 0 not in coverage.rows
            )
            if retained:
                active = desired
                restart = False
            if isinstance(raw, FrameBand):
                # Compress outside the PipeWire lock. Only the exact desktop
                # path above can supply a band. A hot reconfiguration, PLI,
                # or an over-budget edit must retain the entire current image.
                if (desktop or retained) and not restart and not pli.is_set():
                    if raw is previous:
                        continue
                    change = raw.patches(previous, fw)
                    if change and fits_edit(change):
                        scroll_misses = 0
                        next_probe = 0.0
                        pacer.commit(now)
                        if send_patch(PNG | SHARP | EXACT, change):
                            previous = raw
                        continue
                raw = bytes(raw)
                latest[0] = fw, fh, raw
            if isinstance(previous, FrameBand):
                previous = bytes(previous)
            if restart:
                # A browser rejecting RGB H.264 asks for an IDR. Retry with
                # the long-standing FFmpeg path, without resetting the socket.
                if native_encoder and pli.is_set():
                    disable_native = True
                native_encoder = False
                scroll_misses = 0
                motion = MotionHistory()
                next_probe = 0.0
                pli.clear()
                if encoder is not None:
                    encoder.close()
                    encoder = None
                active = desired
                last_restart = now
                # Cancel a half-built idle refinement from the old profile.
                # The next complete desktop drains all preceding video ACKs.
                refinement = None
                next_refine = float("inf")
                native_repaired = False
                if new_profile and desktop:
                    initial = desktop_png(raw, fw, fh, profile.bitrate_kbps, columns=columns)
                    if initial and send_patch(FULL | PNG | SHARP | EXACT, initial):
                        previous = raw
                        coverage = RowCoverage(fw, fh)
                        coverage.apply(initial, copying=False)
                        native_repaired = True
                        pacer.commit(now)
                        continue
            elif got is None or raw == previous:
                refine_if_due()
                continue

            last_push = time.perf_counter()
            pacer.commit(last_push)
            # Limit native refinement to desktop profiles and to one attempt
            # per quiet period. Never exceed a manually chosen width ceiling.
            hybrid = bool(retained or (settings.get("copyrect") and
                                       (profile.chroma444 or (mobile and native_repaired))))
            allow_idle = (hybrid or mobile) and settings.get("adaptive") and fw <= settings["max_width"]
            # The visible surface can be native even if the encoder is still
            # scaled. Keep caret edits on that surface until real motion resumes.
            # While a repair is in progress the viewer can mirror small edits
            # to both surfaces. Copies always require a complete native base.
            native_view = (out_w, out_h) == (fw, fh) or (native_repaired and allow_idle)
            can_patch = native_view or (allow_idle and refinement is not None)
            if hybrid and can_patch and not restart and not pli.is_set() and previous is not None:
                # A slow link must not be flooded by large lossless strips
                # when an already-small screen cannot be downscaled further.
                scroll = None
                edit = sparse_tiles if cfg.get("adaptive") else text_patch
                patch = edit(raw, previous, fw, fh)
                if patch and not fits_edit(patch):
                    patch = None
                if not patch and native_view and now >= next_probe:
                    scroll = motion_tiles(
                        raw, previous, fw, fh, desktop=bool(desktop or retained), history=motion, budget=budget,
                        repeat_rows=bool(settings.get("repeat_rows") and (not active_level or retained)
                                         and coverage is not None and 0 not in coverage.rows),
                        atlas=bool(settings.get("atlas")),
                    )
                    patch = scroll
                if patch:
                    scroll_misses = 0
                    next_probe = 0.0
                    flags = PNG | SHARP | (COPY if scroll else 0)
                    if scroll:
                        refinement = None
                        if allow_idle and next_refine != float("inf"):
                            next_refine = max(last_push + 0.35, last_refine + 2.0)
                    if scroll and motion.panes and coverage is not None and 0 in coverage.rows:
                        # A single row mask cannot prove coverage independently
                        # in two columns. Keep it unknown until a full repaint.
                        coverage = RowCoverage(fw, fh)
                    exact = (coverage is not None and
                             (0 not in coverage.rows if scroll and motion.panes
                              else coverage.apply(patch, copying=bool(scroll))))
                    if exact:
                        # The last lossy row has scrolled off-screen. A full
                        # idle repaint would only retransmit verified pixels.
                        flags |= EXACT
                        next_refine = float("inf")
                    if send_patch(flags, patch):
                        previous = raw
                        # A blinking caret changes only its own pixels. Keep
                        # the original deadline for the rest of the display,
                        # even when every capture contains a small edit.
                        if not scroll and not exact:
                            refine_if_due(after_edit=True)
                    continue
                # A window switch or a transition to a different desktop can
                # change nearly every pixel once. Avoid starting a video codec
                # until we know that changes are sustained. Limit attempts as
                # well as bytes, even when the image cannot be compressed.
                if (desktop and encoder is None and native_repaired and not active_level
                        and now - last_scene >= 2.0):
                    last_scene = now
                    scene = desktop_png(
                        raw, fw, fh, profile.bitrate_kbps, scene=True, columns=columns,
                        prefer_video=fast_scene and not mobile and not disable_native,
                    )
                    if scene and send_patch(FULL | PNG | SHARP | EXACT, scene):
                        motion = MotionHistory()
                        coverage = RowCoverage(fw, fh)
                        coverage.apply(scene, copying=False)
                        previous = raw
                        next_refine = float("inf")
                        refinement = None
                        scroll_misses = 0
                        next_probe = 0.0
                        continue
                if now >= next_probe:
                    # Dense independent changes (video, animations, split views)
                    # rarely share a movement vector. Probe periodically instead
                    # of doing multiple large byte searches on every sample.
                    scroll_misses += 1
                    if scroll_misses >= (1 if desktop else 3):
                        next_probe = now + (0.40 if desktop else 0.20)
            refinement = None
            native_repaired = False
            # The next update replaces the display in full. Release the old
            # baseline before opening x264 or re-sampling a newer image.
            previous = None
            if patching:
                if not window.wait(stop, drain=True):
                    break
                patching = False
            next_refine = max(last_push + 0.35, last_refine + 2.0) if allow_idle else float("inf")
            opening = encoder is None
            # desktop is true only for a native-size negotiated surface.
            # Mobile additionally requires tiles420, no reduction and >=4 Mb/s.
            # Keep scaled, Eco and unnegotiated streams on the FFmpeg path.
            if opening and desktop and not disable_native:
                try:
                    # Bound the first IDR burst on a shared CPU. Spare link
                    # capacity is available for the final lossless repaint.
                    peak = min(8000, profile.bitrate_kbps) if weak_cpu else profile.bitrate_kbps
                    from .linux_x264 import NativeEncoder

                    threads = 1 if weak_cpu else 2
                    if mobile:
                        encoder = NativeEncoder(fw, fh, peak, profile.fps,
                                                threads=threads, chroma444=False)
                    else:
                        encoder = NativeEncoder(fw, fh, peak, profile.fps, threads=threads)
                    native_encoder = True
                except (OSError, ValueError, ImportError):
                    disable_native = True
            # A CPU-heavy scan, a drained patch or codec startup may have
            # consumed several refresh periods. Replace an *unencoded* image
            # once. Once encoded, every dependent frame stays in sequence.
            if desktop and time.perf_counter() - last_push > 0.012:
                # Reuse the sample slot. Keeping a separate local alive here
                # would pin a superseded multi-megabyte image between probes.
                got = session.pull_frame(timeout_ms=0)
                if got is not None:
                    nw, nh = got[:2]
                    if nw >= 2 and nh >= 2 and len(got[2]) == nw * nh * 4:
                        latest[0] = got
                        if (nw, nh) != (fw, fh):
                            active = None
                            previous = None
                            continue
                        raw = got[2]
                        last_push = time.perf_counter()
                        pacer.commit(last_push)
            if native_encoder:
                try:
                    au, key = encoder.encode(raw)
                except (OSError, ValueError):
                    encoder.close()
                    encoder = None
                    native_encoder = False
                    disable_native = True
                    opening = True
            if not native_encoder:
                if opening:
                    # A native desktop needs neither the FLV reader nor
                    # Windows encoder probes. Resolve the fallback once.
                    if callable(ffmpeg):
                        ffmpeg = ffmpeg()
                    if not ffmpeg:
                        # A desktop can remain entirely PNG/native even on
                        # a host without an FFmpeg executable. If the first
                        # AVC frame needs it, resume tiles from latest[0].
                        break
                    command = build_command(
                        ffmpeg, fw, fh, out_w, out_h, profile.bitrate_kbps, profile.fps,
                        chroma444=profile.chroma444,
                    )
                    encoder = RawVideoEncoder(command)
                au, key = encoder.encode(raw)
            if (stop.is_set() or (opening and not key)
                    or (switch_requested is not None and switch_requested.is_set())):
                break
            previous = raw
            pkt = encode_h264_packet(
                seq=(seq + 1) & 0xFFFF, is_key=key,
                pts_ms=int((last_push - epoch) * 1000),
                full_w=out_w, full_h=out_h,
                mon_left=session.mon_left, mon_top=session.mon_top, mon_w=fw, mon_h=fh,
                cur_x=session.cur_x, cur_y=session.cur_y, mon_count=session.mon_count,
                au_bytes=au, adaptive_level=active_level if cfg.get("adaptive") else None,
            )
            if len(pkt) > 6 * 1024 * 1024:
                break
            seq = (seq + 1) & 0xFFFF
            coverage = RowCoverage(fw, fh) if hybrid and (fw, fh) == (out_w, out_h) else None
            window.sent(seq, sample=not key, size=len(pkt))
            if not emit(pkt):
                stop.set()
                break
    except OSError:
        # Missing libx264, unsupported chroma, or a stalled FFmpeg. Keep input,
        # clipboard and the same WebSocket alive when switching to tiles.
        pass
    finally:
        if encoder is not None:
            encoder.close()
        # Tile fallback and users of latest after this call expect packed BGRX.
        if latest[0] and isinstance(latest[0][2], FrameBand):
            width, height, band = latest[0]
            latest[0] = width, height, bytes(band)
    return seq
