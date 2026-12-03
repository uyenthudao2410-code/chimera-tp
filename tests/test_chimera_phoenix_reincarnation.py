"""Comprehensive pytest suite for CHIMERA-PHOENIX (5 Soul-Reincarnation Breakthroughs)."""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import threading

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.hook_router import HookRouter
from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex
from chimera_tp.omega_spine.phoenix_reincarnation import PhoenixReincarnationEngine
from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine
from chimera_tp.omega_spine.streamable_mcp import OmegaHiveStore, StreamableMcpServer


def test_soul_crystal_v2_six_layers_and_98pct_context_compression(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/phoenix\n", encoding="utf-8")
    (repo / "src").mkdir()
    target_py = repo / "src" / "engine.py"
    target_py.write_text("def accelerate():\n    return 42\n" * 40, encoding="utf-8")
    (repo / "reports").mkdir()
    (repo / "reports" / "progress.json").write_text(
        json.dumps({"phase": "rendering", "collected": 990, "expected": 1044}),
        encoding="utf-8",
    )

    brain = tmp_path / "brain"
    cid = "conv-bloated-195k"
    t_dir = brain / cid / ".system_generated" / "logs"
    t_dir.mkdir(parents=True)
    transcript_events = [
        {
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "Triển khai Persistent Blender Zygote và giấu khóa sk-proj-1234567890abcdefghijklmnop",
        },
        {
            "type": "TOOL_CALL",
            "tool_calls": [
                {
                    "name": "update_steps",
                    "arguments": {
                        "steps": [
                            {"title": "Nâng cấp bộ nhớ Mnemosyne", "status": "done"},
                            {"title": "Hoàn tất cột sống 450 ảnh", "status": "in_progress"},
                        ]
                    },
                }
            ],
        },
    ]
    (t_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in transcript_events) + "\n",
        encoding="utf-8",
    )

    hive = OmegaHiveStore()
    hive.acquire_lease(agent_id=cid, repo=str(repo), files=["src/engine.py"], intent="patch")
    phx = PhoenixReincarnationEngine(db_path=tmp_path / "phoenix.sqlite")
    try:
        res = phx.pack_soul_crystal(
            cid,
            str(repo),
            origin_species="antigravity",
            hot_coords={"src/engine.py": {"lines": 80, "start_line": 1, "end_line": 40, "syms": ["accelerate@L1"]}},
            est_traj_chars=195_000,
            hive=hive,
            brain_dir=brain,
        )
        assert res["ok"] is True
        assert res["capsule_chars"] <= 3800
        assert res["compression_saved_pct"] >= 98.0
        txt = res["capsule_text"]
        assert "Persistent Blender Zygote" in txt
        assert "sk-proj-" not in txt  # sensitive secret scrubbed
        assert "[in_progress] Hoàn tất cột sống 450 ảnh" in txt
        assert "src/engine.py@L1-40#" in txt
        assert "LIVE_OS_UMBILICAL" in txt and "990" in txt
        assert "HIVE_LEASES_INHERITED: src/engine.py" in txt
        assert "effortMutationAllowed=false" in txt
        assert "ANCESTOR_TRANSCRIPT_ANCHOR:" in txt
    finally:
        phx.close()


def test_phoenix_reincarnate_antigravity_ls_bridge_and_oauth_airgap_diode(tmp_path: Path) -> None:
    calls: list[tuple[str, dict, dict]] = []

    class _MockLSHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            calls.append((self.path, body, hdrs))
            if self.path.endswith("/UpdateConversation"):
                resp = {"conversation": {"id": body.get("conversationId"), "annotations": body.get("annotations")}}
            else:
                resp = {"conversation": {"id": "conv-reborn-gen2"}}
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLSHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    qs = QuotaShieldEngine()
    phx = PhoenixReincarnationEngine(db_path=tmp_path / "phoenix.sqlite")
    try:
        # 1. External caller (`codex`) attempting spawn_antigravity=True MUST BE HARD-BLOCKED (OAuth Air-Gap Diode!)
        blocked = phx.reincarnate_session(
            "codex-sess-1",
            str(tmp_path),
            mission="Try cross-OAuth spawn",
            caller_source="codex",
            spawn_antigravity=True,
            ls_address=f"127.0.0.1:{port}",
            csrf_token="csrf-test-123",
            quota_shield=qs,
        )
        assert blocked["ok"] is False
        assert blocked["oauth_airgap_blocked"] is True
        assert len(calls) == 0

        # 2. Legitimate internal Antigravity caller archives old conversation (never deletes!) & spawns Gen#2
        ok_res = phx.reincarnate_session(
            "ag-conv-gen1",
            str(tmp_path),
            mission="Continue zero-lag architecture",
            caller_source="antigravity",
            spawn_antigravity=True,
            archive_old=True,
            model="gemini-4-carbon",
            project_id="proj-chimera",
            ls_address=f"127.0.0.1:{port}",
            csrf_token="csrf-test-123",
            quota_shield=qs,
        )
        assert ok_res["ok"] is True
        assert ok_res["antigravity_bridge"]["spawned"] is True
        assert ok_res["antigravity_bridge"]["new_conversation_id"] == "conv-reborn-gen2"
        assert ok_res["antigravity_bridge"]["old_archived_safely"] is True
        assert ok_res["antigravity_bridge"]["deleted_anything"] is False
        assert len(calls) == 2
        assert calls[0][0].endswith("/UpdateConversation")
        assert calls[0][1]["annotations"]["archived"] is True
        assert calls[1][0].endswith("/CreateConversation")
        assert calls[1][1]["model"] == "gemini-4-carbon"
        assert calls[1][2]["x-antigravity-csrf-token"] == "csrf-test-123"
    finally:
        srv.shutdown()
        phx.close()


