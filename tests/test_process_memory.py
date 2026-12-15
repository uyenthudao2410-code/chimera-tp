"""The kernel may report a transient max(RSS, saved HWM). Preserve both peaks."""
from __future__ import annotations

import pytest

from scripts import measure_linux_rollup as reader
from scripts import verify_process_memory as audit


def test_linux_transient_sets_maximum_without_lowering_saved_floor():
    # Equal values can mean the live RSS was above the kernel's saved HWM.
    samples = [(51, 54), (58, 58), (52, 55), (53, 55)]
    assert audit.high_water(samples, True) == dict(maximum=58, floor=55, transient_drops=1)
    with pytest.raises(ValueError, match="reset"):
        audit.high_water(samples, False)


@pytest.mark.parametrize("points", [
    [(51, 57), (58, 58), (52, 55)],
    [(50, 52), (54, 53)],
    [(0, 52)],
    [(50, 52), (51, 51)],
])
def test_saved_high_water_cannot_disappear(points):
    with pytest.raises(ValueError, match="reset"):
        audit.high_water(points, True)


def test_repeated_equalities_are_still_observations():
    assert audit.high_water([(59, 59), (54, 54)], True)["maximum"] == 59
    with pytest.raises(ValueError, match="empty high-water"):
        audit.high_water([], True)


def test_status_uses_kibibytes_and_discards_other_fields():
    source = "VmHWM:   32 kB\nName:  example\nVmRSS: 25 kB\n"
    assert reader._fields(source, ("VmRSS", "VmHWM")) == {"VmHWM": 32768, "VmRSS": 25600}


@pytest.mark.parametrize("text", [
    "Rss: 2 kB\nRss: 2 kB", "Rss: -2 kB", "Rss: 3.5 kB", "Rss: 6 MB", "Only: 4 kB",
])
def test_rejects_unproven_units(text):
    with pytest.raises(ValueError):
        reader._fields(text, ("Rss",))


def test_only_name_and_sharing_match_ring():
    source = """a-b rw-s 00000000 00:00 1 /dev/shm/chimera_nixl_ring.bin
Rss: 32 kB
Swap: 204 kB
b-c rw-p 00000000 00:00 2 /dev/shm/chimera_nixl_ring.bin
Swap: 12 kB
c-d rw-s 00000000 00:00 3 /tmp/unrelated file
Swap: 1 kB
e-f rw-p 00000000 00:00 0
Swap: 4 kB
"""
    assert reader._mappings(source) == {"shared_ring_swap": 204*1024, "other_mapping_swap": 17*1024}


def test_stat_parser_accepts_parentheses_and_space_in_name(tmp_path):
    fields = ["S", *(str(i) for i in range(4, 23))]
    (tmp_path / "stat").write_text("100 (a ) b) " + " ".join(fields))
    assert reader._start(tmp_path) == 22
