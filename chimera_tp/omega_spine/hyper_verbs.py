"""CHIMERA S12 — Traceback Scalpel & One-Turn Hyper-Verbs (No-Tquota Universal Token Compression).

Works identically for Antigravity, Codex, Claude Code, and Cursor with ZERO Tquota dependency:
1. `scalpel_traceback`: strips 80+ lines of noisy `pytest` / `site-packages` / `_pytest` / `pluggy`
   frames down to ONLY the 3 repo-local frames + exact assertion diff + error line (`-85%` to `-95%` B).
2. `context_for_intent`: collapses 4-turn `list -> grep -> read -> read_test` into ONE single call
   returning AST skeleton + focused symbol + 2-hop callers/callees + related tests + L2 antibodies.
3. `edit_and_prove`: collapses 5-turn `edit -> run -> fail -> micro-fix -> re-run` into ONE atomic call
   with automatic `V:\\` ReFS Time-Machine snapshot, `ast.parse` gate, `PreLlmMicroDoctor` auto-heal,
   `WindowsPytestZygote` proof, and instant `< 2 ms` rollback on red.
4. `verify_and_ship`: runs `compileall` + `WindowsPytestZygote` + optional `ReleaseConductor` stage
   in ONE atomic call returning a `<= 400 B` receipt.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_NOISE_FRAME_RE = re.compile(
    r"(?i)(?:site-packages|_pytest|pluggy|importlib|runpy\.py|unittest[\\/]|asyncio[\\/])"
)
_FILE_FRAME_RE = re.compile(r'(?:File\s+"([^"]+)",\s+line\s+(\d+)|([A-Za-z0-9_./\\-]+\.py):(\d+):)')
_ASSERT_DIFF_RE = re.compile(r"^\s*(?:E\s+|>\s+|\+\s+|-\s+|AssertionError|TypeError|ValueError|NameError|KeyError|AttributeError|ImportError|SyntaxError|RuntimeError|FAILED\s)")


def scalpel_traceback(raw_text: str, *, repo_root: Path | None = None, max_bytes: int = 900) -> dict[str, Any]:
    """Cut 80-line raw pytest/Python tracebacks to <= 3 repo-local frames + exact assertion diff."""
    t0 = time.perf_counter()
    txt = str(raw_text or "")
    raw_bytes = len(txt.encode("utf-8", errors="replace"))
    lines = txt.splitlines()
    repo_norm = str(repo_root.resolve()).replace("\\", "/").lower() if repo_root else ""

    repo_frames: list[str] = []
    assert_lines: list[str] = []
    summary_line = ""

    for idx, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("FAILED ") or (" failed" in s and " passed" in s) or s.startswith("=== ") and "failed" in s.lower():
            summary_line = s[:180]
        if _NOISE_FRAME_RE.search(s):
            continue
        m_f = _FILE_FRAME_RE.search(s)
        if m_f:
            fpath = (m_f.group(1) or m_f.group(3) or "").replace("\\", "/")
            if not _NOISE_FRAME_RE.search(fpath):
                is_repo = (not repo_norm) or (repo_norm in fpath.lower()) or (not fpath.startswith("/") and ":" not in fpath[:2])
                if is_repo:
                    ctx_next = lines[idx + 1].strip()[:120] if idx + 1 < len(lines) else ""
                    frame_s = f"{s[:140]}" + (f" -> {ctx_next}" if ctx_next and not ctx_next.startswith("File ") else "")
                    if frame_s not in repo_frames:
                        repo_frames.append(frame_s)
        elif _ASSERT_DIFF_RE.match(ln):
            if s[:180] not in assert_lines:
                assert_lines.append(s[:180])

    out_parts: list[str] = ["[CHIMERA TRACEBACK-SCALPEL]"]
    if summary_line:
        out_parts.append(f"SUMMARY: {summary_line}")
    if repo_frames:
        out_parts.append("REPO_FRAMES:")
        for fr in repo_frames[-3:]:
            out_parts.append(f"  {fr}")
    if assert_lines:
        out_parts.append("ASSERT/ERR:")
        for al in assert_lines[:6]:
            out_parts.append(f"  {al}")
    if len(out_parts) == 1 and lines:
        out_parts.extend(ln.strip()[:160] for ln in lines[-4:] if ln.strip())

    scalpel_txt = "\n".join(out_parts)
    if len(scalpel_txt.encode("utf-8")) > max_bytes:
        scalpel_txt = scalpel_txt.encode("utf-8")[: max_bytes - 20].decode("utf-8", errors="ignore") + "\n...[scalpel-cap]"
    after_bytes = len(scalpel_txt.encode("utf-8"))
    return {
        "ok": True,
        "raw_bytes": raw_bytes,
        "scalpel_bytes": after_bytes,
        "reduction_pct": round((1.0 - after_bytes / max(1, raw_bytes)) * 100.0, 2) if raw_bytes else 0.0,
        "frames_kept": min(3, len(repo_frames)),
        "text": scalpel_txt,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


def context_for_intent(intent: str, *, repo: str | Path, max_bytes: int = 3200) -> dict[str, Any]:
    """Hyper-Verb 1: 1 call replaces `list + grep + read + read_test + antibody lookup`."""
    t0 = time.perf_counter()
    repo_p = Path(repo).resolve()
    from .hyper_retrieval import build_ast_skeleton_focus
    from .reflex_autonomy import get_reflex_autonomy_hub

    scout = get_reflex_autonomy_hub().scout.scout(intent, repo=repo_p, max_bytes=min(1600, max_bytes // 2), include_l2=True)
    # Grab AST-Skeleton + focused symbol of the #1 L1 hit file!
    from ..platform.mesh_retrieval_fabric import get_mesh_retrieval_fabric

    l1_hits = get_mesh_retrieval_fabric().l1.search(intent, top_k=2, include_callgraph=False).get("hits") or []
    top_skel = ""
    top_file = ""
    if l1_hits:
        top_file = str(l1_hits[0].get("file") or "")
        top_sym = str(l1_hits[0].get("symbol") or "")
        fp = repo_p / top_file
        if fp.is_file():
            sk = build_ast_skeleton_focus(
                fp,
                rel_path=top_file,
                focus_symbols=[top_sym] if top_sym else [],
                max_bytes=max(800, max_bytes - int(scout["packet_bytes"]) - 120),
            )
            top_skel = str(sk.get("skeleton") or "")

    combined = scout["context_packet"] + (f"\n--- TOP TARGET SKELETON ({top_file}) ---\n{top_skel}" if top_skel else "")
    if len(combined.encode("utf-8")) > max_bytes:
        combined = combined.encode("utf-8")[: max_bytes - 24].decode("utf-8", errors="ignore") + "\n...[hyper-cap]"
    return {
        "ok": True,
        "verb": "context_for_intent",
        "turns_collapsed": 4,
        "cloud_tokens_used": 0,
        "top_file": top_file,
        "related_tests": scout.get("related_tests") or [],
        "bytes": len(combined.encode("utf-8")),
        "bundle": combined,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def edit_and_prove(
    repo: str | Path,
    edits: list[dict[str, str]],
    *,
    tests: list[str] | None = None,
    auto_heal: bool = True,
    rollback_on_fail: bool = True,
) -> dict[str, Any]:
    """Hyper-Verb 2: snapshot CoW -> atomic multi-file patch -> AST gate -> Micro-Doctor -> PytestZygote -> auto-rollback."""
    t0 = time.perf_counter()
    repo_p = Path(repo).resolve()
    if not edits:
        return {"ok": False, "error": "empty_edits"}

    from ..platform.speculative_zygote import get_speculative_executor
    from ..platform.time_travel_cow import get_time_travel_workspace
    from ..platform.vram_live_twin import get_vram_live_twin
    from .reflex_autonomy import get_reflex_autonomy_hub

    rel_files = list(dict.fromkeys(str(e.get("path") or "").replace("\\", "/") for e in edits if e.get("path")))
    tm = get_time_travel_workspace()
    snap = tm.snapshot(repo_p, rel_files, label="edit_and_prove")
    sid = snap["snapshot_id"]

    # 1. Apply all edits atomically
    applied = 0
    for e in edits:
        rel = str(e.get("path") or "").replace("\\", "/")
        old_s = str(e.get("old") or "")
        new_s = str(e.get("new") or "")
        fp = repo_p / rel
        if not fp.is_file():
            tm.rollback(sid)
            return {"ok": False, "verb": "edit_and_prove", "snapshot_id": sid, "rolled_back": True, "error": f"file_not_found:{rel}"}
        src = fp.read_text(encoding="utf-8", errors="replace")
        if old_s not in src:
            tm.rollback(sid)
            return {"ok": False, "verb": "edit_and_prove", "snapshot_id": sid, "rolled_back": True, "error": f"target_not_found:{rel}"}
        patched = src.replace(old_s, new_s, 1)
        if fp.suffix.lower() == ".py":
            try:
                ast.parse(patched)
            except SyntaxError as exc:
                tm.rollback(sid)
                return {
                    "ok": False,
                    "verb": "edit_and_prove",
                    "snapshot_id": sid,
                    "rolled_back": True,
                    "error": f"SyntaxError:{exc.msg}@{rel}:{exc.lineno}",
                }
        fp.write_text(patched, encoding="utf-8")
        applied += 1
        get_vram_live_twin().notify_file_changed(repo_p, rel)

    # 2. Run PytestZygote (inferred or explicit tests)
    spec_exec = get_speculative_executor()
    test_list = list(tests or [])
    if not test_list:
        for rf in rel_files:
            inf = spec_exec.infer_impacted_test(repo_p, rf)
            if inf and inf not in test_list:
                test_list.append(inf)

    test_res: dict[str, Any] | None = None
    healed_info: dict[str, Any] | None = None
    if test_list:
        test_res = spec_exec.zygote.run_tests(repo_p, test_list, edited_files=rel_files, use_proof_cache=True)
        # Auto-heal mechanical NameError/cp1252 via T0 Micro-Doctor before ever giving up!
        if not test_res["ok"] and auto_heal:
            doc = get_reflex_autonomy_hub().doctor
            for rf in rel_files:
                h_try = doc.heal_file(repo_p / rf, str(test_res.get("output") or ""), dry_run=False)
                if h_try.get("healed"):
                    healed_info = h_try
                    get_vram_live_twin().notify_file_changed(repo_p, rf)
                    test_res = spec_exec.zygote.run_tests(repo_p, test_list, edited_files=rel_files, use_proof_cache=False)
                    if test_res["ok"]:
                        break

        if not test_res["ok"] and rollback_on_fail:
            tm.rollback(sid)
            for rf in rel_files:
                get_vram_live_twin().notify_file_changed(repo_p, rf)
            return {
                "ok": False,
                "verb": "edit_and_prove",
                "snapshot_id": sid,
                "rolled_back": True,
                "tests": test_list,
                "scalpel": test_res.get("scalpel"),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    return {
        "ok": True,
        "verb": "edit_and_prove",
        "turns_collapsed": 5,
        "snapshot_id": sid,
        "edits_applied": applied,
        "files": rel_files,
        "auto_healed": bool(healed_info),
        "tests_run": test_list,
        "tests_ok": (test_res["ok"] if test_res else True),
        "proof_cache_hit": (test_res.get("proof_cache_hit", False) if test_res else False),
        "summary": (test_res.get("summary", "ast_ok") if test_res else "ast_ok"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def verify_and_ship(
    repo: str | Path,
    *,
    tests: list[str] | None = None,
    epoch: str | None = None,
    stage: bool = False,
) -> dict[str, Any]:
    """Hyper-Verb 3: compileall + PytestZygote + optional ReleaseConductor stage in 1 atomic call."""
    t0 = time.perf_counter()
    repo_p = Path(repo).resolve()
    cp = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "chimera_tp"],
        cwd=str(repo_p),
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if cp.returncode != 0:
        return {"ok": False, "verb": "verify_and_ship", "stage": "compileall", "error": (cp.stderr or cp.stdout)[-300:]}

    test_summary = "skipped"
    if tests:
        from ..platform.speculative_zygote import get_speculative_executor
        tr = get_speculative_executor().zygote.run_tests(repo_p, list(tests), use_proof_cache=True)
        if not tr["ok"]:
            return {"ok": False, "verb": "verify_and_ship", "stage": "pytest", "scalpel": tr.get("scalpel")}
        test_summary = tr.get("summary", "ok")

    stage_info: dict[str, Any] | None = None
    if stage:
        from .release_conductor import ReleaseConductor
        stg = ReleaseConductor().stage_release(repo_p, epoch=epoch or f"ship_{int(time.time())}", verify=True, write_desired=False)
        stage_info = {
            "ok": bool(stg.get("ok") and (stg.get("verify") or {}).get("ok")),
            "epoch": stg.get("epoch"),
            "tree_sha256": stg.get("tree_sha256"),
            "py_files": stg.get("py_files"),
        }
        if not stage_info["ok"]:
            return {"ok": False, "verb": "verify_and_ship", "stage": "release_stage", "stage_info": stage_info}

    return {
        "ok": True,
        "verb": "verify_and_ship",
        "compileall": "ok",
        "pytest": test_summary,
        "stage": stage_info,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
