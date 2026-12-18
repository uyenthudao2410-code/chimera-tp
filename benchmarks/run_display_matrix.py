"""Run counterbalanced Microsoft / Chrome trials on the same private desktop.

Use a fresh output directory. Every started trial, including any failure, has
a retained JSON record. Retry a capacity deferral, private guest startup timeout or failed COM handshake
before the measured sequence. Never select a trial based on performance.
The tests are serial, with the peer's normal health checks throughout. This
process exits when the selected matrix finishes or becomes blocked.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from .bench_display_pair import client_binary, source_tree, trial
from .display_transport import BUDGET, GUEST_MEMORY_MIB, GUEST_TASKS, ROOT, stage
from chimera_tp.platform.work_admission import peer_assessment


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprints():
    files = [
        ROOT / "benchmarks" / name for name in (
            "run_display_matrix.py", "bench_display_pair.py", "display_analysis.py", "display_clients.py",
            "DisplayRdp.cs", "display_transport.py", "display_session.py", "display_pattern.py",
            "display_scene.py", "display_trace.py", "display_quality.py", "display_travel.py",
        )
    ]
    files.extend(ROOT / name for name in (
        "native/chimera_pipewire/capture.c", "native/chimera_x264/encode.c", "scripts/build_pipewire.py",
    ))
    files += [ROOT / "chimera_tp" / "platform" / name for name in (
        "remote_mobile_ui.py", "remote_touch_ui.py", "remote_video_ui.py", "remote_ws.py",
        "linux_remote_worker.py",
        "linux_video_stream.py", "linux_keyboard.py", "linux_pipewire.py", "linux_x264.py",
        "remote_tiles.py", "remote_scroll.py", "remote_damage.py", "remote_pan.py", "remote_panes.py",
        "remote_video.py", "h264_stream.py",
    )]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in files}


def sequence(modes, rounds, web_first=False):
    for r in range(rounds):
        for i, mode in enumerate(modes):
            order = ["rdp", "web"]
            if (r + i + int(web_first)) % 2:
                order.reverse()
            for protocol in order:
                yield r + 1, mode, protocol


def capacity(peer):
    result = peer_assessment(BUDGET, peer=peer)
    health = result.get("health", {})
    pressure = health.get("psi_some_avg10", {})
    load = health.get("load1", 99)
    cpu = pressure.get("cpu", 99)
    io = pressure.get("io", 99)
    if not result.get("accepted"):
        return False, result.get("reason", "unavailable")
    return load <= 0.88 and cpu < 6 and io < 1.8, f"load={load:.2f} cpu={cpu:.2f} io={io:.2f}"


def wait_capacity(peer, timeout):
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        ok, status = capacity(peer)
        if ok:
            return status
        reason = status.split("=")[0]
        if reason != previous:
            print("capacity wait", status, flush=True)
            previous = reason
        if time.monotonic() >= deadline:
            raise TimeoutError("admission timeout: " + status)
        time.sleep(10)


def write_json(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, sort_keys=False, allow_nan=False)
        output.write("\n")


def run(args):
    args.out.mkdir(parents=True, exist_ok=args.resume)
    marker = args.out / "matrix.json"
    if args.resume and (not marker.is_file() or (args.out / "complete.json").exists()):
        raise ValueError("resume only an interrupted matrix")
    standby = getattr(args, "standby", None)
    if standby and not (args.native and args.codec):
        raise ValueError("--standby needs both native libraries for verification")
    source = fingerprints()
    wait_capacity(args.peer, args.admission_timeout)
    remote = stage(args.peer, native=args.native, codec=args.codec)
    build_dir = args.out / f"resume-{time.time_ns()}" if args.resume else args.out
    program, ax_hash = client_binary(build_dir)
    conditions = dict(
        peer=args.peer, keys=args.keys, rate=args.rate, seconds=args.seconds,
        rest=args.rest, settle=args.settle, trace=False, samples=args.samples, poll_ms=args.poll_ms,
        guest_start=args.guest_start, rdp_renderer=args.rdp_renderer, web_input=args.web_input,
        guest_limits={
            "memory_mib": GUEST_MEMORY_MIB, "memory_high_mib": GUEST_MEMORY_MIB * 4 // 5,
            "tasks": GUEST_TASKS, "cpu_quota_pct": BUDGET["cpu_quota_pct"], "swap_bytes": 0,
        },
        bundle_sha256=Path(remote).stem, mstscax_sha256=ax_hash,
        capture_sha256=digest(args.native) if args.native else None,
        codec_sha256=digest(args.codec) if args.codec else None,
    )
    if standby:
        conditions.update(standby=list(standby), tree_sha256=source_tree())
    schedule = list(sequence(args.modes, args.rounds, args.web_first))
    manifest = dict(source=source, conditions=conditions, schedule=schedule)
    if args.resume:
        original = json.loads(marker.read_bytes())
        if original["conditions"] != conditions or original["schedule"] != [list(s) for s in schedule]:
            raise ValueError("cannot resume under different conditions")
        changed = [k for k in source.keys() | original["source"].keys()
                   if original["source"].get(k) != source.get(k)]
        if set(changed) - {"benchmarks/run_display_matrix.py"}:
            raise ValueError("cannot mix versions of the measured code")
        write_json(build_dir / "resumed.json", manifest)
    else:
        write_json(marker, manifest)
    outcomes = []
    for index, (cycle, mode, protocol) in enumerate(schedule, start=1):
        prefix = f"{index:03d}-{cycle:02d}-{mode}-{protocol}-"
        existing = list(args.out.glob(prefix + "*.json"))
        valid = [f.stem for f in existing if json.loads(f.read_bytes())["ok"]]
        if len(valid) > 1:
            raise ValueError("duplicate successful trial")
        if valid:
            outcomes.extend(valid)
            continue
        first = len(existing) + 1
        for attempt in range(first, first + 4):
            case = f"{index:03d}-{cycle:02d}-{mode}-{protocol}-{attempt}"
            check = wait_capacity(args.peer, args.admission_timeout)
            if fingerprints() != source:
                raise RuntimeError("source changed during the comparison")
            record = dict(
                **conditions, at=datetime.now(timezone.utc).isoformat(), protocol=protocol,
                modes=mode, phases={}, ok=False, cycle=cycle, case=case, capacity=check,
            )
            config = argparse.Namespace(**record)
            print("begin", case, check, flush=True)
            try:
                trial(config, protocol, remote, record, program)
                if record["guest"]["resources"].get("limits") != conditions["guest_limits"]:
                    raise RuntimeError("measured resource limits differ from the plan")
                if fingerprints() != source:
                    record["ok"] = False
                    raise RuntimeError("source changed during the trial")
            except Exception as exc:
                record["ok"] = False
                record["failure"] = f"{type(exc).__name__}: {str(exc)[:500]}"
            finally:
                write_json(args.out / (case + ".json"), record)
            if record["ok"]:
                summary = record["summary"]
                motion = summary["motion"][mode]
                print("end", case, "open", summary["open_ms"], "typing", summary["typing_ms"]["p95"],
                      "fps", motion["fps"], "lag", motion["lag_ms"]["p95"], "bytes", motion["down_bytes"],
                      "exact", record["final_quality"]["exact_rgb"], flush=True)
                outcomes.append(case)
                break
            print("failed", case, record.get("failure", "no result"), record.get("admission"), flush=True)
            deferred = any(line.startswith(("deferred", "capacity limit reached"))
                           for line in record.get("admission", []))
            deferred |= any(line.startswith("capacity limit reached") for line in record.get("diagnostic", []))
            # Some Windows sessions reject SendKeys at the reset before
            # measuring. Restart that whole isolated client/guest, never replay
            # a potentially delivered key or retry a poor performance result.
            handshake = (
                protocol == "rdp" and attempt == first
                and any("COMException: 0x80004005" in line and "SendKeys" in line
                        for line in record.get("errors", []))
                and [ev[2] for ev in record.get("events", []) if ev[1] == "key"] == ["r"]
                and record.get("guest", {}).get("inputs", {}).get("keys") == []
            )
            # A guest that never became ready could not have accepted the
            # first connection. Keep that reliability failure in the results
            # and allow only one clean boot, for either protocol.
            startup = (
                attempt == first and record.get("events") == []
                and record.get("guest_exit") == 1
                and any(line == "TimeoutError: display did not become ready"
                        for line in record.get("diagnostic", []))
            )
            if not (deferred or handshake or startup) or attempt == first + 3:
                raise RuntimeError("incomplete comparison: " + case)
    write_json(args.out / "complete.json", {"cases": outcomes})
    print("complete", len(outcomes), "valid trials", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", default="svhome")
    parser.add_argument("--standby", nargs=2, metavar=("EPOCH", "RECEIPT"),
                        help="verify the same installed tree in both guests and use it for web")
    parser.add_argument("--rdp-renderer", choices=("default", "software"), default="default",
                        help="Use software presentation when the Windows console is off")
    parser.add_argument("--guest-start", choices=("cold", "quiet"), default="cold",
                        help="With quiet require a low CPU plateau before both client connections")
    parser.add_argument("--web-input", choices=("keyboard", "protocol"), default="keyboard",
                        help="probe the real viewer keydown path, or reproduce a protocol-only trial")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--codec", type=Path)
    parser.add_argument("--rate", type=int, choices=[15, 24, 30, 60], default=30)
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=2)
    parser.add_argument("--poll-ms", type=int, choices=(4, 8, 12), default=12,
                        help="requested marker polling interval on both clients, in milliseconds")
    parser.add_argument("--seconds", type=int, choices=range(2, 16), default=3)
    parser.add_argument("--keys", type=int, choices=range(1, 101), default=24)
    parser.add_argument("--samples", type=int, choices=range(11), default=0,
                        help="separate motion-quality trials, never counted as FPS / latency trials")
    parser.add_argument("--modes", default="sdvf")
    parser.add_argument("--settle", type=float, default=1.8)
    parser.add_argument("--rest", type=float, default=1.15)
    parser.add_argument("--web-first", action="store_true")
    parser.add_argument("--resume", action="store_true", help="keep every previous trial, including failures")
    parser.add_argument("--admission-timeout", type=int, default=180)
    args = parser.parse_args()
    if not args.modes or len(set(args.modes)) != len(args.modes) or set(args.modes) - set("sdvf"):
        parser.error("select one or more distinct modes from sdvf")
    if not .2 <= args.rest <= 4 or not .2 <= args.settle <= 5 or not 10 <= args.admission_timeout <= 900:
        parser.error("invalid timing configuration")
    run(args)


if __name__ == "__main__":
    main()
