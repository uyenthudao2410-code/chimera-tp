"""Check the paired desktop benchmark without contacting a remote computer."""
from __future__ import annotations

import copy
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from benchmarks.display_analysis import dist, picture_quality, summarize
from benchmarks.report_display_matrix import report, validate
from benchmarks.run_display_matrix import sequence
from benchmarks.standby_video import PipeConnection, Standby, WORKER, video_args


def record(protocol="web"):
    pixel = {
        "source_sha256": "a" * 64, "received_sha256": "a" * 64,
        "exact_rgb": True, "mean_absolute_error": 0, "psnr_db": None,
    }
    row = {
        "ok": True, "guest_exit": 0, "trace": False, "protocol": protocol,
        "quality": pixel.copy(), "final_quality": pixel.copy(), "keys": 2,
        "at": "2026-12-17T00:00:00Z", "modes": "f", "rate": 30, "seconds": 2,
        "chrome": "fixture", "cycle": 1, "capacity": "test", "errors": [],
        "guest": {"inputs": {"keys": [["r", 1], ["a", 2], ["a", 3], ["f", 4]]},
                  "resources": {"peak_bytes": 1000000, "cpu_usec": 400000, "peak_tasks": 5},
                  "paints": {"counts": {"4": 3}}},
        "observer": {"viewer": {"errors": 0}},
        "phases": {"start": [0, 0, 1], "first": [250, 10, 2], "typing": [280, 25, 3],
                   "f": [480, 120, 4], "finish": [1280, 160, 5]},
        "events": [
            [0, "start"], [80, "frame", 0xa000, 1366, 768, 50],
            [100, "key", "r"], [200, "key", "a"], [231, "frame", 0xa001, 1366, 768, 216],
            [300, "key", "a"], [321, "frame", 0xa002, 1366, 768, 310],
            [400, "key", "f"], [450, "frame", 0xb000, 1366, 768, 439],
            [1451, "frame", 0xb01e, 1366, 768, 1439], [2450, "frame", 0xb03c, 1366, 768, 2440],
        ],
        "rx": 1280, "tx": 160,
    }
    row["summary"] = summarize(row)
    return row


def test_wall_clock_fps_excludes_late_tail_but_checks_terminal_marker():
    row = record()
    validate(row, {"rate": 30})
    s = row["summary"]
    assert s["typing_ms"] == dist([31, 21])
    assert s["first_reset_received"]
    assert s["motion"]["f"]["fps"] == 1
    assert s["motion"]["f"]["unique"] == 3
    assert s["motion"]["f"]["lag_ms"] == dist([50, 51, 50])
    assert s["motion"]["f"]["down_bytes"] == 800
    row["guest"]["inputs"]["keys"].pop(0)
    assert not summarize(row)["first_reset_received"]


@pytest.mark.parametrize("mutation", [
    "missing_final", "duplicated", "missing_echo", "downscale", "wrong_digest",
    "failed_guest", "lost_input", "counters", "trace", "bad_clock", "forged_start",
])
def test_damaged_trials_cannot_be_scored(mutation):
    row = record()
    if mutation == "missing_final":
        row["events"].pop()
    elif mutation == "duplicated":
        row["events"].append(row["events"][-1])
    elif mutation == "missing_echo":
        row["events"].pop(4)
    elif mutation == "downscale":
        row["events"][-1][3:5] = [1280, 720]
        row["summary"] = summarize(row)
    elif mutation == "wrong_digest":
        row["quality"]["source_sha256"] = "b" * 64
    elif mutation == "failed_guest":
        row["guest_exit"] = 72
    elif mutation == "lost_input":
        row["guest"]["inputs"]["keys"].pop(2)
    elif mutation == "counters":
        row["phases"]["f"][0] += 1000
    elif mutation == "trace":
        row["trace"] = True
    elif mutation == "bad_clock":
        row["events"][-1][0] = 2000
    else:
        row["summary"]["open_ms"] = 25
    with pytest.raises(ValueError):
        validate(row, {"rate": 30})


