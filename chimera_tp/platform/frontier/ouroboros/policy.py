"""Read-only ENDO routing. No hardware polling, policy mutation or GPU reservation here."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping

from ...bios.endocrine import HORMONE_NAMES, read_endocrine_block_mmap


@dataclass(frozen=True, slots=True)
class Plan:
    mode: str
    alpha: float
    chunk_tokens: int
    passes: int
    consolidate: bool = False

    def __post_init__(self):
        if type(self.chunk_tokens) is not int or self.chunk_tokens < 1:
            raise ValueError("invalid chunk size")
        if type(self.passes) is not int or not 1 <= self.passes <= 64 or not 0 <= self.alpha <= 1:
            raise ValueError("invalid recurrence plan")

    @property
    def keep_previous(self) -> bool:
        return self.alpha < 1.0


SAFE = Plan("unavailable", 1.0, 4096, 1)


def choose(
    levels: Mapping[str, float],
    *,
    idle_s: float = 0,
    surprise: float = 0,
    pressure: bool = False,
    peer_temp_c: float | None = None,
) -> Plan:
    """Prioritize resource protection even during surprise or idle consolidation.

    A caller can supply an already measured pressure bit and temperature. This
    decision never admits a peer job. Unknown or malformed input is conservative.
    """
    try:
        hormones = {key: float(levels[key]) for key in HORMONE_NAMES}
        if not all(0 <= value <= 1 for value in (*hormones.values(), surprise)):
            return SAFE
        if not math.isfinite(idle_s) or idle_s < 0:
            return SAFE
        if peer_temp_c is not None and not math.isfinite(peer_temp_c):
            return SAFE
    except (KeyError, TypeError, ValueError, OverflowError):
        return SAFE
    if pressure or hormones["adrenaline"] >= 0.8 or (peer_temp_c is not None and peer_temp_c >= 65):
        return Plan("pressure", 1.0, 4096, 1)
    if surprise >= 0.9 or max(hormones["cortisol"], hormones["cytokine"]) >= 0.8:
        return Plan("surprise", 0.2, 4096, 15)
    if idle_s >= 900 and hormones["melatonin"] >= 0.8:
        return Plan("consolidate", 0.7, 4096, 1, True)
    flow = min(hormones["dopamine"], hormones["oxytocin"])
    if flow >= 0.75:
        return Plan("flow", 0.7, 16384 if flow >= 0.9 else 8192, 1)
    return Plan("baseline", 0.5, 4096, 1)


def read_policy(ring_path: str | Path | None = None, *, experiment=False, **signals) -> dict:
    """Keep same-chunk replay inside explicit experiments, even on surprise.

    Multi-pass replay regressed paired top-1 accuracy on the pinned LastKV 8B
    workload. A valid ENDO reading alone must never enable that code path.
    """
    block = read_endocrine_block_mmap(ring_path)
    proposal = choose(block["hormones"], **signals) if block["valid"] else SAFE
    plan = proposal
    if proposal.passes > 1 and experiment is not True:
        plan = Plan(proposal.mode, proposal.alpha, proposal.chunk_tokens, 1, proposal.consolidate)
    return {
        "ok": plan != SAFE,
        "proposed_passes": proposal.passes,
        "replay_guard": "quality_regression" if plan.passes < proposal.passes else None,
        "stage": "lab",
        "source": "nixl",
        "valid": block["valid"],
        "seq": block["seq"] if block["valid"] else None,
        "error": block.get("error") or ("invalid_signal" if plan == SAFE else None),
        "read_us": block["latency_us"],
        "plan": asdict(plan),
    }


def text_windows(text: str, plan: Plan) -> list[str]:
    """Use Mnemosyne with a conservative UTF-8 budget for byte-level tokenizers.

    Mnemosyne trims whitespace and caps one call at 24 windows. Partition first
    so a long tail cannot silently disappear. No exact tokenizer is assumed.
    """
    from ...mnemosyne import _chunk_text_windows

    width = plan.chunk_tokens // 4
    if width < 256:
        raise ValueError("Mnemosyne windows require at least 1024 tokens")
    overlap = int(width * (1 - plan.alpha) / 4)
    # Even in the worst newline alignment, one call advances by >= width/8 per window.
    step = width * 2
    result = []
    for pos in range(0, len(text), step):
        result.extend(_chunk_text_windows(
            text[pos:pos + step + overlap], window_chars=width, overlap_chars=overlap
        ))
    return result
