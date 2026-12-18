"""Time a real Chrome PNG to H.264 High 4:4:4 transition on loopback.

Two decoder policies use identical pixels, packets, frame clocks and viewer
code. Each trial gets a new browser. No input or capture on a real desktop.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import time

from chimera_tp.platform import h264_stream, linux_remote_worker
from chimera_tp.platform.linux_video_stream import RawVideoEncoder
from chimera_tp.platform.remote_video import avc_decoder_config
from .bench_remote_canvas import tile
from .bench_remote_video import WIDTH, HEIGHT, desktop, snapshot, compare
from .display_analysis import dist
from .remote_video_lab import browser_viewer
from .run_display_matrix import write_json


MEASURE = r"""
  const times = window.transitionTimes = [];
  const configs = window.transitionConfigs = [];
  const socket = window.WebSocket;
  window.WebSocket = class extends socket {
    constructor(...args) {
      super(...args);
      this.addEventListener('message', event => {
        const ab = event.data;
        if (ab instanceof ArrayBuffer && new Uint8Array(ab)[0] === 0x48)
          times.push({receive: performance.now()});
      });
    }
  };
  const decoder = window.VideoDecoder;
  window.VideoDecoder = class extends decoder {
    constructor(options) {
      super({...options, output(frame) {
        const entry = times.at(-1);
        entry.output = performance.now();
        options.output(frame);
        entry.returned = performance.now();
      }});
    }
    configure(cfg) {
      const entry = {};
      configs.push(entry);
      if (!/^avc1\.F4/i.test(cfg.codec)) throw Error('expected High 4:4:4');
      entry.codec = cfg.codec;
      entry.configure = performance.now();
      if ('__POLICY__' === 'default') {
        cfg = {...cfg};
        delete cfg.hardwareAcceleration;
      } else if ('__POLICY__' !== 'shipped') {
        cfg = {...cfg, hardwareAcceleration: '__POLICY__'};
      }
      entry.effective = cfg.hardwareAcceleration || 'default';
      super.configure(cfg);
    }
    decode(chunk) {
      times.at(-1).submit = performance.now();
      super.decode(chunk);
    }
  };
