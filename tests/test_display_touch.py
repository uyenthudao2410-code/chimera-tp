"""Self-check the isolated feedback observer without opening an OS session."""
from __future__ import annotations

import pytest

from benchmarks.bench_display_touch import MOVES, TAPS, verify_events
from benchmarks.display_clients import WebClient
from benchmarks.display_transport import Channel


def trace():
    events = [[0, "frame", 0xA000, 1366, 768]]
    pointer = []
    for i in range(1, TAPS + MOVES + 1):
        tick = i * 40
        tap = i <= TAPS
        events.extend([
            [tick, "touchend" if tap else "touchmove", 0 if tap else 2, tick-1],
            [tick+1, "pointer", 3 if tap else 4, 201, 325, 0 if tap else -10],
            [tick+22, "frame", (0xA000 if tap else 0xA400) + i, 1366, 768],
        ])
        pointer.append(["release-1" if tap else "scroll-down", i, 201, 325, tick+9])
    events.append([(TAPS + MOVES+1)*40, "touchend", 0])
    return events, pointer


def test_feedback_binds_browser_clock_to_guest_pixels():
    events, pointer = trace()
    timing = verify_events(events, pointer)
    assert timing["tap_ms"]["n"] == TAPS
    assert timing["scroll_ms"]["n"] == MOVES
    assert timing["tap_ms"]["p95"] == timing["scroll_ms"]["p95"] == 22


@pytest.mark.parametrize("damage", [
    "miss", "double", "retarget", "horizontal", "scroll_reversed", "no_release", "late",
    "stale", "scaled", "skipped", "wrong_fingers",
])
def test_feedback_refuses_incomplete_or_misordered_trials(damage):
    events, pointer = trace()
    if damage == "miss":
        pointer.pop(0)
    elif damage == "double":
        pointer.insert(1, pointer[0])
    elif damage == "retarget":
        pointer[0][2] += 7
    elif damage == "horizontal":
        events[-3][-1] = 0
    elif damage == "scroll_reversed":
        pointer[-1][0] = "scroll-up"
    elif damage == "no_release":
        events.pop()
    elif damage == "late":
        events[2][0] = events[3][0] + 5
    elif damage == "stale":
        events[-2][2] = events[3][2]
    elif damage == "scaled":
        events[3][3] = 1280
    elif damage == "skipped":
        events[3][2] += 1
    elif damage == "wrong_fingers":
        events[-4][2] = 1
    with pytest.raises(ValueError):
        verify_events(events, pointer)


def test_touch_only_exists_on_an_isolated_web_benchmark():
    archive = "/home/demo/.cache/chimera-display-bench/" + "f"*64 + ".zip"
    with pytest.raises(ValueError):
        Channel("demo", archive, "rdp", 30, 3, touch=True)
    channel = Channel("demo", archive, "web", 30, 3)
    with pytest.raises(ValueError):
        WebClient(channel, None, "touch", touch_size=(390, 844))
    channel = Channel("demo", archive, "web", 30, 3, touch=True)
    assert all(flag in channel.argv[-1] for flag in ("PrivateNetwork=yes", "PrivateTmp=yes", "--touch"))
    with pytest.raises(ValueError):
        WebClient(channel, None, "touch", touch_size=(1366, 768))
    WebClient(channel, None, "touch", touch_size=(390, 844), avc_only=True)


def test_timing_breakdown_rejects_frames_that_arrived_before_input():
    from benchmarks.bench_display_touch import stage_samples

    events, _ = trace()
    for item in events:
        if item[1] == "frame" and item[0]:
            item.append(item[0] - 4)
    timing = stage_samples(events)
    assert timing["scroll"]["dispatch"] == [1] * MOVES
    assert timing["tap"]["handler"] == [1] * TAPS
    assert timing["tap"]["stamp_to_marker"] == [23] * TAPS
    assert timing["tap"]["wire_to_first_image"] == [17] * TAPS
    assert timing["scroll"]["browser"] == [4] * MOVES
    for invalid in (None, events[2][0] - 1, events[3][0] + 1):
        events[3][5] = invalid
        with pytest.raises(ValueError):
            stage_samples(events)


