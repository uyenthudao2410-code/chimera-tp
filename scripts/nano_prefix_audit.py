"""Offline tool inventory and optional Phoenix handoff advisory.

Only the common, repeated prompt prefix belongs in the model. Count any
reconstructed common context and the capsule in 'fresh'. The first clean
request is cold, then the clean prefix is assumed to hit cache. Equal future
work cancels. Neither tokens nor rate assumptions are quota measurements.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

_SCALE = 1_000_000


def _number(value):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("expected a nonnegative safe integer")
    return value


def audit(tools, calls=None, *, encode=None):
    """Missing evidence is not proof that a tool has never been called."""
    calls = {} if calls is None else calls
    if not isinstance(calls, dict) or not isinstance(tools, list):
        raise ValueError("expected tool list and optional map of call counts")
    for n in calls.values():
        _number(n)

    def measure(value):
        text = json.dumps(value)
        return dict(bytes=len(text.encode()), tokens=len(encode(text)) if encode else None)

    seen, rows, unused = set(), [], []
    for tool in tools:
        name = tool["name"]
        if not isinstance(name, str) or not name or name in seen:
            raise ValueError("expected unique tool names")
        seen.add(name)
        observed = calls.get(name)
        if observed == 0:
            unused.append(name)
        rows.append(dict(name=name, calls=observed, **measure(tool)))
    return dict(tools=len(rows), rows=rows, **measure(tools), disabled=[],
                defer_candidates=unused, scope="serialized tool definitions only")


def break_even(*, prefix=None, cached=None, fresh=None, cached_rate_ppm=None, rebuild=None):
    supplied = (prefix, cached, fresh, cached_rate_ppm, rebuild)
    for value in supplied:
        if value is not None:
            _number(value)
    if ((prefix is not None and cached is not None and cached > prefix)
            or cached_rate_ppm is not None and cached_rate_ppm > _SCALE):
        raise ValueError("invalid cache evidence or relative rate")
    if None in supplied:
        return dict(status="unknown", first_turn=None)
    keep = (prefix - cached) * _SCALE + cached * cached_rate_ppm
    cold = (fresh + rebuild) * _SCALE
    warm = fresh * cached_rate_ppm
    # Smallest positive n with keep*n > cold + warm*(n - 1), using integers.
    first = (cold - warm) // (keep - warm) + 1 if keep > warm else None
    return dict(status="scenario", first_turn=first, keep_each=keep / _SCALE,
                fresh_first=cold / _SCALE, fresh_later=warm / _SCALE,
                units="uncached-input equivalents, not provider quota")


def capsule(metric, *, remaining=None, **notes):
    if remaining is not None:
        _number(remaining)
    first = metric["first_turn"]
    if metric.get("status") != "scenario" or remaining is None:
        action = "insufficient_evidence"
    elif first is not None and remaining >= first:
        action = "suggest_handoff"
    else:
        action = "keep"
    out = dict(action=action, first_turn=first, remaining=remaining, truncated=False,
               automatic=False, history_mutated=False)
    if action == "suggest_handoff":
        for field in ("goal", "verified", "next"):
            value = notes.get(field)
            if not isinstance(value, str) or not value:
                continue
            # Bound each field separately so that a long goal cannot hide the next step.
            lo, hi = 0, min(len(value), 560)
            while lo < hi:
                n = (lo + hi + 1) // 2
                if len(json.dumps(value[:n]).encode()) <= 560:
                    lo = n
                else:
                    hi = n - 1
            out[field] = value[:lo]
            out["truncated"] |= lo != len(value)
    if len(json.dumps(out).encode()) > 2000:
        raise ValueError("capsule exceeds 2000 bytes")
    return out


def offline_encoder():
    # tiktoken's normal loader may fetch a missing model file. Only permit a
    # populated cache in this standalone audit process.
    import tiktoken
    import tiktoken.load

    def offline(_):
        raise ValueError("no valid offline o200k_base cache")

    root = Path(os.environ.get("TIKTOKEN_CACHE_DIR") or os.environ.get("DATA_GYM_CACHE")
                or Path(tempfile.gettempdir()) / "data-gym-cache")
    url = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
    source = root / hashlib.sha1(url.encode()).hexdigest()
    if not source.is_file():
        raise ValueError("missing offline o200k_base")
    # Use a private copy so a failed checksum in a third-party loader can
    # neither rewrite the user's cache nor attempt a network fetch.
    with tempfile.TemporaryDirectory() as scratch:
        from unittest.mock import patch
        (Path(scratch) / source.name).write_bytes(source.read_bytes())
        with patch.dict(os.environ, TIKTOKEN_CACHE_DIR=scratch), patch.object(tiktoken.load, "read_file", offline):
            return tiktoken.get_encoding("o200k_base").encode_ordinary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tools", type=Path, help="Local list or tools/list response, defaults to Chimera")
    cli.add_argument("--calls", type=Path, help="Local map containing only observed per-tool counts")
    cli.add_argument("--o200k", action="store_true")
    for option in ("prefix", "cached", "fresh", "cached-rate-ppm", "rebuild", "remaining"):
        cli.add_argument("--" + option, type=int)
    opt = cli.parse_args()
    if opt.tools:
        tools = json.loads(opt.tools.read_bytes())
        if isinstance(tools, dict):
            tools = tools.get("result", tools)["tools"]
    else:
        from chimera_tp.omega_spine.mcp_catalog import EAGER_SUPER_TOOLS
        tools = EAGER_SUPER_TOOLS
    encode = offline_encoder() if opt.o200k else None
    data = audit(tools, json.loads(opt.calls.read_bytes()) if opt.calls else None, encode=encode)
    data["encoding"] = "o200k_base" if encode else None
    metric = break_even(prefix=opt.prefix, cached=opt.cached, fresh=opt.fresh,
                        cached_rate_ppm=opt.cached_rate_ppm, rebuild=opt.rebuild)
    print(json.dumps(dict(schema=data, prefix=metric, advisory=capsule(metric, remaining=opt.remaining))))


if __name__ == "__main__":
    main()