"""


def stream(pictures):
    ff = h264_stream.find_ffmpeg_exe()
    if not ff:
        raise RuntimeError("FFmpeg with libx264 is required")
    sheet = desktop()
    cmd = linux_remote_worker._build_h264_ffmpeg_cmd(
        ff, WIDTH, HEIGHT, WIDTH, HEIGHT, 8000, 30, chroma444=True,
    )
    encoder = RawVideoEncoder(cmd)
    try:
        initial = sheet.crop((0, 0, WIDTH, HEIGHT))
        packets = [tile(1, initial, 0)]
        for i in range(1, pictures + 1):
            y = 210 + 9 * i
            image = sheet.crop((0, y, WIDTH, HEIGHT + y))
            unit, key = encoder.encode(image.tobytes("raw", "BGRX"))
            if key != (i == 1):
                raise ValueError("an independent frame followed by deltas is required")
            packets.append(h264_stream.encode_h264_packet(
                seq=i + 1, is_key=key, pts_ms=round(i * 1000 / 30), full_w=WIDTH, full_h=HEIGHT,
                mon_left=0, mon_top=0, mon_w=WIDTH, mon_h=HEIGHT, cur_x=0, cur_y=0, mon_count=1,
                au_bytes=unit, adaptive_level=0,
            ))
    finally:
        encoder.close()
    return packets, image


def trial(policy, packets, expected, *, transit_ms=None, hint=None):
    decoder_policy = "shipped" if transit_ms is not None else policy
    with browser_viewer(init=MEASURE.replace("__POLICY__", decoder_policy)) as (page, wire, sessions, errors):
        if wire.query.get("desktop") != ["1"]:
            raise ValueError("desktop profile unavailable")
        wire.send(packets[0])
        wire.ack(1)
        time.sleep(.13)
        ack = []
        if transit_ms is not None and wire.query.get("avcinit") != ["1"]:
            raise ValueError("early configuration was not negotiated")
        begin = time.perf_counter()
        if hint is not None:
            wire.send(hint)
        if transit_ms is not None:
            # Both arms deliver the very same IDR at the same target time.
            time.sleep(max(0, transit_ms / 1000 - (time.perf_counter() - begin)))
        for seq, packet in enumerate(packets[1:], 2):
            issued = time.perf_counter()
            wire.send(packet)
            end = wire.ack(seq)
            if seq == 2:
                total_ms = round((end - begin) * 1000, 3)
            ack.append(round((end - issued) * 1000, 3))
            time.sleep(.033)
        stats, data, configs = page.evaluate(
            "() => [__chimeraWSStats, transitionTimes, transitionConfigs]"
        )
        if (stats["received"] != len(packets) or stats["drawn"] != len(packets) or stats["errors"]
                or stats["queue"] or stats["dropped"] or stats["lastAck"] != len(packets)
                or len(data) != len(ack) or errors or not sessions.empty()):
            raise ValueError(f"incomplete presentation {stats} {errors}")
        actual = snapshot(page)
        score = compare(expected, actual)
        if expected.size != actual.size or (score is not None and score < 20):
            raise ValueError("decoded image validation failed")
        first = data[0]
        for item in data:
            if not 0 <= item["receive"] <= item["submit"] <= item["output"] <= item["returned"]:
                raise ValueError("invalid decoder timing")
        if len(configs) != 1 or configs[0]["configure"] > first["submit"]:
            raise ValueError("missing or redundant initial configuration")
        first.update(configs[0])
        if hint is None and first["configure"] < first["receive"]:
            raise ValueError("unexpected speculative configuration")
        if transit_ms is not None and (
            stats["avcInitAttempted"] != (hint is not None) or stats["avcInitUsed"] != (hint is not None)
        ):
            raise ValueError("configuration did not follow the requested path")
        return {
            "policy": policy, "effective": first["effective"], "browser": page.context.browser.version,
            "codec": first["codec"], "first_ack_ms": ack[0], "steady_ms": dist(ack[1:]),
            "total_ms": total_ms, "config_lead_ms": round(first["receive"] - first["configure"], 3),
            "first_submit_ms": round(first["submit"] - first["receive"], 3),
            "first_decode_ms": round(first["output"] - first["submit"], 3),
            "first_draw_ms": round(first["returned"] - first["output"], 3),
            "pixels": sha256(actual.tobytes()).hexdigest(), "psnr_db": score, "frames": len(data),
        }


def run(rounds, *, transit_ms=None):
    packets, expected = stream(8)
    hint = avc_decoder_config(packets[1]) if transit_ms is not None else None
    if transit_ms is not None and not hint:
        raise ValueError("missing High 4:4:4 SPS/PPS in first IDR")
    digest = sha256()
    for pkt in packets:
        digest.update(struct.pack(">I", len(pkt)))
        digest.update(pkt)
    rows = []
    policies = ("ordinary", "early") if hint else ("default", "prefer-software")
    for i in range(rounds):
        for policy in policies if i % 2 == 0 else reversed(policies):
            item = trial(policy, packets, expected, transit_ms=transit_ms,
                         hint=hint if policy == "early" else None)
            if not hint and item["effective"] != policy:
                raise ValueError("configuration mismatch")
            rows.append(dict(turn=i + 1, **item))
            print(i + 1, policy, item["first_ack_ms"], item["first_decode_ms"], flush=True)
    if hint and len({r["effective"] for r in rows}) != 1:
        raise ValueError("different decoder policies in AVC configuration comparison")
    for label in ("browser", "codec", "pixels", "frames"):
        if len({r[label] for r in rows}) != 1:
            raise ValueError("comparison mismatch: " + label)
    summary = {}
    for policy in policies:
        subset = [r for r in rows if r["policy"] == policy]
        summary[policy] = {
            k: dist([r[k] for r in subset])
            for k in ("first_ack_ms", "first_submit_ms", "first_decode_ms", "first_draw_ms", "total_ms")
        }
        summary[policy]["steady_p50_ms"] = dist([r["steady_ms"]["p50"] for r in subset])
    return dict(schema="chimera.display.avc_init.v1" if hint else "chimera.display.transition.v1",
                simulated_transit_ms=transit_ms, header_bytes=len(hint or b""),
                scope="Cold Chrome sessions, PNG then High 4:4:4 AVC on loopback, no physical scanout.",
                packets_sha256=digest.hexdigest(), script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                width=WIDTH, height=HEIGHT, png_bytes=len(packets[0]), idr_bytes=len(packets[1]),
                rounds=rounds, summary=summary, trials=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, choices=range(2, 25), default=8)
    parser.add_argument("--avc-init-ms", type=int, metavar="MS", choices=range(0, 1001),
                        help="compare shipped AVC initialization with/without a hint, simulate 0–1000 ms to IDR")
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError("use a new report path")
    result = run(args.rounds, transit_ms=args.avc_init_ms)
    write_json(args.out, result)
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