def test_rdp_pointer_channel_does_not_accept_web_or_unrestricted_commands(monkeypatch):
    from benchmarks.display_clients import MicrosoftClient

    archive = "/home/demo/.cache/chimera-display-bench/" + "f"*64 + ".zip"
    with pytest.raises(ValueError):
        Channel("demo", archive, "web", 30, 3, rdp_pointer=True)
    with pytest.raises(ValueError):
        Channel("demo", archive, "rdp", 30, 3, rdp_pointer=1)
    ordinary = Channel("demo", archive, "rdp", 30, 3)
    with pytest.raises(ValueError):
        MicrosoftClient(ordinary, None).pointer("portrait")
    channel = Channel("demo", archive, "rdp", 30, 3, rdp_pointer=True)
    assert "PrivateNetwork=yes" in channel.argv[-1] and "--rdp-pointer" in channel.argv[-1]
    adapter = MicrosoftClient(channel, None)
    commands = []
    monkeypatch.setattr(adapter, "_send", commands.append)
    for name in ("click", "1,1", "portrait\na", "", None):
        with pytest.raises(ValueError):
            adapter.pointer(name)
    adapter.pointer("portrait")
    assert commands == ["portrait"]


def paired_trace(orientation="portrait"):
    from benchmarks.bench_display_touch import LIMITS, stage_samples
    from benchmarks.display_pointer import pointer_samples

    rows = []
    for arm in ("rdp", "tiles420"):
        events, pointer = trace()
        portrait = orientation == "portrait"
        positions = (799, 567) if portrait else (759, 610)
        events[0].append(0)
        for i, item in enumerate(pointer):
            tap = i < TAPS
            coords = (positions[i % 2], 384) if tap else ((683, 558) if portrait else (684, 496))
            events[3*i+2][3:5] = item[2:4] = coords
            events[3*i+3].append(events[3*i+3][0] - 4)
            if not tap and arm == "rdp":
                events[3*i+2][5] = -120
        events[-1].append(events[-1][0])
        observer = {"invalid": 0, "poll_ms": 4, "reads": 50}
        if arm == "rdp":
            events = [e for e in events if e[1] in ("frame", "pointer")]
            events.insert(0, [0, "renderer", "software"])
            observer.update(invalid=4, invalid_live=0, exit_code=0)
        else:
            observer["viewer"] = {"errors": 0, "dropped": 0}
        dispatch = pointer_samples(events, pointer, orientation)
        row = {
            "ok": True, "turn": 1, "orientation": orientation, "arm": arm, "exit_code": 0,
            "errors": [], "observer": observer, "events": events, "dispatch_summary": dispatch,
            "summary": dispatch, "initial_quality": {"exact_rgb": True}, "final_quality": {"exact_rgb": True},
            "guest": {"inputs": {"pointer": pointer}, "resources": {
                "cpu_usec": 12345, "peak_bytes": 12 << 20, "limits": LIMITS.copy(),
            }},
            "tx": 99, "rx": 345, "tap_down_bytes": 40, "scroll_down_bytes": 120,
        }
        if arm != "rdp":
            row.update(summary=verify_events(events, pointer), stage_samples_ms=stage_samples(events))
        rows.append(row)
    return rows


