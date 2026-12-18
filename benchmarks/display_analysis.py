"""Quality and timing from paired tests. Derive results only from verified pixels."""
from __future__ import annotations

import hashlib
from io import BytesIO
import math
from statistics import median


def dist(values):
    values = sorted(values)
    if not values or not all(math.isfinite(x) and x >= 0 for x in values):
        raise ValueError("empty or invalid measurement")
    return {
        "n": len(values), "p50": round(median(values), 2),
        "p95": round(values[math.ceil(.95 * len(values)) - 1], 2),
        "p99": round(values[math.ceil(.99 * len(values)) - 1], 2),
        "max": round(values[-1], 2),
    }


def picture_quality(frame, reference, *, full=False):
    from PIL import Image, ImageChops, ImageStat

    image = Image.open(BytesIO(frame)).convert("RGB")
    source = Image.open(BytesIO(reference)).convert("RGB")
    expected_source = (1366, 768) if full else (576, 138)
    if image.size != (1366, 768) or source.size != expected_source:
        raise ValueError(f"non-native picture {image.size} or malformed source {source.size}")
    crop = image if full else image.crop((20, 160, 596, 298))
    delta = ImageChops.difference(crop, source)
    stat = ImageStat.Stat(delta)
    squared_error = sum(stat.sum2) / (3 * crop.width * crop.height)
    return {
        "source_sha256": hashlib.sha256(source.tobytes()).hexdigest(),
        "received_sha256": hashlib.sha256(crop.tobytes()).hexdigest(),
        "mean_absolute_error": round(sum(stat.mean) / 3, 5),
        "psnr_db": round(10 * math.log10(255 ** 2 / squared_error), 2) if squared_error else None,
        "exact_rgb": not delta.getbbox(),
    }


def _verified_dispatch(row, keys):
    """Bind browser timestamps to the actual command on its test socket."""
    mode = row.get("web_input")
    packets = row["observer"].get("key_packets")
    if row["protocol"] != "web" or (mode is None and packets is None):
        return []
    if mode not in ("keyboard", "protocol") or not isinstance(packets, list) or len(packets) != len(keys):
        raise ValueError("unverified input mode or packet count")
    source, operation = (("keydown", "type_text") if mode == "keyboard" else ("direct", "hotkey"))
    delays = []
    for i, ((idx, event), packet) in enumerate(zip(keys, packets)):
        if (event[3:] != [source] or not isinstance(packet, list) or len(packet) != 3
                or packet[1:] != [operation, event[2]]):
            raise ValueError("unexpected input origin, command or character")
        end = keys[i + 1][0] if i + 1 < len(keys) else len(row["events"])
        following = row["events"][idx + 1:end]
        limit = next((e[0] for e in following if e[1] == "frame"),
                     keys[i + 1][1][0] if i + 1 < len(keys) else event[0])
        if not isinstance(packet[0], (int, float)) or not event[0] <= packet[0] <= limit:
            raise ValueError("input packet outside its observation interval")
        if event[2] == "a":
            delays.append(packet[0] - event[0])
    return delays


def summarize(row):
    events = row["events"]
    keys = [(i, ev) for i, ev in enumerate(events) if ev[1] == "key"]
    dispatch = _verified_dispatch(row, keys)
    guest_inputs = row["guest"]["inputs"]
    expected = "r" + "a" * row["keys"] + row["modes"]
    if "".join(k[2] for _, k in keys) != expected:
        raise ValueError("unverified local key sequence")
    observed = "".join(k for k, _ in guest_inputs["keys"])
    if observed not in (expected, expected[1:]):
        raise ValueError("guest reports lost or duplicated input")
    first = next(x for x in events if x[1] == "frame")
    if first[2] != 0xa000 or first[3:5] != [1366, 768]:
        raise ValueError("incomplete first frame")
    phases = row["phases"]
    names = list(phases)
    wire = {}
    for begin, end in zip(names, names[1:]):
        start, finish = phases[begin], phases[end]
        wire[begin] = [finish[i] - start[i] for i in (0, 1)]
        if min(wire[begin]) < 0:
            raise ValueError("invalid wire counter")
    echoed = []
    lower = []
    motion = {}
    for pos, (idx, event) in enumerate(keys):
        key = event[2]
        if key == "r":
            continue
        end = keys[pos + 1][0] if pos + 1 < len(keys) else len(events)
        frames = [ev for ev in events[idx + 1:end] if ev[1] == "frame"]
        if key == "a":
            if len(frames) != 1 or frames[0][2] != 0xa000 + pos:
                raise ValueError("missing or duplicated echo")
            shown = frames[0]
            echoed.append(shown[0] - event[0])
            lower.append(max(0, (shown[5] or 0) - event[0]))
            if lower[-1] > echoed[-1]:
                raise ValueError("invalid observation bounds")
            continue
        mode = "sdvf".index(key) + 1
        start_code = 0xa000 | mode << 10
        target = row["rate"] * row["seconds"]
        numbers = [ev[2] - start_code for ev in frames]
        if not numbers or numbers != sorted(set(numbers)) or numbers[0] < 0 or numbers[-1] != target:
            raise ValueError("invalid motion sequence or missing final marker")
        within = [ev for ev in frames if ev[0] - event[0] <= row["seconds"] * 1000]
        lags = [ev[0] - event[0] - n * 1000 / row["rate"] for ev, n in zip(frames, numbers)]
        motion[key] = {
            "fps": round(len(within) / row["seconds"], 2),
            "source_paints": row["guest"]["paints"]["counts"][str(mode)],
            "unique": len(numbers), "lag_ms": dist(lags),
            "last_ms": round(lags[-1], 2), "down_bytes": wire[key][0],
            "native": sum(ev[3:5] == [1366, 768] for ev in frames),
        }
    return {
        "open_ms": round(first[0], 2), "open_bytes": wire["start"][0],
        "first_reset_received": observed == expected,
        "first_input_ms": round(echoed[0], 2),
        "typing_verified": len(echoed),
        **({"typing_dispatch_ms": dist(dispatch)} if dispatch else {}),
        "typing_ms": dist(echoed), "typing_lower_ms": dist(lower),
        "typing_down_bytes": wire["typing"][0],
        "motion": motion, "total_down_bytes": row["rx"], "total_up_bytes": row["tx"],
    }
