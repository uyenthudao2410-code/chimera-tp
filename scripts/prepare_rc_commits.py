"""Deterministic Stage-0 commit slicer and workspace hygiene auditor for CHIMERA-TP.

100% read-only: inspects ``git status --porcelain=v1 -uall``, partitions every
modified/untracked file into 5 disjoint, bisect-safe commit slices, separates
clutter and superseded interim receipts, scans all slice files for leaked
secrets, and emits either a JSON audit report (default / ``--dry-run``) or
copy-paste PowerShell Stage-0 commit commands (``--print-commands``).

This tool NEVER runs ``git add``, ``git commit``, ``git reset``, ``git push``,
or deletes/modifies repository files.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

SLICE_ORDER: tuple[str, ...] = (
    "omega-spine-platform",
    "genesis-v29",
    "frontier-xxxiv-xxxvi",
    "axiom-zero-rc2",
    "packaging-scripts-reports",
)

SLICE_COMMIT_MESSAGES: dict[str, str] = {
    "omega-spine-platform": "feat(omega-spine): harden core platform substrate, omega-spine runtime, and cortex plugins",
    "genesis-v29": "feat(genesis): add CHIMERA Genesis v29 peer substrate, probes, and resilience tests",
    "frontier-xxxiv-xxxvi": "feat(frontier): add Parts XXXII-XXXVI frontier and transcendence engines with proxy-immune tests",
    "axiom-zero-rc2": "feat(axiom-zero): harden Part XXXVII AXIOM-ZERO RC2, GPU reservation, and release rollout conductor",
    "packaging-scripts-reports": "chore(release): harden packaging, gitignore, Stage-0 commit slicer, and canonical RC receipts",
}

SLICE_DEFAULT_PYTEST_GATES: dict[str, tuple[str, ...]] = {
    "omega-spine-platform": (
        "tests/test_chimera.py",
        "tests/test_ncm_evolution.py",
        "tests/test_omega_spine_mcp_hooks.py",
    ),
    "genesis-v29": (
        "tests/test_genesis_anchor.py",
        "tests/test_genesis_evolution.py",
        "tests/test_genesis_protocol.py",
    ),
    "frontier-xxxiv-xxxvi": (
        "tests/test_frontier_evolution.py",
        "tests/test_transcendence_math.py",
        "tests/test_transcendence_systems.py",
    ),
    "axiom-zero-rc2": (
        "tests/test_axiom_control.py",
        "tests/test_axiom_hardening.py",
        "tests/test_axiom_storage.py",
        "tests/test_cuda_worker.py",
        "tests/test_release_rollout_hardening.py",
        "tests/test_frontier_rc2_polish.py",
    ),
    "packaging-scripts-reports": (
        "tests/test_v24_packaging_repro.py",
        "tests/test_prepare_rc_commits.py",
    ),
}

# Slice 3: Parts XXXII-XXXVI modules inside chimera_tp/platform/frontier/
FRONTIER_PARTS_32_TO_36_FILES: frozenset[str] = frozenset({
    "__init__.py",
    "engine.py",
    "ozaki_rns.py",
    "rns_vsa_wire.py",
    "coprime_kv_swarm.py",
    "egraph_optimizer.py",
    "tropical_calculus.py",
    "causal_koopman.py",
    "sketch_iblt_proof.py",
    "sheaf_cohomology.py",
    "wasserstein_fluid.py",
    "noether_invariant.py",
    "padic_cortex.py",
    "propagator_mind.py",
    "maxwell_demon.py",
    "crystal_exchange.py",
    "integer_rewrites.py",
    "godel_engine.py",
    "functor_os.py",
    "transcendence.py",
    "transcendence_bench.py",
    "hijack_engines.py",
    "hyperstructures.py",
})

# Slice 4: Part XXXVII (AXIOM-ZERO) modules inside chimera_tp/platform/frontier/
AXIOM_ZERO_FRONTIER_FILES: frozenset[str] = frozenset({
    "axiom_bench.py",
    "axiom_reactor.ptx",
    "axiom_silicon_bench.py",
    "axiom_zero.py",
    "cbf_governor.py",
    "concolic_prover.py",
    "conformal_shield.py",
    "lrc_diamond.py",
    "oram_channel.py",
    "oram_store.py",
    "path_oram.py",
    "ptx_reactor.py",
    "reactor_worker.py",
    "session_pi.py",
    "silicon_forge.py",
    "vdf_arithmetic.py",
    "vdf_chronos.py",
    "wx_arithmetic.py",
})

# Slice 4: AXIOM-ZERO hardening and rollout modules outside frontier/
AXIOM_ZERO_EXACT_PATHS: frozenset[str] = frozenset({
    "chimera_tp/platform/gpu_reservation.py",
    "chimera_tp/platform/nvcuda_ptx.py",
    "chimera_tp/platform/guarded_cas.py",
    "chimera_tp/platform/cuda_worker.py",
    "chimera_tp/platform/cuda_worker_client.py",
    "chimera_tp/omega_spine/release_conductor.py",
    "scripts/chimera_release_watcher.py",
    "tests/test_cuda_worker.py",
    "tests/test_release_rollout_hardening.py",
    "tests/test_frontier_rc2_polish.py",
    "tests/test_full_tier_activation.py",
})

# Slice 2: Genesis-specific exact paths & tests (including tests importing genesis.*)
GENESIS_EXACT_PATHS: frozenset[str] = frozenset({
    "chimera_genesis.py",
    "docs/GENESIS_V29.md",
    "scripts/build_genesis_winprobe.py",
    "scripts/verify_genesis.py",
    "scripts/verify_genesis_membership.py",
    "tests/test_dashboard_genesis_resilience_20261201.py",
    "tests/test_chimera_aegis_shield.py",
})

# Slice 5: Packaging, scripts, reports, and canonical RC receipts
PACKAGING_EXACT_PATHS: frozenset[str] = frozenset({
    ".gitignore",
    "pyproject.toml",
    "setup.py",
    "scripts/verify_clean_build.py",
    "scripts/verify_axiom_wheel.py",
    "scripts/compare_axiom_ntt_wheels.py",
    "scripts/build_axiom_numeric.py",
    "scripts/build_axiom_ptx.py",
    "scripts/check_transcendence_mutations.py",
    "scripts/prepare_rc_commits.py",
    "tests/test_v24_packaging_repro.py",
    "tests/test_prepare_rc_commits.py",
    "tasks/axiom_zero_autocad_reserved_20261203.json",
    "tasks/axiom_zero_physical_20261202.json",
})

# Keep the watchdog CLI, hook registration and docs with the Omega-Spine runtime.
OMEGA_SPINE_EXACT_PATHS: frozenset[str] = frozenset({
    "docs/MOONSHOT_VAULT.md",
    "docs/CACHE_WATCHDOG.md",
    "scripts/cache_watchdog.py",
    "scripts/install_omega_spine_clients.py",
})

# Slice 1: Omega-spine and core platform tests
OMEGA_SPINE_PLATFORM_TEST_PATTERNS: tuple[str, ...] = (
    "test_agy_*.py",
    "test_cache_guard_policy.py",
    "test_cache_watchdog.py",
    "test_chimera.py",
    "test_ncm_*.py",
    "test_omega_*.py",
    "test_phantom_*.py",
    "test_apex_symbiont*.py",
    "test_app_harness*.py",
    "test_chimera_phoenix*.py",
    "test_chrono_memory*.py",
    "test_codex_overdrive*.py",
    "test_crlf_noosphere*.py",
    "test_godmode*.py",
    "test_kernel_exorcist*.py",
    "test_kioxia_organ*.py",
    "test_mnemosyne*.py",
    "test_nvdriver*.py",
    "test_quota_cliff*.py",
    "test_scout_and_program_patch*.py",
    "test_sentinel_429*.py",
    "test_work_efficiently*.py",
    "test_agent_symbiont*.py",
    "test_peer_guard*.py",
    "test_mycelium*.py",
    "test_hyperion*.py",
    "test_noosphere*.py",
    "test_vram_yield*.py",
    "test_exile_*.py",
    "test_evidence_*.py",
    "test_exocortex_*.py",
    "test_hyper_synapse*.py",
    "test_guarded_build*.py",
    "test_legacy_layout*.py",
    "test_native_*.py",
    "test_prometheus_*.py",
    "test_singularity_*.py",
    "test_soak_*.py",
    "test_vault_*.py",
    "test_vsa_*.py",
    "test_v1*.py",
    "test_v2*.py",
)

CLUTTER_DIR_NAMES: frozenset[str] = frozenset({
    "errorreports",
    ".ruff_cache",
    ".pytest_cache",
    "__pycache__",
    "dist",
    "build",
    ".venv",
    "venv",
})

CLUTTER_SUFFIXES: tuple[str, ...] = (
    ".prev",
    ".bak",
    ".tmp",
    ".pyc",
    ".pyo",
    ".superseded_by_watcher",
    ".dll",
    ".so",
    ".pdb",
    ".lib",
    ".exp",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("stripe_live_key", re.compile(r"\b(?:sk_live|rk_live)_[0-9A-Za-z]{16,}\b")),
    ("private_key_pem", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\b")),
)

# Known synthetic fixtures allowed ONLY in coprime_kv_swarm.py, test files,
# and the canonical RC1 ops probe receipt that documents those 3 fixtures.
WHITELISTED_SYNTHETIC_PREFIXES: tuple[str, ...] = (
    "sk-1234567890",
    "sk-proj-1234567890",
)

WHITELISTED_SYNTHETIC_EXACT_FILES: frozenset[str] = frozenset({
    "chimera_tp/platform/frontier/coprime_kv_swarm.py",
    "tasks/axiom_zero_rc1_ops_probe_20261203.json",
})


def normalize_rel_path(raw_path: str) -> str:
    """Normalize a repository-relative path to POSIX format without leading ./."""
    cleaned = raw_path.strip().strip('"').replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def is_clutter_path(rel_path: str) -> bool:
    """Return True if *rel_path* is workspace clutter that must never be committed."""
    norm = normalize_rel_path(rel_path)
    parts = PurePosixPath(norm).parts
    if not parts:
        return False
    lower_parts = [p.lower() for p in parts]
    if any(p in CLUTTER_DIR_NAMES or p.endswith(".egg-info") for p in lower_parts[:-1]):
        return True
    if lower_parts[0] == "errorreports":
        return True
    name = lower_parts[-1]
    if ".bak-authority-" in name or ".bak." in name:
        return True
    if any(name.endswith(suffix) for suffix in CLUTTER_SUFFIXES):
        return True
    return False


def classify_path(rel_path: str) -> tuple[str, str]:
    """Classify a single repo-relative path into (kind, bucket).

    Returns one of:
      - ("clutter", "clutter")
      - ("excluded_interim_receipt", "excluded_interim_receipts")
      - ("slice", <one of SLICE_ORDER>)
      - ("unclassified", "unclassified")
    """
    norm = normalize_rel_path(rel_path)
    if not norm:
        return ("unclassified", "unclassified")

    # 0. Clutter always takes precedence so .bak/.prev/ErrorReports never leak into commits.
    if is_clutter_path(norm):
        return ("clutter", "clutter")

    posix = PurePosixPath(norm)
    parts = posix.parts
    name = posix.name

    # 1. tasks/* routing
    if parts[0] == "tasks":
        if norm == "tasks/lessons.md":
            return ("slice", "omega-spine-platform")
        if norm in PACKAGING_EXACT_PATHS:
            return ("slice", "packaging-scripts-reports")
        if len(parts) == 2 and name.endswith(".json") and (
            name.startswith("axiom_zero_rc3_")
            or name.startswith("axiom_zero_rc2_")
            or name.startswith("axiom_zero_rc1_")
        ):
            return ("slice", "packaging-scripts-reports")
        return ("excluded_interim_receipt", "excluded_interim_receipts")

    # 2. Slice 4: axiom-zero-rc2 (checked before broader platform/omega_spine/frontier prefixes)
    if norm in AXIOM_ZERO_EXACT_PATHS:
        return ("slice", "axiom-zero-rc2")
    if norm.startswith("native/axiom_numeric/"):
        return ("slice", "axiom-zero-rc2")
    if norm.startswith("chimera_tp/platform/frontier/"):
        sub = norm[len("chimera_tp/platform/frontier/"):]
        if sub in AXIOM_ZERO_FRONTIER_FILES or sub.startswith("axiom_") or sub.endswith(".ptx"):
            return ("slice", "axiom-zero-rc2")
        if sub in FRONTIER_PARTS_32_TO_36_FILES:
            return ("slice", "frontier-xxxiv-xxxvi")
        return ("unclassified", "unclassified")
    if parts[0] == "tests" and len(parts) == 2 and fnmatch.fnmatch(name, "test_axiom_*.py"):
        return ("slice", "axiom-zero-rc2")

    # 3. Slice 2: genesis-v29
    if norm in GENESIS_EXACT_PATHS:
        return ("slice", "genesis-v29")
    if norm.startswith("chimera_tp/platform/genesis/"):
        return ("slice", "genesis-v29")
    if parts[0] == "scripts" and len(parts) == 2 and "genesis" in name and name.endswith(".py"):
        return ("slice", "genesis-v29")
    if parts[0] == "tests" and len(parts) == 2 and fnmatch.fnmatch(name, "test_genesis_*.py"):
        return ("slice", "genesis-v29")

    # 4. Slice 3: frontier-xxxiv-xxxvi tests
    if parts[0] == "tests" and len(parts) == 2 and (
        name == "test_frontier_evolution.py" or fnmatch.fnmatch(name, "test_transcendence_*.py")
    ):
        return ("slice", "frontier-xxxiv-xxxvi")

    # 5. Slice 5: packaging-scripts-reports
    if norm in PACKAGING_EXACT_PATHS:
        return ("slice", "packaging-scripts-reports")
    if parts[0] == "scripts" and len(parts) == 2 and fnmatch.fnmatch(name, "bench_*.py"):
        return ("slice", "packaging-scripts-reports")
    if norm.startswith("docs/reports/CHIMERA_"):
        return ("slice", "packaging-scripts-reports")

    # 6. Slice 1: omega-spine-platform
    if norm in OMEGA_SPINE_EXACT_PATHS:
        return ("slice", "omega-spine-platform")
    if norm.startswith("plugins/"):
        return ("slice", "omega-spine-platform")
    if norm.startswith("chimera_tp/omega_spine/"):
        return ("slice", "omega-spine-platform")
    if norm.startswith("chimera_tp/platform/"):
        # genesis/, frontier/, and AXIOM-ZERO files were already routed above.
        return ("slice", "omega-spine-platform")
    if parts[0] == "chimera_tp" and len(parts) == 2 and name.endswith(".py"):
        return ("slice", "omega-spine-platform")
    if parts[0] == "tests" and len(parts) == 2 and any(
        fnmatch.fnmatch(name, pat) for pat in OMEGA_SPINE_PLATFORM_TEST_PATTERNS
    ):
        return ("slice", "omega-spine-platform")

    return ("unclassified", "unclassified")


def parse_git_status_porcelain(output: str) -> list[str]:
    """Parse ``git status --porcelain=v1 -uall`` output into normalized relative paths."""
    paths: list[str] = []
    for raw_line in output.splitlines():
        if len(raw_line) < 4:
            continue
        code = raw_line[:2]
        if code == "!!":
            continue
        body = raw_line[3:]
        if " -> " in body and (code[0] in ("R", "C") or code[1] in ("R", "C")):
            body = body.split(" -> ", 1)[1]
        norm = normalize_rel_path(body)
        if norm:
            paths.append(norm)
    return sorted(set(paths))


def read_git_status_paths(repo_root: Path) -> list[str]:
    """Execute read-only ``git status --porcelain=v1 -uall`` against *repo_root*."""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "-c", "core.quotepath=false", "status", "--porcelain=v1", "-uall"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return parse_git_status_porcelain(proc.stdout)


def _is_whitelisted_secret_match(rel_path: str, matched_token: str) -> bool:
    norm = normalize_rel_path(rel_path)
    allowed_location = (
        norm in WHITELISTED_SYNTHETIC_EXACT_FILES
        or norm.startswith("tests/")
    )
    if not allowed_location:
        return False
    return any(matched_token.startswith(prefix) for prefix in WHITELISTED_SYNTHETIC_PREFIXES)


def _redact_secret(token: str) -> str:
    if len(token) <= 12:
        return token[:4] + "..."
    return f"{token[:8]}...{token[-4:]}"


def scan_text_for_secrets(rel_path: str, text: str) -> list[dict[str, Any]]:
    """Scan *text* belonging to *rel_path* for leaked secrets, respecting synthetic fixture whitelist."""
    hits: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for kind, regex in SECRET_PATTERNS:
            for match in regex.finditer(line):
                token = match.group(0)
                if _is_whitelisted_secret_match(rel_path, token):
                    continue
                hits.append({
                    "file": normalize_rel_path(rel_path),
                    "line": line_no,
                    "kind": kind,
                    "redacted": _redact_secret(token),
                })
    return hits


def scan_files_for_secrets(repo_root: Path, rel_paths: Iterable[str]) -> list[dict[str, Any]]:
    """Scan existing text files in *rel_paths* under *repo_root* for leaked secrets."""
    hits: list[dict[str, Any]] = []
    for rel in sorted(set(normalize_rel_path(p) for p in rel_paths)):
        full = repo_root / rel
        if not full.is_file():
            continue
        try:
            raw = full.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192]:
            continue
        text = raw.decode("utf-8", errors="replace")
        hits.extend(scan_text_for_secrets(rel, text))
    return hits


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_git_commands(slices: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Build copy-paste PowerShell Stage-0 commit commands (never includes git push)."""
    commands: list[dict[str, Any]] = []
    for idx, slice_name in enumerate(SLICE_ORDER, 1):
        files = sorted(slices.get(slice_name, []))
        if not files:
            continue
        msg = SLICE_COMMIT_MESSAGES[slice_name]
        slice_tests = [f for f in files if f.startswith("tests/") and f.endswith(".py")]
        pytest_targets = slice_tests or list(SLICE_DEFAULT_PYTEST_GATES[slice_name])
        pytest_cmd = "python -m pytest -q -rs " + " ".join(_ps_quote(t) for t in pytest_targets)
        add_lines = [f"$slice{idx} = @("]
        for f in files:
            add_lines.append(f"    {_ps_quote(f)}")
        add_lines.append(")")
        add_lines.append(f"git add -- @slice{idx}")
        commit_cmd = f"git commit -m {_ps_quote(msg)}"
        commands.append({
            "index": idx,
            "slice": slice_name,
            "file_count": len(files),
            "files": files,
            "commit_message": msg,
            "add_command": "\n".join(add_lines),
            "pytest_gate": pytest_cmd,
            "commit_command": commit_cmd,
        })
    return commands