def webkit_trace():
    from benchmarks.display_pointer import LIMITS

    events = [
        [0, "start", "?peer=fixture&codec=tile&cursor=0&monitor=1&copyrect=1&surface=1&lossless=1&repeat=1&columns=1"],
        [120, "connected"], [200, "frame", 0xa000, 1366, 768, 178],
    ]
    received = []
    for i in range(TAPS):
        t = 250 + 60*i
        x = 799 if i % 2 == 0 else 567
        events.extend([
            [t, "touchstart", 1, t], [t + 3, "touchend", 0, t + 3],
            [t + 4, "pointer", 3, x, 384, 0], [t + 52, "frame", 0xa001 + i, 1366, 768, t + 46],
        ])
        received.append(["release-1", i+1, x, 384, (t + 7)*1000000])
    return {
        "arm": "webkit", "orientation": "portrait", "events": events, "exit_code": 0, "errors": [],
        "observer": {"invalid": 0, "poll_ms": 4, "reads": 9, "captures": 9, "key_packets": [],
                     "viewer": {"mode": "tile", "codec": "PNG 1:1", "errors": 0, "dropped": 0, "queue": 0,
                                "width": 1366, "height": 768, "switchPending": False, "repaintPending": False,
                                "drawn": 9, "received": 9, "lastAck": 9}},
        "guest": {"inputs": {"pointer": received}, "resources": {"limits": LIMITS.copy()}},
        "targets": [[567, 799], 384], "initial_quality": {"exact_rgb": True}, "final_quality": {"exact_rgb": True},
    }


@pytest.mark.parametrize("damage", [
    None, "mode", "tap", "extra", "ack", "late", "nan", "pixel", "reconnect", "capability",
    "geometry", "orientation", "timestamp", "first", "keys", "fallthrough", "unpainted",
])
def test_webkit_measurements_reject_inconsistent_replays(damage):
    from benchmarks.bench_display_webkit import verify

    row = webkit_trace()
    events = row["events"]
    viewer = row["observer"]["viewer"]
    pointer = row["guest"]["inputs"]["pointer"]
    if not damage:
        assert verify(row) == [
            {"release_ms": 49, "command_ms": 48, "to_packet_ms": 42, "decode_and_poll_ms": 6}
        ] * TAPS
        return
    if damage == "mode":
        viewer["mode"] = "h264"
    elif damage == "tap":
        pointer[4][2] += 3
    elif damage == "extra":
        pointer.append(pointer[-1])
    elif damage == "ack":
        viewer["lastAck"] = None
    elif damage == "late":
        events[6][5] = events[5][0] - 1
    elif damage == "nan":
        pointer[0][2] = float("nan")
    elif damage == "pixel":
        row["final_quality"]["exact_rgb"] = False
    elif damage == "reconnect":
        events.append([1500, "disconnect"])
    elif damage == "capability":
        events[0][2] += "&switch=1"
    elif damage == "geometry":
        events[6][4] = 540
    elif damage == "orientation":
        row["orientation"] = "landscape"
    elif damage == "timestamp":
        pointer[4][4] = pointer[3][4] - 1
    elif damage == "first":
        events[2][5] = events[1][0] - 1
    elif damage == "keys":
        row["observer"]["key_packets"].append([304, "hotkey", "d"])
    elif damage == "fallthrough":
        events[0][2] = events[0][2].replace("surface=1", "surface=0")
    elif damage == "unpainted":
        viewer["received"] += 1
    else:
        raise AssertionError(damage)
    with pytest.raises(ValueError):
        verify(row)


def test_uses_viewer_clock_with_a_fixed_target_and_live_marker():
    from benchmarks.display_pointer import compare_pointer

    rows = paired_trace() + paired_trace("landscape")
    results = compare_pointer(rows)
    assert results["rdp"]["invalid_live_reads"] == 0
    for arm in ("rdp", "tiles420"):
        assert results[arm]["tap_ms"]["n"] == TAPS * 2
        assert results[arm]["scroll_ms"]["n"] == MOVES * 2
        assert results[arm]["tap_ms"]["p50"] == 21
        assert results[arm]["first_scroll_ms"]["p95"] == 21
        assert results[arm]["rx"] == 690


