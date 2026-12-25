"""Summarize a saved unified diff, with conservative structural move candidates."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

if __package__:
    from .nano_moves import exact_runs
else:
    # The parent starts this local worker with -I and an absolute path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from nano_moves import exact_runs

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_JS = {"js", "cjs", "mjs", "ts", "tsx", "cts", "mts"}
_LIMIT = 4 * 1024 * 1024


def _definitions(source):
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            digest = hashlib.sha256(ast.dump(node).encode()).hexdigest()
            yield node.name, (node.decorator_list or [node])[0].lineno - 1, digest


def _analyze(blocks, adapter):
    rows = {}
    js = []
    for i, (_, path, _, lines) in enumerate(blocks):
        if len(lines) > 140_000:
            continue
        suffix = Path(path).suffix.lower()[1:]
        if suffix == "py":
            try:
                rows[i] = list(_definitions(lines))
            except (SyntaxError, ValueError, RecursionError):
                pass
        elif suffix in _JS:
            js.append((i, [lines, suffix]))
    entry = Path(adapter).with_name("review.mjs") if adapter and Path(adapter).is_absolute() else None
    node = shutil.which("node")
    if js and node and entry and entry.is_file():
        try:
            data = json.dumps([pair for _, pair in js], ensure_ascii=False).encode()
            result = subprocess.run([node, "--max-old-space-size=128", str(entry)], input=data,
                                    capture_output=True, timeout=7, check=True,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            parsed = json.loads(result.stdout)
            for (i, _), found in zip(js, parsed, strict=True):
                if found is not None:
                    rows[i] = found
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
    changes = {}
    for i, found in rows.items():
        side, path, start, _ = blocks[i]
        for symbol, offset, digest in found:
            old, new = changes.setdefault((symbol, digest), ([], []))
            (old if side == "-" else new).append(f"{path}:{start + offset}")
    return changes, len(blocks) - len(rows)


def summarize(raw, adapter=""):
    if len(raw) > _LIMIT:
        raise ValueError("diff too large")
    paths, blocks, current = [], [], []
    counts = {"-": 0, "+": 0}
    starts = {"-": 0, "+": 0}
    remaining = {"-": 0, "+": 0}
    hunk = binary = skipped = 0
    in_binary = False
    section_seen = False
    budget = 1_000_000
    name = {}
    side, start = "", 0

    def flush():
        nonlocal skipped, budget
        if not current:
            return
        section = "\n".join(current)
        current.clear()
        if not section.strip():
            return
        if len(blocks) >= 256 or len(section) > budget or not name.get(side):
            skipped += 1
            return
        budget -= len(section)
        blocks.append((side, name[side], start, section))

    if raw.count(b"\n") > 250_000:
        raise ValueError("diff exceeds line limit")
    for line in raw.decode("utf-8-sig").split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("\\ No newline at end of file"):
            continue
        if any(remaining.values()):
            prefix = line[:1]
            if prefix not in ("+", "-", " "):
                raise ValueError("incomplete diff hunk")
            if side != prefix:
                flush()
                side = prefix
                start = starts.get(prefix, 0)
            if prefix in counts:
                current.append(line[1:])
                counts[prefix] += 1
            for key in ("-", "+") if prefix == " " else (prefix,):
                remaining[key] -= 1
                starts[key] += 1
                if remaining[key] < 0:
                    raise ValueError("invalid hunk length")
            if not any(remaining.values()):
                flush()
                side = ""
            continue
        if line.startswith("diff --git "):
            if paths and not section_seen:
                raise ValueError("incomplete diff header")
            section_seen = False
            name = {}
            in_binary = False
            paths.append(line[11:].split(" b/")[-1][:160])
        elif line.startswith(("rename to ", "copy to ", "new mode ", "new file mode ", "deleted file mode ")):
            section_seen = True
        elif line.startswith(("--- ", "+++ ")):
            key = line[0]
            path = line[4:].split("\t")[0].removeprefix("a/" if key == "-" else "b/")
            if key == "-" and (not paths or "+" in name):
                if paths and not section_seen:
                    raise ValueError("incomplete diff header")
                section_seen = False
                paths.append(path[:160])
                name = {}
            name[key] = path[:256] if len(path) <= 256 and not path.startswith('"') else ""
            if key == "+" and path != "/dev/null" and paths:
                paths[-1] = path[:160]
        elif line.startswith("@@"):
            match = _HUNK.match(line)
            if not match or set(name) != {"+", "-"}:
                raise ValueError("expected unified diff")
            section_seen = True
            hunk += 1
            starts["-"], starts["+"] = int(match[1]), int(match[3])
            remaining["-"], remaining["+"] = int(match[2] or 1), int(match[4] or 1)
        elif line.startswith(("Binary files ", "GIT binary patch")):
            section_seen = True
            binary += 1
            in_binary = True
        elif line.startswith(("+", "-")) and not in_binary:
            raise ValueError("diff hunk overflow")
    if any(remaining.values()) or not paths or not section_seen:
        raise ValueError("missing or incomplete unified diff")
    changes, unparsed = _analyze(blocks, adapter)
    exact = list(exact_runs(blocks)) if not skipped else []
    moves, ambiguous = [], 0
    for (symbol, _), (old, new) in changes.items():
        if old and new:
            if not skipped and len(old) == len(new) == 1 and old[0] != new[0]:
                moves.append({"symbol": symbol, "from": old[0], "to": new[0]})
            else:
                ambiguous += 1
    return {"files": len(paths), "hunks": hunk, "added": counts["+"], "removed": counts["-"],
            "binary": binary, "unparsed_blocks": unparsed + skipped, "ambiguous": ambiguous,
            "paths": paths[:10], "omitted_paths": max(0, len(paths) - 10),
            "moves": moves[:8], "omitted_moves": max(0, len(moves) - 8),
            "exact_runs": exact[:4], "omitted_exact_runs": max(0, len(exact) - 4),
            "basis": "candidate AST moves in parsed blocks; exact_runs match LF text only"}


if __name__ == "__main__":
    try:
        receipt = summarize(sys.stdin.buffer.read(_LIMIT + 1), sys.argv[1])
    except ValueError:
        # Neither source text nor interpreter diagnostics cross the worker boundary.
        receipt = {"error": "invalid_unified_diff"}
    print(json.dumps(receipt))
