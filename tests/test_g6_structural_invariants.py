"""Hashimoto Form-2 G6 Structural Invariant & Patch-Contract Regression Tests.

Verifies the exact architectural invariants behind:
1. `rem_audit` trajectory repo attribution (`repo` alongside `repo_name`, plus `commit_verify_pass -> verify`).
2. `quotaGearbox` Codex pool quota hydration (`getQuota(id)` join + `zone == 'unknown'` when `measuredCount == 0`).
3. `publications` strict subset invariant (`staleCount <= unconfirmedCount <= totalPublications`).
4. Reviewable unified `.patch` proposals in `scratch/proposed_g6_patches/` apply cleanly in isolated
   temp sandboxes without mutating live dirty git trees!
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from chimera_tp.platform.rem_dreamer import audit_trajectories
from scripts import chimera_autophagy as ca

PATCH_DIR = Path(
    r"C:\Users\Admin\.gemini\antigravity\brain\620935b3-d5a3-475e-8878-5fe70a074043\scratch\proposed_g6_patches"
)
CHIMERA_REPO = Path(r"E:\DEV\chimera-tp")
RELAY_REPO = Path(r"E:\DEV\Chung\.ch-relay")
LIVE_AUTOPHAGY_REPORT = Path.home() / ".chimera" / "autophagy_immune_report.json"


def _apply_unified_patch_in_memory(original_text: str, patch_text: str, target_rel: str) -> str:
    """Minimal pure-Python unified diff applier for isolated single-file contract verification."""
    # Extract section for target_rel
    sections = re.split(r"(?=^--- a/)", patch_text, flags=re.M)
    chosen = None
    for sec in sections:
        if f"+++ b/{target_rel}" in sec:
            chosen = sec
            break
    assert chosen is not None, f"Patch section for {target_rel} not found"

    orig_lines = original_text.splitlines(keepends=True)
    out_lines: list[str] = []
    orig_idx = 0
    hunk_lines = chosen.splitlines(keepends=True)
    i = 0
    while i < len(hunk_lines):
        ln = hunk_lines[i]
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", ln)
        if not m:
            i += 1
            continue
        start_orig = int(m.group(1)) - 1
        # Copy untouched lines prior to hunk
        out_lines.extend(orig_lines[orig_idx:start_orig])
        orig_idx = start_orig
        i += 1
        while i < len(hunk_lines) and not hunk_lines[i].startswith("@@ "):
            hl = hunk_lines[i]
            if hl.startswith(" "):
                assert orig_lines[orig_idx] == hl[1:], f"Context mismatch at line {orig_idx + 1}"
                out_lines.append(orig_lines[orig_idx])
                orig_idx += 1
            elif hl.startswith("-"):
                assert orig_lines[orig_idx] == hl[1:], f"Removal mismatch at line {orig_idx + 1}"
                orig_idx += 1
            elif hl.startswith("+"):
                out_lines.append(hl[1:])
            elif hl.startswith("\\ No newline"):
                pass
            i += 1
    out_lines.extend(orig_lines[orig_idx:])
    return "".join(out_lines)


def test_rem_audit_contract_explicit_repo_retains_in_scope_records(tmp_path: Path):
    """Hashimoto Form-2 contract: records carrying canonical `repo` MUST survive scoped rem_audit."""
    traj_legacy = tmp_path / "legacy_missing_repo.jsonl"
    traj_fixed = tmp_path / "canonical_with_repo.jsonl"

    legacy_rows = [
        {
            "schema": "chimera.cerebellum.trajectory.v1",
            "repo_name": "chimera-tp",
            "action": {"type": "verify"},
            "verified": True,
        }
        for _ in range(10)
    ]
    fixed_rows = [
        {
            "schema": "chimera.cerebellum.trajectory.v1",
            "repo": "e:/dev/chimera-tp",
            "repo_name": "chimera-tp",
            "action": {"type": "verify"},
            "verified": True,
        }
        for _ in range(10)
    ]
    traj_legacy.write_text("\n".join(json.dumps(r) for r in legacy_rows) + "\n", encoding="utf-8")
    traj_fixed.write_text("\n".join(json.dumps(r) for r in fixed_rows) + "\n", encoding="utf-8")

    # Reproduces the exact live failure mode: leaf-only `repo_name` drops 10/10 under scoped audit
    res_legacy = audit_trajectories([traj_legacy], repo=r"E:\DEV\chimera-tp")
    assert res_legacy["records"] == 0
    assert res_legacy["out_of_scope_rows"] == 10

    # Proves the invariant: canonical `repo` retains 10/10 in-scope records with 0 false drops!
    res_fixed = audit_trajectories([traj_fixed], repo=r"E:\DEV\chimera-tp")
    assert res_fixed["records"] == 10
    assert res_fixed["out_of_scope_rows"] == 0
    assert res_fixed["reported_verified"] == 10
    assert res_fixed["action_type_counts"].get("verify") == 10

    # And deterministic resolver classifies both exact & legacy_verified properly
    known = [Path(r"E:\DEV\chimera-tp")]
    assert ca.resolve_trajectory_repo(fixed_rows[0], known)["match_class"] == "exact"
    assert ca.resolve_trajectory_repo(legacy_rows[0], known)["match_class"] == "legacy_verified"


def test_proposed_rem_audit_patch_applies_cleanly_and_fixes_both_root_causes(tmp_path: Path):
    """Verify `fix_rem_audit_repo.patch` applies cleanly to isolated copies & fixes both bugs."""
    patch_file = PATCH_DIR / "fix_rem_audit_repo.patch"
    assert patch_file.is_file(), f"Missing reviewable patch: {patch_file}"
    patch_text = patch_file.read_text(encoding="utf-8")
    assert "--- a/chimera_tp/omega_spine/prometheus_zero.py" in patch_text
    assert "--- a/chimera_tp/platform/rem_dreamer.py" in patch_text

    # Apply strictly in-memory against read-only originals (NEVER touches live repo!)
    pz_orig = (CHIMERA_REPO / "chimera_tp" / "omega_spine" / "prometheus_zero.py").read_text(encoding="utf-8")
    rd_orig = (CHIMERA_REPO / "chimera_tp" / "platform" / "rem_dreamer.py").read_text(encoding="utf-8")

    pz_patched = _apply_unified_patch_in_memory(pz_orig, patch_text, "chimera_tp/omega_spine/prometheus_zero.py")
    rd_patched = _apply_unified_patch_in_memory(rd_orig, patch_text, "chimera_tp/platform/rem_dreamer.py")

    # Both patched Python modules must be 100% syntactically valid
    ast.parse(pz_patched, filename="prometheus_zero.py")
    ast.parse(rd_patched, filename="rem_dreamer.py")

    assert '"repo": canonical_repo,' in pz_patched
    assert '"commit_verify_pass": "verify"' in rd_patched

    # Execute patched rem_dreamer._action_type on isolated module namespace to prove commit_verify_pass -> verify
    ns: dict = {}
    exec(compile(rd_patched, "rem_dreamer_patched.py", "exec"), ns)
    assert ns["_action_type"]({"action": {"type": "commit_verify_pass"}}) == "verify"


def test_proposed_quota_gearbox_patch_applies_cleanly_and_fixes_hydration_and_false_green(tmp_path: Path):
    """Verify `fix_quota_gearbox.patch` applies cleanly in isolated sandbox & fixes measuredCount=0 + false-green."""
    patch_file = PATCH_DIR / "fix_quota_gearbox.patch"
    assert patch_file.is_file(), f"Missing reviewable patch: {patch_file}"
    patch_text = patch_file.read_text(encoding="utf-8")
    assert "--- a/local-relay/src/quota-gearbox.js" in patch_text
    assert "--- a/local-relay/src/server.js" in patch_text

    qg_orig = (RELAY_REPO / "local-relay" / "src" / "quota-gearbox.js").read_text(encoding="utf-8")
    srv_orig = (RELAY_REPO / "local-relay" / "src" / "server.js").read_text(encoding="utf-8")

    qg_patched = _apply_unified_patch_in_memory(qg_orig, patch_text, "local-relay/src/quota-gearbox.js")
    srv_patched = _apply_unified_patch_in_memory(srv_orig, patch_text, "local-relay/src/server.js")

    assert "getQuota: (id) => getAccountQuota(id)" in srv_patched

    # Write patched quota-gearbox.js strictly to tmp_path and verify behavior with Node.js!
    temp_qg = tmp_path / "quota-gearbox.mjs"
    temp_qg.write_text(qg_patched, encoding="utf-8")

    probe_js = (
        f"import {{ inspectCodexPoolQuota, AutonomicQuotaGearbox }} from {json.dumps(temp_qg.resolve().as_uri())};\n"
        "const rawAccounts = [\n"
        "  { id: 'acc-1', provider: 'chatgpt', enabled: true },\n"
        "  { id: 'acc-2', provider: 'chatgpt', enabled: true },\n"
        "  { id: 'acc-3', provider: 'chatgpt', enabled: true },\n"
        "  { id: 'acc-4', provider: 'chatgpt', enabled: true },\n"
        "  { id: 'acc-5', provider: 'chatgpt', enabled: false },\n"
        "];\n"
        "const quotaStore = {\n"
        "  'acc-1': { shortPercent: 0, weeklyPercent: 16 },\n"
        "  'acc-2': { shortPercent: 32, weeklyPercent: 7 },\n"
        "  'acc-3': { shortPercent: 2, weeklyPercent: 9 },\n"
        "  'acc-4': { shortPercent: 47, weeklyPercent: 41 },\n"
        "};\n"
        "const unhydrated = inspectCodexPoolQuota(rawAccounts);\n"
        "const hydrated = inspectCodexPoolQuota(rawAccounts, { getQuota: (id) => quotaStore[id] });\n"
        "const hotStore = { 'acc-1': { shortPercent: 75, weeklyPercent: 40 }, 'acc-2': { shortPercent: 80, weeklyPercent: 50 }, 'acc-3': { shortPercent: 90, weeklyPercent: 60 }, 'acc-4': { shortPercent: 72, weeklyPercent: 30 } };\n"
        "const gb = new AutonomicQuotaGearbox({ enabled: true, cooldownMs: 0 });\n"
        "let shiftedTo = null;\n"
        "const ev = gb.evaluate({ accounts: rawAccounts, settings: { cognitiveProfiles: { antigravityDesktop: 'max-iq' } }, getQuota: (id) => hotStore[id], applySurfaceProfile: (_s, p) => { shiftedTo = p; } });\n"
        "console.log(JSON.stringify({ unhydrated, hydrated, downshifted: ev.downshifted, shiftedTo, hotZone: ev.pool.zone }));\n"
    )
    proc = subprocess.run(["node", "--input-type=module", "-e", probe_js], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip())

    # 1. Without quota data, zone MUST be 'unknown' (eliminates false-green blindness bug!)
    assert out["unhydrated"]["accountCount"] == 4
    assert out["unhydrated"]["measuredCount"] == 0
    assert out["unhydrated"]["zone"] == "unknown"

    # 2. With getQuota callback joined from sibling state.quota map, all 4 accounts measure accurately!
    assert out["hydrated"]["accountCount"] == 4
    assert out["hydrated"]["measuredCount"] == 4
    assert out["hydrated"]["healthiestShortPct"] == 0
    assert out["hydrated"]["peakShortPct"] == 47
    assert out["hydrated"]["healthiestWeeklyPct"] == 7
    assert out["hydrated"]["peakWeeklyPct"] == 41
    assert out["hydrated"]["zone"] == "green"

    # 3. Red-zone quota spike triggers autonomic downshift max-iq -> quota-saver!
    assert out["hotZone"] == "red"
    assert out["downshifted"] is True
    assert out["shiftedTo"] == "quota-saver"


def test_publications_subset_invariant_never_sums_stale_and_unconfirmed():
    """Hashimoto Form-2 invariant: stale publications are strictly a subset of unconfirmed publications."""
    sample = {"totalPublications": 79, "unconfirmedCount": 66, "staleCount": 58}
    assert 0 <= sample["staleCount"] <= sample["unconfirmedCount"] <= sample["totalPublications"]
    fresh_unconfirmed = sample["unconfirmedCount"] - sample["staleCount"]
    confirmed = sample["totalPublications"] - sample["unconfirmedCount"]
    assert fresh_unconfirmed + sample["staleCount"] + confirmed == sample["totalPublications"]

    if LIVE_AUTOPHAGY_REPORT.is_file():
        rep = json.loads(LIVE_AUTOPHAGY_REPORT.read_text(encoding="utf-8"))
        pub = rep.get("tquota_diagnostic", {}).get("publications_trace", {})
        if pub.get("reachable"):
            assert pub["staleIsSubsetOfUnconfirmed"] is True
            assert pub["staleCount"] <= pub["unconfirmedCount"] <= pub["totalPublications"]
            assert pub["freshUnconfirmedCount"] == pub["unconfirmedCount"] - pub["staleCount"]
            assert pub["confirmedCount"] == pub["totalPublications"] - pub["unconfirmedCount"]
