"""Unit and end-to-end CLI tests for scripts/prepare_rc_commits.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import prepare_rc_commits as slicer


def test_slice_classification_disjoint_and_covers_all_five_slices() -> None:
    samples = {
        "omega-spine-platform": [
            "chimera_tp/cli.py",
            "chimera_tp/omega_spine/streamable_mcp.py",
            "chimera_tp/platform/substrate.py",
            "plugins/chimera-cortex/mcp_instructions.md",
            "docs/MOONSHOT_VAULT.md",
            "docs/CACHE_WATCHDOG.md",
            "scripts/cache_watchdog.py",
            "scripts/install_omega_spine_clients.py",
            "tests/test_cache_guard_policy.py",
            "tests/test_cache_watchdog.py",
            "tasks/lessons.md",
            "tests/test_agy_hub_phantom_phoenix.py",
            "tests/test_omega_spine_mcp_hooks.py",
        ],
        "genesis-v29": [
            "chimera_genesis.py",
            "chimera_tp/platform/genesis/kernel.py",
            "docs/GENESIS_V29.md",
            "scripts/verify_genesis.py",
            "tests/test_genesis_protocol.py",
            "tests/test_dashboard_genesis_resilience_20261201.py",
            "tests/test_chimera_aegis_shield.py",
        ],
        "frontier-xxxiv-xxxvi": [
            "chimera_tp/platform/frontier/__init__.py",
            "chimera_tp/platform/frontier/engine.py",
            "chimera_tp/platform/frontier/coprime_kv_swarm.py",
            "chimera_tp/platform/frontier/hijack_engines.py",
            "chimera_tp/platform/frontier/hyperstructures.py",
            "tests/test_frontier_evolution.py",
            "tests/test_transcendence_systems.py",
        ],
        "axiom-zero-rc2": [
            "chimera_tp/platform/frontier/axiom_zero.py",
            "chimera_tp/platform/frontier/axiom_reactor.ptx",
            "chimera_tp/platform/frontier/vdf_chronos.py",
            "chimera_tp/platform/frontier/lrc_diamond.py",
            "chimera_tp/platform/gpu_reservation.py",
            "chimera_tp/platform/nvcuda_ptx.py",
            "chimera_tp/platform/guarded_cas.py",
            "chimera_tp/platform/cuda_worker.py",
            "chimera_tp/omega_spine/release_conductor.py",
            "native/axiom_numeric/kernels.c",
            "scripts/chimera_release_watcher.py",
            "tests/test_axiom_hardening.py",
            "tests/test_cuda_worker.py",
            "tests/test_release_rollout_hardening.py",
            "tests/test_frontier_rc2_polish.py",
        ],
        "packaging-scripts-reports": [
            ".gitignore",
            "pyproject.toml",
            "setup.py",
            "scripts/verify_clean_build.py",
            "scripts/bench_axiom_zero.py",
            "scripts/check_transcendence_mutations.py",
            "scripts/prepare_rc_commits.py",
            "tests/test_v24_packaging_repro.py",
            "tests/test_prepare_rc_commits.py",
            "docs/reports/CHIMERA_AXIOM_ZERO_RC1_PROMOTION_2026-12-03.md",
            "docs/reports/CHIMERA_AXIOM_ZERO_RC2_PROMOTION_2026-12-03.md",
            "tasks/axiom_zero_rc1_delivery_20261203.json",
            "tasks/axiom_zero_rc2_delivery_20261203.json",
            "tasks/axiom_zero_autocad_reserved_20261203.json",
            "tasks/axiom_zero_physical_20261202.json",
        ],
    }

    flat = [p for group in samples.values() for p in group]
    result = slicer.classify_paths(flat)

    assert result["unclassified"] == []
    assert result["clutter"] == []
    assert result["excluded_interim_receipts"] == []
    assert result["overlap"] == []
    assert list(result["slices"].keys()) == list(slicer.SLICE_ORDER)

    seen: set[str] = set()
    for slice_name, expected in samples.items():
        actual = result["slices"][slice_name]
        assert actual == sorted(expected)
        assert result["slice_counts"][slice_name] == len(expected)
        assert not (seen & set(actual))
        seen.update(actual)
    assert len(seen) == len(flat)


def test_clutter_and_superseded_interim_receipts_are_excluded() -> None:
    paths = [
        "chimera_tp/cli.py.bak",
        "chimera_tp/platform/substrate.py.bak-authority-20261203",
        "chimera_tp/_chimera_core.dll.prev",
        "tasks/old_dump.prev",
        "ErrorReports/crash_20261203.dmp",
        "ErrorReports/nested/trace.log",
        ".ruff_cache/0.8.0/cache.json",
        "tasks/axiom_zero_acceptance_windows_20261203.json",
        "tasks/axiom_zero_before_20261202.json",
        "tasks/axiom_zero_rc1_regression_20261203.xml",
        "tasks/axiom_zero_rc2_regression_20261203.xml",
        "tasks/frontier_before_after_receipt_20261202.json",
        "tasks/axiom_zero_rc2_windows_20261203.json",
        "tasks/lessons.md",
    ]
    result = slicer.classify_paths(paths)

    assert result["unclassified"] == []
    assert result["overlap"] == []
    assert result["clutter"] == sorted([
        "chimera_tp/cli.py.bak",
        "chimera_tp/platform/substrate.py.bak-authority-20261203",
        "chimera_tp/_chimera_core.dll.prev",
        "tasks/old_dump.prev",
        "ErrorReports/crash_20261203.dmp",
        "ErrorReports/nested/trace.log",
        ".ruff_cache/0.8.0/cache.json",
    ])
    assert result["excluded_interim_receipts"] == sorted([
        "tasks/axiom_zero_acceptance_windows_20261203.json",
        "tasks/axiom_zero_before_20261202.json",
        "tasks/axiom_zero_rc1_regression_20261203.xml",
        "tasks/axiom_zero_rc2_regression_20261203.xml",
        "tasks/frontier_before_after_receipt_20261202.json",
    ])
    assert result["slices"]["packaging-scripts-reports"] == ["tasks/axiom_zero_rc2_windows_20261203.json"]
    assert result["slices"]["omega-spine-platform"] == ["tasks/lessons.md"]


def test_secret_scanner_catches_real_looking_tokens_and_allows_known_fixtures(tmp_path: Path) -> None:
    # Build synthetic test tokens dynamically so this test file itself stays secret-free.
    fixture_tok = "sk-1234567890" + "abcdef1234567890"
    fixture_proj_tok = "sk-proj-1234567890" + "abcdefghijklmnop"
    real_looking_openai = "sk-live-" + "A9xK2mP7qR4vT8wZ1bN6cD3eF5gH"
    real_looking_github = "ghp_" + "9xK2mP7qR4vT8wZ1bN6cD3eF5gH0"

    # 1) Known synthetic fixtures in coprime_kv_swarm.py and tests/* are allowed.
    coprime = tmp_path / "chimera_tp" / "platform" / "frontier" / "coprime_kv_swarm.py"
    coprime.parent.mkdir(parents=True)
    coprime.write_text(f"TOKEN = '{fixture_tok}'\n", encoding="utf-8")

    test_fixture = tmp_path / "tests" / "test_omega_spine_mcp_hooks.py"
    test_fixture.parent.mkdir(parents=True)
    test_fixture.write_text(f"SAMPLE = '{fixture_proj_tok}'\n", encoding="utf-8")

    allowed_report = slicer.analyze_repository(
        tmp_path,
        paths=[
            "chimera_tp/platform/frontier/coprime_kv_swarm.py",
            "tests/test_omega_spine_mcp_hooks.py",
        ],
    )
    assert allowed_report["ok"] is True
    assert allowed_report["secret_hits"] == []

    # 2) Same fixture prefix in non-whitelisted production module IS flagged.
    prod_file = tmp_path / "chimera_tp" / "platform" / "substrate.py"
    prod_file.parent.mkdir(parents=True, exist_ok=True)
    prod_file.write_text(f"KEY = '{fixture_tok}'\n", encoding="utf-8")

    # 3) Real-looking non-fixture tokens are ALWAYS flagged, even inside tests/*.
    leaked_test = tmp_path / "tests" / "test_chimera.py"
    leaked_test.write_text(
        f"OPENAI = '{real_looking_openai}'\nGH = '{real_looking_github}'\n",
        encoding="utf-8",
    )

    bad_report = slicer.analyze_repository(
        tmp_path,
        paths=[
            "chimera_tp/platform/substrate.py",
            "tests/test_chimera.py",
        ],
    )
    assert bad_report["ok"] is False
    kinds_by_file = {(h["file"], h["kind"]) for h in bad_report["secret_hits"]}
    assert ("chimera_tp/platform/substrate.py", "openai_api_key") in kinds_by_file
    assert ("tests/test_chimera.py", "openai_api_key") in kinds_by_file
    assert ("tests/test_chimera.py", "github_token") in kinds_by_file
    # Raw secrets must be redacted in report output.
    for hit in bad_report["secret_hits"]:
        assert real_looking_openai not in hit["redacted"]
        assert real_looking_github not in hit["redacted"]


def test_unclassified_file_causes_nonzero_dry_run_and_print_commands(tmp_path: Path) -> None:
    stray = tmp_path / "unexpected_root_artifact.xyz"
    stray.write_text("stray\n", encoding="utf-8")
    report = slicer.analyze_repository(tmp_path, paths=["unexpected_root_artifact.xyz"])
    assert report["ok"] is False
    assert report["unclassified"] == ["unexpected_root_artifact.xyz"]


def test_parse_porcelain_and_powershell_commands_never_push() -> None:
    porcelain = "\n".join([
        " M chimera_tp/cli.py",
        "?? chimera_genesis.py",
        "R  old_name.py -> chimera_tp/platform/gpu_reservation.py",
        '?? "docs/reports/CHIMERA_AXIOM_ZERO_RC2_PROMOTION_2026-12-03.md"',
        "!! dist/should_ignore.whl",
    ])
    parsed = slicer.parse_git_status_porcelain(porcelain)
    assert parsed == [
        "chimera_genesis.py",
        "chimera_tp/cli.py",
        "chimera_tp/platform/gpu_reservation.py",
        "docs/reports/CHIMERA_AXIOM_ZERO_RC2_PROMOTION_2026-12-03.md",
    ]
    classified = slicer.classify_paths(parsed)
    cmds = slicer.build_git_commands(classified["slices"])
    script = slicer.format_powershell_script({"git_commands": cmds})
    assert "git add -- @slice1" in script
    assert "git commit -m " in script
    assert "python -m pytest -q -rs " in script
    # Executable lines must NEVER run git push.
    executable_lines = [
        ln.strip() for ln in script.splitlines() if ln.strip() and not ln.strip().startswith("#")
    ]
    assert not any("git push" in ln.lower() for ln in executable_lines)


def test_cli_dry_run_and_print_commands_on_live_repo() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "prepare_rc_commits.py"), "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout[-1500:]}"
    payload = json.loads(proc.stdout)
    for key in (
        "ok",
        "slices",
        "slice_counts",
        "unclassified",
        "secret_hits",
        "clutter",
        "excluded_interim_receipts",
        "git_commands",
    ):
        assert key in payload
    assert payload["ok"] is True
    assert payload["unclassified"] == []
    assert payload["secret_hits"] == []
    assert payload["overlap"] == []
    assert sum(payload["slice_counts"].values()) > 0

    proc_ps = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "prepare_rc_commits.py"), "--print-commands"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_ps.returncode == 0, f"stderr={proc_ps.stderr}"
    exec_lines = [
        ln.strip() for ln in proc_ps.stdout.splitlines() if ln.strip() and not ln.strip().startswith("#")
    ]
    assert any(ln.startswith("git add -- @slice") for ln in exec_lines)
    assert any(ln.startswith("git commit -m ") for ln in exec_lines)
    assert not any("git push" in ln.lower() for ln in exec_lines)
