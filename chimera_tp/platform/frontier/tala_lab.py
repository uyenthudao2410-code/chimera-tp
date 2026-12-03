"""Lazy Part XXXVIII (CHIMERA-TALA) dispatcher for Frontier, Substrate REST, Client, and MCP."""

from __future__ import annotations

import sqlite3
import tempfile
import time
from pathlib import Path


def _run_tala_ab() -> dict:
    """Fast deterministic stdlib A/B verification across all 7 CHIMERA-TALA engines (<100 ms)."""
    from . import tala_cerebellum as tc, tala_delta as td, tala_exchange as tx, tala_godel as tg, tala_silicon as ts
    from .tala_memory import FactMemory
    from .tala_rom import AnchorROM
    from .tala_spine import SessionSpine

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="chimera-tala-ab-") as tmp:
        root = Path(tmp)

        # 1. TALA-SPINE multi-hunk (edit line 3 AND line 180 of a 200-line file)
        lines = [f"def fn_{i}(x): return x + {i}" for i in range(200)]
        base_text = "\n".join(lines) + "\n"
        edited = list(lines)
        edited[2] = "def fn_2(x): return (x + 2) * 3  # edited top"
        edited[179] = "def fn_179(x): return x + 999  # edited bottom"
        target_text = "\n".join(edited) + "\n"
        with AnchorROM(root / "spine") as rom:
            sp = SessionSpine(rom, "ab")
            sp.freeze([dict(layer=0, key="rule", content="keep law 7"), dict(layer=2, key="src", content=base_text)])
            stage = sp.update("src", 1, target_text)
            msgs = list(sp.messages())
        stage_msg = msgs[-1]
        mh_bytes = len(stage.packet) + len(stage.spill or b"")
        full_bytes = len(target_text.encode("utf-8"))
        spine_ok = (
            stage_msg.get("format") == "multi_hunk"
            and stage_msg.get("hunk_count") == 2
            and mh_bytes < full_bytes // 10
        )

        # 2. TALA-BASE-ROM permutation-invariant lookup
        with AnchorROM(root / "rom") as rom:
            items = [(f"k{i}", f"payload-{i:04d}".encode()) for i in range(64)]
            pins = rom.pin_many("ab", items)
            hits = sum(rom.get(rom.anchor("ab", f"k{i}")) == f"payload-{i:04d}".encode() for i in reversed(range(64)))
        rom_ok = hits == 64 and len(pins) == 64

        # 3. TALA-MNEMOSYNE real multi-vertex Sheaf cycle detection (non-local H^1)
        with AnchorROM(root / "mem") as rom:
            mem = FactMemory(rom, "ab")
            mem.record("rss_budget", b"rss_base=42MiB", {"rss_mib": 42})
            mem.record_transition("rss_budget", branch="b1", epoch=1, metric="rss", src_state="v0", dst_state="v1", delta=5)
            mem.record_transition("rss_budget", branch="b2", epoch=1, metric="rss", src_state="v1", dst_state="v2", delta=10)
            mem.record_transition("rss_budget", branch="b3", epoch=1, metric="rss", src_state="v0", dst_state="v2", delta=2)
            cycle = mem.audit_cycles("rss_budget", metric="rss")
        memory_ok = (
            cycle["consistent"] is False
            and cycle["non_local_cycle_detected"] is True
            and cycle["h1_dimension"] >= 1
            and len(cycle["minimum_cut"]) == 1
        )

        # 4. TALA-TELEPATHY Stage handoff (warm Base ROM -> tiny Stage packet)
        with AnchorROM(root / "src") as src, AnchorROM(root / "dst") as dst:
            blob = ("line_" + "x" * 60 + "\n") * 200
            src.pin_many("s", [("doc", blob.encode())])
            src.append("s", "doc", 1, (blob + "# stage\n").encode())
            tx.reconcile(src, dst, {k: k for k in src.inventory()})
            offer = tx.offer(src, "s", "doc", 1)
            accepted = tx.accept(dst, "s", "doc", offer["wire"], offer["manifest"])
        telepathy_ok = accepted["bytes"] == len((blob + "# stage\n").encode()) and offer["frame_bytes"] <= td.MAX_FRAME

        # 5. TALA-GÖDEL cross-round crossover + Concolic gate on real Ozaki target
        g_def = tg.search(rounds=4, branches=4, trials=64, concolic_verify=True)
        g_ozaki = tg.search(target="ozaki_memory", rounds=4, branches=4, trials=64, concolic_verify=True)
        godel_ok = (
            g_def["work_after"] == 13
            and g_def["concolic_verified"] is True
            and g_ozaki["work_after"] < g_ozaki["work_before"]
            and g_ozaki["concolic_verified"] is True
            and tg.verify(g_def)
            and tg.verify(g_ozaki)
        )

        # 6. MatAbsorb Silicon exact integer scoring (binary AVX-512 / AVX2 / scalar)
        bank = [[1, -2, 3, 4], [-5, 6, -7, 8], [9, 10, -11, 12]]
        decoder = [[2, -1], [3, 4], [-5, 2], [1, -3]]
        queries = [[7, -2], [-3, 5]]
        reg = ts.register_bank(bank)
        sc_cpu = ts.scores(bank_id=reg["bank_id"], decoder=decoder, queries=queries, backend="cpu")
        sc_ref = ts.scores(bank=bank, decoder=decoder, queries=queries, backend="scalar")
        silicon_ok = sc_cpu["ok"] and sc_cpu["scores"] == sc_ref["scores"]

        # 7. TALA-CEREBELLUM logical cache budget (standard + SWA sliding window)
        b_std = tc.cache_budget(tokens=65536, rounds=4, scalar_bytes=2)
        b_swa = tc.cache_budget(tokens=65536, rounds=4, scalar_bytes=2, window=2048)
        b_compact = tc.cache_budget(tokens=65536, rounds=4, scalar_bytes=2, window=2048, profile="cerebellum_s")
        cerebellum_ok = (
            b_std["compression"] > 11.9
            and b_swa["tala_mib"] < 250.0
            and b_compact["tala_mib"] < 100.0
        )

    all_ok = all((spine_ok, rom_ok, memory_ok, telepathy_ok, godel_ok, silicon_ok, cerebellum_ok))
    return {
        "ok": all_ok,
        "schema": "chimera.tala.ab.v2",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "engines": {
            "tala_spine_multi_hunk": {
                "ok": spine_ok,
                "format": stage_msg.get("format"),
                "hunk_count": stage_msg.get("hunk_count"),
                "stage_bytes": mh_bytes,
                "full_bytes": full_bytes,
                "compression_x": round(full_bytes / max(1, mh_bytes), 2),
            },
            "tala_base_rom": {"ok": rom_ok, "permuted_hits": hits},
            "tala_mnemosyne_sheaf": {
                "ok": memory_ok,
                "h1_dimension": cycle["h1_dimension"],
                "non_local_cycle_detected": cycle["non_local_cycle_detected"],
                "minimum_cut": cycle["minimum_cut"],
            },
            "tala_telepathy": {
                "ok": telepathy_ok,
                "frame_bytes": offer["frame_bytes"],
                "wire_bytes": offer["message_bytes"],
                "reconstructed_bytes": accepted["bytes"],
            },
            "tala_godel_crossover": {
                "ok": godel_ok,
                "default_work": f"{g_def['work_before']}->{g_def['work_after']}",
                "ozaki_work": f"{g_ozaki['work_before']}->{g_ozaki['work_after']}",
                "crossover_hits": g_def["crossover_hits"],
                "concolic_verified": g_def["concolic_verified"] and g_ozaki["concolic_verified"],
            },
            "tala_matabsorb_silicon": {
                "ok": silicon_ok,
                "backend": sc_cpu["backend"],
                "wall_ms": round(sc_cpu["wall_ms"], 4),
            },
            "tala_cerebellum_budget": {
                "ok": cerebellum_ok,
                "paper_64k_mib": b_std["tala_mib"],
                "paper_swa2k_64k_mib": b_swa["tala_mib"],
                "compact_swa2k_64k_mib": b_compact["tala_mib"],
                "paper_compression_x": round(b_std["compression"], 2),
                "swa_compression_x": round(b_swa["compression"], 2),
            },
        },
    }