@pytest.mark.parametrize("damage", [
    "invalid_live", "missing_live", "viewer", "adapter", "renderer", "guest", "offset", "time",
    "order", "target", "duplicate", "length", "missing_arm", "orientation", "summary", "negative",
    "marker", "guest_clock", "nan", "poll", "extra", "duplicate_marker", "missing_response",
])
def test_pointer_scoring_rejects_unreliable_comparisons(damage):
    from benchmarks.display_pointer import compare_pointer

    rows = paired_trace()
    rdp, web = rows
    if damage == "invalid_live":
        rdp["observer"]["invalid_live"] = 1
    elif damage == "missing_live":
        del rdp["observer"]["invalid_live"]
    elif damage == "viewer":
        web["observer"]["viewer"]["errors"] = 1
    elif damage == "adapter":
        rdp["observer"]["exit_code"] = 2
    elif damage == "renderer":
        rdp["events"][0][2] = "default"
    elif damage == "guest":
        rdp["guest"]["resources"]["limits"]["memory_mib"] += 32
    elif damage == "offset":
        web["guest"]["inputs"]["pointer"][4][2] += 4
    elif damage == "time":
        rdp["events"][2][0] += 51
    elif damage == "order":
        rdp["events"][2:4] = rdp["events"][2:4][::-1]
    elif damage == "target":
        web["events"][2][3] += 1
    elif damage == "duplicate":
        rows.append(rdp)
    elif damage == "length":
        rdp["events"][2].pop()
    elif damage == "missing_arm":
        rows.pop()
    elif damage == "orientation":
        web["orientation"] = "landscape"
    elif damage == "summary":
        web["dispatch_summary"]["samples_ms"]["scroll"][5] += 1
    elif damage == "negative":
        web["events"][0][0] = -1
    elif damage == "marker":
        web["events"][3][2] += 1
    elif damage == "guest_clock":
        web["guest"]["inputs"]["pointer"][-1][-1] = 0
    elif damage == "nan":
        web["guest"]["inputs"]["pointer"][2][2] = float("nan")
    elif damage == "poll":
        web["observer"]["poll_ms"] = 12
    elif damage == "extra":
        rdp["events"].append(rdp["events"][2])
    elif damage == "duplicate_marker":
        web["events"].append(web["events"][3])
    elif damage == "missing_response":
        rdp["events"].pop()
    with pytest.raises(ValueError):
        compare_pointer(rows)


def moving_trace():
    events = [[0, "frame", 0xa000, 1366, 768], [1, "touchstart", 2, 1]]
    inputs = []
    for i in range(1, 9):
        start = i * 16
        events.extend([
            [start, "touchmove", 2, start - 1], [start + 1, "pointer", 4, 684, 496, -23],
        ])
        inputs.append(["scroll-down", i, 684, 496, start + 5])
        if i % 2 == 0:
            events.append([start + 10, "frame", 0xa400 + i, 1366, 768])
    events.append([330, "touchend", 0, 330])
    return events, inputs


def test_swipe_preserves_every_command_even_when_paints_are_coalesced():
    from benchmarks.display_swipe import score

    events, inputs = moving_trace()
    result = score(events, inputs)
    assert result["commands"] == result["gtk"] == 8
    assert result["markers"] == 4
    assert result["command_to_image_ms"] == [25, 9] * 4
    assert result["last_move_to_image_ms"] == 10
    assert result["frame_gaps_ms"] == [32, 32, 32]
    assert result["marker_fps"] == 31.25
    # Missing GTK events cannot justify precise per-input times. Retain
    # the discrepancy and the observed cadence independently.
    events[-2][2] -= 1
    result = score(events, inputs[:-1])
    assert result["commands"] == 8 and result["gtk"] == 7
    assert not result["command_to_image_ms"]


