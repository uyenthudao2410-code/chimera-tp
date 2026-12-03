"""Tests for Mnemosyne v2 Constitutional Memory & Codex OS Poll Sleep-Trap."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.hook_router import (
    HookRouter,
    compact_progress_diet,
    watch_progress_until_change,
)
from chimera_tp.omega_spine.mnemosyne_cortex import (
    MnemosyneCortex,
    TIER_SOVEREIGN_VETO,
)


def test_constitutional_global_veto_never_crowded_out_by_repo_local_vetoes(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        repo = "E:/DEV/chimera-tp"
        # Record 8 repo-local vetoes first/after to try crowding out the 5-slot [SOVEREIGN_VETO] budget
        for idx in range(8):
            cortex.record_memory(
                TIER_SOVEREIGN_VETO,
                repo,
                f"Không được xóa tệp cấu hình cục bộ số {idx} trong dự án.",
                source=f"transcript:sess_{idx}",
            )

        const_law = cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            "global",
            "Autonomic pain reflex: keep Gemini contents[] append-only (prefixEditsObserved=0) and effortMutationAllowed=false.",
            source="constitutional:law_1",
        )
        assert const_law["weight"] >= 10.0

        gen = cortex.build_genesis_capsule(repo, max_chars=2400)
        assert gen["ok"] is True
        lines = gen["text"].splitlines()
        veto_idx = lines.index("[SOVEREIGN_VETO]")
        first_veto_bullet = lines[veto_idx + 1]
        assert "effortMutationAllowed=false" in first_veto_bullet
        assert const_law["memory_id"] == gen["memory_ids"][0]
    finally:
        cortex.close()


def test_interrogative_questions_rejected_from_sovereign_veto_excavation(tmp_path: Path) -> None:
    brain_dir = tmp_path / "brain"
    sess_dir = brain_dir / "conv-veto-filter" / ".system_generated" / "logs"
    sess_dir.mkdir(parents=True)

    compact_lines = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "Có ý tưởng điên rồ nào mà không tốn tài nguyên trên E:/DEV/chimera-tp không?",
        },
        {
            "step_index": 1,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "Ý tưởng hay nhưng máy chỉ 1 tài khoản google thì làm như nào",
        },
        {
            "step_index": 2,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "content": "Tuyệt đối không hạ effort hay sửa GEMINI.md trên E:/DEV/chimera-tp.",
        },
    ]
    (sess_dir / "transcript.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in compact_lines),
        encoding="utf-8",
    )

    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        res = cortex.excavate_transcripts(brain_dir, limit=10)
        assert res["ok"] is True
        vetoes = [
            m for m in cortex.list_memories(limit=20)
            if m["tier"] == TIER_SOVEREIGN_VETO and m["status"] == "active"
        ]
        assert len(vetoes) == 1
        assert "Tuyệt đối không hạ effort" in vetoes[0]["content"]
    finally:
        cortex.close()


def test_warm_turn_topic_veto_recall_surfaces_effort_mutation_law_even_on_typo(tmp_path: Path) -> None:
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    aka = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    try:
        cortex.record_memory(
            TIER_SOVEREIGN_VETO,
            "global",
            "Autonomic pain reflex: keep Gemini contents[] append-only and effortMutationAllowed=false — NEVER switch effort mid-session.",
            source="constitutional:law_1",
        )
        router = HookRouter(cortex=aka, mnemosyne=cortex)
        ws = str(tmp_path)

        # Turn 0: Cold start -> Genesis Slot A injected once
        r0 = router.handle_event(
            "pre_invocation",
            {"conversationId": "cid-warm-veto", "cwd": ws, "lastUserInput": "Bắt đầu kiểm tra dự án"},
        )
        msg0 = r0["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[MNEMOSYNE GENESIS CAPSULE]" in msg0

        # Turn 1: Unrelated warm prompt -> 0 veto noise (Zero-Drift preserved)
        r1 = router.handle_event(
            "pre_invocation",
            {"conversationId": "cid-warm-veto", "cwd": ws, "lastUserInput": "Đồng ý triển khai tiếp đi"},
        )
        msg1 = r1["injectSteps"][0]["systemMessage"]["systemMessage"] if r1.get("injectSteps") else ""
        assert "CONSTITUTIONAL VETO REMINDER" not in msg1

        # Turn 2: User asks about switching "efoxt" (typo for effort) & quota loss -> immediate Constitutional Veto recall!
        r2 = router.handle_event(
            "pre_invocation",
            {
                "conversationId": "cid-warm-veto",
                "cwd": ws,
                "lastUserInput": "Vấn đề ý tưởng 2 chuyển efoxt là sinh hụt quota không",
            },
        )
        msg2 = r2["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[MNEMOSYNE CONSTITUTIONAL VETO REMINDER]" in msg2
        assert "effortMutationAllowed=false" in msg2
    finally:
        aka.close()
        cortex.close()


def test_codex_poll_sleep_trap_and_birth_time_diet_without_effort_mutation(tmp_path: Path) -> None:
    (tmp_path / "reports" / "run").mkdir(parents=True)
    (tmp_path / "web" / "public" / "macro").mkdir(parents=True)
    status_file = tmp_path / "reports" / "run" / "status.json"
    prog_file = tmp_path / "web" / "public" / "macro" / "matrix-progress.json"

    status_file.write_text(
        json.dumps({"phase": "rendering", "requested_frames": 1044, "completed": []}),
        encoding="utf-8",
    )
    prog_file.write_text(
        json.dumps(
            {
                "jobs": {
                    "job_a": {"phase": "rendering", "expected": 1044, "collected": 225},
                    "job_b": {"phase": "queued", "expected": 450, "collected": 0},
                }
            }
        ),
        encoding="utf-8",
    )

    diet = compact_progress_diet(str(tmp_path), target_paths=["reports/run/status.json"])
    assert "225/1044(rendering)" in diet["summary"]
    assert len(diet["summary"]) <= 220

    aka = AkashicCortex(db_path=tmp_path / "akashic.sqlite")
    cortex = MnemosyneCortex(db_path=tmp_path / "mnemosyne.sqlite")
    try:
        router = HookRouter(cortex=aka, mnemosyne=cortex)
        poll_payload = {
            "session_id": "codex-sess-20h",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {
                "command": "python -X utf8 -c \"from pathlib import Path; import json; print(Path('reports/run/status.json').read_text())\"",
                "workdir": str(tmp_path),
            },
        }

        # 1st poll -> allowed ({})
        p1 = router.handle_event("codex_pre_tool_use", poll_payload, strict_wire=True)
        assert p1 == {}

        # 2nd rapid repeat poll while phase == 'rendering' -> Sleep-Trapped in <20ms!
        t0 = time.perf_counter()
        p2 = router.handle_event("codex_pre_tool_use", poll_payload, strict_wire=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 25.0
        hso = p2["hookSpecificOutput"]
        assert hso["permissionDecision"] == "deny"
        assert "225/1044(rendering)" in hso["permissionDecisionReason"]
        assert "/v1/omega/watch-progress" in hso["permissionDecisionReason"]

        # Blocking OS watch command itself is NEVER trapped
        watch_payload = {
            "session_id": "codex-sess-20h",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {
                "command": "python -X utf8 -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9780/v1/omega/watch-progress?wait_s=180').read())\"",
                "workdir": str(tmp_path),
            },
        }
        assert router.handle_event("codex_pre_tool_use", watch_payload, strict_wire=True) == {}

        # Once phase transitions to 'verified', the next poll is immediately allowed!
        status_file.write_text(
            json.dumps({"phase": "verified", "requested_frames": 1044, "completed": ["job_a"]}),
            encoding="utf-8",
        )
        p3 = router.handle_event("codex_pre_tool_use", poll_payload, strict_wire=True)
        assert p3 == {}
    finally:
        aka.close()
        cortex.close()


def test_watch_progress_until_change_wakes_immediately_on_phase_transition(tmp_path: Path) -> None:
    status_file = tmp_path / "status.json"
    status_file.write_text(json.dumps({"phase": "rendering", "collected": 10}), encoding="utf-8")

    def _flip_phase() -> None:
        time.sleep(0.15)
        status_file.write_text(json.dumps({"phase": "completed", "collected": 100}), encoding="utf-8")

    th = threading.Thread(target=_flip_phase, daemon=True)
    th.start()
    t0 = time.perf_counter()
    res = watch_progress_until_change(str(tmp_path), "status.json", wait_s=3.0, min_delta=50)
    waited = time.perf_counter() - t0
    th.join(timeout=1.0)

    assert res["ok"] is True
    assert res["changed"] is True
    assert res["reason"] == "phase_changed"
    assert res["effortMutationAllowed"] is False
    assert "phase=completed" in res["summary"]
    assert waited < 1.2