def test_scoring_includes_both_orders_and_rejects_source_mismatch(tmp_path):
    schedule = list(sequence("f", 2))
    assert schedule == [(1, "f", "rdp"), (1, "f", "web"), (2, "f", "web"), (2, "f", "rdp")]

    def write(name, data):
        (tmp_path / (name + ".json")).write_text(json.dumps(data), encoding="utf8")

    write("matrix", {"source": {}, "conditions": {"rate": 30}, "schedule": schedule})
    cases = []
    for index, (cycle, _, protocol) in enumerate(schedule):
        row = record(protocol)
        key = f"{index:02d}-f-{protocol}"
        row.update(cycle=cycle, case=key)
        cases.append(key)
        write(key, row)
    write("complete", {"cases": cases})
    data = report(tmp_path)
    assert data["results"]["f"]["web"]["verified_keys"] == 4
    paired = data["results"]["f"]["paired"]
    assert paired["first_in_pair"] == {"web": 1, "rdp": 1}
    assert paired["metrics"]["open"]["unresolved"] == 2
    assert paired["metrics"]["final_mae"]["median_improvement_pct"] is None
    # One client is 7 ms earlier and saves 20% of the motion bytes.
    adjusted = copy.deepcopy(row)
    adjusted["events"][1][0] -= 7
    adjusted["phases"]["finish"][0] -= 160
    adjusted["summary"] = summarize(adjusted)
    write(key, adjusted)
    measurements = report(tmp_path)["results"]["all"]["paired"]["metrics"]
    assert measurements["open"]["unresolved"] == 2
    assert measurements["motion_bytes"]["rdp"] == 1
    assert measurements["motion_bytes"]["median_improvement_pct"] == -12.5
    write(key, row)
    (tmp_path / "resume-1").mkdir()
    resumed = json.loads((tmp_path / "matrix.json").read_bytes())
    resumed["source"]["benchmarks/run_display_matrix.py"] = "e" * 64
    write("resume-1/resumed", resumed)
    assert report(tmp_path)["resumed"][0]["runner_sha256"] == "e" * 64
    resumed["source"]["benchmarks/display_pattern.py"] = "f" * 64
    write("resume-1/resumed", resumed)
    with pytest.raises(ValueError, match="measured code"):
        report(tmp_path)
    resumed["source"].pop("benchmarks/display_pattern.py")
    write("resume-1/resumed", resumed)
    assert set(data["results"]["all"]["lower_or_faster_observed"].values()) == {"tie"}
    mismatch = copy.deepcopy(row)
    mismatch["final_quality"].update(source_sha256="f" * 64, received_sha256="f" * 64)
    write(key, mismatch)
    with pytest.raises(ValueError, match="different source images"):
        report(tmp_path)


def test_full_image_catches_a_single_pixel_outside_the_text_crop():
    image = pytest.importorskip("PIL.Image")

    def png(im):
        result = BytesIO()
        im.save(result, format="PNG")
        return result.getvalue()

    frame = image.new("RGB", (1366, 768))
    reference = png(frame)
    frame.putpixel((1365, 767), (255, 0, 255))
    assert picture_quality(png(frame), png(frame.crop((20, 160, 596, 298))))["exact_rgb"]
    assert not picture_quality(png(frame), reference, full=True)["exact_rgb"]


def test_pinned_viewer_rejects_untrusted_paths_input_and_clipboard():
    compile(WORKER, "standby.py", "exec")
    with pytest.raises(ValueError):
        Standby("-F", "standby", "0" * 64)
    with pytest.raises(ValueError):
        Standby("demo", "../bad", "0" * 64)
    with pytest.raises(ValueError):
        video_args("ws://example.invalid/remote/ws")
    args = video_args("ws://127.0.0.1:9780/remote/ws?w=9999&epoch=untrusted&desktop=1&monitor=3")
    assert args[args.index("--width") + 1] == "3840"
    assert args[args.index("--monitor") + 1] == "1"
    assert args[args.index("--desktop") + 1] == "0" and "untrusted" not in args
    connection = PipeConnection([])
    connection.proc = SimpleNamespace(stdin=BytesIO())
    for data in (b"", b"\x01", b"\x10{}", b"\x11{}", b"\x14", b"\x17{}", b"\x15xxxx"):
        with pytest.raises(ValueError):
            connection.send(data)
    connection.send(b"\x14\x00\x01")
    assert connection.proc.stdin.getvalue() == b"\x00\x00\x00\x03\x14\x00\x01"


@pytest.mark.parametrize("fault", ["magic", "partial", "count", "truncated", "empty", "suffix"])
def test_recovery_replay_rejects_damaged_tile_envelopes(fault):
    import struct

    from benchmarks.bench_display_recovery import rectangles

    header = bytes([0x54, 0xc7]) + bytes(19) + b"\x01"
    tile = struct.pack(">HHHHI", 0, 0, 12, 8, 5) + b"image"
    assert rectangles(header + tile) == [(0, 0, 12, 8, b"image")]
    bad = {
        "magic": b"H" + header[1:] + tile,
        "partial": bytes([0x54, 0xce]) + header[2:] + tile,
        "count": header[:-1] + b"\x02" + tile,
        "truncated": header + tile[:-1],
        "empty": header + tile[:8] + bytes(4),
        "suffix": header + tile + b"x",
    }
    with pytest.raises(ValueError):
        rectangles(bad[fault])


@pytest.mark.parametrize("initial", [None, "0", "1"])
def test_recovery_replay_never_leaves_a_changed_profile(monkeypatch, initial):
    import os

    from benchmarks.bench_display_recovery import FLAG, keep_base

    if initial is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, initial)
    with pytest.raises(ValueError, match="bad frame"):
        with keep_base(True):
            assert os.environ[FLAG] == "1"
            with keep_base(False):
                assert os.environ[FLAG] == "0"
                raise ValueError("bad frame")
    assert os.environ.get(FLAG) == initial


def test_jpeg_pairs_require_identical_work_and_alternating_order():
    from benchmarks.bench_display_jpeg import analyze

    trials = [
        {"order": order, "pillow": {"thread_ns": 4_000_000}, "native": {"thread_ns": 3_000_000}}
        for order in (["pillow", "native"], ["native", "pillow"])
    ]
    assert analyze(trials, 2) == {
        "pillow_ms_per_frame": 2.0, "native_ms_per_frame": 1.5,
        "native_faster_pairs": 2, "cpu_saved_pct": 25.0,
    }
    with pytest.raises(ValueError, match="counterbalanced"):
        analyze(trials[:1], 2)
    with pytest.raises(ValueError, match="order"):
        analyze([trials[0], trials[0]], 2)
    trials[1]["native"]["thread_ns"] = 0
    with pytest.raises(ValueError, match="time"):
        analyze(trials, 2)