def format_powershell_script(report: dict[str, Any]) -> str:
    """Render a copy-paste PowerShell script for Stage-0 local commits (no git push)."""
    lines: list[str] = [
        "# CHIMERA-TP Stage-0 Deterministic Commit Plan (PowerShell)",
        "# Generated by scripts/prepare_rc_commits.py (read-only dry-run).",
        "# IMPORTANT: Review every slice before committing. This script NEVER runs git push.",
        "$ErrorActionPreference = 'Stop'",
        "",
    ]
    for entry in report.get("git_commands", []):
        idx = entry["index"]
        lines.append(f"# === Slice {idx}: {entry['slice']} ({entry['file_count']} files) ===")
        lines.append(entry["add_command"])
        lines.append(f"if ($LASTEXITCODE -ne 0) {{ throw 'Slice {idx} git add failed' }}")
        lines.append(entry["pytest_gate"])
        lines.append(f"if ($LASTEXITCODE -ne 0) {{ throw 'Slice {idx} pytest gate failed' }}")
        lines.append(entry["commit_command"])
        lines.append(f"if ($LASTEXITCODE -ne 0) {{ throw 'Slice {idx} git commit failed' }}")
        lines.append("")
    lines.append("# Inspect local commit stack before deciding whether to push manually:")
    lines.append("git status --short")
    lines.append("git log --stat -5")
    return "\n".join(lines) + "\n"


