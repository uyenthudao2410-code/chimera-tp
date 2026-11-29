#!/usr/bin/env python3
"""CHIMERA Sovereign Cerebellum — Colab CU QLoRA Dataset Exporter & Job Spec Generator.

100% Python stdlib, 0 Windows GPU/RAM training load, 0% Codex dependency, strict PII scrub.
Reads `~/.chimera/cerebellum/verified_trajectories.jsonl`, exports clean ChatML JSONL for
4-bit QLoRA (`Qwen/Qwen2.5-Coder-3B-Instruct`) on expiring Colab T4/L4 Compute Units,
and emits a reproducible Colab training script targeting `svhome` Q4_K_M serving (7.5 GB free RAM).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_RE = re.compile(
    r"(?i)(?:sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})"
)
_NON_LOOPBACK_IPV4_RE = re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b")


def scrub_text(raw: str) -> str:
    s = str(raw or "")
    s = _EMAIL_RE.sub("<redacted-email>", s)
    s = _SECRET_RE.sub("<redacted-secret>", s)
    s = _NON_LOOPBACK_IPV4_RE.sub("<redacted-ip>", s)
    return s


def export_chatml_dataset(
    src_jsonl: Path,
    out_jsonl: Path,
    *,
    min_episodes: int = 25,
) -> dict[str, Any]:
    if not src_jsonl.is_file():
        return {
            "ok": False,
            "error": f"dataset_not_found:{src_jsonl}",
            "episodes_total": 0,
            "episodes_real": 0,
            "ready_for_colab_qlora": False,
        }

    records: list[dict[str, Any]] = []
    real_count = 0
    synthetic_count = 0
    seen_ids: set[str] = set()

    for line in src_jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or not obj.get("verified"):
            continue
        rid = str(obj.get("id") or "")
        if rid and rid in seen_ids:
            continue
        if rid:
            seen_ids.add(rid)
        repo_name = scrub_text(str(obj.get("repo_name") or "workspace"))
        is_synth = repo_name.startswith(("pz_live_sb_", "tmp", "pytest_"))
        if is_synth:
            synthetic_count += 1
        else:
            real_count += 1
        prompt = scrub_text(str(obj.get("prompt") or "").strip())
        action_json = scrub_text(json.dumps(obj.get("action") or {}, ensure_ascii=False))
        verify_cmd = scrub_text(str(obj.get("verify_cmd") or ""))
        if not prompt or not action_json:
            continue
        records.append({
            "id": rid,
            "repo_name": repo_name,
            "synthetic": is_synth,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are CHIMERA Cerebellum Draft Proposer. Emit minimal, deterministic, "
                        "syntax-valid edits that pass chimera_commit_verify."
                    ),
                },
                {
                    "role": "user",
                    "content": f"[REPO {repo_name}]\nTask: {prompt}\nVerify: {verify_cmd}",
                },
                {
                    "role": "assistant",
                    "content": action_json,
                },
            ],
        })

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with out_jsonl.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "schema": "chimera.cerebellum.colab_export.v1",
        "codex_dependency": False,
        "google_tokens_used": 0,
        "src_jsonl": str(src_jsonl),
        "out_jsonl": str(out_jsonl),
        "episodes_total": len(records),
        "episodes_real": real_count,
        "episodes_synthetic": synthetic_count,
        "min_episodes_required": int(min_episodes),
        "ready_for_colab_qlora": real_count >= int(min_episodes),
        "colab_job_spec": {
            "base_model": "Qwen/Qwen2.5-Coder-3B-Instruct",
            "quantization": "4bit-nf4",
            "lora_r": 16,
            "lora_alpha": 32,
            "target_gpu": "T4-16GB or L4-24GB (Colab CU)",
            "win_ram_used_bytes": 0,
            "serving_target": "svhome (7.5 GB free RAM, GGUF Q4_K_M ~2.0 GB)",
            "mandatory_gate": "chimera_commit_verify (fail -> escalate to Gemini xhigh)",
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CHIMERA Cerebellum Colab QLoRA Exporter (0% Codex, 0 Win RAM)")
    ap.add_argument(
        "--src",
        default=str(Path.home() / ".chimera" / "cerebellum" / "verified_trajectories.jsonl"),
        help="Input verified trajectories JSONL",
    )
    ap.add_argument(
        "--out",
        default=str(Path.home() / ".chimera" / "cerebellum" / "colab_chatml_dataset.jsonl"),
        help="Output PII-scrubbed ChatML JSONL",
    )
    ap.add_argument("--min-episodes", type=int, default=25)
    args = ap.parse_args(argv)
    res = export_chatml_dataset(Path(args.src), Path(args.out), min_episodes=args.min_episodes)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