def dispatch(action, data, *, repo_root):
    try:
        if action == "tala_ab":
            value = _run_tala_ab()
        elif action == "tala_cache_budget":
            from .tala_cerebellum import cache_budget

            value = cache_budget(**data)
        elif action == "tala_infer":
            from .tala_inference import invoke

            value = invoke(**data)
        elif action == "tala_search":
            from .tala_godel import search

            value = search(**data)
        elif action == "tala_scores":
            from .tala_silicon import register_bank, scores

            if data.get("mode") == "register_bank":
                value = register_bank(data["bank"], rows=data.get("rows"), cols=data.get("cols"))
            else:
                params = {k: v for k, v in data.items() if k != "mode"}
                value = scores(**params)
        else:
            from .tala_rom import AnchorROM

            with AnchorROM(Path(repo_root) / ".chimera" / "tala") as rom:
                value = _stored(action, data, rom, repo_root)
        return {"ok": True, "auto_activated": False, **value}
    except (TypeError, ValueError, KeyError, IndexError, sqlite3.Error, OSError, RuntimeError) as exc:
        return dict(ok=False, status="invalid_or_unavailable", detail=str(exc), auto_activated=False)


def _stored(action, data, rom, repo_root):
    if action == "tala_object":
        from .tala_exchange import encode

        return dict(content_base64=encode(rom.get(data["sha256"])))
    if action == "tala_spine":
        from .tala_spine import SessionSpine

        session = SessionSpine(rom, data["session"])
        mode = data["mode"]
        if mode == "freeze":
            return session.freeze(data["blocks"])
        if mode == "update":
            delta = session.update(data["key"], data["generation"], data["text"])
            return dict(frame_bytes=len(delta.packet), spill_bytes=len(delta.spill or b""))
        if mode == "read":
            from itertools import islice

            start, count = data.get("offset", 0), data.get("limit", 64)
            if type(start) is not int or start < 0 or type(count) is not int or not 1 <= count <= 128:
                raise ValueError("invalid context page")
            rows = list(islice(session.messages(), start, start + count + 1))
            return dict(messages=rows[:count], next_offset=start + count if len(rows) > count else None)
    if action == "tala_facts":
        from .tala_memory import FactMemory

        memory = FactMemory(rom, data["namespace"])
        mode = data["mode"]
        if mode == "from_mnemosyne":
            from ...omega_spine.mnemosyne_cortex import get_mnemosyne_cortex

            return memory.from_mnemosyne(get_mnemosyne_cortex(), data["memory_id"], data["facts"], repo_root=repo_root)
        if mode == "audit_workspace":
            from ...omega_spine.mnemosyne_cortex import get_mnemosyne_cortex

            return memory.audit_mnemosyne_workspace(
                get_mnemosyne_cortex(), repo_root=repo_root, limit=int(data.get("limit", 32))
            )
        if mode == "record":
            return memory.record(data["name"], data["evidence"].encode(), data["facts"])
        if mode == "interpret":
            return memory.interpret(data["name"], data["branch"], data["epoch"], data["claims"], data.get("note", ""))
        if mode == "transition":
            return memory.record_transition(
                data["name"],
                branch=data["branch"],
                epoch=data["epoch"],
                metric=data["metric"],
                src_state=data["src_state"],
                dst_state=data["dst_state"],
                delta=data["delta"],
                note=data.get("note", ""),
            )
        if mode == "audit_cycles":
            return memory.audit_cycles(data["name"], metric=data["metric"], cut_budget=int(data.get("cut_budget", 128)))
    if action == "tala_exchange":
        from . import crystal_exchange, tala_exchange

        if data["op"] == "reply":
            request = tala_exchange.decode(data["request"], 1 << 17)
            return dict(reply=tala_exchange.encode(crystal_exchange.pull_reply(rom, request)))
        if data["op"] == "offer":
            return tala_exchange.offer(
                rom,
                data["stream"],
                data["name"],
                data["generation"],
                include_spill=data.get("include_spill", True),
            )
        return tala_exchange.serve(rom, data)
    raise ValueError("unknown TALA operation")