@pytest.mark.parametrize("damage", [
    "stale", "reverse", "clock", "double", "cancel", "target", "late", "wheel", "press",
    "resize", "misorder", "wrong_clock", "not_two", "no_hold", "coords", "omitted",
])
def test_swipe_rejects_invalid_inputs_or_visible_state(damage):
    from benchmarks.display_swipe import score

    events, inputs = moving_trace()
    if damage == "stale":
        events[-2][2] -= 1
    elif damage == "reverse":
        inputs[-1][0] = "scroll-up"
    elif damage == "clock":
        inputs[1][-1] = inputs[0][-1]
    elif damage == "double":
        events.append(events[-1])
    elif damage == "cancel":
        events.append([399, "touchcancel", 0])
    elif damage == "target":
        events[3][3] += 1
    elif damage == "late":
        events[-1][0] += 100
        events.append([events[-1][0]+1, "pointer", 4, 684, 496, -12])
    elif damage == "wheel":
        events[3][-1] = -120
    elif damage == "press":
        events[3][2] = 3
    elif damage == "resize":
        events[-2][3] = 1280
    elif damage == "misorder":
        events[6][2] += 2
    elif damage == "wrong_clock":
        events[1][0] = float("nan")
    elif damage == "not_two":
        events[2][2] = 1
    elif damage == "no_hold":
        events[-1][0] = events[-2][0] + 5
    elif damage == "coords":
        inputs[-1][2] += 11
    elif damage == "omitted":
        events.pop()
    with pytest.raises(ValueError):
        score(events, inputs)


@pytest.mark.parametrize("damage", ["case", "summary", "stage", "ok", "dispatch"])
def test_resumed_pointer_trial_rechecks_source_measurements(damage):
    from benchmarks.bench_display_touch import verify_trial

    row = paired_trace()[1]
    case = {"turn": 1, "arm": "tiles420", "orientation": "portrait"}
    verify_trial(row, case, rdp=True)
    if damage == "case":
        case["orientation"] = "landscape"
    elif damage == "summary":
        row["summary"]["samples_ms"]["tap"][1] = 1
    elif damage == "stage":
        row["stage_samples_ms"]["tap"]["browser"][0] = 0
    elif damage == "ok":
        row["ok"] = False
    elif damage == "dispatch":
        row["dispatch_summary"]["scroll_ms"]["p50"] = .1
    with pytest.raises(ValueError):
        verify_trial(row, case, rdp=True)


def wheel_trace():
    inputs = []
    events = [[0, "renderer", "software"], [20, "frame", 0xa000, 1366, 768]]
    for i in range(1, 48):
        stamp = 100 + 19 * i
        events.append([stamp, "pointer", 4, 683, 645, -120])
        inputs.append(["scroll-down", i, 683, 645, stamp + 3])
        if i % 3 == 0 or i == 47:
            events.append([stamp + 10, "frame", 0xa400 + i, 1366, 768])
    return events, inputs


def test_wheel_dispatch_and_marker_counts_are_separate():
    from benchmarks.display_swipe import score

    events, inputs = wheel_trace()
    result = score(events, inputs, wheel="portrait")
    assert result["commands"] == result["gtk"] == 47
    assert result["markers"] == 16
    assert result["command_to_image_ms"] == [48, 29, 10] * 15 + [29, 10]
    events[-1][2] -= 1
    unpaired = score(events, inputs[:-1], wheel="portrait")
    assert unpaired["gtk"] == 46 and unpaired["command_to_image_ms"] == []


@pytest.mark.parametrize("damage", [
    "delta", "lost", "extra", "location", "cadence", "orientation", "touch", "bad_final",
])
def test_wheel_cannot_be_substituted_for_a_different_workload(damage):
    from benchmarks.display_swipe import score

    events, inputs = wheel_trace()
    if damage == "delta":
        events[2][-1] += 1
    if damage == "lost":
        del events[3]
    if damage == "extra":
        events.insert(2, events[2])
    if damage == "location":
        events[2][3] += 1
    if damage == "cadence":
        events[3][0] = events[2][0] + 1
    if damage == "touch":
        events.append([1200, "touchend", 0])
    if damage == "bad_final":
        events[-1][2] -= 1
    with pytest.raises(ValueError):
        score(events, inputs, wheel="landscape" if damage == "orientation" else "portrait")


def test_wheel_profiles_are_bound_to_the_private_guest(monkeypatch):
    from benchmarks.display_clients import MicrosoftClient

    archive = "/home/demo/.cache/chimera-display-bench/" + "a"*64 + ".zip"
    adapter = MicrosoftClient(Channel("demo", archive, "rdp", 30, 3, rdp_pointer=True), None)
    commands = []
    monkeypatch.setattr(adapter, "_send", commands.append)
    adapter.pointer("landscape", wheel=True)
    with pytest.raises(ValueError):
        adapter.pointer("portrait", wheel=1)
    with pytest.raises(ValueError):
        adapter.pointer("wheel-landscape", wheel=True)
    with pytest.raises(ValueError):
        MicrosoftClient(Channel("demo", archive, "rdp", 30, 3), None).pointer("portrait", wheel=True)
    assert commands == ["wheel-landscape"]


