#!/usr/bin/env python3
"""Comprehensive verification, 500-call + 20% blind holdout replay, kill-switch,
Wild Idea audit, RSS audit, and paired A/A benchmark suite for CHIMERA Arm B on svhome.

Run:
    TMPDIR=$HOME/svhome-fast-ab/tmp python3 /home/svhome/svhome-fast-ab/chimera-stage/verify_fast_chimera.py
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

STAGE_ROOT = Path(__file__).resolve().parent
if str(STAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(STAGE_ROOT))

from chimera_tp import native as native_mod
from chimera_tp.omega_spine.aa_holdout_gate import (
    Verdict,
    benchmark_paired_aa,
    compute_quartiles,
    derive_edge_case_inputs,
    evaluate_paired_aa,
    split_holdout_corpus,
    verify_differential_replay,
)
from chimera_tp.omega_spine.csharp_xray import (
    _build_newline_offsets,
    _build_newline_offsets_python,
    _mask_csharp,
    _mask_csharp_python,
    _mask_js_ts,
    _mask_js_ts_python,
    outline_file,
)
from chimera_tp.omega_spine.darwin_evolver import ChimeraDarwinEvolver
from chimera_tp.omega_spine.hotspot_recorder import AutoHotspotRecorder, get_hotspot_recorder, scrub_pii
from chimera_tp.omega_spine.native_xray import (
    blake2s_batch,
    blake2s_batch_python,
    blake2s_bytes,
    blake2s_bytes_python,
    blake2s_file,
    blake2s_file_python,
    bloom_invalidate,
    bloom_stats,
    native_xray_status,
    newline_offsets_fast,
    newline_offsets_python,
    regex_search_dir,
    regex_search_dir_python,
    sha256_batch,
    sha256_file_fast,
    sha256_file_python,
)
from chimera_tp.omega_spine.precog_tournament import ShadowTournament
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer


def get_rss_mib() -> float:
    if os.name == "nt":
        try:
            import ctypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(pmc)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
            hproc = k32.GetCurrentProcess()
            if k32.K32GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 2)
        except Exception:
            pass
        return 0.0
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 2)
    except OSError:
        pass
    return 0.0


def test_1_aa_gate_and_holdout() -> dict[str, Any]:
    # Quartiles & verdicts
    fast = evaluate_paired_aa([100.0] * 15, [101.0, 99.0, 100.5] * 5, [40.0] * 15)
    assert fast.verdict == Verdict.FASTER and fast.cleared_noise_band, f"Expected FASTER: {fast}"

    slow = evaluate_paired_aa([100.0] * 15, [101.0, 99.0, 100.5] * 5, [145.0] * 15)
    assert slow.verdict == Verdict.SLOWER and not slow.cleared_noise_band, f"Expected SLOWER: {slow}"

    noisy = evaluate_paired_aa(
        [100.0] * 15,
        [110.0, 90.0, 108.0, 92.0, 105.0] * 3,
        [98.0, 103.0, 96.0, 101.0, 99.0] * 3,
    )
    assert noisy.verdict == Verdict.NOISE and not noisy.cleared_noise_band, f"Expected NOISE: {noisy}"

    # Higher-is-better (QE mode)
    qe_up = evaluate_paired_aa([10.0] * 15, [10.1, 9.9, 10.0] * 5, [15.0] * 15, higher_is_better=True)
    assert qe_up.verdict == Verdict.FASTER, f"Expected QE FASTER: {qe_up}"

    # 80/20 Blind Holdout split
    calls = [{"args": (i,)} for i in range(500)]
    split = split_holdout_corpus(calls, every_n=5)
    assert len(split.visible) == 400 and len(split.holdout) == 100
    assert set(split.visible_indices).isdisjoint(set(split.holdout_indices))
    pv = split.prompt_safe_view(max_examples=50)
    assert pv["holdout_count"] == 100 and pv["visible_count"] == 400
    holdout_set = {c["args"][0] for c in split.holdout}
    assert all(ex["args"][0] not in holdout_set for ex in pv["examples"])

    # Overfitting candidate must be caught on blind holdout
    def orig_f(x: Any) -> Any:
        if isinstance(x, float) and math.isnan(x):
            return float("nan")
        return x * 2 if isinstance(x, (int, float)) else len(x)

    def overfit_f(x: Any) -> Any:
        if isinstance(x, int) and (x + 1) % 5 == 0:
            return x * 2 + 1  # Subtle bug ONLY on every 5th call (blind holdout!)
        return orig_f(x)

    res_bad = verify_differential_replay(orig_f, overfit_f, calls, edge_cases=derive_edge_case_inputs("generic"))
    assert not res_bad.ok and res_bad.visible_match_rate == 1.0 and res_bad.holdout_match_rate == 0.0

    res_good = verify_differential_replay(orig_f, orig_f, calls, edge_cases=derive_edge_case_inputs("generic"))
    assert res_good.ok and res_good.holdout_match_rate == 1.0 and res_good.edge_match_rate == 1.0

    return {"ok": True, "holdout_overfit_caught": True, "edge_cases_tested": res_good.edge_total}


def test_2_darwin_aa_wiring(tmp_dir: Path) -> dict[str, Any]:
    state_file = tmp_dir / "darwin_test.json"
    dw = ChimeraDarwinEvolver(state_path=state_file)
    base_metrics = {"completed_turns": 20, "error_turns": 0, "cache_hit_ratio": 0.7, "delta_short_pct": 1.0, "avg_output_tokens": 500}
    c1 = dw.evolve_cycle(observed_metrics=base_metrics, push_policy=False)
    assert c1["verdict"] == "baseline_initialized" and c1["active_canary"] is not None
    champ_before = dict(c1["champion_genome"])

    # Noise MUST NOT promote!
    c2 = dw.evolve_cycle(
        observed_metrics=base_metrics,
        push_policy=False,
        aa_samples={"orig": [100.0] * 15, "orig_aa": [110.0, 90.0, 108.0] * 5, "cand": [97.0, 102.0, 99.0] * 5},
        require_aa_gate=True,
    )
    assert c2["verdict"] == "NOISE_REJECTED_HOLD", f"Noise promoted! {c2}"
    assert c2["champion_genome"] == champ_before

    # Slower MUST rollback and blacklist!
    c3 = dw.evolve_cycle(
        observed_metrics=base_metrics,
        push_policy=False,
        aa_samples={"orig": [100.0] * 15, "orig_aa": [101.0, 99.0, 100.0] * 5, "cand": [140.0] * 15},
        require_aa_gate=True,
    )
    assert c3["verdict"] == "AUTO_ROLLED_BACK", f"Slower not rolled back! {c3}"

    # Re-propose canary (after rollback cycle has no active canary)
    c4 = dw.evolve_cycle(observed_metrics=base_metrics, push_policy=False)
    assert c4["active_canary"] is not None

    # Faster clears A/A band -> MUST promote!
    better_metrics = {"completed_turns": 25, "error_turns": 0, "cache_hit_ratio": 0.85, "delta_short_pct": 0.8, "avg_output_tokens": 450}
    c5 = dw.evolve_cycle(
        observed_metrics=better_metrics,
        push_policy=False,
        aa_samples={"orig": [100.0] * 15, "orig_aa": [101.0, 99.0, 100.5] * 5, "cand": [55.0] * 15},
        require_aa_gate=True,
    )
    assert c5["verdict"] == "PROMOTED_NEW_CHAMPION" and c5["generation"] == 1
    assert c5["aa_gate"]["verdict"] == "faster" and c5["aa_gate"]["cleared_noise_band"] is True

    st = dw.status()
    assert st["aa_noise_rejections"] == 1 and st["aa_slower_rollbacks"] == 1 and st["promotions"] == 1
    return {"ok": True, "noise_rejected": 1, "slower_rollbacks": 1, "promotions": 1}


def test_3_precog_tournament_holdout(tmp_dir: Path) -> dict[str, Any]:
    repo = tmp_dir / "trn_repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "kernel.py").write_text(
        "def compute(n):\n    return sum(i * i for i in range(n))\n",
        encoding="utf-8",
    )

    def orig_compute(n: int) -> int:
        return sum(i * i for i in range(n))

    def load_cand(sandbox: Path):
        ns: dict[str, Any] = {}
        exec((sandbox / "kernel.py").read_text(encoding="utf-8"), ns)
        return ns["compute"]

    recorded = [{"args": (10 + i * 3,)} for i in range(100)]
    candidates = [
        {
            "name": "cand_overfit_cheater",
            "files": {
                "kernel.py": (
                    "def compute(n):\n"
                    "    # Cheats by breaking on every 5th recorded input (n = 10 + idx*3 where (idx+1)%5==0 -> (n-7)%15==0)\n"
                    "    if n >= 22 and (n - 22) % 15 == 0:\n"
                    "        return -1\n"
                    "    return (n - 1) * n * (2 * n - 1) // 6 if n > 0 else 0\n"
                )
            },
        },
        {
            "name": "cand_genuine_closed_form",
            "files": {
                "kernel.py": (
                    "def compute(n):\n"
                    "    return (n - 1) * n * (2 * n - 1) // 6 if n > 0 else 0\n"
                )
            },
        },
    ]

    trn = ShadowTournament()
    res = trn.run(
        repo,
        candidates,
        oracle_cmd=[sys.executable, "-c", "import kernel, json; ok = kernel.compute(10)==285; print(json.dumps({'pass': ok, 'score': 1.0 if ok else 0.0}))"],
        isolation="copy",
        holdout_spec={
            "recorded_calls": recorded,
            "every_n": 5,
            "original_fn": orig_compute,
            "candidate_factory": load_cand,
            "edge_cases": [{"label": "zero", "args": (0,)}, {"label": "one", "args": (1,)}, {"label": "large", "args": (5000,)}],
        },
        aa_gate_spec={
            "original_fn": orig_compute,
            "candidate_factory": load_cand,
            "inputs": [{"args": (800,)}],
            "rounds": 15,
            "warmup": 2,
            "inner_iters": 4,
            "require_faster": True,
        },
    )
    assert res["ok"] and res["winner"] is not None
    assert res["winner"]["name"] == "cand_genuine_closed_form"
    by_name = {r["name"]: r for r in res["rankings"]}
    assert by_name["cand_overfit_cheater"]["pass"] is False
    assert by_name["cand_overfit_cheater"]["disqualified_reason"] == "blind_holdout_or_edge_mismatch"
    assert by_name["cand_genuine_closed_form"]["holdout_report"]["holdout_match_rate"] == 1.0
    assert by_name["cand_genuine_closed_form"]["aa_report"]["verdict"] == "faster"

    promo = trn.promote_winner(res["tournament_id"])
    assert promo["ok"] and promo["winner"] == "cand_genuine_closed_form"
    return {
        "ok": True,
        "cheater_disqualified": True,
        "winner": res["winner"]["name"],
        "winner_holdout_rate": by_name["cand_genuine_closed_form"]["holdout_report"]["holdout_match_rate"],
        "winner_aa_verdict": by_name["cand_genuine_closed_form"]["aa_report"]["verdict"],
        "winner_aa_speedup": by_name["cand_genuine_closed_form"]["aa_report"]["speedup"],
    }


def _build_edge_fixture_repo(root: Path) -> Path:
    fx = root / "edge_repo"
    fx.mkdir(parents=True, exist_ok=True)
    (fx / ".git").mkdir(exist_ok=True)
    (fx / ".git" / "config.py").write_text("SECRET_SHOULD_SKIP = True\n", encoding="utf-8")
    (fx / "__pycache__").mkdir(exist_ok=True)
    (fx / "__pycache__" / "skip.py").write_text("SECRET_SHOULD_SKIP = True\n", encoding="utf-8")
    (fx / ".gitignore").write_text("ignored_dotfile_token\n", encoding="utf-8")
    (fx / "empty.py").write_bytes(b"")
    (fx / "crlf_mix.py").write_bytes(b"alpha_one\r\nbeta_two\rgamma_three\n  delta_four  \r\n")
    (fx / "unicode_vn.py").write_text(
        "// Tiếng Việt 🚀 日本語 café αβγ\n"
        "def tính_toán_chính_xác(giá_trị):\n"
        "    long_line = '" + ("Ω" * 260) + "'\n"
        "    kelvin = 'Kelvin_test'\n"
        "    return giá_trị\n",
        encoding="utf-8",
    )
    (fx / "invalid_utf8.txt").write_bytes(b"head_line\n\xff\xfehello_invalid_utf8\x80\x81tail\nend_line\n")
    (fx / "sub").mkdir(exist_ok=True)
    (fx / "sub" / "sample.cs").write_text(
        '''#pragma warning disable 0168
// Comment with Tiếng Việt 🚀 and { unbalanced }
namespace Demo.Core {
    /* Multi-line block
       comment with "quotes" and 🚀 */
    public class Engine {
        private string s1 = $"val={Get(1 ? 2 : 3):F2} \\"quoted\\"";
        private string s2 = @"verbatim ""quoted""
line2 { not_a_block }";
        private string s3 = """
            raw string { fake }
            """;
        public int Compute(int x) { return x + 1; }
    }
}
''',
        encoding="utf-8",
    )
    (fx / "sub" / "sample.ts").write_text(
        '''// JS/TS comment 🚀
export class Router {
    /* block
       comment */
    private tpl = `hello \\`world\\` Tiếng Việt 🚀
second line`;
    async handle(req: string) { return "str \\"with\\" {braces}"; }
}
''',
        encoding="utf-8",
    )
    (fx / "sub" / "large.py").write_text(
        "\n".join(f"def generated_fn_{i:04d}(x): return x + {i}  # token_{i % 53}" for i in range(2500)) + "\n",
        encoding="utf-8",
    )
    return fx


def test_4_500_call_differential_replays(tmp_dir: Path) -> dict[str, Any]:
    real_repo = STAGE_ROOT / "chimera_tp"
    fx_repo = _build_edge_fixture_repo(tmp_dir)
    rng = random.Random(20261205)

    # --- 4A. 500-call regex_search differential replay (400 visible + 100 blind holdout + edge cases) ---
    base_patterns = [
        ("ChimeraDarwinEvolver", False, "*", 50),
        ("compute_quota_efficiency", False, "*.py", 50),
        ("ShadowTournament", False, "*", 25),
        ("blake2s", True, "*", 40),
        ("def ", False, "*.py", 15),
        ("class ", False, "omega_spine/*", 30),
        ("nonexistent_symbol_xyz_9999", False, "*", 50),
        ("darwin|precog|tournament", False, "*.py", 35),
        ("IRON_CAGE|BLAKE2S", True, "*", 20),
        (r"\bIronCage\b", False, "*", 50),
        (r"\boutline_file\b", False, "*.py", 50),
        (r"^def _", False, "*.py", 25),
        (r"^class [A-Z]", False, "*.py", 25),
        (r"def\s+[a-z_]+_file\(", False, "*.py", 30),
        (r"hashlib\.(blake2s|sha256)", False, "*", 40),
        (r"CS\d{4}", False, "*", 30),
        (r"\b\d{5,}\b", False, "omega_spine/*.py", 20),
        (r"TODO|FIXME", True, "*", 30),
        ("singleflight", True, "*", 50),
        ("speculative_cache", False, "*", 50),
    ]
    search_calls: list[dict[str, Any]] = []
    for i in range(500):
        pat, ic, gl, mh = base_patterns[i % len(base_patterns)]
        # Vary max_hits, ignore_case, base subdir deterministically across 500 calls
        if i % 7 == 0:
            base = real_repo / "omega_spine"
        elif i % 11 == 0:
            base = real_repo / "platform"
        elif i % 13 == 0:
            base = real_repo / "omega_spine" / "darwin_evolver.py"
        else:
            base = real_repo
        mh_var = max(1, (mh + (i % 19)) % 60 + 1)
        search_calls.append({
            "args": (real_repo, base, pat),
            "kwargs": {"ignore_case": ic if i % 3 != 0 else (not ic), "glob_pat": gl, "max_hits": mh_var},
        })

    search_edges = [
        {"label": "empty_file_and_crlf", "args": (fx_repo, fx_repo, "delta_four"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "cr_universal_nl", "args": (fx_repo, fx_repo, "gamma_three"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "unicode_vietnamese", "args": (fx_repo, fx_repo, "Tiếng Việt 🚀"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "unicode_kelvin_icase", "args": (fx_repo, fx_repo, "kelvin"), "kwargs": {"ignore_case": True, "glob_pat": "*", "max_hits": 50}},
        {"label": "invalid_utf8_bytes", "args": (fx_repo, fx_repo, "hello_invalid_utf8"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "long_unicode_trunc_220", "args": (fx_repo, fx_repo, "long_line"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "skip_dirs_not_scanned", "args": (fx_repo, fx_repo, "SECRET_SHOULD_SKIP"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "dotfile_star_glob", "args": (fx_repo, fx_repo, "ignored_dotfile_token"), "kwargs": {"ignore_case": False, "glob_pat": "*", "max_hits": 50}},
        {"label": "dotfile_explicit_glob", "args": (fx_repo, fx_repo, "ignored_dotfile_token"), "kwargs": {"ignore_case": False, "glob_pat": ".*ignore", "max_hits": 50}},
        {"label": "large_file_search", "args": (fx_repo, fx_repo, "generated_fn_2499"), "kwargs": {"ignore_case": False, "glob_pat": "*.py", "max_hits": 50}},
        {"label": "regex_meta_parens", "args": (fx_repo, fx_repo, r"Compute\(int x\)"), "kwargs": {"ignore_case": False, "glob_pat": "*.cs", "max_hits": 50}},
    ]

    bloom_invalidate(None)
    res_search = verify_differential_replay(
        regex_search_dir_python,
        regex_search_dir,
        search_calls,
        every_n=5,
        edge_cases=search_edges,
    )
    assert res_search.ok, f"regex_search differential replay FAILED: {res_search.to_dict()}"

    # Verify Trigram Bloom invalidation on write (0 stale misses!)
    probe_f = fx_repo / "bloom_probe.py"
    probe_f.write_text("initial_content_only = 1\n", encoding="utf-8")
    r_before = regex_search_dir(fx_repo, fx_repo, "CHIMERA_BLOOM_FRESH_991", max_hits=10)
    assert r_before["hit_count"] == 0
    probe_f.write_text("initial_content_only = 1\nCHIMERA_BLOOM_FRESH_991 = True\n", encoding="utf-8")
    bloom_invalidate(probe_f)
    r_after = regex_search_dir(fx_repo, fx_repo, "CHIMERA_BLOOM_FRESH_991", max_hits=10)
    assert r_after["hit_count"] == 1 and r_after["hits"][0]["line"] == 2

    # --- 4B. 500-call BLAKE2s bytes + batch differential replay ---
    b2_calls: list[dict[str, Any]] = []
    for i in range(500):
        ln = [0, 1, 2, 31, 63, 64, 65, 127, 128, 129, 255, 512, 4096, 16384][i % 14]
        ds = (i % 32) + 1
        data = bytes((j * 37 + i) & 0xFF for j in range(ln))
        b2_calls.append({"args": (data,), "kwargs": {"digest_size": ds}})

    b2_edges = [
        {"label": e["label"], "args": e["args"], "kwargs": {"digest_size": 16}}
        for e in derive_edge_case_inputs("bytes")
    ]
    res_b2 = verify_differential_replay(
        blake2s_bytes_python,
        blake2s_bytes,
        b2_calls,
        every_n=5,
        edge_cases=b2_edges,
    )
    assert res_b2.ok, f"blake2s_bytes differential replay FAILED: {res_b2.to_dict()}"

    # Batch file hashing parity across real CHIMERA files + missing file
    real_py_files = sorted((real_repo / "omega_spine").glob("*.py"))[:32] + [real_repo / "does_not_exist_999.py"]
    assert blake2s_batch(real_py_files, 16) == blake2s_batch_python(real_py_files, 16)
    assert [sha256_file_fast(p) for p in real_py_files] == [sha256_file_python(p) for p in real_py_files]
    b_sha = sha256_batch(real_py_files)
    for p, (d, sz) in zip(real_py_files, b_sha):
        if p.is_file():
            assert d == sha256_file_python(p) and sz == p.stat().st_size
        else:
            assert d == "" and sz == -1

    # --- 4C. 500-call Outline Masking + Newline Offsets differential replay ---
    cs_base = (fx_repo / "sub" / "sample.cs").read_text(encoding="utf-8")
    ts_base = (fx_repo / "sub" / "sample.ts").read_text(encoding="utf-8")
    mask_calls: list[dict[str, Any]] = []
    for i in range(500):
        if i % 2 == 0:
            snippet = cs_base + f"\n// iter {i} 🚀\nvar s_{i} = $\"a={{x ? 1 : 2:F2}}\";\n#if DEBUG_{i}\nint k_{i} = '#';\n#endif\n"
            mask_calls.append({"args": ("cs", snippet)})
        else:
            snippet = ts_base + f"\n// iter {i} Tiếng Việt\nconst f_{i} = `a\\`b\\nc {i}`;\nconst g_{i} = 'x\\'y';\n"
            mask_calls.append({"args": ("js", snippet)})

    def py_outline_bundle(kind: str, text: str) -> tuple[str, list[int]]:
        m = _mask_csharp_python(text) if kind == "cs" else _mask_js_ts_python(text)
        return m, _build_newline_offsets_python(text)

    def rs_outline_bundle(kind: str, text: str) -> tuple[str, list[int]]:
        m = _mask_csharp(text) if kind == "cs" else _mask_js_ts(text)
        return m, _build_newline_offsets(text)

    mask_edges = [
        {"label": f"cs_{e['label']}", "args": ("cs", e["args"][0])} for e in derive_edge_case_inputs("text")
    ] + [
        {"label": f"js_{e['label']}", "args": ("js", e["args"][0])} for e in derive_edge_case_inputs("text")
    ]
    res_outline = verify_differential_replay(
        py_outline_bundle,
        rs_outline_bundle,
        mask_calls,
        every_n=5,
        edge_cases=mask_edges,
    )
    assert res_outline.ok, f"outline mask differential replay FAILED: {res_outline.to_dict()}"

    return {
        "ok": True,
        "regex_search": res_search.to_dict(),
        "blake2s": res_b2.to_dict(),
        "outline_mask_nl": res_outline.to_dict(),
        "bloom_invalidation_verified": True,
    }


def test_5_kill_switch(tmp_dir: Path) -> dict[str, Any]:
    real_repo = STAGE_ROOT / "chimera_tp"
    os.environ["CHIMERA_NATIVE_XRAY_DISABLE"] = "0"
    st_on = native_xray_status()
    assert st_on["enabled"] is True and st_on["native_loaded"] is True

    nat_search = regex_search_dir(real_repo, real_repo, "ChimeraDarwinEvolver", max_hits=20)
    nat_b2 = blake2s_bytes(b"kill-switch-verify-payload", 16)
    nat_ol = outline_file(real_repo / "omega_spine" / "darwin_evolver.py")

    # Dynamic in-process kill-switch
    os.environ["CHIMERA_NATIVE_XRAY_DISABLE"] = "1"
    try:
        st_off = native_xray_status()
        assert st_off["enabled"] is False and st_off["disabled_by_env"] is True
        py_search = regex_search_dir(real_repo, real_repo, "ChimeraDarwinEvolver", max_hits=20)
        py_b2 = blake2s_bytes(b"kill-switch-verify-payload", 16)
        py_ol = outline_file(real_repo / "omega_spine" / "darwin_evolver.py")
        assert nat_search == py_search
        assert nat_b2 == py_b2
        assert nat_ol["symbols"] == py_ol["symbols"] and nat_ol["lines"] == py_ol["lines"]
    finally:
        os.environ["CHIMERA_NATIVE_XRAY_DISABLE"] = "0"

    assert native_xray_status()["enabled"] is True

    # Fresh subprocess with CHIMERA_NATIVE_XRAY_DISABLE=1
    env = dict(os.environ, CHIMERA_NATIVE_XRAY_DISABLE="1")
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                f"import sys, json; sys.path.insert(0, {str(STAGE_ROOT)!r}); "
                "from chimera_tp.omega_spine.native_xray import native_xray_status, blake2s_bytes; "
                "st = native_xray_status(); "
                "assert not st['enabled'] and st['disabled_by_env']; "
                "print(json.dumps({'ok': True, 'hex': blake2s_bytes(b'abc', 16).hex()}))"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    sub_out = json.loads(proc.stdout.strip())
    assert sub_out["ok"] and sub_out["hex"] == hashlib.blake2s(b"abc", digest_size=16).hexdigest()
    return {"ok": True, "in_process_toggle": True, "subprocess_kill_switch": True}


def test_6_paired_aa_benchmarks(tmp_dir: Path) -> dict[str, Any]:
    real_repo = STAGE_ROOT / "chimera_tp"
    os.environ["CHIMERA_NATIVE_XRAY_DISABLE"] = "0"

    # Benchmark 1: Warm regex_search (with Wild Idea Trigram Bloom Index) over entire 279-file CHIMERA repo
    search_inputs = [
        {"args": (real_repo, real_repo, "ChimeraDarwinEvolver"), "kwargs": {"max_hits": 50}},
        {"args": (real_repo, real_repo, "compute_quota_efficiency"), "kwargs": {"max_hits": 50}},
        {"args": (real_repo, real_repo, "ShadowTournament"), "kwargs": {"max_hits": 50}},
        {"args": (real_repo, real_repo, r"\bIronCage\b"), "kwargs": {"max_hits": 50}},
        {"args": (real_repo, real_repo, r"def\s+verify_differential_replay"), "kwargs": {"max_hits": 50}},
    ]
    aa_search_warm = benchmark_paired_aa(
        regex_search_dir_python,
        lambda *a, **kw: regex_search_dir(*a, use_bloom=True, **kw),
        search_inputs,
        rounds=15,
        warmup=2,
        inner_iters=1,
    )

    # Benchmark 2: Cold regex_search (Bloom disabled -> pure Rust parallel scanning vs Python!)
    aa_search_cold = benchmark_paired_aa(
        regex_search_dir_python,
        lambda *a, **kw: regex_search_dir(*a, use_bloom=False, **kw),
        search_inputs[:3],
        rounds=15,
        warmup=1,
        inner_iters=1,
    )

    # Benchmark 3: Outline masking + newline offsets on 180 KB realistic C# + JS/TS files
    fx_repo = tmp_dir / "edge_repo"
    cs_big = (fx_repo / "sub" / "sample.cs").read_text(encoding="utf-8") * 260
    ts_big = (fx_repo / "sub" / "sample.ts").read_text(encoding="utf-8") * 400
    aa_outline = benchmark_paired_aa(
        lambda cs, ts: (_mask_csharp_python(cs), _mask_js_ts_python(ts), _build_newline_offsets_python(cs)),
        lambda cs, ts: (_mask_csharp(cs), _mask_js_ts(ts), _build_newline_offsets(cs)),
        [{"args": (cs_big, ts_big)}],
        rounds=15,
        warmup=2,
        inner_iters=1,
    )

    # Benchmark 4: Parallel BLAKE2s batch hashing across 64 real CHIMERA files
    all_py = sorted(real_repo.rglob("*.py"))[:64]
    aa_blake2s = benchmark_paired_aa(
        lambda ps: blake2s_batch_python(ps, 16),
        lambda ps: blake2s_batch(ps, 16),
        [{"args": (all_py,)}],
        rounds=15,
        warmup=2,
        inner_iters=2,
    )

    for label, res in [
        ("regex_search_warm_bloom", aa_search_warm),
        ("regex_search_cold_parallel", aa_search_cold),
        ("outline_mask_and_newlines", aa_outline),
        ("blake2s_batch_64files", aa_blake2s),
    ]:
        assert res.verdict == Verdict.FASTER, f"{label} did not clear A/A noise band: {res.to_dict()}"

    return {
        "ok": True,
        "regex_search_warm_bloom": aa_search_warm.to_dict(),
        "regex_search_cold_parallel": aa_search_cold.to_dict(),
        "outline_mask_and_newlines": aa_outline.to_dict(),
        "blake2s_batch_64files": aa_blake2s.to_dict(),
    }


def test_7_wild_idea_mcp_and_rss() -> dict[str, Any]:
    # Wild Idea A: Trigram Bloom stats (<1 MiB RAM, skips > 0)
    bstats = bloom_stats()
    assert bstats["entries"] > 0 and bstats["skips"] > 0 and bstats["approx_bytes"] < 1_048_576, f"Bad bloom stats: {bstats}"

    # Wild Idea B: Auto-Hotspot Call-Recorder PII scrubbing + >=2% flagging + 80/20 export
    rec = AutoHotspotRecorder(threshold_pct=2.0)
    for i in range(50):
        rec.record(
            "hot_pure_fn",
            1_000_000,
            sample={
                "api_key": "sk-supersecret1234567890abcdef",
                "header": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig1234567890",
                "email": "user@example.com",
                "google": "AIzaSyD1234567890abcdefghijk",
                "idx": i,
            },
            pure=True,
            native_used=False,
        )
    rec.record("tiny_fn", 10_000, sample={"x": 1}, pure=True, native_used=True)
    rep = rec.report()
    assert rep["hotspot_count"] == 1 and rep["hotspots"][0]["fn"] == "hot_pure_fn"
    assert rep["hotspots"][0]["optimize_candidate"] is True
    assert rep["approx_ram_bytes"] < 524_288

    hsplit = rec.export_holdout_split("hot_pure_fn", every_n=5)
    assert len(hsplit.visible) == 40 and len(hsplit.holdout) == 10
    dumped = json.dumps(list(hsplit.visible) + list(hsplit.holdout))
    for secret in ("sk-supersecret", "eyJhbGciOiJIUzI1NiJ9", "user@example.com", "AIzaSyD12345"):
        assert secret not in dumped, f"PII leak detected: {secret}"

    # End-to-end StreamableMcpServer smoke test (6 tools invariant + xray_batch + hotspot_report + commit_verify)
    mcp = StreamableMcpServer()
    real_repo = STAGE_ROOT / "chimera_tp"
    xb = mcp._tool_xray_batch({
        "repo": str(real_repo),
        "ops": [
            {"op": "regex_search", "pattern": "ChimeraDarwinEvolver", "max_hits": 10},
            {"op": "outline", "path": "omega_spine/darwin_evolver.py"},
            {"op": "file_hash", "paths": ["omega_spine/darwin_evolver.py", "omega_spine/aa_holdout_gate.py"]},
        ],
    })
    assert xb["ok"] and len(xb["results"]) == 3
    hrep = mcp._tool_hive_cortex({"action": "hotspot_report"})
    assert hrep["ok"] and hrep["native_xray"]["enabled"] is True

    # POSIX Wormhole shm_open roundtrip smoke test (verifying zero regression in _chimera_core.so!)
    wh_name = f"chimera_test_{os.getpid()}"
    with native_mod.WormholeChannel.create(wh_name, capacity_bytes=16384) as w_tx:
        with native_mod.WormholeChannel.open(wh_name, wait_timeout_s=2.0) as w_rx:
            payload = b"CHIMERA-POSIX-WORMHOLE-OK-" * 64
            w_tx.write_all(payload)
            w_tx.mark_eof()
            got = w_rx.read_all()
            assert got == payload

    rss_mib = get_rss_mib()
    assert rss_mib < 80.0, f"RSS {rss_mib} MiB exceeded 80 MiB Zero-Weight budget!"

    return {
        "ok": True,
        "bloom_stats": bstats,
        "hotspot_recorder_pii_clean": True,
        "hotspot_ram_bytes": rep["approx_ram_bytes"],
        "mcp_smoke_ok": True,
        "posix_wormhole_ok": True,
        "rss_mib": rss_mib,
    }


def main() -> int:
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp:
        tmp_base = Path(env_tmp)
    elif os.name == "nt":
        tmp_base = Path(tempfile.gettempdir()) / "chimera_fast_verify"
    else:
        tmp_base = Path.home() / "svhome-fast-ab" / "tmp"
    tmp_base.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="chimera_verify_", dir=str(tmp_base)))
    try:
        report: dict[str, Any] = {
            "stage_root": str(STAGE_ROOT),
            "native_xray_status": native_xray_status(),
            "tests": {},
        }
        report["tests"]["1_aa_gate_and_holdout"] = test_1_aa_gate_and_holdout()
        report["tests"]["2_darwin_aa_wiring"] = test_2_darwin_aa_wiring(tmp_dir)
        report["tests"]["3_precog_tournament_holdout"] = test_3_precog_tournament_holdout(tmp_dir)
        report["tests"]["4_500_call_differential_replays"] = test_4_500_call_differential_replays(tmp_dir)
        report["tests"]["5_kill_switch"] = test_5_kill_switch(tmp_dir)
        report["tests"]["6_paired_aa_benchmarks"] = test_6_paired_aa_benchmarks(tmp_dir)
        report["tests"]["7_wild_idea_mcp_and_rss"] = test_7_wild_idea_mcp_and_rss()
        report["all_passed"] = True
        out_path = STAGE_ROOT / "verify_fast_chimera_report.json"
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
