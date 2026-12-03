"""Reproducible Part XXXVIII measurements on synthetic context and typed facts."""

import argparse
import gc
import hashlib
import json
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import tala_godel
from chimera_tp.platform.frontier.tala_memory import FactMemory
from chimera_tp.platform.frontier.tala_rom import AnchorROM
from chimera_tp.platform.frontier.tala_spine import SessionSpine, canonical


def _count_tokens(text: str):
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text)), "cl100k_base"
    except ImportError:
        import re

        return len(re.findall(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]", text)), "regex_fallback_no_tiktoken"


def spine(path):
    rng = random.Random(117)
    original = "\n".join(f"def feature_{i}(value): return value + {rng.randrange(100000)}"
                         for i in range(400))
    rule = "Required original constraint: keep legacy frames readable."
    blocks = [dict(layer=0, key="rule", content=rule), dict(layer=2, key="source", content=original)]
    def as_text(rows):
        return "\n".join(canonical(x).decode() for x in rows)
    with AnchorROM(path) as rom:
        s = SessionSpine(rom, "acceptance")
        pins = s.freeze(blocks)
        prefix = list(s.messages())
        canonical_reorder = s.freeze(list(reversed(blocks))) == pins
        prior, prefix_edits, full_history = prefix, 0, [as_text(prefix)]
        for seq in range(1, 16):
            text = original + f"\n# iteration {seq}: preserve the original API"
            s.update("source", seq, text)
            now = list(s.messages())
            prefix_edits += now[:len(prior)] != prior
            prior = now
            full_history.append(as_text([dict(key="source", text=text)]))
        before, tok_name = _count_tokens("\n".join(full_history))
        after, _ = _count_tokens(as_text(prior))
        # Multi-region benchmark: edit BOTH line 5 and line 380 across 15 rounds (triggers TA2 multi-hunk)
        mr_lines = [f"def feature_{i}(value): return value + {rng.randrange(100000)}" for i in range(400)]
        mr_orig = "\n".join(mr_lines) + "\n"
        mr_full = [mr_orig]
        with AnchorROM(path.parent / "spine_multihunk") as mr_rom:
            mr_s = SessionSpine(mr_rom, "multihunk")
            mr_s.freeze([dict(layer=0, key="rule", content=rule), dict(layer=2, key="source", content=mr_orig)])
            mr_hunk_formats = 0
            for seq in range(1, 16):
                cur = list(mr_lines)
                cur[4] = f"def feature_4(value): return value + {seq}  # top edit"
                cur[379] = f"def feature_379(value): return value + {seq * 10}  # bottom edit"
                txt = "\n".join(cur) + "\n"
                mr_s.update("source", seq, txt)
                mr_full.append(txt)
            mr_msgs = list(mr_s.messages())
            mr_hunk_formats = sum(1 for m in mr_msgs if m.get("format") == "multi_hunk")
        mr_before, _ = _count_tokens("\n".join(mr_full))
        mr_after, _ = _count_tokens(as_text(mr_msgs))
        return dict(
            rounds=15,
            tokenizer=tok_name,
            baseline_tokens=before,
            stage_tokens=after,
            token_ratio=before / after,
            prefix_edits=prefix_edits,
            permuted_manifest_equal=canonical_reorder,
            retrieves_original_constraint=prior[0]["text"] == rule,
            full_history_retrieves_constraint=rule in full_history[0],
            multi_region_baseline_tokens=mr_before,
            multi_region_stage_tokens=mr_after,
            multi_region_token_ratio=mr_before / mr_after,
            multi_region_multi_hunk_stages=mr_hunk_formats,
        )


def content(index):
    return f"entity-{index:05}-".encode() + hashlib.shake_128(str(index).encode()).digest(40)


def rom_scale(path):
    import psutil

    process = psutil.Process()
    gc.collect()
    before = process.memory_info().rss
    with AnchorROM(path) as rom:
        for lo in range(0, 10000, 100):
            rom.pin_many("entities", ((str(i), content(i)) for i in range(lo, lo + 100)))
        # Twenty independent changes per round. Each of the 10,000 entities
        # receives one generation after its immutable original was recorded.
        for round_index in range(500):
            for i in range(20 * round_index, 20 * round_index + 20):
                rom.append("entities", str(i), 1, content(i) + b" stage")
    with AnchorROM(path) as rom:
        # A coprime stride visits every key exactly once in permuted order.
        rss_open = process.memory_info().rss
        ns, hits = [], 0
        for index in range(10000):
            i = index * 7919 % 10000
            start = time.perf_counter_ns()
            actual = rom.get(rom.anchor("entities", str(i)))
            ns.append(time.perf_counter_ns() - start)
            hits += actual == content(i)
        gc.collect()
        after = process.memory_info().rss
        ns.sort()
        return dict(entities=10000, rounds=500, updates_per_round=20, permutations_hits=hits,
                    p50_us=statistics.median(ns) / 1000, p95_us=ns[9499] / 1000,
                    p99_us=ns[9899] / 1000, max_us=max(ns) / 1000,
                    rss_before_bytes=before, rss_hot_bytes=after, rss_on_reopen_bytes=rss_open,
                    rss_delta_bytes=after-before, sqlite_cache_kib=-rom.db.execute(
                        "PRAGMA cache_size").fetchone()[0])


def memory(path):
    original = b"observed build A: ABI=17; vector width=256; retry=3"
    fields = {"abi": 17, "width": 256, "retry": 3}
    with AnchorROM(path) as rom:
        mem = FactMemory(rom, "acceptance")
        mem.record("snapshot", original, fields)
        found, false, changed = [], [], 0
        cases = {4, 8, 12, 16, 20}
        for epoch in range(1, 21):
            claims = dict(fields)
            if epoch in cases:
                k = list(fields)[epoch % 3]
                claims[k] = str(fields[k]) if epoch == 8 else fields[k] + 1
            result = mem.interpret("snapshot", "review", epoch, claims, f"synthetic summary {epoch}")
            if result["conflicts"]:
                (found if epoch in cases else false).append(epoch)
                if any(not x["obstruction"]["offset_pairing"] for x in result["conflicts"].values()):
                    raise ArithmeticError("missing sheaf witness")
            changed += mem.evidence("snapshot") != original
        # Real multi-vertex Sheaf cycle check (non-local H^1 contradiction invisible to pairwise !=)
        mem.record("rss_track", b"measured rss baseline=42MiB", {"rss_mib": 42})
        mem.record_transition("rss_track", branch="b1", epoch=1, metric="rss", src_state="v0", dst_state="v1", delta=5)
        mem.record_transition("rss_track", branch="b2", epoch=1, metric="rss", src_state="v1", dst_state="v2", delta=10)
        mem.record_transition("rss_track", branch="b3", epoch=1, metric="rss", src_state="v0", dst_state="v2", delta=2)
        cycle = mem.audit_cycles("rss_track", metric="rss")
        return dict(
            summaries=20,
            injected=sorted(cases),
            detected=found,
            false_positives=false,
            original_mutations=changed,
            sheaf_cycle_consistent=cycle["consistent"],
            sheaf_non_local_detected=cycle["non_local_cycle_detected"],
            sheaf_h1_dimension=cycle["h1_dimension"],
            sheaf_pairwise_conflicts=len(cycle["pairwise_conflicts"]),
            sheaf_minimum_cut=cycle["minimum_cut"],
        )


def rewrites():
    import tracemalloc

    results = []
    for rounds in (1, 4):
        tracemalloc.start()
        v = tala_godel.search(rounds=rounds, branches=4, trials=64)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        cpu = time.process_time_ns()
        wall = time.perf_counter_ns()
        repeats = 64
        for _ in range(repeats):
            tala_godel.search(rounds=rounds, branches=4, trials=64)
        used = (time.process_time_ns() - cpu) // repeats
        elapsed = (time.perf_counter_ns() - wall) // repeats
        results.append(dict(max_rounds=rounds, branch_limit=4, candidate_budget=64,
                            evaluated=v["candidates"], peak_traced_bytes=peak, mean_cpu_ns=used,
                            mean_wall_ns=elapsed, timing_repeats=repeats,
                            work_before=v["work_before"], work_after=v["work_after"],
                            rounds_executed=max(e["round"] for e in v["history"]),
                            grid_points=v["grid_points"], moves=v["moves"], worktrees=0))
    return results


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        return dict(spine=spine(root / "spine"), memory=memory(root / "memory"),
                    rom=rom_scale(root / "rom"), godel=rewrites())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--receipt", type=Path)
    args = p.parse_args()
    result = run()
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2, allow_nan=False)
    print(json.dumps(result, allow_nan=False))
