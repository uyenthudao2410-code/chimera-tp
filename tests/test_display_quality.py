"""The quality pass uses separate readbacks and discards no attempt silently."""
from __future__ import annotations

import hashlib
from io import BytesIO

import pytest

from benchmarks.display_quality import evaluate, marker, render_png
from benchmarks.display_scene import make_surfaces
from benchmarks.report_display_matrix import sampled_quality

Image = pytest.importorskip("PIL.Image")
pytest.importorskip("cairo")


def digest(png):
    with Image.open(BytesIO(png)) as im:
        return hashlib.sha256(im.convert("RGB").tobytes()).hexdigest()


def damaged(png, rect):
    with Image.open(BytesIO(png)) as im:
        im.paste((116, 116, 116), rect)
        out = BytesIO()
        im.save(out, "PNG")
        return out.getvalue()


@pytest.mark.parametrize("index", [1, 2, 3, 4])
def test_motion_source_and_complementary_marker(index):
    sources = make_surfaces(text=index <= 2)
    name = "sdvf"[index - 1]
    first = render_png(sources, index, 12)
    later = render_png(sources, index, 25)
    last = render_png(sources, index, 90)
    assert marker(first) == (index, 12)
    assert marker(last) == (index, 90)
    torn = damaged(first, (32, 48, 48, 64))
    assert marker(torn) is None
    records = [
        (416, first), (732, first), (936, damaged(later, (992, 531, 996, 535))),
        (1304, torn), (2114, last),
    ]
    page = None
    if sources[0] is not None:
        output = BytesIO()
        sources[0].write_to_png(output)
        page = output.getvalue()
    actual = digest(last)
    qa = evaluate(records, name, 90, actual, page_png=page)
    assert qa["distinct"] == 2 and qa["exact"] == 1
    assert qa["median_nonexact_psnr_db"] > 50
    assert [x["state"] for x in qa["samples"]] == ["moving", "repeat", "moving", "unreadable", "already_stopped"]
    row = dict(motion_quality=qa, final_quality={"source_sha256": actual}, rate=30, seconds=3, modes=name)
    assert len(sampled_quality(row, 5)) == 2
    qa["samples"][1]["state"] = "moving"
    with pytest.raises(ValueError, match="repeat"):
        sampled_quality(row, 5)
    with pytest.raises(ValueError, match="renderer"):
        evaluate(records, name, 90, "f" * 64, page_png=page)


def test_stale_pictures_and_downsampled_images_cannot_be_scored():
    sources = make_surfaces(text=False)
    previous = render_png(sources, 3, 9)
    last = render_png(sources, 4, 60)
    with pytest.raises(ValueError, match="no distinct"):
        evaluate([(20, previous), (400, last)], "f", 60, digest(last))
    out = BytesIO()
    Image.new("RGB", (1024, 640)).save(out, "PNG")
    with pytest.raises(ValueError, match="native"):
        marker(out.getvalue())