def classify_paths(paths: Iterable[str]) -> dict[str, Any]:
    """Partition *paths* into 5 disjoint slices, clutter, interim receipts, and unclassified."""
    slices: dict[str, list[str]] = {name: [] for name in SLICE_ORDER}
    clutter: list[str] = []
    excluded_interim_receipts: list[str] = []
    unclassified: list[str] = []

    for raw in sorted(set(normalize_rel_path(p) for p in paths if str(p).strip())):
        kind, bucket = classify_path(raw)
        if kind == "slice":
            slices[bucket].append(raw)
        elif kind == "clutter":
            clutter.append(raw)
        elif kind == "excluded_interim_receipt":
            excluded_interim_receipts.append(raw)
        else:
            unclassified.append(raw)

    # Verify strict disjointness across all 5 slices.
    seen: dict[str, str] = {}
    overlap: list[dict[str, Any]] = []
    for slice_name in SLICE_ORDER:
        for path in slices[slice_name]:
            if path in seen:
                overlap.append({"file": path, "slices": [seen[path], slice_name]})
            else:
                seen[path] = slice_name

    slice_counts = {name: len(slices[name]) for name in SLICE_ORDER}
    return {
        "slices": slices,
        "slice_counts": slice_counts,
        "unclassified": unclassified,
        "clutter": clutter,
        "excluded_interim_receipts": excluded_interim_receipts,
        "overlap": overlap,
    }


