"""Full-tier Frontier activation, Law-6 RSS auto-rollback, and cartridge enable-all tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path

from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS
from chimera_tp.platform.frontier.engine import (
    FRONTIER_ALL_TIERS,
    FRONTIER_PARTS_32_36_ENGINES,
    FRONTIER_PROMOTION_TIERS,
    IMMUTABLE_SAFETY_FUSES,
    LAW6_AUTO_ROLLBACK_RSS_MIB,
    ChimeraFrontierEngine,
    get_default_frontier,
)
from chimera_tp.platform.substrate import PlatformSubstrate

REPO_ROOT = Path(__file__).resolve().parents[1]


class _DummyCfg:
    node_name = "win-desktop"
    role = "workstation"
    peer_name = ""
    peer_ipv4 = ""
    listen_host = "127.0.0.1"
    listen_port = 9780


class _DummyStore:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def log_event(self, level: str, kind: str, msg: str) -> None:
        self.events.append((level, kind, msg))


class _DummyDaemon:
    def __init__(self, ops_dir: Path) -> None:
        self._ephemeral_mode = True
        self.ops_dir = str(ops_dir)
        self.config = _DummyCfg()
        self.store = _DummyStore()
        self.node_name = "win-desktop"
        self.host = "127.0.0.1"
        self.port = 9780
        self.http_addr = ("127.0.0.1", 9780)

    def record_flow(self, *args, **kwargs) -> None:
        return None

    def authenticate_peer_request(self, *args, **kwargs) -> bool:
        return False

    def active_edge_peer_base(self) -> str:
        return ""

    def peer_http_base(self) -> str:
        return ""

    def peer_base_url(self) -> str:
        return ""


def test_default_shadow_invariants_and_42_subsystem_tier_catalog(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CHIMERA_FRONTIER_ACTIVATION_MODE", raising=False)
    monkeypatch.delenv("CHIMERA_FRONTIER_OPERATOR_AUTHORIZED", raising=False)

    # All 3 tiers partition all 42 unique subsystems without overlap.
    assert len(FRONTIER_PROMOTION_TIERS["tier_a_active_candidates"]) == 7
    assert len(FRONTIER_PROMOTION_TIERS["tier_b_opt_in_only"]) == 13
    assert len(FRONTIER_PARTS_32_36_ENGINES) == 22
    assert set(FRONTIER_ALL_TIERS.keys()) == {
        "tier_a_active_candidates",
        "tier_b_opt_in_only",
        "parts_32_36_engines",
    }
    all_names = [name for group in FRONTIER_ALL_TIERS.values() for name in group]
    assert len(all_names) == 42
    assert len(set(all_names)) == 42

    engine = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=tmp_path / "frontier_activation.json")
    act = engine.activation_status()
    st = engine.status()
    abi = engine.open_abi_manifest()

    for payload in (act, st, abi):
        assert payload["ok"] is True
        assert payload["subsystems_total"] == 42
        assert payload["auto_activated"] is False
        assert payload["tier_b_auto_activate_forbidden"] is True
        assert payload["tier_b_operator_activated"] is False
        assert payload["activation_mode"] == "shadow"
        assert payload["operator_authorized"] is False
        assert payload["active_tiers"] == []
        assert payload["active_subsystems"] == 0
        assert payload["all_tiers_open"] is False
        assert payload["law6_auto_rollback_rss_mib"] == LAW6_AUTO_ROLLBACK_RSS_MIB == 78.0
        assert payload["safety_fuses"] == IMMUTABLE_SAFETY_FUSES
        assert all(v is True for v in payload["safety_fuses"].values())

    assert "activation" in abi["endpoints"]
    assert {"activation_status", "set_activation", "law6_rss_guard"} <= set(abi["actions"])
    assert len(EAGER_SUPER_TOOLS) == 6


def test_full_active_requires_explicit_operator_authorization_and_persists(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CHIMERA_FRONTIER_ACTIVATION_MODE", raising=False)
    state_file = tmp_path / "frontier_activation.json"
    engine = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=state_file)

    # Reject full_active without operator_authorized=True (False, omitted, non-bool truthy).
    for bad_auth in (False, "true", 1):
        denied = engine.set_activation(
            mode="full_active",
            operator_authorized=bad_auth,  # type: ignore[arg-type]
            reason="unauthorized_attempt",
        )
        assert denied["ok"] is False
        assert denied["error"] == "operator_authorization_required"
        assert engine.activation_status()["activation_mode"] == "shadow"
        assert engine.activation_status()["all_tiers_open"] is False
        assert not state_file.exists()

    # Reject Tier B under tier_a mode.
    denied_tb = engine.set_activation(
        mode="tier_a",
        operator_authorized=True,
        tiers=["tier_a", "tier_b"],
    )
    assert denied_tb["ok"] is False
    assert denied_tb["error"] == "operator_authorization_required"

    # Reject unknown mode and unknown tier.
    assert engine.set_activation(mode="turbo_mode", operator_authorized=True)["ok"] is False
    assert engine.set_activation(mode="full_active", operator_authorized=True, tiers=["tier_z"])["ok"] is False

    # Tier A opt-in activates 7 subsystems while keeping Tier B closed.
    ta = engine.set_activation(mode="tier_a", operator_authorized=True, reason="tier_a_canary")
    assert ta["ok"] is True
    assert ta["activation_mode"] == "tier_a"
    assert ta["active_tiers"] == ["tier_a"]
    assert ta["active_subsystems"] == 7
    assert ta["all_tiers_open"] is False
    assert ta["tier_b_operator_activated"] is False

    # Explicit operator_authorized=True opens ALL 3 tiers (42/42 subsystems).
    res = engine.set_activation(
        mode="full_active",
        operator_authorized=True,
        tiers=["tier_a", "tier_b", "parts_32_36"],
        reason="operator_full_activation",
    )
    assert res["ok"] is True
    assert res["activation_mode"] == "full_active"
    assert res["operator_authorized"] is True
    assert res["auto_activated"] is False
    assert res["tier_b_auto_activate_forbidden"] is True
    assert res["tier_b_operator_activated"] is True
    assert res["active_tiers"] == ["tier_a", "tier_b", "parts_32_36"]
    assert res["active_subsystems"] == 42
    assert res["all_tiers_open"] is True
    assert res["persisted"] is True
    assert all(v is True for v in res["safety_fuses"].values())
    assert state_file.is_file()

    # Reload into a brand-new engine instance -> full_active persists cleanly.
    reloaded = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=state_file)
    rel_st = reloaded.status()
    assert rel_st["activation_mode"] == "full_active"
    assert rel_st["operator_authorized"] is True
    assert rel_st["all_tiers_open"] is True
    assert rel_st["active_subsystems"] == 42
    assert rel_st["tier_b_operator_activated"] is True
    assert rel_st["tier_b_auto_activate_forbidden"] is True
    assert rel_st["auto_activated"] is False
    assert all(v is True for v in rel_st["safety_fuses"].values())

    # Tampered state file claiming full_active with operator_authorized=False falls back safely to shadow.
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(
        json.dumps({"activation_mode": "full_active", "operator_authorized": False, "active_tiers": ["tier_b"]}),
        encoding="utf-8",
    )
    guarded = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=tampered_path)
    assert guarded.activation_status()["activation_mode"] == "shadow"
    assert guarded.activation_status()["all_tiers_open"] is False


def test_env_activation_fallback_and_law6_rss_auto_rollback(tmp_path: Path, monkeypatch) -> None:
    state_file = tmp_path / "frontier_activation.json"
    monkeypatch.setenv("CHIMERA_FRONTIER_ACTIVATION_MODE", "full_active")
    monkeypatch.delenv("CHIMERA_FRONTIER_OPERATOR_AUTHORIZED", raising=False)

    # Env override activates full_active when no persisted state file exists.
    engine = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=state_file)
    assert engine.activation_status()["activation_mode"] == "full_active"
    assert engine.activation_status()["all_tiers_open"] is True
    assert engine.activation_status()["active_subsystems"] == 42

    # Below 78.0 MiB ceiling -> remains active.
    under = engine.check_law6_rss_guard(rss_mib=77.9)
    assert under["ok"] is True
    assert under["rolled_back"] is False
    assert under["activation_mode"] == "full_active"
    assert under["all_tiers_open"] is True

    # At >= 78.0 MiB ceiling -> Law-6 auto-rollback reverts to shadow and persists!
    tripped = engine.check_law6_rss_guard(rss_mib=78.0)
    assert tripped["ok"] is True
    assert tripped["rolled_back"] is True
    assert tripped["previous_mode"] == "full_active"
    assert tripped["activation_mode"] == "shadow"
    assert tripped["operator_authorized"] is False
    assert tripped["active_tiers"] == []
    assert tripped["active_subsystems"] == 0
    assert tripped["all_tiers_open"] is False
    assert tripped["reason"] == "law6_rss_auto_rollback"
    assert tripped["rollback_count"] == 1
    assert tripped["last_rollback"]["rss_mib"] == 78.0
    assert all(v is True for v in tripped["safety_fuses"].values())
    assert state_file.is_file()

    # Reloaded engine respects persisted rollback even while env var is still set!
    reloaded = ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=state_file)
    assert reloaded.activation_status()["activation_mode"] == "shadow"
    assert reloaded.activation_status()["rollback_count"] == 1

    # Dispatch surface wiring for set_activation / activation_status / law6_rss_guard.
    d_act = reloaded.dispatch(
        "set_activation",
        mode="full_active",
        operator_authorized=True,
        reason="dispatch_test",
    )
    assert d_act["ok"] is True
    assert d_act["all_tiers_open"] is True
    assert reloaded.dispatch("activation_status")["active_subsystems"] == 42
    d_rb = reloaded.dispatch("law6_rss_guard", rss_mib=79.5)
    assert d_rb["ok"] is True
    assert d_rb["rolled_back"] is True
    assert d_rb["activation_mode"] == "shadow"


def test_substrate_http_frontier_activation_and_enable_all_cartridges(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CHIMERA_FRONTIER_ACTIVATION_MODE", raising=False)
    sub = PlatformSubstrate(_DummyDaemon(tmp_path))

    # Frontier remains strictly lazy before any /v1/frontier/* route is invoked.
    caps0 = sub.capabilities()
    assert caps0["cartridges"]["frontier"]["status"] == "lazy_ready"
    assert caps0["cartridges"]["frontier"]["lazy_loaded"] is True
    assert len(caps0["cartridges"]) == 20

    # GET /v1/frontier/activation returns default shadow.
    code_g0, body_g0 = sub.handle_get(urllib.parse.urlparse("/v1/frontier/activation"), {})
    assert code_g0 == 200
    assert body_g0["ok"] is True
    assert body_g0["activation_mode"] == "shadow"
    assert body_g0["all_tiers_open"] is False
    assert Path(body_g0["state_path"]) == tmp_path / "frontier_activation.json"

    # POST /v1/frontier/activation without operator_authorized=True -> HTTP 403.
    code_deny, body_deny = sub.handle_post(
        urllib.parse.urlparse("/v1/frontier/activation"),
        json.dumps({"mode": "full_active", "operator_authorized": False}).encode("utf-8"),
        {},
    )
    assert code_deny == 403
    assert body_deny["ok"] is False
    assert body_deny["error"] == "operator_authorization_required"

    # POST /v1/frontier/activation with operator_authorized=True -> HTTP 200 + persisted state file.
    code_ok, body_ok = sub.handle_post(
        urllib.parse.urlparse("/v1/frontier/activation"),
        json.dumps(
            {
                "mode": "full_active",
                "operator_authorized": True,
                "tiers": ["tier_a", "tier_b", "parts_32_36"],
                "reason": "operator_full_activation",
            }
        ).encode("utf-8"),
        {},
    )
    assert code_ok == 200
    assert body_ok["ok"] is True
    assert body_ok["activation_mode"] == "full_active"
    assert body_ok["all_tiers_open"] is True
    assert body_ok["active_subsystems"] == 42
    assert all(v is True for v in body_ok["safety_fuses"].values())
    assert (tmp_path / "frontier_activation.json").is_file()

    # Disable ghost_bubble and frontier, then re-enable all 20 cartridges via POST /v1/cartridges/enable-all.
    for cname in ("ghost_bubble", "frontier"):
        c_dis, r_dis = sub.handle_post(
            urllib.parse.urlparse("/v1/cartridges"),
            json.dumps({"name": cname, "enabled": False}).encode("utf-8"),
            {},
        )
        assert c_dis == 200 and r_dis["enabled"] is False

    code_ea, body_ea = sub.handle_post(
        urllib.parse.urlparse("/v1/cartridges/enable-all"),
        b"{}",
        {},
    )
    assert code_ea == 200
    assert body_ea["ok"] is True
    assert body_ea["enabled_count"] == 20
    assert body_ea["total_cartridges"] == 20
    assert set(body_ea["previously_disabled"]) == {"ghost_bubble", "frontier"}
    assert all(v is True for v in body_ea["cartridges"].values())
    assert body_ea["cartridges"]["ghost_bubble"] is True

    # Reload a fresh PlatformSubstrate on the same ops_dir -> both cartridges & full_active persist!
    sub2 = PlatformSubstrate(_DummyDaemon(tmp_path))
    assert all(v is True for v in sub2._cartridge_enabled.values())
    code_g2, body_g2 = sub2.handle_get(urllib.parse.urlparse("/v1/frontier/activation"), {})
    assert code_g2 == 200
    assert body_g2["activation_mode"] == "full_active"
    assert body_g2["all_tiers_open"] is True
    assert body_g2["active_subsystems"] == 42


def test_zero_boot_imports_even_in_full_active_mode(tmp_path: Path) -> None:
    """Law 7: Even with persisted full_active policy + env set, zero Frontier submodules import at boot."""
    state_file = tmp_path / "frontier_activation.json"
    ChimeraFrontierEngine(repo_root=REPO_ROOT, state_path=state_file).set_activation(
        mode="full_active",
        operator_authorized=True,
        reason="law7_zero_boot_probe",
    )
    probe_code = (
        "import sys; "
        "from pathlib import Path; "
        "import chimera_tp.platform.substrate; "
        "bad0 = [m for m in sys.modules if m.startswith('chimera_tp.platform.frontier')]; "
        "assert not bad0, f'substrate eagerly imported frontier: {bad0}'; "
        "from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine; "
        f"e = ChimeraFrontierEngine(state_path=Path({str(state_file)!r})); "
        "st = e.status(); abi = e.open_abi_manifest(); act = e.activation_status(); "
        "g = e.check_law6_rss_guard(rss_mib=41.5); "
        "assert st['activation_mode'] == 'full_active' and st['all_tiers_open'] is True; "
        "assert act['active_subsystems'] == 42 and abi['all_tiers_open'] is True; "
        "assert g['rolled_back'] is False; "
        "bad = [m for m in sys.modules if (m.startswith('chimera_tp.platform.frontier.') "
        "and m != 'chimera_tp.platform.frontier.engine') or m in ('numpy', 'torch')]; "
        "assert not bad, f'Unexpected boot imports in full_active mode: {bad}'; "
        "print('FULL_ACTIVE_ZERO_BOOT_IMPORTS_OK')"
    )
    env = dict(os.environ)
    env["CHIMERA_FRONTIER_ACTIVATION_MODE"] = "full_active"
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "FULL_ACTIVE_ZERO_BOOT_IMPORTS_OK" in proc.stdout


def test_get_default_frontier_accepts_state_path(tmp_path: Path) -> None:
    p1 = tmp_path / "s1" / "frontier_activation.json"
    f1 = get_default_frontier(repo_root=REPO_ROOT, state_path=p1)
    assert f1.set_activation(mode="full_active", operator_authorized=True)["ok"] is True
    assert p1.is_file()
    p2 = tmp_path / "s2" / "frontier_activation.json"
    f2 = get_default_frontier(repo_root=REPO_ROOT, state_path=p2)
    assert f2.activation_status()["activation_mode"] == "shadow"