def travel_trace():
    from benchmarks.bench_display_travel import LIMITS, VECTORS

    events = [[0, "frame", 0xA000, 1366, 768]]
    trace = [["paint", 90001, 0, 0, 768, 32768]]
    position = 0
    for i, dy in enumerate(VECTORS, 1):
        base = i * 1000
        events.extend([
            [base, "touchstart", 1], [base + 10, "touchmove", 1],
            [base + 11, "pointer", 4, 683, 400, -dy],
            [base + 35, "frame", 0xA000 + i, 1366, 768], [base + 300, "touchend", 0],
        ])
        position += dy * 3
        trace.extend([["axis", 90001 + base, 0, dy, 0],
                      ["paint", 90002 + base, i, position, 768, 32768]])
    return {
        "guest": {"resources": {"limits": LIMITS.copy()},
                  "inputs": {"keys": [], "focus": [90000], "travel": trace}},
        "exit_code": 0, "errors": [], "admission": ["admission ok"],
        "viewer": {"invalid": 0, "key_packets": [], "captures": 5, "poll_ms": 4},
        "scale": 3, "events": events,
    }


def test_travel_measures_content_and_rejects_missing_input():
    from benchmarks.bench_display_travel import score

    row = travel_trace()
    assert [d["ratio"] for d in score(row)] == [1] * 4
    assert [d["first_ms"] for d in score(row)] == [25] * 4
    row["guest"]["inputs"]["travel"][-1][3] -= 3
    assert score(row)[-1]["error_css"] == -1
    archive = "/home/demo/.cache/chimera-display-bench/" + "f"*64 + ".zip"
    for protocol in ("web", "rdp"):
        with pytest.raises(ValueError):
            Channel("demo", archive, protocol, 30, 3, travel=True)
    channel = Channel("demo", archive, "web", 30, 3, touch=True, travel=True)
    assert all(arg in channel.argv[-1] for arg in ("PrivateNetwork=yes", "--touch", "--travel"))


@pytest.mark.parametrize("damage", (
    "no-event", "no-end", "duplicate", "missing-paint", "direction", "reordered", "overflow",
    "invalid-image", "NaN", "scaled", "fake-drag", "button", "pointer", "changed-scale",
    "two-fingers", "autoscroll", "high-load", "too-early", "before-drag",
))
def test_travel_rejects_invalid_trials(damage):
    from benchmarks.bench_display_travel import score

    row = travel_trace()
    trace = row["guest"]["inputs"]["travel"]
    events = row["events"]
    if damage == "no-event":
        trace[:] = [r for r in trace if r[0] != "axis"]
    elif damage == "no-end":
        events.pop()
    elif damage == "duplicate":
        events[-2][2] -= 1
    elif damage == "missing-paint":
        trace.pop()
    elif damage == "direction":
        trace[-1][3] = trace[-3][3] + 10
    elif damage == "reordered":
        trace[3][1] = 0
    elif damage == "overflow":
        trace *= 300
    elif damage == "invalid-image":
        row["viewer"]["invalid"] += 1
    elif damage == "NaN":
        trace[4][3] = float("nan")
    elif damage == "scaled":
        events[4][3] = 480
    elif damage == "fake-drag":
        del events[3]
    elif damage == "button":
        trace[1][0] = "button"
    elif damage == "pointer":
        events[3][2] = 3
    elif damage == "changed-scale":
        row["scale"] = float("inf")
    elif damage == "two-fingers":
        events[2][2] = 2
    elif damage == "autoscroll":
        events[5][0] = events[4][0]
    elif damage == "high-load":
        row["admission"].append("deferred cpu")
    elif damage == "too-early":
        events[4][0] = 1
    elif damage == "before-drag":
        events[4][0] = events[1][0]
        events[2:5] = [events[4], events[2], events[3]]
    with pytest.raises(ValueError):
        score(row)


