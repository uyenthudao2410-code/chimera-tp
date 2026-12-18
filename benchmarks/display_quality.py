"""Moving-frame RGB measurements for isolated desktop trials.

Run only as a separate, instrumented trial. Reading back full frames can
change timing, so a sampled run never enters the latency/FPS comparison.
Images exist only in the test processes. No viewer or network is needed to
validate captured PNGs against the deterministic Cairo source.
"""
from __future__ import annotations

import hashlib
from io import BytesIO
from statistics import median

from .display_analysis import picture_quality
from .display_scene import HEIGHT, WIDTH, make_surfaces, reference


def marker(frame: bytes) -> tuple[int, int] | None:
    from PIL import Image

    with Image.open(BytesIO(frame)) as image:
        if image.format != "PNG" or image.size != (WIDTH, HEIGHT):
            raise ValueError("non-native motion sample")
        data = image.convert("RGB")
        code = 0
        for i in range(16):
            x = 40 + i * 16
            top = data.getpixel((x, 40))[1]
            bottom = data.getpixel((x, 56))[1]
            if top > 173 and bottom < 82:
                code |= 1 << i
            elif top >= 82 or bottom <= 173:
                return None
    index = (code >> 10) - (0xa000 >> 10)
    if not 0 <= index <= 4:
        return None
    return index, code & 1023


def render_png(surfaces, mode, sequence):
    data = BytesIO()
    reference(surfaces, mode, sequence).write_to_png(data)
    return data.getvalue()


def synthetic_page(page_png):
    """Load only a 1366x4096 test page emitted by the isolated workload."""
    import cairo
    from PIL import Image

    if not page_png or len(page_png) > 6 * 1024 * 1024:
        raise ValueError("invalid test page size")
    with Image.open(BytesIO(page_png)) as image:
        if image.format != "PNG" or image.size != (WIDTH, 4096):
            raise ValueError("invalid test page dimensions")
        image.verify()
    return cairo.ImageSurface.create_from_png(BytesIO(page_png))


def evaluate(samples, mode: str, target: int, final_sha: str, *, page_png: bytes | None = None):
    """Match each image to its actual sequence, including dropped or skipped paints."""
    import cairo

    if mode not in ("s", "d", "v", "f") or not 1 <= target <= 1023 or not 1 <= len(samples) <= 10:
        raise ValueError("invalid motion measurement")
    index = "sdvf".index(mode) + 1
    surfaces = make_surfaces(text=False)
    if index <= 2:
        surfaces = synthetic_page(page_png), surfaces[1]
    # Font substitution or a different Cairo backend must not masquerade as
    # a codec error. Both viewers and the reference use the same final image.
    last = render_png(surfaces, index, target)
    if picture_quality(last, last, full=True)["source_sha256"] != final_sha:
        raise ValueError("offline renderer differs from guest")
    rows = []
    seen = set()
    for elapsed_ms, png in samples:
        value = marker(png)
        row = {"sample_ms": round(elapsed_ms, 2), "state": "unreadable"}
        rows.append(row)
        if value is None:
            continue
        observed, seq = value
        row.update(mode=observed, sequence=seq)
        if observed != index:
            row["state"] = "previous_scene"
            continue
        if seq >= target:
            row["state"] = "already_stopped"
            continue
        expected = render_png(surfaces, index, seq)
        row["state"] = "repeat" if seq in seen else "moving"
        row["quality"] = picture_quality(png, expected, full=True)
        seen.add(seq)
    valid = [r["quality"] for r in rows if r["state"] == "moving"]
    if not valid:
        raise ValueError("no distinct active-motion frame matched")
    psnr = [v["psnr_db"] for v in valid if v["psnr_db"] is not None]
    return {
        "renderer": "cairo " + cairo.cairo_version_string(),
        "verified_final_source_sha256": final_sha,
        "page_sha256": hashlib.sha256(page_png).hexdigest() if page_png else None,
        "samples": rows, "distinct": len(valid),
        "exact": sum(q["exact_rgb"] for q in valid),
        "median_mae": round(median(q["mean_absolute_error"] for q in valid), 5),
        "median_nonexact_psnr_db": round(median(psnr), 2) if psnr else None,
        "worst_mae": max(q["mean_absolute_error"] for q in valid),
    }
