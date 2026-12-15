"""Tests for CHIMERA-TP × Tquota Upstream Purity Oracle Integration (Tiers 3 & 4)."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from chimera_tp.apex_synergy import ApexSynergyEngine
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine
from chimera_tp.platform.aeon_dynamo import HomeostasisGovernor
from chimera_tp.platform.egress_membrane import _EgressPurityMatrix


def test_egress_purity_matrix_2d_healing_and_sovereign_direct_invariant() -> None:
    mat = _EgressPurityMatrix(max_entries=32)

    # Sovereign Direct Law: Google/Antigravity hosts MUST ALWAYS stay direct, never rerouted!
    sov_rec = mat.record("acc-1", "svhome", "confirmed_degraded_luna", host="generativelanguage.googleapis.com")
    assert sov_rec["recorded"] is False
    assert sov_rec["sovereign_direct_forced"] is True
    sov_sel = mat.select_lane("acc-1", ["svhome", "direct"], host="cloudcode-pa.googleapis.com")
    assert sov_sel["lane"] == "direct"
    assert sov_sel["sovereign_direct_forced"] is True

    # OpenAI/Codex host: quarantine (acc-1, direct), select clean svhome lane
    rec_deg = mat.record("acc-1", "direct", "confirmed_degraded_luna", host="chatgpt.com", quarantine_ttl_s=1800.0, now=1000.0)
    assert rec_deg["strikes"] == 1
    assert rec_deg["quarantined_until"] == 2800.0

    sel = mat.select_lane("acc-1", ["direct", "svhome"], host="chatgpt.com", now=1010.0)
    assert sel["lane"] == "svhome"
    assert sel["all_quarantined"] is False

    # Verify svhome genuine -> sticky pins acc-1 to svhome
    mat.record("acc-1", "svhome", "confirmed_genuine", host="chatgpt.com", now=1020.0)
    sel2 = mat.select_lane("acc-1", ["direct", "svhome"], host="chatgpt.com", now=1030.0)
    assert sel2["lane"] == "svhome"
    assert sel2["reason"] == "sticky_verified_lane"

    # Snapshot exposes hashed account keys (zero raw secrets) & accurate counts
    snap = mat.snapshot(now=1040.0)
    assert snap["tracked_pairs"] == 2
    assert snap["genuine_pairs"] == 1
    assert snap["quarantined_pairs"] == 1
    assert all("acc-1" not in str(e["account_hash"]) for e in snap["entries"])


def test_aeon_dynamo_homeostasis_9d_purity_gate_and_throttle() -> None:
    gov = HomeostasisGovernor(hive=None)

    with (
        mock.patch.object(HomeostasisGovernor, "_probe_tquota_gate", return_value={"ok": True, "gatePass": True, "effortFlipsObserved": 0}),
        mock.patch.object(
            HomeostasisGovernor,
            "_probe_tquota_purity",
            return_value={
                "ok": True,
                "summary": {
                    "genuine": 1,
                    "degraded": 1,
                    "suspect": 0,
                    "upstreamModelPurity": 0.5,
                    "purityGatePass": False,
                    "allEnabledDegraded": False,
                    "oracleDeprecatedSuspected": False,
                },
            },
        ),
        mock.patch.object(HomeostasisGovernor, "_probe_gemini_prism", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_probe_gemini_nexus", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_push_focus_to_tquota", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_probe_user_focus_state", return_value=(False, 10.0)),
    ):
        sample = gov.sample(tquota_base="http://127.0.0.1:12500")
        assert len(sample["vector_8d"]) == 8
        assert sample["upstream_model_purity"] == 0.5
        assert sample["tquota_gate_pass"] is False
        assert sample["purity_gate"]["degraded_accounts"] == 1
        assert sample["purity_gate"]["recommended_codex_max_workers"] == 1

    # Full degradation blocks all Codex worker spawns
    with (
        mock.patch.object(HomeostasisGovernor, "_probe_tquota_gate", return_value={"ok": True, "gatePass": True, "effortFlipsObserved": 0}),
        mock.patch.object(
            HomeostasisGovernor,
            "_probe_tquota_purity",
            return_value={
                "ok": True,
                "summary": {
                    "genuine": 0,
                    "degraded": 2,
                    "suspect": 0,
                    "upstreamModelPurity": 0.0,
                    "purityGatePass": False,
                    "allEnabledDegraded": True,
                    "oracleDeprecatedSuspected": False,
                },
            },
        ),
        mock.patch.object(HomeostasisGovernor, "_probe_gemini_prism", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_probe_gemini_nexus", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_push_focus_to_tquota", return_value={"ok": False}),
        mock.patch.object(HomeostasisGovernor, "_probe_user_focus_state", return_value=(False, 10.0)),
    ):
        sample_all = gov.sample(tquota_base="http://127.0.0.1:12500")
        assert len(sample_all["vector_8d"]) == 8
        assert sample_all["upstream_model_purity"] == 0.0
        assert sample_all["purity_gate"]["all_enabled_degraded"] is True
        assert sample_all["purity_gate"]["recommended_codex_max_workers"] == 0


def test_quota_radar_apply_purity_throttle() -> None:
    base = {"posture": "GREEN", "recommended_max_workers": 3, "allow_new_worker_spawn": True}

    clean = QuotaShieldEngine.apply_purity_throttle(base, degraded_accounts=0, all_enabled_degraded=False)
    assert clean["recommended_max_workers"] == 3
    assert clean["allow_new_worker_spawn"] is True
    assert clean["purity_throttle_reason"] is None

    partial = QuotaShieldEngine.apply_purity_throttle(base, degraded_accounts=1, all_enabled_degraded=False)
    assert partial["recommended_max_workers"] == 1
    assert partial["allow_new_worker_spawn"] is False
    assert "domino_shield" in str(partial["purity_throttle_reason"])

    full = QuotaShieldEngine.apply_purity_throttle(base, degraded_accounts=2, all_enabled_degraded=True)
    assert full["recommended_max_workers"] == 0
    assert full["allow_new_worker_spawn"] is False
    assert full["purity_throttle_reason"] == "all_codex_accounts_degraded_luna"


def test_apex_synergy_fetch_tquota_health_redacted_purity(tmp_path: Path) -> None:
    eng = ApexSynergyEngine(ops_dir=tmp_path)
    fake_dash = {
        "accounts": [
            {
                "id": "a1",
                "provider": "chatgpt",
                "email": "secret@example.com",
                "enabled": True,
                "status": "ok",
                "meta": {"purity": {"status": "confirmed_genuine", "quarantined": False}},
            },
            {
                "id": "a2",
                "provider": "chatgpt",
                "email": "secret2@example.com",
                "enabled": True,
                "status": "ok",
                "meta": {"purity": {"status": "confirmed_degraded_luna", "quarantined": True}},
            },
        ],
        "stats": {"totalInputTokens": 1000, "totalCachedTokens": 800},
        "memory": {"rssBytes": 64 * 1024 * 1024},
    }
    with mock.patch("chimera_tp.apex_synergy._http_get_json", return_value=fake_dash):
        health = eng.fetch_tquota_health()
    assert health["reachable"] is True
    assert health["purity"]["genuine_enabled"] == 1
    assert health["purity"]["degraded_enabled"] == 1
    assert health["purity"]["quarantined_enabled"] == 1
    assert health["purity"]["gate_pass"] is False
    assert "secret@example.com" not in str(health)