def pixel_trace():
    events, guest = moving_trace()
    trace = [[0, "start", "?axis=1"], [0, "axis-format", 1, 1]]
    for event in events:
        trace.append(event)
        if event[1] == "pointer":
            event[2] = 5
            event[5] = -120
            trace.append([event[0], "axis-unit", 0])
    return trace, guest


def test_pixel_swipe_units_are_not_converted_to_discrete_wheel_notches():
    from benchmarks.display_swipe import score, scroll_format

    events, guest = pixel_trace()
    result = score(events, guest)
    assert result["commands"] == result["gtk"] == 8
    assert result["unit"] == "1/16 remote pixel" and result["scroll_units"] == 8 * 120
    assert scroll_format([[0, "start"], [1, "pointer", 4, 0, 0, -120]]) == 4
    assert scroll_format([[0, "start", 0], [1, "pointer", 4, 0, 0, -120]]) == 4


@pytest.mark.parametrize("mutation", [
    "no-query", "duplicate-query", "no-hello", "extra-hello", "hello-after-frame", "version",
    "wrong-format", "no-unit", "wrong-unit", "unknown-unit", "unit-time", "unit-after-next",
    "legacy-mixed", "length", "zero", "positive", "clipped", "fraction", "overflow",
])
def test_pixel_swipe_validates_every_unit_and_handshake(mutation):
    from benchmarks.display_swipe import score

    events, guest = pixel_trace()
    pointer = next(e for e in events if e[1] == "pointer")
    unit = next(e for e in events if e[1] == "axis-unit")
    if mutation == "no-query":
        events[0][2] = "?codec=h264"
    elif mutation == "duplicate-query":
        events[0][2] += "&axis=1"
    elif mutation == "no-hello":
        del events[1]
    elif mutation == "extra-hello":
        events.insert(1, events[1])
    elif mutation == "hello-after-frame":
        events[1], events[2] = events[2], events[1]
    elif mutation == "version":
        events[1][2] += 1
    elif mutation == "wrong-format":
        events[1][3] += 1
    elif mutation == "no-unit":
        events.remove(unit)
    elif mutation == "wrong-unit":
        unit[2] = 1
    elif mutation == "unknown-unit":
        unit[2] = -1
    elif mutation == "unit-time":
        unit[0] -= 1
    elif mutation == "unit-after-next":
        events.remove(unit)
        events.insert(8, unit)
    elif mutation == "legacy-mixed":
        pointer[2] = 4
    elif mutation == "length":
        pointer.append(0)
    elif mutation == "zero":
        pointer[5] = 0
    elif mutation == "positive":
        pointer[5] = 120
    elif mutation == "clipped":
        pointer[5] = -2881
    elif mutation == "fraction":
        pointer[5] = -1.25
    elif mutation == "overflow":
        pointer[5] = -32768
    with pytest.raises(ValueError):
        score(events, guest)


def test_webkit_tap_trace_includes_negotiation_before_any_paint():
    from benchmarks.bench_display_webkit import verify

    row = webkit_trace()
    row["axis"] = True
    events = row["events"]
    events[0][2] += "&axis=1"
    events.insert(2, [140, "axis-format", 1, 1])
    assert len(verify(row)) == TAPS
    events[2][0] = 180
    with pytest.raises(ValueError):
        verify(row)