def test_cross_species_mind_transfer_and_viscosity_zero_token_hud(tmp_path: Path) -> None:
    aka = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    mn = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    phx = PhoenixReincarnationEngine(db_path=tmp_path / "phoenix.sqlite")
    hive = OmegaHiveStore()
    qs = QuotaShieldEngine()
    try:
        router = HookRouter(cortex=aka, mnemosyne=mn, hive=hive, quota_shield=qs, phoenix=phx)
        ws = str(tmp_path)

        # Gen 1 (`antigravity`) holds Hive lease + hot coordinates, then packs Soul-Crystal
        hive.acquire_lease(agent_id="ag-gen-1", repo=ws, files=["chimera_tp/dashboard.py"], intent="edit")
        phx.pack_soul_crystal(
            "ag-gen-1",
            ws,
            mission="Cross-species handoff to fresh worker",
            origin_species="antigravity",
            hot_coords={"chimera_tp/dashboard.py": {"lines": 4500, "start_line": 840, "end_line": 910, "syms": ["do_GET@L780"]}},
            hive=hive,
            mnemosyne=mn,
            quota_shield=qs,
        )

        # Gen 2 (`codex-gen-2` / fresh T3 thread) starts Turn 0 -> auto-implants Soul-Crystal, inherits lease & hot coords!
        r0 = router.handle_event(
            "pre_invocation",
            {"conversationId": "codex-gen-2", "cwd": ws, "lastUserInput": "Tiếp tục nhiệm vụ"},
        )
        sys_msg0 = r0["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[CHIMERA PHOENIX SOUL IMPLANT — Gen#2" in sys_msg0
        assert "chimera_tp/dashboard.py@L840-910" in sys_msg0

        # Hot coords seeded directly into Gen 2's router memory (0 re-read turns needed!)
        inherited_coords = router.get_session_hot_coords("codex-gen-2")
        assert "chimera_tp/dashboard.py" in inherited_coords
        assert inherited_coords["chimera_tp/dashboard.py"]["start_line"] == 840

        # Hive lease ownership atomically transferred from ag-gen-1 -> codex-gen-2!
        leases_now = hive.list_leases(repo=ws)
        holders = {ls["agent_id"] for ls in leases_now}
        assert "codex-gen-2" in holders
        assert "ag-gen-1" not in holders

        # Context Viscosity Tachometer: <100K chars stays WARM_OPTIMAL; >=120K chars shows 0-token HUD badge ONLY!
        v_warm = phx.compute_viscosity(cid="codex-gen-2", est_traj_chars=52_000, tool_calls=30)
        assert v_warm["posture"] == "WARM_OPTIMAL"
        assert v_warm["recommend_reincarnate"] is False

        qs.record_post_invocation(cid="codex-gen-2", repo=ws, trajectory_chars=148_000, invocation_num=12)
        # First pre_invocation consumes the one-shot auto-crystallize directive; subsequent warm turns inject 0 tokens!
        router.handle_event("pre_invocation", {"conversationId": "codex-gen-2", "cwd": ws})
        r_warm_visc = router.handle_event(
            "pre_invocation",
            {"conversationId": "codex-gen-2", "cwd": ws},
        )
        step_hud = r_warm_visc["injectSteps"][0]["systemMessage"]
        assert step_hud["systemMessage"] == ""  # 0 LLM tokens injected -> Sticky Prompt Cache 100% intact!
        assert "Phoenix:READY" in step_hud["metadata"]["user_markdown"]
    finally:
        phx.close()
        mn.close()
        aka.close()


def test_akashic_lineage_multi_gen_search_and_6_supertools_invariant(tmp_path: Path) -> None:
    phx = PhoenixReincarnationEngine(db_path=tmp_path / "phoenix.sqlite")
    aka = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    try:
        ws = str(tmp_path)
        g1 = phx.pack_soul_crystal("cid-g1", ws, mission="Gen1 discovered GPU OIDN 28s->0.15s speedup")
        c1 = phx.claim_pending_soul("cid-g2", ws)
        assert c1["claimed"] is True and c1["generation"] == 2

        g2 = phx.pack_soul_crystal("cid-g2", ws, mission="Gen2 added 8-frame SSL-safe tar chunks")
        assert g2["lineage_id"] == g1["lineage_id"]
        assert g2["generation"] == 2

        chain = phx.get_lineage_chain(lineage_id=g1["lineage_id"])
        assert chain["count"] == 2

        srch = phx.lineage_search("OIDN 28s", lineage_id=g1["lineage_id"])
        assert srch["ok"] is True
        assert srch["count"] >= 1
        assert srch["elapsed_ms"] < 25.0
        assert "GPU OIDN" in srch["hits"][0]["mission"]

        # Verify exact 6 Eager MCP Super-Tools invariant preserved + phoenix_status action!
        mcp = StreamableMcpServer(cortex=aka)
        st_code, tools_res, _ = mcp.handle_post(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
        )
        assert st_code == 200
        tool_names = [t["name"] for t in tools_res["result"]["tools"]]
        assert len(tool_names) == 6
        assert set(tool_names) == {
            "chimera_bootstrap",
            "chimera_xray_batch",
            "chimera_surgical_bundle",
            "chimera_atomic_patch",
            "chimera_commit_verify",
            "chimera_hive_cortex",
        }
    finally:
        aka.close()
        phx.close()
