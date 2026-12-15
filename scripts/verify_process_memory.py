"""Cross-check Linux page-table readings and /proc high-water marks.

On Linux task_mem() in fs/proc/task_mmu.c emits max(current RSS, saved HWM).
The visible maximum can decrease after a transient equality. A reported value
strictly above the current RSS establishes a floor for every later reading.
Keep all samples and use their maximum, including any transient highs.
"""
from __future__ import annotations

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.verify_control_evidence import MIB
from scripts.verify_dotnet_report import require
from scripts.verify_scope_performance import distribution, script_hash


SAMPLER = "732ea03f0a9844dc7db181750c3ef89f0933497ac19ff921515c03b9a3aa4915"
MAP_FIELDS = {"shared_ring_swap", "other_mapping_swap"}
MEM_FIELDS = {
    "VmRSS", "VmHWM", "RssAnon", "RssFile", "RssShmem", "VmSwap",
    "Rss", "Pss", "Private_Clean", "Private_Dirty", "Swap", "SwapPss",
    "memory.current", "memory.peak", "memory.swap.current",
}
COUNTERS = {"pid", "i", "ticks", "at_ns", "elapsed_ns", "cpu_ns"}


def high_water(points, linux):
    """Verify ordered (RSS, HWM) pairs expressed in the same units."""
    previous = floor = highest = drops = 0
    for rss, hwm in points:
        require(0 < rss <= hwm and hwm >= floor, "resident high-water counter reset")
        drops += int(hwm < previous)
        previous = hwm
        highest = max(highest, hwm)
        if not linux or hwm > rss:
            floor = hwm
    require(highest > 0, "empty high-water series")
    return dict(maximum=highest, floor=floor, transient_drops=drops)


def check_point(row, i, previous, origin_ns, rollout):
    fields = MEM_FIELDS | COUNTERS
    mapped = (i == 520 or i % 30 == 0)
    if mapped:
        fields = fields | MAP_FIELDS
    require(row.keys() == fields | {"birth"} and
            all(type(row[k]) is int and row[k] >= 0 for k in fields), "rollup fields")
    require(row["i"] == i and row["pid"] == rollout["pid"] and row["birth"] == rollout["birth"]
            and row["ticks"] > 0 and row["cpu_ns"] > 0 and row["elapsed_ns"] > 0,
            "rollup identity")
    require(abs((row["at_ns"] - origin_ns) / 1e9 - i * 60) < 15, "rollup cadence")
    if previous is not None:
        require(row["ticks"] == previous["ticks"] and row["cpu_ns"] >= previous["cpu_ns"]
                and previous["at_ns"] + previous["elapsed_ns"] < row["at_ns"]
                and row["memory.peak"] >= previous["memory.peak"], "cgroup or clock reset")
    require(row["VmRSS"] == row["RssAnon"] + row["RssFile"] + row["RssShmem"]
            and 0 < row["VmRSS"] <= row["VmHWM"] < 80*MIB, "proc counter mismatch")
    require(0 < row["Private_Clean"] + row["Private_Dirty"] <= row["Pss"] <= row["Rss"] < 80*MIB
            and 0 < row["memory.current"] <= row["memory.peak"], "page-table counter mismatch")
    require(row["VmSwap"] == row["memory.swap.current"] == row["SwapPss"] == 0, "charged swap")
    if mapped:
        require(row["shared_ring_swap"] == row["Swap"] and row["other_mapping_swap"] == 0,
                "unaccounted mapping swap")


def check_rollup(data, rollout, final):
    """A second observer scans the same process at one minute intervals."""
    source = Path(__file__).with_name("measure_linux_rollup.py")
    require(data["sampler_sha256"] == SAMPLER == script_hash(source), "rollup source mismatch")
    rows = data["rows"]
    require(len(rows) == 521 and rollout["at"] < rows[0]["at_ns"]/1e9
            and rows[-1]["at_ns"]/1e9 <= final["at"], "rollup duration")
    previous = None
    for index, row in enumerate(rows):
        check_point(row, index, previous, rows[0]["at_ns"], rollout)
        previous = row
    water = high_water(((row["VmRSS"], row["VmHWM"]) for row in rows), True)
    mapped = [r for r in rows if "shared_ring_swap" in r]
    stats = {
        name: distribution([row[key]/MIB for row in rows]) for name, key in (
            ("rss", "Rss"), ("status", "VmRSS"), ("pss", "Pss"), ("cgroup", "memory.current"))
    }
    for name in ("rss", "status"):
        require(stats[name]["median"] < 60 and stats[name]["p95"] < 60, "page-table steady RSS")
    return dict(**stats, count=len(rows), scans=len(mapped), transients=water["transient_drops"],
                hwm=water["maximum"]/MIB, cgroup_peak=rows[-1]["memory.peak"]/MIB,
                status_error_kib=distribution([abs(r["VmRSS"]-r["Rss"])/1024 for r in rows]),
                unique=distribution([(r["Private_Clean"]+r["Private_Dirty"])/MIB for r in rows]),
                cpu_s=rows[-1]["cpu_ns"]/1e9, sample_ms=distribution([r["elapsed_ns"]/1e6 for r in rows]),
                at_or_above_60=sum(r["Rss"] >= 60*MIB for r in rows),
                shared_ring_kib=distribution([r["shared_ring_swap"]/1024 for r in mapped]),
                swap_kib=distribution([r["Swap"]/1024 for r in rows]))