@pytest.mark.parametrize(("gtk", "units"), [(3, "text"), (4, "pixels"), (4, "gtk4")])
def test_travel_uses_the_requested_widget_and_network_scale(gtk, units):
    from benchmarks.bench_display_travel import score

    row = travel_trace()
    row.update(gtk=gtk, units=units)
    trace = row["guest"]["inputs"]["travel"]
    trace.insert(0, ["gtk", 90000, gtk, 22, 4])
    if gtk == 4:
        for event in trace:
            if event[0] == "axis":
                event.append(1)
    wire = [[0, "start", "?axis=1"], [0, "axis-format", 1, 1]]
    for event in row["events"]:
        wire.append(event)
        if event[1] == "pointer":
            event[2] = 5
            # 72 CSS px at 3x is larger than the per-packet cap. Split
            # every drag into two legal and individually tagged samples.
            factor = 2.5 if units == "gtk4" else 1
            distance = round(event[5] * 48 / factor)
            event[5] = distance // 2
            wire.append([event[0], "axis-unit", int(gtk == 4)])
            wire.append([event[0] + 8, *event[1:5], distance - event[5]])
            wire.append([event[0] + 8, "axis-unit", int(gtk == 4)])
    row["events"] = wire
    assert all(abs(r["command_px"] * factor - r["expected_px"]) <= .1 for r in score(row))
    if gtk == 4:
        other = "pixels" if units == "gtk4" else "gtk4"
        with pytest.raises(ValueError, match="wire distance"):
            score({**row, "units": other})
    for wrong in ({"units": "legacy"}, {"gtk": 7}, {"units": "pixels" if gtk == 3 else "text"}):
        with pytest.raises(ValueError):
            score({**row, **wrong})
    if gtk == 4:
        axis = next(e for e in trace if e[0] == "axis")
        axis[-1] = 0
        with pytest.raises(ValueError):
            score(row)
        axis[-1] = 1
    packet = next(e for e in wire if e[1] == "pointer")
    packet[5] *= -1
    with pytest.raises(ValueError):
        score(row)


def test_gtk4_is_only_available_on_the_isolated_travel_guest():
    archive = "/home/demo/.cache/chimera-display-bench/" + "f"*64 + ".zip"
    for protocol in ("web", "rdp"):
        with pytest.raises(ValueError):
            Channel("demo", archive, protocol, 30, 3, gtk4=True)
    trial = Channel("demo", archive, "web", 30, 3, touch=True, travel=True, gtk4=True)
    assert all(s in trial.argv[-1] for s in ("PrivateNetwork=yes", "--travel", "--touch", "--gtk4"))


def test_one_finger_swipe_is_verifiable_and_cannot_replace_a_pair():
    from benchmarks.display_swipe import WHEEL_COMMANDS, compare_wheel, score, swipe_steps
    from benchmarks.report_display_touch import expected_plan

    events, inputs = moving_trace()
    for event in events:
        if event[1] in ("touchstart", "touchmove"):
            event[2] = 1
    measured = score(events, inputs, contacts=1)
    assert measured["commands"] == measured["gtk"] == 8
    assert measured["command_to_image_ms"] == [25, 9] * 4
    assert swipe_steps(1) == WHEEL_COMMANDS == 47
    assert swipe_steps(2) == 48
    with pytest.raises(ValueError):
        score(events, inputs)
    plan = expected_plan(8, True, contacts=1)
    assert len(plan) == 8 and all(item["web_contacts"] == 1 for item in plan)
    assert [r["arm"] for r in plan].count("rdp") == 4
    assert all("web_contacts" not in r for r in expected_plan(8, True))
    with pytest.raises(ValueError, match="mix"):
        compare_wheel([{"arm": "tiles420", "web_contacts": 1}, {"arm": "rdp", "web_contacts": 2}])
    for damage in ("touchmove", "touchstart", "touchend"):
        event = next(e for e in events if e[1] == damage)
        count = event[2]
        event[2] = 2
        with pytest.raises(ValueError):
            score(events, inputs, contacts=1)
        event[2] = count
    extra = [*events[:2], [2, "touchstart", 2, 2], *events[2:]]
    with pytest.raises(ValueError):
        score(extra, inputs, contacts=1)


@pytest.mark.parametrize("value", [None, 0, 3, -1, True, 2.0, "1"])
def test_rejects_invalid_contact_schedules(value):
    from benchmarks.display_swipe import swipe_steps

    with pytest.raises(ValueError):
        swipe_steps(value)