def analyze_repository(repo_root: Path, *, paths: Iterable[str] | None = None) -> dict[str, Any]:
    """Run full read-only Stage-0 commit slicing and secret-leak scan on *repo_root*."""
    root = repo_root.resolve()
    raw_paths = list(paths) if paths is not None else read_git_status_paths(root)
    classified = classify_paths(raw_paths)
    all_slice_files = [f for name in SLICE_ORDER for f in classified["slices"][name]]
    secret_hits = scan_files_for_secrets(root, all_slice_files)
    git_commands = build_git_commands(classified["slices"])
    ok = (
        not classified["unclassified"]
        and not secret_hits
        and not classified["overlap"]
    )
    return {
        "ok": ok,
        "repo": str(root),
        "slice_order": list(SLICE_ORDER),
        "slices": classified["slices"],
        "slice_counts": classified["slice_counts"],
        "unclassified": classified["unclassified"],
        "secret_hits": secret_hits,
        "clutter": classified["clutter"],
        "excluded_interim_receipts": classified["excluded_interim_receipts"],
        "overlap": classified["overlap"],
        "git_commands": git_commands,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Stage-0 deterministic commit slicer and workspace hygiene auditor.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Path to the CHIMERA-TP git repository (default: repo root).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Read-only JSON audit mode (default; never mutates git state).",
    )
    parser.add_argument(
        "--print-commands",
        action="store_true",
        help="Print copy-paste PowerShell git add/commit + pytest gate commands per slice (never git push).",
    )
    args = parser.parse_args(argv)
    report = analyze_repository(args.repo)
    if args.print_commands:
        if not report["ok"]:
            sys.stderr.write(json.dumps({
                "ok": False,
                "unclassified": report["unclassified"],
                "secret_hits": report["secret_hits"],
                "overlap": report["overlap"],
            }, indent=2) + "\n")
            return 1
        sys.stdout.write(format_powershell_script(report))
        return 0
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
