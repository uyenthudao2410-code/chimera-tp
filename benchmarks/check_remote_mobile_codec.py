"""Feed measured Annex B units to the actual Chrome or Android touch viewer.

Only the local synthetic fixture is reachable. The probe samples the viewer's
presentation canvas during each ACK and checks the two visible marker rows.
It admits at most two frames and forces canvas readback. This measures
correctness, not production frame rate, device latency or physical scanout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import queue
import struct

from chimera_tp.platform.remote_video import encode_h264_packet
from .bench_display_mobile_codec import ARMS, SCENES, WIDTH, HEIGHT, analyze, summary
from .remote_android_lab import Fixture, serve
from .remote_video_lab import browser_viewer


PROBE = r"""
(() => {
  if (location.hostname !== '127.0.0.1') throw Error('local viewer only');
  const Native = window.WebSocket;
  const canvas = document.createElement('canvas');
  canvas.width = 256;
  canvas.height = 32;
  const context = canvas.getContext('2d', {willReadFrequently:true});
  const markers = [];
  const incoming = new Map();
  function marker(source) {
    context.drawImage(source, 32, 32, 256, 32, 0, 0, 256, 32);
    const rgba = context.getImageData(0, 0, 256, 32).data;
    let code = 0;
    for (let bit = 0; bit < 16; bit++) {
      const offset = 4 * (8 * 256 + 8 + 16 * bit) + 1;
      const a = rgba[offset], b = rgba[offset + 16 * 256 * 4];
      if (a > 173 && b < 82) code |= 1 << bit;
      else if (a >= 82 || b <= 173) return -1;
    }
    return code;
  }
  function report() {
    const s = window.__chimeraWSStats || {};
    return {
      markers, received:s.received, drawn:s.drawn, dropped:s.dropped,
      errors:s.errors, queue:s.queue, codec:s.codec, lastAck:s.lastAck,
      modeChanges:s.modeChanges, decoderFallbacks:s.decoderFallbacks,
      agent:navigator.userAgent, pending:incoming.size
    };
  }
  window.readCodecLab = report;
  window.WebSocket = class extends Native {
    constructor(url, ...args) {
      if (new URL(url, location.href).host !== location.host) throw Error('remote socket');
      super(url, ...args);
      this.addEventListener('message', e => {
        if (!(e.data instanceof ArrayBuffer)) return;
        const dv = new DataView(e.data);
        if (dv.byteLength >= 22 && [0x48,0x54].includes(dv.getUint8(0))) {
          incoming.set(dv.getUint16(2), performance.now());
        } else if (dv.byteLength === 1 && dv.getUint8(0) === 0xf8) {
          e.stopImmediatePropagation();
          const ticket = new URLSearchParams(location.search).get('ticket');
          if (!ticket) throw Error('missing local ticket');
          fetch('/observe', {method:'POST', headers:{'X-Lab':ticket}, body:JSON.stringify(report())});
        }
      });
    }
    send(data) {
      if (data instanceof ArrayBuffer && data.byteLength === 3 && new Uint8Array(data)[0] === 0x14) {
        const seq = new DataView(data).getUint16(1);
        const elapsed = performance.now() - incoming.get(seq);
        const gl = document.getElementById('tvGlCanvas');
        const surface = gl && !gl.classList.contains('hidden') ? gl : document.getElementById('tvCanvas');
        const value = marker(surface);
        markers.push([seq, value, surface.width, surface.height, elapsed, surface.id]);
        incoming.delete(seq);
      }
      return super.send(data);
    }
  };
})();
"""


class AndroidPlayback(Fixture):
    def document(self):
        return super().document().replace(b"</head>", b"<script>" + PROBE.encode() + b"</script></head>")

    def connect(self, timeout=15):
        self.wire = self.sessions.get(timeout=timeout)


def access_units(path, run):
    """Require exact packet lengths, key flags, count and encoded bytes."""
    if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 32 * 1024 * 1024:
        raise ValueError("bad packet file")
    count = run["frames"]
    keys = run["keyframes"]
    if (type(count) is not int or not 1 <= count <= 48 or not keys
            or any(type(k) is not int or not 0 <= k < count for k in keys)
            or keys != sorted(set(keys)) or keys[0] != 0
            or type(run["bytes"]) is not int or path.stat().st_size != run["bytes"] + 5 * count):
        raise ValueError("invalid measured packet lengths or keyframes")
    units = []
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for i in range(run["frames"]):
            header = stream.read(5)
            if len(header) != 5:
                raise ValueError("missing packet")
            key, size = struct.unpack("!BI", header)
            if key != int(i in run["keyframes"]) or not 5 <= size <= 6 * 1024 * 1024 - 25:
                raise ValueError("bad packet header")
            block = stream.read(size)
            if len(block) != size or not block.startswith((b"\x00\x00\x01", b"\x00\x00\x00\x01")):
                raise ValueError("invalid access unit")
            checksum.update(block)
            units.append((block, bool(key)))
        if stream.read(1) or checksum.hexdigest() != run["sha256"] or not units[0][1]:
            raise ValueError("packets differ from the measured run")
    return units


def verify_columns(packet):
    """A still is one PNG or consecutive full-height columns without gaps."""
    if not 1 <= packet[21] <= 8:
        raise ValueError("invalid PNG column count")
    offset = 22
    end_x = 0
    for _ in range(packet[21]):
        if len(packet) - offset < 12:
            raise ValueError("truncated column")
        x, y, w, h, size = struct.unpack_from("!HHHHI", packet, offset)
        offset += 12
        if (x != end_x or y or h != HEIGHT or not w or x + w > WIDTH or size < 57
                or size > len(packet) - offset
                or not packet.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack("!II", w, h), offset)
                or packet[offset+size-12:offset+size] != b"\0\0\0\0IEND\xaeB\x60\x82"):
            raise ValueError("bad PNG payload or column geometry")
        offset += size
        end_x += w
    if offset != len(packet) or end_x != WIDTH:
        raise ValueError("incomplete full surface")


def exact_packets(path, count, digest):
    if type(count) is not int or not 1 <= count <= 48:
        raise ValueError("invalid still count")
    if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 64 * 1024 * 1024:
        raise ValueError("missing synthetic PNG stream")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("stills differ from the measured sequence")
    offset = 0
    packets = []
    for i in range(1, count + 1):
        if offset + 4 > len(data):
            raise ValueError("missing still")
        size, = struct.unpack_from("!I", data, offset)
        offset += 4
        packet = data[offset:offset + size]
        if (not 22 <= size <= 6 * 1024 * 1024 or len(packet) != size or
                not packet.startswith(struct.pack("!BBHHH", 0x54, 7, i, WIDTH, HEIGHT))):
            raise ValueError("invalid synthetic PNG")
        verify_columns(packet)
        packets.append(packet)
        offset += size
    if offset != len(data):
        raise ValueError("unidentified trailing data")
    return packets


def play(wire, units, fps, stills=None, pair=False):
    tile = wire.query.get("codec") == ["tile"]
    expected = {"surface": ["1"]} if tile else {"codec": ["h264"], "tiles420": ["1"], "switch": ["1"]}
    if any(wire.query.get(k) != v for k, v in expected.items()):
        raise ValueError("no negotiated touch surface")
    wire.send(bytes([0x56, 1, int(tile), 0, 0]))
    avc_count = 0
    switched = False
    issued = acknowledged = 0
    while acknowledged < len(units):
        # A two-credit source reproduces the hardware decoder stall. After
        # startup, serialize reads to check every marker on both surfaces.
        window = 2 if pair and not tile and issued < 2 and not acknowledged else 1
        while not switched and issued < min(len(units), acknowledged + window):
            if tile:
                if not stills:
                    raise ValueError("no exact stream for the tile-only viewer")
                packet = stills[issued]
            else:
                data, key = units[issued]
                packet = encode_h264_packet(
                    seq=issued + 1, is_key=key, pts_ms=round(issued * 1000 / fps),
                    full_w=WIDTH, full_h=HEIGHT, mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT,
                    cur_x=0, cur_y=0, mon_count=1, au_bytes=data, adaptive_level=0,
                )
                avc_count += 1
            wire.send(packet)
            issued += 1
        try:
            _, record = wire.inbox.get(timeout=7)
        except queue.Empty:
            raise ValueError(f"stalled at frame {acknowledged + 1}") from None
        if not tile and not switched and record == b"\x18\x01":
            if not stills:
                raise ValueError("the browser requested an ordered Code switch")
            switched = True
            continue
        if record != struct.pack("!BH", 0x14, acknowledged + 1):
            raise ValueError(f"unexpected command {record[0]} after {acknowledged} frames")
        acknowledged += 1
        if switched and acknowledged == issued:
            wire.send(struct.pack("!BBBH", 0x56, 1, 1, issued))
            tile, switched = True, False
    return avc_count


def verify(report, scene, count, avc_count):
    if (type(count) is not int or type(avc_count) is not int or not 1 <= count <= 48
            or not 0 <= avc_count <= count or scene not in SCENES):
        raise ValueError("invalid playback counts")
    fallback = int(0 < avc_count < count)
    expected = "H.264" if count == avc_count else "PNG 1:1"
    for key, value in {
        "codec": expected, "received": count, "drawn": count, "lastAck": count,
        "decoderFallbacks": fallback, "modeChanges": fallback,
        "dropped": 0, "errors": 0, "pending": 0, "queue": 0,
    }.items():
        if type(report.get(key)) is not type(value) or report.get(key) != value:
            raise ValueError(f"unexpected viewer counter {key}={report.get(key)}")
    rows = report["markers"]
    if len(rows) != count:
        raise ValueError("incomplete readback")
    durations = []
    for i, row in enumerate(rows):
        seq, value, width, height, elapsed, layer = row
        expected = (0xA000 | (SCENES[scene] << 10)) + 2 * i
        if (any(type(n) is not int for n in (seq, value, width, height))
                or (seq, value, width, height) != (i + 1, expected, WIDTH, HEIGHT)):
            raise ValueError(f"invalid display marker {row} vs {expected}")
        if (layer not in ("tvCanvas", "tvGlCanvas") or type(elapsed) not in (float, int)
                or i >= avc_count and layer != "tvCanvas"):
            raise ValueError("bad viewer observation")
        durations.append(elapsed)
    return {
        "agent": report["agent"], "frames": count, "matching_markers": count,
        "avc_frames": avc_count, "png_frames": count - avc_count, "ordered_switches": fallback,
        "receive_to_ack_ms": summary(durations), "first_ms": durations[0],
        "subsequent_ms": summary(durations[1:]) if len(durations) > 1 else None,
        "layers": sorted({r[-1] for r in rows}), "observations": rows,
        "dropped": 0, "errors": 0, "pending": 0,
    }


def playback(units, fps, scene, *, device=None, wide=False, engine="chromium", stills=None):
    if device is None:
        size = (844, 390) if wide else (390, 844)
        with browser_viewer(mobile=True, init=PROBE, size=size, engine=engine) as ctx:
            page, wire, sessions, errors = ctx
            avc_count = play(wire, units, fps, stills)
            report = page.evaluate("readCodecLab()")
            if not sessions.empty() or errors:
                raise ValueError(f"unexpected Chrome reconnect or errors {errors}")
    else:
        with serve(fixture=AndroidPlayback()) as lab, device.connect(lab, wide=wide):
            device.foreground()
            avc_count = play(lab.wire, units, fps, stills, pair=True)
            lab.wire.send(b"\xf8")
            report = lab.reports.get(timeout=8)
            if not lab.sessions.empty() or lab.errors:
                raise ValueError("unexpected Android reconnect or errors")
    return verify(report, scene, len(units), avc_count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--packet-dir", required=True, type=Path)
    parser.add_argument("--serial", help="only an isolated Android emulator with the lab APK")
    parser.add_argument("--sdk")
    parser.add_argument("--engine", choices=("chromium", "webkit"), default="chromium")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=ARMS)
    args = parser.parse_args()
    raw = args.report.read_bytes()
    source = json.loads(raw)
    if (source["schema"] != "chimera.mobile.codec.v1" or source["size"] != [WIDTH, HEIGHT]
            or source["fps"] not in (30, 60) or not 6 <= source["frames"] <= 48
            or not source["scenes"] or not set(source["scenes"]).issubset(SCENES)
            or args.out.exists() or len(set(args.arms)) != len(args.arms)):
        parser.error("need a compatible report, distinct arms and a fresh output path")
    device = None
    if args.serial:
        if args.engine != "chromium":
            parser.error("WebKit runs independently from the Android test device")
        from .build_remote_android import sdk_directory
        from .remote_android_input import Emulator

        device = Emulator(sdk_directory(args.sdk), args.serial)
        device.verify()
    results = []
    for i, (scene, measured) in enumerate(source["scenes"].items()):
        rows = measured["runs"]
        if (len(rows) != 2 * source["rounds"] or source["rounds"] not in (2, 4, 6, 8)
                or analyze(rows, measured["decode"]) != measured["summary"]
                or rows[0]["frames"] != source["frames"]):
            raise ValueError("inconsistent report")
        stills = exact_packets(args.packet_dir / f"{scene}-exact.bin",
                               source["frames"], measured["exact_sha256"])
        for arm in args.arms:
            run = next(row for row in rows if row["arm"] == arm)
            units = access_units(args.packet_dir / f"{scene}-{arm}.bin", run)
            info = playback(units, source["fps"], scene, device=device, wide=bool(i % 2),
                            engine=args.engine, stills=stills)
            print(scene, arm, info["avc_frames"], info["png_frames"],
                  info["receive_to_ack_ms"], flush=True)
            results.append(dict(info, arm=arm, scene=scene, sha256=run["sha256"], wide=bool(i % 2)))
    with args.out.open("x", encoding="utf8") as out:
        json.dump({
            "schema": "chimera.mobile.codec.playback.v1",
            "scope": "Up to two synthetic frames in flight, forced readback, no physical scanout",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "viewer": "android-emulator" if device else args.engine + "-touch",
            "results": results,
        }, out, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