@pytest.mark.parametrize("buffering", [-1, 0])
@pytest.mark.parametrize("size", [3, 4093, 8193, 16381, 65536])
def test_record_bridge_verifies_real_pipe_and_socket_bytes(size, buffering):
    import hashlib

    from benchmarks.bench_display_bridge import run, wire_header

    payload = bytes(range(127)) * (size // 127) + bytes(range(size % 127))
    wire = wire_header(size) + payload
    digest = hashlib.sha256(wire * 3).hexdigest()
    for arm in ("reference", "direct"):
        measured = run(arm, payload, 3, buffering)
        assert measured["wire_sha256"] == digest
        assert measured["elapsed_ns"] > 0
        # Very short executions can be below the Windows CPU clock resolution.
        assert min(measured["worker_ns"], measured["bridge_ns"]) >= 0


def test_record_bridge_rejects_missing_time_or_modified_wire_hash():
    from benchmarks.bench_display_bridge import analyze

    rows = []
    for order in (["reference", "direct"], ["direct", "reference"]):
        row = {"order": order}
        for arm in order:
            row[arm] = {"worker_ns": 1000, "bridge_ns": 2000, "wire_sha256": "0" * 64}
        rows.append(row)
    assert analyze(rows, 3)["direct_us_per_frame"] == 1
    broken = copy.deepcopy(rows)
    broken[1]["reference"]["worker_ns"] = 0
    with pytest.raises(ValueError, match="missing CPU"):
        analyze(broken, 3)
    with pytest.raises(ValueError, match="order"):
        analyze(list(reversed(rows)), 3)
    rows[0]["direct"]["wire_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="wire hash"):
        analyze(rows, 3)


@pytest.mark.parametrize("damaged", [
    b"ENDPNG ZW5k!\n", b"ENDPNG ZW5k\n", b"TESTPAGE !\n",
    b"REFERENCE " + b"x" * 800000 + b"\n", b"INPUTS {\n", b"TIMING [0,\n",
    b"PAINTS \xff\n", b"RESOURCES {}",
], ids=["base64", "not-png", "page", "oversize", "json", "trace", "encoding", "eof"])
def test_truncated_guest_record_is_never_scored_and_does_not_hide_admission(damaged):
    from benchmarks.display_transport import Channel, GATE

    path = "/home/demo/.cache/chimera-display-bench/" + "0" * 64 + ".zip"
    channel = Channel("demo", path, "web", 30, 3)
    assert 'print("\\ndeferred"' in GATE
    channel._diagnostic_record(b"admission ok 0.4\n")
    channel._diagnostic_record(damaged)
    name = damaged.split()[0].decode()
    assert channel.messages[-1] == "invalid guest record " + name
    for _ in range(50):
        channel._diagnostic_record(b"noise\n")
    channel._diagnostic_record(b"deferred capacity limit reached\n")
    channel._diagnostic_record(b'INPUTS {"keys": []}\n')
    assert channel.messages[0] == "admission ok 0.4"
    assert channel.messages[-1] == "deferred capacity limit reached"
    assert len(channel.messages) <= 40
    assert channel.metadata["inputs"] == {"keys": []}
    assert not channel.final_reference and not channel.test_page and not channel.reference
    assert channel.invalid_records == {name}


def test_guest_record_envelopes_preserve_complete_png_and_metadata():
    import base64
    from benchmarks.display_transport import Channel

    image = pytest.importorskip("PIL.Image")
    png = BytesIO()
    image.new("RGB", (2, 2)).save(png, format="PNG")
    path = "/home/demo/.cache/chimera-display-bench/" + "0" * 64 + ".zip"
    channel = Channel("demo", path, "web", 30, 3)
    for field in (b"REFERENCE", b"ENDPNG", b"TESTPAGE"):
        channel._diagnostic_record(field + b" " + base64.b64encode(png.getvalue()) + b"\n")
    channel._diagnostic_record(b'TIMING [[1,"paint",3]]\n')
    assert channel.reference == channel.final_reference == channel.test_page == png.getvalue()
    assert channel.metadata["timing"] == [[1, "paint", 3]]
    assert not channel.invalid_records
    channel._diagnostic_record(b"PAINTS {\n")
    channel.close()
    assert channel.invalid_records == {"PAINTS"}
    assert not channel.reference and not channel.test_page and not channel.final_reference


@pytest.mark.parametrize("protocol", ["web", "rdp"])
def test_standby_guest_is_opt_in_and_requires_complete_receipts(protocol):
    from benchmarks.display_transport import Channel

    path = "/home/demo/.cache/chimera-display-bench/" + "0" * 64 + ".zip"
    pin = ["screen_39", "2" * 64]
    assert "--standby" not in Channel("demo", path, protocol, 30, 3).argv[-1]
    args = Channel("demo", path, protocol, 30, 3, standby=pin).argv[-1]
    assert "--standby" in args and all(v in args for v in pin)
    for bad in ([], [pin[0]], ["../", pin[1]], ["-a/b", pin[1]], [None, pin[1]], ["screen", "oops"]):
        with pytest.raises(ValueError, match="identity"):
            Channel("demo", path, protocol, 30, 3, standby=bad)
    row = record(protocol)
    installed = dict(standby=pin, tree_sha256="3" * 64)
    cfg = dict(**installed, codec_sha256="4" * 64, capture_sha256="5" * 64)
    row.update(cfg)
    with pytest.raises(ValueError, match="runtime"):
        validate(row, cfg)
    row["guest"]["resources"].update(installed)
    validate(row, cfg)
    with pytest.raises(ValueError, match="runtime"):
        validate(row, {})
    for field in ("codec_sha256", "capture_sha256", "tree_sha256", "standby"):
        broken = copy.deepcopy(row)
        missing = cfg.copy()
        missing.pop(field)
        broken.pop(field)
        broken["guest"]["resources"].pop(field, None)
        with pytest.raises(ValueError, match="standby receipts"):
            validate(broken, missing)


@pytest.mark.parametrize("fault", ["none", "receipt", "source", "library", "missing", "archive", "count"])
def test_installed_check_compares_guest_sources_and_both_sidecars(tmp_path, fault):
    from hashlib import sha256
    import zipfile

    from benchmarks.display_session import verify_installed
    from chimera_tp.omega_spine.release_conductor import _compute_tree_manifest, _collect_binary_receipts

    folder = tmp_path / "screen"
    package = folder / "chimera_tp"
    (package / "platform").mkdir(parents=True)
    files = {
        "chimera_tp/__init__.py": b"# inert",
        "chimera_tp/platform/remote_ws.py": b"raise RuntimeError('must not import')",
        "chimera_tp/platform/_chimera_pipewire.so": b"pipe",
        "chimera_tp/platform/_chimera_x264.so": b"encoder",
    }
    for name, data in files.items():
        (folder / name).write_bytes(data)
    tree, count, _ = _compute_tree_manifest(package)
    info = dict(schema="chimera.release.manifest.v1", epoch=folder.name,
                tree_sha256=tree, py_files=count, binary_sha256=_collect_binary_receipts(folder))
    raw = json.dumps(info).encode()
    (folder / "RELEASE_MANIFEST.json").write_bytes(raw)
    receipt = sha256(raw).hexdigest()
    if fault == "source":
        files["chimera_tp/__init__.py"] += b"!"
    if fault == "library":
        files["chimera_tp/platform/_chimera_x264.so"] = b"different"
    if fault == "missing":
        files.pop("chimera_tp/platform/_chimera_pipewire.so")
    if fault == "count":
        files.pop("chimera_tp/__init__.py")
    payload = BytesIO()
    with zipfile.ZipFile(payload, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    archive = tmp_path / (sha256(payload.getvalue()).hexdigest() + ".zip")
    archive.write_bytes(payload.getvalue() + (b" " if fault == "archive" else b""))
    if fault == "none":
        assert verify_installed(archive, folder, receipt) == tree
        return
    with pytest.raises(ValueError):
        verify_installed(archive, folder, "0" * 64 if fault == "receipt" else receipt)


def test_both_clients_reserve_the_same_guest_limits_and_report_actual_usage():
    from benchmarks.display_transport import BUDGET, Channel, GUEST_MEMORY_MIB, GUEST_TASKS

    expected = {
        "memory_mib": GUEST_MEMORY_MIB, "memory_high_mib": GUEST_MEMORY_MIB * 4 // 5,
        "tasks": GUEST_TASKS, "cpu_quota_pct": 100, "swap_bytes": 0,
    }
    assert GUEST_MEMORY_MIB + 64 == BUDGET["job_memory_mib"] <= 1152
    for protocol in ("web", "rdp"):
        path = "/home/demo/.cache/chimera-display-bench/" + "0" * 64 + ".zip"
        remote = Channel("demo", path, protocol, 30, 3).argv[-1]
        for flag in (f"MemoryMax={GUEST_MEMORY_MIB}M", f"MemoryHigh={GUEST_MEMORY_MIB * 4 // 5}M",
                     "MemorySwapMax=0", f"TasksMax={GUEST_TASKS}", "CPUQuota=100%", "PrivateNetwork=yes"):
            assert flag in remote
        data = record(protocol)
        data["guest_limits"] = expected
        resources = data["guest"]["resources"]
        resources["limits"] = dict(expected)
        validate(data, {"guest_limits": expected})
        resources["limits"]["cpu_quota_pct"] = 200
        with pytest.raises(ValueError, match="cgroup"):
            validate(data, {"guest_limits": expected})
        resources["limits"] = dict(expected)
        resources["peak_bytes"] = (GUEST_MEMORY_MIB << 20) + 1
        with pytest.raises(ValueError, match="memory exceeded"):
            validate(data, {"guest_limits": expected})


@pytest.mark.parametrize("size", [0, 7, 850, 851, 1370])
def test_trace_limit_preserves_worker_exit_and_marks_missing_samples(size):
    from benchmarks.display_trace import compact_timings

    rows = [(10_000_000 + i * 1_000_000, "sample", i) for i in range(size)]
    if size:
        rows[-1] = (rows[-1][0], "exit-objects", 0)
    trace = compact_timings(rows)
    assert len(trace) == min(850, size)
    if not size:
        assert trace == []
        return
    assert trace[0] == [0, "sample", 0]
    assert trace[-1] == [size - 1, "exit-objects", 0]
    assert [t for t, _, _ in trace] == sorted(t for t, _, _ in trace)
    markers = [v for _, k, v in trace if k == "omitted"]
    assert markers == ([size - 849] if size > 850 else [])
    if markers:
        assert trace[-32][2] == size - 32


@pytest.mark.parametrize("size", [26, 126, 65536])
def test_synthetic_trace_marks_only_complete_images_and_command_boundaries(monkeypatch, size):
    from benchmarks import display_trace as trace
    from chimera_tp.platform import remote_ws as transport

    recorded = []
    wire = transport._frame_header(2, size) + b"T" + b"x" * (size - 1)
    response = transport._frame_header(2, 9) + b"\x13" + bytes(8)
    mock = SimpleNamespace(
        write_worker_message=lambda stream, lock, packet: True,
        _worker_wire=lambda stream: stream,
        _sendall_resilient=lambda sock, data: bool(sock),
    )
    # Never enable instrumentation outside the isolated display process.
    monkeypatch.setenv("WAYLAND_DISPLAY", "test-local")
    with pytest.raises(RuntimeError, match="benchmark guest"):
        trace.trace_bridge(mock)
    monkeypatch.setattr(trace, "check_guest", lambda: None)
    monkeypatch.setattr(trace, "mark", lambda name, value=0: recorded.append((name, value)))
    trace.trace_bridge(mock)
    assert mock.write_worker_message(None, None, b"\x14\0\1")
    assert mock.write_worker_message(None, None, b"\x10private")
    assert mock._worker_wire(None) is None
    assert mock.write_worker_message(None, None, b"\x12" + bytes(8))
    assert mock._worker_wire(response) is response
    assert mock._sendall_resilient(True, response)
    assert recorded == [("ingress", 0), ("ping", 9), ("pong", 9)]
    assert mock._worker_wire(wire) is wire
    assert mock._sendall_resilient(True, response)
    assert mock._sendall_resilient(True, wire)
    assert mock._worker_wire(wire) is wire
    assert not mock._sendall_resilient(False, wire)
    assert recorded[3:] == [
        ("bridge", size), ("sent", len(wire)), ("bridge", size), ("send-error", len(wire)),
    ]


def test_private_cost_trace_does_not_pollute_scored_runs(monkeypatch):
    from benchmarks import display_trace as trace

    proc = SimpleNamespace(pid=144, poll=lambda: None)
    # Fields 14 and 15 are utime and stime even when comm contains ") ".
    stat = "144 (demo) ) S " + "0 " * 10 + "30 12 0 0"
    monkeypatch.setattr(trace.Path, "read_text", lambda self: stat)
    assert trace._child_cpu(proc, 100) == 420000
    assert trace._child_cpu(None, 100) is None
    proc.poll = lambda: 0
    assert trace._child_cpu(proc, 100) is None
    monkeypatch.setattr(trace.socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")], raising=False)
    monkeypatch.setattr(trace, "os", SimpleNamespace(name="posix", getuid=lambda: 1000))
    with pytest.raises(RuntimeError, match="benchmark guest"):
        trace.GuestCost([], lambda: {})


@pytest.mark.parametrize("key", ["timing", "trace"])
def test_scorer_rejects_renamed_diagnostic_run(key):
    row = record()
    target = row["guest"] if key == "timing" else row["guest"]["resources"]
    target[key] = []
    with pytest.raises(ValueError, match="instrumented"):
        validate(row, {})


def test_quiet_start_requires_three_consecutive_intervals_below_threshold():
    from benchmarks.display_session import wait_quiet

    # 5%, 8%, 15% invalidates the streak before 2%, 5%, 10%.
    values = iter([0, 12500, 32500, 70000, 75000, 87500, 112500])
    clock = iter(range(0, 2000000000, 250000000))

    def measure():
        return {"cpu_usec": next(values), "time_ns": next(clock)}

    state = wait_quiet(measure=measure, pause=lambda _: None, intervals=6)
    assert state == {"elapsed_ns": 1500000000, "cpu_permille": [20.0, 50.0, 100.0]}
    with pytest.raises(TimeoutError):
        wait_quiet(measure=lambda: {"cpu_usec": 0, "time_ns": 0}, intervals=0)
    with pytest.raises(RuntimeError, match="interval counter"):
        wait_quiet(measure=lambda: {"cpu_usec": 0, "time_ns": 10}, pause=lambda _: None)


def test_renderer_and_startup_require_independent_confirmation():
    config = {"rdp_renderer": "software", "guest_start": "quiet"}
    row = record("rdp")
    row.update(config)
    row["events"].insert(1, [0.1, "renderer", "software"])
    resources = row["guest"]["resources"]
    resources.update(boot_cpu_usec=1234, guest_start="quiet",
                     quiet={"elapsed_ns": 860000000, "cpu_permille": [11, 22, 7]})
    validate(row, config)
    row["events"][1][2] = "default"
    with pytest.raises(ValueError, match="presentation mode"):
        validate(row, config)
    row["events"][1][2] = "software"
    resources["quiet"]["cpu_permille"][1] = 999
    with pytest.raises(ValueError, match="CPU plateau"):
        validate(row, config)
    resources["guest_start"] = "cold"
    with pytest.raises(ValueError, match="guest startup"):
        validate(row, config)


@pytest.mark.parametrize("bad", ["missing", "hotkey", "repeat", "wrong", "late", "negative", "mode"])
def test_keyboard_comparison_requires_matching_dom_and_socket_events(bad):
    config = {"web_input": "keyboard"}
    row = record()
    row.update(config)
    keys = [event for event in row["events"] if event[1] == "key"]
    for event in keys:
        event.append("keydown")
    dispatch = [[time + 1, "type_text", key] for time, _, key, _ in keys]
    row["observer"]["key_packets"] = dispatch
    row["summary"] = summarize(row)
    validate(row, config)
    if bad == "missing":
        dispatch.pop()
    elif bad == "hotkey":
        dispatch[1][1] = "hotkey"
    elif bad == "repeat":
        dispatch.append(dispatch[-1])
    elif bad == "wrong":
        dispatch[1][2] = "r"
    elif bad == "late":
        dispatch[1][0] = 260
    elif bad == "negative":
        dispatch[1][0] = 199
    elif bad == "mode":
        keys[1].pop()
    with pytest.raises(ValueError, match="input"):
        validate(row, config)


def keyboard_observation():
    row = record()
    row.update(web_input="keyboard", trace=True, bundle_sha256="a" * 64,
               poll_ms=4, guest_start="quiet")
    keys = [e for e in row["events"] if e[1] == "key"]
    row["observer"]["key_packets"] = [[e[0] + 1, "type_text", e[2]] for e in keys]
    for e in keys:
        e.append("keydown")
    # Wall-clock origins differ by many hours and may not be compared.
    offset = 52_000_000_000_000
    row["guest"]["inputs"]["keys"] = [
        [e[2], offset + 1_000_000 * (e[0] + 3)] for e in keys
    ]
    trace = [[100, "ingress", 0]]
    for t in (200, 300):
        trace.extend([
            [t, "ingress", 0], [t + .1, "input", 0], [t + .4, "dispatch", 0],
            [t + 3, "app", 0], [t + 3.2, "dispatched", 0], [t + 4, "paint", 0],
            [t + 5, "sample", 1], [t + 6, "patch", 512], [t + 6.1, "bridge", 512],
            [t + 6.2, "sent", 516],
        ])
    trace.extend([[400, "ingress", 0], [405, "omitted", 10]])
    row["guest"]["timing"] = trace
    row["summary"] = summarize(row)
    return row


def probed_keys():
    row = keyboard_observation()
    row["observer"]["probe_log"] = [[212, 9, 218], [308, 9, 309]]
    times = row["guest"]["timing"]
    times.extend([[213, "ping", 9], [213.2, "pong", 9], [307, "ping", 9], [307.1, "pong", 9]])
    times.sort(key=lambda v: v[0])
    return row


def test_probe_attribution_uses_separate_clocks_and_accepts_pending_echo():
    from benchmarks.display_key_trace import timeline

    row = probed_keys()
    a, b = timeline(row)
    assert a["probes"] == [dict(bytes=9, after_send_ms=11, rtt_ms=6, echo_before_image=False,
                                after_ingress_ms=13, guest_echo_ms=.2)]
    assert b["probes"][0]["echo_before_image"]
    row["observer"]["probe_log"][1][-1] = None
    assert timeline(row)[1]["probes"][0]["rtt_ms"] is None


@pytest.mark.parametrize("bad", ["missing", "bytes", "size", "nan", "unmatched", "backwards",
                                 "cross_key", "echo", "pending", "type", "oversize", "order"])
def test_probe_attribution_rejects_inconsistent_evidence(bad):
    from benchmarks.display_key_trace import timeline

    row = probed_keys()
    log = row["observer"]["probe_log"]
    times = row["guest"]["timing"]
    if bad == "missing":
        times.remove([213, "ping", 9])
    elif bad == "bytes":
        log[0][1] = 15
    elif bad == "size":
        log[0][1] = 8
    elif bad == "nan":
        log[0][0] = float("nan")
    elif bad == "unmatched":
        times.insert(0, [0, "pong", 9])
    elif bad == "backwards":
        log[0][-1] = 211
    elif bad == "cross_key":
        log[0][0] = 305
        log[0][-1] = 306
    elif bad == "echo":
        log[0][-1] = 310
    elif bad == "pending":
        log[0][-1] = None
    elif bad == "type":
        log[1][1] = True
    elif bad == "oversize":
        log.extend(log * 260)
    elif bad == "order":
        log.reverse()
    with pytest.raises(ValueError, match="probe"):
        timeline(row)


def test_key_trace_uses_relative_clocks_and_preserves_diagnostic_identity(tmp_path):
    from benchmarks.display_key_trace import analyze, timeline

    row = keyboard_observation()
    samples = timeline(row)
    assert len(samples) == 2
    assert [s["ms"]["total"] for s in samples] == [31, 21]
    assert [s["packet_to_gtk_delta"] for s in samples] == [0, 0]
    assert [s["gtk_to_receive_delta"] for s in samples] == [3, -3]
    assert [s["ms"]["outside_guest"] for s in samples] == [8.8, 2.8]
    assert samples[0]["ms"]["paint_to_capture"] == 1
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(row))
    assert analyze([path])["ms"]["total"]["p95"] == 31
    with pytest.raises(ValueError, match="duplicate"):
        analyze([path, path])
    row["trace"] = False
    row["guest"].pop("timing")
    assert "guest_total" not in timeline(row)[0]["ms"]
    other = tmp_path / "untraced.json"
    other.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="mixed"):
        analyze([path, other])


@pytest.mark.parametrize("bad", ["paint", "sample", "missing", "gap", "packet", "bytes",
                                 "residual", "errors", "time", "replay", "nan", "frame"])
def test_key_trace_rejects_missing_or_inconsistent_evidence(bad):
    from benchmarks.display_key_trace import timeline

    row = keyboard_observation()
    t = row["guest"]["timing"]
    if bad == "paint":
        t.pop(6)
    elif bad == "sample":
        t[7][1] = "stale"
    elif bad == "missing":
        t.pop(11)
    elif bad == "gap":
        t.insert(7, [204.5, "omitted", 4])
    elif bad == "packet":
        t[8][1] = "video"
    elif bad == "bytes":
        t[10][2] += 1
    elif bad == "residual":
        t[10][0] = 218
    elif bad == "errors":
        t[5][2] = 1
    elif bad == "time":
        row["guest"]["inputs"]["keys"][1][1] += 5000000
    elif bad == "replay":
        t.insert(7, t[6][:])
    elif bad == "nan":
        t[6][0] = float("nan")
    elif bad == "frame":
        row["events"][4][2] += 1
    with pytest.raises(ValueError):
        timeline(row)


@pytest.mark.parametrize("protocol", ["rdp", "web"])
def test_poll_interval_must_be_confirmed_by_both_observers(protocol):
    row = record(protocol)
    row["poll_ms"] = 4
    with pytest.raises(ValueError, match="marker interval"):
        validate(row, {"poll_ms": 4})
    row["observer"]["poll_ms"] = 4
    validate(row, {"poll_ms": 4})
    with pytest.raises(ValueError, match="mixed condition"):
        validate(row, {"poll_ms": 12})
    with pytest.raises(ValueError, match="marker interval"):
        validate(row, {})
    row["events"][4][5] = row["events"][4][0] + 1
    with pytest.raises(ValueError, match="observation bound"):
        validate(row, {"poll_ms": 4})


def test_nominal_poll_resolution_does_not_override_real_typing_intervals():
    from benchmarks.report_display_matrix import paired_observations, summarize_group, typing_intervals

    web, rdp = record(), record("rdp")
    for index in (4, 6):
        rdp["events"][index][0] += 8
    rdp["summary"] = summarize(rdp)
    pair = {"web": web, "rdp": rdp}
    old = paired_observations([((1, "f"), pair)])["metrics"]
    assert old["typing_p95"]["unresolved"] == 1
    for row in pair.values():
        row["poll_ms"] = 4
    precise = paired_observations([((1, "f"), pair)])["metrics"]
    assert precise["typing_p95"]["web"] == 1
    summary = {key: summarize_group([row]) for key, row in pair.items()}
    assert typing_intervals(summary)["p95"]["earlier"] == "overlap"
    for index in (4, 6):
        rdp["events"][index][5] = rdp["events"][index][0] - 5
    rdp["summary"] = summarize(rdp)
    summary["rdp"] = summarize_group([rdp])
    assert typing_intervals(summary)["p95"] == {"web": [16, 31], "rdp": [34, 39], "earlier": "web"}
    summary["web"]["typing_lower_ms"]["p95"] = 40
    with pytest.raises(ValueError, match="invalid typing bounds"):
        typing_intervals(summary)


@pytest.mark.parametrize("invalid", [True, "4", 1, 0, 4.0, -4, 17])
def test_controller_rejects_unsafe_marker_intervals(invalid):
    from benchmarks.display_clients import MicrosoftClient, WebClient

    with pytest.raises(ValueError, match="marker interval"):
        WebClient(None, None, poll_ms=invalid)
    with pytest.raises(ValueError, match="marker interval"):
        MicrosoftClient(None, None, poll_ms=invalid)


def test_assessment_rejects_mixing_the_code_renderer_and_sampling_interval():
    from benchmarks.assess_display import assess

    base = dict(schema="chimera.desktop-pair.v1", source={"code": "a" * 64}, chrome=["version"],
                conditions=dict(rate=30, seconds=3, samples=0, keys=24, poll_ms=4, rdp_renderer="software"),
                trials={"web": 8, "rdp": 8}, results={})
    second = copy.deepcopy(base)
    second["conditions"]["rate"] = 60
    qa = copy.deepcopy(base)
    qa["schema"] = "chimera.desktop-motion-quality.v1"
    qa["conditions"].update(samples=6, keys=8, seconds=4)
    with pytest.raises(ValueError, match="incomplete quality"):
        assess(base, second, qa)
    for key, edit in [("source", {"code": "b" * 64}), ("chrome", ["new"])]:
        with pytest.raises(ValueError, match="mixed build"):
            assess(base, {**second, key: edit}, qa)
    for update in ({"poll_ms": 12}, {"rdp_renderer": "default"}):
        other = copy.deepcopy(qa)
        other["conditions"].update(update)
        with pytest.raises(ValueError, match="mixed build"):
            assess(base, second, other)
    with pytest.raises(ValueError, match="missing source rate"):
        assess(base, base, qa)


def test_assessment_keeps_ties_and_reports_unresolved_pairs():
    from benchmarks.assess_display import describe_group
    from benchmarks.report_display_matrix import compare, paired_observations, summarize_group

    web, rdp = record(), record("rdp")
    pairs = [((1, "f"), {"web": web, "rdp": rdp}), ((2, "f"), {"rdp": rdp, "web": web})]
    group = {p: summarize_group([r, r]) for p, r in pairs[0][1].items()}
    group["lower_or_faster_observed"] = compare(group)
    group["paired"] = paired_observations(pairs)
    docs = {"results": {"f": group}, "records": [], "conditions": {"seconds": 2}}
    for p, r in pairs[0][1].items():
        docs["records"].append(dict(mode="f", protocol=p, summary=r["summary"],
                                    resources=r["guest"]["resources"]))
    result = describe_group(docs, "f")
    assert result["observed"] == {"web": 0, "rdp": 0, "tie": 15}
    assert result["typing_ranges_ms"]["p95"]["earlier"] == "overlap"
    assert result["paired_not_unanimous"]["fps"]["unresolved"] == 2
    assert result["per_client"]["web"]["session_cpu_ms_per_observed_frame"] == 200
    assert result["p99_leaders"] == {"typing_ms": "tie", "motion_lag_ms": "tie"}
    assert not result["observed_lead_including_p99"]
    group["web"]["typing_ms"]["p99"] += 10
    group["rdp"]["motion_lag_ms"]["p99"] += 10
    separate = describe_group(docs, "f")
    assert separate["p99_leaders"] == {"typing_ms": "rdp", "motion_lag_ms": "web"}
    assert separate["observed"] == result["observed"]
    assert not separate["observed_lead_including_p99"]
    with pytest.raises(ValueError, match="tail"):
        group["rdp"]["motion_lag_ms"]["p99"] = float("nan")
        describe_group(docs, "f")
    group["rdp"]["motion_lag_ms"]["p99"] = group["web"]["motion_lag_ms"]["p99"]
    group["paired"]["first_in_pair"] = {"rdp": 2}
    with pytest.raises(ValueError, match="unbalanced"):
        describe_group(docs, "f")


def test_motion_replay_checks_bounds_and_restores_environment(monkeypatch):
    from benchmarks.bench_display_pixels import motion_enabled, replay

    pytest.importorskip("PIL")
    key = "CHIMERA_MOTION_NATIVE"
    monkeypatch.setenv(key, "previous")
    import os

    src = bytes((1, 2, 3, 0, 9, 8, 7, 0))
    assert replay(src, [(1, 0, 1, 1, bytes(4))], 2, 1) == bytes((3, 2, 1)) * 2
    for tile in [(2, 0, 1, 1, bytes(4)), (0, 0, 1, 1, bytes([0, 2, 0, 0]))]:
        with pytest.raises(ValueError), motion_enabled(True):
            assert os.environ[key] == "1"
            replay(src, [tile], 2, 1)
        assert os.environ[key] == "previous"


def test_input_jitter_keeps_slow_keys_and_cancels_independent_clock_origins():
    from benchmarks.report_display_matrix import typing_jitter

    row = record()
    # First reflected key takes 281 ms. Arrival at the app is 250 ms
    # later than the quickest forward leg on this connection.
    for ev in row["events"][4:]:
        ev[0] += 250
    guest = row["guest"]["inputs"]["keys"]
    for item, delta in zip(guest, (100, 450, 550, 650), strict=True):
        item[1] = 1234567890000000 + delta * 1_000_000
    expected = typing_jitter([row])
    assert expected["to_app_excess_ms"] == dist([250, 0])
    assert expected["after_app_excess_ms"] == dist([10, 0])
    assert expected["over_100_ms"] == expected["over_100_ms_mostly_before_app"] == 1
    row["guest"]["inputs"]["keys"].pop(0)
    for item in guest:
        item[1] += 1000000000000000000
    for ev in row["events"]:
        ev[0] += 10000
    assert typing_jitter([row]) == expected
    # Baselines are per trial. Do not rank or discard any trial based on jitter.
    second = copy.deepcopy(row)
    second["events"][4][0] += 50
    assert typing_jitter([row, second])["after_app_excess_ms"] == dist([10, 0, 60, 0])
    guest[1][1] = guest[0][1] - 1
    with pytest.raises(ValueError, match="guest input time"):
        typing_jitter([row])


def test_jitter_does_not_blame_the_forward_leg_for_late_video():
    from benchmarks.report_display_matrix import typing_jitter

    row = record()
    row["guest"]["inputs"]["keys"] = [["a", 1000000], ["a", 351000000]]
    for ev in row["events"][4:]:
        ev[0] += 250
    result = typing_jitter([row])
    assert result["to_app_excess_ms"] == dist([0, 0])
    assert result["after_app_excess_ms"] == dist([260, 0])
    assert result["over_100_ms"] == 1
    assert result["over_100_ms_mostly_before_app"] == 0
    row["guest"]["inputs"]["keys"].pop()
    with pytest.raises(ValueError, match="key count"):
        typing_jitter([row])


def test_open_events_keep_connection_and_render_waits_separate():
    from benchmarks.report_display_matrix import opening_phases

    web = record()
    assert opening_phases(web) is None
    web["events"].insert(1, [22, "connected"])
    assert opening_phases(web) == {"connected_ms": 22, "connected_to_frame_ms": 58}
    web["events"].insert(2, [25, "connected"])
    with pytest.raises(ValueError, match="connection"):
        opening_phases(web)
    web["events"].pop(2)
    web["events"][1][0] = 81
    with pytest.raises(ValueError, match="connection"):
        opening_phases(web)
